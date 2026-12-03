import asyncio
from abc import ABC, abstractmethod
from typing import List

from ..client.models import LogEntry
from ..configs.base import LogConfig


class LogHandler(ABC):
    """Base class for log handlers"""

    #: True for a handler that does only quick, local writes (console, file).
    #: The logger calls ``write_blocking`` on such a handler inline, so the
    #: entry is written when a ``*_sync`` call returns. Leave it False for
    #: anything that waits on a network: those handlers are called with
    #: ``await write()``, never on the event loop's thread, from a queue.
    writes_inline: bool = False

    def __init__(self, config: LogConfig):
        self.config = config

    @abstractmethod
    async def write(self, entries: List[LogEntry]) -> bool:
        """Write log entries to destination"""

    def after_fork(self) -> None:  # noqa: B027
        """Called in a forked child. Recreate threads, sockets or executors that
        did not survive the fork. Deliberately concrete and empty."""

    def write_blocking(self, entries: List[LogEntry]) -> bool:
        """Write entries and return once they are written, without an event loop.

        Called inline for handlers with ``writes_inline = True`` and at
        interpreter exit for every handler. The default runs ``write`` to
        completion on a private loop, which is right at exit; override it with a
        plain blocking write if ``write`` depends on an executor or other
        machinery that is gone by then (see ``HttpLogHandler``).
        """
        return asyncio.run(self.write(entries))

    @abstractmethod
    async def flush(self) -> bool:
        """Flush any buffered entries"""

    async def close(self) -> None:  # noqa: B027
        """Clean up resources.

        Deliberately concrete and empty: closing is an optional hook, so a
        handler with nothing to release does not have to implement it. Making
        it abstract would break every such subclass.
        """
