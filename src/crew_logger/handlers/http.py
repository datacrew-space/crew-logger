"""HTTP log handler for crew-logger.

Ships log batches to any crew-logger-compatible ingest endpoint
(e.g. POST /api/v1/logs on your log server).  Services use this
handler so they don't need MongoDB credentials — they only need
an endpoint URL and an API token.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
from dataclasses import dataclass, field
from http.client import HTTPException
from typing import Any, Dict, List
from urllib.request import (
    Request as UrlRequest,
    urlopen,
)

from ..client.models import LogEntry
from ..configs.base import LogConfig
from .base import LogHandler, render_each


@dataclass
class HttpLogConfig(LogConfig):
    """Configuration for the HTTP ingest handler."""

    output_mode: str = "cloud"
    endpoint_url: str = ""
    api_key: str = field(default="", repr=False)
    service_name: str = "unknown"
    timeout_seconds: int = 5

    def validate_config(self) -> bool:
        if not self.endpoint_url:
            raise ValueError("HttpLogConfig requires endpoint_url")
        if not self.api_key:
            raise ValueError("HttpLogConfig requires api_key")
        return True

    def to_platform_config(self) -> Dict[str, Any]:
        return {
            "endpoint_url": self.endpoint_url,
            "service_name": self.service_name,
        }


class HttpLogHandler(LogHandler):
    """Ships LogEntry batches to a crew-logger HTTP ingest endpoint.

    Usage::

        from crew_logger.handlers.http import HttpLogConfig, HttpLogHandler

        config = HttpLogConfig(
            endpoint_url="https://logs.example.com/api/v1/logs",
            api_key="your-api-key",
            service_name="my-app",
        )
        handler = HttpLogHandler(config)
        base_logger.handlers.append(handler)
    """

    def __init__(self, config: HttpLogConfig) -> None:
        super().__init__(config)
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)

    def _post_sync(self, entries: List[LogEntry]) -> bool:
        cfg: HttpLogConfig = self.config  # type: ignore[assignment]

        def render(entry: LogEntry) -> Dict[str, Any]:
            doc = entry.to_dict()
            doc["app_name"] = cfg.service_name
            json.dumps(doc, default=str)  # fail here, for this entry only
            return doc

        rendered, _ = render_each(self, entries, render)
        if not rendered:
            return False
        docs = [doc for _, doc in rendered]
        payload = json.dumps({"entries": docs}, default=str).encode()
        req = UrlRequest(
            cfg.endpoint_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {cfg.api_key}",
            },
            method="POST",
        )
        try:
            with urlopen(req, timeout=cfg.timeout_seconds) as resp:
                return resp.status < 300
        # URLError subclasses OSError; HTTPException (IncompleteRead,
        # BadStatusLine, ...) subclasses Exception directly, so it needs naming.
        # A genuine bug still propagates to Logger, which degrades to stderr.
        except (OSError, HTTPException, ValueError):
            return False

    async def write(self, entries: List[LogEntry]) -> bool:
        if not entries:
            return True
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._post_sync, entries)

    def after_fork(self) -> None:
        """The parent's worker thread does not exist in the child."""
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)

    def write_blocking(self, entries: List[LogEntry]) -> bool:
        """POST now, on the calling thread (used at interpreter exit)."""
        if not entries:
            return True
        return self._post_sync(entries)

    async def flush(self) -> bool:
        return True

    async def close(self) -> None:
        self._executor.shutdown(wait=False)
