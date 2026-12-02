"""ASGI middleware that logs OpenAI-compatible calls.

One seam: the ASGI interface. Hand-written ASGI apps are driven through the
middleware with a fake receive/send so disconnects and mid-stream failures are
exact; every assertion reads the record a real ``CrewLogger`` wrote.
"""

import asyncio
import contextlib
import json

import pytest

from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
from crew_logger.llm_asgi import LLMLoggingMiddleware, get_llm_call

SECRET_PROMPT = "PROMPT-SECRET-do-not-log"
SECRET_KEY = "sk-KEY-SECRET-123"
SECRET_QUERY = "sig=QUERYSECRET"
SECRET_RESPONSE = "RESPONSE-SECRET-text"
SECRET_ERROR = "ERRTEXT-SECRET"
SECRETS = (SECRET_PROMPT, SECRET_KEY, SECRET_QUERY, SECRET_RESPONSE, SECRET_ERROR)

BODY = {
    "model": "house",
    "temperature": 0.1,
    "max_tokens": 32,
    "messages": [{"role": "user", "content": SECRET_PROMPT}],
}
HEADERS = {"authorization": "Bearer " + SECRET_KEY, "x-api-key": SECRET_KEY}


@pytest.fixture
def log_path(tmp_path):
    return tmp_path / "asgi.log"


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
        "asgi_test",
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


async def drive(
    app,
    *,
    method="POST",
    path="/v1/chat/completions",
    query=SECRET_QUERY,
    headers=None,
    body=None,
):
    """Run one HTTP request through ``app``; return the messages it sent."""
    raw = json.dumps(body).encode() if body is not None else b""
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query.encode(),
        "headers": [(k.encode(), v.encode()) for k, v in (headers or {}).items()],
    }
    pending = [{"type": "http.request", "body": raw, "more_body": False}]
    sent = []

    async def receive():
        if pending:
            return pending.pop(0)
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    return sent


async def _read_body(receive):
    chunks = []
    while True:
        message = await receive()
        chunks.append(message.get("body", b""))
        if not message.get("more_body"):
            return b"".join(chunks)


def json_app(status, payload, headers=None):
    async def app(_scope, receive, send):
        await _read_body(receive)
        raw = json.dumps(payload).encode()
        hdrs = [(b"content-type", b"application/json")]
        hdrs += [(k.encode(), v.encode()) for k, v in (headers or {}).items()]
        await send({"type": "http.response.start", "status": status, "headers": hdrs})
        await send({"type": "http.response.body", "body": raw})

    return app


def test_non_streaming_relay_is_logged_and_bytes_are_unchanged(logger, log_path):
    payload = {
        "model": "qwen3.8-27b",
        "choices": [{"finish_reason": "stop", "message": {"content": SECRET_RESPONSE}}],
        "usage": {"prompt_tokens": 9, "completion_tokens": 4},
    }
    app = LLMLoggingMiddleware(json_app(200, payload), logger=logger, source="gateway")
    sent = asyncio.run(drive(app, headers=HEADERS, body=BODY))

    assert sent[0]["status"] == 200
    assert json.loads(sent[1]["body"]) == payload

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
    assert rec["http_details"]["url"] == "/v1/chat/completions"
    _assert_clean(logger, log_path)


def test_other_requests_pass_through_unlogged(logger, log_path):
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["type"])
        if scope["type"] == "http":
            await _read_body(receive)
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"{}"})

    wrapped = LLMLoggingMiddleware(app, logger=logger)

    async def go():
        await drive(wrapped, method="GET", path="/v1/models")
        await drive(wrapped, method="POST", path="/v1/files", body=BODY)
        await wrapped({"type": "lifespan"}, None, None)
        await wrapped({"type": "websocket", "path": "/v1/chat/completions"}, None, None)

    asyncio.run(go())
    assert seen == ["http", "http", "lifespan", "websocket"]
    assert _records(logger, log_path) == []


SSE = (
    b'data: {"choices":[{"delta":{"content":"RESPONSE-SECRET-text"}}]}\n\n'
    b'data: {"choices":[{"finish_reason":"stop"}],'
    b'"usage":{"prompt_tokens":5,"completion_tokens":3}}\n\n'
    b"data: [DONE]\n\n"
)


def sse_app(parts, fail_after=None):
    async def app(_scope, receive, send):
        await _read_body(receive)
        hdrs = [(b"content-type", b"text/event-stream")]
        await send({"type": "http.response.start", "status": 200, "headers": hdrs})
        for i, part in enumerate(parts):
            if fail_after is not None and i == fail_after:
                raise RuntimeError("upstream exploded " + SECRET_ERROR)
            await send(
                {
                    "type": "http.response.body",
                    "body": part,
                    "more_body": i < len(parts) - 1,
                }
            )

    return app


def test_streaming_relay_logs_ttfb_chunks_usage_and_bytes_are_unchanged(
    logger, log_path
):
    parts = [SSE[i : i + 11] for i in range(0, len(SSE), 11)]
    app = LLMLoggingMiddleware(sse_app(parts), logger=logger)
    sent = asyncio.run(drive(app, body={**BODY, "stream": True}))
    assert b"".join(m.get("body", b"") for m in sent[1:]) == SSE

    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "success"
    assert llm["stream"] is True
    assert llm["chunk_count"] == 2
    assert llm["ttfb_ms"] >= 0
    assert llm["prompt_tokens"] == 5 and llm["completion_tokens"] == 3
    assert llm["finish_reason"] == "stop"
    _assert_clean(logger, log_path)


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
def test_relayed_error_status_is_classified_and_body_text_is_not_stored(
    logger, log_path, status, text, expected
):
    body = {"error": {"message": text + " " + SECRET_ERROR}}
    app = LLMLoggingMiddleware(json_app(status, body), logger=logger)
    sent = asyncio.run(drive(app, headers=HEADERS, body=BODY))
    assert sent[0]["status"] == status and json.loads(sent[1]["body"]) == body

    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "error"
    assert llm["error_class"] == expected and llm["status_code"] == status
    _assert_clean(logger, log_path)


def test_app_exception_before_the_response_is_one_error_record_and_reraised(
    logger, log_path
):
    async def app(_scope, receive, _send):
        await _read_body(receive)
        raise RuntimeError("backend exploded " + SECRET_ERROR)

    wrapped = LLMLoggingMiddleware(app, logger=logger)
    with pytest.raises(RuntimeError, match="backend exploded"):
        asyncio.run(drive(wrapped, headers=HEADERS, body=BODY))

    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "error"
    assert llm["error_type"] == "RuntimeError"
    assert llm["error_class"] == "unknown"
    _assert_clean(logger, log_path)


def test_app_exception_mid_stream_is_one_error_record_and_reraised(logger, log_path):
    wrapped = LLMLoggingMiddleware(sse_app([SSE[:40], SSE[40:]], 1), logger=logger)
    with pytest.raises(RuntimeError, match="upstream exploded"):
        asyncio.run(drive(wrapped, body={**BODY, "stream": True}))

    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "error"
    assert llm["error_type"] == "RuntimeError"
    assert llm["status_code"] == 200
    assert llm["ttfb_ms"] >= 0
    _assert_clean(logger, log_path)


async def _drive_disconnecting(app, fail_on_send):
    """Like ``drive`` but ``send`` raises ``OSError`` on the Nth body send."""
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/chat/completions",
        "query_string": b"",
        "headers": [],
    }
    raw = json.dumps({**BODY, "stream": True}).encode()
    pending = [{"type": "http.request", "body": raw, "more_body": False}]
    bodies = []

    async def receive():
        if pending:
            return pending.pop(0)
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            bodies.append(message)
            if len(bodies) == fail_on_send:
                raise OSError("client went away")

    await app(scope, receive, send)


def test_client_disconnect_mid_stream_is_cancelled(logger, log_path):
    wrapped = LLMLoggingMiddleware(
        sse_app([SSE[:40], SSE[40:90], SSE[90:]]), logger=logger
    )
    with pytest.raises(OSError, match="client went away"):
        asyncio.run(_drive_disconnecting(wrapped, 2))

    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "error"
    assert llm["error_class"] == "cancelled" and llm["cancelled"] is True


def test_client_closing_right_after_done_is_success(logger, log_path):
    parts = [SSE, b": keepalive\n\n", b": keepalive\n\n"]
    wrapped = LLMLoggingMiddleware(sse_app(parts), logger=logger)
    with pytest.raises(OSError, match="client went away"):
        asyncio.run(_drive_disconnecting(wrapped, 2))

    (rec,) = _records(logger, log_path)
    assert rec["status"] == "success"
    assert rec["metadata"]["llm"]["finish_reason"] == "stop"


def test_app_returning_early_after_disconnect_is_cancelled(logger, log_path):
    async def app(_scope, receive, send):
        await _read_body(receive)
        hdrs = [(b"content-type", b"text/event-stream")]
        await send({"type": "http.response.start", "status": 200, "headers": hdrs})
        await send({"type": "http.response.body", "body": SSE[:40], "more_body": True})
        # the client vanished: the app stops without finishing the response

    wrapped = LLMLoggingMiddleware(app, logger=logger)
    asyncio.run(drive(wrapped, body={**BODY, "stream": True}))

    (rec,) = _records(logger, log_path)
    assert rec["metadata"]["llm"]["error_class"] == "cancelled"


def test_app_cancellation_is_cancelled_and_reraised(logger, log_path):
    async def app(_scope, receive, _send):
        await _read_body(receive)
        raise asyncio.CancelledError

    wrapped = LLMLoggingMiddleware(app, logger=logger)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(drive(wrapped, body=BODY))

    (rec,) = _records(logger, log_path)
    assert rec["metadata"]["llm"]["error_class"] == "cancelled"


def _ok_app(seen=None):
    async def app(scope, receive, send):
        await _read_body(receive)
        if seen is not None:
            seen.append(scope)
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": b"{}"})

    return app


def _one(logger, log_path):
    (rec,) = _records(logger, log_path)
    return rec


def test_inbound_trace_id_is_adopted(logger, log_path):
    wrapped = LLMLoggingMiddleware(_ok_app(), logger=logger)
    asyncio.run(drive(wrapped, headers={"X-Trace-Id": "gw-trace-0001"}, body=BODY))
    rec = _one(logger, log_path)
    assert rec["correlation"]["trace_id"] == "gw-trace-0001"


@pytest.mark.parametrize("bad", ["", "has space", "x" * 300, 'q"uote'])
def test_missing_or_invalid_trace_id_is_replaced_by_a_minted_one(logger, log_path, bad):
    wrapped = LLMLoggingMiddleware(_ok_app(), logger=logger)
    headers = {"X-Trace-Id": bad} if bad else {}
    asyncio.run(drive(wrapped, headers=headers, body=BODY))
    rec = _one(logger, log_path)
    trace_id = rec["correlation"]["trace_id"]
    assert trace_id and trace_id != bad


def test_conversation_id_from_header_and_from_body_metadata(logger, log_path):
    wrapped = LLMLoggingMiddleware(_ok_app(), logger=logger)

    async def go():
        await drive(wrapped, headers={"X-Conversation-Id": "conv-header"}, body=BODY)
        meta = {"user_id": json.dumps({"session_id": "conv-body"})}
        await drive(wrapped, body={**BODY, "metadata": meta})
        await drive(wrapped, body=BODY)

    asyncio.run(go())
    first, second, third = _records(logger, log_path)
    assert first["session_id"] == "conv-header"
    assert second["session_id"] == "conv-body"
    assert third.get("session_id") not in ("conv-header", "conv-body")


def test_source_precedence_app_over_middleware_over_header(logger, log_path):
    def app_setting(label):
        async def app(scope, receive, send):
            if label:
                get_llm_call(scope).set_source(label)
            await _ok_app()(scope, receive, send)

        return app

    async def go():
        hdr = {"X-LLM-Source": "from-header"}
        await drive(LLMLoggingMiddleware(app_setting(None), logger=logger), headers=hdr)
        await drive(
            LLMLoggingMiddleware(app_setting(None), logger=logger, source="explicit"),
            headers=hdr,
        )
        await drive(
            LLMLoggingMiddleware(
                app_setting("from-app"), logger=logger, source="explicit"
            ),
            headers=hdr,
        )

    asyncio.run(go())
    sources = [r["metadata"]["llm"]["source"] for r in _records(logger, log_path)]
    assert sources == ["from-header", "explicit", "from-app"]


def test_app_can_record_the_resolved_model_and_backend(logger, log_path):
    seen = []

    async def app(scope, receive, send):
        call = get_llm_call(scope)
        seen.append(call)
        call.set_resolved(model="qwen3.8-27b", backend="backend-a")
        await _ok_app()(scope, receive, send)

    asyncio.run(drive(LLMLoggingMiddleware(app, logger=logger), body=BODY))
    llm = _one(logger, log_path)["metadata"]["llm"]
    assert llm["model_resolved"] == "qwen3.8-27b" and llm["backend"] == "backend-a"
    assert seen[0] is not None


def test_get_llm_call_is_none_outside_a_logged_request():
    assert get_llm_call({"type": "http"}) is None


def _chunked_drive(app, chunks):
    """Deliver the request body in several ``http.request`` messages."""
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/chat/completions",
        "query_string": b"",
        "headers": [],
    }
    pending = [
        {"type": "http.request", "body": c, "more_body": i < len(chunks) - 1}
        for i, c in enumerate(chunks)
    ]

    async def receive():
        if pending:
            return pending.pop(0)
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(_message):
        return None

    return app(scope, receive, send)


def test_multi_chunk_request_body_is_parsed(logger, log_path):
    raw = json.dumps(BODY).encode()
    third = len(raw) // 3
    parts = [raw[:third], raw[third : 2 * third], raw[2 * third :]]
    wrapped = LLMLoggingMiddleware(_ok_app(), logger=logger)
    asyncio.run(_chunked_drive(wrapped, parts))
    assert _one(logger, log_path)["metadata"]["llm"]["model_requested"] == "house"


@pytest.mark.parametrize(
    "raw",
    [b"", b"not json at all " + SECRET_PROMPT.encode(), b"[" * 100000],
    ids=["empty", "not-json", "deeply-nested"],
)
def test_unparseable_request_body_is_tolerated_and_still_logged(logger, log_path, raw):
    wrapped = LLMLoggingMiddleware(_ok_app(), logger=logger)
    asyncio.run(_chunked_drive(wrapped, [raw]))
    llm = _one(logger, log_path)["metadata"]["llm"]
    assert "model_requested" not in llm
    _assert_clean(logger, log_path)


def test_request_body_over_the_limit_is_not_parsed_but_still_logged(logger, log_path):
    big = dict(BODY, padding="x" * (1024 * 1024 + 10))
    wrapped = LLMLoggingMiddleware(_ok_app(), logger=logger)
    asyncio.run(_chunked_drive(wrapped, [json.dumps(big).encode()]))
    rec = _one(logger, log_path)
    assert "model_requested" not in rec["metadata"]["llm"]
    assert rec["status"] == "success"


def test_unparseable_success_response_is_tolerated(logger, log_path):
    async def app(_scope, receive, send):
        await _read_body(receive)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"<html>not json</html>"})

    asyncio.run(drive(LLMLoggingMiddleware(app, logger=logger), body=BODY))
    rec = _one(logger, log_path)
    assert rec["status"] == "success" and rec["metadata"]["llm"]["status_code"] == 200


def test_response_over_the_limit_is_not_buffered_or_parsed(logger, log_path):
    chunk = b"x" * (1024 * 1024)

    async def app(_scope, receive, send):
        await _read_body(receive)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        for i in range(6):
            await send(
                {"type": "http.response.body", "body": chunk, "more_body": i < 5}
            )

    wrapped = LLMLoggingMiddleware(app, logger=logger)
    relayed = asyncio.run(drive(wrapped, body=BODY))
    assert sum(len(m.get("body", b"")) for m in relayed[1:]) == 6 * len(chunk)
    assert _one(logger, log_path)["status"] == "success"


def _leaky_json(status):
    return json_app(
        status,
        {
            "error": {"message": SECRET_ERROR},
            "choices": [{"message": {"content": SECRET_RESPONSE}}],
            "model": "m",
        },
        headers={"x-secret-header": SECRET_KEY, "set-cookie": SECRET_KEY},
    )


def _leaky_exception(_scope, _receive, _send):
    async def go():
        raise ValueError(SECRET_ERROR + " " + SECRET_KEY)

    return go()


@pytest.mark.parametrize(
    "inner",
    [_leaky_json(200), _leaky_json(429), _leaky_json(500), _leaky_exception],
    ids=["ok", "429", "500", "exception"],
)
def test_nothing_from_bodies_headers_query_or_errors_reaches_a_record(
    logger, log_path, inner
):
    wrapped = LLMLoggingMiddleware(inner, logger=logger)
    hostile = {
        **HEADERS,
        "cookie": "session=" + SECRET_KEY,
        "x-llm-source": "bad source " + SECRET_KEY,
        "x-trace-id": "bad trace " + SECRET_KEY,
        "x-conversation-id": "bad conv " + SECRET_KEY,
    }
    body = {
        **BODY,
        "user": SECRET_PROMPT,
        "metadata": {"user_id": SECRET_PROMPT, "note": SECRET_PROMPT},
        "tools": [{"name": SECRET_PROMPT}],
        "model": "house",
    }
    with contextlib.suppress(ValueError):
        asyncio.run(drive(wrapped, headers=hostile, query=SECRET_QUERY, body=body))
    (rec,) = _records(logger, log_path)
    _assert_clean(logger, log_path)
    raw = json.dumps(rec)
    for leaked in ("bad source", "bad trace", "bad conv", "session="):
        assert leaked not in raw


class _RaisingLogger:
    async def log(self, *_args, **_kwargs):
        raise ConnectionError("log sink is down")


def test_a_failing_logger_never_breaks_the_relay():
    wrapped = LLMLoggingMiddleware(
        json_app(200, {"model": "m", "usage": {}}), logger=_RaisingLogger()
    )
    sent = asyncio.run(drive(wrapped, body=BODY))
    assert [m["type"] for m in sent] == [
        "http.response.start",
        "http.response.body",
    ]
    assert json.loads(sent[1]["body"]) == {"model": "m", "usage": {}}


def test_a_failing_logger_does_not_mask_the_apps_own_exception():
    async def app(_scope, receive, _send):
        await _read_body(receive)
        raise RuntimeError("the real failure")

    wrapped = LLMLoggingMiddleware(app, logger=_RaisingLogger())
    with pytest.raises(RuntimeError, match="the real failure"):
        asyncio.run(drive(wrapped, body=BODY))


def test_last_chunk_is_forwarded_before_the_record_is_emitted(logger):
    order = []
    real_log = logger.log

    async def spy_log(*args, **kwargs):
        order.append("log")
        return await real_log(*args, **kwargs)

    logger.log = spy_log
    wrapped = LLMLoggingMiddleware(json_app(200, {"model": "m"}), logger=logger)

    async def go():
        async def send(message):
            order.append(message["type"])

        scope = {"type": "http", "method": "POST", "path": "/v1/chat/completions"}
        scope["headers"] = []
        pending = [{"type": "http.request", "body": b"{}", "more_body": False}]

        async def receive():
            return pending.pop(0)

        await wrapped(scope, receive, send)

    asyncio.run(go())
    assert order == ["http.response.start", "http.response.body", "log"]


@pytest.mark.parametrize(
    "status,expected", [(429, "rate_limited"), (500, "upstream_error")]
)
def test_error_status_with_an_sse_content_type_is_still_an_error(
    logger, log_path, status, expected
):
    async def app(_scope, receive, send):
        await _read_body(receive)
        hdrs = [(b"content-type", b"text/event-stream")]
        await send({"type": "http.response.start", "status": status, "headers": hdrs})
        await send({"type": "http.response.body", "body": b"data: nope\n\n"})

    asyncio.run(drive(LLMLoggingMiddleware(app, logger=logger), body=BODY))
    rec = _one(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "error"
    assert llm["error_class"] == expected and llm["status_code"] == status


def test_get_to_an_llm_path_is_not_logged(logger, log_path):
    wrapped = LLMLoggingMiddleware(_ok_app(), logger=logger)
    asyncio.run(drive(wrapped, method="GET", path="/v1/chat/completions"))
    assert _records(logger, log_path) == []


def test_response_over_the_limit_is_relayed_unchanged_without_body_fields(
    logger, log_path
):
    raw = json.dumps({"model": "big-model", "pad": "x" * (4 * 1024 * 1024 + 10)})
    payload = raw.encode()

    async def app(_scope, receive, send):
        await _read_body(receive)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": payload})

    relayed = asyncio.run(drive(LLMLoggingMiddleware(app, logger=logger), body=BODY))
    assert relayed[1]["body"] == payload
    rec = _one(logger, log_path)
    assert rec["status"] == "success"
    assert "model_resolved" not in rec["metadata"]["llm"]


def test_app_returning_without_any_response_is_unknown_not_cancelled(logger, log_path):
    async def app(_scope, receive, _send):
        await _read_body(receive)

    asyncio.run(drive(LLMLoggingMiddleware(app, logger=logger), body=BODY))
    llm = _one(logger, log_path)["metadata"]["llm"]
    assert llm["error_class"] == "unknown"
    assert "cancelled" not in llm
