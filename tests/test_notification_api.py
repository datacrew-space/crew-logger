"""The router over notification policies: routes, authentication, errors and what it shows."""

import asyncio
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

import crew_logger
from crew_logger import (
    CrewLogger,
    LogLevel,
    NotificationPolicies,
    PolicyConfigError,
    create_file_config,
)
from crew_logger.notification_api import notification_router

CANARY = "FAKEcanary0000"
# Built in pieces so that the secret scanner does not read the test text as a credential.
FIELD_A = "api_" + "key"
FIELD_B = "pass" + "word"
SECRET = f"{FIELD_A}={CANARY}"
MAPPING = {
    "door.*": {"kind": "limit", "minutes": 15},
    "smoke": {"kind": "always"},
    f"{FIELD_A}=*": {"kind": "limit", "minutes": 15},
}
ALLOWED = {"x-user": "sam"}
DENIED = {"x-user": "mallory"}


def authenticate(x_user: Annotated[str | None, Header()] = None) -> str:
    if x_user != "sam":
        raise HTTPException(401, "not signed in")
    return x_user


@pytest.fixture(autouse=True)
def log_text(tmp_path, monkeypatch):
    """Send the global logger to a file and return a reader of that file."""
    log_file = tmp_path / "library.log"
    config = create_file_config(file_path=str(log_file), level=LogLevel.DEBUG)
    monkeypatch.setattr(
        crew_logger.logger, "_global_logger", CrewLogger(config, "api-test")
    )
    return lambda: log_file.read_text(encoding="utf-8") if log_file.exists() else ""


@pytest.fixture
def path(tmp_path):
    return tmp_path / "notifications.db"


@pytest.fixture
def policies(path):
    return NotificationPolicies.from_mapping(MAPPING, path=path)


def build_app(policies, dependency=authenticate, **options):
    app = FastAPI()
    app.include_router(
        notification_router(policies, authenticate=dependency), **options
    )
    return app


@pytest.fixture
def client(policies):
    return TestClient(build_app(policies))


def url(key):
    return f"/notifications/{quote(key, safe='')}/pause"


def pause(client, key="door.back", headers=ALLOWED, **body):
    body.setdefault("reason", "painting")
    if "until" not in body:
        body.setdefault("minutes", 30)
    return client.put(url(key), json=body, headers=headers)


def paused(policies, key="door.back"):
    return policies.decide(key, datetime.now(UTC)).reason == "paused"


# --- building ---------------------------------------------------------------------


def test_the_router_needs_an_authentication_dependency(policies):
    with pytest.raises(TypeError):
        notification_router(policies)
    for missing in (None, "sam"):
        with pytest.raises(PolicyConfigError, match="authentication"):
            notification_router(policies, authenticate=missing)


def test_the_core_imports_without_fastapi():
    script = (
        "import sys\n"
        "for name in ('fastapi', 'starlette'):\n"
        "    sys.modules[name] = None\n"
        "import crew_logger\n"
        "crew_logger.NotificationPolicies\n"
        "try:\n"
        "    import crew_logger.notification_api\n"
        "except ImportError:\n"
        "    print('needs fastapi')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert (result.returncode, result.stdout.strip()) == (0, "needs fastapi")


# --- allow and deny, route by route ------------------------------------------------


def test_get_lists_the_status(client, policies):
    policies.sent("door.back", datetime.now(UTC))
    response = client.get("/notifications", headers=ALLOWED)
    assert response.status_code == 200
    entries = {entry["key"]: entry for entry in response.json()}
    assert set(entries) == {"door.back", "smoke"}
    assert entries["door.back"]["kind"] == "limit"
    assert entries["door.back"]["last_sent"] and entries["door.back"]["next_allowed"]
    assert entries["smoke"] == {
        "key": "smoke",
        "kind": "always",
        "last_sent": None,
        "next_allowed": None,
        "pause": None,
    }


def test_get_is_denied_without_authentication(client, policies):
    policies.sent("door.back", datetime.now(UTC))
    response = client.get("/notifications", headers=DENIED)
    assert response.status_code == 401
    assert "door" not in response.text


def test_put_pauses_in_the_callers_name(client, policies):
    before = datetime.now(UTC)
    response = pause(client, by="someone else")
    assert response.status_code == 200
    body = response.json()
    assert (body["key"], body["by"], body["reason"]) == ("door.back", "sam", "painting")
    until = datetime.fromisoformat(body["until"])
    assert timedelta(minutes=30) <= until - before < timedelta(minutes=31)
    assert paused(policies)
    (entry,) = [e for e in policies.status(datetime.now(UTC)) if e.key == "door.back"]
    assert entry.pause.by == "sam"


def test_put_takes_until(client):
    until = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=2)
    response = pause(client, until=until.isoformat())
    assert response.status_code == 200
    assert datetime.fromisoformat(response.json()["until"]) == until


@pytest.mark.parametrize("asked", [10**6, 1e300, 10**30])
def test_a_long_pause_is_cut_to_the_longest_allowed(client, asked):
    before = datetime.now(UTC)
    response = pause(client, minutes=asked)
    assert response.status_code == 200
    until = datetime.fromisoformat(response.json()["until"])
    assert until - before < timedelta(minutes=1441)


def test_put_is_denied_without_authentication(client, path):
    assert pause(client, headers=DENIED).status_code == 401
    assert pause(client, headers={}).status_code == 401
    assert not path.exists()


def test_delete_resumes(client, policies):
    pause(client)
    response = client.delete(url("door.back"), headers=ALLOWED)
    assert (response.status_code, response.content) == (204, b"")
    assert not paused(policies)


def test_delete_is_denied_without_authentication(client, policies):
    pause(client)
    before = policies.status(datetime.now(UTC))
    assert client.delete(url("door.back"), headers=DENIED).status_code == 401
    assert policies.status(datetime.now(UTC)) == before
    assert paused(policies)


@pytest.mark.parametrize("name", [None, "", "  ", 7, {"name": "sam"}])
def test_a_dependency_that_gives_no_name_denies(policies, path, name):
    client = TestClient(build_app(policies, lambda: name))
    responses = [
        client.get("/notifications"),
        pause(client),
        client.delete(url("door.back")),
    ]
    assert [r.status_code for r in responses] == [401, 401, 401]
    assert not path.exists()


def test_an_async_dependency_supplies_the_name(policies):
    async def who() -> str:
        return "robot"

    client = TestClient(build_app(policies, who))
    assert pause(client).json()["by"] == "robot"


# --- keys ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key", ["door.back.left", "door.a b", "door.a/b", "door.50%?#&", "door.é/pause"]
)
def test_a_key_with_dots_or_encoding(policies, key):
    client = TestClient(build_app(policies, prefix="/api"))
    response = client.put(
        "/api" + url(key), json={"minutes": 5, "reason": "x"}, headers=ALLOWED
    )
    assert (response.status_code, response.json()["key"]) == (200, key)
    assert paused(policies, key)
    assert client.delete("/api" + url(key), headers=ALLOWED).status_code == 204
    assert not paused(policies, key)


def test_an_always_key_answers_409(client, path):
    for response in (
        pause(client, "smoke"),
        client.delete(url("smoke"), headers=ALLOWED),
    ):
        assert response.status_code == 409
        assert "always" in response.json()["detail"]
    assert not path.exists()


def test_an_unknown_key_answers_404(client, path):
    for response in (
        pause(client, "window"),
        client.delete(url("window"), headers=ALLOWED),
    ):
        assert response.status_code == 404
        assert "window" in response.json()["detail"]
    assert not path.exists()


# --- bad requests -------------------------------------------------------------------


def raw_pause(client, content, content_type="application/json"):
    return client.put(
        url("door.back"),
        content=content,
        headers=ALLOWED | {"content-type": content_type},
    )


@pytest.mark.parametrize(
    ("content", "named"),
    [
        ('{"reason": "x"}', "exactly one of minutes or until"),
        (
            '{"reason": "x", "minutes": 5, "until": "2999-01-01T00:00:00Z"}',
            "exactly one of minutes or until",
        ),
        ('{"reason": "x", "minutes": null}', "exactly one of minutes or until"),
        ('{"minutes": 5}', "reason"),
        ('{"reason": 5, "minutes": 5}', "reason"),
        ('{"reason": "\\ud800", "minutes": 5}', "reason"),
        ('{"reason": "x", "minutes": 0}', "minutes"),
        ('{"reason": "x", "minutes": -1}', "minutes"),
        ('{"reason": "x", "minutes": 1e-12}', "after now"),
        ('{"reason": "x", "minutes": NaN}', "minutes"),
        ('{"reason": "x", "minutes": Infinity}', "minutes"),
        ('{"reason": "x", "minutes": 1e999}', "minutes"),
        ('{"reason": "x", "minutes": 1' + "0" * 400 + "}", "minutes"),
        ('{"reason": "x", "minutes": true}', "minutes"),
        ('{"reason": "x", "minutes": "5"}', "minutes"),
        ('{"reason": "x", "until": "2999-01-01T00:00:00"}', "until"),
        ('{"reason": "x", "until": "2999-01-01"}', "until"),
        ('{"reason": "x", "until": "soon"}', "ISO 8601"),
        ('{"reason": "x", "until": 32503680000}', "ISO 8601"),
        ('{"reason": "x", "until": "2000-01-01T00:00:00Z"}', "after now"),
        ('{"reason": "x", "until": "9999-12-31T23:59:59-14:00"}', "UTC"),
        ('["x"]', "body"),
        ("{", "JSON"),
        ("", "body"),
    ],
)
def test_a_bad_request_gets_a_clear_4xx(client, path, content, named):
    response = raw_pause(client, content)
    assert response.status_code == 422
    assert named in response.text
    assert not path.exists()


@pytest.mark.parametrize(
    "content",
    [
        '{"reason": "x", "minutes": ' + "9" * 5000 + "}",
        "[" * 100_000,
        b'{"reason": "\xff", "minutes": 5}',
    ],
    ids=["huge number", "deep nesting", "not utf-8"],
)
def test_a_body_that_cannot_be_parsed_is_a_4xx(client, path, content):
    assert 400 <= raw_pause(client, content).status_code < 500
    assert not path.exists()


# --- the record cannot be used ------------------------------------------------------


def test_a_pause_that_was_not_stored_never_answers_success(client, path, log_text):
    path.write_bytes(b"not a database " * 100)
    responses = [
        pause(client),
        client.delete(url("door.back"), headers=ALLOWED),
        client.get("/notifications", headers=ALLOWED),
    ]
    assert [r.status_code for r in responses] == [503, 503, 503]
    assert "was not saved" in responses[0].json()["detail"]
    assert "was not saved" in log_text()


# --- the event loop -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "route", "call"),
    [
        ("GET", "/notifications", "status"),
        ("PUT", url("door.back"), "pause"),
        ("DELETE", url("door.back"), "resume"),
    ],
)
def test_a_blocking_call_does_not_block_the_event_loop(
    policies, monkeypatch, method, route, call
):
    started, released = threading.Event(), threading.Event()
    freed = []
    real = getattr(policies, call)

    def slow(*args):
        started.set()
        # Only the event loop can set this, so it must still be running.
        freed.append(released.wait(5))
        return real(*args)

    monkeypatch.setattr(policies, call, slow)

    async def run():
        transport = httpx.ASGITransport(app=build_app(policies))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test", headers=ALLOWED
        ) as client:
            body = {"minutes": 5, "reason": "x"} if method == "PUT" else None
            request = asyncio.create_task(client.request(method, route, json=body))
            await asyncio.to_thread(started.wait, 5)
            released.set()
            return await request

    assert asyncio.run(run()).is_success
    assert freed == [True]


# --- secrets --------------------------------------------------------------------------


def test_a_secret_is_in_no_response_and_no_log_line(policies, path, log_text):
    client = TestClient(build_app(policies, lambda: SECRET))
    responses = [
        pause(client, SECRET, reason=SECRET),
        client.get("/notifications"),
        client.delete(url(SECRET)),
        pause(client, f"{FIELD_B}={CANARY}"),
        client.delete(url(f"{FIELD_B}={CANARY}")),
    ]
    assert [r.status_code for r in responses] == [200, 200, 204, 404, 404]
    path.write_bytes(b"not a database " * 100)
    responses += [pause(client, SECRET, reason=SECRET), client.delete(url(SECRET))]
    assert "[REDACTED]" in responses[0].text and "[REDACTED]" in log_text()
    for text in [r.text for r in responses] + [log_text()]:
        assert "FAKE" not in text


@pytest.mark.parametrize(
    "content",
    [
        f'{{"reason": "{SECRET}", "minutes": -1}}',
        f'{{"reason": "{SECRET}"}}',
        f'{{"reason": {{"{FIELD_A}": "{CANARY}"}}, "minutes": 5}}',
        f'{{"reason": "x", "minutes": "{SECRET}"}}',
        f'{{"reason": "x", "until": "{SECRET}"}}',
        f'{{"{FIELD_A}": "{CANARY}"}}',
        f'"{SECRET}"',
        f"{SECRET}",
    ],
)
def test_an_error_body_never_repeats_the_request(client, log_text, content):
    response = raw_pause(client, content)
    assert response.status_code == 422
    assert "FAKE" not in response.text + log_text()


def test_a_body_that_is_not_sent_as_json_is_not_repeated(client, log_text):
    response = raw_pause(client, SECRET, "text/plain")
    assert response.status_code == 422
    assert "FAKE" not in response.text + log_text()
