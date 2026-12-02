"""Public synchronous logging methods (``*_sync``) and the one bridge behind them.

Observed through a real logger writing to a real file handler: the seams are the
public ``*_sync`` methods and ``flush()``. Nothing in crew-logger is mocked.
"""

import asyncio
import gc

import pytest

from crew_logger import get_logger
from crew_logger.logger import CrewLogger


@pytest.fixture
def log_path(tmp_path):
    return tmp_path / "crew_logger-sync.log"


@pytest.fixture
def logger(log_path, monkeypatch):
    import crew_logger.logger as logger_module

    # DEFAULT_LOG_PATH is read from the environment at import time, so patch the
    # module attribute, not the environment.
    monkeypatch.setattr(logger_module, "DEFAULT_LOG_PATH", str(log_path))
    monkeypatch.setattr(logger_module, "_global_logger", None)
    return get_logger("test_sync_logging")


def _text(log_path) -> str:
    return log_path.read_text() if log_path.exists() else ""


def test_info_sync_without_a_loop_writes_before_returning(logger: CrewLogger, log_path):
    assert logger.info_sync("written-before-return") is None
    assert "written-before-return" in _text(log_path)


@pytest.mark.parametrize(
    "method",
    ["info_sync", "warning_sync", "error_sync", "critical_sync"],
)
def test_every_level_method_writes(logger: CrewLogger, log_path, method):
    assert getattr(logger, method)(f"msg-{method}", action="probe") is None
    assert f"msg-{method}" in _text(log_path)


def test_log_sync_takes_a_level(logger: CrewLogger, log_path):
    from crew_logger import LogLevel

    logger.log_sync(LogLevel.ERROR, "via-log-sync")
    assert "via-log-sync" in _text(log_path)


def test_exception_sync_records_the_handled_exception(logger: CrewLogger, log_path):
    try:
        raise ValueError("boom-handled")
    except ValueError:
        logger.exception_sync("while handling")
    text = _text(log_path)
    assert "while handling" in text
    assert "boom-handled" in text


def test_inside_a_running_loop_returns_at_once_and_flush_writes(
    logger: CrewLogger, log_path
):
    async def run() -> None:
        assert logger.info_sync("scheduled-write") is None
        # Scheduled, not yet run: the loop has not had a turn.
        assert "scheduled-write" not in _text(log_path)
        await logger.flush()
        assert "scheduled-write" in _text(log_path)

    asyncio.run(run())


def test_a_scheduled_write_survives_gc_before_it_runs(logger: CrewLogger, log_path):
    async def run() -> None:
        logger.info_sync("survives-gc")
        gc.collect()
        gc.collect()
        await logger.flush()
        assert "survives-gc" in _text(log_path)
        # Done callback discards the reference, so the set does not leak.
        assert not logger._pending_sync_tasks

    asyncio.run(run())


def test_close_awaits_pending_sync_writes(logger: CrewLogger, log_path):
    async def run() -> None:
        logger.warning_sync("pending-at-close")
        await logger.close()
        assert "pending-at-close" in _text(log_path)

    asyncio.run(run())


def test_an_exception_in_a_scheduled_write_is_reported(logger: CrewLogger, capsys):
    async def run() -> None:
        # A level that is not a LogLevel makes the write itself raise.
        logger.log_sync("not-a-level", "bad write")  # type: ignore[arg-type]
        await logger.flush()

    asyncio.run(run())
    err = capsys.readouterr().err
    assert "bad write" in err or "sync log write failed" in err
    assert "sync log write failed" in err


def test_no_asyncio_get_event_loop_in_the_package():
    import pathlib

    import crew_logger

    root = pathlib.Path(crew_logger.__file__).parent
    offenders = [
        str(p) for p in root.rglob("*.py") if "get_event_loop()" in p.read_text()
    ]
    assert not offenders


def test_decorator_sync_path_uses_the_logger_bridge(logger: CrewLogger, log_path):
    from crew_logger import log_call

    @log_call(action_name="sync_probe", logger=logger)
    def work() -> int:
        return 7

    async def run() -> None:
        assert work() == 7
        gc.collect()
        await logger.flush()

    asyncio.run(run())
    assert "sync_probe completed" in _text(log_path)
    import crew_logger.decorators as decorators
    import crew_logger.logger as logger_module

    # One bridge: the decorator uses the logger module's, not a copy.
    assert decorators._drive_emit is logger_module._drive_emit


def test_exception_sync_inside_a_loop_keeps_the_exception(logger: CrewLogger, log_path):
    async def run() -> None:
        try:
            raise ValueError("boom-in-loop")
        except ValueError:
            logger.exception_sync("handled in loop")
        await logger.flush()

    asyncio.run(run())
    text = _text(log_path)
    assert "handled in loop" in text
    assert "boom-in-loop" in text


def test_a_burst_of_scheduled_writes_does_not_deadlock(logger: CrewLogger, log_path):
    count = 2 * logger.config.batch_size + 1

    async def run() -> None:
        for i in range(count):
            logger.info_sync(f"burst-{i}")
        await asyncio.wait_for(logger.flush(), 5)

    asyncio.run(run())
    text = _text(log_path)
    assert "burst-0" in text
    assert f"burst-{count - 1}" in text
