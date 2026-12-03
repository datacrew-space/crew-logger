"""What a ``*_sync`` call guarantees when it returns, inside and outside a loop.

The promise: when ``log.warning_sync(...)`` returns, the entry has been handed to the
console and file handlers, in call order. Remote handlers (anything that does
network I/O) are queued and delivered by the batch trigger, the interval flush,
``flush()``/``close()`` and at interpreter exit. Everything here goes through real
handlers, real files, real subprocesses and a real local HTTP server.
"""

import asyncio
import http.server
import json
import subprocess
import sys
import textwrap
import threading
import time
from typing import List

import pytest

from crew_logger import (
    ConsoleLogConfig,
    CrewLogger,
    LogLevel,
    MultiHandlerLogConfig,
)
from crew_logger.client.models import LogEntry
from crew_logger.configs.multi_handler import HandlerConfig
from crew_logger.handlers.base import LogHandler


def _console_and_file(path, **kwargs) -> MultiHandlerLogConfig:
    return MultiHandlerLogConfig(
        handlers=[
            HandlerConfig(
                type="console",
                config=ConsoleLogConfig(level=LogLevel.DEBUG, format="text"),
            ),
            HandlerConfig(
                type="file",
                config=ConsoleLogConfig(
                    level=LogLevel.DEBUG,
                    output_mode="file",
                    destination=str(path),
                    format="json",
                ),
            ),
        ],
        level=LogLevel.DEBUG,
        **kwargs,
    )


class RecordingHandler(LogHandler):
    """A handler that, like a network handler, only offers async ``write``."""

    def __init__(self, config) -> None:
        super().__init__(config)
        self.seen: List[str] = []
        self.delay = 0.0

    async def write(self, entries: List[LogEntry]) -> bool:
        if self.delay:
            await asyncio.sleep(self.delay)
        self.seen.extend(e.message for e in entries)
        return True

    async def flush(self) -> bool:
        return True


def _messages(path) -> List[str]:
    if not path.exists():
        return []
    return [json.loads(line)["message"] for line in path.read_text().splitlines()]


def test_sync_call_in_a_running_loop_is_on_the_console_when_it_returns(
    tmp_path, capsys
):
    async def run() -> None:
        log = CrewLogger(_console_and_file(tmp_path / "a.log"), "t")
        log.warning_sync("lost-in-loop")
        assert "lost-in-loop" in capsys.readouterr().out  # no await, no flush

    asyncio.run(run())


def test_sync_call_in_a_running_loop_is_in_the_file_when_it_returns(tmp_path):
    path = tmp_path / "a.log"

    async def run() -> None:
        log = CrewLogger(_console_and_file(path), "t")
        log.error_sync("file-in-loop")
        assert _messages(path) == ["file-in-loop"]

    asyncio.run(run())


def _kill_after_first_line(script: str) -> str:
    """Run ``script`` with stdout piped, kill it once it prints a line, return output."""
    proc = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    lines: List[str] = []
    reader = threading.Thread(
        target=lambda: lines.append(proc.stdout.readline()), daemon=True
    )
    reader.start()
    reader.join(timeout=15)
    proc.kill()  # no shutdown, no atexit
    proc.wait()
    return "".join(lines)


def test_piped_process_killed_after_a_sync_call_in_a_loop_still_printed_it():
    out = _kill_after_first_line(
        """
        import asyncio
        from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
        async def main():
            log = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO, format="text"), "t")
            log.warning_sync("survives-kill-in-loop")
            await asyncio.sleep(60)
        asyncio.run(main())
        """
    )
    assert "survives-kill-in-loop" in out


def test_piped_process_killed_after_a_sync_call_outside_a_loop_still_printed_it():
    out = _kill_after_first_line(
        """
        import time
        from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
        log = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO, format="text"), "t")
        log.warning_sync("survives-kill-no-loop")
        time.sleep(60)
        """
    )
    assert "survives-kill-no-loop" in out


def test_piped_process_killed_after_an_await_call_in_a_loop_still_printed_it():
    out = _kill_after_first_line(
        """
        import asyncio
        from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
        async def main():
            log = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO, format="text"), "t")
            await log.warning("await-survives-kill")
            await asyncio.sleep(60)
        asyncio.run(main())
        """
    )
    assert "await-survives-kill" in out


def test_await_call_is_in_console_and_file_when_the_await_returns(tmp_path, capsys):
    path = tmp_path / "aw.log"

    async def run() -> None:
        log = CrewLogger(_console_and_file(path), "t")
        await log.warning("written-by-await")
        assert _messages(path) == ["written-by-await"]
        assert "written-by-await" in capsys.readouterr().out

    asyncio.run(run())


def test_order_is_kept_between_sync_and_async_calls(tmp_path):
    path = tmp_path / "order.log"

    async def run() -> None:
        log = CrewLogger(_console_and_file(path), "t")
        await log.info("1-async")
        log.info_sync("2-sync")
        await log.info("3-async")
        log.info_sync("4-sync")
        await log.close()

    asyncio.run(run())
    assert _messages(path) == ["1-async", "2-sync", "3-async", "4-sync"]


def test_no_line_is_written_twice(tmp_path):
    path = tmp_path / "dup.log"

    async def run() -> None:
        log = CrewLogger(_console_and_file(path), "t")
        for i in range(5):
            log.info_sync(f"s{i}")
            await log.info(f"a{i}")
        await log.flush()
        await log.flush()
        await log.close()

    asyncio.run(run())
    msgs = _messages(path)
    assert len(msgs) == 10
    assert len(set(msgs)) == 10


def test_threads_do_not_lose_or_duplicate_entries(tmp_path):
    path = tmp_path / "threads.log"
    log = CrewLogger(_console_and_file(path), "t")

    def worker(n: int) -> None:
        for i in range(25):
            log.info_sync(f"t{n}-{i}")

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    msgs = _messages(path)
    assert len(msgs) == 200
    assert len(set(msgs)) == 200
    for n in range(8):  # per-thread order kept
        mine = [m for m in msgs if m.startswith(f"t{n}-")]
        assert mine == [f"t{n}-{i}" for i in range(25)]


def test_a_sync_call_inside_a_loop_from_a_worker_thread_is_written(tmp_path):
    path = tmp_path / "wt.log"

    async def run() -> None:
        log = CrewLogger(_console_and_file(path), "t")
        await asyncio.to_thread(log.info_sync, "from-worker-thread")
        assert _messages(path) == ["from-worker-thread"]

    asyncio.run(run())


def test_redaction_still_applies_to_inline_writes(tmp_path):
    path = tmp_path / "r.log"

    async def run() -> None:
        log = CrewLogger(_console_and_file(path), "t")
        fake = {"api_key": "fake-secret-value"}  # pragma: allowlist secret
        log.info_sync("with secret", extra=fake)

    asyncio.run(run())
    assert "fake-secret-value" not in path.read_text()
    assert "[REDACTED]" in path.read_text()


def test_a_bad_entry_raises_to_the_caller_in_a_loop(tmp_path):
    async def run() -> None:
        log = CrewLogger(_console_and_file(tmp_path / "x.log"), "t")
        with pytest.raises(ValueError):
            log.log_sync("not-a-level", "bad")  # type: ignore[arg-type]

    asyncio.run(run())


def test_a_failing_handler_is_reported_on_stderr_and_does_not_raise(tmp_path, capsys):
    async def run() -> None:
        log = CrewLogger(_console_and_file(tmp_path / "f.log"), "t")
        log.handlers[1].file_path = str(tmp_path / "missing-dir" / "f.log")
        log.info_sync("still-on-console")

    asyncio.run(run())
    captured = capsys.readouterr()
    assert "still-on-console" in captured.out
    assert "FileHandler" in captured.err


def test_the_interval_flush_really_fires_for_a_remote_handler():
    async def run() -> List[str]:
        config = ConsoleLogConfig(level=LogLevel.DEBUG)
        config.flush_interval = 0.2  # type: ignore[assignment]
        log = CrewLogger(config, "t")
        remote = RecordingHandler(config)
        log.handlers.append(remote)
        log.info_sync("queued-by-sync")
        await log.info("queued-by-await")
        assert remote.seen == []  # queued, not delivered on return
        await asyncio.sleep(0.6)
        return remote.seen

    assert asyncio.run(run()) == ["queued-by-sync", "queued-by-await"]


def test_the_interval_flush_fires_when_the_logger_was_built_outside_any_loop():
    log = CrewLogger(ConsoleLogConfig(level=LogLevel.DEBUG), "t")
    log.config.flush_interval = 0.2  # type: ignore[assignment]
    remote = RecordingHandler(log.config)
    log.handlers.append(remote)

    async def run() -> None:
        log.info_sync("first-loop")
        await asyncio.sleep(0.6)

    asyncio.run(run())
    assert remote.seen == ["first-loop"]
    # A second loop (the first one is closed) must get a working interval flush.

    async def again() -> None:
        log.info_sync("second-loop")
        await asyncio.sleep(0.6)

    asyncio.run(again())
    assert remote.seen == ["first-loop", "second-loop"]


def test_remote_entries_keep_order_across_overlapping_flushes():
    async def run() -> List[str]:
        log = CrewLogger(ConsoleLogConfig(level=LogLevel.DEBUG), "t")
        remote = RecordingHandler(log.config)
        remote.delay = 0.05
        log.handlers.append(remote)
        log.info_sync("one")
        first = asyncio.create_task(log.flush())
        await asyncio.sleep(0.01)
        log.info_sync("two")
        second = asyncio.create_task(log.flush())
        await asyncio.gather(first, second)
        await log.flush()
        return remote.seen

    assert asyncio.run(run()) == ["one", "two"]


def test_a_full_remote_batch_is_sent_without_waiting_for_the_interval():
    async def run() -> int:
        config = ConsoleLogConfig(level=LogLevel.DEBUG, batch_size=3)
        log = CrewLogger(config, "t")
        remote = RecordingHandler(config)
        log.handlers.append(remote)
        for i in range(3):
            log.info_sync(f"b{i}")
        await asyncio.sleep(0.1)
        return len(remote.seen)

    assert asyncio.run(run()) == 3


def test_await_log_queues_only_the_remote_handler_until_flush():
    async def run() -> None:
        log = CrewLogger(ConsoleLogConfig(level=LogLevel.DEBUG), "t")
        remote = RecordingHandler(log.config)
        log.handlers.append(remote)
        await log.warning("queued-for-remote")
        assert remote.seen == []
        await log.flush()
        assert remote.seen == ["queued-for-remote"]

    asyncio.run(run())


def test_buffered_async_entries_are_flushed_at_interpreter_exit(tmp_path):
    out = tmp_path / "atexit.txt"
    script = textwrap.dedent(
        f"""
        import asyncio
        from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
        from crew_logger.handlers.base import LogHandler

        class H(LogHandler):
            async def write(self, entries):
                with open({str(out)!r}, "a") as f:
                    for e in entries:
                        f.write(e.message + "\\n")
                return True
            async def flush(self):
                return True

        async def main():
            config = ConsoleLogConfig(level=LogLevel.DEBUG)
            log = CrewLogger(config, "t")
            log.handlers.append(H(config))
            await log.info("async-then-exit")
            log.info_sync("sync-then-exit")

        asyncio.run(main())
        """
    )
    subprocess.run([sys.executable, "-c", script], check=True, timeout=60)
    assert out.read_text().splitlines() == ["async-then-exit", "sync-then-exit"]


def test_http_handler_entries_are_delivered_at_interpreter_exit():
    received: List[dict] = []

    class Ingest(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.extend(json.loads(body)["entries"])
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Ingest)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        script = textwrap.dedent(
            f"""
            import asyncio
            from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
            from crew_logger.handlers.http import HttpLogConfig, HttpLogHandler

            async def main():
                config = ConsoleLogConfig(level=LogLevel.DEBUG)
                log = CrewLogger(config, "t")
                log.handlers.append(HttpLogHandler(HttpLogConfig(
                    level=LogLevel.DEBUG,
                    endpoint_url="http://127.0.0.1:{server.server_port}/",
                    api_key="fake-test-key",  # pragma: allowlist secret
                    service_name="svc",
                )))
                log.warning_sync("sent-at-exit")

            asyncio.run(main())
            """
        )
        subprocess.run([sys.executable, "-c", script], check=True, timeout=60)
        deadline = time.time() + 5
        while not received and time.time() < deadline:
            time.sleep(0.05)
    finally:
        server.shutdown()
    assert [e["message"] for e in received] == ["sent-at-exit"]


def test_a_handler_that_logs_through_its_own_logger_does_not_hang():
    class Chatty(RecordingHandler):
        log: CrewLogger

        async def write(self, entries: List[LogEntry]) -> bool:
            await self.log.info("from-inside-write")  # batch_size=1: full again
            return await super().write(entries)

    async def run() -> None:
        config = ConsoleLogConfig(level=LogLevel.DEBUG, batch_size=1)
        log = CrewLogger(config, "t")
        handler = Chatty(config)
        handler.log = log
        log.handlers.append(handler)
        await asyncio.wait_for(log.info("outer"), 3)
        await asyncio.wait_for(log.flush(), 3)

    asyncio.run(run())


def test_entries_of_a_send_cancelled_mid_flight_are_not_lost_or_duplicated():
    class SlowOnce(RecordingHandler):
        calls = 0

        async def write(self, entries: List[LogEntry]) -> bool:
            SlowOnce.calls += 1
            if SlowOnce.calls == 1:
                await asyncio.sleep(30)  # cancelled here
            return await super().write(entries)

    async def start() -> None:
        log.info_sync("cancelled-batch")
        task = asyncio.create_task(log.flush())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    log = CrewLogger(ConsoleLogConfig(level=LogLevel.DEBUG), "t")
    remote = SlowOnce(log.config)
    log.handlers.append(remote)
    asyncio.run(start())
    log._flush_at_exit()  # what the interpreter does at exit
    log._flush_at_exit()
    assert remote.seen == ["cancelled-batch"]


def test_a_reentrant_call_from_a_handler_does_not_duplicate_a_batch():
    """A signal handler that logs while a batch is being written looks like this."""

    class Inline(LogHandler):
        writes_inline = True

        def __init__(self, config) -> None:
            super().__init__(config)
            self.seen: List[str] = []
            self.reenter = True

        def write_blocking(self, entries: List[LogEntry]) -> bool:
            if self.reenter:
                self.reenter = False
                log.info_sync("reentrant")
            self.seen.extend(e.message for e in entries)
            return True

        async def write(self, entries: List[LogEntry]) -> bool:
            return self.write_blocking(entries)

        async def flush(self) -> bool:
            return True

    log = CrewLogger(ConsoleLogConfig(level=LogLevel.DEBUG), "t")
    inline = Inline(log.config)
    log.handlers[:] = [inline]
    log.info_sync("one")
    log.info_sync("two")
    assert sorted(inline.seen) == ["one", "reentrant", "two"]


def test_exit_flush_has_one_total_budget_and_reports_what_it_dropped():
    script = textwrap.dedent(
        """
        import time
        from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
        from crew_logger.handlers.base import LogHandler

        class Stuck(LogHandler):
            async def write(self, entries):
                return True
            def write_blocking(self, entries):
                time.sleep(60)
                return True
            async def flush(self):
                return True

        config = ConsoleLogConfig(level=LogLevel.INFO)
        loggers = []
        for name in "abc":
            log = CrewLogger(config, name)
            log.handlers[:] = [Stuck(config)]
            loggers.append(log)
        import asyncio
        async def main():
            for log in loggers:
                await log.info("pending")
        asyncio.run(main())
        """
    )
    started = time.time()
    done = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=40,
        env={**__import__("os").environ, "CREW_LOGGER_EXIT_FLUSH_SECONDS": "1"},
    )
    assert time.time() - started < 15  # three stuck loggers, not 3 x 60 s
    assert "dropped 3 entries" in done.stderr


@pytest.mark.skipif(not hasattr(__import__("os"), "fork"), reason="needs os.fork")
def test_a_forked_child_does_not_redeliver_the_parents_pending_entries(tmp_path):
    out = tmp_path / "fork.txt"
    script = textwrap.dedent(
        f"""
        import asyncio, os, sys
        from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
        from crew_logger.handlers.base import LogHandler

        class H(LogHandler):
            async def write(self, entries):
                return self.write_blocking(entries)
            def write_blocking(self, entries):
                with open({str(out)!r}, "a") as f:
                    for e in entries:
                        f.write(f"{{os.getpid() == PARENT}} {{e.message}}\\n")
                return True
            async def flush(self):
                return True

        PARENT = os.getpid()
        config = ConsoleLogConfig(level=LogLevel.INFO)
        log = CrewLogger(config, "t")
        log.handlers[:] = [H(config)]
        async def main():
            await log.info("pending-at-fork")
        asyncio.run(main())
        pid = os.fork()
        if pid == 0:
            sys.exit(0)  # runs atexit in the child
        os.waitpid(pid, 0)
        """
    )
    subprocess.run([sys.executable, "-c", script], check=True, timeout=60)
    assert out.read_text().splitlines() == ["True pending-at-fork"]


def test_a_full_stdout_pipe_slows_the_awaiting_coroutine_not_the_loop(tmp_path):
    """stdout is a pipe nobody reads. The coroutine that logs stalls; a second
    coroutine keeps ticking."""
    ticks = tmp_path / "ticks.txt"
    script = textwrap.dedent(
        f"""
        import asyncio, os
        from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel

        log = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO, format="text"), "t")
        count = 0

        async def spam():
            for _ in range(100000):
                await log.info("x" * 2000)

        async def tick():
            global count
            while True:
                await asyncio.sleep(0.01)
                count += 1

        async def main():
            asyncio.ensure_future(spam())
            asyncio.ensure_future(tick())
            await asyncio.sleep(2.0)
            with open({str(ticks)!r}, "w") as f:
                f.write(str(count))
            os._exit(0)  # the writer thread is stuck on the full pipe

        asyncio.run(main())
        """
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    try:
        deadline = time.time() + 20
        while not ticks.exists() and time.time() < deadline:
            time.sleep(0.1)
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()
        proc.stderr.close()
    assert ticks.exists(), "the event loop stopped"
    assert int(ticks.read_text()) > 60  # about 200 expected in 2 s


class _SlowInline(LogHandler):
    writes_inline = True

    def __init__(self, config, delay: float = 0.0) -> None:
        super().__init__(config)
        self.seen: List[str] = []
        self.delay = delay

    def write_blocking(self, entries: List[LogEntry]) -> bool:
        time.sleep(self.delay)
        self.seen.extend(e.message for e in entries)
        return True

    async def write(self, entries: List[LogEntry]) -> bool:
        return self.write_blocking(entries)

    async def flush(self) -> bool:
        return True


def test_a_cancelled_awaiting_caller_still_has_its_line_written_exactly_once():
    async def run() -> List[str]:
        log = CrewLogger(ConsoleLogConfig(level=LogLevel.DEBUG), "t")
        slow = _SlowInline(log.config, delay=0.3)
        log.handlers[:] = [slow]
        task = asyncio.create_task(log.info("cancelled-caller"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.8)
        await log.flush()
        return slow.seen

    assert asyncio.run(run()) == ["cancelled-caller"]


def test_concurrent_awaits_and_sync_calls_keep_call_order():
    async def run() -> List[str]:
        log = CrewLogger(ConsoleLogConfig(level=LogLevel.DEBUG), "t")
        slow = _SlowInline(log.config, delay=0.02)
        log.handlers[:] = [slow]
        first = asyncio.create_task(log.info("a1"))
        await asyncio.sleep(0)  # a1 has been called, its write is in flight
        log.info_sync("s2")
        second = asyncio.create_task(log.info("a3"))
        await asyncio.gather(first, second)
        return slow.seen

    assert asyncio.run(run()) == ["a1", "s2", "a3"]
