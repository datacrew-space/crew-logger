"""Configuration module - Logger configurations for various platforms"""

from .base import LogConfig
from .cloud import (
    AWSCloudWatchLogConfig,
    AzureLogAnalyticsConfig,
    DatadogLogConfig,
    GCPLoggingConfig,
    LangSmithLogConfig,
    LogCloudConfig,
)
from .console import ConsoleLogConfig
from .factory import (
    build_config,
    create_console_config,
    create_console_datadog_config,
    create_console_file_config,
    create_console_file_datadog_config,
    create_console_file_langsmith_config,
    create_console_langsmith_config,
    create_file_config,
    create_file_datadog_config,
    create_langsmith_config,
)
from .multi_handler import HandlerConfig, MultiHandlerLogConfig

__all__ = [
    "AWSCloudWatchLogConfig",
    "AzureLogAnalyticsConfig",
    "ConsoleLogConfig",
    "DatadogLogConfig",
    "GCPLoggingConfig",
    "HandlerConfig",
    "LangSmithLogConfig",
    # Cloud configs
    "LogCloudConfig",
    # Base config
    "LogConfig",
    # Multi-handler config
    "MultiHandlerLogConfig",
    # Composable builder + factory functions
    "build_config",
    "create_console_config",
    "create_console_datadog_config",
    "create_console_file_config",
    "create_console_file_datadog_config",
    "create_console_file_langsmith_config",
    "create_console_langsmith_config",
    "create_file_config",
    "create_file_datadog_config",
    "create_langsmith_config",
]
