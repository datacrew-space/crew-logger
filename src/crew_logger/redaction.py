"""Name-based redaction for crew-logger, built on the shared ``crew-redact`` package.

The matcher, the walker and the JSON, form and URL handling live in :mod:`crew_redact`. This module
keeps only crew-logger's choices: the replacement text (``[REDACTED]``), one default :class:`Redactor`
that ``register_sensitive_names`` adds to, and the module-level functions the rest of ``crew_logger``
calls.

A value is hidden by the *name* it is stored under, never by its content (``api_key``, ``X-API-Key``,
``access_token``, ``password``, ``Authorization``, ``Set-Cookie``, ``credentials``, ...). A secret inside
free text, such as a log message or an exception message, is not found. crew-logger does not use the
random-text or key-shape checks of ``crew-redact``.
"""

from typing import Any, Iterable, Optional

from crew_redact import (
    CIRCULAR,
    MAX_DEPTH,
    WALK_ERRORS,
    Redactor,
    matches_default_names,
)

__all__ = [
    "CIRCULAR",
    "MAX_DEPTH",
    "REDACTED",
    "WALK_ERRORS",
    "Redactor",
    "is_sensitive_name",
    "matches_default_names",
    "redact",
    "redact_body",
    "redact_url",
    "register_sensitive_names",
]

#: Replacement text crew-logger writes in place of a hidden value.
REDACTED = "[REDACTED]"

_default = Redactor(REDACTED)


def register_sensitive_names(*names: str) -> None:
    """Hide values stored under these names, in addition to the built-in list.

    Matching ignores case, ``_``, ``-``, spaces and camelCase. Names cannot be removed again.
    """
    _default.add_names(names)


def is_sensitive_name(name: Any, extra_names: Optional[Iterable[str]] = None) -> bool:
    """True when a value stored under ``name`` must be hidden."""
    if _default.is_sensitive_name(name):
        return True
    return bool(extra_names) and Redactor(REDACTED, extra_names).is_sensitive_name(name)


def redact(value: Any, extra_names: Optional[Iterable[str]] = None) -> Any:
    """A redacted copy of ``value`` (see :meth:`crew_redact.Redactor.redact`)."""
    return _default.redact(value, extra_names)


def redact_url(url: str, extra_names: Optional[Iterable[str]] = None) -> str:
    """``url`` with userinfo, query and fragment secrets hidden."""
    return _default.redact_url(url, extra_names)


def redact_body(value: Any, extra_names: Optional[Iterable[str]] = None) -> Any:
    """A redacted copy of an HTTP body (JSON text is parsed before redacting)."""
    return _default.redact_body(value, extra_names)
