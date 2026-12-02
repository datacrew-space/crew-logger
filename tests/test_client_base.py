import asyncio
import os
import tempfile

import crew_logger.logger as logger_module
from crew_logger import (
    ConsoleLogConfig,
    CrewLogger,
    LogLevel,
    MultiHandlerLogConfig,
    get_logger,
    set_global_logger,
)


def close_logger(logger: CrewLogger) -> None:
    """Helper to ensure background tasks are cleaned up during tests."""
    asyncio.run(logger.close())


def test_get_logger_creates_default_console_logger():
    logger_module._global_logger = None
    with tempfile.TemporaryDirectory() as tmp_dir:
        logger_module.DEFAULT_LOG_PATH = os.path.join(tmp_dir, "crew_logger.log")
        logger = get_logger("test_app")

        assert isinstance(logger, CrewLogger)
        assert isinstance(logger.config, MultiHandlerLogConfig)
        assert logger.app_name == "test_app"

        handler_types = [handler.type for handler in logger.config.handlers]
        assert "console" in handler_types
        assert "file" in handler_types

        file_handler = next(
            handler for handler in logger.config.handlers if handler.type == "file"
        )
        assert file_handler.config.destination == logger_module.DEFAULT_LOG_PATH
        close_logger(logger)


def test_set_global_logger_overrides_default():
    logger_module._global_logger = None
    custom_config = ConsoleLogConfig(level=LogLevel.ERROR)
    custom_logger = CrewLogger(custom_config, "custom-app")

    set_global_logger(custom_logger)
    resolved_logger = get_logger("ignored-app-name")

    assert resolved_logger is custom_logger
    assert resolved_logger.config is custom_config
    assert resolved_logger.app_name == "custom-app"

    close_logger(custom_logger)
