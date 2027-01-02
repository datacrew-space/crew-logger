"""How often a notification may repeat: ``always``, ``limit`` and ``back_off``, with pauses.

An app configures a policy kind per key and writes no repeat logic. A key is a plain string, the
same value as a Notification's ``attention_key``. See ``docs/notification-policies.md``.
"""

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Literal

from .client.exceptions import (
    NaiveDatetimeError,
    NotificationPolicyError,
    NotPausableError,
    PauseEndError,
    PolicyConfigError,
    PolicyStoreError,
    UnknownPolicyKeyError,
)
from .logger import get_logger
from .notification_store import (
    MAX_MINUTES,
    STORE_ERRORS,
    Store,
    StoredPause,
    Wait,
)
from .redaction import REDACTED, is_sensitive_name, redact

DEFAULT_LONGEST_PAUSE_MINUTES = 1440
#: Redaction takes quadratic time on crafted text, so no more than this is read.
_TEXT_LIMIT = 4000
_BY_LIMIT = 100
_REASON_LIMIT = 500
_KEY_IN_MESSAGE_LIMIT = 200
_SETTINGS = {
    "always": (),
    "limit": ("minutes",),
    "back_off": ("first_minutes", "longest_minutes", "forget_after_minutes"),
}

# The user and password of a URL, wherever it stands in the text.
_URL_USERINFO = re.compile(r"(?<=://)[^\s/?#]*@")
# ``name=value``: the value is a quoted string (to the end when never closed), and whatever
# follows up to a space or the next ``name=``. The lookahead also finds names inside a value.
_ASSIGNED = re.compile(
    r"""(?<![\w.-])([\w.-]+)=(?=("(?:\\.|[^"\\])*"?|'(?:\\.|[^'\\])*'?|)"""
    r"""((?:(?!\s|[;,&|?#][\w.-]+=).)*))"""
)

# The start of text that redaction reads as one document: JSON, or a URL.
_ONE_DOCUMENT = re.compile(r"\s*(?:[{\[]|[A-Za-z][A-Za-z0-9+.\-]*://)")

HoldReason = Literal["waiting", "paused"]


@dataclass(frozen=True)
class NotificationDecision:
    """Send now, or hold until ``until`` because the key is ``waiting`` or ``paused``."""

    send: bool
    until: datetime | None = None
    reason: HoldReason | None = None


@dataclass(frozen=True)
class NotificationPause:
    """A saved pause. ``until`` is the real end, after the cut to the longest allowed."""

    key: str
    until: datetime
    by: str
    reason: str


@dataclass(frozen=True)
class NotificationStatus:
    """One known key. ``next_allowed`` is None when it may be sent now."""

    key: str
    kind: str
    last_sent: datetime | None
    next_allowed: datetime | None
    pause: NotificationPause | None


@dataclass(frozen=True)
class _Policy:
    kind: str
    first: float = 0
    longest: float = 0
    forget_after: float = 0
    longest_pause: float = 0


_SEND = NotificationDecision(send=True)


def _hide_assigned(text: str) -> str:
    """``text`` with the whole value of each sensitive ``name=value`` replaced."""
    parts, done = [], 0
    for match in _ASSIGNED.finditer(text):
        end = match.end(3)
        if match.start() >= done and end > match.end() and is_sensitive_name(match[1]):
            parts += [text[done : match.end()], REDACTED]
            done = end
    parts.append(text[done:])
    return "".join(parts)


def _capped(text: str) -> str:
    """``text``, or as much of a long one as is still redacted as the whole would be.

    A cut can remove what redaction needs, such as the ``@`` after a URL password. So the cut
    is made after a space, which no URL credential or ``name=value`` name spans, and a quoted
    value that loses its end is hidden to the end. JSON and a URL are read as one document,
    so a long one is hidden whole.
    """
    if len(text) <= _TEXT_LIMIT:
        return text
    if _ONE_DOCUMENT.match(text):
        return REDACTED
    end = _TEXT_LIMIT
    while end and not text[end - 1].isspace():
        end -= 1
    # The mark keeps the space in front of it, so what is left is not read as a form body.
    return text[:end] + REDACTED


def clean_text(text: str) -> str:
    """``text`` with named secrets hidden, reading at most about ``_TEXT_LIMIT`` characters.

    Redaction reads one name per string. So URL credentials and quoted or joined values are
    hidden first wherever they stand, then the text is redacted word by word and between
    punctuation. Coarse comes first, so a value that holds a separator is hidden whole.
    """
    text = _URL_USERINFO.sub(f"{REDACTED}@", redact(_capped(str(text))))
    text = _hide_assigned(text)
    for separators in (r"(\s+)", r"([\s,;?&|]+)"):
        pieces = re.split(separators, text)
        # Odd positions are the separators themselves.
        text = "".join(p if i % 2 else redact(p) for i, p in enumerate(pieces))
    return text


def _shown(key: object) -> str:
    """A key as it may appear in a message."""
    return repr(clean_text(str(key))[:_KEY_IN_MESSAGE_LIMIT])


def _utc(
    value: datetime,
    out_of_range: type[NotificationPolicyError] = NotificationPolicyError,
) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise NaiveDatetimeError("datetimes must be timezone-aware")
    try:
        return value.astimezone(UTC)
    except OverflowError as err:
        raise out_of_range("a datetime is outside what UTC can hold") from err


def _minutes(value: object, where: str) -> float:
    """``value`` as a positive number of minutes; ``where`` names the setting."""
    # The range test comes before isfinite, which overflows on a huge int.
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 < value <= MAX_MINUTES
        or not math.isfinite(value)
    ):
        raise PolicyConfigError(
            f"{where} must be a number above 0 and at most {MAX_MINUTES}"
        )
    return float(value)


def _policy(key: str, entry: object, longest_pause: float) -> _Policy:
    where = f"notification policy {_shown(key)}"
    if not isinstance(entry, Mapping):
        raise PolicyConfigError(f"{where}: the settings must be a mapping")
    kind = entry.get("kind")
    if not isinstance(kind, str) or kind not in _SETTINGS:
        raise PolicyConfigError(f"{where}: kind must be one of {', '.join(_SETTINGS)}")
    required = _SETTINGS[kind]
    allowed = {"kind", *required}
    if kind != "always":
        allowed.add("longest_pause_minutes")
    if unknown := [name for name in entry if name not in allowed]:
        raise PolicyConfigError(
            f"{where}: unknown setting {', '.join(map(_shown, unknown))}"
        )
    if missing := [name for name in required if name not in entry]:
        raise PolicyConfigError(f"{where}: missing setting {', '.join(missing)}")
    values = {name: _minutes(entry[name], f"{where}: {name}") for name in required}
    if "longest_pause_minutes" in entry:
        longest_pause = _minutes(
            entry["longest_pause_minutes"], f"{where}: longest_pause_minutes"
        )
    if kind == "always":
        return _Policy(kind)
    if kind == "limit":
        return _Policy(
            kind,
            first=values["minutes"],
            longest=values["minutes"],
            longest_pause=longest_pause,
        )
    if values["longest_minutes"] < values["first_minutes"]:
        raise PolicyConfigError(
            f"{where}: longest_minutes must not be below first_minutes"
        )
    return _Policy(
        kind,
        first=values["first_minutes"],
        longest=values["longest_minutes"],
        forget_after=values["forget_after_minutes"],
        longest_pause=longest_pause,
    )


def _record_path(path: str | os.PathLike[str]) -> Path:
    """``path`` made absolute, refusing what SQLite would not keep in a file."""
    raw = os.fspath(path)
    # Path() turns "" into "." and "./:memory:" into ":memory:".
    if (
        not isinstance(raw, str)
        or not raw
        or "\0" in raw
        or str(Path(raw)) == ":memory:"
        or str(Path(raw)).startswith("file:")
    ):
        raise PolicyConfigError("the record path must name a file on disk")
    return Path(raw).absolute()


def _starts_over(policy: _Policy, wait: Wait, now: datetime) -> bool:
    """True when the back-off that set ``wait`` is over: the condition was gone long enough.

    This is the one rule for a new episode, for both a send and a held notification.
    """
    return policy.kind == "back_off" and (
        wait.start_over or now - wait.seen >= timedelta(minutes=policy.forget_after)
    )


def _next_wait(
    policy: _Policy, previous: Wait | None, now: datetime
) -> tuple[float, bool]:
    """The wait a send starts, and whether the send after it must start over."""
    if policy.kind != "back_off" or previous is None:
        return policy.first, False
    starts_over = _starts_over(policy, previous, now)
    # As long as decide holds it.
    length = min(previous.minutes, policy.longest)
    # A second send while the wait is running, or just out of order, keeps the length; a new
    # episode seen meanwhile is remembered for the send after it.
    if abs(now - previous.sent) < timedelta(minutes=length):
        return max(length, policy.first), starts_over
    # Further in the past than that means the clock was set back.
    if starts_over or now < previous.sent:
        return policy.first, False
    return min(max(length * 2, policy.first), policy.longest), False


def _hold(
    policy: _Policy, wait: Wait | None, pause: StoredPause | None, now: datetime
) -> NotificationDecision:
    ends: list[tuple[datetime, HoldReason]] = []
    # A wait that starts in the future means the clock was set back: ignore it.
    if wait is not None and wait.sent <= now:
        # The longest wait may have been lowered since this one was stored.
        length = timedelta(minutes=min(wait.minutes, policy.longest))
        ends.append((wait.sent + length, "waiting"))
    if pause is not None:
        ends.append((pause.until, "paused"))
    ahead = [end for end in ends if end[0] > now]
    if not ahead:
        return _SEND
    until, reason = max(ahead)
    return NotificationDecision(send=False, until=until, reason=reason)


def _report(
    action: str,
    key: str,
    error: Exception,
    effect: str = "the notification may repeat",
) -> None:
    # The type only: an error message may quote what is stored.
    get_logger().warning_sync(
        f"notification policies: could not {action} for key {_shown(key)} "
        f"({type(error).__name__}); {effect}"
    )


class NotificationPolicies:
    """Repeat policies by key, recorded in a SQLite file shared by every process that uses it.

    Build one with :meth:`from_mapping`. Every ``now`` and ``until`` must be timezone-aware, and
    returned datetimes are in UTC. Calls block briefly on the file; in async code run them with
    ``asyncio.to_thread``. If the record cannot be read the answer is send, but :meth:`pause`,
    :meth:`resume` and :meth:`status` raise :class:`PolicyStoreError`.

    Example:
        >>> policies = NotificationPolicies.from_mapping(
        ...     {"disk.full": {"kind": "limit", "minutes": 15}}, path="notifications.db"
        ... )
        >>> now = datetime.now(UTC)
        >>> if policies.decide("disk.full", now).send:
        ...     policies.sent("disk.full", now)  # only after delivery worked
    """

    def __init__(self, policies: Mapping[str, _Policy], store: Store) -> None:
        self._policies = dict(policies)
        self._store = store

    @classmethod
    def from_mapping(
        cls,
        mapping: Mapping[str, Mapping[str, Any]],
        *,
        path: str | os.PathLike[str],
        longest_pause_minutes: float = DEFAULT_LONGEST_PAUSE_MINUTES,
    ) -> "NotificationPolicies":
        """Check ``mapping`` (key or ``*`` pattern to settings) and use the record at ``path``.

        Args:
            mapping: For each key, ``{"kind": ...}`` and that kind's settings.
            path: The SQLite file, used for nothing else. It is created on first write;
                its folder must exist. A relative path is fixed at this call.
            longest_pause_minutes: The longest pause, unless a policy sets its own.

        Returns:
            NotificationPolicies: The policies over that record.

        Raises:
            PolicyConfigError: A key, a setting or the path is not valid.
        """
        if not isinstance(mapping, Mapping):
            raise PolicyConfigError("notification policies must be a mapping")
        longest_pause = _minutes(longest_pause_minutes, "longest_pause_minutes")
        policies = {}
        for key, entry in mapping.items():
            if not isinstance(key, str) or not key:
                raise PolicyConfigError(
                    f"notification policy {_shown(key)}: a key must be a non-empty string"
                )
            policies[key] = _policy(key, entry, longest_pause)
        return cls(policies, Store(_record_path(path)))

    def _find(self, key: str | None) -> _Policy | None:
        """The exact policy, else that of the longest matching ``*`` pattern."""
        if key is None:
            return None
        if key in self._policies:
            return self._policies[key]
        matches = [p for p in self._policies if "*" in p and fnmatchcase(key, p)]
        return self._policies[max(matches, key=len)] if matches else None

    def _limited(self, key: str | None) -> _Policy | None:
        """The policy that can hold ``key`` back, or None when it always sends."""
        policy = self._find(key)
        return None if policy is None or policy.kind == "always" else policy

    def _pausable(self, key: str) -> _Policy:
        if policy := self._limited(key):
            return policy
        if self._find(key) is None:
            raise UnknownPolicyKeyError(
                f"key {_shown(key)} matches no policy, so it cannot be paused or resumed"
            )
        raise NotPausableError(
            f"key {_shown(key)} is always sent, so it cannot be paused or resumed"
        )

    def decide(self, key: str | None, now: datetime) -> NotificationDecision:
        """Whether to send ``key`` now. Changes nothing."""
        now = _utc(now)
        if (policy := self._limited(key)) is None:
            return _SEND
        try:
            wait, pause, problems = self._store.read(key)
        except STORE_ERRORS as error:
            _report("read the record", key, error)
            return _SEND
        for error in problems:
            _report("read part of the record", key, error)
        return _hold(policy, wait, pause, now)

    def sent(self, key: str | None, now: datetime) -> None:
        """Record that ``key`` was delivered, which starts its wait."""
        now = _utc(now)
        if (policy := self._limited(key)) is None:
            return
        try:
            self._store.write_sent(
                key, now, lambda previous: _next_wait(policy, previous, now)
            )
        except STORE_ERRORS as error:
            _report("record a send", key, error)

    def held(self, key: str | None, now: datetime) -> None:
        """Record that the condition behind ``key`` is still there, so its back-off keeps growing."""
        now = _utc(now)
        if (policy := self._limited(key)) is None:
            return
        try:
            self._store.write_seen(
                key, now, lambda wait: _starts_over(policy, wait, now)
            )
        except STORE_ERRORS as error:
            _report("record a held notification", key, error)

    def ended(self, key: str | None, now: datetime) -> None:
        """Record that the condition behind ``key`` is over, so the next one sends.

        The wait is cleared, and the one after the next send is the policy's first. A pause
        stays as it is; :meth:`resume` is what ends one.
        """
        _utc(now)
        if self._limited(key) is None:
            return
        try:
            self._store.delete_wait(key)
        except STORE_ERRORS as error:
            _report("clear a wait", key, error, "the notification may stay held")

    def pause(
        self, key: str, until: datetime, by: str, reason: str, now: datetime
    ) -> NotificationPause:
        """Hold ``key`` back until ``until``, replacing any earlier pause.

        ``by`` and ``reason`` are redacted by name and cut to 100 and 500 characters.

        Returns:
            NotificationPause: What was saved, with the real end.

        Raises:
            NotPausableError: The key is ``always``.
            UnknownPolicyKeyError: The key matches no policy (a ``NotPausableError``).
            PauseEndError: ``until`` is not after ``now``, or is out of range.
            PolicyStoreError: The pause was not saved.
        """
        now, until = _utc(now), _utc(until, PauseEndError)
        policy = self._pausable(key)
        if until <= now:
            raise PauseEndError(f"the pause of key {_shown(key)} must end after now")
        stored = StoredPause(
            # Added to the difference, so that no sum passes the end of the calendar.
            until=now + min(until - now, timedelta(minutes=policy.longest_pause)),
            by=clean_text(by)[:_BY_LIMIT],
            reason=clean_text(reason)[:_REASON_LIMIT],
        )
        try:
            self._store.write_pause(key, stored)
        except STORE_ERRORS as error:
            raise PolicyStoreError(
                f"the pause of key {_shown(key)} was not saved ({type(error).__name__})"
            ) from error
        return NotificationPause(
            clean_text(key), stored.until, stored.by, stored.reason
        )

    def resume(self, key: str, by: str, now: datetime) -> None:
        """End the pause of ``key`` and clear its wait, so the next one sends.

        A key that is no longer configured can be resumed while a pause is recorded for it.

        Raises:
            NotPausableError: The key is ``always``.
            UnknownPolicyKeyError: The key matches no policy and has no recorded pause.
            PolicyStoreError: The change was not saved.
        """
        _utc(now)
        unknown = self._find(key) is None
        # A configured key must be pausable; a key that is not text has no record.
        if not unknown or not isinstance(key, str):
            self._pausable(key)
        try:
            if not unknown:
                self._store.delete(key)
            elif not self._store.delete_paused(key):
                self._pausable(key)  # raises: there is nothing to resume
        except STORE_ERRORS as error:
            raise PolicyStoreError(
                f"the resume of key {_shown(key)} was not saved ({type(error).__name__})"
            ) from error
        get_logger().info_sync(
            f"notification policies: key {_shown(key)} resumed by {_shown(by)}"
        )

    def status(self, now: datetime) -> tuple[NotificationStatus, ...]:
        """Every known key, sorted: those recorded and those configured by exact name.

        Keys are shown with named secrets hidden. A stored row that cannot be read is
        left out and logged.

        Raises:
            PolicyStoreError: The record could not be read.
        """
        now = _utc(now)
        try:
            waits, pauses, problems = self._store.read_all()
        except STORE_ERRORS as error:
            raise PolicyStoreError(
                f"the notification record could not be read ({type(error).__name__})"
            ) from error
        for key, error in problems:
            _report("read a stored row", str(key), error)
        exact = {key for key in self._policies if "*" not in key}
        listed = []
        for key in sorted(exact | waits.keys() | pauses.keys()):
            if (policy := self._find(key)) is None:
                continue
            wait, pause = waits.get(key), pauses.get(key)
            if policy.kind == "always":
                wait = pause = None
            shown = clean_text(key)
            listed.append(
                NotificationStatus(
                    key=shown,
                    kind=policy.kind,
                    last_sent=wait.sent if wait else None,
                    next_allowed=_hold(policy, wait, pause, now).until,
                    pause=NotificationPause(shown, pause.until, pause.by, pause.reason)
                    if pause and pause.until > now
                    else None,
                )
            )
        return tuple(listed)
