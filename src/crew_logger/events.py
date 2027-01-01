"""Events: what happened, as classes an app subclasses next to the code that emits them.

::

    Event                  type, subject, occurred_at, status, attributes, ...
     |- Log                + level, message
     |   `- NotificationLog  (also a Notification)
     `- Notification       + tier, attention_key, resolves

An app fixes values by subclassing, and emits with ``CrewLogger.emit``::

    class JobFailed(NotificationLog):
        type: str = "my-app.job.failed"
        tier: Tier = "attention"

The checks below are validators, not field constraints, because a subclass that fixes a
value re-annotates the field and would drop a constraint declared on it.
"""

import datetime as dt
import re
import socket
import uuid
from typing import Any, Dict, Iterable, Literal, Optional, Tuple

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .client.enums import LogLevel
from .redaction import redact
from .trace_links import url_problem

#: How much a Notification asks of the person or agent who receives it.
Tier = Literal["progress", "milestone", "attention"]

#: The Organization of an Event that belongs to no customer.
OPERATOR_ORGANIZATION = "operator"

_TYPE = re.compile(r"[a-z][a-z0-9_-]*(\.[a-z0-9_-]+)+")

_CONFIG = ConfigDict(
    frozen=True,
    extra="forbid",
    validate_default=True,
    hide_input_in_errors=True,
)


def _at_most(value: Optional[str], limit: int) -> Optional[str]:
    if value is not None and len(value) > limit:
        raise ValueError(f"at most {limit} characters")
    return value


class _Record(BaseModel):
    """Shared behaviour: frozen, no unknown fields, and a redacted ``repr``."""

    model_config = _CONFIG

    def __repr_args__(self) -> Iterable[Tuple[Optional[str], Any]]:
        for name, value in super().__repr_args__():
            yield name, redact({name: value})[name]


class EventSubject(_Record):
    """What an Event is about."""

    kind: str = Field(min_length=1, max_length=80)
    id: str = Field(min_length=1, max_length=200)


class EventOrigin(_Record):
    """The place the work was started, such as a channel and thread."""

    surface: str
    ref: Optional[str] = None


class Event(_Record):
    """Something that happened. ``id`` is assigned here, before anything stores it.

    Put facts in ``attributes``: a field a subclass adds is not serialised.

    Example:
        >>> event = Event(
        ...     type="my-app.job.seen", subject=EventSubject(kind="job", id="j-1")
        ... )
        >>> event.dedupe_key == event.id
        True
    """

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    type: str
    subject: EventSubject
    occurred_at: AwareDatetime = Field(
        default_factory=lambda: dt.datetime.now(dt.timezone.utc)
    )
    status: Optional[str] = None
    attributes: Dict[str, Any] = Field(default_factory=dict)
    #: The ``id`` when not given.
    dedupe_key: str = ""
    origin: Optional[EventOrigin] = None
    app: Optional[str] = None
    host: str = Field(default_factory=socket.gethostname)
    organization: str = OPERATOR_ORGANIZATION
    trace_id: Optional[str] = None
    #: Where to see the process that sent this: an http(s) URL with no login in it.
    trace_url: Optional[str] = None
    session_id: Optional[str] = None

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not value:
            raise ValueError("id must not be empty")
        return value

    @field_validator("type")
    @classmethod
    def _check_type(cls, value: str) -> str:
        _at_most(value, 120)
        if not _TYPE.fullmatch(value):
            raise ValueError("type must be dotted lower-case, e.g. 'my-app.job.failed'")
        return value

    @field_validator("trace_url")
    @classmethod
    def _check_trace_url(cls, value: Optional[str]) -> Optional[str]:
        problem = None if value is None else url_problem(value)
        if problem:
            raise ValueError(f"trace_url {problem}")
        return value

    @field_validator("organization")
    @classmethod
    def _check_organization(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("organization must not be empty")
        return value

    @field_validator("dedupe_key")
    @classmethod
    def _check_dedupe_key(cls, value: str) -> str:
        _at_most(value, 300)
        return value

    @model_validator(mode="after")
    def _default_dedupe_key(self) -> "Event":
        if not self.dedupe_key:
            object.__setattr__(self, "dedupe_key", self.id)  # the model is frozen
        return self

    def to_dict(self) -> Dict[str, Any]:
        """The serialised form, with credential-like values hidden.

        The whole dict, every field and part, goes through
        :mod:`crew_logger.redaction`, so a field added here is covered too. Names
        added with ``register_sensitive_names`` also apply to its keys.

        The optional parts are nested under ``log`` and ``notification``; an absent
        part is an absent key. The class name is never written.
        """
        origin = self.origin
        return redact(
            {
                "id": self.id,
                "type": self.type,
                "subject": {"kind": self.subject.kind, "id": self.subject.id},
                "occurred_at": self.occurred_at.isoformat(),
                "status": self.status,
                "attributes": self.attributes,
                "dedupe_key": self.dedupe_key,
                "origin": None
                if origin is None
                else {"surface": origin.surface, "ref": origin.ref},
                "app": self.app,
                "host": self.host,
                "organization": self.organization,
                "trace_id": self.trace_id,
                **({} if self.trace_url is None else {"trace_url": self.trace_url}),
                "session_id": self.session_id,
                **self._parts(),
            }
        )

    def _parts(self) -> Dict[str, Any]:
        """The optional parts. Each subclass adds its own and calls ``super()``."""
        return {}


class Log(Event):
    """An Event with a level and a message.

    Example:
        >>> log = Log(
        ...     type="my-app.job.done",
        ...     subject=EventSubject(kind="job", id="j-1"),
        ...     level=LogLevel.INFO,
        ...     message="done",
        ... )
    """

    level: LogLevel
    message: str

    def _parts(self) -> Dict[str, Any]:
        part = {"level": self.level.value.lower(), "message": self.message}
        return {"log": part, **super()._parts()}


class Notification(Event):
    """An Event someone should be told about.

    Example:
        >>> note = Notification(
        ...     type="my-app.research.done",
        ...     subject=EventSubject(kind="research", id="r-1"),
        ...     tier="milestone",
        ... )
    """

    tier: Tier
    attention_key: Optional[str] = None
    resolves: Optional[str] = None

    @field_validator("attention_key", "resolves")
    @classmethod
    def _check_keys(cls, value: Optional[str]) -> Optional[str]:
        return _at_most(value, 200)

    def _parts(self) -> Dict[str, Any]:
        part = {
            "tier": self.tier,
            "attention_key": self.attention_key,
            "resolves": self.resolves,
        }
        return {"notification": part, **super()._parts()}


class NotificationLog(Log, Notification):
    """A Log that is also a Notification.

    Example:
        >>> class JobFailed(NotificationLog):
        ...     type: str = "my-app.job.failed"
        ...     tier: Tier = "attention"
    """
