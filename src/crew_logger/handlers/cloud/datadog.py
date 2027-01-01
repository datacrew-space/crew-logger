import asyncio
import concurrent.futures
import json
import socket
from typing import Any, Dict, List

from ...client.enums import LogLevel
from ...client.exceptions import LogHandlerError
from ...client.models import LogEntry
from ...redaction import redact
from ..base import render_each
from .base import CloudHandler


class DatadogHandler(CloudHandler):
    """Datadog log handler using direct HTTP API"""

    def __init__(self, config: Any) -> None:
        super().__init__(config)
        self._validate_config()

    def _validate_config(self) -> None:
        """Validate Datadog configuration"""
        api_key = self.cloud_config.get("api_key")
        if not api_key:
            raise LogHandlerError("Datadog API key is required")

    def _get_hostname(self) -> str:
        """Get the actual hostname/IP address of the machine"""
        try:
            # Try to get the hostname, fallback to IP if needed
            hostname = socket.gethostname()
            # Get the IP address for more specific identification
            return socket.gethostbyname(hostname)
        except OSError:
            # socket.gaierror/herror are OSError subclasses; fall back to
            # localhost when the host cannot resolve its own name.
            return "127.0.0.1"

    def _convert_log_level(self, level: LogLevel) -> str:
        """Convert LogLevel enum to Datadog log level"""
        level_mapping = {
            LogLevel.DEBUG: "debug",
            LogLevel.INFO: "info",
            LogLevel.WARNING: "warning",
            LogLevel.ERROR: "error",
            LogLevel.CRITICAL: "critical",
        }
        return level_mapping.get(level, "info")

    def _safe_serialize(self, obj: Any) -> Any:
        """Safely serialize objects for JSON, handling complex types"""
        if obj is None:
            return None

        # Handle basic JSON-serializable types
        if isinstance(obj, (str, int, float, bool)):
            return obj

        # Handle lists
        if isinstance(obj, list):
            return [self._safe_serialize(item) for item in obj]

        # Handle dictionaries
        if isinstance(obj, dict):
            return {key: self._safe_serialize(value) for key, value in obj.items()}

        # Handle objects with to_dict method
        if hasattr(obj, "to_dict") and callable(obj.to_dict):
            try:
                return self._safe_serialize(redact(obj.to_dict()))
            # _safe_serialize's whole contract is that arbitrary caller objects
            # cannot break log emission; to_dict() is user code.
            except Exception:  # noqa: BLE001
                return str(obj)

        # Handle objects with __dict__
        if hasattr(obj, "__dict__"):
            try:
                return self._safe_serialize(redact(obj.__dict__))
            except Exception:  # noqa: BLE001  # see above: arbitrary caller objects
                return str(obj)

        # Fallback to string representation, truncated for large objects
        str_repr = str(obj)
        if len(str_repr) > 1000:
            return str_repr[:1000] + "... (truncated)"
        return str_repr

    def _send_logs_simple_api(self, entries: List[LogEntry]) -> bool:  # noqa: C901  # flat request/response branch table
        """Send logs using direct HTTP requests to Datadog"""
        try:
            import requests

            # Get configuration
            api_key = self.cloud_config.get("api_key")
            site = self.cloud_config.get("site", "datadoghq.com")

            # Determine the intake URL based on site
            if site == "datadoghq.com":
                intake_url = "https://http-intake.logs.datadoghq.com/v1/input"
            elif site.startswith("us"):
                region = site.replace(".datadoghq.com", "")
                intake_url = f"https://http-intake.logs.{region}.datadoghq.com/v1/input"
            else:
                intake_url = f"https://http-intake.logs.{site}/v1/input"

            # Convert entries to log format
            hostname = self._get_hostname()

            def build(entry: LogEntry) -> Dict[str, Any]:
                log_data: Dict[str, Any] = {
                    "id": entry.id,
                    "message": entry.message,
                    "ddsource": "crew_logger",
                    "service": self.cloud_config.get("service", "crew_logger"),
                    "hostname": hostname,
                    "status": self._convert_log_level(entry.level),
                    "ddtags": f"env:{self.cloud_config.get('env', 'production')},service:{self.cloud_config.get('service', 'crew_logger')}",
                    "timestamp": entry.timestamp,
                }

                # Every free-form field comes from the redacted snapshot, never from the
                # raw entry.
                snapshot = entry.to_dict()

                if entry.entity:
                    log_data["entity"] = self._safe_serialize(snapshot.get("entity"))

                if entry.correlation:
                    log_data["correlation"] = {
                        "trace_id": entry.correlation.trace_id,
                        "span_id": entry.correlation.span_id,
                        "parent_span_id": entry.correlation.parent_span_id,
                    }

                if entry.request_id:
                    log_data["request_id"] = entry.request_id

                if entry.session_id:
                    log_data["session_id"] = entry.session_id

                if entry.error:
                    log_data["error"] = self._safe_serialize(snapshot.get("error"))

                if entry.multi_tenant:
                    log_data["multi_tenant"] = {
                        "user_id": entry.multi_tenant.user_id,
                        "session_id": entry.multi_tenant.session_id,
                        "tenant_id": entry.multi_tenant.tenant_id,
                        "organization_id": entry.multi_tenant.organization_id,
                    }

                if entry.http_details:
                    http = snapshot.get("http_details")
                    if not isinstance(http, dict):
                        http = {}  # redaction failed closed: keep the event
                    response_body = http.get("response_body")
                    log_data["http_details"] = {
                        "method": entry.http_details.method,
                        "url": http.get("url"),
                        "status_code": entry.http_details.status_code,
                        "params": self._safe_serialize(http.get("params")),
                        "request_body": self._safe_serialize(http.get("request_body")),
                        "response_body": (
                            response_body
                            if isinstance(
                                response_body, (str, int, float, bool, type(None))
                            )
                            else str(response_body)[:500]
                        ),
                        "response_size": entry.http_details.response_size,
                    }

                if entry.event is not None:
                    log_data["event"] = self._safe_serialize(snapshot.get("event"))

                if entry.extra:
                    log_data["extra"] = self._safe_serialize(snapshot.get("extra"))

                json.dumps(log_data)  # fail here, for this entry only
                return log_data

            rendered, _ = render_each(self, entries, build)
            logs_data = [log_data for _, log_data in rendered]

            if not logs_data:
                return False

            # Send via HTTP POST
            headers = {"Content-Type": "application/json", "DD-API-KEY": api_key}
            response = requests.post(
                intake_url, json=logs_data, headers=headers, timeout=10
            )

            return response.status_code in [200, 202]

        # requests.RequestException subclasses OSError, so transport failures
        # are covered. ImportError is listed because `requests` is imported
        # inside this try and is an optional dependency -- a missing package
        # must stay a False, not become a raise at log time. Anything else is a
        # bug and should surface: CloudHandler.write translates it and Logger
        # keeps going regardless.
        except (TypeError, ValueError, OSError, ImportError):
            return False

    def write_blocking(self, entries: List[LogEntry]) -> bool:
        """Send now on the calling thread (used at interpreter exit)."""
        return bool(self._send_logs_simple_api(entries))

    async def _send_to_cloud(self, entries: List[LogEntry]) -> bool:
        """Send log entries to Datadog using direct HTTP API"""

        def submit_logs() -> Any:
            return self._send_logs_simple_api(entries)

        with concurrent.futures.ThreadPoolExecutor() as executor:
            future = executor.submit(submit_logs)
            result = await asyncio.wrap_future(future)
            return bool(result)
