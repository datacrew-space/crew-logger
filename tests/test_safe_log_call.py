"""The safe ``log_call`` config never lifts bodies, headers, params or query strings."""

import asyncio
import json

import pytest

from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel, log_call
from crew_logger.safe import safe_log_config

BODY = "BODY-SECRET"
HDR = "Bearer HDR-SECRET"
PARAM = "PARAM-SECRET"
QUERY = "X-Amz-Signature=SIGSECRET"
RESP = "RESP-SECRET-text"
ERR = "ERR-SECRET-text"


@pytest.fixture
def log_path(tmp_path):
    return tmp_path / "safe.log"


@pytest.fixture
def logger(log_path):
    return CrewLogger(
        ConsoleLogConfig(
            level=LogLevel.DEBUG,
            output_mode="file",
            destination=str(log_path),
            format="json",
            pretty_print=False,
        ),
        "safe_test",
    )


def _dump(logger, log_path):
    asyncio.run(logger.flush())
    return log_path.read_text()


class _Resp:
    status = 200
    response = RESP


def test_safe_config_keeps_method_url_without_query_and_status(logger, log_path):
    @log_call(logger=logger, config=safe_log_config(), action_name="route")
    async def handler(**_kw):
        return _Resp()

    asyncio.run(
        handler(
            method="POST",
            url="http://h/v1/chat?" + QUERY,
            headers={"authorization": HDR},
            params={"token": PARAM},
            body={"x": BODY},
        )
    )
    text = _dump(logger, log_path)
    rec = json.loads(text.splitlines()[0])
    assert rec["http_details"]["method"] == "POST"
    assert rec["http_details"]["url"] == "http://h/v1/chat"
    assert rec["http_details"]["status_code"] == 200
    for secret in (BODY, HDR, PARAM, QUERY, RESP):
        assert secret not in text


def test_safe_config_does_not_leak_exception_text(logger, log_path):
    @log_call(logger=logger, config=safe_log_config(), action_name="route")
    async def handler(**_kw):
        raise ValueError(ERR)

    with pytest.raises(ValueError):
        asyncio.run(handler(method="POST", url="http://h/x"))
    text = _dump(logger, log_path)
    assert ERR not in text
    assert "ValueError" in text


def test_safe_config_masks_secret_params_even_with_include_params(logger, log_path):
    @log_call(logger=logger, config=safe_log_config(include_params=True))
    async def handler(**kwargs):
        return kwargs

    asyncio.run(
        handler(
            authorization=HDR,
            cookie="sid=COOKIE-SECRET",
            request_body=BODY,
            note="visible-note",
        )
    )
    text = _dump(logger, log_path)
    for secret in (HDR, "COOKIE-SECRET", BODY):
        assert secret not in text
    assert "visible-note" in text


def test_default_config_is_unchanged_and_still_logs_exception_text(logger, log_path):
    """Back-compat: the plain decorator keeps its documented (unsafe) behaviour."""

    @log_call(logger=logger, action_name="route")
    async def handler():
        raise ValueError(ERR)

    with pytest.raises(ValueError):
        asyncio.run(handler())
    assert ERR in _dump(logger, log_path)
