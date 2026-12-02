"""Safe-by-default configuration for the ``log_call`` decorator.

The default extractors (:class:`~crew_logger.client.extractors.KwargsHTTPDetailsExtractor`
and :class:`~crew_logger.client.extractors.DefaultResultProcessor`) lift a wrapped
function's ``body``, ``headers``, ``params`` and ``url`` kwargs, and up to 500
characters of a string response, into the log record. That is wrong for routes
that carry prompts, tokens or signed URLs. :func:`safe_log_config` returns a
:class:`~crew_logger.decorators.LogDecoratorConfig` that cannot do any of that:

* HTTP details are built fresh from method, a query-stripped URL and the status
  code. Nothing is copied from the call and then blanked.
* The result processor reads a status code and nothing else from the result.
* The sensitive-name list used by ``include_params`` is extended well past
  ``crew_logger``'s six defaults.
* Exception text is not logged (only the exception class name), because
  upstream errors routinely echo request or response content.

The defaults are unchanged; this is an opt-in variant.
"""

__all__ = [
    "SENSITIVE_PARAM_NAMES",
    "SafeHTTPDetailsExtractor",
    "SafeResultProcessor",
    "safe_log_config",
    "strip_url",
]

import inspect
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

from .client.extractors import HTTPDetailsExtractor, ResultProcessor
from .client.models import HTTPDetails
from .decorators import LogDecoratorConfig

#: Kwarg names whose values are never logged, even under ``include_params``.
SENSITIVE_PARAM_NAMES = frozenset(
    {
        "password",
        "passwd",
        "token",
        "auth_token",
        "access_token",
        "refresh_token",
        "id_token",
        "secret",
        "client_secret",
        "api_key",
        "x_api_key",
        "private_key",
        "authorization",
        "bearer",
        "jwt",
        "cookie",
        "cookies",
        "credentials",
        "credential",
        "signature",
        "session_key",
        "session_token",
        "headers",
        "body",
        "request_body",
        "response_body",
        "params",
        "url",
        "messages",
        "prompt",
        "input",
        "tools",
    }
)


def strip_url(url: str) -> str:
    """Drop userinfo, query string and fragment (signed URLs keep secrets there)."""
    try:
        parts = urlsplit(url)
        host = parts.netloc.rpartition("@")[2]
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except ValueError:
        return "<unparseable url>"


def _call_arguments(func: Callable, args: tuple, kwargs: dict) -> Dict[str, Any]:
    """Named arguments of a call, with ``**kwargs`` members visible by name."""
    merged: Dict[str, Any] = dict(kwargs)
    try:
        bound = inspect.signature(func).bind_partial(*args, **kwargs).arguments
    except (TypeError, ValueError):
        return merged
    merged.update(bound)
    return merged


class SafeHTTPDetailsExtractor(HTTPDetailsExtractor):
    """HTTP details from method and a query-stripped URL only."""

    def extract(
        self, func: Callable, args: tuple, kwargs: dict
    ) -> Optional[HTTPDetails]:
        bound = _call_arguments(func, args, kwargs)
        supplied = bound.get("http_details")
        status_code = None
        if isinstance(supplied, dict):
            status_code = supplied.get("status_code")
            method, url = supplied.get("method"), supplied.get("url")
        elif isinstance(supplied, HTTPDetails):
            status_code = supplied.status_code
            method, url = supplied.method, supplied.url
        else:
            method, url = None, None
        method = bound.get("method") or method
        url = bound.get("url") or url
        method = method if isinstance(method, str) and method else None
        url = strip_url(url) if isinstance(url, str) and url else None
        if method is None and url is None and status_code is None:
            return None
        return HTTPDetails(method=method, url=url, status_code=status_code)


class SafeResultProcessor(ResultProcessor):
    """Reads a status code from the result and records nothing else about it."""

    def process(
        self, result: Any, http_details: Optional[HTTPDetails] = None
    ) -> Tuple[Dict[str, Any], Optional[HTTPDetails]]:
        if http_details is not None:
            status = getattr(result, "status", None)
            if status is None:
                status = getattr(result, "status_code", None)
            if isinstance(status, int) and not isinstance(status, bool):
                http_details.status_code = status
            http_details.request_body = None
            http_details.response_body = None
            http_details.headers = None
            http_details.params = None
            http_details.response_size = None
            if isinstance(http_details.url, str):
                http_details.url = strip_url(http_details.url)
        return {}, http_details


def safe_log_config(**overrides: Any) -> LogDecoratorConfig:
    """A :class:`LogDecoratorConfig` that never records payloads.

    ``overrides`` are applied to the config for ordinary options (``log_level``,
    ``level_name``, ``include_params``, an ``entity_extractor``...). The HTTP
    extractor, result processor, sensitive-name list and exception redaction are
    fixed and cannot be overridden.
    """
    protected = {
        "http_extractor",
        "result_processor",
        "sensitive_params",
        "redact_exceptions",
    }
    clash = protected.intersection(overrides)
    if clash:
        raise TypeError(f"safe_log_config cannot override: {sorted(clash)}")
    return LogDecoratorConfig(
        http_extractor=SafeHTTPDetailsExtractor(),
        result_processor=SafeResultProcessor(),
        sensitive_params=sorted(SENSITIVE_PARAM_NAMES),
        redact_exceptions=True,
        **overrides,
    )
