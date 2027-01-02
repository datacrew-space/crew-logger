# Logging-specific exceptions
class LoggingError(Exception):
    """Base exception for logging errors"""


class LogHandlerError(LoggingError):
    """Exception for log handler errors"""


class LogConfigError(LoggingError):
    """Exception for log configuration errors"""


class LogWriteError(LoggingError):
    """Exception for log write errors"""


class NotificationPolicyError(LoggingError):
    """Base exception for notification repeat policies"""


class PolicyConfigError(NotificationPolicyError):
    """A policy mapping, one of its settings or the router's set-up is not valid"""


class NaiveDatetimeError(NotificationPolicyError):
    """A datetime without a time zone was given"""


class NotPausableError(NotificationPolicyError):
    """The key is `always` or matches no policy, so it cannot be paused or resumed"""


class UnknownPolicyKeyError(NotPausableError):
    """The key matches no configured policy"""


class PauseEndError(NotificationPolicyError):
    """A pause was asked to end at or before the present"""


class PolicyStoreError(NotificationPolicyError):
    """The notification record could not be read or written"""


class DeliveryError(LoggingError):
    """A Notification was not delivered"""


class DeliveryConfigError(DeliveryError):
    """A ``Delivery`` cannot be built from its settings"""


class NotRecordedError(DeliveryError):
    """The Event is not known to be recorded, so it was not sent"""


class NotANotificationError(DeliveryError):
    """Something that is not a Notification was given to deliver"""


class LogEventError(LoggingError):
    """Something that is not an Event was emitted"""


class LogTraceURLError(LogConfigError):
    """The ``trace_url`` setting is not a usable link template"""
