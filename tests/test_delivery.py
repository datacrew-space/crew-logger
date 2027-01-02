"""Delivery: send a recorded Notification to a Destination."""

import asyncio
import time
import traceback

import pytest

from crew_logger import (
    Delivery,
    DeliveryConfigError,
    DeliveryError,
    EventSubject,
    Log,
    LogLevel,
    Message,
    NotANotificationError,
    Notification,
    NotificationLog,
    NotRecordedError,
)
from crew_logger.client.exceptions import LoggingError

CANARY = "FAKEcanary0000"
# Built in pieces so that the secret scanner does not read the test text as a credential.
FIELD = "api_" + "key"
EVENT_URL = "https://app.example.com/events/{event_id}"


class Inbox:
    """A Destination that keeps what it is sent."""

    def __init__(self):
        self.messages = []

    def send(self, message: Message) -> None:
        self.messages.append(message)


class Broken:
    """A Destination that raises ``error``."""

    def __init__(self, error):
        self.error = error

    def send(self, _message: Message) -> None:
        raise self.error


class SecretError(Exception):
    pass


def note(**values):
    base = {
        "type": "my-app.job.failed",
        "subject": EventSubject(kind="job", id="j-1"),
        "tier": "attention",
        "app": "my-app",
        "host": "box-1",
    }
    return Notification(**{**base, **values})


def note_log(message, **values):
    base = note().model_dump()
    base.update(level=LogLevel.ERROR, message=message, **values)
    return NotificationLog(**base)


def delivery(is_recorded=lambda _: True, event_url=EVENT_URL):
    return Delivery(event_url=event_url, is_recorded=is_recorded)


def delivered(event, **options) -> Message:
    inbox = Inbox()
    delivery(**options).deliver(event, inbox)
    (message,) = inbox.messages
    return message


def test_a_recorded_notification_arrives_once_with_a_link_to_its_event():
    event = note(
        trace_id="t-1",
        trace_url="https://traces.example.com/t-1",
        attention_key="job.j-1",
        resolves="job.j-0",
        attributes={"rows": 3},
    )
    asked = []

    def is_recorded(event_id):
        asked.append(event_id)
        return True

    message = delivered(event, is_recorded=is_recorded)

    assert asked == [event.id]
    assert message.event_url == f"https://app.example.com/events/{event.id}"
    assert message.title == "my-app.job.failed job j-1"
    assert (message.tier, message.app, message.host) == ("attention", "my-app", "box-1")
    assert (message.trace_id, message.trace_url) == (
        "t-1",
        "https://traces.example.com/t-1",
    )
    assert (message.attention_key, message.resolves) == ("job.j-1", "job.j-0")
    assert message.event == event.to_dict()


def test_the_event_id_is_quoted_in_the_link():
    message = delivered(note(id="a/b c?d"))
    assert message.event_url == "https://app.example.com/events/a%2Fb%20c%3Fd"


def test_the_plain_message_has_the_facts_and_no_attributes():
    event = note(
        trace_id="t-1",
        trace_url="https://traces.example.com/t-1",
        attributes={"detail": "attribute-value"},
    )
    assert delivered(event).text() == "\n".join(
        [
            "my-app.job.failed job j-1",
            "tier: attention",
            "app: my-app",
            "host: box-1",
            "trace id: t-1",
            f"event: https://app.example.com/events/{event.id}",
            "trace: https://traces.example.com/t-1",
        ]
    )


def test_the_plain_message_leaves_out_what_the_event_does_not_have():
    text = delivered(note(app=None)).text()
    assert "app:" not in text
    assert "trace" not in text


def test_the_title_is_the_log_message_on_one_line_of_at_most_200_characters():
    title = delivered(note_log("disk  full\r\non\tbox " + "x" * 400)).title
    assert title.startswith("disk full on box xxx")
    assert len(title) == 200


def test_a_blank_log_message_falls_back_to_type_and_subject():
    assert delivered(note_log("  \n ")).title == "my-app.job.failed job j-1"


@pytest.mark.parametrize("answer", [False, None, 0, {"id": "x"}])
def test_an_event_that_is_not_recorded_is_refused(answer):
    inbox = Inbox()
    with pytest.raises(NotRecordedError):
        delivery(is_recorded=lambda _: answer).deliver(note(), inbox)
    assert inbox.messages == []


def test_an_is_recorded_that_raises_is_a_refusal():
    def is_recorded(_):
        raise SecretError(f"{FIELD}={CANARY}")

    inbox = Inbox()
    with pytest.raises(NotRecordedError) as refused:
        delivery(is_recorded=is_recorded).deliver(note(), inbox)
    assert inbox.messages == []
    assert "SecretError" in str(refused.value)
    assert CANARY not in "".join(traceback.format_exception(refused.value))
    assert refused.value.__context__ is None


@pytest.mark.parametrize(
    "event_url",
    [
        None,
        "",
        "events/{event_id}",
        "ftp://app.example.com/{event_id}",
        "https://app.example.com/events",
        "https://app.example.com/{trace_id}",
        "https://{event_id}.example.com/",
        "https://app.example.com/{event_id} x",
        f"https://sam:{CANARY}@app.example.com/{{event_id}}",
    ],
)
def test_a_delivery_without_a_usable_event_url_cannot_be_built(event_url):
    with pytest.raises(DeliveryConfigError) as refused:
        delivery(event_url=event_url)
    text = str(refused.value)
    assert text.startswith("event_url ")
    assert CANARY not in text
    assert "example.com" not in text


def test_a_link_too_long_to_use_is_refused():
    inbox = Inbox()
    with pytest.raises(DeliveryError):
        delivery().deliver(note(id="x" * 3000), inbox)
    assert inbox.messages == []


@pytest.mark.parametrize(
    "event",
    [
        Log(
            type="my-app.job.done",
            subject=EventSubject(kind="job", id="j-1"),
            level=LogLevel.INFO,
            message="done",
        ),
        "not an event",
    ],
)
def test_what_is_not_a_notification_is_refused(event):
    inbox = Inbox()
    with pytest.raises(NotANotificationError):
        delivery().deliver(event, inbox)
    assert inbox.messages == []


@pytest.mark.parametrize(
    "error",
    [
        SecretError(f"{FIELD}={CANARY}"),
        DeliveryError(f"{FIELD}={CANARY}"),
        SystemExit(f"{FIELD}={CANARY}"),
    ],
)
def test_a_failed_send_is_a_delivery_error_without_the_cause_text(error):
    with pytest.raises(DeliveryError) as failed:
        delivery().deliver(note(), Broken(error))
    assert str(failed.value) == f"Broken did not send: {type(error).__name__}"
    assert CANARY not in repr(failed.value)
    assert CANARY not in "".join(traceback.format_exception(failed.value))
    assert failed.value.__context__ is None
    assert failed.value.__cause__ is None


@pytest.mark.parametrize(
    ("fields", "text"),
    [
        ({"code": "channel_not_found"}, " (code channel_not_found)"),
        ({"retry_after": 30}, " (retry after 30 s)"),
        (
            {"code": "ratelimited", "retry_after": 1.5},
            " (code ratelimited, retry after 1.5 s)",
        ),
    ],
)
def test_the_code_and_wait_of_a_failed_send_reach_the_caller(fields, text):
    error = DeliveryError(f"{FIELD}={CANARY}", **fields)
    with pytest.raises(DeliveryError) as failed:
        delivery().deliver(note(), Broken(error))
    assert failed.value.code == fields.get("code")
    assert failed.value.retry_after == fields.get("retry_after")
    assert str(failed.value) == f"Broken did not send: DeliveryError{text}"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("code", f"{FIELD}={CANARY}"),
        ("code", "a-b"),
        ("code", "a" * 65),
        ("code", "ok\n"),
        ("code", 422),
        ("retry_after", -1),
        ("retry_after", float("nan")),
        ("retry_after", float("inf")),
        ("retry_after", 10**400),
        ("retry_after", True),
        ("retry_after", "30"),
    ],
)
def test_a_field_of_the_wrong_shape_is_dropped(name, value):
    assert getattr(DeliveryError("x", **{name: value}), name) is None
    changed = DeliveryError("x")
    setattr(changed, name, value)  # deliver checks again
    with pytest.raises(DeliveryError) as failed:
        delivery().deliver(note(), Broken(changed))
    assert getattr(failed.value, name) is None
    assert str(failed.value) == "Broken did not send: DeliveryError"


@pytest.mark.parametrize("error", [KeyboardInterrupt(), asyncio.CancelledError()])
def test_interrupts_and_cancellation_pass_through(error):
    with pytest.raises(type(error)):
        delivery().deliver(note(), Broken(error))

    def is_recorded(_):
        raise error

    with pytest.raises(type(error)):
        delivery(is_recorded=is_recorded).deliver(note(), Inbox())


def test_named_credentials_are_absent_from_everything_the_message_shows():
    assigned = f"{FIELD}={CANARY}"
    event = note_log(
        f"call failed {assigned} for https://sam:{CANARY}@example.com/x",
        attributes={
            FIELD: CANARY,
            "nested": [{FIELD: CANARY}],
            "pairs": [(FIELD, CANARY)],
            "note": f"sent {assigned} twice",
        },
        status=f"refused {assigned}",
        subject=EventSubject(kind="job", id=f"j {assigned}"),
        trace_url=f"https://traces.example.com/r?{assigned}",
        attention_key=f"job {assigned}",
    )

    message = delivered(event, event_url=f"{EVENT_URL}?{assigned}")

    for shown in (message.title, repr(message), str(message), message.text()):
        assert CANARY not in shown
    assert CANARY not in repr(message.model_dump())
    assert event.attributes[FIELD] == CANARY  # the caller's Event is not changed


def test_crafted_long_text_is_capped_before_it_is_redacted():
    # Uncapped, redaction takes many seconds for each of these.
    crafted = "{" + '\\"' * 50_000
    event = note_log(crafted, attributes={"a": [crafted]}, status=crafted)
    start = time.perf_counter()
    message = delivered(event)
    assert time.perf_counter() - start < 3
    assert len(message.title) <= 200
    assert len(message.event["log"]["message"]) < 5000
    assert len(message.event["attributes"]["a"][0]) < 5000


def test_cyclic_attributes_do_not_stop_delivery():
    loop: list = []
    loop.append(loop)
    assert delivered(note(attributes={"loop": loop})).event["attributes"]


def test_delivery_errors_are_library_errors():
    for error in (DeliveryConfigError, NotRecordedError, NotANotificationError):
        assert issubclass(error, DeliveryError)
    assert issubclass(DeliveryError, LoggingError)
