"""LogEntry timestamps are UTC, whatever the machine's local timezone."""

import datetime as dt
import re
import types

import pytest

from crew_logger.client import models
from crew_logger.client.models import LogEntry, LogLevel

UTC_INSTANT = dt.datetime(2026, 3, 4, 10, 30, 15, 123456, tzinfo=dt.timezone.utc)
LOCAL_OFFSET = dt.timedelta(hours=5)  # a machine in UTC+05:00


class _FakeDatetime(dt.datetime):
    """A datetime whose naive ``now()`` reads local time (UTC+5), as on a non-UTC machine."""

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return (UTC_INSTANT + LOCAL_OFFSET).replace(tzinfo=None)
        return UTC_INSTANT.astimezone(tz)


@pytest.fixture
def non_utc_clock(monkeypatch):
    fake = types.SimpleNamespace(
        datetime=_FakeDatetime, timezone=dt.timezone, timedelta=dt.timedelta
    )
    monkeypatch.setattr(models, "dt", fake)


@pytest.mark.usefixtures("non_utc_clock")
def test_timestamp_is_utc_not_local():
    entry = LogEntry.create(LogLevel.INFO, "hello")
    assert entry.timestamp == "2026-03-04T10:30:15.123456Z"


@pytest.mark.usefixtures("non_utc_clock")
def test_timestamp_shape():
    entry = LogEntry.create(LogLevel.INFO, "hello")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", entry.timestamp)
    assert "+00:00" not in entry.timestamp
