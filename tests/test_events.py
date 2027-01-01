"""Event, Log, Notification and NotificationLog: the classes and how they are emitted."""

import datetime as dt
import re
import socket
from typing import Any

import pytest
from pydantic import ValidationError

import crew_logger
from crew_logger import (
    OPERATOR_ORGANIZATION,
    Event,
    EventOrigin,
    EventSubject,
    Log,
    LogLevel,
    Notification,
    NotificationLog,
    Tier,
)

CANARY = "canary-value-7c1d"


class JobFailed(NotificationLog):
    type: str = "my-app.job.failed"
    tier: Tier = "attention"
    level: LogLevel = LogLevel.ERROR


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
