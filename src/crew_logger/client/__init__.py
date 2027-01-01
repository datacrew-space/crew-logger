"""Client module - Core data models, exceptions, and utilities"""

from .enums import LogLevel
from .exceptions import (
    LogConfigError,
    LogEventError,
    LoggingError,
    LogHandlerError,
    LogWriteError,
)
from .models import (
    Correlation,
    CorrelationManager,
    HTTPDetails,
    LogEntity,
    LogEntry,
    MultiTenant,
    correlation_manager,
)

__all__ = [
    "Correlation",
    # Correlation
    "CorrelationManager",
    "HTTPDetails",
    "LogConfigError",
    # Models
    "LogEntity",
    "LogEntry",
    "LogEventError",
    "LogHandlerError",
    # Enums
    "LogLevel",
    "LogWriteError",
    # Exceptions
    "LoggingError",
    "MultiTenant",
    "correlation_manager",
]
