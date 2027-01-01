import os
from typing import Any, List

from ..client.exceptions import LogConfigError, LogHandlerError, LogWriteError
from ..client.models import LogEntry
from .base import LogHandler, render_each


class FileHandler(LogHandler):
    """Handler for file output. Writes inline: the file is closed per batch."""

    writes_inline = True

    def __init__(self, config: Any) -> None:
        super().__init__(config)
        if not config.destination:
            raise LogConfigError("File destination is required for FileHandler")
        self.file_path = config.destination

        # Only create directory if the file path has a directory component
        file_dir = os.path.dirname(self.file_path)
        if file_dir:  # Only create directory if there's a directory path
            try:
                os.makedirs(file_dir, exist_ok=True)
            except PermissionError as e:
                raise LogHandlerError(
                    f"Permission denied creating directory for {self.file_path}: {e}"
                ) from e
            except OSError as e:
                raise LogHandlerError(
                    f"OS error creating directory for {self.file_path}: {e}"
                ) from e

    async def write(self, entries: List[LogEntry]) -> bool:
        """Write entries to file"""
        return self.write_blocking(entries)

    def _render(self, entry: LogEntry) -> str:
        """Format one entry and check it encodes as UTF-8. May raise."""
        if self.config.format == "json":
            text = entry.to_json() + "\n"
        else:
            text = f"[{entry.timestamp}] {entry.level.value} {entry.app_name}: {entry.message}"
            if entry.event is not None:
                text = f"{text} | id={entry.id}"
            error_message = None
            error_stack = None
            if entry.error and isinstance(entry.error, dict):
                error_message = entry.error.get("message") or entry.error.get("type")
                error_stack = entry.error.get("stack")
            if error_message:
                text = f"{text} | error={error_message}"
            text += "\n"
            if error_stack:
                text += error_stack.rstrip() + "\n"
        text.encode("utf-8")  # a lone surrogate fails here, per entry
        return text

    def write_entries(self, entries: List[LogEntry]) -> List[LogEntry]:
        """Render each entry on its own, then append the good ones in one write.

        Returns the entries that were skipped because they could not be rendered.
        """
        rendered, rejected = render_each(self, entries, self._render)
        if rendered:
            self._append("".join(text for _, text in rendered))
        return rejected

    def write_blocking(self, entries: List[LogEntry]) -> bool:
        """Write entries to file. False if any was skipped."""
        return not self.write_entries(entries)

    def _append(self, data: str) -> None:
        try:
            with open(self.file_path, "a", encoding="utf-8") as f:
                f.write(data)
        except PermissionError as e:
            raise LogWriteError(
                f"Permission denied writing to file {self.file_path}: {e}"
            ) from e
        except OSError as e:
            raise LogWriteError(
                f"OS error writing to file {self.file_path}: {e}"
            ) from e
        # A handler must translate anything the filesystem throws into the
        # domain error the logger expects; an unexpected type escaping here
        # would surface as a crash in the caller's own code path.
        except Exception as e:
            raise LogWriteError(
                f"Unexpected error writing to file {self.file_path}: {e}"
            ) from e

    async def flush(self) -> bool:
        """File writes are synchronous, no flush needed"""
        return True
