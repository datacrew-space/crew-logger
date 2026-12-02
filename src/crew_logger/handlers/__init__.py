"""Handlers module - Log output handlers for various destinations"""

from .base import LogHandler
from .cloud import (
    AWSCloudWatchHandler,
    AzureLogAnalyticsHandler,
    CloudHandler,
    DatadogHandler,
    GCPLoggingHandler,
)
from .console import ConsoleHandler
from .file import FileHandler
from .http import HttpLogConfig, HttpLogHandler

__all__ = [
    "AWSCloudWatchHandler",
    "AzureLogAnalyticsHandler",
    # Cloud handlers
    "CloudHandler",
    # Local handlers
    "ConsoleHandler",
    "DatadogHandler",
    "FileHandler",
    "GCPLoggingHandler",
    # HTTP ingest handler
    "HttpLogConfig",
    "HttpLogHandler",
    # Base handler
    "LogHandler",
]
