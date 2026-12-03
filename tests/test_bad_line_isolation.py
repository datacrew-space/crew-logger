"""One entry that cannot be rendered must not take its neighbours down.

A lone surrogate cannot be encoded as UTF-8, and an extra whose ``__str__``
raises cannot be serialised. Every handler formats and encodes each entry on its
own, skips the bad one (counted on stderr, never its content) and writes the
rest once. Only the bad entry's own await gets False.
"""

import asyncio
import json
from typing import Any, Dict, List

import pytest

from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel
from crew_logger.client.models import LogEntry
from crew_logger.handlers.base import LogHandler
from crew_logger.handlers.cloud.datadog import DatadogHandler
from crew_logger.handlers.cloud.langsmith import LangSmithHandler
from crew_logger.handlers.http import HttpLogConfig, HttpLogHandler

SURROGATE = "bad\ud800line"


class _Boom:
    def __str__(self) -> str:
        raise RuntimeError("secret-looking-content")


def _config(kind: str, fmt: str, tmp_path) -> ConsoleLogConfig:
    if kind == "file":
        return ConsoleLogConfig(
            level=LogLevel.DEBUG,
            output_mode="file",
            destination=str(tmp_path / "o.log"),
            format=fmt,
        )
    return ConsoleLogConfig(level=LogLevel.DEBUG, format=fmt)


def _logger(kind: str, fmt: str, tmp_path) -> CrewLogger:
    from crew_logger import MultiHandlerLogConfig
    from crew_logger.configs.multi_handler import HandlerConfig

    return CrewLogger(
        MultiHandlerLogConfig(
            handlers=[HandlerConfig(type=kind, config=_config(kind, fmt, tmp_path))],
            level=LogLevel.DEBUG,
        ),
        "t",
    )


def _bad_call(log: CrewLogger, how: str):
    if how == "surrogate":
        return log.info(SURROGATE)
    return log.info("bad", extra={"x": _Boom()})


CASES = [
    ("file", "text", "surrogate"),
    ("file", "json", "str-raises"),
    ("console", "text", "surrogate"),
    ("console", "json", "str-raises"),
]


@pytest.mark.parametrize(("kind", "fmt", "how"), CASES)
def test_only_the_bad_entrys_own_await_gets_false(kind, fmt, how, tmp_path, capsys):
    async def run() -> List[bool]:
        log = _logger(kind, fmt, tmp_path)

        async def one(i: int) -> bool:
            if i == 4:
                return await _bad_call(log, how)
            return await log.info(f"good{i}")

        # Hold the writer so all ten share a group.
        return list(await asyncio.gather(*[one(i) for i in range(10)]))

    results = asyncio.run(run())
    assert results == [i != 4 for i in range(10)]
    captured = capsys.readouterr()
    text = (
        (tmp_path / "o.log").read_text(encoding="utf-8")
        if kind == "file"
        else captured.out
    )
    for i in range(10):
        assert (f"good{i}" in text) == (i != 4), (i, text)
    assert text.count("good") == 9
    assert "skipped 1 entry" in captured.err
    assert "secret-looking-content" not in captured.err
    assert "bad" not in captured.err.replace("skipped", "")  # no raw content


def test_a_bad_entry_does_not_fail_the_sync_caller_or_the_good_ones(tmp_path):
    log = _logger("file", "text", tmp_path)
    log.info_sync("one")
    log.info_sync(SURROGATE)
    log.info_sync("two")
    text = (tmp_path / "o.log").read_text(encoding="utf-8")
    assert "one" in text
    assert "two" in text
    assert "bad" not in text


def _entries(log: CrewLogger) -> List[LogEntry]:
    out = []
    for kwargs in ({"extra": {"x": 1}}, {"extra": {"x": _Boom()}}, {"extra": {"x": 3}}):
        entry = log._make_entry(LogLevel.INFO, "m", kwargs)
        assert entry is not None
        out.append(entry)
    return out


def _unserialisable(log: CrewLogger) -> List[LogEntry]:
    """Three entries; the middle one cannot be turned into a dict at all."""
    entries = _entries(log)

    def broken() -> Dict[str, Any]:
        raise RuntimeError("secret-looking-content")

    entries[1].to_dict = broken  # type: ignore[method-assign]
    return entries


def _plain_logger() -> CrewLogger:
    return CrewLogger(ConsoleLogConfig(level=LogLevel.DEBUG), "t")


def test_http_handler_sends_the_good_entries_of_a_batch(monkeypatch, capsys):
    sent: Dict[str, Any] = {}

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def fake_urlopen(req, timeout):  # noqa: ARG001
        sent["body"] = json.loads(req.data)
        return _Resp()

    monkeypatch.setattr("crew_logger.handlers.http.urlopen", fake_urlopen)
    handler = HttpLogHandler(
        HttpLogConfig(endpoint_url="http://x", api_key="k", service_name="s")
    )
    assert handler.write_blocking(_unserialisable(_plain_logger())) is True
    assert len(sent["body"]["entries"]) == 2
    assert "skipped 1 entry" in capsys.readouterr().err


def test_datadog_handler_sends_the_good_entries_of_a_batch(monkeypatch, capsys):
    import requests

    from crew_logger.configs.cloud import DatadogLogConfig

    sent: Dict[str, Any] = {}

    class _Resp:
        status_code = 202

    def fake_post(_url, json=None, **_kw):
        sent["body"] = json
        return _Resp()

    monkeypatch.setattr(requests, "post", fake_post)
    handler = DatadogHandler(DatadogLogConfig(api_key="k"))  # pragma: allowlist secret
    assert handler.write_blocking(_unserialisable(_plain_logger())) is True
    assert len(sent["body"]) == 2
    assert "skipped 1 entry" in capsys.readouterr().err


def test_langsmith_handler_sends_the_good_entries_of_a_batch(monkeypatch, capsys):
    from crew_logger.configs.cloud import LangSmithLogConfig

    handler = LangSmithHandler.__new__(LangSmithHandler)
    LogHandler.__init__(
        handler, LangSmithLogConfig(api_key="k")
    )  # pragma: allowlist secret
    import itertools

    handler._order_counter = itertools.count()
    handler.project_name = "p"
    handler.tags = []
    handler.run_type = "tool"
    sent: List[Dict[str, Any]] = []
    monkeypatch.setattr(handler, "_send_with_retry", sent.append)
    assert handler.write_blocking(_unserialisable(_plain_logger())) is True
    assert len(sent) == 2
    assert "skipped 1 entry" in capsys.readouterr().err
