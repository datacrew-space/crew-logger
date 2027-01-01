"""Event, Log, Notification and NotificationLog: the classes and how they are emitted."""

import asyncio
import contextlib
import dataclasses
import datetime as dt
import functools
import json
import re
import socket
import sys
import types
from typing import Any, List

import pytest
from pydantic import ValidationError

import crew_logger
from crew_logger import (
    OPERATOR_ORGANIZATION,
    ConsoleLogConfig,
    CrewLogger,
    DatadogLogConfig,
    Event,
    EventOrigin,
    EventSubject,
    HttpLogConfig,
    LangSmithLogConfig,
    Log,
    LogLevel,
    MultiHandlerLogConfig,
    Notification,
    NotificationLog,
    Tier,
    build_config,
    correlation_manager,
)
from crew_logger.client.exceptions import (
    LogConfigError,
    LogEventError,
    LoggingError,
    LogTraceURLError,
)
from crew_logger.client.models import LogEntry
from crew_logger.configs.multi_handler import HandlerConfig
from crew_logger.handlers.base import LogHandler
from crew_logger.handlers.cloud.datadog import DatadogHandler
from crew_logger.handlers.cloud.langsmith import LangSmithHandler
from crew_logger.handlers.http import HttpLogHandler
from crew_logger.redaction import _default, register_sensitive_names

CANARY = "canary-value-7c1d"


class JobFailed(NotificationLog):
    type: str = "my-app.job.failed"
    tier: Tier = "attention"
    level: LogLevel = LogLevel.ERROR


def run_async(test: Any) -> Any:
    """Run an async test: this repository has no async pytest plugin."""

    @functools.wraps(test)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        asyncio.run(test(*args, **kwargs))

    return wrapper


def subject() -> EventSubject:
    return EventSubject(kind="job", id="j-1")


def event(**kwargs: Any) -> Event:
    return Event(**{"type": "my-app.job.seen", "subject": subject(), **kwargs})


# --- the classes -------------------------------------------------------------


def test_defaults_are_assigned_at_construction() -> None:
    e = event()
    assert re.fullmatch(r"[0-9a-f]{32}", e.id)
    assert e.id != event().id
    assert e.dedupe_key == e.id
    assert e.occurred_at.utcoffset() == dt.timedelta(0)
    assert e.host == socket.gethostname()
    assert e.organization == OPERATOR_ORGANIZATION == "operator"
    assert e.attributes == {}
    assert (e.status, e.origin, e.app, e.trace_id, e.session_id) == (None,) * 5


def test_explicit_dedupe_key_is_kept() -> None:
    assert event(dedupe_key="nightly").dedupe_key == "nightly"


def test_subclass_fixes_values_and_is_both_a_log_and_a_notification() -> None:
    failed = JobFailed(subject=subject(), message="boom")
    assert (failed.type, failed.tier) == ("my-app.job.failed", "attention")
    assert isinstance(failed, Log)
    assert isinstance(failed, Notification)
    assert isinstance(failed, Event)


@pytest.mark.parametrize(
    "bad",
    ["job", "My.job", "my-app.", ".job", "a.b c", "a.b\n", "a." + "b" * 119],
)
def test_type_must_be_dotted_lowercase(bad: str) -> None:
    with pytest.raises(ValidationError):
        event(type=bad)


def test_a_subclass_cannot_fix_an_invalid_type() -> None:
    class Bad(Event):
        type: str = "nodots"

    with pytest.raises(ValidationError):
        Bad(subject=subject())


@pytest.mark.parametrize(
    "kwargs",
    [
        {"occurred_at": dt.datetime(2026, 1, 1, 12, 0)},
        {"organization": ""},
        {"organization": "  "},
        {"dedupe_key": "k" * 301},
        {"surprise": 1},
    ],
)
def test_invalid_values_are_refused(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        event(**kwargs)


def test_length_limits() -> None:
    with pytest.raises(ValidationError):
        EventSubject(kind="k" * 81, id="1")
    with pytest.raises(ValidationError):
        EventSubject(kind="k", id="1" * 201)
    for name in ("attention_key", "resolves"):
        with pytest.raises(ValidationError):
            Notification(
                type="a.b", subject=subject(), tier="progress", **{name: "x" * 201}
            )
    with pytest.raises(ValidationError):
        Notification(type="a.b", subject=subject(), tier="loud")


def test_events_are_frozen() -> None:
    with pytest.raises(ValidationError):
        event().status = "done"


def test_to_dict_nests_the_parts_that_are_present() -> None:
    failed = JobFailed(
        subject=subject(),
        message="boom",
        status="failed",
        attributes={"tries": 2},
        origin=EventOrigin(surface="cli"),
        occurred_at=dt.datetime(2026, 1, 2, tzinfo=dt.timezone.utc),
        attention_key="job:j-1",
    )
    assert failed.to_dict() == {
        "id": failed.id,
        "type": "my-app.job.failed",
        "subject": {"kind": "job", "id": "j-1"},
        "occurred_at": "2026-01-02T00:00:00+00:00",
        "status": "failed",
        "attributes": {"tries": 2},
        "dedupe_key": failed.id,
        "origin": {"surface": "cli", "ref": None},
        "app": None,
        "host": socket.gethostname(),
        "organization": "operator",
        "trace_id": None,
        "session_id": None,
        "log": {"level": "error", "message": "boom"},
        "notification": {
            "tier": "attention",
            "attention_key": "job:j-1",
            "resolves": None,
        },
    }


def test_absent_parts_are_absent_keys() -> None:
    log = Log(type="a.b", subject=subject(), level=LogLevel.INFO, message="m")
    note = Notification(type="a.b", subject=subject(), tier="milestone")
    assert not {"log", "notification"} & set(event().to_dict())
    assert "notification" not in log.to_dict()
    assert "log" not in note.to_dict()


def test_to_dict_and_repr_redact() -> None:
    failed = JobFailed(
        subject=subject(),
        message=f"https://example.com/?api_key={CANARY}",
        status=f"token={CANARY}",
        attributes={"api_key": CANARY, "total_tokens": 3},
    )
    d = failed.to_dict()
    assert CANARY not in str(d)
    assert d["attributes"] == {"api_key": "[REDACTED]", "total_tokens": 3}
    assert CANARY not in repr(failed)
    assert CANARY not in str(failed)
    assert failed.attributes["api_key"] == CANARY  # the input is not mutated


def test_validation_errors_do_not_echo_values() -> None:
    with pytest.raises(ValidationError) as caught:
        event(attributes={"api_key": CANARY}, type="nodots", extra_field=CANARY)
    assert CANARY not in str(caught.value)


def test_public_names_are_exported() -> None:
    for name in (
        "Event",
        "EventOrigin",
        "EventSubject",
        "Log",
        "Notification",
        "NotificationLog",
        "OPERATOR_ORGANIZATION",
        "Tier",
    ):
        assert name in crew_logger.__all__


# --- the log entry ------------------------------------------------------------


def test_every_ordinary_entry_has_its_own_id() -> None:
    first, second = (LogEntry.create(level=LogLevel.INFO, message="m") for _ in "ab")
    assert re.fullmatch(r"[0-9a-f]{32}", first.to_dict()["id"])
    assert first.id != second.id
    assert "event" not in first.to_dict()


# --- emitting -----------------------------------------------------------------


class Capture(LogHandler):
    """A network-style handler that keeps what it was sent."""

    def __init__(self, **config: Any) -> None:
        super().__init__(DatadogLogConfig(api_key="k", **config))
        self.docs: List[dict] = []

    async def write(self, entries: List[LogEntry]) -> bool:
        self.docs.extend(e.to_dict() for e in entries)
        return True

    async def flush(self) -> bool:
        return True


class Broken(Capture):
    async def write(self, _entries: List[LogEntry]) -> bool:
        raise OSError("backend down")


def make_logger(
    tmp_path: Any, console: LogLevel = LogLevel.INFO, **console_kwargs: Any
) -> CrewLogger:
    """Console and file handlers, both JSON unless told otherwise."""
    file_config = ConsoleLogConfig(
        output_mode="file", destination=str(tmp_path / "events.log")
    )
    config = MultiHandlerLogConfig(
        handlers=[
            HandlerConfig(
                type="console",
                config=ConsoleLogConfig(level=console, **console_kwargs),
            ),
            HandlerConfig(type="file", config=file_config),
        ]
    )
    return CrewLogger(config, "shop")


def file_docs(tmp_path: Any) -> List[dict]:
    text = (tmp_path / "events.log").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def console_docs(out: str) -> List[dict]:
    plain = re.sub(r"\x1b\[[0-9;]*m", "", out)
    return [json.loads(line) for line in plain.splitlines()]


@run_async
async def test_emitting_a_subclass_reaches_console_and_file_with_one_id(
    tmp_path: Any, capsys: pytest.CaptureFixture
) -> None:
    logger = make_logger(tmp_path)
    failed = JobFailed(subject=subject(), message="boom", attributes={"tries": 2})
    emitted = await logger.emit(failed)
    await logger.close()

    assert isinstance(emitted, JobFailed)
    assert emitted.id == failed.id
    (console,) = console_docs(capsys.readouterr().out)
    (filed,) = file_docs(tmp_path)
    for doc in (console, filed):
        assert doc["id"] == doc["event"]["id"] == emitted.id
        assert doc["event"] == emitted.to_dict()
        assert (doc["level"], doc["message"]) == ("ERROR", "boom")
        assert doc["app_name"] == "crew_logger.shop"
        assert "extra" not in doc


@run_async
async def test_app_trace_and_session_are_filled_where_unset(tmp_path: Any) -> None:
    logger = make_logger(tmp_path)
    logger.start_request()
    trace = correlation_manager.trace_id_var.get()
    session = correlation_manager.session_id_var.get()

    filled = await logger.emit(event())
    kept = await logger.emit(event(app="other", trace_id="t-1", session_id="s-1"))
    await logger.close()

    assert (filled.app, filled.trace_id, filled.session_id) == ("shop", trace, session)
    assert (kept.app, kept.trace_id, kept.session_id) == ("other", "t-1", "s-1")
    first, second = file_docs(tmp_path)
    assert first["correlation"]["trace_id"] == trace
    assert first["session_id"] == session
    assert second["correlation"]["trace_id"] == "t-1"
    assert second["session_id"] == "s-1"


@run_async
async def test_correlation_disabled_leaves_trace_unset() -> None:
    config = ConsoleLogConfig(correlation_enabled=False)
    logger = CrewLogger(config, "shop")
    emitted = await logger.emit(event())
    await logger.close()
    assert (emitted.trace_id, emitted.session_id) == (None, None)


@run_async
async def test_bare_events_render_as_info_without_a_log_part(tmp_path: Any) -> None:
    logger = make_logger(tmp_path)
    await logger.emit(event())
    note = Notification(type="a.b", subject=subject(), tier="attention")
    await logger.emit(note)
    await logger.close()

    first, second = file_docs(tmp_path)
    assert (first["level"], first["message"]) == ("INFO", "my-app.job.seen job/j-1")
    assert second["message"] == "a.b job/j-1"
    assert "log" not in second["event"]
    assert second["event"]["notification"]["tier"] == "attention"


@run_async
async def test_status_is_carried_and_defaults_to_info(tmp_path: Any) -> None:
    logger = make_logger(tmp_path)
    await logger.emit(event())
    await logger.emit(event(status="failed"))
    await logger.close()
    assert [d["status"] for d in file_docs(tmp_path)] == ["info", "failed"]


@run_async
async def test_plain_console_and_file_lines_show_the_id_of_events_only(
    tmp_path: Any, capsys: pytest.CaptureFixture
) -> None:
    text_file = tmp_path / "plain.log"
    config = MultiHandlerLogConfig(
        handlers=[
            HandlerConfig(type="console", config=ConsoleLogConfig(format="text")),
            HandlerConfig(
                type="file",
                config=ConsoleLogConfig(
                    output_mode="file", destination=str(text_file), format="text"
                ),
            ),
        ]
    )
    logger = CrewLogger(config, "shop")
    await logger.info("ordinary line")
    emitted = await logger.emit(event())
    await logger.close()

    out = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
    for lines in (out.splitlines(), text_file.read_text("utf-8").splitlines()):
        assert lines[0].endswith("crew_logger.shop: ordinary line")
        assert lines[1].endswith(f"my-app.job.seen job/j-1 | id={emitted.id}")


@run_async
async def test_console_level_filters_logs_but_not_bare_events(
    tmp_path: Any, capsys: pytest.CaptureFixture
) -> None:
    logger = make_logger(tmp_path, console=LogLevel.WARNING)
    cloud = Capture()
    logger.handlers.append(cloud)

    await logger.emit(
        Log(type="a.b", subject=subject(), level=LogLevel.INFO, message="quiet")
    )
    await logger.emit(Notification(type="a.note", subject=subject(), tier="milestone"))
    await logger.emit(event(type="a.seen"))
    await logger.close()

    shown = console_docs(capsys.readouterr().out)
    assert [d["event"]["type"] for d in shown] == ["a.note", "a.seen"]
    assert [d["message"] for d in cloud.docs] == ["quiet"]


@run_async
async def test_a_level_filtered_log_event_is_still_returned() -> None:
    logger = CrewLogger(ConsoleLogConfig(level=LogLevel.ERROR), "shop")
    quiet = Log(type="a.b", subject=subject(), level=LogLevel.INFO, message="m")
    emitted = await logger.emit(quiet)
    await logger.close()
    assert (emitted.id, emitted.app) == (quiet.id, "shop")


@run_async
async def test_cloud_gets_a_log_line_without_the_event(tmp_path: Any) -> None:
    logger = make_logger(tmp_path)
    cloud = Capture()
    logger.handlers.append(cloud)
    emitted = await logger.emit(
        JobFailed(subject=subject(), message="boom", attributes={"order": "o-1"})
    )
    await logger.close()

    (doc,) = cloud.docs
    assert (doc["id"], doc["level"], doc["message"]) == (emitted.id, "ERROR", "boom")
    assert "event" not in doc
    assert "o-1" not in json.dumps(doc)
    assert file_docs(tmp_path)[0]["event"]["attributes"] == {"order": "o-1"}


@run_async
async def test_a_handler_that_accepts_events_gets_them(tmp_path: Any) -> None:
    logger = make_logger(tmp_path)
    cloud = Capture(accept_events=True)
    logger.handlers.append(cloud)
    emitted = await logger.emit(event(attributes={"order": "o-1"}))
    await logger.close()
    assert cloud.docs[0]["event"] == emitted.to_dict()


def test_accept_events_defaults() -> None:
    assert ConsoleLogConfig().accept_events is True
    assert DatadogLogConfig(api_key="k").accept_events is False
    assert LangSmithLogConfig(api_key="k").accept_events is False
    assert HttpLogConfig().accept_events is False


@pytest.mark.parametrize("accept", [True, False])
def test_datadog_payload(accept: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: List[dict] = []

    def post(_url: str, json: list, **_kwargs: Any) -> Any:
        sent.extend(json)
        return types.SimpleNamespace(status_code=202)

    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(post=post))
    logger = CrewLogger(ConsoleLogConfig(), "shop")
    logger.handlers = [
        DatadogHandler(DatadogLogConfig(api_key="k", accept_events=accept))
    ]
    failed = JobFailed(
        subject=subject(),
        message="boom",
        attributes={"api_key": CANARY, "at": dt.date(2026, 1, 2)},
    )
    logger.emit_sync(failed)

    (doc,) = sent
    assert doc["id"] == failed.id
    assert ("event" in doc) is accept
    assert CANARY not in json.dumps(doc)


def test_sync_and_async_agree(tmp_path: Any) -> None:
    logger = make_logger(tmp_path)
    failed = JobFailed(subject=subject(), message="boom", trace_id="t", session_id="s")

    async def run() -> Event:
        return await logger.emit(failed)

    first = asyncio.run(run())
    second = logger.emit_sync(failed)
    asyncio.run(logger.close())

    assert first == second
    one, two = file_docs(tmp_path)
    for doc in (one, two):
        del doc["timestamp"], doc["correlation"]
    assert one == two


@run_async
async def test_emit_sync_inside_a_running_loop_writes_before_returning(
    tmp_path: Any,
) -> None:
    logger = make_logger(tmp_path)
    emitted = logger.emit_sync(event())
    assert file_docs(tmp_path)[0]["id"] == emitted.id
    await logger.close()


@pytest.mark.parametrize("value", ["a string", {"type": "a.b"}, None])
def test_anything_but_an_event_is_refused(value: Any) -> None:
    logger = CrewLogger(ConsoleLogConfig(), "shop")
    assert issubclass(LogEventError, LoggingError)
    with pytest.raises(LogEventError):
        logger.emit_sync(value)
    with pytest.raises(LogEventError):
        asyncio.run(logger.emit(value))


@run_async
async def test_a_failing_handler_does_not_raise_into_the_caller(
    tmp_path: Any, capsys: pytest.CaptureFixture
) -> None:
    logger = make_logger(tmp_path)
    logger.handlers.append(Broken(accept_events=True))
    emitted = await logger.emit(event())
    assert logger.emit_sync(event()).app == "shop"
    await logger.close()
    assert emitted.id in capsys.readouterr().out


def test_an_entry_with_an_event_redacts_it_in_repr_and_to_dict() -> None:
    entry = dataclasses.replace(
        LogEntry.create(level=LogLevel.INFO, message="m"),
        event={"attributes": {"api_key": CANARY}},
    )
    assert CANARY not in repr(entry)
    assert CANARY not in json.dumps(entry.to_dict())


@run_async
async def test_id_and_event_kwargs_still_go_to_extra(tmp_path: Any) -> None:
    logger = make_logger(tmp_path)
    await logger.info("x", id="1", event="signup")
    await logger.close()
    (doc,) = file_docs(tmp_path)
    assert doc["extra"] == {"id": "1", "event": "signup"}
    assert doc["id"] != "1"
    assert "event" not in doc


# --- record shape and the network handlers -----------------------------------


def test_an_ordinary_record_is_unchanged_apart_from_id(tmp_path: Any) -> None:
    logger = make_logger(tmp_path)
    logger.info_sync(
        "paid", user="u-1", action="charge", duration_ms=5, extra={"order": "o-1"}
    )
    asyncio.run(logger.close())

    (doc,) = file_docs(tmp_path)
    del doc["id"], doc["timestamp"], doc["correlation"]
    session = doc["multi_tenant"].pop("session_id")
    assert doc.pop("session_id", None) == session
    assert doc == {
        "level": "INFO",
        "app_name": "crew_logger.shop",
        "message": "paid",
        "method": "COMMENT",
        "status": "info",
        "duration_ms": 5,
        "action": "charge",
        "user": "u-1",
        "multi_tenant": {
            "user_id": "u-1",
            "tenant_id": None,
            "organization_id": None,
        },
        "extra": {"order": "o-1"},
    }


def test_the_http_payload_carries_the_emitted_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: List[dict] = []

    def urlopen(request: Any, **_kwargs: Any) -> Any:
        sent.extend(json.loads(request.data)["entries"])
        return contextlib.nullcontext(types.SimpleNamespace(status=202))

    monkeypatch.setattr("crew_logger.handlers.http.urlopen", urlopen)
    config = HttpLogConfig(
        endpoint_url="https://logs.example.com", api_key="k", accept_events=True
    )
    logger = CrewLogger(ConsoleLogConfig(), "shop")
    logger.handlers = [HttpLogHandler(config)]
    emitted = logger.emit_sync(event())

    (doc,) = sent
    assert doc["id"] == doc["event"]["id"] == emitted.id


def test_the_langsmith_payload_carries_the_emitted_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: List[dict] = []

    class Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def create_run(self, **payload: Any) -> None:
            sent.append(payload)

    monkeypatch.setitem(sys.modules, "langsmith", types.SimpleNamespace(Client=Client))
    monkeypatch.setenv("LANGCHAIN_PROJECT", "p")
    logger = CrewLogger(ConsoleLogConfig(), "shop")
    logger.handlers = [
        LangSmithHandler(LangSmithLogConfig(api_key="k", accept_events=True))
    ]
    emitted = logger.emit_sync(event())

    (payload,) = sent
    record = payload["metadata"]["log_entry"]
    assert record["id"] == record["event"]["id"] == emitted.id


# --- the way back to the process ----------------------------------------------

LINK = "https://traces.example.com/t/{trace_id}"


def note(**kwargs: Any) -> Notification:
    return Notification(
        **{"type": "a.note", "subject": subject(), "tier": "milestone", **kwargs}
    )


def linked_logger(tmp_path: Any, **kwargs: Any) -> CrewLogger:
    return CrewLogger(
        ConsoleLogConfig(
            output_mode="file", destination=str(tmp_path / "events.log"), **kwargs
        ),
        "shop",
    )


@pytest.mark.parametrize("field", ["kind", "id"])
def test_subject_parts_must_not_be_empty(field: str) -> None:
    with pytest.raises(ValidationError):
        EventSubject(**{"kind": "job", "id": "j-1", field: ""})


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/runs/1",
        "http://example.com",
        "https://example.com:8443/a?b=c#d",
        pytest.param(
            "https://example.com/" + "a" * (2000 - len("https://example.com/")),
            id="longest",
        ),
    ],
)
def test_trace_url_is_serialised_beside_trace_id(url: str) -> None:
    d = event(trace_url=url).to_dict()
    assert d["trace_url"] == url
    keys = list(d)
    assert keys.index("trace_url") == keys.index("trace_id") + 1


def test_trace_url_is_absent_when_unset() -> None:
    assert event().trace_url is None
    assert "trace_url" not in event().to_dict()


BAD_URLS = [
    "",
    "example.com/runs",
    "/runs/1",
    "ftp://example.com/x",
    "javascript:alert(1)",
    "https://",
    "https:///path",
    f"https://user:{CANARY}@example.com/",
    f"https://{CANARY}@example.com/",
    f"https://example.com:{CANARY}/",
    f"https://[{CANARY}/",
    f"https://{CANARY}\uff03x.example.com/",
    f"https://example.com/a b{CANARY}",
    f"https://example.com/\n{CANARY}",
    f"https://example.com\\{CANARY}",
]


TOO_LONG = pytest.param("https://example.com/" + "a" * 2000, id="too-long")


@pytest.mark.parametrize("url", [*BAD_URLS, TOO_LONG])
def test_a_bad_trace_url_is_refused_without_echoing_it(url: str) -> None:
    with pytest.raises(ValidationError) as caught:
        event(trace_url=url)
    assert CANARY not in str(caught.value)


def test_a_subclass_cannot_fix_a_bad_trace_url() -> None:
    class Bad(Event):
        trace_url: str = "nowhere"

    with pytest.raises(ValidationError):
        Bad(type="a.b", subject=subject())


def test_trace_url_is_redacted_in_to_dict_and_repr() -> None:
    e = event(trace_url=f"https://example.com/r?api_key={CANARY}&n=1")
    assert CANARY not in str(e.to_dict())
    assert CANARY not in repr(e)
    assert e.to_dict()["trace_url"] == "https://example.com/r?api_key=[REDACTED]&n=1"
    assert CANARY in e.trace_url


@pytest.mark.parametrize(
    "template",
    [
        None,
        LINK,
        "https://example.com/source",
        "http://example.com/?a={trace_id}&b={trace_id}",
    ],
)
def test_good_trace_url_templates(template: Any) -> None:
    assert ConsoleLogConfig(trace_url=template).trace_url == template


@pytest.mark.parametrize(
    "template",
    [
        *BAD_URLS,
        "https://example.com/{span_id}",
        "https://example.com/{}",
        "https://example.com/{0}",
        "https://example.com/{trace_id!r}",
        "https://example.com/{trace_id:>9}",
        "https://example.com/{{trace_id}}",
        "https://example.com/{trace_id",
        "https://example.com/trace_id}",
        "https://example.com:{trace_id}/",
        "{trace_id}",
        TOO_LONG,
    ],
)
def test_a_bad_template_is_refused_when_the_config_is_built(template: str) -> None:
    assert issubclass(LogTraceURLError, LogConfigError)
    assert crew_logger.LogTraceURLError is LogTraceURLError
    with pytest.raises(LogTraceURLError) as caught:
        ConsoleLogConfig(trace_url=template)
    text = str(caught.value)
    assert "trace_url" in text
    assert CANARY not in text
    assert "example.com" not in text
    assert caught.value.__context__ is None or caught.value.__suppress_context__


def test_every_config_checks_the_template() -> None:
    for make in (
        lambda: DatadogLogConfig(api_key="k", trace_url="nope"),
        lambda: HttpLogConfig(trace_url="nope"),
        lambda: MultiHandlerLogConfig(trace_url="nope"),
        lambda: build_config(ConsoleLogConfig(), trace_url="nope"),
    ):
        with pytest.raises(LogTraceURLError):
            make()


@pytest.mark.parametrize("correlation_enabled", [True, False])
@pytest.mark.parametrize("trace_id", [None, ""])
def test_a_notification_always_has_a_trace_id(
    tmp_path: Any, correlation_enabled: bool, trace_id: Any
) -> None:
    logger = linked_logger(tmp_path, correlation_enabled=correlation_enabled)
    emitted = logger.emit_sync(note(trace_id=trace_id))
    failed = logger.emit_sync(
        JobFailed(subject=subject(), message="boom", trace_id=trace_id)
    )

    assert emitted.trace_id and failed.trace_id
    first, second = file_docs(tmp_path)
    assert first["event"] == emitted.to_dict()
    assert second["event"] == failed.to_dict()
    assert "trace_url" not in first["event"]  # no template: still written
    if correlation_enabled:
        assert emitted.trace_id == correlation_manager.trace_id_var.get()


def test_a_notification_keeps_its_own_trace_id(tmp_path: Any) -> None:
    logger = linked_logger(tmp_path, trace_url=LINK)
    emitted = logger.emit_sync(note(trace_id="t-1"))
    assert emitted.trace_id == "t-1"
    assert emitted.trace_url == "https://traces.example.com/t/t-1"


def test_without_correlation_nothing_else_changes(tmp_path: Any) -> None:
    logger = linked_logger(tmp_path, trace_url=LINK, correlation_enabled=False)
    before = correlation_manager.trace_id_var.get()
    emitted = logger.emit_sync(note())
    plain = logger.emit_sync(event())
    log = logger.emit_sync(
        Log(type="a.b", subject=subject(), level=LogLevel.INFO, message="m")
    )

    assert correlation_manager.trace_id_var.get() == before
    assert emitted.trace_url == LINK.replace("{trace_id}", emitted.trace_id or "")
    assert (plain.trace_id, plain.trace_url) == (None, None)
    assert (log.trace_id, log.trace_url) == (None, None)
    assert "correlation" not in file_docs(tmp_path)[0]


def test_the_template_fills_notifications_only(tmp_path: Any) -> None:
    logger = linked_logger(tmp_path, trace_url=LINK)
    assert logger.emit_sync(event()).trace_url is None
    own = logger.emit_sync(note(trace_url="https://example.com/source"))
    assert own.trace_url == "https://example.com/source"


@run_async
async def test_emit_fills_the_link_and_writes_it(tmp_path: Any) -> None:
    logger = linked_logger(tmp_path, trace_url=LINK)
    emitted = await logger.emit(note(trace_id="a/b?c&d {e}"))
    await logger.close()

    link = "https://traces.example.com/t/a%2Fb%3Fc%26d%20%7Be%7D"
    assert emitted.trace_url == link
    (doc,) = file_docs(tmp_path)
    assert doc["event"]["trace_url"] == link


def test_a_template_without_a_placeholder_is_a_plain_link(tmp_path: Any) -> None:
    logger = linked_logger(tmp_path, trace_url="https://example.com/source")
    assert logger.emit_sync(note()).trace_url == "https://example.com/source"


def test_the_template_is_read_from_the_outer_multi_handler_config(
    tmp_path: Any,
) -> None:
    config = build_config(
        ConsoleLogConfig(output_mode="file", destination=str(tmp_path / "events.log")),
        trace_url=LINK,
    )
    emitted = CrewLogger(config, "shop").emit_sync(note(trace_id="t-1"))
    assert emitted.trace_url == "https://traces.example.com/t/t-1"


def test_a_link_too_long_to_keep_is_left_out_and_the_note_written(
    tmp_path: Any,
) -> None:
    logger = linked_logger(tmp_path, trace_url=LINK)
    emitted = logger.emit_sync(note(trace_id="t" * 2000))
    assert emitted.trace_url is None
    assert file_docs(tmp_path)[0]["event"]["trace_id"] == "t" * 2000


# --- the whole serialised Event is redacted -----------------------------------

SECRET_URL = f"https://example.com/p?api_key={CANARY}"


@pytest.mark.parametrize("output_format", ["json", "text"])
def test_a_credential_in_the_subject_id_is_not_written(
    tmp_path: Any, capsys: pytest.CaptureFixture, output_format: str
) -> None:
    target = tmp_path / "events.log"
    config = build_config(
        ConsoleLogConfig(format=output_format),
        ConsoleLogConfig(
            output_mode="file", destination=str(target), format=output_format
        ),
    )
    logger = CrewLogger(config, "shop")
    emitted = logger.emit_sync(
        Notification(
            type="crawler.page.failed",
            tier="attention",
            subject=EventSubject(kind="page", id=SECRET_URL),
        )
    )

    out = capsys.readouterr().out
    filed = target.read_text(encoding="utf-8")
    for text in (out, filed):
        assert "crawler.page.failed page/https://example.com/p" in text
        assert CANARY not in text
    if output_format == "json":
        assert file_docs(tmp_path)[0]["event"] == emitted.to_dict()
    assert emitted.subject.id == SECRET_URL  # the object itself is not changed


@pytest.mark.parametrize(
    "kwargs",
    [
        {"subject": EventSubject(kind=SECRET_URL, id="1")},
        {"dedupe_key": SECRET_URL},
        {"origin": EventOrigin(surface=SECRET_URL)},
        {"origin": EventOrigin(surface="cli", ref=SECRET_URL)},
        {"attention_key": SECRET_URL},
        {"resolves": SECRET_URL},
        {"app": SECRET_URL},
        {"host": SECRET_URL},
        {"organization": SECRET_URL},
        {"session_id": SECRET_URL},
        {"trace_id": SECRET_URL},
        {"id": SECRET_URL},
    ],
    ids=lambda kwargs: "-".join(kwargs),
)
def test_every_serialised_field_is_redacted(kwargs: dict) -> None:
    assert CANARY not in json.dumps(note(**kwargs).to_dict())


@pytest.mark.parametrize("output_format", ["json", "text"])
@pytest.mark.parametrize("name", ["app", "session_id", "trace_id", "id"])
def test_the_record_around_an_event_is_redacted_too(
    tmp_path: Any, name: str, output_format: str
) -> None:
    logger = linked_logger(tmp_path, format=output_format)
    logger.emit_sync(note(**{name: SECRET_URL}))
    assert CANARY not in (tmp_path / "events.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["subject", "log"])
def test_a_registered_name_that_hides_a_whole_part_does_not_break_emit(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(_default, "_extra", _default._extra)  # restored afterwards
    register_sensitive_names(name)
    logger = linked_logger(tmp_path)
    failed = JobFailed(subject=subject(), message="boom")
    sent = failed if name == "log" else note()
    logger.emit_sync(sent)
    (doc,) = file_docs(tmp_path)
    assert doc["event"][name] == "[REDACTED]"
    assert "[REDACTED]" in doc["message"]


# --- config hooks and the template --------------------------------------------


class Hook:
    """A mixin listed after the config class, with its own dataclass hook."""

    hooked = False

    def __post_init__(self) -> None:
        self.hooked = True


def test_a_mixin_hook_after_the_config_class_still_runs() -> None:
    @dataclasses.dataclass
    class Mixed(ConsoleLogConfig, Hook):
        pass

    assert Mixed().hooked


def test_a_config_that_skips_the_base_hook_is_still_checked_by_the_logger() -> None:
    @dataclasses.dataclass
    class Skips(ConsoleLogConfig):
        def __post_init__(self) -> None:
            pass

    config = Skips(trace_url=f"ftp://example.com/{CANARY}")
    with pytest.raises(LogTraceURLError) as caught:
        CrewLogger(config, "shop")
    assert CANARY not in str(caught.value)


@pytest.mark.parametrize(
    "template",
    [
        "https://example.com{trace_id}/",
        "https://example.com{trace_id}",
        "https://{trace_id}/",
        "https://{trace_id}.example.com/t",
    ],
)
def test_the_placeholder_cannot_be_in_the_host(template: str) -> None:
    with pytest.raises(LogTraceURLError) as caught:
        ConsoleLogConfig(trace_url=template)
    assert "host" in str(caught.value)
    assert "example.com" not in str(caught.value)


@pytest.mark.parametrize(
    "template",
    [
        "https://example.com/{trace_id}",
        "https://example.com?t={trace_id}",
        "https://example.com#{trace_id}",
    ],
)
def test_the_placeholder_can_follow_the_host(template: str) -> None:
    assert ConsoleLogConfig(trace_url=template).trace_url == template


# --- identity and spans -------------------------------------------------------


def test_an_empty_id_is_refused() -> None:
    with pytest.raises(ValidationError):
        event(id="")

    class Blank(Event):
        id: str = ""

    with pytest.raises(ValidationError):
        Blank(type="a.b", subject=subject())


def test_an_event_on_its_own_trace_has_no_parent_span_from_this_logger(
    tmp_path: Any,
) -> None:
    logger = linked_logger(tmp_path)
    logger.emit_sync(event())
    logger.emit_sync(event())  # follows the first: has a parent
    logger.emit_sync(event(trace_id="t-elsewhere"))

    _, follower, elsewhere = [d["correlation"] for d in file_docs(tmp_path)]
    assert follower["parent_span_id"] is not None
    assert elsewhere["trace_id"] == "t-elsewhere"
    assert elsewhere["parent_span_id"] is None


# A trace id an app sets from a request can be a URL with a credential in it.
TRACE_WITH_SECRET = f"https://example.com/r?api_key={CANARY}"


def test_a_credential_in_a_trace_id_does_not_reach_the_link(tmp_path: Any) -> None:
    logger = linked_logger(tmp_path, trace_url=LINK)
    emitted = logger.emit_sync(note(trace_id=TRACE_WITH_SECRET))

    assert emitted.trace_url is not None
    assert CANARY not in emitted.trace_url
    assert CANARY not in json.dumps(emitted.to_dict())
    assert CANARY not in json.dumps(file_docs(tmp_path))


def test_a_trace_id_that_redaction_changes_keeps_its_parent_span(
    tmp_path: Any,
) -> None:
    logger = linked_logger(tmp_path)
    token = correlation_manager.trace_id_var.set(TRACE_WITH_SECRET)
    try:
        logger.emit_sync(event())
        logger.emit_sync(event())
    finally:
        correlation_manager.trace_id_var.reset(token)

    first, second = [d["correlation"] for d in file_docs(tmp_path)]
    assert second["parent_span_id"] == first["span_id"]
    assert CANARY not in json.dumps([first, second])
