"""httpx transports that log OpenAI-compatible calls with :class:`crew_logger.llm.LLMCall`.

Pass one to an httpx client (or to the ``openai`` SDK through ``http_client``) and
every chat, completions, embeddings, responses and messages call produces one safe
record, with no call-site changes::

    client = httpx.Client(transport=LLMLoggingTransport(source="agent-a"))
    openai_client = OpenAI(http_client=client)

Only whitelisted scalars are read from the request and response (see
:mod:`crew_logger.llm`); bodies, headers and URL query strings are never recorded, and the
bytes handed back to the caller are unchanged.

This module needs ``httpx`` (the ``llm`` extra) and is not imported by ``crew_logger``
itself. Passing ``transport=`` to an httpx client bypasses its environment proxy
settings, so pass an inner transport configured for your proxy if you need one.
"""

__all__ = ["AsyncLLMLoggingTransport", "LLMLoggingTransport"]

import json
from typing import Any, AsyncIterator, Iterator, Optional

import httpx

from .llm import LLMCall, SSEUsageSniffer, resolve_conversation_id, resolve_source

_REQUEST_PARSE_LIMIT = 1024 * 1024  # a prompt with inline images is not worth parsing
_RESPONSE_PARSE_LIMIT = 4 * 1024 * 1024

_ENDPOINTS = (
    ("/chat/completions", "chat.completions"),
    ("/completions", "completions"),
    ("/embeddings", "embeddings"),
    ("/responses", "responses"),
    ("/messages", "messages"),
)


def _endpoint_of(request: httpx.Request) -> Optional[str]:
    if request.method != "POST":
        return None
    path = request.url.path.rstrip("/")
    for suffix, name in _ENDPOINTS:
        if path.endswith(suffix):
            return name
    return None


def _is_sse(response: httpx.Response) -> bool:
    content_type = response.headers.get("content-type", "")
    return bool(content_type.startswith("text/event-stream"))


def _request_json(request: httpx.Request) -> Any:
    """The request body as parsed JSON, or ``None`` when absent, huge or invalid."""
    try:
        content = request.content
    except httpx.RequestNotRead:
        return None
    if not content or len(content) > _REQUEST_PARSE_LIMIT:
        return None
    try:
        return json.loads(content)
    except (ValueError, RecursionError):
        return None


def _start_call(
    request: httpx.Request,
    endpoint: str,
    logger: Any,
    source: Optional[str],
    source_header: str,
) -> LLMCall:
    body = _request_json(request)
    headers = request.headers
    metadata = body.get("metadata") if isinstance(body, dict) else None
    return LLMCall(
        logger,
        endpoint=endpoint,
        source=resolve_source(headers, explicit=source, header=source_header),
        conversation_id=resolve_conversation_id(headers, metadata),
        request=body if isinstance(body, dict) else None,
        url=str(request.url),
        method=request.method,
    )


class _Tap:
    """Reads usage from passing response bytes and decides how the call ended."""

    def __init__(self, call: LLMCall, status_code: int, sse: bool) -> None:
        self.call = call
        self.status_code = status_code
        self._buffer = bytearray()
        self._sniffer = SSEUsageSniffer(call) if sse else None

    def feed(self, chunk: bytes) -> None:
        self.call.first_byte()
        if self._sniffer is not None:
            self._sniffer.feed(chunk)
        elif len(self._buffer) <= _RESPONSE_PARSE_LIMIT:
            self._buffer += chunk

    def completed(self) -> Optional[str]:
        """Observe the finished body; return error text (classification only) or None."""
        self.call.set_status_code(self.status_code)
        if self._sniffer is not None and self.status_code < 400:
            return None
        oversized = len(self._buffer) > _RESPONSE_PARSE_LIMIT
        parsed = None
        if not oversized:
            try:
                parsed = json.loads(bytes(self._buffer))
            except (ValueError, RecursionError):
                parsed = None
        if self.status_code < 400:
            if parsed is not None:
                self.call.observe(parsed)
            return None
        return "" if oversized else bytes(self._buffer).decode("utf-8", "replace")

    def interrupted(self) -> None:
        self.call.set_status_code(self.status_code)

    def closed(self) -> None:
        """Settle the call when the consumer closes the stream.

        A stream closed right after its terminal event (the ``openai`` SDK stops
        reading at ``[DONE]``) finished normally; anything else was an abort. This is
        a no-op once the record has been written.
        """
        if (
            self._sniffer is not None
            and self._sniffer.finished
            and self.status_code < 400
        ):
            self.completed()
            return
        self.call.cancelled()
        self.interrupted()


class _SyncTap(httpx.SyncByteStream):
    def __init__(self, inner: Any, tap: _Tap) -> None:
        self._inner = inner
        self._tap = tap

    def __iter__(self) -> Iterator[bytes]:
        try:
            for chunk in self._inner:
                self._tap.feed(chunk)
                yield chunk
        except Exception as exc:
            self._tap.interrupted()
            self._tap.call.finish_sync(exc)
            raise
        self._tap.call.finish_sync(error_text=self._tap.completed())

    def close(self) -> None:
        self._tap.closed()
        self._tap.call.finish_sync()
        self._inner.close()


class _AsyncTap(httpx.AsyncByteStream):
    def __init__(self, inner: Any, tap: _Tap) -> None:
        self._inner = inner
        self._tap = tap

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self._inner:
                self._tap.feed(chunk)
                yield chunk
        except Exception as exc:
            self._tap.interrupted()
            await self._tap.call.finish(exc)
            raise
        await self._tap.call.finish(error_text=self._tap.completed())

    async def aclose(self) -> None:
        self._tap.closed()
        await self._tap.call.finish()
        await self._inner.aclose()


class LLMLoggingTransport(httpx.BaseTransport):
    """Sync transport that logs OpenAI-compatible calls and delegates to ``transport``."""

    def __init__(
        self,
        transport: Optional[httpx.BaseTransport] = None,
        logger: Any = None,
        source: Optional[str] = None,
        source_header: str = "X-LLM-Source",
    ) -> None:
        self._inner = transport if transport is not None else httpx.HTTPTransport()
        self._logger = logger
        self._source = source
        self._source_header = source_header

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        endpoint = _endpoint_of(request)
        if endpoint is None:
            return self._inner.handle_request(request)
        call = _start_call(
            request, endpoint, self._logger, self._source, self._source_header
        )
        try:
            response = self._inner.handle_request(request)
        except Exception as exc:
            call.finish_sync(exc)
            raise
        return httpx.Response(
            status_code=response.status_code,
            headers=response.headers,
            stream=_SyncTap(
                response.stream,
                _Tap(call, response.status_code, _is_sse(response)),
            ),
            extensions=response.extensions,
        )

    def close(self) -> None:
        self._inner.close()


class AsyncLLMLoggingTransport(httpx.AsyncBaseTransport):
    """Async transport that logs OpenAI-compatible calls and delegates to ``transport``."""

    def __init__(
        self,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        logger: Any = None,
        source: Optional[str] = None,
        source_header: str = "X-LLM-Source",
    ) -> None:
        self._inner = transport if transport is not None else httpx.AsyncHTTPTransport()
        self._logger = logger
        self._source = source
        self._source_header = source_header

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        endpoint = _endpoint_of(request)
        if endpoint is None:
            return await self._inner.handle_async_request(request)
        call = _start_call(
            request, endpoint, self._logger, self._source, self._source_header
        )
        try:
            response = await self._inner.handle_async_request(request)
        except Exception as exc:
            await call.finish(exc)
            raise
        return httpx.Response(
            status_code=response.status_code,
            headers=response.headers,
            stream=_AsyncTap(
                response.stream,
                _Tap(call, response.status_code, _is_sse(response)),
            ),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._inner.aclose()
