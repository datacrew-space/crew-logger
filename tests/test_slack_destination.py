"""SlackDestination, tested against a fake Slack on 127.0.0.1. Nothing here uses the network."""

import contextlib
import json
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from crew_logger import (
    Delivery,
    DeliveryConfigError,
    DeliveryError,
    EventSubject,
    LogLevel,
    NotificationLog,
    SlackDestination,
    slack,
)

# Built in pieces so that the secret scanner does not read the test text as a credential.
TOKEN = "-".join(["xoxb", "FAKEcanary", "0000"])
CANARY = "FAKEcanary0000"
FIELD = "api_" + "key"
EVENT_URL = "https://app.example.com/events/{event_id}"
TRACE_URL = "https://traces.example.com/t-1"


class FakeSlack:
    """Answers every POST with the set status, headers and body, and keeps what it got."""

    def __init__(self):
        self.status = 200
        self.headers = {}
        self.body = {"ok": True}
        self.hang = False
        self.released = threading.Event()
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                sent = self.rfile.read(int(self.headers["Content-Length"]))
                fake.requests.append((self.path, dict(self.headers), json.loads(sent)))
                if fake.hang:
                    fake.released.wait(10)
                    return
                body = fake.body
                if not isinstance(body, bytes):
                    body = json.dumps(body).encode()
                self.send_response(fake.status)
                for name, value in fake.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(
            target=self.server.serve_forever, args=(0.01,), daemon=True
        ).start()

    def close(self):
        self.released.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake(monkeypatch):
    server = FakeSlack()
    monkeypatch.setattr(slack, "_API_URL", f"{server.url}/api/chat.postMessage")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield server
    server.close()


def note(message="job failed", **values):
    base = {
        "type": "my-app.job.failed",
        "subject": EventSubject(kind="job", id="j-1"),
        "tier": "attention",
        "app": "my-app",
        "host": "box-1",
        "level": LogLevel.ERROR,
        "message": message,
    }
    return NotificationLog(**{**base, **values})


def deliver(event=None, destination=None):
    destination = destination or SlackDestination("C0FAKE", lambda: TOKEN)
    delivery = Delivery(event_url=EVENT_URL, is_recorded=lambda _: True)
    delivery.deliver(event or note(), destination)


def failure(destination=None) -> DeliveryError:
    """The error ``deliver`` raises, checked to carry nothing of the token."""
    with pytest.raises(DeliveryError) as failed:
        deliver(destination=destination)
    error = failed.value
    shown = "".join(traceback.format_exception(error))
    assert CANARY not in shown + repr(error)
    assert error.__context__ is None and error.__cause__ is None
    return error


def elements(payload):
    (block,) = payload["blocks"]
    assert block["type"] == "rich_text"
    (section,) = block["elements"]
    assert section["type"] == "rich_text_section"
    return section["elements"]


def shown(payload):
    return "".join(e.get("text", e.get("url")) for e in elements(payload))


def links(payload):
    return [e for e in elements(payload) if e["type"] != "text"]


def test_a_notification_arrives_with_its_facts_and_our_links(fake):
    event = note(
        f"job failed {FIELD}={CANARY}",
        trace_id="t-1",
        trace_url=TRACE_URL,
        attributes={FIELD: CANARY, "detail": "attribute-value"},
    )

    deliver(event)

    ((path, headers, payload),) = fake.requests
    assert path == "/api/chat.postMessage"
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert headers["Content-Type"].startswith("application/json")
    assert payload["channel"] == "C0FAKE"
    assert payload["unfurl_links"] is False
    assert payload["unfurl_media"] is False
    link = f"https://app.example.com/events/{event.id}"
    assert links(payload) == [
        {"type": "link", "url": link},
        {"type": "link", "url": TRACE_URL},
    ]
    assert shown(payload) == (
        f"job failed {FIELD}=[REDACTED]\ntier: attention\napp: my-app\nhost: box-1\n"
        f"trace id: t-1\nevent: {link}\ntrace: {TRACE_URL}"
    )
    assert payload["text"] == shown(payload)
    assert CANARY not in json.dumps(payload)
    assert "attribute-value" not in json.dumps(payload)


def test_text_from_an_event_cannot_mention_or_link(fake):
    hostile = "<!channel> <@U123> <https://evil.example.com|ok> & https://e.example.com"
    event = note(hostile, app="<!here>", host="<!everyone>", trace_id="<@U999>")

    deliver(event)

    ((_, _, payload),) = fake.requests
    # Only our link is a link element, and rich_text shows text elements literally.
    assert links(payload) == [
        {"type": "link", "url": f"https://app.example.com/events/{event.id}"}
    ]
    for literal in (hostile, "<!here>", "<!everyone>", "<@U999>"):
        assert literal in shown(payload)
    # The fallback is read as markup, so nothing in it may open a tag.
    assert "<" not in payload["text"] and ">" not in payload["text"]
    assert "&lt;!channel&gt; &lt;@U123&gt;" in payload["text"]
    assert "&amp; https://e.example.com" in payload["text"]


def test_a_refused_send_gives_the_caller_slacks_code_and_nothing_else(fake):
    fake.body = {"ok": False, "error": "channel_not_found", "warning": "other-words"}

    error = failure()

    assert (error.code, error.retry_after) == ("channel_not_found", None)
    assert str(error) == (
        "SlackDestination did not send: DeliveryError (code channel_not_found)"
    )


@pytest.mark.parametrize(
    ("header", "seconds"),
    [
        ({"Retry-After": "30"}, 30),
        ({"Retry-After": "0"}, 0),
        ({}, None),
        ({"Retry-After": "soon"}, None),
        ({"Retry-After": "-5"}, None),
        ({"Retry-After": "1.5"}, None),
        ({"Retry-After": "9" * 400}, None),
        ({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, None),
    ],
)
def test_a_rate_limit_says_how_long_to_wait_and_does_not_retry(fake, header, seconds):
    fake.status, fake.headers, fake.body = 429, header, b"slow down"

    error = failure()

    assert (error.code, error.retry_after) == ("ratelimited", seconds)
    assert len(fake.requests) == 1


def test_the_timeout_is_five_seconds():
    assert slack._TIMEOUT_SECONDS == 5


def test_a_slack_that_does_not_answer_is_a_failed_send(fake, monkeypatch):
    monkeypatch.setattr(slack, "_TIMEOUT_SECONDS", 0.2)
    fake.hang = True

    assert failure().code == "timeout"


def test_a_slack_that_cannot_be_reached_is_a_failed_send(fake):
    fake.close()

    assert failure().code in ("request_failed", "timeout")


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"<html>gateway</html>",
        b"[" * 100_000,
        [],
        {},
        {"ok": "true"},
        {"ok": 1},
        {"ok": False},
        {"ok": False, "error": 7},
        {"ok": False, "error": ["channel_not_found"]},
        {"ok": False, "error": ""},
        {"ok": False, "error": "two words"},
        {"ok": False, "error": "a" * 65},
        {"ok": False, "error": TOKEN},
    ],
)
def test_a_malformed_answer_is_a_failed_send(fake, body):
    fake.body = body

    assert failure().code == "bad_response"


@pytest.mark.parametrize("status", [201, 422, 500])
def test_another_status_is_a_failed_send_even_if_the_body_says_ok(fake, status):
    fake.status = status

    assert failure().code == f"http_{status}"


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_is_not_followed(fake, status):
    other = FakeSlack()
    fake.status, fake.headers = status, {"Location": f"{other.url}/elsewhere"}
    try:
        assert failure().code == "redirected"
        assert other.requests == []
    finally:
        other.close()


def test_a_netrc_entry_does_not_replace_the_token(fake, monkeypatch, tmp_path):
    netrc = tmp_path / "netrc"
    netrc.write_text("machine 127.0.0.1 login someone password other\n")
    monkeypatch.setenv("NETRC", str(netrc))

    deliver()

    ((_, headers, _),) = fake.requests
    assert headers["Authorization"] == f"Bearer {TOKEN}"


def test_the_token_is_read_at_each_send_and_not_kept(fake):
    tokens = iter([f"{TOKEN}-1", f"{TOKEN}-2"])
    destination = SlackDestination("C0FAKE", lambda: next(tokens))
    assert fake.requests == []

    deliver(destination=destination)
    deliver(destination=destination)

    sent = [headers["Authorization"] for _, headers, _ in fake.requests]
    assert sent == [f"Bearer {TOKEN}-1", f"Bearer {TOKEN}-2"]
    assert CANARY not in repr(destination) + str(vars(destination))


def broken_token():
    raise RuntimeError(f"vault said {TOKEN}")


@pytest.mark.parametrize(
    "token",
    [
        broken_token,
        lambda: "",
        lambda: None,
        lambda: TOKEN.encode(),
        lambda: f"{TOKEN}\n",
        lambda: f"{TOKEN}\N{SNOWMAN}",
    ],
)
def test_without_a_usable_token_nothing_is_posted(fake, token):
    error = failure(SlackDestination("C0FAKE", token))

    assert error.code == "no_token"
    assert fake.requests == []


@pytest.mark.parametrize(
    ("status", "body"), [(200, {"ok": True}), (200, {"ok": False}), (429, {})]
)
def test_the_token_is_not_logged(fake, caplog, capsys, status, body):
    caplog.set_level("DEBUG")
    fake.status, fake.body = status, body

    with contextlib.suppress(DeliveryError):
        deliver()

    output = capsys.readouterr()
    assert fake.requests
    assert CANARY not in caplog.text + output.out + output.err


def test_an_error_from_send_itself_holds_no_token(fake):
    fake.body = {"ok": False, "error": "invalid_auth"}
    destination = SlackDestination("C0FAKE", lambda: TOKEN)
    delivery = Delivery(event_url=EVENT_URL, is_recorded=lambda _: True)
    message = delivery._message(note())

    with pytest.raises(DeliveryError) as failed:
        destination.send(message)

    assert failed.value.__context__ is None and failed.value.__cause__ is None
    frames = traceback.walk_tb(failed.value.__traceback__)
    for frame, _ in frames:
        if frame.f_code.co_filename == slack.__file__:
            assert CANARY not in repr(frame.f_locals)


@pytest.mark.parametrize(
    ("channel", "token"),
    [("", lambda: TOKEN), (None, lambda: TOKEN), ("C0FAKE", TOKEN)],
)
def test_a_destination_without_a_channel_or_a_token_function_cannot_be_built(
    channel, token
):
    with pytest.raises(DeliveryConfigError) as refused:
        SlackDestination(channel, token)
    assert CANARY not in str(refused.value)
