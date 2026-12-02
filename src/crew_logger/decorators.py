"""
Decorators for automatic logging of function calls with dependency injection support
"""

import inspect
import time
import traceback
from functools import wraps
from typing import Any, Callable, Dict, Optional, Tuple

from .client.extractors import (
    DefaultResultProcessor,
    EntityExtractor,
    HTTPDetailsExtractor,
    KwargsEntityExtractor,
    KwargsHTTPDetailsExtractor,
    KwargsMultiTenantExtractor,
    MultiTenantExtractor,
    ResultProcessor,
)
from .client.models import LogEntry, LogLevel
from .logger import _drive_emit, get_logger
from .redaction import REDACTED, is_sensitive_name, redact


class HTTPCallError(Exception):
    """Raised when a wrapped call resolves to a non-2xx HTTP status and the
    decorator is configured with ``raise_on_error=True``. Surfacing the failure
    as an exception keeps non-success responses from being silently swallowed."""

    def __init__(self, status_code: Optional[int], action: Optional[str] = None):
        self.status_code = status_code
        self.action = action
        super().__init__(
            f"{action or 'call'} returned non-success HTTP status {status_code}"
        )


def _coerce_status_code(value: Any) -> Optional[int]:
    """Best-effort coercion of an HTTP status code to int.

    Status codes can arrive as ints or strings (e.g. "202") depending on the
    response object; comparing a str with ``>= 400`` raises TypeError and would
    otherwise mask the real response as a 500. Returns None when not numeric."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


class LogDecoratorConfig:
    """Configuration for the log decorator with dependency injection."""

    def __init__(
        self,
        action_name: Optional[str] = None,
        level_name: Optional[str] = None,
        log_level: LogLevel = LogLevel.INFO,
        entity_extractor: Optional[EntityExtractor] = None,
        http_extractor: Optional[HTTPDetailsExtractor] = None,
        multitenant_extractor: Optional[MultiTenantExtractor] = None,
        result_processor: Optional[ResultProcessor] = None,
        include_params: bool = False,
        sensitive_params: Optional[list] = None,
        color: Optional[str] = None,
        raise_on_error: bool = False,
        redact_exceptions: bool = False,
    ):
        """
        Args:
            action_name: Custom action name for logs (defaults to function name)
            level_name: Custom level name for logs (e.g., "get_data", "route_function")
            log_level: Minimum log level
            entity_extractor: Custom extractor for entity information
            http_extractor: Custom extractor for HTTP details
            multitenant_extractor: Custom extractor for multi-tenant info
            result_processor: Custom processor for function results
            include_params: Whether to include function parameters in logs
            sensitive_params: List of parameter names to sanitize
            color: Console color for log output (e.g., 'red', 'green', 'blue', 'yellow')
            raise_on_error: Re-raise non-2xx HTTP responses as ``HTTPCallError``
            redact_exceptions: Log only the exception class name, never its text
                (the message, the ``error_message`` extra and the traceback text),
                because upstream errors often echo request or response content
        """
        self.action_name = action_name
        self.level_name = level_name
        self.log_level = log_level
        self.color = color
        self.raise_on_error = raise_on_error
        self.redact_exceptions = redact_exceptions

        # Dependency injection with default implementations
        self.entity_extractor = entity_extractor or KwargsEntityExtractor()
        self.http_extractor = http_extractor or KwargsHTTPDetailsExtractor()
        self.multitenant_extractor = (
            multitenant_extractor or KwargsMultiTenantExtractor()
        )
        self.result_processor = result_processor or DefaultResultProcessor()

        self.include_params = include_params
        # Custom names add to the defaults; they never replace them.
        self.sensitive_params = _merge_sensitive_params(sensitive_params)


def log_call(
    func: Optional[Callable] = None,
    logger: Optional[Any] = None,
    logger_getter: Optional[Callable[[], Any]] = None,
    action_name: Optional[str] = None,
    level_name: Optional[str] = None,
    log_level: LogLevel = LogLevel.INFO,
    include_params: bool = False,
    sensitive_params: Optional[list] = None,
    config: Optional[LogDecoratorConfig] = None,
    color: Optional[str] = None,
) -> Any:
    """
    Decorator to automatically log function calls with full dependency injection support.

    Works identically for sync and async functions: both log entry/exit, duration,
    result-derived HTTP status, and errors through the same pipeline.

    Args:
        logger: Direct logger instance (takes precedence)
        logger_getter: Callable that returns a logger instance
        action_name: Custom action name for logs (defaults to function name)
        log_level: Minimum log level (default: INFO)
        include_params: Whether to include function parameters in logs
        sensitive_params: List of parameter names to sanitize
        config: LogDecoratorConfig for custom extractors (optional)
        color: Console color for log output (e.g., 'red', 'green', 'blue', 'yellow')

    Examples:
        Basic usage:
        ```python
        @log_call(logger_getter=get_logger)
        async def my_function():
            pass
        ```

        With common options:
        ```python
        @log_call(
            logger_getter=get_logger,
            action_name="custom_action",
            log_level=LogLevel.DEBUG,
            include_params=True
        )
        async def my_function(param1, param2):
            pass
        ```

        With custom extractors:
        ```python
        @log_call(
            logger_getter=get_logger,
            config=LogDecoratorConfig(
                entity_extractor=MyCustomEntityExtractor(),
                result_processor=MyCustomResultProcessor()
            )
        )
        async def my_function():
            pass
        ```
    """
    # Handle both @log_call and @log_call(...) usage
    if func is not None:
        # Called as @log_call (without arguments)
        return _create_log_call_decorator(
            func=func,
            logger=logger,
            logger_getter=logger_getter,
            action_name=action_name,
            level_name=level_name,
            log_level=log_level,
            include_params=include_params,
            sensitive_params=sensitive_params,
            config=config,
            color=color,
        )

    # Called as @log_call(...) (with arguments)
    def decorator(func: Callable) -> Any:
        return _create_log_call_decorator(
            func=func,
            logger=logger,
            logger_getter=logger_getter,
            action_name=action_name,
            level_name=level_name,
            log_level=log_level,
            include_params=include_params,
            sensitive_params=sensitive_params,
            config=config,
            color=color,
        )

    return decorator


def _create_log_call_decorator(
    func: Callable,
    logger: Optional[Any] = None,
    logger_getter: Optional[Callable[[], Any]] = None,
    action_name: Optional[str] = None,
    level_name: Optional[str] = None,
    log_level: LogLevel = LogLevel.INFO,
    include_params: bool = False,
    sensitive_params: Optional[list] = None,
    config: Optional[LogDecoratorConfig] = None,
    color: Optional[str] = None,
) -> Any:
    """Create the actual decorator, wiring config and picking a sync/async wrapper."""
    # Merge direct parameters with config
    if config is None:
        config = LogDecoratorConfig(
            action_name=action_name,
            level_name=level_name,
            log_level=log_level,
            include_params=include_params,
            sensitive_params=sensitive_params,
            color=color,
        )
    else:
        # Override config with direct parameters if provided
        if action_name is not None:
            config.action_name = action_name
        if level_name is not None:
            config.level_name = level_name
        if log_level != LogLevel.INFO:  # If not default
            config.log_level = log_level
        if include_params:
            config.include_params = include_params
        if sensitive_params is not None:
            config.sensitive_params = _merge_sensitive_params(
                list(config.sensitive_params) + list(sensitive_params)
            )
        if color is not None:
            config.color = color

    is_coro = inspect.iscoroutinefunction(func)

    @wraps(func)
    async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
        return await _run_logged(
            func, args, kwargs, config, logger, logger_getter, _capture_caller()
        )

    @wraps(func)
    def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
        return _run_logged_sync(
            func, args, kwargs, config, logger, logger_getter, _capture_caller()
        )

    return async_wrapper if is_coro else sync_wrapper


_DEFAULT_SENSITIVE_PARAMS = (
    "password",
    "token",
    "auth_token",
    "access_token",
    "secret",
    "api_key",
)


def _merge_sensitive_params(custom: Optional[list]) -> list:
    """The default names plus the caller's own, without duplicates."""
    merged = list(_DEFAULT_SENSITIVE_PARAMS)
    for name in custom or []:
        if name not in merged:
            merged.append(name)
    return merged


def _sanitize_params(kwargs: dict, sensitive_params: list) -> dict:
    """Sanitize sensitive parameters for logging."""
    safe_kwargs = {}
    for k, v in kwargs.items():
        if is_sensitive_name(k, sensitive_params):
            safe_kwargs[k] = REDACTED
        elif k == "auth":
            safe_kwargs[k] = f"<{type(v).__name__}>"
        elif isinstance(v, str):
            safe_kwargs[k] = str(redact(v, sensitive_params))
        elif isinstance(v, (int, float, bool)):
            safe_kwargs[k] = str(v)
        elif v is None:
            safe_kwargs[k] = "None"
        else:
            safe_kwargs[k] = f"<{type(v).__name__}>"
    return safe_kwargs


# ---------------------------------------------------------------------------
# Shared execution pipeline (used by both the sync and async wrappers)
# ---------------------------------------------------------------------------


def _resolve_logger(
    logger: Optional[Any], logger_getter: Optional[Callable[[], Any]]
) -> Any:
    """Resolve the logger: explicit instance > getter > global logger."""
    if logger is not None:
        return logger
    if logger_getter is not None:
        return logger_getter()
    return get_logger()


def _capture_caller() -> Dict[str, Any]:
    """Capture the user call site (the frame that invoked the wrapper)."""
    frame = inspect.currentframe()
    caller = frame.f_back.f_back if frame and frame.f_back else None
    if caller is not None:
        return {
            "file": caller.f_code.co_filename,
            "line": caller.f_lineno,
            "function": caller.f_code.co_name,
        }
    return {"file": "unknown", "line": 0, "function": "unknown"}


def _prepare(
    func: Callable,
    args: tuple,
    kwargs: dict,
    config: LogDecoratorConfig,
    caller: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Any], Any, str]:
    """Extract entity/http/tenant context and build the base log context + extra."""
    entity = config.entity_extractor.extract(func, args, kwargs)
    http_details = config.http_extractor.extract(func, args, kwargs)
    multi_tenant = config.multitenant_extractor.extract(func, args, kwargs)

    # Only include HTTP details if they're actually HTTP-related (not COMMENT)
    if http_details and http_details.method == "COMMENT":
        http_details = None

    action = config.action_name or func.__qualname__
    log_context: Dict[str, Any] = {
        "action": action,
        "entity": entity,
        "multi_tenant": multi_tenant,
    }
    if http_details is not None:
        log_context["http_details"] = http_details

    extra: Dict[str, Any] = {
        "function": func.__qualname__,
        "module": func.__module__,
        "caller": caller,
    }
    if config.include_params:
        extra["parameters"] = _sanitize_params(kwargs, config.sensitive_params)

    return log_context, extra, http_details, action


def _success_payload(
    config: LogDecoratorConfig,
    action: str,
    log_context: Dict[str, Any],
    extra: Dict[str, Any],
    http_details: Any,
    result: Any,
    duration_ms: int,
) -> Tuple[Dict[str, Any], bool, Optional[int]]:
    """Build emit kwargs for a completed call; return (emit, is_error, status_code)."""
    result_context, updated_http = config.result_processor.process(result, http_details)

    context = dict(log_context)
    if updated_http:
        context["http_details"] = updated_http

    # status_code may be an int or a numeric string (e.g. "202"); coerce before
    # comparing so a str never raises TypeError and masks the real response.
    status_code_int = _coerce_status_code(
        updated_http.status_code if updated_http else None
    )
    is_error = status_code_int is not None and status_code_int >= 400

    # Merge result_context into the log context (its own "extra" folds into extra).
    merged_extra = dict(extra)
    for key, value in result_context.items():
        if key == "extra":
            merged_extra.update(value)
        else:
            context[key] = value

    emit = {
        "level": LogLevel.ERROR if is_error else config.log_level,
        "message": (
            f"{action} {'failed with HTTP error' if is_error else 'completed'}"
        ),
        "duration_ms": duration_ms,
        "status": "error" if is_error else "success",
        "level_name": config.level_name,
        "color": config.color,
        "context": context,
        "extra": merged_extra,
    }
    return emit, is_error, status_code_int


def _error_payload(
    config: LogDecoratorConfig,
    action: str,
    log_context: Dict[str, Any],
    extra: Dict[str, Any],
    http_details: Any,
    exc: BaseException,
    duration_ms: int,
) -> Dict[str, Any]:
    """Build emit kwargs for a raised exception."""
    context = dict(log_context)
    if hasattr(exc, "status") and http_details:
        http_details.status_code = getattr(exc, "status", None)
        context["http_details"] = http_details

    if config.redact_exceptions:
        error_extra = {**extra, "error_type": type(exc).__name__}
        message = f"{action} failed: {type(exc).__name__}"
    else:
        error_extra = {
            **extra,
            "error_type": type(exc).__name__,
            "error_message": str(exc),
        }
        message = f"{action} failed: {exc!s}"
    return {
        "level": LogLevel.ERROR,
        "message": message,
        "duration_ms": duration_ms,
        "status": "error",
        "level_name": config.level_name,
        "color": config.color,
        "context": context,
        "extra": error_extra,
        "redact_exc": config.redact_exceptions,
    }


def _log_kwargs(
    context: Dict[str, Any],
    duration_ms: int,
    status: str,
    level_name: Optional[str],
    color: Optional[str],
    extra: Dict[str, Any],
    exc: Optional[BaseException],
    redact_exc: bool,
) -> Dict[str, Any]:
    """Keyword arguments for ``logger.log`` / ``logger.log_sync``."""
    kwargs: Dict[str, Any] = dict(context)
    kwargs["duration_ms"] = duration_ms
    kwargs["status"] = status
    kwargs["color"] = color
    kwargs["extra"] = extra
    if level_name is not None:
        kwargs["level_name"] = level_name
    if exc is not None:
        if redact_exc:
            kwargs["error"] = {"type": type(exc).__name__}
        else:
            kwargs["exc_info"] = exc
    return kwargs


def _emit_log_sync(
    logger: Any,
    *,
    level: LogLevel,
    message: str,
    duration_ms: int,
    status: str,
    level_name: Optional[str],
    color: Optional[str],
    context: Dict[str, Any],
    extra: Dict[str, Any],
    exc: Optional[BaseException] = None,
    redact_exc: bool = False,
) -> None:
    """Sync twin of :func:`_emit_log`: a logger with ``log_sync`` gets its guarantee
    (written to console and file when this returns); anything else goes through the
    generic bridge."""
    if hasattr(logger, "log_sync"):
        logger.log_sync(
            level,
            message,
            **_log_kwargs(
                context, duration_ms, status, level_name, color, extra, exc, redact_exc
            ),
        )
        return
    _drive_emit(
        logger,
        lambda: _emit_log(
            logger,
            level=level,
            message=message,
            duration_ms=duration_ms,
            status=status,
            level_name=level_name,
            color=color,
            context=context,
            extra=extra,
            exc=exc,
            redact_exc=redact_exc,
        ),
    )


async def _emit_log(
    logger: Any,
    *,
    level: LogLevel,
    message: str,
    duration_ms: int,
    status: str,
    level_name: Optional[str],
    color: Optional[str],
    context: Dict[str, Any],
    extra: Dict[str, Any],
    exc: Optional[BaseException] = None,
    redact_exc: bool = False,
) -> None:
    """Send one structured record via the richest API the logger exposes.

    Prefers ``logger.log`` (which handles correlation + buffering); falls back to
    ``logger.write`` for handler-like objects that expose only a write method.
    """
    if hasattr(logger, "log"):
        await logger.log(
            level,
            message,
            **_log_kwargs(
                context, duration_ms, status, level_name, color, extra, exc, redact_exc
            ),
        )
        return

    if hasattr(logger, "write"):
        ctx = dict(context)
        cfg = getattr(logger, "config", None)
        if getattr(cfg, "correlation_enabled", True) and getattr(
            logger, "correlation_manager", None
        ):
            ctx["correlation"] = logger.correlation_manager.get_or_create_correlation()

        error = None
        if exc is not None:
            error = {"type": type(exc).__name__}
            if not redact_exc:
                error["message"] = str(exc)
            if not redact_exc and getattr(cfg, "include_traceback", False):
                error["stack"] = "".join(
                    traceback.format_exception(type(exc), exc, exc.__traceback__)
                )

        entry = LogEntry.create(
            level=level,
            message=message,
            app_name=getattr(logger, "app_name", "default_app"),
            duration_ms=duration_ms,
            status=status,
            level_name=level_name,
            color=color,
            **ctx,
            extra=extra,
            **({"error": error} if error else {}),
        )
        await logger.write(entry)


async def _run_logged(
    func: Callable,
    args: tuple,
    kwargs: dict,
    config: LogDecoratorConfig,
    logger: Optional[Any],
    logger_getter: Optional[Callable],
    caller: Dict[str, Any],
) -> Any:
    """Execute an async function with full logging around it."""
    logger = _resolve_logger(logger, logger_getter)
    start_time = time.time()
    log_context, extra, http_details, action = _prepare(
        func, args, kwargs, config, caller
    )

    http_error: Optional[HTTPCallError] = None
    try:
        result = await func(*args, **kwargs)
        duration_ms = int((time.time() - start_time) * 1000)
        emit, is_error, status_code = _success_payload(
            config, action, log_context, extra, http_details, result, duration_ms
        )
        if logger:
            await _emit_log(logger, **emit)
        if is_error and config.raise_on_error:
            http_error = HTTPCallError(status_code, action)
    except Exception as exc:
        duration_ms = int((time.time() - start_time) * 1000)
        if logger:
            await _emit_log(
                logger,
                exc=exc,
                **_error_payload(
                    config, action, log_context, extra, http_details, exc, duration_ms
                ),
            )
        raise

    if http_error is not None:
        raise http_error
    return result


def _run_logged_sync(
    func: Callable,
    args: tuple,
    kwargs: dict,
    config: LogDecoratorConfig,
    logger: Optional[Any],
    logger_getter: Optional[Callable],
    caller: Dict[str, Any],
) -> Any:
    """Execute a sync function with full logging around it.

    Shares the entire extraction/context/emit pipeline with the async path; only
    the function call and the way the emit coroutine is driven differ.
    """
    logger = _resolve_logger(logger, logger_getter)
    start_time = time.time()
    log_context, extra, http_details, action = _prepare(
        func, args, kwargs, config, caller
    )

    try:
        result = func(*args, **kwargs)
        duration_ms = int((time.time() - start_time) * 1000)
        emit, is_error, status_code = _success_payload(
            config, action, log_context, extra, http_details, result, duration_ms
        )
        if logger:
            _emit_log_sync(logger, **emit)
        if is_error and config.raise_on_error:
            raise HTTPCallError(status_code, action)
        return result
    except HTTPCallError:
        raise
    except Exception as exc:
        duration_ms = int((time.time() - start_time) * 1000)
        if logger:
            err = _error_payload(
                config, action, log_context, extra, http_details, exc, duration_ms
            )
            _emit_log_sync(logger, exc=exc, **err)
        raise


# Legacy alias for backward compatibility
log_function_call = log_call
