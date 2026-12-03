"""Awaited log calls that arrive while the writer is busy share one thread hop.

Each await still returns only after its own line is written, order is the order
of the calls, and a cancelled or failing neighbour changes nothing for the rest.
"""

import asyncio
import threading
from typing import List

import pytest

from crew_logger import (
    ConsoleLogConfig,
    CrewLogger,
    LogLevel,
    logger as logger_module,
)
from crew_logger.client.models import LogEntry
from crew_logger.handlers.base import LogHandler


class _Recorder(LogHandler):
    """Inline handler. ``gate`` (when given) holds the first write until set."""

    writes_inline = True

    def __init__(self, config, gated: bool = False, delay: float = 0.0) -> None:
        super().__init__(config)
        self.seen: List[str] = []
        self.batches: List[int] = []
        self.gate = threading.Event()
        self.entered = threading.Event()
        self._first = gated
        self.delay = delay

    def write_blocking(self, entries: List[LogEntry]) -> bool:
        if self._first:
            self._first = False
            self.entered.set()
            assert self.gate.wait(10)
        if self.delay:
            threading.Event().wait(self.delay)
        self.batches.append(len(entries))
        self.seen.extend(e.message for e in entries)
        return True

    async def write(self, entries: List[LogEntry]) -> bool:
        return self.write_blocking(entries)

    async def flush(self) -> bool:
        return True


class _Failing(_Recorder):
    def write_blocking(self, _entries: List[LogEntry]) -> bool:
        raise OSError("disk full")


def _logger(*handlers: LogHandler, **config) -> CrewLogger:
    log = CrewLogger(ConsoleLogConfig(level=LogLevel.DEBUG, **config), "t")
    log.handlers[:] = list(handlers)
    return log


async def _until(predicate, seconds: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while not predicate():
        assert loop.time() < end, "timed out"
        await asyncio.sleep(0.01)


async def _hold_writer(log: CrewLogger, rec: _Recorder) -> "asyncio.Task[bool]":
    """Start a write that blocks the writer thread, and wait until it does."""
    first = asyncio.create_task(log.info("A"))
    await _until(rec.entered.is_set)
    return first


def test_concurrent_awaits_use_fewer_thread_hops_than_entries():
    async def run() -> tuple[int, List[str]]:
        rec = _Recorder(ConsoleLogConfig(level=LogLevel.DEBUG), delay=0.005)
        log = _logger(rec)
        hops = 0
        original = log._drain_to_inline

        def counting(*args, **kwargs):
            nonlocal hops
            hops += 1
            return original(*args, **kwargs)

        log._drain_to_inline = counting
        await asyncio.gather(*[log.info(f"m{i}") for i in range(60)])
        return hops, rec.seen

    hops, seen = asyncio.run(run())
    assert sorted(seen) == sorted(f"m{i}" for i in range(60))
    assert hops <= 20, hops


def test_order_is_the_order_of_the_calls_across_sync_and_awaited():
    async def run() -> List[str]:
        rec = _Recorder(ConsoleLogConfig(level=LogLevel.DEBUG), gated=True)
        log = _logger(rec)
        first = await _hold_writer(log, rec)
        tasks = []
        for i in (1, 2, 3):
            tasks.append(asyncio.create_task(log.info(f"B{i}")))
            await asyncio.sleep(0.01)
        sync = threading.Thread(target=log.info_sync, args=("S",))
        sync.start()
        await asyncio.sleep(0.05)
        tasks.append(asyncio.create_task(log.info("B4")))
        await asyncio.sleep(0.01)
        rec.gate.set()
        await asyncio.gather(first, *tasks)
        await asyncio.to_thread(sync.join)
        return rec.seen

    assert asyncio.run(run()) == ["A", "B1", "B2", "B3", "S", "B4"]


def test_one_handler_failing_does_not_fail_or_lose_the_others(capsys):
    async def run() -> tuple[List[bool], List[str]]:
        bad = _Failing(ConsoleLogConfig(level=LogLevel.DEBUG))
        good = _Recorder(ConsoleLogConfig(level=LogLevel.DEBUG), delay=0.005)
        log = _logger(bad, good)
        results = await asyncio.gather(*[log.info(f"m{i}") for i in range(10)])
        return list(results), good.seen

    results, seen = asyncio.run(run())
    assert sorted(seen) == sorted(f"m{i}" for i in range(10))
    assert len(seen) == 10  # none twice
    assert "OSError" in capsys.readouterr().err
    assert len(results) == 10  # every await returned


def test_cancelling_one_await_in_a_group_leaves_the_others_and_writes_it_once():
    async def run() -> List[str]:
        rec = _Recorder(ConsoleLogConfig(level=LogLevel.DEBUG), gated=True)
        log = _logger(rec)
        first = await _hold_writer(log, rec)
        tasks = []
        for i in (1, 2, 3):
            tasks.append(asyncio.create_task(log.info(f"B{i}")))
            await asyncio.sleep(0.01)
        tasks[1].cancel()
        rec.gate.set()
        await first
        await tasks[0]
        await tasks[2]
        with pytest.raises(asyncio.CancelledError):
            await tasks[1]
        await asyncio.sleep(0.2)
        return rec.seen

    assert asyncio.run(run()) == ["A", "B1", "B2", "B3"]


def test_a_group_is_bounded():
    async def run() -> tuple[List[int], int]:
        rec = _Recorder(ConsoleLogConfig(level=LogLevel.DEBUG), gated=True)
        log = _logger(rec)
        first = await _hold_writer(log, rec)
        tasks = [asyncio.create_task(log.info(f"m{i}")) for i in range(1000)]
        await asyncio.sleep(0.2)
        rec.gate.set()
        await asyncio.gather(first, *tasks)
        assert rec.seen == ["A"] + [f"m{i}" for i in range(1000)]
        return rec.batches, len(rec.seen)

    batches, total = asyncio.run(run())
    assert total == 1001
    assert max(batches) <= logger_module._MAX_WRITE_GROUP


def test_flush_and_close_in_the_middle_of_a_group_lose_nothing():
    async def run() -> List[str]:
        rec = _Recorder(ConsoleLogConfig(level=LogLevel.DEBUG), gated=True)
        log = _logger(rec)
        first = await _hold_writer(log, rec)
        tasks = []
        for i in (1, 2, 3):
            tasks.append(asyncio.create_task(log.info(f"B{i}")))
            await asyncio.sleep(0.01)
        flushing = asyncio.create_task(log.flush())
        await asyncio.sleep(0.02)
        closing = asyncio.create_task(log.close())
        rec.gate.set()
        await asyncio.gather(first, flushing, closing, *tasks)
        return rec.seen

    assert asyncio.run(run()) == ["A", "B1", "B2", "B3"]


def test_awaits_on_two_loops_never_share_a_hop():
    """A hop's future belongs to the loop that submitted it. The second loop
    must submit its own, or it awaits a foreign future and never returns."""
    rec = _Recorder(ConsoleLogConfig(level=LogLevel.DEBUG), gated=True)
    log = _logger(rec)
    results: dict[str, bool] = {}
    errors: List[BaseException] = []

    def on_new_loop(name: str) -> None:
        async def go() -> None:
            results[name] = await asyncio.wait_for(log.info(name), 10)

        try:
            asyncio.run(go())
        except BaseException as exc:  # noqa: BLE001  # surface any failure to the test thread
            errors.append(exc)

    first = threading.Thread(target=on_new_loop, args=("L1",))
    first.start()
    assert rec.entered.wait(5)  # L1's hop holds the writer
    second = threading.Thread(target=on_new_loop, args=("L2",))
    second.start()
    third = threading.Thread(target=on_new_loop, args=("L3",))
    third.start()
    threading.Event().wait(0.3)  # L2 and L3 have queued their own hops
    rec.gate.set()
    for t in (first, second, third):
        t.join(15)
        assert not t.is_alive(), "an await on another loop never returned"
    assert not errors, errors
    assert results == {"L1": True, "L2": True, "L3": True}
    assert sorted(rec.seen) == ["L1", "L2", "L3"]


def test_close_while_the_writer_is_mid_group_loses_nothing_and_logging_continues():
    async def run() -> List[str]:
        rec = _Recorder(ConsoleLogConfig(level=LogLevel.DEBUG), gated=True)
        log = _logger(rec)
        first = await _hold_writer(log, rec)
        tasks = [asyncio.create_task(log.info(f"m{i}")) for i in range(600)]
        await asyncio.sleep(0.2)  # 600 lines wait: three groups
        closing = asyncio.create_task(log.close())
        await asyncio.sleep(0.05)
        assert not closing.done()  # close waits for the lines ahead of it
        rec.gate.set()
        await asyncio.gather(first, closing, *tasks)
        assert rec.seen == ["A"] + [f"m{i}" for i in range(600)]
        assert await log.info("after-close") is True  # the writer still works
        return rec.seen

    assert asyncio.run(run())[-1] == "after-close"
