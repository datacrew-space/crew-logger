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
    monkeypatch.setenv(
        "CREW_LOGGER_DEFAULT_LOG_PATH", str(tmp_path / "crew_logger-test.log")
    )
    import crew_logger.logger as logger_module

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


def test_the_buffered_entry_survives_the_call(logger: CrewLogger):
    """The sharp edge of the original bug.

    The dead line did not merely raise — it *reassigned* `entry`, throwing away
    the fully-populated one built immediately above. So a fix that only stopped
    the raise, without removing the overwrite, would buffer an entry stripped of
    its correlation, user, action and extra fields. Asserting the buffer holds a
    correctly-populated entry is what pins that down.
    """

    async def run() -> None:
        await logger.info(
            "buffered",
            user="someone@example.com",
            action="probe",
            request_id="req-42",
        )
        assert logger.buffer, "the entry never reached the buffer"
        entry = logger.buffer[-1]
        assert entry.message == "buffered"
        assert entry.user == "someone@example.com"
        assert entry.action == "probe"
        # These two come from the enclosing scope rather than from `context`,
        # which is precisely what the dead call used to round-trip back through
        # kwargs. `correlation` is generated when absent; `request_id` is passed
        # explicitly here so a stripped entry cannot pass by defaulting to None.
        assert entry.correlation is not None
        assert entry.request_id == "req-42"

    asyncio.run(run())


def test_app_name_override_is_honoured(logger: CrewLogger):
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
        assert logger.buffer[-1].app_name == "CUSTOM-APP"

        await logger.info("legacy", logger="LEGACY-APP")
        assert logger.buffer[-1].app_name == "LEGACY-APP"

        # Explicit beats legacy when both are supplied — 1.4.0's precedence.
        await logger.info("both", app_name="WINS", logger="LOSES")
        assert logger.buffer[-1].app_name == "WINS"

        await logger.info("neither")
        assert logger.buffer[-1].app_name == "crew_logger.test_async_log_path"

    asyncio.run(run())
