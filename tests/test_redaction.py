"""Name-based redaction: the matcher and the recursive walker in ``crew_logger.redaction``."""

import dataclasses
import json
from collections import OrderedDict
from pathlib import Path
from typing import Any, ClassVar, Dict

import pytest

from crew_logger import redaction
from crew_logger.redaction import (
    REDACTED,
    Redactor,
    is_sensitive_name,
    redact,
    redact_body,
    redact_url,
    register_sensitive_names,
)

CANARY = "canary-value-9f3a"

HIDDEN_NAMES = [
    "api_keys",
    "apiKeys",
    "API-KEYS",
    "private_keys",
    "signing_keys",
    "client_key",
    "app_key",
    "consumer_key",
    "subscription_key",
    "ocp-apim-subscription-key",
    "ssh_key",
    "auth",
    "Auth",
    "auth_header",
    "token_value",
    "creds",
    "cred",
    "passwords",
    "connection_strings",
    "webhook_urls",
    "dsns",
    "api_key",
    "API_KEY",
    "apiKey",
    "ApiKey",
    "api-key",
    "api key",
    "apikey",
    "x-api-key",
    "X-API-Key",
    "x_api_key",
    "openai_api_key",
    "OPENAI_API_KEY",
    "openaiApiKey",
    "OpenAIAPIKey",
    "token",
    "Token",
    "access_token",
    "accessToken",
    "refresh_token",
    "id_token",
    "auth_token",
    "x-auth-token",
    "bearer_token",
    "session_token",
    "sessionToken",
    "accesstoken",
    "access_tokens",
    "secret",
    "SECRET",
    "client_secret",
    "clientSecret",
    "app_secret_key",
    "password",
    "Password",
    "PASSWORD",
    "user_password",
    "passwd",
    "pwd",
    "passphrase",
    "db-password",
    "authorization",
    "Authorization",
    "proxy-authorization",
    "Proxy-Authorization",
    "proxyAuthorization",
    "cookie",
    "Cookie",
    "set-cookie",
    "Set-Cookie",
    "private_key",
    "privateKey",
    "PRIVATE-KEY",
    "credential",
    "credentials",
    "aws_credentials",
    "connection_string",
    "connectionString",
    "CONNECTION_STRING",
    "dsn",
    "SENTRY_DSN",
    "webhook_url",
    "webhookUrl",
    "slack-webhook-url",
    "signing_key",
    "signingKey",
    "api_key_2",
    "token2",
]

KEPT_NAMES = [
    "author",
    "authors",
    "key",
    "keys",
    "primary_key",
    "sort_key",
    "total_tokens",
    "prompt_tokens",
    "completion_tokens",
    "max_tokens",
    "token_count",
    "tokenizer",
    "keyboard",
    "session_id",
    "pass",
    "sig",
    "signature",
    "total_tokens",
    "prompt_tokens",
    "completion_tokens",
    "max_tokens",
    "max_completion_tokens",
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "token_count",
    "token_type",
    "token_expires_at",
    "tokenizer",
    "tokenizer_name",
    "key",
    "primary_key",
    "sort_key",
    "partition_key",
    "public_key",
    "cache_key",
    "idempotency_key",
    "keyboard",
    "session_id",
    "sessionId",
    "author",
    "authors",
    "authored_by",
    "user_id",
    "request_id",
    "model",
    "message_count",
    "status_code",
    "url",
    "headers",
    "params",
    "extra",
    "document_uid",
    "chunk_index",
    "monkey",
    "turkey",
]


@pytest.mark.parametrize("name", HIDDEN_NAMES)
def test_sensitive_names_are_hidden(name: str) -> None:
    assert is_sensitive_name(name), name


@pytest.mark.parametrize("name", KEPT_NAMES)
def test_ordinary_names_are_kept(name: str) -> None:
    assert not is_sensitive_name(name), name


def test_non_string_keys_do_not_raise() -> None:
    assert not is_sensitive_name(42)
    assert not is_sensitive_name(("a", "b"))
    assert not is_sensitive_name(None)
    assert is_sensitive_name(b"api_key")


def test_redact_hides_by_name_and_keeps_the_rest() -> None:
    out = redact({"api_key": CANARY, "total_tokens": 7, "note": "hello"})
    assert out == {"api_key": REDACTED, "total_tokens": 7, "note": "hello"}


def test_redact_recurses_through_dict_list_tuple_and_set() -> None:
    value = {
        "outer": {"password": CANARY, "ok": 1},
        "items": [{"token": CANARY}, ({"secret": CANARY},)],
        "tags": {"a"},
    }
    out = redact(value)
    assert CANARY not in json.dumps(out, default=str)
    assert out["outer"] == {"password": REDACTED, "ok": 1}
    assert out["items"][0] == {"token": REDACTED}
    assert out["items"][1][0] == {"secret": REDACTED}
    assert out["tags"] == ["a"]


def test_redact_hides_a_whole_sensitive_subtree() -> None:
    out = redact({"credentials": {"user": "u", "pass": CANARY}})
    assert out == {"credentials": REDACTED}


def test_redact_handles_ordered_mappings() -> None:
    out = redact(OrderedDict([("api_key", CANARY), ("n", 1)]))
    assert out == {"api_key": REDACTED, "n": 1}


def test_redact_walks_name_value_pair_lists() -> None:
    out = redact([("api_key", CANARY), ("limit", "5")])
    assert out == [["api_key", REDACTED], ["limit", "5"]]


@dataclasses.dataclass
class _Creds:
    name: str
    api_key: str
    nested: Dict[str, Any]


def test_redact_walks_dataclasses() -> None:
    out = redact(_Creds("n", CANARY, {"token": CANARY, "x": 1}))
    assert out == {
        "name": "n",
        "api_key": REDACTED,
        "nested": {"token": REDACTED, "x": 1},
    }


def test_redact_walks_pydantic_models() -> None:
    pydantic = pytest.importorskip("pydantic")

    class Model(pydantic.BaseModel):
        name: str
        client_secret: str
        inner: Dict[str, Any]

    out = redact(Model(name="n", client_secret=CANARY, inner={"password": CANARY}))
    assert out == {
        "name": "n",
        "client_secret": REDACTED,
        "inner": {"password": REDACTED},
    }


def test_redact_does_not_mutate_the_callers_objects() -> None:
    value = {
        "api_key": CANARY,
        "nested": {"token": CANARY},
        "items": [{"secret": CANARY}],
    }
    snapshot = json.dumps(value, sort_keys=True)
    out = redact(value)
    assert json.dumps(value, sort_keys=True) == snapshot
    assert out is not value
    assert out["nested"] is not value["nested"]
    assert out["items"] is not value["items"]


def test_redact_survives_cycles() -> None:
    a: Dict[str, Any] = {"name": "a", "password": CANARY}
    a["self"] = a
    b = [a]
    a["list"] = b
    out = redact(a)
    assert out["password"] == REDACTED
    assert out["self"] == redaction.CIRCULAR
    assert CANARY not in json.dumps(out, default=str)


def test_repeated_non_cyclic_references_are_kept() -> None:
    shared = {"v": 1}
    out = redact({"a": shared, "b": shared})
    assert out == {"a": {"v": 1}, "b": {"v": 1}}


def test_redact_bounds_depth_and_drops_what_is_too_deep() -> None:
    value: Dict[str, Any] = {"password": CANARY}
    for _ in range(redaction.MAX_DEPTH + 5):
        value = {"n": value}
    out = redact(value)
    assert CANARY not in json.dumps(out, default=str)
    assert REDACTED in json.dumps(out)


def test_a_failing_value_is_dropped_and_the_rest_kept() -> None:
    class Boom(dict):  # type: ignore[type-arg]
        def items(self):
            raise RuntimeError("boom")

    out = redact({"ok": 1, "bad": Boom(a=1)})
    assert out == {"ok": 1, "bad": REDACTED}


def test_top_level_failure_returns_the_placeholder() -> None:
    class Boom(dict):  # type: ignore[type-arg]
        def items(self):
            raise ValueError("boom")

    assert redact(Boom(a=1)) == REDACTED


def test_failing_model_dump_is_dropped() -> None:
    class Model:
        __fields__: ClassVar[Dict[str, Any]] = {}

        def model_dump(self):
            raise TypeError("nope")

    assert redact({"m": Model()}) == {"m": REDACTED}


def test_register_sensitive_names_adds_to_the_defaults(monkeypatch) -> None:
    monkeypatch.setattr(redaction._default, "_extra", frozenset())
    assert not is_sensitive_name("card_number")
    register_sensitive_names("Card-Number", "cvv")
    assert is_sensitive_name("card_number")
    assert is_sensitive_name("cardNumber")
    assert is_sensitive_name("CVV")
    assert is_sensitive_name("api_key")
    assert redact({"cvv": "123", "n": 1}) == {"cvv": REDACTED, "n": 1}


def test_per_call_extra_names_add_to_the_defaults() -> None:
    assert redact(
        {"card_number": "4", "api_key": "k"}, extra_names=["card number"]
    ) == {
        "card_number": REDACTED,
        "api_key": REDACTED,
    }


def test_there_is_no_way_to_turn_redaction_off() -> None:
    public = {n for n in dir(redaction) if not n.startswith("_")}
    assert not {n for n in public if "disable" in n.lower() or "off" in n.lower()}
    # An empty extra list changes nothing.
    assert redact({"api_key": CANARY}, extra_names=[]) == {"api_key": REDACTED}


# --- URLs ------------------------------------------------------------------


def test_redact_url_hides_sensitive_query_params_only() -> None:
    url = f"https://example.com/v1/items?api_key={CANARY}&limit=5&access_token={CANARY}"
    out = redact_url(url)
    assert CANARY not in out
    assert out.startswith("https://example.com/v1/items?")
    assert "limit=5" in out
    assert f"api_key={REDACTED}" in out
    assert f"access_token={REDACTED}" in out


def test_redact_url_hides_userinfo() -> None:
    out = redact_url(
        f"postgres://admin:{CANARY}@db.example.com:5432/app?sslmode=require"
    )
    assert CANARY not in out
    assert "admin" not in out
    assert "@db.example.com:5432/app" in out
    assert "sslmode=require" in out


def test_redact_url_hides_fragment_secrets() -> None:
    out = redact_url(f"https://app.example.com/cb#access_token={CANARY}&state=xyz")
    assert CANARY not in out
    assert "state=xyz" in out


def test_redact_url_matches_encoded_and_cased_names() -> None:
    out = redact_url(f"https://e.com/p?API%5FKEY={CANARY}&Client-Secret={CANARY}&n=1")
    assert CANARY not in out
    assert "n=1" in out


def test_redact_url_leaves_clean_urls_byte_identical() -> None:
    for url in (
        "https://example.com/a/b?x=1&y=2#frag",
        "https://example.com",
        "http://localhost:8000/path?",
        "/relative/path?total_tokens=5",
    ):
        assert redact_url(url) == url


def test_redact_url_fails_closed_on_garbage() -> None:
    assert redact_url("http://[bad-ipv6/path?api_key=" + CANARY) == REDACTED


def test_url_strings_inside_values_are_redacted() -> None:
    out = redact({"callback": f"https://e.com/cb?token={CANARY}"})
    assert CANARY not in json.dumps(out)


# --- bodies ----------------------------------------------------------------


def test_redact_body_parses_and_redacts_json_strings() -> None:
    body = json.dumps({"user": "u", "password": CANARY, "nested": {"api_key": CANARY}})
    out = redact_body(body)
    assert isinstance(out, str)
    assert CANARY not in out
    parsed = json.loads(out)
    assert parsed == {
        "user": "u",
        "password": REDACTED,
        "nested": {"api_key": REDACTED},
    }


def test_redact_body_keeps_clean_json_text_byte_identical() -> None:
    body = '{"a":  1,  "b": [1, 2]}'
    assert redact_body(body) == body


def test_redact_body_handles_json_arrays() -> None:
    out = redact_body(json.dumps([{"token": CANARY}, {"n": 1}]))
    assert CANARY not in out


def test_redact_body_redacts_a_truncated_json_text() -> None:
    truncated = '{"model": "m", "api_key": "' + CANARY[:8]
    out = redact_body(truncated)
    assert CANARY[:8] not in out
    assert '"model": "m"' in out


def test_redact_body_redacts_form_encoded_text() -> None:
    out = redact_body(f"grant_type=refresh_token&refresh_token={CANARY}&scope=read")
    assert CANARY not in out
    assert "grant_type=refresh_token" in out
    assert "scope=read" in out


def test_redact_body_passes_plain_text_through() -> None:
    assert redact_body("hello world") == "hello world"
    assert redact_body(None) is None
    assert redact_body(12) == 12


def test_redact_body_redacts_structured_bodies_and_bytes() -> None:
    assert redact_body({"secret": CANARY, "a": 1}) == {"secret": REDACTED, "a": 1}
    out = redact_body(json.dumps({"password": CANARY}).encode())
    assert CANARY.encode() not in (out if isinstance(out, bytes) else out.encode())
    raw = b"\xff\xfe not json"
    assert redact_body(raw) == raw


def test_json_strings_inside_values_are_parsed_and_redacted() -> None:
    out = redact({"payload": json.dumps({"api_key": CANARY, "n": 1})})
    assert CANARY not in json.dumps(out)
    assert json.loads(out["payload"])["n"] == 1


# --- the module stands alone --------------------------------------------------


def test_the_caller_chooses_the_replacement_text() -> None:
    r = Redactor("<hidden>")
    out = r.redact(
        {"api_key": CANARY, "url": f"https://u:p@h.example/x?token={CANARY}"}
    )
    assert out["api_key"] == "<hidden>"
    assert CANARY not in json.dumps(out)
    assert "<hidden>" in out["url"]
    assert r.redact_body('{"password": "x"}') == '{"password": "<hidden>"}'
    assert r.redact_url("http://[bad") == "<hidden>"
    assert REDACTED not in json.dumps(out)


def test_redactor_instances_keep_their_own_extra_names() -> None:
    a = Redactor("X", extra_names=["card_number"])
    b = Redactor("X")
    assert a.redact({"cardNumber": "4"}) == {"cardNumber": "X"}
    assert b.redact({"cardNumber": "4"}) == {"cardNumber": "4"}


def test_the_module_is_standard_library_only() -> None:
    import ast
    import sys

    tree = ast.parse(Path(redaction.__file__).read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative import"
            roots.add((node.module or "").split(".")[0])
    stdlib = getattr(sys, "stdlib_module_names", None)
    assert "crew_logger" not in roots
    if stdlib is not None:
        assert roots <= set(stdlib), roots - set(stdlib)


# --- walker gaps found in review ---------------------------------------------------------


def test_namedtuple_field_names_are_used() -> None:
    import collections

    nt = collections.namedtuple("NT", "api_key region")
    out = redact(nt(CANARY, "eu"))
    assert CANARY not in json.dumps(out)
    assert "eu" in json.dumps(out)


def test_list_pairs_are_matched_like_tuple_pairs() -> None:
    out = redact({"headers": [["api_key", CANARY], ["accept", "json"]]})
    assert out == {"headers": [["api_key", REDACTED], ["accept", "json"]]}


def test_deque_and_dict_items_are_walked() -> None:
    import collections

    out = redact(
        {"d": collections.deque([{"token": CANARY}]), "i": {"api_key": CANARY}.items()}
    )
    assert CANARY not in json.dumps(out)


def test_form_text_with_surrounding_space_is_parsed() -> None:
    assert redact("api_key=" + CANARY + " ") == "api_key=" + REDACTED + " "
    assert redact(" a=1&password=" + CANARY) == " a=1&password=" + REDACTED
