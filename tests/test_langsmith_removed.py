"""LangSmith left crew-logger in 3.0.0: nothing exports it, installs it or silently accepts its config."""

import importlib.metadata
from dataclasses import dataclass
from typing import Any, Dict

import pytest

import crew_logger
import crew_logger.configs
import crew_logger.handlers.cloud
from crew_logger import CrewLogger
from crew_logger.configs.base import LogConfig, OutputMode


@pytest.mark.parametrize(
    "module", [crew_logger, crew_logger.configs, crew_logger.handlers.cloud]
)
def test_no_public_name_mentions_langsmith(module: Any) -> None:
    assert [name for name in dir(module) if "langsmith" in name.lower()] == []


def test_no_extra_installs_langsmith() -> None:
    requires = importlib.metadata.requires("crew-logger") or []
    assert [line for line in requires if "langsmith" in line.lower()] == []


@dataclass
class _OldConfig(LogConfig):
    output_mode: OutputMode = "cloud"

    def to_platform_config(self) -> Dict[str, Any]:
        return {"cloud_provider": "langsmith"}

    def validate_config(self) -> bool:
        return True


def test_an_old_langsmith_config_warns_and_is_skipped(
    capsys: pytest.CaptureFixture[str],
) -> None:
    logger = CrewLogger(_OldConfig(), "shop")
    assert logger.handlers == []
    assert "Unknown cloud provider: langsmith" in capsys.readouterr().err
