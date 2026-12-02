"""LLM-call logging: the record that reaches the logger.

One seam: a real ``CrewLogger`` writing JSON to a temp file. Every test reads the
serialized records back, so what is asserted is what a consumer would see.
"""

import asyncio
import json

import pytest

from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
from crew_logger.llm import (
    LLMCall,
    SSEUsageSniffer,
    adopt_trace_id,
    classify_llm_error,
    describe_request,
    describe_response,
    resolve_conversation_id,
    resolve_source,
)

SECRET_PROMPT = "PROMPT-SECRET-do-not-log"
SECRET_TOOL_ARG = "TOOLARG-SECRET"
SECRET_KEY = "sk-KEY-SECRET-123"
SECRET_QUERY = "sig=QUERYSECRET"
SECRET_RESPONSE = "RESPONSE-SECRET-text"
SECRET_ERROR = "ERRTEXT-SECRET"

REQUEST = {
    "model": "house",
    "stream": True,
    "temperature": 0.2,
    "max_tokens": 64,
    "messages": [
        {"role": "system", "content": SECRET_PROMPT},
        {"role": "user", "content": SECRET_PROMPT},
    ],
    "tools": [
        {
            "type": "function",
            "function": {"name": "f", "parameters": {"arg": SECRET_TOOL_ARG}},
        }
    ],
    "api_key": SECRET_KEY,
}
SECRETS = (
    SECRET_PROMPT,
    SECRET_TOOL_ARG,
    SECRET_KEY,
    SECRET_QUERY,
    SECRET_RESPONSE,
    SECRET_ERROR,
)


class UpstreamError(Exception):
    def __init__(self, status_code, text=SECRET_ERROR):
        super().__init__(text)
        self.status_code = status_code


@pytest.fixture
def log_path(tmp_path):
    return tmp_path / "llm.log"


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
        "llm_test",
    )


def _records(logger, log_path):
    asyncio.run(logger.flush())
    text = log_path.read_text() if log_path.exists() else ""
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _call(logger, **kw):
    defaults = {
        "endpoint": "chat.completions",
        "source": "gateway",
        "request": REQUEST,
        "url": "http://upstream-llm:8080/v1/chat/completions?" + SECRET_QUERY,
    }
    defaults.update(kw)
    return LLMCall(logger, **defaults)


def _assert_clean(logger, log_path):
    asyncio.run(logger.flush())
    raw = log_path.read_text()
    for secret in SECRETS:
        assert secret not in raw


# --- request / response description (whitelist) -----------------------------


def test_describe_request_keeps_only_safe_scalars():
    d = describe_request(REQUEST)
    assert d == {
        "model_requested": "house",
        "stream": True,
        "message_count": 2,
        "tool_count": 1,
        "max_tokens": 64,
        "temperature": 0.2,
    }


def test_describe_request_drops_hostile_model_string():
    assert "model_requested" not in describe_request({"model": "x\nINJECT " * 40})


def test_describe_response_openai_and_anthropic_spellings():
    oa = {
        "model": "qwen3.8-27b",
        "choices": [{"finish_reason": "stop", "message": {"content": SECRET_RESPONSE}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    assert describe_response(oa) == {
        "model_resolved": "qwen3.8-27b",
        "finish_reason": "stop",
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
    }
    an = {"stop_reason": "end_turn", "usage": {"input_tokens": 7, "output_tokens": 3}}
    assert describe_response(an) == {
        "finish_reason": "end_turn",
        "prompt_tokens": 7,
        "completion_tokens": 3,
    }


# --- non-streaming ------------------------------------------------------------


def test_success_record_has_safe_fields_and_no_secrets(logger, log_path):
    async def go():
        async with _call(logger, stream=False) as call:
            call.observe(
                {
                    "model": "qwen3.8-27b",
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": SECRET_RESPONSE},
                        }
                    ],
                    "usage": {"prompt_tokens": 9, "completion_tokens": 4},
                }
            )
            call.set_resolved(backend="gateway")
            call.set_status_code(200)

    asyncio.run(go())
    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "success"
    assert rec["action"] == "llm.chat.completions"
    assert isinstance(rec["duration_ms"], int)
    assert llm["source"] == "gateway"
    assert llm["model_requested"] == "house"
    assert llm["model_resolved"] == "qwen3.8-27b"
    assert llm["backend"] == "gateway"
    assert llm["prompt_tokens"] == 9 and llm["completion_tokens"] == 4
    assert llm["finish_reason"] == "stop"
    assert llm["message_count"] == 2
    assert rec["http_details"]["url"] == "http://upstream-llm:8080/v1/chat/completions"
    assert rec["http_details"]["status_code"] == 200
    _assert_clean(logger, log_path)


def test_absent_usage_stays_absent(logger, log_path):
    async def go():
        async with _call(logger):
            pass

    asyncio.run(go())
    (rec,) = _records(logger, log_path)
    assert "prompt_tokens" not in rec["metadata"]["llm"]


def test_upstream_error_is_classified_and_text_is_not_stored(logger, log_path):
    async def go():
        with pytest.raises(UpstreamError):
            async with _call(logger):
                raise UpstreamError(429, "Too many requests " + SECRET_ERROR)

    asyncio.run(go())
    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "error"
    assert rec["level"] == "WARNING"
    assert llm["error_class"] == "rate_limited"
    assert llm["error_type"] == "UpstreamError"
    assert llm["status_code"] == 429
    _assert_clean(logger, log_path)


def test_finish_is_idempotent(logger, log_path):
    async def go():
        call = _call(logger)
        await call.finish()
        await call.finish()

    asyncio.run(go())
    assert len(_records(logger, log_path)) == 1


def test_sync_context_manager_emits(logger, log_path):
    with _call(logger):
        pass
    assert len(_records(logger, log_path)) == 1


def test_conversation_id_lands_in_session_id(logger, log_path):
    async def go():
        async with _call(logger, conversation_id="conv-123"):
            pass

    asyncio.run(go())
    (rec,) = _records(logger, log_path)
    assert rec["session_id"] == "conv-123"


def test_hostile_source_label_is_dropped(logger, log_path):
    async def go():
        async with _call(logger, source="a b\nc"):
            pass

    asyncio.run(go())
    (rec,) = _records(logger, log_path)
    assert "source" not in rec["metadata"]["llm"]


# --- streaming ------------------------------------------------------------------


def _chunks(n_fail_after=None):
    async def gen():
        yield {"choices": [{"delta": {"content": SECRET_RESPONSE}}]}
        if n_fail_after == 1:
            raise ConnectionResetError(SECRET_ERROR)
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
        yield {
            "model": "qwen3.8-27b",
            "choices": [],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }

    return gen()


async def _drain(it):
    return [x async for x in it]


def test_stream_records_ttfb_chunks_usage_and_finish_reason(logger, log_path):
    async def go():
        call = _call(logger)
        return await _drain(call.track_stream(_chunks()))

    out = asyncio.run(go())
    assert len(out) == 3
    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "success"
    assert llm["stream"] is True
    assert llm["chunk_count"] == 3
    assert llm["ttfb_ms"] >= 0
    assert llm["prompt_tokens"] == 12 and llm["completion_tokens"] == 8
    assert llm["finish_reason"] == "stop"
    _assert_clean(logger, log_path)


def test_mid_stream_failure_is_one_error_record_and_reraises(logger, log_path):
    async def go():
        call = _call(logger)
        with pytest.raises(ConnectionResetError):
            await _drain(call.track_stream(_chunks(n_fail_after=1)))

    asyncio.run(go())
    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert rec["status"] == "error"
    assert llm["error_class"] == "upstream_disconnect"
    assert llm["chunk_count"] == 1
    assert "ttfb_ms" in llm
    _assert_clean(logger, log_path)


def test_early_close_is_cancelled_not_error(logger, log_path):
    async def go():
        call = _call(logger)
        it = call.track_stream(_chunks())
        await it.__anext__()
        await it.aclose()

    asyncio.run(go())
    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert llm["cancelled"] is True
    assert llm["error_class"] == "cancelled"
    assert rec["level"] == "WARNING"


def test_sse_bytes_split_at_arbitrary_boundaries(logger, log_path):
    sse = (
        b'data: {"choices":[{"delta":{"content":"RESPONSE-SECRET-text"}}]}\n\n'
        b'data: {"choices":[{"finish_reason":"length"}],'
        b'"usage":{"prompt_tokens":3,"completion_tokens":2}}\n\n'
        b"data: [DONE]\n\n"
    )

    async def source():
        for i in range(0, len(sse), 7):
            yield sse[i : i + 7]

    async def go():
        call = _call(logger)
        out = b"".join(await _drain(call.track_stream(source())))
        assert out == sse  # bytes pass through untouched

    asyncio.run(go())
    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert llm["chunk_count"] == 3 or llm["chunk_count"] == 2
    assert llm["finish_reason"] == "length"
    assert llm["prompt_tokens"] == 3 and llm["completion_tokens"] == 2
    _assert_clean(logger, log_path)


def test_sniffer_bounds_its_buffer():
    call = LLMCall(None)
    sniffer = SSEUsageSniffer(call)
    sniffer.feed(b"data: " + b"x" * 500_000)  # no newline, never completes
    assert sniffer.buffered_bytes <= 65_536


# --- classification of upstream failures ------------------------------------------


@pytest.mark.parametrize(
    "status,etype,text,expected",
    [
        (429, "HTTPStatusError", "Too many requests", "rate_limited"),
        (
            500,
            "HTTPStatusError",
            "System message must be at the beginning.",
            "invalid_message_order",
        ),
        (
            400,
            "BadRequestError",
            "request (140001 tokens) exceeds the available context size (131072 tokens)",
            "context_length_exceeded",
        ),
        (
            None,
            "RemoteProtocolError",
            "recovered from upstream disconnection during streaming",
            "upstream_disconnect",
        ),
        (None, "ReadTimeout", None, "timeout"),
        (502, "HTTPStatusError", None, "upstream_error"),
        (422, "HTTPStatusError", None, "bad_request"),
        (None, "CancelledError", None, "cancelled"),
        (None, "SomethingElse", None, "unknown"),
    ],
)
def test_classification(status, etype, text, expected):
    assert classify_llm_error(status, etype, text) == expected


# --- correlation helpers ------------------------------------------------------------


def test_conversation_id_from_claude_code_header():
    assert resolve_conversation_id({"X-Claude-Code-Session-Id": "abc-123"}) == "abc-123"


def test_conversation_id_from_metadata_user_id_json():
    meta = {"user_id": json.dumps({"device_id": "d", "session_id": "sess-9"})}
    assert resolve_conversation_id({}, meta) == "sess-9"


def test_constant_user_field_never_becomes_a_conversation_id():
    assert resolve_conversation_id({}, {"user": "chat-client"}) is None
    assert resolve_conversation_id({}, {"user_id": "not json"}) is None


def test_invalid_conversation_id_is_rejected():
    assert resolve_conversation_id({"X-Conversation-Id": "a b\n"}) is None


def test_resolve_source_prefers_explicit_then_header():
    assert resolve_source({"X-LLM-Source": "agent-a"}, explicit="gateway") == "gateway"
    assert resolve_source({"x-llm-source": "agent-a"}) == "agent-a"
    assert resolve_source({"X-LLM-Source": "bad value"}) is None


def test_adopt_trace_id_valid_invalid_absent():
    from crew_logger import correlation_manager

    assert adopt_trace_id("trace-abc.1") == "trace-abc.1"
    assert correlation_manager.trace_id_var.get() == "trace-abc.1"
    minted = adopt_trace_id("bad id\n")
    assert minted != "bad id\n" and minted
    assert adopt_trace_id(None)


# --- review follow-ups ---------------------------------------------------------------


def test_sniffer_survives_pathologically_nested_and_oversized_lines(logger, log_path):
    nested = b"data: " + b"[" * 100_000 + b"\n\n"
    oversized = b"data: " + b'{"x":"' + b"a" * 60_000 + b'"}\n\n'
    tail = b'data: {"usage":{"prompt_tokens":1,"completion_tokens":2}}\n\n'

    async def source():
        yield nested
        yield oversized
        yield tail

    async def go():
        call = _call(logger)
        return b"".join(await _drain(call.track_stream(source())))

    assert asyncio.run(go()) == nested + oversized + tail
    (rec,) = _records(logger, log_path)
    assert rec["status"] == "success"
    assert rec["metadata"]["llm"]["completion_tokens"] == 2


def test_plain_exception_mid_stream_is_unknown_not_a_disconnect():
    assert classify_llm_error(None, "ValueError", None) == "unknown"
    assert classify_llm_error(None, "RuntimeError", "boom") == "unknown"


def test_unrelated_exception_after_first_chunk_is_unknown(logger, log_path):
    async def source():
        yield {"choices": [{"delta": {"content": "x"}}]}
        raise ValueError("bug " + SECRET_ERROR)

    async def go():
        call = _call(logger)
        with pytest.raises(ValueError):
            await _drain(call.track_stream(source()))

    asyncio.run(go())
    (rec,) = _records(logger, log_path)
    assert rec["metadata"]["llm"]["error_class"] == "unknown"
    _assert_clean(logger, log_path)


@pytest.mark.parametrize(
    "data,expected",
    [
        (b"data: [DONE]\n\n", True),
        (b'data: {"type":"message_stop"}\n\n', True),
        (b'data: {"choices":[{"finish_reason":"stop"}]}\n\n', True),
        (b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n', False),
        (b"", False),
    ],
)
def test_sniffer_reports_whether_the_stream_finished(data, expected):
    sniffer = SSEUsageSniffer(LLMCall(None))
    sniffer.feed(data)
    assert sniffer.finished is expected


def test_set_request_and_set_source_after_construction(logger, log_path):
    call = LLMCall(logger, endpoint="chat.completions", source="header-label")
    call.set_request(REQUEST)
    call.set_source("ollama-adapter")
    call.set_source("bad label\n")  # invalid labels are ignored, not logged
    asyncio.run(call.finish())
    (rec,) = _records(logger, log_path)
    llm = rec["metadata"]["llm"]
    assert llm["source"] == "ollama-adapter"
    assert llm["model_requested"] == "house" and llm["message_count"] == 2
    _assert_clean(logger, log_path)


def test_set_conversation_id_after_construction(logger, log_path):
    call = LLMCall(logger, endpoint="chat.completions", conversation_id="from-header")
    call.set_conversation_id("from-body")
    call.set_conversation_id("bad id\n")  # invalid ids are ignored
    call.set_conversation_id(None)
    asyncio.run(call.finish())
    (rec,) = _records(logger, log_path)
    assert rec["session_id"] == "from-body"
