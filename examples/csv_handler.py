#!/usr/bin/env python3
"""
Log to a CSV file with a small custom handler.

crew-logger has no CSV output, but a handler is a small class: subclass
``LogHandler`` and implement ``write`` and ``flush``. This one:

* writes a fixed header once (a new or empty file), never again when appending
* opens the file with ``newline=""`` and uses the ``csv`` module, so commas,
  quotes and line breaks inside a message are quoted correctly
* defuses spreadsheet formula injection: a text cell whose first non-blank
  character is ``=``, ``+``, ``-`` or ``@`` (or that starts with a tab or a
  carriage return) gets a leading ``'`` so Excel, Sheets and LibreOffice show
  it as text instead of running it
* drops no field: common ones have their own column, and everything else
  (entity, metadata, extra, ids, HTTP details, ...) is folded into the last
  column, ``extra``, as JSON
* gets its rows from ``entry.to_dict()``, which is already redacted, so the fake
  API key below comes out as [REDACTED]

Run:
    python csv_handler.py [path/to/log.csv]

Needs only crew-logger. The file is appended to, so run it twice to see that
the header is not repeated.
"""

import asyncio
import csv
import json
import os
import sys
from dataclasses import dataclass
from typing import Any, Dict, List

from crew_logger import CrewLogger, LogConfig, LogEntry, LogLevel, MultiHandlerLogConfig
from crew_logger.client.exceptions import LogWriteError
from crew_logger.handlers.base import LogHandler

# A made-up value. Never put a real key in an example.
FAKE_API_KEY = "demo-key-not-real-123"  # pragma: allowlist secret

# The columns of the file, in order. Fields without a column of their own are
# folded into the last one, "extra", as JSON, so nothing a caller logs is lost.
COLUMNS = [
    "timestamp",
    "level",
    "app_name",
    "action",
    "user",
    "message",
    "status",
    "duration_ms",
    "trace_id",
    "error",
    "extra",
]

# A spreadsheet runs a cell as a formula when its first character is one of
# these. Leading blanks and line breaks are skipped by some programs, so they
# are skipped here too before looking.
FORMULA_PREFIXES = ("=", "+", "-", "@")
LEADING_BLANKS = " \t\r\n"


def safe_cell(value: Any) -> Any:
    """Return ``value`` ready for a spreadsheet cell.

    A string that could run as a formula gets a leading apostrophe. Numbers and
    None are returned unchanged (a real -5 in ``duration_ms`` must stay -5).
    The apostrophe changes the stored text: readers should know it is there.
    """
    if isinstance(value, str):
        starts_blank = value.startswith(("\t", "\r"))
        if starts_blank or value.lstrip(LEADING_BLANKS).startswith(FORMULA_PREFIXES):
            return "'" + value
    return value


@dataclass
class CsvLogConfig(LogConfig):
    """Settings for the CSV handler. ``path`` is the file to append to."""

    path: str = "app_log.csv"
    output_mode: str = "file"

    def validate_config(self) -> bool:
        if not self.path:
            raise ValueError("CsvLogConfig requires path")
        return True

    def to_platform_config(self) -> Dict[str, Any]:
        return {"path": self.path}


class CsvLogHandler(LogHandler):
    """Append log entries to a CSV file."""

    def __init__(self, config: CsvLogConfig) -> None:
        super().__init__(config)
        self.path = config.path

    def _row(self, entry: LogEntry) -> List[Any]:
        doc = entry.to_dict()  # redacted: secret-looking names are [REDACTED]
        correlation = dict(doc.pop("correlation", None) or {})
        values = {name: doc.pop(name, None) for name in COLUMNS[:-1] if name in doc}
        values["trace_id"] = correlation.pop("trace_id", None)
        if "error" in values:
            values["error"] = json.dumps(values["error"], sort_keys=True, default=str)
        # Everything left over goes into "extra" so no field is dropped.
        if correlation:
            doc["correlation"] = correlation
        doc.pop("color", None)  # a console hint, not data
        values["extra"] = json.dumps(doc, sort_keys=True, default=str) if doc else ""
        return [safe_cell(values.get(name)) for name in COLUMNS]

    async def write(self, entries: List[LogEntry]) -> bool:
        try:
            # The size check and the append are one short blocking step, like the
            # library's own file handler. One process per file: two writers can
            # both see an empty file and write the header twice.
            exists = os.path.exists(self.path)
            needs_header = not exists or os.path.getsize(self.path) == 0
            with open(self.path, "a", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                if needs_header:
                    writer.writerow(COLUMNS)
                for entry in entries:
                    writer.writerow(self._row(entry))
        except OSError as exc:
            # The logger catches this, reports it on stderr and keeps the app up.
            raise LogWriteError(f"cannot write {self.path}: {exc}") from exc
        return True

    async def flush(self) -> bool:
        return True  # every write() is already on disk


def build_logger(path: str) -> CrewLogger:
    """A logger whose only output is the CSV file."""
    config = MultiHandlerLogConfig(handlers=[], level=LogLevel.INFO)
    logger = CrewLogger(config, app_name="shop")
    logger.handlers.append(CsvLogHandler(CsvLogConfig(path=path, level=LogLevel.INFO)))
    return logger


async def main(path: str) -> None:
    logger = build_logger(path)

    await logger.info("order paid", action="charge", user="u-42", duration_ms=130)
    # Commas, quotes and a line break stay inside one cell.
    await logger.warning('customer wrote: "call me, please"\nthanks', action="note")
    # Text that starts with = + - @ is stored as text, not as a formula.
    await logger.info('=HYPERLINK("http://example.com","click")', action="note")
    await logger.info("-2 items left", action="stock")
    # The key is hidden by name before it reaches the file.
    await logger.info("calling payments", action="charge", api_key=FAKE_API_KEY)

    await logger.close()


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "app_log.csv"
    asyncio.run(main(target))
    print(f"wrote {target}")
