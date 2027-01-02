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

#: PRAGMA user_version of a record. Change it with any change to the tables.
SCHEMA_VERSION = 1
_SCHEMA = (
    "CREATE TABLE waits (key TEXT PRIMARY KEY, sent_at TEXT, seen_at TEXT, minutes REAL,"
    " start_over INTEGER)",
    'CREATE TABLE pauses (key TEXT PRIMARY KEY, until TEXT, "by" TEXT, reason TEXT)',
    f"PRAGMA user_version = {SCHEMA_VERSION}",
)
#: Each table's columns as (name, place in the primary key).
_SHAPE = {
    "waits": (
        ("key", 1),
        ("sent_at", 0),
        ("seen_at", 0),
        ("minutes", 0),
        ("start_over", 0),
    ),
    "pauses": (("key", 1), ("until", 0), ("by", 0), ("reason", 0)),
}
_SELECT_WAIT = "SELECT sent_at, seen_at, minutes, start_over FROM waits WHERE key = ?"
_SELECT_PAUSE = 'SELECT until, "by", reason FROM pauses WHERE key = ?'


class CorruptRecordError(Exception):
    """A stored row does not hold what this module writes."""


class SchemaError(CorruptRecordError):
    """The file is not a record of this version."""


#: What reading or writing the record can raise. UnicodeEncodeError: sqlite cannot store a lone
#: surrogate, which ``os.fsdecode`` yields for an odd file name.
STORE_ERRORS = (sqlite3.Error, OSError, UnicodeEncodeError, CorruptRecordError)


@dataclass(frozen=True)
class Wait:
    sent: datetime
    seen: datetime
    minutes: float
    #: The condition was seen to have been gone, so the next send starts over.
    start_over: bool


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
    # Adding a wait, or changing the time zone, must stay inside what datetime holds.
    if not 1 < parsed.year < 9900:
        raise CorruptRecordError("a stored time is out of range")
    return parsed


def _wait(sent: object, seen: object, minutes: object, start_over: object) -> Wait:
    try:
        length = float(minutes)
    except (TypeError, ValueError) as err:
        raise CorruptRecordError("a stored wait is not a number") from err
    if not (math.isfinite(length) and 0 < length <= MAX_MINUTES):
        raise CorruptRecordError("a stored wait is out of range")
    if start_over not in (0, 1):
        raise CorruptRecordError("a stored flag is not 0 or 1")
    return Wait(_time(sent), _time(seen), length, bool(start_over))


def _pause(until: object, by: object, reason: object) -> StoredPause:
    if not (isinstance(by, str) and isinstance(reason, str)):
        raise CorruptRecordError("a stored pause has no text")
    return StoredPause(_time(until), by, reason)


def _text(raw: bytes) -> str | bytes:
    """Text that is not UTF-8 stays bytes, so that only its own row is refused."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw


def _is_new(db: sqlite3.Connection) -> bool:
    """True when nothing was ever written; SchemaError when the file is something else."""
    (version,) = db.execute("PRAGMA user_version").fetchone()
    if version == 0 and not db.execute("SELECT 1 FROM sqlite_master").fetchone():
        return True
    if version == SCHEMA_VERSION and all(
        tuple((row[1], row[5]) for row in db.execute(f"PRAGMA table_info({table})"))
        == columns
        for table, columns in _SHAPE.items()
    ):
        return False
    raise SchemaError("the file is not a notification record of this version")


def _row[T](
    db: sqlite3.Connection,
    select: str,
    key: str,
    parse: Callable[..., T],
    problems: list[Exception],
) -> T | None:
    """The parsed row of ``key``. A row that cannot be read is added to ``problems``."""
    try:
        row = db.execute(select, (key,)).fetchone()
        return parse(*row) if row else None
    except STORE_ERRORS as error:
        problems.append(error)
        return None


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
            db.text_factory = _text
            db.execute(begin)
            yield db
            db.execute("COMMIT")

    @contextmanager
    def _writing(self) -> Iterator[sqlite3.Connection]:
        with self._transaction("BEGIN IMMEDIATE") as db:
            if _is_new(db):
                for statement in _SCHEMA:
                    db.execute(statement)
            yield db

    def _missing(self) -> bool:
        """True when there is no file yet. A missing folder is an error, not an empty record."""
        try:
            self.path.stat()
        except FileNotFoundError:
            if not self.path.parent.is_dir():
                raise
            return True
        return False

    def read(self, key: str) -> tuple[Wait | None, StoredPause | None, list[Exception]]:
        """The wait and the pause of ``key``, each read on its own, and what went wrong."""
        problems: list[Exception] = []
        if self._missing():
            return None, None, problems
        with self._transaction("BEGIN") as db:
            if _is_new(db):
                return None, None, problems
            return (
                _row(db, _SELECT_WAIT, key, _wait, problems),
                _row(db, _SELECT_PAUSE, key, _pause, problems),
                problems,
            )

    def read_all(
        self,
    ) -> tuple[
        dict[str, Wait], dict[str, StoredPause], list[tuple[object, CorruptRecordError]]
    ]:
        """Every wait and pause that can be read, and the key and error of each that cannot."""
        problems: list[tuple[object, CorruptRecordError]] = []
        if self._missing():
            return {}, {}, problems
        with self._transaction("BEGIN") as db:
            if _is_new(db):
                return {}, {}, problems
            wait_rows = db.execute(
                "SELECT key, sent_at, seen_at, minutes, start_over FROM waits"
            ).fetchall()
            pause_rows = db.execute(
                'SELECT key, until, "by", reason FROM pauses'
            ).fetchall()

        def parsed[T](rows: list, parse: Callable[..., T]) -> dict[str, T]:
            good = {}
            for key, *rest in rows:
                try:
                    if not isinstance(key, str):
                        raise CorruptRecordError("a stored key is not text")
                    good[key] = parse(*rest)
                except CorruptRecordError as error:
                    problems.append((key, error))
            return good

        return parsed(wait_rows, _wait), parsed(pause_rows, _pause), problems

    def write_sent(
        self,
        key: str,
        now: datetime,
        next_wait: Callable[[Wait | None], tuple[float, bool]],
    ) -> None:
        """Start a wait whose length follows from the one before. A corrupt row is replaced."""
        with self._writing() as db:
            row = db.execute(_SELECT_WAIT, (key,)).fetchone()
            try:
                previous = _wait(*row) if row else None
            except CorruptRecordError:
                previous = None
            stamp = now.isoformat()
            db.execute(
                "INSERT OR REPLACE INTO waits VALUES (?, ?, ?, ?, ?)",
                (key, stamp, stamp, *next_wait(previous)),
            )

    def write_seen(
        self, key: str, now: datetime, starts_over: Callable[[Wait], bool]
    ) -> None:
        """Note a sighting, and keep whether the wait is now from an earlier episode."""
        with self._writing() as db:
            row = db.execute(_SELECT_WAIT, (key,)).fetchone()
            if row is None:
                return
            try:
                flag = starts_over(_wait(*row))
            except CorruptRecordError:
                return  # the next send replaces the row
            db.execute(
                "UPDATE waits SET seen_at = ?, start_over = ? WHERE key = ?",
                (now.isoformat(), flag, key),
            )

    def write_pause(self, key: str, pause: StoredPause) -> None:
        with self._writing() as db:
            db.execute(
                "INSERT OR REPLACE INTO pauses VALUES (?, ?, ?, ?)",
                (key, pause.until.isoformat(), pause.by, pause.reason),
            )
            # Success must mean that a later read honours the pause.
            row = db.execute(_SELECT_PAUSE, (key,)).fetchone()
            if row is None or _pause(*row) != pause:
                raise CorruptRecordError("the pause did not read back")

    def delete_wait(self, key: str) -> None:
        """Forget the wait of ``key``, readable or not, and leave its pause."""
        if self._missing():
            return
        with self._writing() as db:
            db.execute("DELETE FROM waits WHERE key = ?", (key,))

    def delete_paused(self, key: str) -> bool:
        """Forget ``key`` if it has a pause row, readable or not; False when it has none."""
        if self._missing():
            return False
        with self._writing() as db:
            if not db.execute("SELECT 1 FROM pauses WHERE key = ?", (key,)).fetchone():
                return False
            db.execute("DELETE FROM waits WHERE key = ?", (key,))
            db.execute("DELETE FROM pauses WHERE key = ?", (key,))
        return True

    def delete(self, key: str) -> None:
        """Forget the wait and the pause of ``key``."""
        with self._writing() as db:
            db.execute("DELETE FROM waits WHERE key = ?", (key,))
            db.execute("DELETE FROM pauses WHERE key = ?", (key,))
