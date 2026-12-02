from typing import Any, List

from ...client.models import LogEntry
from .base import CloudHandler

_NOT_IMPLEMENTED_MSG = (
    "Azure Log Analytics logging is not implemented yet. Configure a console, "
    "file, Datadog, or LangSmith handler instead, or contribute an implementation."
)


class AzureLogAnalyticsHandler(CloudHandler):
    """Azure Log Analytics handler (not implemented).

    Raises ``NotImplementedError`` on construction so that misconfiguring a
    logger with ``cloud_provider="azure"`` fails loudly instead of silently
    discarding every log entry.
    """

    def __init__(self, config: Any) -> None:
        raise NotImplementedError(_NOT_IMPLEMENTED_MSG)

    async def _send_to_cloud(self, entries: List[LogEntry]) -> bool:
        raise NotImplementedError(_NOT_IMPLEMENTED_MSG)
