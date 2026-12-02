#!/usr/bin/env python3
"""
Send log entries to an HTTP activity-log endpoint.

Built on the library's real ``HttpLogHandler``: it POSTs ``{"entries": [...]}``
as JSON with an ``Authorization: Bearer <token>`` header, with a timeout. This
example adds a careful retry on top, in a subclass:

* retried: timeouts, connection errors, 429 and 5xx answers
* never retried: any other 4xx (a wrong token, a bad request, a missing route
  will not get better by asking again)
* every retry of one batch carries the same ``Idempotency-Key`` header

What the logger does on its own, and what you must know:

* batching: entries are buffered and sent ``batch_size`` at a time, and what is
  left goes out on ``flush()``/``close()`` (or every ``flush_interval`` seconds)
* a failed write never raises into your code; the logger prints one line to
  stderr and moves on, and that batch is dropped (the library has no disk queue)
* retries can create duplicates. A timeout does not mean the server did not
  store the batch. The Idempotency-Key only helps if the server honours it
  (the demo server does). A server that ignores it may store the batch twice,
  and a mature log API that does not dedupe will keep both copies
* retries happen inside ``write()``, so a log call that fills a batch waits for
  them: up to ``attempts`` x ``timeout_seconds`` plus the backoff sleeps
  (with the defaults below, 3 x 5 s + 0.6 s, about 15 s). Lower ``attempts`` and
  the timeout for latency-sensitive code

The token is read from the ``ACTIVITY_LOG_TOKEN`` environment variable. Set
``ACTIVITY_LOG_URL`` to your endpoint, or leave it unset to try the example
against a throwaway local server (``demo_activity_server.py``).

Run:
    python api_handler.py
"""

import asyncio
import json
import os
import secrets
import sys
import uuid
from http.client import HTTPException
from typing import Awaitable, Callable, List, Tuple
from urllib.error import HTTPError
from urllib.request import (
    Request as UrlRequest,
    urlopen,
)

from demo_activity_server import DemoActivityServer

from crew_logger import (
    CrewLogger,
    HttpLogConfig,
    HttpLogHandler,
    LogEntry,
    LogLevel,
    MultiHandlerLogConfig,
)

# A made-up value. Never put a real key in an example.
FAKE_API_KEY = "demo-key-not-real-123"  # pragma: allowlist secret


def is_retryable_status(status: int) -> bool:
    """Only throttling and server errors are worth another try."""
    return status == 429 or status >= 500


class RetryingHttpLogHandler(HttpLogHandler):
    """``HttpLogHandler`` with a bounded, status-aware retry."""

    def __init__(
        self,
        config: HttpLogConfig,
        attempts: int = 3,
        backoff_seconds: float = 0.2,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        super().__init__(config)
        self.attempts = attempts
        self.backoff_seconds = backoff_seconds
        self.sleep = sleep  # replaceable, so a test can see the waits

    def _send(self, entries: List[LogEntry], idempotency_key: str) -> Tuple[bool, bool]:
        """One POST. Returns (delivered, worth_retrying)."""
        cfg = self.config  # an HttpLogConfig
        docs = []
        for entry in entries:
            doc = entry.to_dict()  # redacted
            doc["app_name"] = cfg.service_name
            docs.append(doc)
        request = UrlRequest(
            cfg.endpoint_url,
            data=json.dumps({"entries": docs}, default=str).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {cfg.api_key}",
                "Idempotency-Key": idempotency_key,  # same for every retry
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=cfg.timeout_seconds) as response:
                return response.status < 300, False
        except HTTPError as exc:  # an answer from the server: look at the status
            return False, is_retryable_status(exc.code)
        except (OSError, HTTPException):  # timeout, refused, reset: try again
            return False, True

    async def write(self, entries: List[LogEntry]) -> bool:
        if not entries:
            return True
        key = str(uuid.uuid4())  # one key per batch, reused by its retries
        loop = asyncio.get_running_loop()
        for attempt in range(1, self.attempts + 1):
            delivered, retryable = await loop.run_in_executor(
                self._executor, self._send, entries, key
            )
            if delivered:
                return True
            if not retryable:
                break
            if attempt < self.attempts:
                await self.sleep(self.backoff_seconds * 2 ** (attempt - 1))
        print(
            f"[api_handler] gave up on {len(entries)} entries",
            file=sys.stderr,
        )
        return False


def build_logger(
    url: str, token: str, timeout_seconds: int = 5, attempts: int = 3
) -> CrewLogger:
    """A logger whose only output is the HTTP endpoint."""
    # batch_size is the logger's own setting: send every 3 entries.
    config = MultiHandlerLogConfig(handlers=[], level=LogLevel.INFO, batch_size=3)
    logger = CrewLogger(config, app_name="shop")
    http_config = HttpLogConfig(
        level=LogLevel.INFO,
        endpoint_url=url,
        api_key=token,  # sent as the bearer token; never logged or printed
        service_name="shop",
        timeout_seconds=timeout_seconds,  # per request, in seconds
    )
    logger.handlers.append(RetryingHttpLogHandler(http_config, attempts=attempts))
    return logger


async def send_demo_entries(logger: CrewLogger) -> None:
    for number in range(1, 7):
        await logger.info(f"order {number} paid", action="charge", duration_ms=100)
    # The key is hidden by name before the entry leaves the process.
    await logger.info("calling payments", action="charge", api_key=FAKE_API_KEY)
    await logger.close()  # sends the last partial batch


async def main(url: str, token_env: str = "ACTIVITY_LOG_TOKEN") -> None:
    token = os.environ[token_env]  # KeyError if unset: fail loudly at start-up
    await send_demo_entries(build_logger(url, token))


if __name__ == "__main__":
    if os.environ.get("ACTIVITY_LOG_URL"):
        asyncio.run(main(os.environ["ACTIVITY_LOG_URL"]))
    else:
        # No endpoint given: use a local server that fails its first request.
        os.environ.setdefault("ACTIVITY_LOG_TOKEN", secrets.token_hex(8))
        with DemoActivityServer(os.environ["ACTIVITY_LOG_TOKEN"], script=[503]) as srv:
            asyncio.run(main(srv.url))
            for request in srv.requests:
                print(
                    f"server saw {len(request['entries'])} entries -> {request['status']}"
                )
