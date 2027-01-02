# Delivery

Every Notification is sent through `Delivery`. It refuses an Event that is not recorded, builds a `Message` with a
link to the Event, and gives it to a Destination.

## Example

```python
from crew_logger import Delivery, EventSubject, Message, Notification


class Console:
    """A Destination: anything with this method."""

    def send(self, message: Message) -> None:
        print(message.text())  # your delivery; raise DeliveryError when it fails


recorded: set[str] = set()  # stands in for your store of Events

delivery = Delivery(
    event_url="https://app.example.com/events/{event_id}",
    is_recorded=recorded.__contains__,
)

note = Notification(
    type="my-app.job.failed",
    subject=EventSubject(kind="job", id="j-1"),
    tier="attention",
)
recorded.add(note.id)  # record the Event first
delivery.deliver(note, Console())
```

`Delivery` does not decide how often to send. Ask the [repeat policies](notification-policies.md) first, and
call `sent` after `deliver` returns.

`event_url` and `is_recorded` come from your app. `event_url` is held to the same rule as `trace_url`: an
absolute http(s) URL with no user or password, and `{event_id}` anywhere but the host. `is_recorded` is given the
Event id, and only `True` lets the Event be sent: a lookup that returns the stored row is refused, so return a
boolean.

Calls are synchronous. In async code use `await asyncio.to_thread(delivery.deliver, note, destination)`.

## Destinations

`Destination` is a protocol with one method, `send(message) -> None`. It returns when the message arrived and
raises `DeliveryError` when it did not. It must not be an `async` method: `deliver` does not await it. Put a
deadline on any remote call in it.

## Slack

`SlackDestination` posts each message to one channel with `chat.postMessage`.

```python
from crew_logger import SlackDestination


def read_bot_token() -> str:
    return secrets.get("slack-bot-token")  # your secret store


destination = SlackDestination("C0123456789", token=read_bot_token)  # the channel id
delivery.deliver(note, destination)
```

The bot needs the `chat:write` scope and must be in the channel. The token function is called at each send and what
it returns is not kept. Text from the Event is shown as written: it cannot mention a person or a channel, or make a
link. The links are the one to the Event and its `trace_url`, and link previews are off.

A send is tried once, with a 5 second timeout (for each wait on the network, not for the whole call). Nothing
sleeps or retries, and redirects are not followed. A failed send raises `DeliveryError`, with Slack's own error in
`code` (for example `channel_not_found`), or one of these:

| `code` | Meaning |
|--------|---------|
| `ratelimited` | HTTP 429; `retry_after` holds the seconds to wait, or `None` when Slack gave no usable value |
| `timeout` | Slack did not answer in time; the message may still have arrived |
| `request_failed` | the request could not be made, or the connection broke |
| `redirected`, `http_500`, ... | an HTTP status other than 200 and 429 |
| `bad_response` | the answer is not what `chat.postMessage` returns |
| `no_token` | the token function raised, or did not return a usable token |

## The message

| Field | Holds |
|-------|-------|
| `title` | the Log message, otherwise the type and the subject; one line, at most 200 characters |
| `tier` | `progress`, `milestone` or `attention` |
| `app`, `host`, `trace_id` | as on the Event |
| `event_url` | the link to the Event |
| `trace_url` | the Event's own `trace_url`, or `None` |
| `attention_key`, `resolves` | as on the Event |
| `event` | the Event's `to_dict()`, with long text cut |

`text()` is the default plain message: title, tier, app, host, trace id and links. It has no `attributes`.
A Destination that wants another format builds it from the fields.

## Errors

All of these are `DeliveryError`.

| Error | Raised when |
|-------|-------------|
| `DeliveryConfigError` | `event_url` is not usable; raised by `Delivery(...)` |
| `NotANotificationError` | the Event is not a `Notification` |
| `NotRecordedError` | `is_recorded` did not return `True`, or raised |
| `DeliveryError` | `send` raised, or the link would be too long to use |

An error from `send` or `is_recorded` is reported by its type only, because its text can hold a credential. Log
the detail inside your Destination, redacted, if you need it. `KeyboardInterrupt` and `asyncio.CancelledError`
pass through.

A Destination can set two fields on the `DeliveryError` it raises, and `deliver` keeps them: `code`, at most 64
letters, digits and `_`, and `retry_after`, in seconds and at most a day. A value of another shape is dropped.

```python
try:
    delivery.deliver(note, destination)
except DeliveryError as error:
    print(error.code, error.retry_after)
```

## Secrets

The message is redacted [by name](../SECURITY.md), as `to_dict()` is. Every string in it is treated as the
[repeat policies](notification-policies.md#secrets) treat a reason, so `api_key=...` and the password of a URL
are also hidden inside a sentence. A secret in ordinary prose is not found.

Only about 4,000 characters of each string are read, so that crafted text cannot stall a caller. A longer string
is cut at a space and ends in `[REDACTED]`, or is replaced by `[REDACTED]` when it has no space to cut at, or
starts like JSON or a URL.
