"""
CrewLogger - Structured Logging System for Python Applications

A comprehensive, async-first logging framework with support for:
- Multiple output handlers (console, file, cloud)
- Structured logging with JSON support
- Correlation tracking for distributed tracing
- Cloud integrations (Datadog, AWS CloudWatch, GCP, Azure)
- Async and sync support
- Decorator-based automatic logging

Quick Start:
    >>> import asyncio
    >>> from crew_logger import CrewLogger, ConsoleLogConfig, LogLevel
    >>>
    >>> async def main():
    ...     config = ConsoleLogConfig(level=LogLevel.INFO)
    ...     logger = CrewLogger(config, "my_app")
    ...     await logger.info("Hello, crew-logger!")
    ...     await logger.close()
    >>>
    >>> asyncio.run(main())

Using the decorator:
    >>> from crew_logger import log_call
    >>>
    >>> @log_call(action_name="process", include_params=True)
    ... async def process_data(data_id: str):
    ...     return {"status": "processed"}

For more information, see:
- USAGE.md: Comprehensive usage guide
- API_REFERENCE.md: Complete API documentation
- .ai/context.md: Quick reference for AI agents
"""

from .client import (
    Correlation,
    HTTPDetails,
    LogEntity,
    LogEntry,
    LogEventError,
    LogLevel,
    LogTraceURLError,
    MultiTenant,
    correlation_manager,
)
from .client.exceptions import (
    DeliveryConfigError,
    DeliveryError,
    NaiveDatetimeError,
    NotANotificationError,
    NotificationPolicyError,
    NotPausableError,
    NotRecordedError,
    PauseEndError,
    PolicyConfigError,
    PolicyStoreError,
    UnknownPolicyKeyError,
)
from .configs import (
    AWSCloudWatchLogConfig,
    AzureLogAnalyticsConfig,
    ConsoleLogConfig,
    DatadogLogConfig,
    GCPLoggingConfig,
    LangSmithLogConfig,
    LogConfig,
    MultiHandlerLogConfig,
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
from .decorators import LogDecoratorConfig, log_call, log_function_call
from .delivery import Delivery, Destination, Message
from .events import (
    OPERATOR_ORGANIZATION,
    Event,
    EventOrigin,
    EventSubject,
    Log,
    Notification,
    NotificationLog,
    Tier,
)
from .handlers.http import HttpLogConfig, HttpLogHandler
from .llm import LLMCall
from .logger import CrewLogger, get_logger, set_global_logger
from .notification_policies import (
    NotificationDecision,
    NotificationPause,
    NotificationPolicies,
    NotificationStatus,
)
from .redaction import register_sensitive_names
from .safe import safe_log_config
from .utils import extract_entity_from_args

__version__ = "2.1.0"

__all__ = [
    "OPERATOR_ORGANIZATION",
    "AWSCloudWatchLogConfig",
    "AzureLogAnalyticsConfig",
    "ConsoleLogConfig",
    "Correlation",
    # Main logger
    "CrewLogger",
    "DatadogLogConfig",
    # Delivery
    "Delivery",
    "DeliveryConfigError",
    "DeliveryError",
    "Destination",
    # Events
    "Event",
    "EventOrigin",
    "EventSubject",
    "GCPLoggingConfig",
    "HTTPDetails",
    # HTTP ingest handler
    "HttpLogConfig",
    "HttpLogHandler",
    "LLMCall",
    "LangSmithLogConfig",
    "Log",
    # Configurations
    "LogConfig",
    "LogDecoratorConfig",
    "LogEntity",
    "LogEntry",
    "LogEventError",
    # Core types
    "LogLevel",
    "LogTraceURLError",
    "Message",
    "MultiHandlerLogConfig",
    "MultiTenant",
    "NaiveDatetimeError",
    "NotANotificationError",
    "NotPausableError",
    "NotRecordedError",
    "Notification",
    # Notification repeat policies
    "NotificationDecision",
    "NotificationLog",
    "NotificationPause",
    "NotificationPolicies",
    "NotificationPolicyError",
    "NotificationStatus",
    "PauseEndError",
    "PolicyConfigError",
    "PolicyStoreError",
    "Tier",
    "UnknownPolicyKeyError",
    # Composable builder + factory functions
    "build_config",
    "correlation_manager",
    "create_console_config",
    "create_console_datadog_config",
    "create_console_file_config",
    "create_console_file_datadog_config",
    "create_console_file_langsmith_config",
    "create_console_langsmith_config",
    "create_file_config",
    "create_file_datadog_config",
    "create_langsmith_config",
    "extract_entity_from_args",
    "get_logger",
    # Decorators and utilities
    "log_call",
    "log_function_call",
    "register_sensitive_names",
    "safe_log_config",
    "set_global_logger",
]
