"""Follow-ups from the await-writes-through review.

Cancelled awaits while the writer is busy, the cap on what they leave behind,
signal re-entry and fork after an awaited log.
"""

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import threading
from typing import List

import pytest

from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
from crew_logger.client.models import LogEntry
from crew_logger.handlers.base import LogHandler

posix_only = pytest.mark.skipif(
    not (hasattr(os, "fork") and hasattr(__import__("signal"), "SIGALRM")),
    reason="needs os.fork and SIGALRM",
)


class _Gated(LogHandler):
    """Inline handler whose first write waits until ``gate`` is set."""

    writes_inline = True

    def __init__(self, config) -> None:
        super().__init__(config)
        self.seen: List[str] = []
        self.gate = threading.Event()
        self.entered = threading.Event()
        self._first = True

    def write_blocking(self, entries: List[LogEntry]) -> bool:
        if self._first:
            self._first = False
            self.entered.set()
            assert self.gate.wait(10)
        self.seen.extend(e.message for e in entries)
        return True

    async def write(self, entries: List[LogEntry]) -> bool:
        return self.write_blocking(entries)

    async def flush(self) -> bool:
        return True


async def _wait_until(predicate, seconds: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while not predicate():
        assert loop.time() < end, "timed out"
        await asyncio.sleep(0.01)


def test_a_line_cancelled_while_the_writer_is_busy_is_still_written_once():
    """A's write holds the writer; B queues behind it and is cancelled. B is
    written anyway, without any later call or flush to rescue it."""

    async def run() -> List[str]:
        log = CrewLogger(ConsoleLogConfig(level=LogLevel.DEBUG), "t")
        gated = _Gated(log.config)
        log.handlers[:] = [gated]
        a = asyncio.create_task(log.info("A"))
        await _wait_until(gated.entered.is_set)
        b = asyncio.create_task(log.info("B"))
        await asyncio.sleep(0.05)  # B is in the buffer, its drain queued
        b.cancel()
        with pytest.raises(asyncio.CancelledError):
            await b
        gated.gate.set()
        await a
        await _wait_until(lambda: len(gated.seen) >= 2)
        await asyncio.sleep(0.2)  # a duplicate would show up here
        return gated.seen

    assert asyncio.run(run()) == ["A", "B"]


def test_lines_left_by_cancelled_awaits_are_capped_and_the_drops_are_reported(capsys):
    async def run() -> tuple[List[str], int]:
        log = CrewLogger(ConsoleLogConfig(level=LogLevel.DEBUG, max_buffer_size=3), "t")
        gated = _Gated(log.config)
        log.handlers[:] = [gated]
        first = asyncio.create_task(log.info("A"))
        await _wait_until(gated.entered.is_set)
        for i in range(1, 6):
            task = asyncio.create_task(log.info(f"X{i}"))
            await asyncio.sleep(0.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        live = asyncio.create_task(log.info("live"))
        await asyncio.sleep(0.05)
        sync = threading.Thread(target=log.info_sync, args=("sync",))
        sync.start()
        await asyncio.sleep(0.05)
        gated.gate.set()
        await asyncio.gather(first, live)
        await asyncio.to_thread(sync.join)
        await log.flush()
        return gated.seen, log.dropped_entries

    seen, dropped = asyncio.run(run())
    # X1 and X2 are the oldest abandoned lines past the cap of 3. A live await
    # and a sync call are never dropped.
    assert seen == ["A", "X3", "X4", "X5", "live", "sync"]
    assert dropped == 2
    assert "2 dropped so far" in capsys.readouterr().err


@posix_only
def test_a_signal_handler_that_logs_while_a_write_is_in_progress_loses_and_repeats_nothing():
    script = textwrap.dedent(
        """
        import json, signal, time
        from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
        from crew_logger.handlers.base import LogHandler

        seen = []

        class Slow(LogHandler):
            writes_inline = True
            def write_blocking(self, entries):
                if any(e.message == "outer" for e in entries):
                    time.sleep(0.6)  # the alarm fires in here
                seen.extend(e.message for e in entries)
                return True
            async def write(self, entries):
                return self.write_blocking(entries)
            async def flush(self):
                return True

        config = ConsoleLogConfig(level=LogLevel.DEBUG)
        log = CrewLogger(config, "t")
        log.handlers[:] = [Slow(config)]
        signal.signal(signal.SIGALRM, lambda *_: log.info_sync("from-signal"))
        signal.setitimer(signal.ITIMER_REAL, 0.2)
        log.info_sync("outer")
        log.info_sync("after")
        print(json.dumps(seen))
        """
    )
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert sorted(json.loads(done.stdout.splitlines()[-1])) == [
        "after",
        "from-signal",
        "outer",
    ]


@posix_only
def test_fork_after_an_awaited_log_gives_the_child_a_working_writer(tmp_path):
    out = tmp_path / "fork.txt"
    script = textwrap.dedent(
        f"""
        import asyncio, os, signal, sys
        from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
        from crew_logger.handlers.base import LogHandler

        class H(LogHandler):
            writes_inline = True
            def write_blocking(self, entries):
                with open({str(out)!r}, "a") as f:
                    for e in entries:
                        f.write(e.message + chr(10))
                return True
            async def write(self, entries):
                return self.write_blocking(entries)
            async def flush(self):
                return True

        config = ConsoleLogConfig(level=LogLevel.DEBUG)
        log = CrewLogger(config, "t")
        log.handlers[:] = [H(config)]

        async def say(msg):
            await log.info(msg)

        asyncio.run(say("parent-1"))  # starts the writer thread
        pid = os.fork()
        if pid == 0:
            signal.alarm(20)  # a hung child dies instead of hanging the test
            asyncio.run(say("child"))
            os._exit(0)
        _, status = os.waitpid(pid, 0)
        assert status == 0, status
        asyncio.run(say("parent-2"))
        """
    )
    subprocess.run([sys.executable, "-c", script], check=True, timeout=60)
    assert out.read_text().splitlines() == ["parent-1", "child", "parent-2"]
