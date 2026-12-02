"""A throwaway local activity-log endpoint, for the API example and its test.

It stands in for a real log service. It accepts ``POST /api/v1/logs`` with the
body ``{"entries": [...]}`` and a ``Authorization: Bearer <token>`` header, and
answers 202 with ``{"accepted": <n>}``. A wrong or missing token gets 401.

Failures can be scripted so the example can show retries and timeouts:

* ``script`` is a list of status codes returned for the first requests that carry
  a valid token (for example ``[503, 503]`` fails twice, then succeeds)
* ``delay_seconds`` makes every answer slow, to trigger the client timeout
* ``delays`` is a list of delays for the first requests only (a slow first
  answer, then fast ones)

It honours the ``Idempotency-Key`` header: a batch whose key it has already
stored is acknowledged again but not stored twice. Pass
``honour_idempotency=False`` to see what a server that ignores the key does.

It binds 127.0.0.1 on a free port and keeps everything in memory. It is a demo
tool: no TLS, no persistence, no limits.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional

LOG_PATH = "/api/v1/logs"


class DemoActivityServer:
    """Run with ``with DemoActivityServer(token) as server:``; use ``server.url``."""

    def __init__(
        self,
        token: str,
        script: Optional[List[int]] = None,
        delay_seconds: float = 0.0,
        delays: Optional[List[float]] = None,
        honour_idempotency: bool = True,
    ) -> None:
        self.token = token
        self.script = list(script or [])
        self.delay_seconds = delay_seconds
        self.delays = list(delays or [])
        self.honour_idempotency = honour_idempotency
        self._seen_keys: set = set()
        # One item per request that carried a valid token:
        # {"status": int, "entries": [...], "key": str, "stored": bool}
        self.requests: List[Dict[str, Any]] = []
        self.rejected = 0  # requests with a missing or wrong token
        self._lock = threading.Lock()
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}{LOG_PATH}"

    @property
    def accepted_entries(self) -> List[Dict[str, Any]]:
        """Entries from the requests the server answered with a 2xx."""
        with self._lock:
            return [
                entry
                for request in self.requests
                if request["status"] < 300 and request["stored"]
                for entry in request["entries"]
            ]

    def __enter__(self) -> "DemoActivityServer":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)

    def _make_handler(self) -> type:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 (name set by http.server)
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                if (
                    self.path != LOG_PATH
                    or self.headers.get("Authorization") != f"Bearer {server.token}"
                ):
                    with server._lock:
                        server.rejected += 1
                    self._reply(401, {"error": "unauthorized"})
                    return
                with server._lock:
                    delay = server.delays.pop(0) if server.delays else 0.0
                time.sleep(delay or server.delay_seconds)
                entries = json.loads(body)["entries"]
                key = self.headers.get("Idempotency-Key", "")
                with server._lock:
                    status = server.script.pop(0) if server.script else 202
                    repeat = server.honour_idempotency and key in server._seen_keys
                    stored = status < 300 and not repeat
                    if status < 300 and key:
                        server._seen_keys.add(key)
                    server.requests.append(
                        {
                            "status": status,
                            "entries": entries,
                            "key": key,
                            "stored": stored,
                        }
                    )
                self._reply(status, {"accepted": len(entries) if status < 300 else 0})

            def _reply(self, status: int, payload: Dict[str, Any]) -> None:
                data = json.dumps(payload).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # the client gave up (timeout); nothing to tell it

            def log_message(self, *_args: object) -> None:
                """Silence the default per-request stderr line."""

        return Handler
