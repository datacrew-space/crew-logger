# Logging-specific exceptions
import re
from typing import Optional

_CODE = re.compile(r"[A-Za-z0-9_]{1,64}")
_LONGEST_WAIT = 86_400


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
    """A Notification was not delivered

    ``Delivery.deliver`` drops the text of what a Destination raises, and keeps these two
    fields. A value of another shape is dropped, so that neither can carry free text.

    Args:
        code: Why, in at most 64 letters, digits and ``_``.
        retry_after: How many seconds to wait before another send, at most a day.

    Example:
        >>> str(DeliveryError("not sent", code="ratelimited", retry_after=30))
        'not sent (code ratelimited, retry after 30 s)'
    """

    def __init__(
        self,
        *args: object,
        code: Optional[str] = None,
        retry_after: Optional[float] = None,
    ) -> None:
        super().__init__(*args)
        self.code = (
            str.__str__(code)
            if isinstance(code, str) and _CODE.fullmatch(code)
            else None
        )
        # The range test also refuses NaN and infinity.
        self.retry_after = (
            retry_after
            if isinstance(retry_after, (int, float))
            and not isinstance(retry_after, bool)
            and 0 <= retry_after <= _LONGEST_WAIT
            else None
        )

    def __str__(self) -> str:
        wait = self.retry_after
        shown = (
            f"code {self.code}" if self.code else "",
            "" if wait is None else f"retry after {wait:g} s",
        )
        fields = ", ".join(filter(None, shown))
        return f"{super().__str__()} ({fields})" if fields else super().__str__()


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
