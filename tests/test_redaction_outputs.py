"""Every place crew-logger writes a record hides values stored under credential-like names.

One test per output path, each with a hide case (a canary under a sensitive name must not
appear) and a keep case (ordinary fields, including LLM usage counts, survive).
"""

import asyncio
import json
import sys
import types
from dataclasses import dataclass
from typing import Any, Dict, List

import pytest

from crew_logger import CrewLogger, redaction
from crew_logger.client.enums import LogLevel
from crew_logger.client.models import HTTPDetails, LogEntity, LogEntry
from crew_logger.configs.console import ConsoleLogConfig
from crew_logger.configs.multi_handler import HandlerConfig, MultiHandlerLogConfig
from crew_logger.decorators import LogDecoratorConfig, _sanitize_params, log_call
from crew_logger.events import EventSubject, NotificationLog
from crew_logger.handlers.base import LogHandler
from crew_logger.llm import LLMCall

CANARY = "canary-value-9f3a"
R = redaction.REDACTED


def _entry(**kwargs: Any) -> LogEntry:
    return LogEntry.create(level=LogLevel.INFO, message="m", app_name="t", **kwargs)


def _http_entry() -> LogEntry:
    return _entry(
        http_details=HTTPDetails(
            method="POST",
            url=f"https://user:{CANARY}@api.example.com/v1/x?api_key={CANARY}&limit=5",
            status_code=200,
            headers={
                "authorization": f"Bearer {CANARY}",
                "x-auth-token": CANARY,
                "openai-api-key": CANARY,
                "accept": "application/json",
                "x-domo-customer": "acme",
            },
            params={"api_key": CANARY, "limit": 5},
            request_body=json.dumps({"password": CANARY, "name": "n"}),
            response_body={"data": {"access_token": CANARY}, "total_tokens": 9},
        )
    )


# --- to_dict / to_json -------------------------------------------------------


def test_context_kwargs_are_redacted_in_extra() -> None:
    d = _entry(api_key=CANARY, total_tokens=12, document_uid="d1").to_dict()
    assert d["extra"] == {"api_key": R, "total_tokens": 12, "document_uid": "d1"}


def test_explicit_extra_nested_values_are_redacted() -> None:
    d = _entry(
        extra={"cfg": {"client_secret": CANARY, "retries": 3}, "n": [{"token": CANARY}]}
    ).to_dict()
    assert d["extra"] == {
        "cfg": {"client_secret": R, "retries": 3},
        "n": [{"token": R}],
    }


def test_metadata_is_redacted_and_llm_usage_is_kept() -> None:
    meta = {
        "llm": {
            "prompt_tokens": 3,
            "completion_tokens": 4,
            "total_tokens": 7,
            "max_tokens": 9,
        },
        "oauth_info": {"refresh_token": CANARY},
    }
    d = _entry(metadata=meta).to_dict()
    assert d["metadata"]["llm"] == meta["llm"]
    assert d["metadata"]["oauth_info"] == {"refresh_token": R}
    assert meta["oauth_info"]["refresh_token"] == CANARY  # caller's object untouched


def test_entity_and_error_payloads_are_redacted() -> None:
    d = _entry(
        entity=LogEntity(
            type="t", id="1", additional_info={"password": CANARY, "k": 1}
        ),
        error={"type": "E", "api_key": CANARY, "message": "boom"},
    ).to_dict()
    assert d["entity"]["additional_info"] == {"password": R, "k": 1}
    assert d["error"] == {"type": "E", "api_key": R, "message": "boom"}


def test_dataclass_values_in_extra_are_redacted() -> None:
    @dataclass
    class Client:
        name: str
        api_key: str

    d = _entry(extra={"client": Client("c", CANARY)}).to_dict()
    assert d["extra"]["client"] == {"name": "c", "api_key": R}


def test_to_json_is_redacted() -> None:
    text = _http_entry().to_json()
    assert CANARY not in text
    assert "total_tokens" in text


def test_http_details_every_field_is_redacted() -> None:
    hd = _http_entry().to_dict()["http_details"]
    assert CANARY not in json.dumps(hd)
    assert hd["url"] == f"https://{R}@api.example.com/v1/x?api_key={R}&limit=5"
    assert hd["params"] == {"api_key": R, "limit": 5}
    assert "authorization" not in hd["headers"]
    assert hd["headers"]["x-auth-token"] == R
    assert hd["headers"]["openai-api-key"] == R
    assert hd["headers"]["accept"] == "application/json"
    assert hd["headers"]["x-domo-customer"] == "acme"
    assert json.loads(hd["request_body"]) == {"password": R, "name": "n"}
    assert hd["response_body"] == {"data": {"access_token": R}, "total_tokens": 9}


def test_json_body_is_redacted_before_truncation() -> None:
    body = json.dumps({"filler": "x" * 7990, "api_key": CANARY})
    hd = LogEntry(
        timestamp="t",
        level=LogLevel.INFO,
        message="m",
        http_details=HTTPDetails(method="POST", url="https://e.com", request_body=body),
    ).to_dict()["http_details"]
    assert CANARY not in json.dumps(hd)
    assert CANARY[:6] not in json.dumps(hd)


def test_truncated_json_response_body_is_still_redacted() -> None:
    body = '{"a": 1, "token": "' + CANARY
    hd = LogEntry(
        timestamp="t",
        level=LogLevel.INFO,
        message="m",
        http_details=HTTPDetails(method="GET", url="https://e.com", response_body=body),
    ).to_dict()["http_details"]
    assert CANARY not in json.dumps(hd)


def test_to_dict_does_not_mutate_the_entry() -> None:
    entry = _http_entry()
    entry.extra["api_key"] = CANARY
    entry.to_dict()
    assert entry.extra["api_key"] == CANARY
    assert entry.http_details is not None
    assert entry.http_details.params == {"api_key": CANARY, "limit": 5}
    assert entry.http_details.headers["authorization"] == f"Bearer {CANARY}"


def test_a_redaction_failure_keeps_the_event(monkeypatch) -> None:  # noqa: ARG001
    class Boom(dict):  # type: ignore[type-arg]
        def items(self):
            raise RuntimeError("boom")

    d = _entry(extra=Boom(a=1)).to_dict()
    assert d["extra"] == R
    assert d["message"] == "m"


# --- repr ---------------------------------------------------------------------


def test_http_details_repr_is_redacted() -> None:
    hd = _http_entry().http_details
    assert hd is not None
    text = repr(hd) + str(hd)
    assert CANARY not in text
    assert "api.example.com" in text
    assert "accept" in text


def test_log_entry_and_entity_repr_are_redacted() -> None:
    entry = _entry(
        api_key=CANARY,
        metadata={"password": CANARY},
        entity=LogEntity("t", additional_info={"token": CANARY}),
    )
    assert CANARY not in repr(entry)
    assert CANARY not in repr(entry.entity)
    assert "LogEntry(" in repr(entry)


# --- handlers -------------------------------------------------------------------


def _logger(**cfg: Any) -> CrewLogger:
    return CrewLogger(ConsoleLogConfig(level=LogLevel.DEBUG, **cfg), "t")


@pytest.mark.parametrize("pretty", [False, True])
def test_console_json_output_is_redacted(capsys, pretty) -> None:
    async def go() -> None:
        lg = _logger(format="json", pretty_print=pretty)
        await lg.info(
            "hello",
            api_key=CANARY,
            total_tokens=5,
            http_details=_http_entry().http_details,
        )
        await lg.close()

    asyncio.run(go())
    out = capsys.readouterr().out
    assert CANARY not in out
    assert "total_tokens" in out


def test_console_text_output_has_no_context_values(capsys) -> None:
    async def go() -> None:
        lg = _logger(format="text")
        await lg.info(
            "hello", api_key=CANARY, error={"api_key": CANARY, "message": "bad"}
        )
        await lg.close()

    asyncio.run(go())
    out = capsys.readouterr().out
    assert CANARY not in out
    assert "hello" in out


def test_file_handler_json_output_is_redacted(tmp_path) -> None:
    path = tmp_path / "o.log"

    async def go() -> None:
        lg = CrewLogger(
            ConsoleLogConfig(
                level=LogLevel.DEBUG,
                output_mode="file",
                destination=str(path),
                format="json",
            ),
            "t",
        )
        await lg.info(
            "hello",
            api_key=CANARY,
            metadata={"secret": CANARY, "ok": 1},
            extra={"x": {"password": CANARY}},
        )
        await lg.close()

    asyncio.run(go())
    text = path.read_text()
    assert CANARY not in text
    rec = json.loads(text.splitlines()[0])
    assert rec["extra"]["x"] == {"password": R}
    assert rec["metadata"] == {"secret": R, "ok": 1}


def test_file_handler_text_output_has_no_context_values(tmp_path) -> None:
    path = tmp_path / "o.txt"

    async def go() -> None:
        lg = CrewLogger(
            ConsoleLogConfig(
                level=LogLevel.DEBUG,
                output_mode="file",
                destination=str(path),
                format="text",
            ),
            "t",
        )
        await lg.info("hello", api_key=CANARY)
        await lg.close()

    asyncio.run(go())
    assert CANARY not in path.read_text()


def test_http_ingest_handler_payload_is_redacted(monkeypatch) -> None:
    from crew_logger.handlers import http as http_mod

    sent: List[bytes] = []

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):  # noqa: ARG001
        sent.append(req.data)
        return Resp()

    monkeypatch.setattr(http_mod, "urlopen", fake_urlopen)
    handler = http_mod.HttpLogHandler(
        http_mod.HttpLogConfig(
            endpoint_url="https://l.example.com",
            api_key="cfg-key",  # pragma: allowlist secret
        )
    )
    entry = _http_entry()
    entry.extra["api_key"] = CANARY
    assert handler._post_sync([entry]) is True
    assert CANARY.encode() not in sent[0]
    assert b"x-domo-customer" in sent[0]


def test_datadog_payload_is_redacted(monkeypatch) -> None:
    import requests

    from crew_logger.configs.cloud import DatadogLogConfig
    from crew_logger.handlers.cloud.datadog import DatadogHandler

    posted: List[Any] = []

    def fake_post(url, json=None, headers=None, timeout=None):  # noqa: ARG001
        posted.append(json)
        return types.SimpleNamespace(status_code=202)

    monkeypatch.setattr(requests, "post", fake_post)
    handler = DatadogHandler(DatadogLogConfig(api_key="dd-key"))
    entry = _http_entry()
    entry.extra["api_key"] = CANARY
    entry.extra["total_tokens"] = 4
    entry.entity = LogEntity("t", additional_info={"password": CANARY})
    entry.error = {"type": "E", "token": CANARY}
    assert asyncio.run(handler._send_to_cloud([entry])) is True
    text = json.dumps(posted)
    assert CANARY not in text
    rec = posted[0][0]
    assert rec["extra"]["total_tokens"] == 4
    assert rec["http_details"]["method"] == "POST"
    assert rec["http_details"]["params"] == {"api_key": R, "limit": 5}


def test_datadog_safe_serialize_hides_object_attributes() -> None:
    from crew_logger.configs.cloud import DatadogLogConfig
    from crew_logger.handlers.cloud.datadog import DatadogHandler

    class Client:
        def __init__(self) -> None:
            self.api_key = CANARY
            self.region = "eu"

    handler = DatadogHandler(DatadogLogConfig(api_key="dd-key"))
    out = handler._safe_serialize({"client": Client()})
    assert CANARY not in json.dumps(out)
    assert out["client"]["region"] == "eu"


def test_langsmith_payload_is_redacted(monkeypatch) -> None:
    from crew_logger.configs.cloud import LangSmithLogConfig
    from crew_logger.handlers.cloud.langsmith import LangSmithHandler

    events: List[Dict[str, Any]] = []

    class DummyClient:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def create_run(self, **payload: Any) -> None:
            events.append(payload)

    monkeypatch.setitem(
        sys.modules, "langsmith", types.SimpleNamespace(Client=DummyClient)
    )
    handler = LangSmithHandler(LangSmithLogConfig(api_key="ls-key"))
    entry = _http_entry()
    entry.extra["api_key"] = CANARY
    entry.metadata["token"] = CANARY
    asyncio.run(handler.write([entry]))
    assert CANARY not in json.dumps(events, default=str)
    assert events[0]["outputs"]["extra"]["api_key"] == R


# --- decorator ----------------------------------------------------------------------


def test_sanitize_params_uses_the_shared_matcher() -> None:
    out = _sanitize_params(
        {
            "openaiApiKey": CANARY,
            "x-auth-token": CANARY,
            "total_tokens": 5,
            "name": "n",
            "auth": object(),
        },
        [],
    )
    assert out["openaiApiKey"] == R
    assert out["x-auth-token"] == R
    assert out["total_tokens"] == "5"
    assert out["name"] == "n"
    assert out["auth"] == R


def test_custom_sensitive_params_add_to_the_defaults() -> None:
    out = _sanitize_params(
        {"card_number": "4111", "password": CANARY, "ok": "1"}, ["Card-Number"]
    )
    assert out == {"card_number": R, "password": R, "ok": "1"}


def test_config_custom_sensitive_params_extend_not_replace() -> None:
    cfg = LogDecoratorConfig(sensitive_params=["card_number"])
    assert "card_number" in cfg.sensitive_params
    assert "password" in cfg.sensitive_params
    assert "api_key" in cfg.sensitive_params


def test_sanitize_params_hides_secrets_in_url_values() -> None:
    out = _sanitize_params({"endpoint": f"https://e.com/x?token={CANARY}"}, [])
    assert CANARY not in out["endpoint"]


class _Capture:
    def __init__(self) -> None:
        self.entries: List[LogEntry] = []
        self.config = types.SimpleNamespace(
            correlation_enabled=False, include_traceback=False
        )

    async def write(self, entry: LogEntry) -> None:
        self.entries.append(entry)


def test_log_call_end_to_end_with_custom_sensitive_params(tmp_path) -> None:
    path = tmp_path / "d.log"
    lg = CrewLogger(
        ConsoleLogConfig(
            level=LogLevel.DEBUG,
            output_mode="file",
            destination=str(path),
            format="json",
        ),
        "t",
    )

    @log_call(logger=lg, include_params=True, sensitive_params=["card_number"])
    def pay(card_number: str = "", api_key: str = "", amount: int = 0) -> None:  # noqa: ARG001
        return None

    pay(card_number="4111-canary", api_key=CANARY, amount=5)
    asyncio.run(lg.close())
    text = path.read_text()
    assert CANARY not in text
    assert "4111-canary" not in text
    assert json.loads(text.splitlines()[0])["extra"]["parameters"]["amount"] == "5"


def test_default_result_processor_redacts_json_before_truncating() -> None:
    from crew_logger.client.extractors import DefaultResultProcessor

    class Result:
        status = 200
        response = json.dumps({"api_key": CANARY, "filler": "x" * 600})

    hd = HTTPDetails(method="GET", url="https://e.com")
    DefaultResultProcessor().process(Result(), hd)
    assert hd.response_body is not None
    assert CANARY not in hd.response_body


# --- llm modules ---------------------------------------------------------------------


def test_llm_call_record_keeps_usage_counts() -> None:
    sent: List[Dict[str, Any]] = []

    class Lg:
        async def log(self, level, message, **context):  # noqa: ARG002
            sent.append(context)

    call = LLMCall(
        Lg(), source="gw", request={"model": "m", "max_tokens": 50, "messages": []}
    )
    call.observe(
        {"usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}}
    )
    asyncio.run(call.finish())
    entry = LogEntry.create(level=LogLevel.INFO, message="llm", **sent[0])
    llm = entry.to_dict()["metadata"]["llm"]
    assert llm["prompt_tokens"] == 3
    assert llm["completion_tokens"] == 4
    assert llm["total_tokens"] == 7
    assert llm["max_tokens"] == 50


def test_datadog_to_dict_objects_are_redacted() -> None:
    from crew_logger.configs.cloud import DatadogLogConfig
    from crew_logger.handlers.cloud.datadog import DatadogHandler

    class Wrapper:
        def to_dict(self) -> Dict[str, Any]:
            return {"api_key": CANARY, "region": "eu"}

    handler = DatadogHandler(DatadogLogConfig(api_key="dd-key"))
    out = handler._safe_serialize({"client": Wrapper()})
    assert CANARY not in json.dumps(out)
    assert out["client"]["region"] == "eu"


def test_datadog_keeps_the_event_when_http_details_fail_closed(monkeypatch) -> None:
    import requests

    from crew_logger.configs.cloud import DatadogLogConfig
    from crew_logger.handlers.cloud.datadog import DatadogHandler

    posted: List[Any] = []

    def fake_post(url, json=None, headers=None, timeout=None):  # noqa: ARG001
        posted.append(json)
        return types.SimpleNamespace(status_code=202)

    class BadKey:
        def __str__(self) -> str:
            raise ValueError("boom")

    monkeypatch.setattr(requests, "post", fake_post)
    handler = DatadogHandler(DatadogLogConfig(api_key="dd-key"))
    entry = _http_entry()
    entry.http_details.headers = {BadKey(): "a"}
    assert asyncio.run(handler._send_to_cloud([entry])) is True
    assert posted and posted[0][0]["http_details"]["method"] == "POST"


# --- emitted events ---------------------------------------------------------


@pytest.mark.parametrize("fmt", ["json", "text"])
@pytest.mark.parametrize("cloud_accepts", [True, False])
def test_event_secrets_reach_no_output(
    fmt: str,
    cloud_accepts: bool,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A fake ``api_key`` in an Event's attributes, message and status."""
    sent: List[str] = []

    class Cloud(LogHandler):
        async def write(self, entries: List[LogEntry]) -> bool:
            sent.extend(e.to_json() + repr(e) for e in entries)
            return True

        async def flush(self) -> bool:
            return True

    path = tmp_path / "out.log"
    config = MultiHandlerLogConfig(
        handlers=[
            HandlerConfig(type="console", config=ConsoleLogConfig(format=fmt)),
            HandlerConfig(
                type="file",
                config=ConsoleLogConfig(
                    output_mode="file", destination=str(path), format=fmt
                ),
            ),
        ]
    )
    logger = CrewLogger(config, "t")
    logger.handlers.append(Cloud(ConsoleLogConfig(accept_events=cloud_accepts)))
    emitted = logger.emit_sync(
        NotificationLog(
            type="a.b",
            subject=EventSubject(kind="k", id="1"),
            level=LogLevel.INFO,
            message=f"https://example.com/?api_key={CANARY}",
            status=f"api_key={CANARY}",
            tier="progress",
            attributes={"api_key": CANARY, "nested": {"password": CANARY}},
        )
    )

    out = capsys.readouterr().out
    written = path.read_text(encoding="utf-8")
    for output in (out, written, *sent, repr(emitted), json.dumps(emitted.to_dict())):
        assert CANARY not in output
    assert out and written and sent
