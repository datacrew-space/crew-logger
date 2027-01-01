"""The SQLite record behind :mod:`crew_logger.notification_policies`. Standard library only.

Every method is one transaction on its own connection. Waits and pauses are separate tables, so
recording a send can never remove a pause that another process saved in the meantime.
"""

import math
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

BUSY_TIMEOUT_SECONDS = 1.0
#: Ten years. Longer waits are refused, which also keeps datetime arithmetic in range.
MAX_MINUTES = 10 * 365 * 24 * 60

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS waits"
    " (key TEXT PRIMARY KEY, sent_at TEXT, seen_at TEXT, minutes REAL)",
    "CREATE TABLE IF NOT EXISTS pauses"
    ' (key TEXT PRIMARY KEY, until TEXT, "by" TEXT, reason TEXT)',
)


class CorruptRecordError(Exception):
    """A stored row does not hold what this module writes."""


#: What reading or writing the record can raise. UnicodeEncodeError: sqlite cannot store a lone
#: surrogate, which ``os.fsdecode`` yields for an odd file name.
STORE_ERRORS = (sqlite3.Error, OSError, UnicodeEncodeError, CorruptRecordError)


@dataclass(frozen=True)
class Wait:
    sent: datetime
    seen: datetime
    minutes: float


@dataclass(frozen=True)
class StoredPause:
    until: datetime
    by: str
    reason: str


def _time(value: object) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as err:
        raise CorruptRecordError("a stored time is not a time") from err
    if parsed.utcoffset() is None:
        raise CorruptRecordError("a stored time has no time zone")
    return parsed


def _wait(sent: object, seen: object, minutes: object) -> Wait:
    try:
        length = float(minutes)
    except (TypeError, ValueError) as err:
        raise CorruptRecordError("a stored wait is not a number") from err
    if not (math.isfinite(length) and 0 < length <= MAX_MINUTES):
        raise CorruptRecordError("a stored wait is out of range")
    return Wait(_time(sent), _time(seen), length)


def _pause(until: object, by: object, reason: object) -> StoredPause:
    if not (isinstance(by, str) and isinstance(reason, str)):
        raise CorruptRecordError("a stored pause has no text")
    return StoredPause(_time(until), by, reason)


class Store:
    """One record file. Holds no connection, so it is safe to share between threads."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _transaction(self, begin: str) -> Iterator[sqlite3.Connection]:
        # Closing without COMMIT rolls back. `with connection` alone would not close.
        with closing(
            sqlite3.connect(
                self.path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None
            )
        ) as db:
            db.execute(begin)
            yield db
            db.execute("COMMIT")

    @contextmanager
    def _writing(self) -> Iterator[sqlite3.Connection]:
        with self._transaction("BEGIN IMMEDIATE") as db:
            for statement in _SCHEMA:
                db.execute(statement)
            yield db

    def _rows(self, where: str = "", values: tuple = ()) -> tuple[list, list]:
        """The wait and pause rows, both empty when nothing was ever written."""
        if not self.path.exists():
            return [], []
        with self._transaction("BEGIN") as db:
            tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master")}
            if not tables:
                return [], []
            return (
                db.execute(
                    f"SELECT key, sent_at, seen_at, minutes FROM waits{where}", values
                ).fetchall(),
                db.execute(
                    f'SELECT key, until, "by", reason FROM pauses{where}', values
                ).fetchall(),
            )

    def read(self, key: str) -> tuple[Wait | None, StoredPause | None]:
        waits, pauses = self._rows(" WHERE key = ?", (key,))
        return (
            _wait(*waits[0][1:]) if waits else None,
            _pause(*pauses[0][1:]) if pauses else None,
        )

    def read_all(self) -> tuple[dict[str, Wait], dict[str, StoredPause]]:
        waits, pauses = self._rows()
        return (
            {key: _wait(*rest) for key, *rest in waits},
            {key: _pause(*rest) for key, *rest in pauses},
        )

    def write_sent(
        self, key: str, now: datetime, next_minutes: Callable[[Wait | None], float]
    ) -> None:
        """Start a wait whose length follows from the one before. A corrupt row is replaced."""
        with self._writing() as db:
            row = db.execute(
                "SELECT sent_at, seen_at, minutes FROM waits WHERE key = ?", (key,)
            ).fetchone()
            try:
                previous = _wait(*row) if row else None
            except CorruptRecordError:
                previous = None
            stamp = now.isoformat()
            db.execute(
                "INSERT OR REPLACE INTO waits VALUES (?, ?, ?, ?)",
                (key, stamp, stamp, next_minutes(previous)),
            )

    def write_seen(self, key: str, now: datetime) -> None:
        with self._writing() as db:
            db.execute(
                "UPDATE waits SET seen_at = ? WHERE key = ?", (now.isoformat(), key)
            )

    def write_pause(self, key: str, pause: StoredPause) -> None:
        with self._writing() as db:
            db.execute(
                "INSERT OR REPLACE INTO pauses VALUES (?, ?, ?, ?)",
                (key, pause.until.isoformat(), pause.by, pause.reason),
            )

    def delete(self, key: str) -> None:
        """Forget the wait and the pause of ``key``."""
        with self._writing() as db:
            db.execute("DELETE FROM waits WHERE key = ?", (key,))
            db.execute("DELETE FROM pauses WHERE key = ?", (key,))
