import dataclasses
import datetime as dt
import json
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Dict, Literal, Optional

from .. import trace_backend
from ..redaction import REDACTED, WALK_ERRORS, redact, redact_body, redact_url
from .enums import LogLevel

# LogMethod type for HTTP methods
LogMethod = Literal["POST", "PUT", "DELETE", "PATCH", "COMMENT", "GET"]

# Every kwarg name LogEntry.create() (directly, or via HTTPDetails/MultiTenant
# .from_kwargs()) actually reads. Anything else passed to logger.info/warning/
# etc. used to be silently discarded on the async logging path (e.g. a caller
# doing `logger.warning(msg, document_uid="d1")` got no error and no data).
# create() folds any unrecognized kwarg into `extra` automatically instead —
# see the leftover-kwargs handling at the end of create().
_RECOGNIZED_KWARGS = frozenset(
    {
        "user",
        "action",
        "level_name",
        "status",
        "duration_ms",
        "method",
        "extra",
        "metadata",
        "color",
        "request_id",
        "session_id",
        "error",
        "entity",
        "correlation",
        "multi_tenant",
        "http_details",
        "logger",
        # HTTPDetails.from_kwargs
        "url",
        "status_code",
        "headers",
        "params",
        "request_body",
        "response_body",
        "response_size",
        # MultiTenant.from_kwargs
        "user_id",
        "tenant_id",
        "organization_id",
    }
)


# Headers that are dropped from the serialized record entirely (everything else is still
# checked by name, see crew_logger.redaction).
_DROPPED_HEADER_NAMES = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "x-domo-authentication",
        "x-domo-developer-token",
    }
)
_HTTP_BODY_LIMITS = {"request_body": 8000, "response_body": 2000}


def _redact_headers(headers: Any, drop: bool) -> Any:
    """Headers with credential-like names hidden; ``drop`` omits the always-dropped ones."""
    if not isinstance(headers, dict):
        return redact(headers)
    kept = {
        k: v
        for k, v in headers.items()
        if not (drop and str(k).lower() in _DROPPED_HEADER_NAMES)
    }
    return redact(
        {
            k: (REDACTED if str(k).lower() in _DROPPED_HEADER_NAMES else v)
            for k, v in kept.items()
        }
    )


def _redact_http_url(url: Any) -> Any:
    return redact_url(url) if isinstance(url, str) else redact(url)


@dataclass(repr=False)
class LogEntity:
    """Entity information for logging"""

    type: str
    id: Optional[str] = None
    name: Optional[str] = None
    additional_info: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_any(cls, obj: Any) -> Optional["LogEntity"]:
        if isinstance(obj, dict) and obj:
            return cls(**obj)
        if isinstance(obj, cls):
            return obj
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type,
            "id": self.id,
            "name": self.name,
            "additional_info": self.additional_info,
        }

    def __repr__(self) -> str:
        return (
            f"LogEntity(type={self.type!r}, id={self.id!r}, name={self.name!r}, "
            f"additional_info={redact(self.additional_info)!r})"
        )


@dataclass(repr=False)
class HTTPDetails:
    """HTTP request/response details"""

    method: Optional[str] = None
    url: Optional[str] = None
    status_code: Optional[int] = None
    headers: Optional[Dict[str, str]] = None
    params: Optional[Dict[str, Any]] = None
    response_size: Optional[int] = None
    request_body: Optional[Any] = None
    response_body: Optional[Any] = None

    def __repr__(self) -> str:
        """Repr with credential-like names hidden (headers, url, params and bodies)."""
        fields = {
            "method": self.method,
            "url": _redact_http_url(self.url),
            "status_code": self.status_code,
            "headers": _redact_headers(self.headers, drop=False),
            "params": redact(self.params),
            "response_size": self.response_size,
            "request_body": redact_body(self.request_body),
            "response_body": redact_body(self.response_body),
        }
        inner = ", ".join(f"{k}={v!r}" for k, v in fields.items())
        return f"HTTPDetails({inner})"

    @classmethod
    def from_kwargs(cls, kwargs: Dict[str, Any]) -> Optional["HTTPDetails"]:
        """Create HTTPDetails from kwargs"""
        # Check if http_details is directly provided
        http_details = kwargs.get("http_details")
        if isinstance(http_details, dict) and http_details:
            return cls(**http_details)
        if isinstance(http_details, cls):
            return http_details

        # Check for individual fields
        detail_keys = (
            "method",
            "url",
            "status_code",
            "headers",
            "params",
            "request_body",
            "response_body",
            "response_size",
        )
        if any(k in kwargs for k in detail_keys):
            # Don't create HTTPDetails if method is COMMENT (not a real HTTP method)
            method = kwargs.get("method")
            if method == "COMMENT":
                return None

            return cls(
                method=kwargs.get("method"),
                url=kwargs.get("url"),
                status_code=kwargs.get("status_code"),
                headers=kwargs.get("headers"),
                params=kwargs.get("params"),
                response_size=kwargs.get("response_size"),
                request_body=kwargs.get("request_body"),
                response_body=kwargs.get("response_body"),
            )

        return None


@dataclass
class Correlation:
    """Correlation information for distributed tracing"""

    trace_id: Optional[str] = None
    span_id: Optional[str] = None
    parent_span_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert Correlation to dictionary for JSON serialization"""
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
        }


class CorrelationManager:
    """Manages correlation IDs and context propagation"""

    def __init__(self) -> None:
        self.trace_id_var: ContextVar[Optional[str]] = ContextVar(
            "trace_id", default=None
        )
        self.request_id_var: ContextVar[Optional[str]] = ContextVar(
            "request_id", default=None
        )
        self.session_id_var: ContextVar[Optional[str]] = ContextVar(
            "session_id", default=None
        )
        self.span_id_var: ContextVar[Optional[str]] = ContextVar(
            "span_id", default=None
        )
        self.correlation_var: ContextVar[Optional[Correlation]] = ContextVar(
            "correlation", default=None
        )
        # Track last span_id per trace_id for proper parent span relationships
        self._trace_span_history: Dict[str, Optional[str]] = {}
        # The trace id a failed run left behind for whoever reports it. Not a request's.
        self.failed_trace_id_var: ContextVar[Optional[str]] = ContextVar(
            "failed_trace_id", default=None
        )

    def generate_trace_id(self) -> str:
        """Generate a new trace ID"""
        return uuid.uuid4().hex

    def generate_request_id(self) -> str:
        """Generate a new request ID"""
        return uuid.uuid4().hex[:12]

    def generate_span_id(self) -> str:
        """Generate a new span ID"""
        return uuid.uuid4().hex[:16]

    def generate_session_id(self) -> str:
        """Generate a new session ID"""
        # Simple random session ID
        # Auth-based session ID generation can be implemented in domain-specific libraries
        return uuid.uuid4().hex[:12]

    def get_or_create_correlation(self) -> Correlation:
        """Get or create correlation with automatic span chaining.

        Each call creates a NEW span that chains to the previous span,
        enabling span-per-log microservices-style tracing.
        """
        # Inside a traced run the running step is the span; the chain below is for the rest.
        running = trace_backend.current_ids()
        if running:
            trace_id, span_id, parent_span_id = running
            return Correlation(
                trace_id=trace_id, span_id=span_id, parent_span_id=parent_span_id
            )

        # Get or create trace_id (persists across logs)
        current_trace_id = self.trace_id_var.get()
        if not current_trace_id:
            current_trace_id = self.generate_trace_id()
            self.trace_id_var.set(current_trace_id)

        # Get previous span_id to set as parent
        previous_span_id = self._trace_span_history.get(current_trace_id)

        # ALWAYS generate a NEW span_id for this log
        new_span_id = self.generate_span_id()

        # Update context and history
        self.span_id_var.set(new_span_id)
        self._trace_span_history[current_trace_id] = new_span_id

        # Create correlation with chaining
        correlation = Correlation(
            trace_id=current_trace_id,
            span_id=new_span_id,
            parent_span_id=previous_span_id,  # Chain to previous span
        )
        self.correlation_var.set(correlation)

        return correlation

    def start_request(
        self,
        parent_trace_id: Optional[str] = None,
        auth: Any = None,  # noqa: ARG002  # accepted for backward compatibility
        is_pagination_request: bool = False,  # noqa: ARG002  # see docstring
    ) -> str:
        """Start a new request context.

        ``is_pagination_request`` is accepted for backward compatibility but no
        longer changes span chaining; every request chains to the trace's most
        recent span.
        """
        # Use existing trace_id if available, otherwise generate new one
        # Only generate new trace_id if we don't have one in context AND no parent provided
        current_trace_id = self.trace_id_var.get()
        if current_trace_id == self.failed_trace_id_var.get():
            current_trace_id = None
        trace_id = parent_trace_id or current_trace_id or self.generate_trace_id()

        request_id = self.generate_request_id()

        # Use existing session_id or generate new one
        session_id = self.session_id_var.get() or self.generate_session_id()
        span_id = self.generate_span_id()

        # Chain this span to the trace's most recent span.
        parent_span_id = self._trace_span_history.get(trace_id)

        # Update the span history with the current span_id for this trace
        self._trace_span_history[trace_id] = span_id

        # Set context variables
        self.trace_id_var.set(trace_id)
        self.request_id_var.set(request_id)
        self.session_id_var.set(session_id)
        self.span_id_var.set(span_id)

        # Create correlation object
        correlation = Correlation(
            trace_id=trace_id, span_id=span_id, parent_span_id=parent_span_id
        )
        self.correlation_var.set(correlation)

        return request_id

    def get_current_context(self) -> Dict[str, Any]:
        """Get current correlation context"""
        correlation = self.correlation_var.get()
        return {
            "trace_id": self.trace_id_var.get(),
            "request_id": self.request_id_var.get(),
            "session_id": self.session_id_var.get(),
            "span_id": self.span_id_var.get(),
            "correlation": correlation,
        }


# Global correlation manager instance
correlation_manager = CorrelationManager()


@dataclass
class MultiTenant:
    """Multi-tenant information"""

    user_id: Optional[str] = None
    session_id: Optional[str] = None
    tenant_id: Optional[str] = None
    organization_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert MultiTenant to dictionary for JSON serialization"""
        return {
            "user_id": self.user_id,
            "session_id": self.session_id,
            "tenant_id": self.tenant_id,
            "organization_id": self.organization_id,
        }

    @classmethod
    def from_kwargs(
        cls, kwargs: Dict[str, Any], user: Optional[str] = None
    ) -> Optional["MultiTenant"]:
        """Create MultiTenant from kwargs or individual fields"""
        # Check if multi_tenant is directly provided
        multi_tenant = kwargs.get("multi_tenant")
        if isinstance(multi_tenant, dict) and multi_tenant:
            return cls(**multi_tenant)
        if isinstance(multi_tenant, cls):
            return multi_tenant

        # Check for individual fields
        if any(
            k in kwargs
            for k in ["user_id", "session_id", "tenant_id", "organization_id"]
        ):
            return cls(
                user_id=kwargs.get("user_id") or user,
                session_id=kwargs.get("session_id"),
                tenant_id=kwargs.get("tenant_id"),
                organization_id=kwargs.get("organization_id"),
            )

        return None


@dataclass(repr=False)
class LogEntry:
    """Enhanced log entry with structured JSON format"""

    # Core log fields
    timestamp: str
    level: LogLevel
    message: str
    method: LogMethod = "COMMENT"
    app_name: str = "default"

    # Business context
    user: Optional[str] = None
    action: Optional[str] = None
    level_name: Optional[str] = None
    entity: Optional[LogEntity] = None
    status: str = "info"
    duration_ms: Optional[int] = None

    # Distributed tracing
    correlation: Optional[Correlation] = None
    request_id: Optional[str] = None
    session_id: Optional[str] = None

    # Error details
    error: Optional[Dict[str, Any]] = None

    # Multi-tenant context
    multi_tenant: Optional[MultiTenant] = None

    # HTTP details (for API calls)
    http_details: Optional[HTTPDetails] = None

    # Flexible metadata
    extra: Dict[str, Any] = field(default_factory=dict)

    # Generic app-specific structured payload, distinct from `extra`.
    # `extra` is where LogEntry.create()'s leftover-kwargs safety net folds
    # unrecognized context; `metadata` is an explicit, opt-in channel for
    # consumers to attach structured payload
    # without it being conflated with "stuff nobody claimed".
    metadata: Dict[str, Any] = field(default_factory=dict)

    # Console output customization
    # Color for console output (e.g., 'red', 'green', 'blue', 'yellow', 'bold_red', 'dim_blue')
    color: Optional[str] = None

    # New fields go last, so positional construction keeps working.
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    # The serialised Event, for an entry made by ``CrewLogger.emit``.
    event: Optional[Dict[str, Any]] = None

    def __post_init__(self) -> None:
        # Only override method from http_details if method is still default
        if self.http_details and self.method == "COMMENT" and self.http_details.method:
            self.method = self.http_details.method  # type: ignore

    def to_dict(self) -> Dict[str, Any]:  # noqa: C901  # flat field-by-field serialiser
        """Convert LogEntry to dictionary for JSON serialization with proper formatting."""
        result = {
            "id": self.id,
            "timestamp": self.timestamp,
            "level": self.level.value,
            "app_name": self.app_name,
            "message": self.message,
            "method": self.method,
            "status": self.status,
            "duration_ms": self.duration_ms,
        }

        # Only include action if it's not None
        if self.action is not None:
            result["action"] = self.action

        # Only include level_name if it's not None
        if self.level_name is not None:
            result["level_name"] = self.level_name

        # Add user (with fallback to multi_tenant.user_id)
        user = self.user
        if not user and self.multi_tenant and self.multi_tenant.user_id:
            user = self.multi_tenant.user_id
        if user:
            result["user"] = user

        # Add entity (serialize if present)
        if self.entity:
            result["entity"] = redact(self.entity.to_dict())

        # Add correlation (serialize if present)
        if self.correlation:
            result["correlation"] = (
                self.correlation.to_dict()
                if hasattr(self.correlation, "to_dict")
                else self.correlation.__dict__
            )

        if self.request_id:
            result["request_id"] = self.request_id

        if self.session_id:
            result["session_id"] = self.session_id

        if self.error:
            result["error"] = redact(self.error)

        # Add multi_tenant (serialize if present)
        if self.multi_tenant:
            result["multi_tenant"] = (
                self.multi_tenant.to_dict()
                if hasattr(self.multi_tenant, "to_dict")
                else self.multi_tenant.__dict__
            )

        # Add http_details (serialize if present) — use the sanitized snapshot
        # from ``_serialize_http_details`` so sensitive headers never leak.
        if self.http_details:
            try:
                serialized_http = self._serialize_http_details()
            except WALK_ERRORS:
                # Fail closed: drop the value, keep the event.
                serialized_http = REDACTED
            if serialized_http:
                result["http_details"] = serialized_http

        # Add extra (only if not empty)
        if self.extra:
            result["extra"] = redact(self.extra)

        # Add metadata (only if not empty) — own key, separate from extra
        if self.metadata:
            result["metadata"] = redact(self.metadata)

        # Add color (only if specified)
        if self.color:
            result["color"] = self.color

        if self.event is not None:
            result["event"] = redact(self.event)

        return result

    def __repr__(self) -> str:
        """Repr with credential-like names hidden in the free-form fields."""
        shown = {"extra", "metadata", "error", "event"}
        parts = []
        for f in dataclasses.fields(self):
            value = getattr(self, f.name)
            if f.name in shown:
                value = redact(value)
            parts.append(f"{f.name}={value!r}")
        return f"LogEntry({', '.join(parts)})"

    def to_json(self) -> str:
        """Convert to JSON string"""
        return json.dumps(self.to_dict(), default=str)

    @classmethod
    def create(
        cls, level: LogLevel, message: str, app_name: str = "default", **kwargs: Any
    ) -> "LogEntry":
        """Factory method to create a LogEntry with current timestamp"""
        timestamp = (
            dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat() + "Z"
        )
        user = kwargs.get("user")
        action = kwargs.get("action")
        level_name = kwargs.get("level_name")
        status = kwargs.get("status", "info")
        duration_ms = kwargs.get("duration_ms")
        method = kwargs.get("method", "COMMENT")  # Extract method from kwargs
        extra = kwargs.get("extra", {})
        metadata = kwargs.get("metadata", {})
        color = kwargs.get("color")
        request_id = kwargs.get("request_id")
        session_id = kwargs.get("session_id")
        error = kwargs.get("error")

        if isinstance(error, BaseException):
            error = {"type": type(error).__name__, "message": str(error)}
        elif error is not None and not isinstance(error, dict):
            error = {"message": str(error)}

        entity_obj = LogEntity.from_any(kwargs.get("entity"))

        # Handle correlation - can be dict or Correlation object
        correlation_param = kwargs.get("correlation")
        if isinstance(correlation_param, Correlation):
            correlation_obj = correlation_param
        elif isinstance(correlation_param, dict):
            correlation_obj = Correlation(**correlation_param)
        else:
            correlation_obj = None

        multi_tenant_obj = MultiTenant.from_kwargs(kwargs, user)
        http_details_obj = HTTPDetails.from_kwargs(kwargs)

        if not user and multi_tenant_obj and multi_tenant_obj.user_id:
            user = multi_tenant_obj.user_id

        # Safety net: any kwarg the caller passed that isn't one of the
        # explicitly-handled fields above would otherwise vanish silently
        # (this is what let unrecognized structured context, e.g.
        # document_uid/chunk_index, disappear on the async logging path —
        # see CrewLogger.log()). Fold it into extra (explicit extra={} keys
        # win on collision) so structured context callers clearly intended
        # to log is never lost.
        leftover = {k: v for k, v in kwargs.items() if k not in _RECOGNIZED_KWARGS}
        if leftover:
            extra = {**leftover, **extra}

        return cls(
            timestamp=timestamp,
            level=level,
            app_name=app_name,
            message=message,
            method=method,  # Pass method to constructor
            user=user,
            action=action,
            level_name=level_name,
            entity=entity_obj,
            status=status,
            duration_ms=duration_ms,
            correlation=correlation_obj,
            request_id=request_id,
            session_id=session_id,
            multi_tenant=multi_tenant_obj,
            http_details=http_details_obj,
            extra=extra,
            metadata=metadata,
            color=color,
            error=error,
        )

    def _serialize_http_details(self) -> Optional[Dict[str, Any]]:  # noqa: C901  # flat field-by-field serialiser
        """Serialize HTTP details for logging, filtering sensitive data"""
        if not self.http_details:
            return None

        http_details_dict = {}

        if self.http_details.method:
            http_details_dict["method"] = self.http_details.method

        if self.http_details.url:
            http_details_dict["url"] = _redact_http_url(self.http_details.url)

        if self.http_details.status_code is not None:
            http_details_dict["status_code"] = self.http_details.status_code

        if self.http_details.response_size is not None:
            http_details_dict["response_size"] = self.http_details.response_size

        if self.http_details.headers:
            safe_headers = _redact_headers(self.http_details.headers, drop=True)
            if safe_headers:
                http_details_dict["headers"] = safe_headers

        if self.http_details.params:
            http_details_dict["params"] = redact(self.http_details.params)

        def _truncate_http_body(val: Any, max_len: int) -> Any:
            if val is None:
                return None
            if isinstance(val, str):
                return val if len(val) <= max_len else val[:max_len] + "..."
            if isinstance(val, (dict, list)):
                try:
                    encoded = json.dumps(val, default=str)
                except TypeError:
                    return f"<non-serializable {type(val).__name__}>"
                if len(encoded) <= max_len:
                    return val
                return encoded[:max_len] + "..."
            return val

        # Redact first, truncate second: a cut-off JSON body can no longer be parsed.
        for name, limit in _HTTP_BODY_LIMITS.items():
            body = getattr(self.http_details, name)
            if body is not None:
                http_details_dict[name] = _truncate_http_body(
                    redact_body(body), max_len=limit
                )

        return http_details_dict if http_details_dict else None
