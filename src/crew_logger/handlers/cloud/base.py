from abc import abstractmethod
from typing import Any, List

from ...client.exceptions import LogWriteError
from ...client.models import LogEntry
from ..base import LogHandler


class CloudHandler(LogHandler):
    """Base class for cloud log handlers"""

    def __init__(self, config: Any) -> None:
        super().__init__(config)
        self.cloud_config = config.to_platform_config()
        config.validate_config()

    @abstractmethod
    async def _send_to_cloud(self, entries: List[LogEntry]) -> bool:
        """Send entries to cloud provider"""

    async def write(self, entries: List[LogEntry]) -> bool:
        """Write entries to cloud provider"""
        try:
            return await self._send_to_cloud(entries)
        # Deliberate boundary translation: subclasses wrap third-party SDKs
        # (datadog, langsmith) whose exception types are not ours to enumerate.
        except Exception as e:
            raise LogWriteError(f"Error sending logs to cloud provider: {e}") from e

    async def flush(self) -> bool:
        """Cloud handlers may need batching, implement in subclasses"""
        return True
