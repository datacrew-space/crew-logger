import os
from typing import Any, List

from ..client.exceptions import LogConfigError, LogHandlerError, LogWriteError
from ..client.models import LogEntry
from .base import LogHandler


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

    def write_blocking(self, entries: List[LogEntry]) -> bool:
        """Write entries to file"""
        try:
            with open(self.file_path, "a", encoding="utf-8") as f:
                for entry in entries:
                    if self.config.format == "json":
                        f.write(entry.to_json() + "\n")
                    else:
                        log_line = f"[{entry.timestamp}] {entry.level.value} {entry.app_name}: {entry.message}"
                        error_message = None
                        error_stack = None
                        if entry.error and isinstance(entry.error, dict):
                            error_message = entry.error.get(
                                "message"
                            ) or entry.error.get("type")
                            error_stack = entry.error.get("stack")

                        if error_message:
                            log_line = f"{log_line} | error={error_message}"

                        f.write(log_line + "\n")
                        if error_stack:
                            f.write(error_stack.rstrip() + "\n")
            return True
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
