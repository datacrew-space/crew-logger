"""Regression tests for generic metadata and 3 async-logging fixes upstreamed
from an earlier logging module.

Covers:
- LogEntry.create(metadata=...) serializes to its own `metadata` key,
  distinct from `extra`.
- LogEntry.create()'s leftover-kwargs safety net folds unrecognized kwargs
  into `extra` instead of silently discarding them.
- A handler that fails to construct is skipped with a stderr warning
  instead of crashing CrewLogger.__init__.
- A handler write/flush failure is swallowed per-handler instead of
  propagating out of CrewLogger.flush().
- The async CrewLogger.log() path forwards the full context dict to
  LogEntry.create(), so unrecognized structured context reaches `extra`.
- Passing both an explicit app_name= kwarg and an app_name key already in
  context no longer raises TypeError; explicit app_name wins over the
  legacy `logger` override spelling.
- level_name reaches LogEntry on the async logging path.
"""

import asyncio
from typing import Any, List

from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel, MultiHandlerLogConfig
from crew_logger.client.models import LogEntry
from crew_logger.configs.multi_handler import HandlerConfig
from crew_logger.handlers.base import LogHandler


def run(coro):
    """Run a coroutine to completion on a single fresh event loop.

    CrewLogger's background flush task binds itself to whichever loop is
    running when it's first scheduled; mixing multiple asyncio.run() calls
    against the same logger instance would bind that task to a loop that
    gets torn down mid-test. Each test does all of its awaiting inside one
    `run()` call for that reason.
    """
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# 1. Generic metadata extension
# ---------------------------------------------------------------------------


def test_log_entry_create_serializes_metadata_as_its_own_key():
    entry = LogEntry.create(
        level=LogLevel.INFO,
        message="test",
        app_name="svc",
        metadata={"app_instance": "acme.example.com"},
        extra={"foo": "bar"},
    )

    d = entry.to_dict()
    assert d["metadata"] == {"app_instance": "acme.example.com"}
    assert d["extra"] == {"foo": "bar"}
    assert "app_instance" not in d["extra"]
    assert "foo" not in d.get("metadata", {})


def test_log_entry_create_omits_metadata_key_when_empty():
    entry = LogEntry.create(level=LogLevel.INFO, message="test", app_name="svc")
    d = entry.to_dict()
    assert "metadata" not in d


def test_log_entry_to_json_round_trips_metadata():
    import json

    entry = LogEntry.create(
        level=LogLevel.INFO,
        message="test",
        app_name="svc",
        metadata={"a": 1},
    )
    decoded = json.loads(entry.to_json())
    assert decoded["metadata"] == {"a": 1}


# ---------------------------------------------------------------------------
# 2a. LogEntry.create() leftover-kwargs safety net
# ---------------------------------------------------------------------------


def test_log_entry_create_folds_unrecognized_kwargs_into_extra():
    entry = LogEntry.create(
        level=LogLevel.INFO,
        message="test",
        app_name="svc",
        document_uid="doc-1",
        chunk_index=3,
    )
    assert entry.extra == {"document_uid": "doc-1", "chunk_index": 3}


def test_log_entry_create_explicit_extra_wins_over_leftover_collision():
    entry = LogEntry.create(
        level=LogLevel.INFO,
        message="test",
        app_name="svc",
        document_uid="doc-1",
        extra={"document_uid": "explicit-wins"},
    )
    assert entry.extra == {"document_uid": "explicit-wins"}


# ---------------------------------------------------------------------------
# 2b. Handler failure isolation
# ---------------------------------------------------------------------------


def test_handler_construction_failure_is_skipped_not_fatal(tmp_path, capsys):
    # Force a deterministic OS-level failure regardless of test-runner
    # privileges: point the file handler's destination at a path whose
    # parent path component is a regular file, so os.makedirs() raises
    # NotADirectoryError.
    blocking_file = tmp_path / "not_a_dir"
    blocking_file.write_text("x")
    bad_destination = str(blocking_file / "subdir" / "crew_logger.log")

    config = MultiHandlerLogConfig(
        handlers=[
            HandlerConfig(type="console", config=ConsoleLogConfig(level=LogLevel.INFO)),
            HandlerConfig(
                type="file",
                config=ConsoleLogConfig(
                    level=LogLevel.INFO,
                    output_mode="file",
                    destination=bad_destination,
                    format="json",
                ),
            ),
        ],
        level=LogLevel.INFO,
    )

    # Must not raise.
    logger = CrewLogger(config, "test_app")

    handler_type_names = [type(h).__name__ for h in logger.handlers]
    assert "ConsoleHandler" in handler_type_names
    assert "FileHandler" not in handler_type_names

    captured = capsys.readouterr()
    assert "failed to initialize" in captured.err
    assert "file" in captured.err

    run(logger.close())


def test_unknown_handler_type_is_skipped_not_fatal(capsys):
    config = MultiHandlerLogConfig(
        handlers=[
            HandlerConfig(type="console", config=ConsoleLogConfig(level=LogLevel.INFO)),
            HandlerConfig(type="bogus", config=ConsoleLogConfig(level=LogLevel.INFO)),
        ],
        level=LogLevel.INFO,
    )

    logger = CrewLogger(config, "test_app")  # must not raise
    assert len(logger.handlers) == 1
    assert type(logger.handlers[0]).__name__ == "ConsoleHandler"

    captured = capsys.readouterr()
    assert "failed to initialize" in captured.err

    run(logger.close())


class _BrokenHandler(LogHandler):
    """A handler that always fails on write(), to exercise flush isolation."""

    def __init__(self, config: Any) -> None:
        super().__init__(config)
        self.write_called = False

    async def write(self, entries: List[LogEntry]) -> bool:  # noqa: ARG002
        self.write_called = True
        raise RuntimeError("simulated write failure")

    async def flush(self) -> bool:
        return True


def test_handler_write_failure_is_swallowed_per_handler(capsys):
    async def scenario():
        config = ConsoleLogConfig(level=LogLevel.INFO)
        logger = CrewLogger(config, "test_app")
        assert len(logger.handlers) == 1  # the real console handler

        broken = _BrokenHandler(ConsoleLogConfig(level=LogLevel.INFO))
        logger.handlers.append(broken)

        await logger.info("hello")
        result = await logger.flush()
        await logger.close()
        return result, broken

    result, broken = run(scenario())

    assert broken.write_called
    # Overall result reflects the failure, but no exception propagated.
    assert result is False

    captured = capsys.readouterr()
    assert "failed" in captured.err
    assert "_BrokenHandler" in captured.err
    # The good console handler still printed its line to stdout.
    assert "hello" in captured.out


# ---------------------------------------------------------------------------
# 2c. Async log-path data loss + app_name/logger collision + level_name
# ---------------------------------------------------------------------------


def test_async_log_forwards_unrecognized_context_to_extra():
    async def scenario():
        logger = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO), "test_app")
        await logger.info("processing", document_uid="doc-1", chunk_index=3)
        entry = logger.buffer[-1]
        await logger.close()
        return entry

    entry = run(scenario())
    assert entry.extra == {"document_uid": "doc-1", "chunk_index": 3}


def test_explicit_app_name_kwarg_does_not_raise_type_error():
    async def scenario():
        logger = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO), "test_app")
        ok = await logger.info("hello", app_name="explicit-app")
        entry = logger.buffer[-1]
        await logger.close()
        return ok, entry

    ok, entry = run(scenario())
    assert ok is True
    assert entry.app_name == "explicit-app"


def test_explicit_app_name_wins_over_legacy_logger_context_key():
    async def scenario():
        logger = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO), "test_app")
        await logger.info("hello", app_name="explicit-app", logger="legacy-name")
        entry = logger.buffer[-1]
        await logger.close()
        return entry

    entry = run(scenario())
    assert entry.app_name == "explicit-app"


def test_legacy_logger_context_key_still_works_without_explicit_app_name():
    async def scenario():
        logger = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO), "test_app")
        await logger.info("hello", logger="legacy-name")
        entry = logger.buffer[-1]
        await logger.close()
        return entry

    entry = run(scenario())
    assert entry.app_name == "legacy-name"


def test_default_app_name_used_when_neither_spelling_present():
    async def scenario():
        logger = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO), "test_app")
        await logger.info("hello")
        entry = logger.buffer[-1]
        await logger.close()
        return entry

    entry = run(scenario())
    assert entry.app_name == "crew_logger.test_app"


def test_level_name_reaches_log_entry_on_async_path():
    async def scenario():
        logger = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO), "test_app")
        await logger.info("hello", level_name="INFO_CUSTOM")
        entry = logger.buffer[-1]
        await logger.close()
        return entry

    entry = run(scenario())
    assert entry.level_name == "INFO_CUSTOM"


def test_metadata_reaches_log_entry_on_async_path():
    async def scenario():
        logger = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO), "test_app")
        await logger.info("hello", metadata={"app_instance": "acme.example.com"})
        entry = logger.buffer[-1]
        await logger.close()
        return entry

    entry = run(scenario())
    assert entry.metadata == {"app_instance": "acme.example.com"}
