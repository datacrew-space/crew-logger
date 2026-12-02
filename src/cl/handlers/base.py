from abc import ABC, abstractmethod
from typing import List

from ..client.models import LogEntry
from ..configs.base import LogConfig


class LogHandler(ABC):
    """Base class for log handlers"""

    def __init__(self, config: LogConfig):
        self.config = config

    @abstractmethod
    async def write(self, entries: List[LogEntry]) -> bool:
        """Write log entries to destination"""

    @abstractmethod
    async def flush(self) -> bool:
        """Flush any buffered entries"""

    async def close(self) -> None:  # noqa: B027
        """Clean up resources.

        Deliberately concrete and empty: closing is an optional hook, so a
        handler with nothing to release does not have to implement it. Making
        it abstract would break every such subclass.
        """
