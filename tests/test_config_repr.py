"""Credential-bearing config fields must not appear in repr() (it ends up in logs and tracebacks)."""

import pytest

from crew_logger.configs.cloud import (
    AzureLogAnalyticsConfig,
    DatadogLogConfig,
    LangSmithLogConfig,
)
from crew_logger.handlers.http import HttpLogConfig

CANARY = "canary-credential-value-0123456789"


@pytest.mark.parametrize(
    "config",
    [
        LangSmithLogConfig(api_key=CANARY),
        HttpLogConfig(endpoint_url="https://logs.example.com", api_key=CANARY),
        AzureLogAnalyticsConfig(workspace_id="ws", shared_key=CANARY),
        DatadogLogConfig(api_key=CANARY, app_key=CANARY),
    ],
    ids=["langsmith", "http", "azure", "datadog"],
)
def test_credentials_are_absent_from_repr(config):
    assert CANARY not in repr(config)
    assert CANARY not in str(config)


def test_the_trace_url_template_is_absent_from_repr():
    config = DatadogLogConfig(
        api_key="k", trace_url=f"https://example.com/?api_key={CANARY}"
    )
    assert CANARY not in repr(config)
