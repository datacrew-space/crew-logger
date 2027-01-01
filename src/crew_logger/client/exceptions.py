# Logging-specific exceptions
class LoggingError(Exception):
    """Base exception for logging errors"""


class LogHandlerError(LoggingError):
    """Exception for log handler errors"""


class LogConfigError(LoggingError):
    """Exception for log configuration errors"""


class LogWriteError(LoggingError):
    """Exception for log write errors"""


class LogEventError(LoggingError):
    """Something that is not an Event was emitted"""


class LogTraceURLError(LogConfigError):
    """The ``trace_url`` setting is not a usable link template"""
