"""The async log path actually logs.

Regression test for a `NameError` that made **every** `await logger.info(...)`
call raise. A refactor added a correct `LogEntry.create(...)` call and left the
old one directly beneath it:

    entry = LogEntry.create(level, message, app_name=app_name, **context)

`app_name` is a parameter of `CrewLogger.__init__` and of `get_logger`, not a
name in `CrewLogger.log`'s scope — so the line raised, and it raised *after*
the correct entry had already been built, discarding it.

Why nothing caught it: the library's own ruff pin (0.8.0) does not flag
undefined names; ruff 0.15.20 reports it as F821. There was no test that
awaited a log call and asserted it returned, so a total failure of the primary
entry point looked exactly like a passing suite.

These tests are deliberately about the *entry point a caller uses*, not about
`LogEntry.create` in isolation — the bug lived in the seam between them, and a
unit test of either half would have stayed green.
"""

import asyncio
import json

import pytest

from crew_logger import get_logger
from crew_logger.logger import CrewLogger


@pytest.fixture
def logger(tmp_path, monkeypatch):
    """A real global logger writing to a temp file.

    `get_logger` caches a module-global, so the cache is cleared to keep this
    independent of test ordering — a leaked instance from another module would
    otherwise silently decide which config is under test.
    """
    import crew_logger.logger as logger_module

    # DEFAULT_LOG_PATH is read from the environment at import time, so patch
    # the module attribute.
    monkeypatch.setattr(
        logger_module, "DEFAULT_LOG_PATH", str(tmp_path / "crew_logger-test.log")
    )
    monkeypatch.setattr(logger_module, "_global_logger", None)
    return get_logger("test_async_log_path")


def test_await_info_returns_rather_than_raising(logger: CrewLogger):
    """The reported failure, at the level a caller sees it."""
    assert asyncio.run(logger.info("hello")) is True


def test_await_info_with_context_kwargs_returns(logger: CrewLogger):
    """Context kwargs were splatted into the dead call, so they are the most
    likely place for a repeat of the same mistake."""
    result = asyncio.run(
        logger.info(
            "hello",
            user="someone@example.com",
            action="probe",
            status="info",
            extra={"field": "value"},
        )
    )
    assert result is True


def _last(tmp_path) -> dict:
    lines = (tmp_path / "crew_logger-test.log").read_text().splitlines()
    return json.loads(lines[-1])


def test_the_delivered_entry_survives_the_call(logger: CrewLogger, tmp_path):
    """The sharp edge of the original bug.

    The dead line did not merely raise: it *reassigned* `entry`, throwing away
    the fully-populated one built immediately above. So a fix that only stopped
    the raise, without removing the overwrite, would deliver an entry stripped of
    its correlation, user, action and extra fields. The record on disk, read
    before any flush, must be correctly populated.
    """

    async def run() -> None:
        await logger.info(
            "delivered",
            user="someone@example.com",
            action="probe",
            request_id="req-42",
        )
        record = _last(tmp_path)  # no flush: the await itself wrote it
        assert record["message"] == "delivered"
        assert record["user"] == "someone@example.com"
        assert record["action"] == "probe"
        # `correlation` is generated when absent; `request_id` is passed
        # explicitly here so a stripped entry cannot pass by defaulting to None.
        assert record["correlation"] is not None
        assert record["request_id"] == "req-42"

    asyncio.run(run())


def test_app_name_override_is_honoured(logger: CrewLogger, tmp_path):
    """`app_name=` must reach the entry — the regression this file missed.

    The original fix for the NameError deleted the orphaned
    `LogEntry.create(level, message, app_name=app_name, **context)` line, but
    that line was the *only* consumer of the `app_name` derivation. The
    surviving keyword-by-keyword call read `logger=` alone, so an explicit
    `app_name=` was silently dropped — the caller got the default and no error.

    Caught by comparing against the deployed 1.4.0 in a running container, not
    by any test here: every assertion in this file passed throughout, because
    none of them ever passed an override.
    """

    async def run() -> None:
        await logger.info("explicit", app_name="CUSTOM-APP")
        assert _last(tmp_path)["app_name"] == "CUSTOM-APP"

        await logger.info("legacy", logger="LEGACY-APP")
        assert _last(tmp_path)["app_name"] == "LEGACY-APP"

        # Explicit beats legacy when both are supplied — 1.4.0's precedence.
        await logger.info("both", app_name="WINS", logger="LOSES")
        assert _last(tmp_path)["app_name"] == "WINS"

        await logger.info("neither")
        assert _last(tmp_path)["app_name"] == "crew_logger.test_async_log_path"

    asyncio.run(run())
