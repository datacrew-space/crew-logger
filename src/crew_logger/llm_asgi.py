"""ASGI middleware that logs OpenAI-compatible calls with :class:`crew_logger.llm.LLMCall`.

Wrap an ASGI app (FastAPI, Starlette, any ASGI framework) and every chat,
completions, embeddings, responses and messages POST it serves produces one safe
record, with no per-route code. Pure ASGI, no framework import: ``crew_logger`` gains no
dependency. Request and response bytes are only ever inspected for whitelisted
scalars (see :mod:`crew_logger.llm`); the response reaches the client unchanged.

The in-flight call is stored in ``scope["state"]["llm_call"]`` (Starlette's
``request.state.llm_call``); :func:`get_llm_call` fetches it so routing code can
add the resolved model, backend or adapter name.
"""

__all__ = ["LLMLoggingMiddleware", "get_llm_call"]

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable, Dict, MutableMapping, Optional

from .llm import (
    TRACE_HEADER,
    LLMCall,
    SSEUsageSniffer,
    adopt_trace_id,
    resolve_conversation_id,
    resolve_source,
)

_log = logging.getLogger(__name__)

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

_REQUEST_PARSE_LIMIT = 1024 * 1024
_RESPONSE_PARSE_LIMIT = 4 * 1024 * 1024
_STATE_KEY = "llm_call"

_ENDPOINTS = (
    ("/chat/completions", "chat.completions"),
    ("/completions", "completions"),
    ("/embeddings", "embeddings"),
    ("/responses", "responses"),
    ("/messages", "messages"),
)


def get_llm_call(scope: Scope) -> Optional[LLMCall]:
    """The in-flight :class:`LLMCall` for this request, or ``None``."""
    call = scope.get("state", {}).get(_STATE_KEY)
    return call if isinstance(call, LLMCall) else None


def _endpoint_of(scope: Scope) -> Optional[str]:
    if scope.get("method") != "POST":
        return None
    path = str(scope.get("path", "")).rstrip("/")
    for suffix, name in _ENDPOINTS:
        if path.endswith(suffix):
            return name
    return None


def _headers(scope: Scope) -> Dict[str, str]:
    return {
        k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]
    }


def _headers_of(message: Message) -> Dict[str, str]:
    return {
        k.decode("latin-1").lower(): v.decode("latin-1")
        for k, v in message.get("headers", [])
    }


class LLMLoggingMiddleware:
    """Logs OpenAI-compatible POSTs served by the wrapped ASGI app."""

    def __init__(
        self,
        app: Any,
        logger: Any = None,
        source: Optional[str] = None,
        source_header: str = "X-LLM-Source",
    ) -> None:
        self.app = app
        self._logger = logger
        self._source = source
        self._source_header = source_header

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        endpoint = _endpoint_of(scope) if scope["type"] == "http" else None
        if endpoint is None:
            await self.app(scope, receive, send)
            return
        headers = _headers(scope)
        adopt_trace_id(headers.get(TRACE_HEADER.lower()))
        call = LLMCall(
            self._logger,
            endpoint=endpoint,
            source=resolve_source(
                headers, explicit=self._source, header=self._source_header
            ),
            conversation_id=resolve_conversation_id(headers),
            url=str(scope["path"]),
        )
        scope.setdefault("state", {})[_STATE_KEY] = call
        relay = _Relay(call, headers, receive, send)
        try:
            await self.app(scope, relay.receive, relay.send)
        except BaseException as exc:
            await relay.abort(exc)
            raise
        await relay.complete()


class _Relay:
    """Wraps one request's receive/send, feeding the call from the bytes."""

    def __init__(
        self, call: LLMCall, headers: Dict[str, str], receive: Receive, send: Send
    ) -> None:
        self._call = call
        self._headers = headers
        self._receive = receive
        self._send = send
        self._request = bytearray()
        self._request_overflow = False
        self._status = 0
        self._body = bytearray()
        self._body_overflow = False
        self._sniffer: Optional[SSEUsageSniffer] = None
        self._disconnected = False
        self._error_text: Optional[str] = None

    async def receive(self) -> Message:
        message = await self._receive()
        if message["type"] == "http.request":
            self._request_overflow |= _extend(
                self._request, message.get("body", b""), _REQUEST_PARSE_LIMIT
            )
            if not message.get("more_body") and not self._request_overflow:
                self._describe_request()
        return message

    async def send(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self._status = message["status"]
            content_type = _headers_of(message).get("content-type", "")
            if content_type.startswith("text/event-stream"):
                self._sniffer = SSEUsageSniffer(self._call)
        final = False
        if message["type"] == "http.response.body":
            final = self._on_body(message)
        try:
            await self._send(message)
        except OSError:
            self._disconnected = True
            raise
        finally:
            if final:
                # Forward first: logging must never delay or break the relay.
                await self._emit(error_text=self._error_text)

    async def abort(self, exc: BaseException) -> None:
        """The app raised (or the client went away): emit the one record."""
        if self._status:
            self._call.set_status_code(self._status)
        if isinstance(exc, asyncio.CancelledError) or self._disconnected:
            if self._stream_finished():
                await self._emit()
            else:
                self._call.cancelled()
                await self._emit(exc)
            return
        await self._emit(exc)

    async def complete(self) -> None:
        """The app returned. A no-op once the response ended (``finish`` is once-only).

        Returning with a response half sent means the client left early; returning
        without sending any response is an app fault, not a cancellation.
        """
        if not self._status:
            await self._emit(error_text="")
            return
        if not self._stream_finished():
            self._call.cancelled()
        await self._emit()

    async def _emit(
        self, exc: Optional[BaseException] = None, error_text: Optional[str] = None
    ) -> None:
        """Write the record; a failing logger is reported, never raised."""
        try:
            await self._call.finish(exc, error_text=error_text)
        except Exception:  # noqa: BLE001 - logging must not break the relay
            _log.exception("llm call record could not be written")

    def _stream_finished(self) -> bool:
        return self._sniffer is not None and self._sniffer.finished

    def _describe_request(self) -> None:
        payload = _loads(bytes(self._request))
        if payload is None:
            return
        self._call.set_request(payload)
        metadata = payload.get("metadata") if isinstance(payload, dict) else None
        self._call.set_conversation_id(resolve_conversation_id(self._headers, metadata))

    def _finish_buffered(self) -> Optional[str]:
        """Observe the response; return error text (classification only).

        An error status is a failure whatever the content type, so an SSE-framed
        429 or 500 is classified like a JSON one.
        """
        if self._status < 400:
            if self._sniffer is not None or self._body_overflow:
                return None
            payload = _loads(bytes(self._body))
            if payload is not None:
                self._call.observe(payload)
            return None
        # An empty string still marks the call failed; the status classifies it.
        if self._sniffer is not None:
            return ""
        return bytes(self._body).decode("utf-8", "replace")

    def _on_body(self, message: Message) -> bool:
        """Feed one body chunk; True when it is the last (record is due)."""
        chunk = message.get("body", b"")
        self._call.first_byte()
        if self._sniffer is not None:
            self._sniffer.feed(chunk)
        else:
            self._body_overflow |= _extend(self._body, chunk, _RESPONSE_PARSE_LIMIT)
        if message.get("more_body"):
            return False
        self._call.set_status_code(self._status)
        self._error_text = self._finish_buffered()
        return True


def _extend(buffer: bytearray, chunk: bytes, limit: int) -> bool:
    """Append ``chunk`` while under ``limit``; True once the limit is exceeded."""
    if len(buffer) + len(chunk) > limit:
        buffer.clear()
        return True
    buffer.extend(chunk)
    return False


def _loads(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return None
