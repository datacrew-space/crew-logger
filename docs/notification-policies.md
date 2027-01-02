# Notification repeat policies

How often a notification may repeat is configuration. Pick a policy kind for each key, ask before sending,
and write no repeat logic in the app. Send through [Delivery](delivery.md).

| Kind | Does | Settings (minutes) |
|------|------|----------|
| `always` | sends every time; cannot be held back or paused | none |
| `limit` | sends at most once per interval | `minutes` |
| `back_off` | each wait is twice the one before, up to a cap, and starts over once the condition has been gone for a while | `first_minutes`, `longest_minutes`, `forget_after_minutes` |

## Example

```python
from datetime import UTC, datetime, timedelta

from crew_logger import (
    Delivery,
    EventSubject,
    Message,
    Notification,
    NotificationPolicies,
)

policies = NotificationPolicies.from_mapping(
    {
        "door.*": {
            "kind": "back_off",
            "first_minutes": 15,
            "longest_minutes": 240,
            "forget_after_minutes": 360,
        },
        "disk.full": {"kind": "limit", "minutes": 15},
        "smoke": {"kind": "always"},
    },
    path="notifications.db",
)


class Console:
    def send(self, message: Message) -> None:
        print(message.text())  # your delivery; raise DeliveryError when it fails


recorded: set[str] = set()  # stands in for your store of Events
delivery = Delivery(
    event_url="https://app.example.com/events/{event_id}",
    is_recorded=recorded.__contains__,
)


def notify(key: str) -> None:
    note = Notification(
        type="my-app.door.left-open",
        subject=EventSubject(kind="door", id="back"),
        tier="attention",
        attention_key=key,
    )
    recorded.add(note.id)  # record every Event, sent or held
    now = datetime.now(UTC)
    if policies.decide(key, now).send:
        delivery.deliver(note, Console())
        policies.sent(key, now)  # only after delivery worked, so a failed send starts no wait
    else:
        policies.held(key, now)  # still there, so the back-off keeps growing


notify("door.back")  # sends
notify("door.back")  # held for 15 minutes

now = datetime.now(UTC)
pause = policies.pause("disk.full", now + timedelta(hours=2), "sam", "replacing the disk", now)
print(pause.until)
policies.resume("disk.full", "sam", now)
```

## Keys

A key is a plain string, the same value as a Notification's `attention_key`. An exact key wins over a
pattern. A pattern is a key containing `*`, matched case-sensitively as by `fnmatch.fnmatchcase` (so `?`
and `[...]` also work inside a pattern). Of several matching patterns the longest wins; of two equally
long ones, the first in the mapping. A `None` key, or one that no policy matches, is always sent and
nothing is recorded for it.

The library does not read your configuration file: pass the mapping yourself. An unknown kind, an unknown
or missing setting, or a number that is not finite and above 0 raises `PolicyConfigError` naming the key.
Numbers may be at most ten years in minutes, and `longest_minutes` may not be below `first_minutes`.

## Calls

| Call | Does |
|------|------|
| `decide(key, now)` | Answers only: send, or held with `until` and `reason` (`waiting` or `paused`; the later end wins) |
| `sent(key, now)` | Starts the wait |
| `held(key, now)` | Notes that the condition is still there |
| `ended(key, now)` | Says that the condition is over: clears the wait and leaves a pause, so the next one sends unless paused |
| `pause(key, until, by, reason, now)` | Holds the key; replaces an earlier pause; returns the real end |
| `resume(key, by, now)` | Ends the pause and clears the wait, so the next one sends |
| `status(now)` | Each recorded key and each exactly configured key: kind, last sent, next allowed, pause |

Every datetime must be timezone-aware (`NaiveDatetimeError`); returned ones are in UTC.

A pause always ends. It is cut to `longest_pause_minutes` (default 1440; pass it to `from_mapping`, or set
it on one policy). A pause can still outlast that limit if the clock is set back, or if the limit is
lowered after the pause was saved; `resume` ends it.

## Back-off

For `back_off`, each send is followed by twice the previous wait, up to `longest_minutes`. It starts over at
`first_minutes` once the condition has been absent, meaning neither `sent` nor `held`, for
`forget_after_minutes`. This also applies when the condition comes back while the key is still held by a
wait or a pause: the current hold runs its course, and the send after it starts over.

Call `ended` when your app knows that the condition is over, such as a job that succeeded after failing. The
next notification then sends, and its wait is `first_minutes` again, without waiting for
`forget_after_minutes`. It clears the wait of a `limit` key too. A pause that a person set stays; `resume`
is what ends it.

Call `held` every time `decide` answers hold, as in the example. Without it a long wait looks like an
absence: when `forget_after_minutes` is no longer than the waits, the back-off never grows.

A second `sent` while a wait is still running, such as two processes sending at once, keeps the wait length,
even after an absence: the send after that one starts over.
A wait is never longer than the longest the policy allows today. If the clock is set back, a wait that now
starts in the future is ignored. A pause keeps the end time it was given.

## Errors

All of these are `NotificationPolicyError`.

| Error | Raised when |
|-------|-------------|
| `PolicyConfigError` | a setting or the path is not valid, or `notification_router` got no dependency |
| `NaiveDatetimeError` | a datetime has no time zone |
| `NotPausableError` | `pause` or `resume` of a key that is always sent |
| `UnknownPolicyKeyError` | `pause` or `resume` of a key that matches no policy (a `NotPausableError`) |
| `PauseEndError` | the pause's `until` is not after `now`, or is out of range |
| `PolicyStoreError` | `pause`, `resume` or `status` could not use the record |

A time that cannot be expressed in UTC raises `NotificationPolicyError`. A key that is no longer configured
can still be resumed while a pause is recorded for it.

## The record

The record is one SQLite file, shared safely by the processes and threads that use it. Give it a file of its
own on a local disk, in a folder that exists; `:memory:` and `file:` URIs are refused. Each call is one short
transaction. A call that finds the record locked by another writer gives up after about two seconds, so in
async code run the calls with `asyncio.to_thread`.

When the record cannot be read or written, the notification is sent: `decide` answers send, and `sent` and
`held` log a warning through the crew-logger global logger and return. `ended` does the same, and the wait
then stays. `pause`, `resume` and `status` raise
`PolicyStoreError` instead, so a caller is never told that a pause holds when it does not. This includes a
missing folder, and a file that is not a record of this version.

The wait and the pause of a key are read separately, so a damaged wait does not hide a pause. `status` leaves
out a stored row that it cannot read, and logs its key.

## HTTP API

A router to mount on your own server, behind your own authentication. It needs FastAPI:

```bash
pip install "crew-logger[fastapi]"
```

```python
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException

from crew_logger import NotificationPolicies
from crew_logger.notification_api import notification_router

policies = NotificationPolicies.from_mapping(
    {"disk.full": {"kind": "limit", "minutes": 15}}, path="notifications.db"
)


def current_user(x_api_key: Annotated[str, Header()] = "") -> str:
    """Your authentication: raise to refuse, else return the caller's name."""
    name = {"change-me": "sam"}.get(x_api_key)  # a stand-in for your own check
    if name is None:
        raise HTTPException(401, "not signed in")
    return name


app = FastAPI()
app.include_router(notification_router(policies, authenticate=current_user))
```

| Route | Does | Answers |
|-------|------|---------|
| `GET /notifications` | the status list, as `status` returns it | 200 |
| `PUT /notifications/{key}/pause` | pauses the key; body `minutes` or `until`, and `reason` | 200 with the saved pause |
| `DELETE /notifications/{key}/pause` | resumes the key now | 204 |

`authenticate` is required. It is the only source of the name recorded with a pause, and a result that is
not a non-blank string is refused with 401. Every caller it lets through may use all three routes.

`until` is an ISO 8601 time with a zone, and `minutes` a number above 0. A pause longer than the longest
allowed is cut to it. Percent-encode the key in the URL; it may contain `/`.

| Status | When |
|--------|------|
| 401 | `authenticate` gave no name; your dependency chooses its own refusals |
| 404 | the key matches no policy |
| 409 | the key is `always` |
| 422 | the body is not valid, or the pause would not end after now; the answer does not repeat the request |
| 503 | the record could not be used, so nothing was saved |

The routes run on FastAPI's thread pool, so the record does not block the event loop. `crew_logger` itself
does not import FastAPI.

## Secrets

`by` and `reason` are redacted before they are stored, then cut to 100 and 500 characters. Redaction is
[by name](../SECURITY.md): `api_key=...` is hidden, also when the value is quoted, and so are the user and
password of a URL. A secret in ordinary prose (`api_key: ...`, `api_key = ...` with spaces, `--password ...`,
JSON inside a sentence, or the bare value) is not, and an unquoted value ends at the first space. Keys are stored as written, because they have to match, so a key must not hold a secret.
They are redacted the same way in status, results, errors and log lines, but the router takes a key from
the URL, which your server's access log records.

Redaction reads at most about 4,000 characters of `by`, `reason` or a key shown in a message or a status, so
that crafted text cannot stall a caller. A longer text is cut at a space and ends in `[REDACTED]`. It is
replaced by `[REDACTED]` altogether when it has no space to cut at, or starts like JSON or a URL.
