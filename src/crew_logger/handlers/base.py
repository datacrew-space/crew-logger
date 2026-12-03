import asyncio
import sys
from abc import ABC, abstractmethod
from typing import Callable, List, Tuple

from ..client.models import LogEntry
from ..configs.base import LogConfig


def render_each[T](
    handler: "LogHandler",
    entries: List[LogEntry],
    render: Callable[[LogEntry], T],
) -> Tuple[List[Tuple[LogEntry, T]], List[LogEntry]]:
    """Render every entry on its own and set aside the ones that cannot be.

    ``render`` does all the work that can fail for one entry: formatting,
    serialising and encoding. An entry whose rendering raises is skipped, never
    retried, and counted on stderr with the error type and, for an encoding
    error, its reason ("surrogates not allowed"), never the entry's content.
    Returns the rendered ``(entry, output)`` pairs and the rejected entries.

    The catch is broad on purpose: ``render`` runs caller-supplied objects
    (an extra whose ``__str__`` or ``to_dict`` raises) and any exception type
    is possible. It is the one place that turns that into a skipped entry.
    """
    rendered: List[Tuple[LogEntry, T]] = []
    rejected: List[LogEntry] = []
    reasons: List[str] = []
    for entry in entries:
        try:
            rendered.append((entry, render(entry)))
        except Exception as exc:  # noqa: BLE001  # render runs arbitrary caller objects
            rejected.append(entry)
            reason = type(exc).__name__
            if isinstance(exc, UnicodeError) and getattr(exc, "reason", None):
                reason = f"{reason}: {exc.reason}"  # type: ignore[attr-defined]
            if reason not in reasons:
                reasons.append(reason)
    if rejected:
        count = len(rejected)
        print(  # noqa: T201  # last resort: the logger itself failed
            f"[crew_logger.handlers] {type(handler).__name__} skipped {count} "
            f"{'entry' if count == 1 else 'entries'} it could not render "
            f"({'; '.join(reasons)}); the rest were written",
            file=sys.stderr,
        )
    return rendered, rejected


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

    def write_entries(self, entries: List[LogEntry]) -> List[LogEntry]:
        """Write entries and return the ones that were not written.

        The logger calls this for inline handlers, so each awaiting caller can
        be told whether its own entry was written. The default treats the batch
        as one unit: a ``write_blocking`` that returns False rejects them all.
        Handlers that can tell entries apart (console, file) override it.
        """
        return [] if self.write_blocking(entries) else list(entries)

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
