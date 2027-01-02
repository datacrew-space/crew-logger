"""Safe, structured logging for OpenAI-compatible LLM calls.

One record per call, emitted once, built from a fixed whitelist of scalar fields.
Message content, tool arguments, raw bodies, headers, API keys, upstream response
text and URL query strings are never read into a record: request and response
objects are inspected for specific keys only, never copied wholesale, and any
string that is logged passes a validator first.

Works for the client side (code calling an endpoint) and the server side (a
gateway relaying a request), for non-streaming and streaming calls, including
errors that occur mid-stream and raw SSE bytes. It is SDK-agnostic: it reads
dicts or attributes and imports neither ``openai`` nor ``httpx``.

Usage::

    async with LLMCall(logger, source="gateway", request=payload, url=url) as call:
        response = await upstream(payload)
        call.observe(response)          # usage, finish reason, resolved model

    call = LLMCall(logger, source="gateway", request=payload)
    async for chunk in call.track_stream(upstream_stream):   # dicts or bytes
        yield chunk                      # the record is written when the stream ends

The record lives under ``metadata["llm"]``; the conversation key goes in the
existing ``session_id`` field.
"""

__all__ = [
    "ERROR_CLASSES",
    "LLMCall",
    "SSEUsageSniffer",
    "adopt_trace_id",
    "classify_llm_error",
    "describe_request",
    "describe_response",
    "resolve_conversation_id",
    "resolve_source",
]

import asyncio
import json
import re
import time
from typing import Any, AsyncIterator, Dict, Mapping, Optional

from . import trace_backend
from .client.enums import LogLevel
from .client.models import Correlation, HTTPDetails, correlation_manager
from .logger import get_logger
from .safe import strip_url

# --- validators ---------------------------------------------------------------

_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9._:/@+-]{1,128}$")
_SAFE_SOURCE = re.compile(r"^[A-Za-z0-9._:/-]{1,64}$")
_SAFE_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

SOURCE_HEADER = "X-LLM-Source"
TRACE_HEADER = "X-Trace-Id"
CONVERSATION_HEADERS = (
    "X-Claude-Code-Session-Id",
    "X-Conversation-Id",
    "X-Session-Id",
)
_SNIFFER_BUFFER_LIMIT = 65_536
_SNIFFER_LINE_LIMIT = 16_384  # longer data lines are counted, not parsed


def _valid(value: Any, pattern: "re.Pattern[str]") -> Optional[str]:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key)
    return getattr(obj, key, None)


def _first(seq: Any) -> Any:
    if isinstance(seq, (list, tuple)) and seq:
        return seq[0]
    return None


# --- request / response whitelists ---------------------------------------------


def describe_request(payload: Any) -> Dict[str, Any]:
    """Safe scalars from a chat/embeddings/messages request. Never copies content."""
    out: Dict[str, Any] = {}
    model = _valid(_get(payload, "model"), _SAFE_TOKEN)
    if model:
        out["model_requested"] = model
    stream = _get(payload, "stream")
    if isinstance(stream, bool):
        out["stream"] = stream
    messages = _get(payload, "messages")
    if isinstance(messages, (list, tuple)):
        out["message_count"] = len(messages)
    tools = _get(payload, "tools")
    if isinstance(tools, (list, tuple)):
        out["tool_count"] = len(tools)
    max_tokens = _int(_get(payload, "max_tokens"))
    if max_tokens is None:
        max_tokens = _int(_get(payload, "max_completion_tokens"))
    if max_tokens is not None:
        out["max_tokens"] = max_tokens
    temperature = _number(_get(payload, "temperature"))
    if temperature is not None:
        out["temperature"] = temperature
    return out


def _usage(usage: Any, out: Dict[str, Any]) -> None:
    if usage is None:
        return
    prompt = _int(_get(usage, "prompt_tokens"))
    if prompt is None:
        prompt = _int(_get(usage, "input_tokens"))
    completion = _int(_get(usage, "completion_tokens"))
    if completion is None:
        completion = _int(_get(usage, "output_tokens"))
    total = _int(_get(usage, "total_tokens"))
    if prompt is not None:
        out["prompt_tokens"] = prompt
    if completion is not None:
        out["completion_tokens"] = completion
    if total is not None:
        out["total_tokens"] = total


def describe_response(obj: Any) -> Dict[str, Any]:
    """Safe scalars from a response or stream chunk (OpenAI and Anthropic shapes).

    Reads usage counters, the finish/stop reason and the resolved model. Only keys
    that are present are returned, so a chunk without usage never resets counts.
    """
    out: Dict[str, Any] = {}
    kind = _get(obj, "type")
    source = obj
    if kind == "message_start":  # Anthropic stream: usage/model live under message
        source = _get(obj, "message") or {}
    model = _valid(_get(source, "model"), _SAFE_TOKEN)
    if model:
        out["model_resolved"] = model
    _usage(_get(source, "usage"), out)
    reason = _get(_first(_get(obj, "choices")), "finish_reason")
    if reason is None:
        reason = _get(obj, "stop_reason")
    if reason is None:
        reason = _get(_get(obj, "delta"), "stop_reason")
    reason = _valid(reason, _SAFE_TOKEN)
    if reason:
        out["finish_reason"] = reason
    return out


# --- failure classification ------------------------------------------------------

ERROR_CLASSES = (
    "rate_limited",
    "invalid_message_order",
    "context_length_exceeded",
    "upstream_disconnect",
    "timeout",
    "cancelled",
    "bad_request",
    "upstream_error",
    "unknown",
)
_WARNING_CLASSES = frozenset(
    {
        "rate_limited",
        "invalid_message_order",
        "context_length_exceeded",
        "cancelled",
        "bad_request",
    }
)
_DISCONNECT_TYPES = (
    "remoteprotocolerror",
    "readerror",
    "connecterror",
    "connectionreset",
    "connectionerror",
    "incompleteread",
    "serverdisconnected",
    "apiconnectionerror",
    "closedresourceerror",
    "brokenpipe",
)


def classify_llm_error(
    status_code: Optional[int] = None,
    error_type: Optional[str] = None,
    text: Optional[str] = None,
) -> str:
    """Map a failure to a stable class. ``text`` is read here and never stored."""
    etype = (error_type or "").lower()
    low = (text or "").lower()
    if etype in ("cancellederror", "generatorexit"):
        return "cancelled"
    if "system message must be at the beginning" in low:
        return "invalid_message_order"
    if "exceeds the available context size" in low or "context_length_exceeded" in low:
        return "context_length_exceeded"
    if status_code == 429 or "too many requests" in low:
        return "rate_limited"
    if "timeout" in etype or "timed out" in low:
        return "timeout"
    if "disconnect" in low or any(t in etype for t in _DISCONNECT_TYPES):
        return "upstream_disconnect"
    if isinstance(status_code, int):
        if status_code >= 500:
            return "upstream_error"
        if status_code >= 400:
            return "bad_request"
    return "unknown"


def _status_of(exc: BaseException) -> Optional[int]:
    status = _int(getattr(exc, "status_code", None))
    if status is None:
        status = _int(getattr(getattr(exc, "response", None), "status_code", None))
    return status


# --- correlation helpers -------------------------------------------------------------


def _lower(headers: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    return {str(k).lower(): v for k, v in (headers or {}).items()}


def resolve_conversation_id(
    headers: Optional[Mapping[str, Any]] = None,
    metadata: Optional[Mapping[str, Any]] = None,
) -> Optional[str]:
    """Conversation key from headers, then ``metadata.user_id`` JSON, else ``None``.

    Order: ``X-Claude-Code-Session-Id``, the ``session_id`` inside the JSON string
    ``metadata.user_id`` (Claude Code), ``X-Conversation-Id``, ``X-Session-Id``.
    The OpenAI ``user`` field is deliberately ignored (some clients send a constant).
    """
    low = _lower(headers)
    found = _valid(low.get(CONVERSATION_HEADERS[0].lower()), _SAFE_ID)
    if found:
        return found
    user_id = _get(metadata, "user_id") if metadata is not None else None
    if isinstance(user_id, str):
        try:
            parsed = json.loads(user_id)
        except ValueError:
            parsed = None
        found = _valid(_get(parsed, "session_id") if parsed else None, _SAFE_ID)
        if found:
            return found
    for name in CONVERSATION_HEADERS[1:]:
        found = _valid(low.get(name.lower()), _SAFE_ID)
        if found:
            return found
    return None


def resolve_source(
    headers: Optional[Mapping[str, Any]] = None,
    explicit: Optional[str] = None,
    header: str = SOURCE_HEADER,
) -> Optional[str]:
    """Source label (a provider-style namespace such as ``gateway``), else ``None``."""
    return _valid(explicit, _SAFE_SOURCE) or _valid(
        _lower(headers).get(header.lower()), _SAFE_SOURCE
    )


def adopt_trace_id(value: Optional[str] = None) -> str:
    """Make a valid inbound trace id the trace root; mint one otherwise. Returns it."""
    trace_id = _valid(value, _SAFE_ID) or correlation_manager.generate_trace_id()
    correlation_manager.start_request(parent_trace_id=trace_id)
    return trace_id


# --- SSE sniffer ----------------------------------------------------------------------


class SSEUsageSniffer:
    """Reads usage and finish reason from raw SSE bytes; stores nothing else.

    Keeps only a bounded partial-line buffer. ``data:`` lines are parsed in memory
    and handed to :meth:`LLMCall.observe`; everything else is discarded.
    """

    def __init__(self, call: "LLMCall") -> None:
        self._call = call
        self._buffer = b""
        self._finished = False

    @property
    def finished(self) -> bool:
        """True once ``[DONE]``, ``message_stop`` or a finish reason has been seen.

        Lets a caller that closes a stream right after the terminal event (the
        ``openai`` SDK stops reading at ``[DONE]``) tell that apart from an abort.
        """
        return self._finished

    @property
    def buffered_bytes(self) -> int:
        return len(self._buffer)

    def feed(self, data: Any) -> None:
        if isinstance(data, str):
            data = data.encode("utf-8", "replace")
        self._buffer += bytes(data)
        *lines, self._buffer = self._buffer.split(b"\n")
        if len(self._buffer) > _SNIFFER_BUFFER_LIMIT:
            self._buffer = b""
        for line in lines:
            self._line(line.strip())

    def _line(self, line: bytes) -> None:
        if not line.startswith(b"data:"):
            return
        body = line[5:].strip()
        if body == b"[DONE]":
            self._finished = True
            return
        if not body:
            return
        self._call.chunk()
        if len(body) > _SNIFFER_LINE_LIMIT:
            return
        try:
            parsed = json.loads(body)
        except (ValueError, RecursionError):
            # Malformed or pathologically nested: logging must never break the relay.
            return
        self._call.observe(parsed)
        if _get(
            parsed, "type"
        ) == "message_stop" or "finish_reason" in describe_response(parsed):
            self._finished = True


# --- the call -----------------------------------------------------------------------------


class LLMCall:
    """Lifecycle of one LLM call; emits exactly one record on :meth:`finish`."""

    def __init__(
        self,
        logger: Any = None,
        *,
        endpoint: str = "chat.completions",
        source: Optional[str] = None,
        request: Any = None,
        model: Optional[str] = None,
        stream: Optional[bool] = None,
        backend: Optional[str] = None,
        conversation_id: Optional[str] = None,
        url: Optional[str] = None,
        method: str = "POST",
    ) -> None:
        self._logger = logger
        self._endpoint = endpoint
        self._url = strip_url(url) if isinstance(url, str) and url else None
        self._method = method
        self._conversation_id = _valid(conversation_id, _SAFE_ID)
        self._start = time.monotonic()
        self._ttfb_ms: Optional[int] = None
        self._chunks = 0
        self._status_code: Optional[int] = None
        self._cancelled = False
        self._done = False
        self._fields: Dict[str, Any] = {}
        label = _valid(source, _SAFE_SOURCE)
        if label:
            self._fields["source"] = label
        self._fields.update(describe_request(request) if request is not None else {})
        requested = _valid(model, _SAFE_TOKEN)
        if requested:
            self._fields["model_requested"] = requested
        if isinstance(stream, bool):
            self._fields["stream"] = stream
        self.set_resolved(backend=backend)
        self._step = trace_backend.start_model_step(endpoint)

    # -- observations ---------------------------------------------------------

    def _elapsed_ms(self) -> int:
        return int((time.monotonic() - self._start) * 1000)

    def first_byte(self) -> None:
        if self._ttfb_ms is None:
            self._ttfb_ms = self._elapsed_ms()

    def chunk(self) -> None:
        self.first_byte()
        self._chunks += 1

    def observe(self, obj: Any) -> None:
        """Merge usage, finish reason and resolved model from a response or chunk."""
        self._fields.update(describe_response(obj))

    def set_resolved(
        self, model: Optional[str] = None, backend: Optional[str] = None
    ) -> None:
        model = _valid(model, _SAFE_TOKEN)
        if model:
            self._fields["model_resolved"] = model
        backend = _valid(backend, _SAFE_TOKEN)
        if backend:
            self._fields["backend"] = backend

    def set_usage(
        self,
        prompt_tokens: Optional[int] = None,
        completion_tokens: Optional[int] = None,
    ) -> None:
        _usage(
            {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
            self._fields,
        )

    def set_conversation_id(self, conversation_id: Optional[str]) -> None:
        """Set the conversation key once known; invalid or empty values are ignored."""
        found = _valid(conversation_id, _SAFE_ID)
        if found:
            self._conversation_id = found

    def set_request(self, payload: Any) -> None:
        """Add the whitelisted request fields once the body is known."""
        self._fields.update(describe_request(payload))

    def set_source(self, source: Optional[str]) -> None:
        """Set the source label (for example an adapter name); invalid values are ignored."""
        label = _valid(source, _SAFE_SOURCE)
        if label:
            self._fields["source"] = label

    def set_status_code(self, status_code: Optional[int]) -> None:
        self._status_code = _int(status_code)

    def cancelled(self) -> None:
        self._cancelled = True

    # -- emission ---------------------------------------------------------------

    def _record(
        self,
        exc: Optional[BaseException],
        error_text: Optional[str],
    ) -> Dict[str, Any]:
        llm = dict(self._fields)
        if self._ttfb_ms is not None:
            llm["ttfb_ms"] = self._ttfb_ms
        if self._chunks:
            llm["chunk_count"] = self._chunks
        status_code = self._status_code
        error_class: Optional[str] = None
        if exc is not None or self._cancelled or error_text is not None:
            error_type = type(exc).__name__ if exc is not None else None
            if exc is not None and status_code is None:
                status_code = _status_of(exc)
            text = (
                error_text
                if error_text is not None
                else (str(exc) if exc is not None else None)
            )
            if self._cancelled:
                error_class = "cancelled"
                llm["cancelled"] = True
            else:
                error_class = classify_llm_error(status_code, error_type, text)
            llm["error_class"] = error_class
            if error_type:
                llm["error_type"] = error_type
        if status_code is not None:
            llm["status_code"] = status_code
        llm["endpoint"] = self._endpoint
        failed = error_class is not None
        level = LogLevel.INFO
        if failed:
            level = (
                LogLevel.WARNING if error_class in _WARNING_CLASSES else LogLevel.ERROR
            )
        context: Dict[str, Any] = {
            "action": f"llm.{self._endpoint}",
            "level_name": "llm",
            "status": "error" if failed else "success",
            "duration_ms": self._elapsed_ms(),
            "metadata": {"llm": llm},
        }
        self._end_step(llm, context)
        if self._conversation_id:
            context["session_id"] = self._conversation_id
        if self._url or status_code is not None:
            context["http_details"] = HTTPDetails(
                method=self._method, url=self._url, status_code=status_code
            )
        message = (
            f"llm {self._endpoint} failed: {error_class}"
            if failed
            else f"llm {self._endpoint} completed"
        )
        return {"level": level, "message": message, "context": context}

    def _end_step(self, llm: Dict[str, Any], context: Dict[str, Any]) -> None:
        """Record the same facts on the trace's step, and give the log line its ids."""
        if self._step:
            self._step.finish(llm, llm.get("error_type") or llm.get("error_class"))
            context["correlation"] = Correlation(*self._step.ids)

    async def finish(
        self,
        exc: Optional[BaseException] = None,
        error_text: Optional[str] = None,
    ) -> None:
        """Emit the record (once). ``error_text`` is used for classification only."""
        if self._done:
            return
        self._done = True
        rec = self._record(exc, error_text)
        logger = self._logger if self._logger is not None else get_logger()
        await logger.log(rec["level"], rec["message"], **rec["context"])

    def finish_sync(
        self,
        exc: Optional[BaseException] = None,
        error_text: Optional[str] = None,
    ) -> None:
        """Synchronous :meth:`finish` (uses the logger's ``log_sync``)."""
        if self._done:
            return
        self._done = True
        rec = self._record(exc, error_text)
        logger = self._logger if self._logger is not None else get_logger()
        logger.log_sync(rec["level"], rec["message"], **rec["context"])

    # -- context managers -----------------------------------------------------------

    async def __aenter__(self) -> "LLMCall":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if isinstance(exc, asyncio.CancelledError):
            self._cancelled = True
        await self.finish(exc)

    def __enter__(self) -> "LLMCall":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.finish_sync(exc)

    # -- streaming --------------------------------------------------------------------

    async def track_stream(self, stream: Any) -> AsyncIterator[Any]:
        """Pass a stream through untouched while recording it.

        Items may be parsed chunks (dicts or objects) or raw bytes/str SSE data.
        The record is written when the stream ends, fails, or is closed early
        (recorded as ``cancelled``). Exceptions propagate unchanged.

        A consumer that leaves ``async for`` with ``break`` must close the
        generator (``contextlib.aclosing``) or call :meth:`finish`; otherwise the
        record is only written when the generator is garbage-collected.
        """
        sniffer = SSEUsageSniffer(self)
        failure: Optional[BaseException] = None
        try:
            async for item in stream:
                if isinstance(item, (bytes, bytearray, str)):
                    self.first_byte()
                    sniffer.feed(item)
                else:
                    self.chunk()
                    self.observe(item)
                yield item
        except (asyncio.CancelledError, GeneratorExit):
            self._cancelled = True
            raise
        except Exception as exc:
            failure = exc
            raise
        finally:
            if self._cancelled:
                self.finish_sync()
            else:
                await self.finish(failure)
