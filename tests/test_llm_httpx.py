"""httpx transport that logs OpenAI-compatible calls.

One seam: an httpx client on the transport over ``httpx.MockTransport``; every
assertion reads the record a real ``CrewLogger`` wrote to a temp file.
"""

import asyncio
import json

import httpx
import pytest

from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
from crew_logger.llm_httpx import AsyncLLMLoggingTransport, LLMLoggingTransport

SECRET_PROMPT = "PROMPT-SECRET-do-not-log"
SECRET_KEY = "sk-KEY-SECRET-123"
SECRET_QUERY = "sig=QUERYSECRET"
SECRET_RESPONSE = "RESPONSE-SECRET-text"
SECRET_ERROR = "ERRTEXT-SECRET"
SECRETS = (SECRET_PROMPT, SECRET_KEY, SECRET_QUERY, SECRET_RESPONSE, SECRET_ERROR)

URL = "http://upstream-llm:8080/v1/chat/completions?" + SECRET_QUERY
BODY = {
    "model": "house",
    "temperature": 0.1,
    "max_tokens": 32,
    "messages": [{"role": "user", "content": SECRET_PROMPT}],
}
HEADERS = {"Authorization": "Bearer " + SECRET_KEY, "x-api-key": SECRET_KEY}


@pytest.fixture
def log_path(tmp_path):
    return tmp_path / "httpx.log"


@pytest.fixture
def logger(log_path):
    return CrewLogger(
        ConsoleLogConfig(
            level=LogLevel.DEBUG,
            output_mode="file",
            destination=str(log_path),
            format="json",
            pretty_print=False,
        ),
        "httpx_test",
    )


def _records(logger, log_path):
    asyncio.run(logger.flush())
    text = log_path.read_text() if log_path.exists() else ""
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _assert_clean(logger, log_path):
    asyncio.run(logger.flush())
    raw = log_path.read_text() if log_path.exists() else ""
    for secret in SECRETS:
        assert secret not in raw


def _client(handler, logger, **kw):
    transport = LLMLoggingTransport(httpx.MockTransport(handler), logger=logger, **kw)
    return httpx.Client(transport=transport)


def test_non_streaming_call_is_logged_and_response_is_unchanged(logger, log_path):
    payload = {
        "model": "qwen3.8-27b",
        "choices": [{"finish_reason": "stop", "message": {"content": SECRET_RESPONSE}}],
        "usage": {"prompt_tokens": 9, "completion_tokens": 4},
    }

    def handler(_request):
        return httpx.Response(200, json=payload)

    with _client(handler, logger, source="gateway") as client:
        resp = client.post(URL, json=BODY, headers=HEADERS)
    assert resp.json() == payload

    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "success"
    assert rec["action"] == "llm.chat.completions"
    assert llm["source"] == "gateway"
    assert llm["model_requested"] == "house"
    assert llm["model_resolved"] == "qwen3.8-27b"
    assert llm["prompt_tokens"] == 9 and llm["completion_tokens"] == 4
    assert llm["finish_reason"] == "stop"
    assert llm["message_count"] == 1
    assert llm["status_code"] == 200
    assert rec["http_details"]["url"] == "http://upstream-llm:8080/v1/chat/completions"
    _assert_clean(logger, log_path)


def test_other_paths_are_passed_through_unlogged(logger, log_path):
    def handler(_request):
        return httpx.Response(200, json={"data": []})

    with _client(handler, logger) as client:
        assert client.get("http://h/v1/models").json() == {"data": []}
        assert client.post("http://h/v1/files", json=BODY).status_code == 200
    assert _records(logger, log_path) == []


@pytest.mark.parametrize(
    "status,text,expected",
    [
        (429, "Too many requests", "rate_limited"),
        (500, "System message must be at the beginning.", "invalid_message_order"),
        (
            400,
            "request (140001 tokens) exceeds the available context size (131072 tokens)",
            "context_length_exceeded",
        ),
        (502, "bad gateway", "upstream_error"),
    ],
)
def test_error_status_is_classified_and_body_text_is_not_stored(
    logger, log_path, status, text, expected
):
    body = {"error": {"message": text + " " + SECRET_ERROR}}

    def handler(_request):
        return httpx.Response(status, json=body)

    with _client(handler, logger) as client:
        resp = client.post(URL, json=BODY, headers=HEADERS)
    assert resp.status_code == status and resp.json() == body

    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "error"
    assert llm["error_class"] == expected
    assert llm["status_code"] == status
    _assert_clean(logger, log_path)


SSE = (
    b'data: {"choices":[{"delta":{"content":"RESPONSE-SECRET-text"}}]}\n\n'
    b'data: {"choices":[{"finish_reason":"stop"}],'
    b'"usage":{"prompt_tokens":5,"completion_tokens":3}}\n\n'
    b"data: [DONE]\n\n"
)


class _Chunks(httpx.SyncByteStream):
    def __init__(self, parts, fail=False):
        self._parts = parts
        self._fail = fail

    def __iter__(self):
        yield from self._parts
        if self._fail:
            raise httpx.ReadError("stream cut " + SECRET_ERROR)


def _sse_response(parts, fail=False):
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        stream=_Chunks(parts, fail),
    )


def test_streaming_call_logs_ttfb_chunks_and_usage_and_bytes_are_unchanged(
    logger, log_path
):
    parts = [SSE[i : i + 11] for i in range(0, len(SSE), 11)]

    def handler(_request):
        return _sse_response(parts)

    client = _client(handler, logger)
    with client.stream("POST", URL, json={**BODY, "stream": True}) as resp:
        body = b"".join(resp.iter_raw())
    assert body == SSE

    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "success"
    assert llm["stream"] is True
    assert llm["chunk_count"] == 2
    assert llm["ttfb_ms"] >= 0
    assert llm["prompt_tokens"] == 5 and llm["completion_tokens"] == 3
    assert llm["finish_reason"] == "stop"
    _assert_clean(logger, log_path)


def test_mid_stream_failure_is_one_error_record_and_reraises(logger, log_path):
    def handler(_request):
        return _sse_response([SSE[:40]], fail=True)

    client = _client(handler, logger)
    with pytest.raises(httpx.ReadError), client.stream("POST", URL, json=BODY) as resp:
        list(resp.iter_raw())

    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "error"
    assert llm["error_class"] == "upstream_disconnect"
    assert llm["error_type"] == "ReadError"
    assert "ttfb_ms" in llm
    _assert_clean(logger, log_path)


def test_transport_error_before_a_response_is_one_error_record(logger, log_path):
    def handler(_request):
        raise httpx.ConnectError("refused " + SECRET_ERROR)

    client = _client(handler, logger)
    with pytest.raises(httpx.ConnectError):
        client.post(URL, json=BODY, headers=HEADERS)

    (rec,) = _records(logger, log_path)
    assert rec["status"] == "error"
    assert rec["metadata"]["llm"]["error_class"] == "upstream_disconnect"
    _assert_clean(logger, log_path)


def test_closing_a_stream_early_is_cancelled(logger, log_path):
    def handler(_request):
        return _sse_response([SSE[:40], SSE[40:]])

    client = _client(handler, logger)
    with client.stream("POST", URL, json=BODY) as resp:
        next(resp.iter_raw())

    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert llm["cancelled"] is True and llm["error_class"] == "cancelled"
    assert rec["level"] == "WARNING"


def test_conversation_id_and_source_come_from_request_headers(logger, log_path):
    def handler(_request):
        return httpx.Response(200, json={})

    client = _client(handler, logger)
    client.post(
        URL,
        json={**BODY, "user": "chat-client"},
        headers={
            **HEADERS,
            "X-Claude-Code-Session-Id": "sess-1",
            "X-LLM-Source": "agent-a",
        },
    )
    (rec,) = _records(logger, log_path)
    assert rec["session_id"] == "sess-1"
    assert rec["metadata"]["llm"]["source"] == "agent-a"


def test_explicit_source_wins_and_constant_user_gives_no_conversation_id(
    logger, log_path
):
    def handler(_request):
        return httpx.Response(200, json={})

    client = _client(handler, logger, source="gateway")
    client.post(
        URL, json={**BODY, "user": "chat-client"}, headers={"X-LLM-Source": "agent-a"}
    )
    (rec,) = _records(logger, log_path)
    assert rec["metadata"]["llm"]["source"] == "gateway"
    assert rec.get("session_id") != "chat-client"
    assert "chat-client" not in json.dumps(rec["metadata"])


# --- async transport ---------------------------------------------------------------


class _AsyncChunks(httpx.AsyncByteStream):
    def __init__(self, parts, fail=False):
        self._parts = parts
        self._fail = fail

    async def __aiter__(self):
        for part in self._parts:
            yield part
        if self._fail:
            raise httpx.ReadError("stream cut " + SECRET_ERROR)


def _async_client(handler, logger, **kw):
    transport = AsyncLLMLoggingTransport(
        httpx.MockTransport(handler), logger=logger, **kw
    )
    return httpx.AsyncClient(transport=transport)


def test_async_non_streaming_call_is_logged(logger, log_path):
    payload = {
        "model": "qwen3.8-27b",
        "choices": [{"finish_reason": "stop"}],
        "usage": {"prompt_tokens": 2, "completion_tokens": 1},
    }

    async def handler(_request):
        return httpx.Response(200, json=payload)

    async def go():
        async with _async_client(handler, logger, source="gateway") as client:
            return await client.post(URL, json=BODY, headers=HEADERS)

    assert asyncio.run(go()).json() == payload
    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert llm["source"] == "gateway" and llm["prompt_tokens"] == 2
    _assert_clean(logger, log_path)


def test_async_streaming_call_and_mid_stream_failure(logger, log_path):
    async def ok(_request):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_AsyncChunks([SSE[:30], SSE[30:]]),
        )

    async def cut(_request):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_AsyncChunks([SSE[:30]], fail=True),
        )

    async def go():
        client = _async_client(ok, logger)
        async with client.stream("POST", URL, json=BODY) as resp:
            body = b"".join([c async for c in resp.aiter_raw()])
        assert body == SSE
        client = _async_client(cut, logger)
        with pytest.raises(httpx.ReadError):
            async with client.stream("POST", URL, json=BODY) as resp:
                [c async for c in resp.aiter_raw()]

    asyncio.run(go())
    good, bad = _records(logger, log_path)
    assert good["metadata"]["llm"]["completion_tokens"] == 3
    assert bad["status"] == "error"
    assert bad["metadata"]["llm"]["error_class"] == "upstream_disconnect"
    _assert_clean(logger, log_path)


# --- review follow-ups -----------------------------------------------------------------


def test_closing_right_after_done_is_success_not_cancelled(logger, log_path):
    """The openai SDK stops reading at [DONE] and closes; that is a finished call."""

    def handler(_request):
        return _sse_response([SSE])

    client = _client(handler, logger)
    with client.stream("POST", URL, json=BODY) as resp:
        next(resp.iter_raw())  # the whole body, but the iterator is never exhausted

    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "success"
    assert "cancelled" not in llm and "error_class" not in llm
    assert llm["completion_tokens"] == 3


def test_async_closing_right_after_done_is_success(logger, log_path):
    async def handler(_request):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_AsyncChunks([SSE]),
        )

    async def go():
        client = _async_client(handler, logger)
        async with client.stream("POST", URL, json=BODY) as resp:
            it = resp.aiter_raw()
            await it.__anext__()

    asyncio.run(go())
    (rec,) = _records(logger, log_path)
    assert rec["status"] == "success"


def test_async_early_close_is_cancelled(logger, log_path):
    async def handler(_request):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_AsyncChunks([SSE[:40], SSE[40:]]),
        )

    async def go():
        client = _async_client(handler, logger)
        async with client.stream("POST", URL, json=BODY) as resp:
            it = resp.aiter_raw()
            await it.__anext__()

    asyncio.run(go())
    (rec,) = _records(logger, log_path)
    assert rec["metadata"]["llm"]["error_class"] == "cancelled"


def test_async_transport_error_before_a_response_is_one_error_record(logger, log_path):
    async def handler(_request):
        raise httpx.ConnectError("refused " + SECRET_ERROR)

    async def go():
        client = _async_client(handler, logger)
        with pytest.raises(httpx.ConnectError):
            await client.post(URL, json=BODY, headers=HEADERS)

    asyncio.run(go())
    (rec,) = _records(logger, log_path)
    assert rec["status"] == "error"
    _assert_clean(logger, log_path)


def test_conversation_id_comes_from_body_metadata_user_id(logger, log_path):
    def handler(_request):
        return httpx.Response(200, json={})

    client = _client(handler, logger)
    meta = {"user_id": json.dumps({"session_id": "sess-body"})}
    client.post(URL, json={**BODY, "metadata": meta})
    (rec,) = _records(logger, log_path)
    assert rec["session_id"] == "sess-body"


def test_huge_request_bodies_are_not_parsed_but_the_call_is_still_logged(
    logger, log_path
):
    def handler(_request):
        return httpx.Response(200, json={})

    client = _client(handler, logger)
    big = {"model": "house", "messages": [{"role": "user", "content": "x" * 1_500_000}]}
    client.post(URL, json=big)
    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert "message_count" not in llm and llm["status_code"] == 200
