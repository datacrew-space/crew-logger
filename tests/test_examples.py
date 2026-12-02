"""The scripts in examples/ run, and show what the README says they show.

Each of the three focus examples (print, CSV, API) is run for real: the print
and API ones as a subprocess, the CSV and API ones also in-process so their
failure paths can be driven. The API example talks to a throwaway local server.
"""

import asyncio
import csv
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from crew_logger import LogEntity

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
# The API example imports the demo server that sits next to it.
sys.path.insert(0, str(EXAMPLES))

from demo_activity_server import DemoActivityServer  # noqa: E402

FAKE_KEY = "demo-key-not-real-123"  # pragma: allowlist secret
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def load_example(name):
    spec = importlib.util.spec_from_file_location(f"example_{name}", EXAMPLES / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_script(name, env=None):
    result = subprocess.run(
        [sys.executable, str(EXAMPLES / name)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return ANSI.sub("", result.stdout)


# --- print -> console ---------------------------------------------------------


def test_print_example_hides_the_key_only_through_the_logger():
    out = run_script("print_to_console.py")
    before, text_part, json_part = re.split(r"^--- .* ---$", out, flags=re.M)[1:]

    assert FAKE_KEY in before  # print() writes the secret out

    assert FAKE_KEY not in text_part
    assert "INFO" in text_part
    assert "payment failed" in text_part

    assert FAKE_KEY not in json_part
    records = [json.loads(line) for line in json_part.splitlines() if line.strip()]
    assert [r["level"] for r in records] == ["INFO", "INFO", "ERROR"]
    assert records[1]["extra"]["api_key"] == "[REDACTED]"
    assert records[1]["extra"]["order_id"] == "A-1001"


# --- CSV ----------------------------------------------------------------------


def read_rows(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


def test_csv_example_header_quoting_formulas_and_redaction(tmp_path):
    module = load_example("csv_handler.py")
    path = tmp_path / "app.csv"

    asyncio.run(module.main(str(path)))
    asyncio.run(module.main(str(path)))  # append; the header must not repeat

    rows = read_rows(path)
    assert rows[0] == module.COLUMNS
    assert rows.count(module.COLUMNS) == 1
    body = rows[1:]
    assert len(body) == 10  # 5 entries per run, two runs
    assert all(len(row) == len(module.COLUMNS) for row in body)

    messages = [row[module.COLUMNS.index("message")] for row in body[:5]]
    assert messages[1] == 'customer wrote: "call me, please"\nthanks'
    assert messages[2] == '\'=HYPERLINK("http://example.com","click")'
    assert messages[3] == "'-2 items left"
    # No cell in the file starts like a formula.
    assert not [c for row in body for c in row if c.startswith(("=", "+", "-", "@"))]

    # A number stays a number; the key never reaches the file.
    assert body[0][module.COLUMNS.index("duration_ms")] == "130"
    raw = path.read_bytes()
    assert FAKE_KEY.encode() not in raw
    assert b"[REDACTED]" in raw
    assert b"\r\r" not in raw  # newline="" was used, so no doubled carriage returns


def test_csv_safe_cell_leaves_numbers_and_plain_text_alone():
    module = load_example("csv_handler.py")
    assert module.safe_cell(-5) == -5
    assert module.safe_cell(None) is None
    assert module.safe_cell("plain") == "plain"
    for text in ("=1+1", "+1", "-1", "@SUM(A1)", "\tx", "\rx"):
        assert module.safe_cell(text) == "'" + text


def test_csv_example_survives_an_unwritable_path(tmp_path, capsys):
    module = load_example("csv_handler.py")
    # A directory cannot be opened as a file: the write fails, the app goes on.
    asyncio.run(module.main(str(tmp_path)))
    assert "cannot write" in capsys.readouterr().err


# --- API ----------------------------------------------------------------------


@pytest.fixture
def token(monkeypatch):
    value = "test-token-not-real-456"
    monkeypatch.setenv("ACTIVITY_LOG_TOKEN", value)
    return value


def test_api_example_batches_with_bearer_auth_and_redaction(token):
    module = load_example("api_handler.py")
    with DemoActivityServer(token) as server:
        asyncio.run(module.main(server.url))

    assert [len(r["entries"]) for r in server.requests] == [3, 3, 1]
    assert {r["status"] for r in server.requests} == {202}
    assert server.rejected == 0
    sent = json.dumps(server.accepted_entries)
    assert FAKE_KEY not in sent
    assert token not in sent  # the bearer token travels in the header only
    last = server.accepted_entries[-1]
    assert last["extra"]["api_key"] == "[REDACTED]"
    assert last["app_name"] == "shop"


def test_api_example_retries_a_failed_batch(token):
    module = load_example("api_handler.py")
    with DemoActivityServer(token, script=[503, 500]) as server:
        asyncio.run(module.main(server.url))

    assert [r["status"] for r in server.requests][:3] == [503, 500, 202]
    assert len(server.accepted_entries) == 7  # nothing lost


def test_api_example_drops_the_batch_after_the_last_attempt_without_raising(
    token, capsys
):
    module = load_example("api_handler.py")
    with DemoActivityServer(token, script=[500, 500, 500]) as server:
        asyncio.run(module.main(server.url))  # must not raise

    assert len(server.accepted_entries) == 4  # the first batch of 3 was dropped
    assert "gave up on 3 entries" in capsys.readouterr().err


@pytest.mark.usefixtures("token")
def test_api_example_treats_a_wrong_token_as_failure():
    module = load_example("api_handler.py")
    with DemoActivityServer("another-token") as server:
        asyncio.run(module.main(server.url))  # must not raise

    assert server.rejected == 3  # one try per batch; a 401 is never retried
    assert server.accepted_entries == []


def test_api_example_times_out_instead_of_hanging(token, capsys):
    module = load_example("api_handler.py")

    async def one_entry(url):
        logger = module.build_logger(url, token, timeout_seconds=1, attempts=1)
        await logger.info("slow endpoint")
        await logger.close()

    with DemoActivityServer(token, delay_seconds=2.5) as server:
        started = time.monotonic()
        asyncio.run(one_entry(server.url))  # must not raise
        elapsed = time.monotonic() - started

    assert elapsed < 2.3  # gave up at the 1 second timeout, not the 2.5 second answer
    assert "gave up on 1 entries" in capsys.readouterr().err


def test_api_example_needs_the_token_variable(monkeypatch):
    module = load_example("api_handler.py")
    monkeypatch.delenv("ACTIVITY_LOG_TOKEN", raising=False)
    with pytest.raises(KeyError):
        asyncio.run(module.main("http://127.0.0.1:9/api/v1/logs"))


def test_api_example_runs_as_a_script_against_its_demo_server(monkeypatch):
    monkeypatch.delenv("ACTIVITY_LOG_URL", raising=False)
    monkeypatch.delenv("ACTIVITY_LOG_TOKEN", raising=False)

    out = run_script("api_handler.py", env=dict(os.environ))
    assert "3 entries -> 503" in out
    assert "3 entries -> 202" in out
    assert "1 entries -> 202" in out


def test_csv_example_drops_no_field(tmp_path):
    module = load_example("csv_handler.py")
    path = tmp_path / "all.csv"

    async def run():
        logger = module.build_logger(str(path))
        try:
            raise ValueError("card declined")
        except ValueError:
            await logger.exception(
                "failed",
                action="charge",
                entity=LogEntity(type="order", id="o-1", name="Order 1"),
                metadata={"plan": "pro", "api_key": FAKE_KEY},
                order_id="A-1",
                session_id="s-9",
            )
        await logger.close()

    asyncio.run(run())

    rows = read_rows(path)
    row = dict(zip(rows[0], rows[1]))
    assert row["status"] == "info"
    error = json.loads(row["error"])
    assert error["type"] == "ValueError"
    assert error["message"] == "card declined"
    assert "Traceback" in error["stack"]
    assert row["trace_id"]
    extra = json.loads(row["extra"])
    assert extra["entity"]["id"] == "o-1"
    assert extra["metadata"]["plan"] == "pro"
    assert extra["metadata"]["api_key"] == "[REDACTED]"
    assert extra["extra"]["order_id"] == "A-1"
    assert extra["session_id"] == "s-9"
    assert FAKE_KEY not in path.read_text(encoding="utf-8")


def test_csv_safe_cell_defuses_formulas_after_whitespace():
    module = load_example("csv_handler.py")
    for text in (" =1+1", "\n=1+1", "  \t+1", "\r\n-1", " @SUM(A1)"):
        assert module.safe_cell(text) == "'" + text
    assert module.safe_cell("a =1") == "a =1"
    assert module.safe_cell("   ") == "   "
    assert module.safe_cell(-5) == -5
    assert module.safe_cell(1.5) == 1.5


def test_api_example_never_retries_other_4xx(token):
    module = load_example("api_handler.py")
    with DemoActivityServer(token, script=[400, 404, 422]) as server:
        asyncio.run(module.main(server.url))

    assert [r["status"] for r in server.requests] == [400, 404, 422]  # one try each


def test_api_example_retries_429_and_5xx(token):
    module = load_example("api_handler.py")
    with DemoActivityServer(token, script=[429, 502]) as server:
        asyncio.run(module.main(server.url))

    assert [r["status"] for r in server.requests][:3] == [429, 502, 202]
    assert len(server.accepted_entries) == 7


def test_api_example_backoff_is_exponential_and_only_between_attempts(token):
    module = load_example("api_handler.py")
    waits = []

    async def record(seconds):
        waits.append(seconds)

    async def one_entry(url):
        logger = module.build_logger(url, token, attempts=3)
        logger.handlers[0].sleep = record
        logger.handlers[0].backoff_seconds = 0.5
        await logger.info("one")
        await logger.close()

    with DemoActivityServer(token, script=[503, 503, 503]) as server:
        asyncio.run(one_entry(server.url))

    assert len(server.requests) == 3
    assert waits == [0.5, 1.0]  # none after the last attempt


def test_api_example_retry_after_a_timeout_is_stored_once(token):
    module = load_example("api_handler.py")

    async def one_entry(url):
        logger = module.build_logger(url, token, timeout_seconds=1, attempts=2)
        await logger.info("slow first answer")
        await logger.close()

    # The first answer is slower than the client timeout, so the client retries.
    with DemoActivityServer(token, delays=[1.6]) as server:
        asyncio.run(one_entry(server.url))

    assert len(server.requests) == 2
    assert len({r["key"] for r in server.requests}) == 1  # same key on the retry
    assert server.requests[0]["key"]
    assert len(server.accepted_entries) == 1  # the server stored it once


def test_api_example_duplicates_when_the_server_ignores_the_key(token):
    module = load_example("api_handler.py")

    async def one_entry(url):
        logger = module.build_logger(url, token, timeout_seconds=1, attempts=2)
        await logger.info("slow first answer")
        await logger.close()

    with DemoActivityServer(token, delays=[1.6], honour_idempotency=False) as server:
        asyncio.run(one_entry(server.url))

    assert len(server.accepted_entries) == 2  # why the README warns about this


def test_api_example_uses_a_new_key_for_each_batch(token):
    module = load_example("api_handler.py")
    with DemoActivityServer(token) as server:
        asyncio.run(module.main(server.url))

    keys = [r["key"] for r in server.requests]
    assert len(keys) == 3
    assert len(set(keys)) == 3
