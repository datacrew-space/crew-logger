import contextlib
import json
import sys
from typing import List

from ..client.enums import LogLevel
from ..client.models import LogEntry
from ..color_utils import colorize
from .base import LogHandler, render_each

# Default color mapping for log levels
# Using distinct colors with ANSI styles for better visual hierarchy
DEFAULT_LOG_COLORS = {
    LogLevel.DEBUG: "cyan",  # Cyan for debug (less prominent)
    LogLevel.INFO: "bright_green",  # Bright green for info (positive, prominent)
    LogLevel.WARNING: "bright_yellow",  # Bright yellow for warnings (attention)
    LogLevel.ERROR: "bright_red",  # Bright red for errors (urgent)
    LogLevel.CRITICAL: "bold_red",  # Bold red for critical (very urgent)
}


class ConsoleHandler(LogHandler):
    """Handler for console output.

    Writes inline and flushes stdout after every batch: a piped stdout is block
    buffered, so without the flush lines are lost when the process is killed.
    """

    writes_inline = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Configure stdout to use UTF-8 encoding for emoji support
        if hasattr(sys.stdout, "reconfigure"):
            # A wrapped or detached stdout raises rather than reconfiguring;
            # emoji support is cosmetic, so carry on without it.
            with contextlib.suppress(OSError, ValueError):
                sys.stdout.reconfigure(encoding="utf-8")

    def _get_color_for_entry(self, entry: LogEntry) -> str:
        """Get the color for a log entry, using default if not specified"""
        # If color is explicitly set, use it
        if entry.color:
            return entry.color

        # Otherwise, use default color based on log level
        return DEFAULT_LOG_COLORS.get(entry.level, "green")

    async def write(self, entries: List[LogEntry]) -> bool:
        """Write entries to console"""
        return self.write_blocking(entries)

    def _render(self, entry: LogEntry) -> str:
        """Format one entry and check stdout can encode it. May raise."""
        color = self._get_color_for_entry(entry)
        if self.config.format == "json":
            if self.config.pretty_print:
                body = colorize(
                    json.dumps(entry.to_dict(), indent=2, default=str), color
                )
                text = body + "\n" + "-" * 80 + "\n"
            else:
                text = colorize(entry.to_json(), color) + "\n"
        else:
            timestamp = colorize(f"[{entry.timestamp}]", "gray")
            level = colorize(entry.level.value.upper(), color)
            app_name = colorize(entry.app_name, "blue")
            log_line = f"{timestamp} {level} {app_name}: {entry.message}"
            if entry.event is not None:
                log_line = f"{log_line} | id={entry.id}"
            error_message = None
            error_stack = None
            if entry.error and isinstance(entry.error, dict):
                error_message = entry.error.get("message") or entry.error.get("type")
                error_stack = entry.error.get("stack")
            if error_message:
                log_line = f"{log_line} | error={error_message}"
            text = log_line + "\n"
            if error_stack:
                text += error_stack.rstrip() + "\n"
        # Encoding is where a lone surrogate fails; find out now, per entry.
        text.encode(
            getattr(sys.stdout, "encoding", None) or "utf-8",
            getattr(sys.stdout, "errors", None) or "strict",
        )
        return text

    def write_entries(self, entries: List[LogEntry]) -> List[LogEntry]:
        """Render each entry on its own, then write the good ones once and flush.

        Returns the entries that were skipped because they could not be rendered.
        """
        rendered, rejected = render_each(self, entries, self._render)
        if rendered:
            sys.stdout.write("".join(text for _, text in rendered))
            sys.stdout.flush()
        return rejected

    def write_blocking(self, entries: List[LogEntry]) -> bool:
        """Write entries to console and flush stdout. False if any was skipped."""
        return not self.write_entries(entries)

    async def flush(self) -> bool:
        """Console output doesn't need flushing"""
        return True
