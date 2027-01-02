"""Delivery: the one path every Notification is sent through.

A Destination is anything with a ``send(message)`` method. ``Delivery`` refuses an Event that is
not recorded, builds the :class:`Message` and hands it over. It does not decide how often to send:
ask :class:`~crew_logger.notification_policies.NotificationPolicies` for that. See
``docs/delivery.md``.
"""

import asyncio
from collections.abc import Callable, Mapping
from enum import Enum
from typing import Any, Dict, Optional, Protocol

from .client.exceptions import (
    DeliveryConfigError,
    DeliveryError,
    NotANotificationError,
    NotRecordedError,
)
from .events import Notification, Tier, _Record
from .notification_policies import clean_text
from .redaction import CIRCULAR, MAX_DEPTH, REDACTED, WALK_ERRORS, Redactor, redact_url
from .trace_links import fill, template_problem

_EVENT_ID = "{event_id}"
_TITLE_LIMIT = 200
#: What a Destination or ``is_recorded`` raises that is the caller's to handle, not a failure.
_PASSED_THROUGH = (KeyboardInterrupt, asyncio.CancelledError)


class _Caught:
    """Runs the app's code and keeps only the type name of what it raised.

    Of a ``DeliveryError`` it also keeps ``code`` and ``retry_after``.

    A context manager, so that the exception and its text, which can hold a credential, are
    dropped: an error raised after the block has neither as its cause or context.
    """

    failure: Optional[str] = None
    code: Optional[str] = None
    retry_after: Optional[float] = None

    def __enter__(self) -> "_Caught":
        return self

    def __exit__(
        self,
        kind: Optional[type[BaseException]],
        error: Optional[BaseException],
        _: object,
    ) -> bool:
        if kind is None or issubclass(kind, _PASSED_THROUGH):
            return False
        self.failure = kind.__name__
        if isinstance(error, DeliveryError):
            self.code, self.retry_after = error.code, error.retry_after
        return True


class Message(_Record):
    """What a Destination is given. Every value in it is already redacted.

    Example:
        >>> message = Message(
        ...     title="job failed",
        ...     tier="attention",
        ...     host="box-1",
        ...     event_url="https://app.example.com/events/e-1",
        ...     event={},
        ... )
        >>> message.text().splitlines()[0]
        'job failed'
    """

    title: str
    tier: Tier
    app: Optional[str] = None
    host: str
    trace_id: Optional[str] = None
    #: The link to the Event where it is recorded.
    event_url: str
    #: The Event's own link to the process that sent it.
    trace_url: Optional[str] = None
    attention_key: Optional[str] = None
    resolves: Optional[str] = None
    #: ``to_dict()`` of the Event, with long text cut.
    event: Dict[str, Any]

    def text(self) -> str:
        """The default plain message: the facts and links, and no ``attributes``."""
        facts = (
            ("tier", self.tier),
            ("app", self.app),
            ("host", self.host),
            ("trace id", self.trace_id),
            ("event", self.event_url),
            ("trace", self.trace_url),
        )
        lines = [f"{name}: {value}" for name, value in facts if value]
        return "\n".join([self.title, *lines])


class Destination(Protocol):
    """A person, channel or tracker that Messages are sent to.

    Example:
        >>> class Console:
        ...     def send(self, message: Message) -> None:
        ...         print(message.text())
    """

    def send(self, message: Message) -> None:
        """Send ``message``: return when it arrived, raise ``DeliveryError`` when it did not."""
        ...


def _cleaned(value: Any, depth: int, path: set[int]) -> Any:
    """A copy of ``value`` with every string cut and redacted by :func:`clean_text`.

    Redaction takes quadratic time on crafted text, and ``to_dict`` reads every string whole,
    so this has to happen first.
    """
    if isinstance(value, Enum):
        return value
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, _Record):
        return value.model_copy(
            update={name: _cleaned(item, depth, path) for name, item in value}
        )
    try:
        container = Redactor._as_container(value)
        if container is None:
            return value
        if depth >= MAX_DEPTH:
            return REDACTED
        if id(value) in path:
            return CIRCULAR
        path.add(id(value))
        try:
            if isinstance(container, Mapping):
                return {
                    key: _cleaned(item, depth + 1, path)
                    for key, item in container.items()
                }
            return [_cleaned(item, depth + 1, path) for item in container]
        finally:
            path.discard(id(value))
    except WALK_ERRORS:
        return REDACTED


class Delivery:
    """Sends recorded Notifications, each with a link to its Event.

    ``event_url`` is an http(s) link to one Event, with ``{event_id}`` where its id goes.
    ``is_recorded`` is given an Event id and returns True when your store holds that Event.
    Calls block, so in async code run them with ``asyncio.to_thread``.

    Args:
        event_url: The link template, e.g. ``https://app.example.com/events/{event_id}``.
        is_recorded: Your check that an Event is stored. Only ``True`` lets it be sent.

    Raises:
        DeliveryConfigError: ``event_url`` is not a usable link template.

    Example:
        >>> recorded = set()
        >>> delivery = Delivery(
        ...     event_url="https://app.example.com/events/{event_id}",
        ...     is_recorded=recorded.__contains__,
        ... )
    """

    def __init__(self, *, event_url: str, is_recorded: Callable[[str], bool]) -> None:
        problem = template_problem(event_url, _EVENT_ID)
        if problem is None and _EVENT_ID not in event_url:
            problem = f"must contain {_EVENT_ID}"
        if problem:
            raise DeliveryConfigError(f"event_url {problem}")
        self._event_url = event_url
        self._is_recorded = is_recorded

    def deliver(self, notification: Notification, destination: Destination) -> None:
        """Send ``notification`` to ``destination`` once, and return when it has arrived.

        Args:
            notification: A Notification that is already recorded.
            destination: Where to send it.

        Raises:
            NotANotificationError: ``notification`` is not a Notification.
            NotRecordedError: ``is_recorded`` did not return True, or raised.
            DeliveryError: The link could not be built, or ``send`` raised. The error names
                types only, because the text of the cause can hold a credential. It keeps
                ``code`` and ``retry_after`` of a ``DeliveryError`` that ``send`` raised.
        """
        if not isinstance(notification, Notification):
            raise NotANotificationError("only a Notification can be delivered")
        self._require_recorded(notification.id)
        message = self._message(notification)
        with _Caught() as sending:
            destination.send(message)
        if sending.failure:
            name = type(destination).__name__
            raise DeliveryError(
                f"{name} did not send: {sending.failure}",
                code=sending.code,
                retry_after=sending.retry_after,
            )

    def _require_recorded(self, event_id: str) -> None:
        recorded = False
        with _Caught() as checking:
            recorded = self._is_recorded(event_id)
        if checking.failure:
            raise NotRecordedError(f"not sent: is_recorded raised {checking.failure}")
        if recorded is not True:
            raise NotRecordedError("not sent: the Event is not recorded")

    def _message(self, notification: Notification) -> Message:
        event = _cleaned(notification, 0, set()).to_dict()
        link = fill(self._event_url, event["id"], _EVENT_ID)
        if link is None:
            raise DeliveryError("not sent: the link to the Event is too long to use")
        subject = event["subject"]
        title = event.get("log", {}).get("message", "")
        if not title.strip():
            title = f"{event['type']} {subject['kind']} {subject['id']}"
        part = event["notification"]
        return Message(
            title=" ".join(title.split())[:_TITLE_LIMIT],
            tier=part["tier"],
            app=event["app"],
            host=event["host"],
            trace_id=event["trace_id"],
            event_url=redact_url(link),
            trace_url=event.get("trace_url"),
            attention_key=part["attention_key"],
            resolves=part["resolves"],
            event=event,
        )
