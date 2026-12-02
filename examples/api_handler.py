#!/usr/bin/env python3
"""
Send log entries to an HTTP activity-log endpoint.

Uses the library's real ``HttpLogHandler``. It POSTs ``{"entries": [...]}`` as
JSON with an ``Authorization: Bearer <token>`` header, in batches, with a
timeout, and treats any non-2xx answer, timeout or connection error as a failed
write. This example adds one thing on top: a bounded retry, so a short outage
does not lose the batch.

What the logger does on its own, and what you must know:

* batching: entries are buffered and sent ``batch_size`` at a time, and what is
  left goes out on ``flush()``/``close()`` (or every ``flush_interval`` seconds)
* a failed write never raises into your code; the logger prints one line to
  stderr and moves on, and that batch is dropped (the library has no disk queue)
* retries happen inside ``write()``, so a log call that fills a batch waits for
  them. Keep ``attempts`` and ``backoff_seconds`` small
* the base handler reports only ok / not ok, so a 401 is retried like a 503

The token is read from the ``ACTIVITY_LOG_TOKEN`` environment variable. Set
``ACTIVITY_LOG_URL`` to your endpoint, or leave it unset to try the example
against a throwaway local server (``demo_activity_server.py``).

Run:
    python api_handler.py
"""

import asyncio
import os
import secrets
import sys
from typing import List

from demo_activity_server import DemoActivityServer

from cl import (
    CrewLogger,
    HttpLogConfig,
    HttpLogHandler,
    LogEntry,
    LogLevel,
    MultiHandlerLogConfig,
)

# A made-up value. Never put a real key in an example.
FAKE_API_KEY = "demo-key-not-real-123"  # pragma: allowlist secret


class RetryingHttpLogHandler(HttpLogHandler):
    """``HttpLogHandler`` that tries a failed batch a few times before giving up."""

    def __init__(
        self, config: HttpLogConfig, attempts: int = 3, backoff_seconds: float = 0.2
    ) -> None:
        super().__init__(config)
        self.attempts = attempts
        self.backoff_seconds = backoff_seconds

    async def write(self, entries: List[LogEntry]) -> bool:
        for attempt in range(1, self.attempts + 1):
            if await super().write(entries):
                return True
            if attempt < self.attempts:
                await asyncio.sleep(self.backoff_seconds * 2 ** (attempt - 1))
        print(
            f"[api_handler] gave up on {len(entries)} entries after "
            f"{self.attempts} attempts",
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
