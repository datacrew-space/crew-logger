"""PROTOTYPE of ADR 0001: runs and steps of an agent, as OpenTelemetry spans.

    configure_tracing(TracingConfig.from_environ())   # does nothing when not configured
    with trace_run("answer-question", session_id=conversation_id):
        with trace_step("search", kind="tool"):
            ...

Inside a run every log line and notification carries the run's trace id and the running
step's span id, and an ``LLMCall`` is recorded as a step as well as a log line. Only spans
that belong to a run are exported, each one through :mod:`crew_logger.trace_privacy`.
When a run fails its trace id stays set, so the ``except`` that reports it names its trace.
"""

import base64
import importlib.util
import os
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Literal, Optional
from urllib.parse import urlsplit

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import ReadableSpan, Span, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.trace import (
    NonRecordingSpan,
    SpanContext,
    Status,
    StatusCode,
    TraceFlags,
    format_span_id,
    format_trace_id,
)

from . import trace_backend
from .client.models import correlation_manager
from .trace_privacy import RUN_PARENT, PrivacyRule, PrivateExporter

# Langfuse is the application's dependency, not ours.
HAS_LANGFUSE = importlib.util.find_spec("langfuse") is not None
if HAS_LANGFUSE:
    from . import tracing_langfuse

Kind = Literal["agent", "chain", "tool", "llm", "retriever", "step"]
_LANGFUSE_KIND = {"llm": "generation", "step": "span"}
_TRACER = "crew_logger.tracing"


class TracingConfigError(ValueError):
    """Tracing is on but not configured well enough to start."""


@dataclass(frozen=True)
class TracingConfig:
    endpoint: str
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    service_name: str = "unknown_service"
    capture_content: bool = False
    allow: frozenset[str] = frozenset()
    """Attribute names the application vouches for, such as ``stage``. Values must still be
    numbers or short identifiers."""
    langfuse_client: Optional[Mapping[str, str]] = field(default=None, repr=False)
    """How to open a Langfuse client, set by :meth:`langfuse`."""

    def __post_init__(self) -> None:
        parts = urlsplit(self.endpoint)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username
        ):
            # The address is not quoted: it can carry a credential.
            raise TracingConfigError(
                "the trace endpoint must be an http(s) URL with no user"
            )

    @classmethod
    def langfuse(
        cls, host: str, public_key: str, secret_key: str, **options: Any
    ) -> "TracingConfig":
        if not (host and public_key and secret_key):
            raise TracingConfigError(
                "Langfuse tracing needs a host, a public key and a secret key; there is no default host"
            )
        basic = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
        return cls(
            endpoint=f"{host.rstrip('/')}/api/public/otel/v1/traces",
            headers={
                "Authorization": f"Basic {basic}",
                "x-langfuse-ingestion-version": "4",
            },
            langfuse_client={
                "base_url": host,
                "public_key": public_key,
                "secret_key": secret_key,
            },
            **options,
        )

    @classmethod
    def from_environ(
        cls, environ: Optional[Mapping[str, str]] = None, **options: Any
    ) -> Optional["TracingConfig"]:
        """From LANGFUSE_HOST, LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY. None if none is set."""
        env = os.environ if environ is None else environ
        found = [
            env.get(name, "").strip()
            for name in ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")
        ]
        return cls.langfuse(*found, **options) if any(found) else None


@dataclass(frozen=True)
class _Run:
    """One run owns one trace."""

    session_id: Optional[str]
    trace_id: int

    def owns(self, span: trace.Span) -> bool:
        """False for a span of another trace, such as a request a tool made in this process."""
        return span.get_span_context().trace_id == self.trace_id


_run: ContextVar[Optional[_Run]] = ContextVar("crew_logger_run", default=None)


def to_trace_id(value: Optional[str]) -> int:
    """``value`` as a 128-bit trace id: a UUID or 32 hex characters as they are, else hashed."""
    try:
        number = uuid.UUID(value).int if value else 0
    except ValueError:
        number = uuid.uuid5(uuid.NAMESPACE_OID, str(value)).int
    return number or uuid.uuid4().int


class _RunSpans(BatchSpanProcessor):
    """Exports the spans that start inside a run, each with the run's session id."""

    def __init__(self, exporter: SpanExporter, *, immediate: bool = False) -> None:
        super().__init__(exporter)
        self._now = SimpleSpanProcessor(exporter) if immediate else None
        self._ours: set[int] = set()
        self._closed = False

    def on_start(self, span: Span, parent_context: Optional[Context] = None) -> None:
        run = _run.get()
        if run is None or span.context is None or self._closed:
            return
        if not run.owns(span):
            return
        self._ours.add(span.context.span_id)
        if run.session_id:
            span.set_attribute("session.id", run.session_id)
        super().on_start(span, parent_context)

    def close(self) -> None:
        """Send what is waiting and take no more. OpenTelemetry cannot remove a processor."""
        self._closed = True
        self.force_flush(5_000)
        self.shutdown()

    def on_end(self, span: ReadableSpan) -> None:
        if span.context is None or span.context.span_id not in self._ours:
            return
        self._ours.discard(span.context.span_id)
        (self._now.on_end if self._now else super().on_end)(span)


def _ids(span: trace.Span) -> trace_backend.StepIds:
    ids = span.get_span_context()
    parent = getattr(span, "parent", None)
    return (
        format_trace_id(ids.trace_id),
        format_span_id(ids.span_id),
        format_span_id(parent.span_id)
        if parent and parent.span_id != RUN_PARENT
        else None,
    )


class _ModelStep:
    def __init__(self, span: trace.Span) -> None:
        self._span = span
        self.ids = _ids(span)

    def finish(self, fields: Mapping[str, Any], error_type: Optional[str]) -> None:
        names = {
            "model_requested": "gen_ai.request.model",
            "model_resolved": "gen_ai.response.model",
            "max_tokens": "gen_ai.request.max_tokens",
            "temperature": "gen_ai.request.temperature",
            "prompt_tokens": "gen_ai.usage.input_tokens",
            "completion_tokens": "gen_ai.usage.output_tokens",
        }
        for key, name in names.items():
            if key in fields:
                self._span.set_attribute(name, fields[key])
        if "finish_reason" in fields:
            self._span.set_attribute(
                "gen_ai.response.finish_reasons", [fields["finish_reason"]]
            )
        if error_type:
            _fail(self._span, error_type)
        self._span.end()


class Tracing:
    """A configured destination. ``provider`` is there for frameworks that want to join in."""

    def __init__(
        self, provider: TracerProvider, rule: PrivacyRule, processor: _RunSpans
    ) -> None:
        self.provider = provider
        self._processor = processor
        self.rule = rule
        self._tracer = provider.get_tracer(_TRACER)

    def start(
        self, name: str, kind: Kind, *, trace_id: Optional[int] = None
    ) -> trace.Span:
        """A step under the running one, or the first step of the trace ``trace_id``.

        OpenTelemetry takes a trace id only from a parent or from the provider, and the
        provider may be the application's. So the first step gets a stand-in parent, which
        the exporter removes.
        """
        first = None
        if trace_id is not None:
            context = SpanContext(
                trace_id, RUN_PARENT, False, TraceFlags(TraceFlags.SAMPLED)
            )
            first = trace.set_span_in_context(NonRecordingSpan(context), Context())
        return self._tracer.start_span(
            name,
            context=first,
            attributes={"langfuse.observation.type": _LANGFUSE_KIND.get(kind, kind)},
        )

    # -- trace_backend.TraceBackend --------------------------------------------------

    def current_ids(self) -> Optional[trace_backend.StepIds]:
        run, span = _run.get(), trace.get_current_span()
        return _ids(span) if run and run.owns(span) else None

    def start_model_step(self, endpoint: str) -> Optional[_ModelStep]:
        run = _run.get()
        if run is None or not run.owns(trace.get_current_span()):
            return None
        return _ModelStep(self.start(endpoint, "llm"))

    def flush(self, timeout_millis: int = 5_000) -> bool:
        return self.provider.force_flush(timeout_millis)

    def close(self) -> None:
        self._processor.close()


_tracing: Optional[Tracing] = None


def configure_tracing(
    config: Optional[TracingConfig],
    *,
    provider: Optional[TracerProvider] = None,
    exporter: Optional[SpanExporter] = None,
) -> Optional[Tracing]:
    """Start sending traces, or do nothing when ``config`` is None.

    An application that already set an OpenTelemetry provider, or passes one, keeps it: this
    adds one more destination. When Langfuse is installed its client is set up here too, so
    its framework callbacks write into these traces. ``exporter`` replaces the HTTP
    exporter and sends at once (for tests).
    """
    global _tracing
    if config is None:
        if _tracing:
            _tracing.close()
        _tracing = None
        trace_backend.set_backend(None)
        return None
    rule = PrivacyRule(config.allow, capture_content=config.capture_content)
    target = exporter or OTLPSpanExporter(
        endpoint=config.endpoint, headers=dict(config.headers), timeout=5
    )
    existing = provider or trace.get_tracer_provider()
    if isinstance(existing, TracerProvider):
        provider = existing
    else:
        provider = TracerProvider(
            resource=Resource.create({SERVICE_NAME: config.service_name}),
        )
        trace.set_tracer_provider(provider)
    if config.langfuse_client and HAS_LANGFUSE:
        # Without this, its callback would open a client of its own that exports everything.
        tracing_langfuse.connect(
            provider, config.capture_content, **config.langfuse_client
        )
    # Only now, so that a refusal above leaves the running set-up as it was.
    if _tracing:
        _tracing.close()
    processor = _RunSpans(PrivateExporter(target, rule), immediate=exporter is not None)
    provider.add_span_processor(processor)
    _tracing = Tracing(provider, rule, processor)
    trace_backend.set_backend(_tracing)
    return _tracing


def _fail(span: trace.Span, error_type: str) -> None:
    span.set_attribute("error.type", error_type)
    span.set_attribute("langfuse.observation.level", "ERROR")
    span.set_status(Status(StatusCode.ERROR))


class Step:
    """The running step. Every method does nothing when tracing is off."""

    def __init__(self, span: Optional[trace.Span], content: bool) -> None:
        self._span = span
        self._content = content

    def set(self, **attributes: Any) -> None:
        """Facts about the step. A name leaves only if ``TracingConfig.allow`` lists it."""
        if self._span:
            self._span.set_attributes(attributes)

    def set_usage(
        self,
        input_tokens: Optional[int] = None,
        output_tokens: Optional[int] = None,
        model: Optional[str] = None,
    ) -> None:
        found = {
            "gen_ai.usage.input_tokens": input_tokens,
            "gen_ai.usage.output_tokens": output_tokens,
            "gen_ai.request.model": model,
        }
        self.set(**{k: v for k, v in found.items() if v is not None})

    def set_content(self, input: Any = None, output: Any = None) -> None:
        """Text that is kept only when the application turned ``capture_content`` on."""
        if self._content:
            found = {
                "langfuse.observation.input": input,
                "langfuse.observation.output": output,
            }
            self.set(**{k: str(v) for k, v in found.items() if v is not None})


def _restore(var: ContextVar[Any], token: Token[Any]) -> None:
    try:
        var.reset(token)
    except ValueError:
        # An async generator that was closed from another task: this is that task's own
        # context, which never held our value.
        return


@contextmanager
def trace_step(name: str, *, kind: Kind = "step") -> Iterator[Step]:
    """One timed step of the running run. Outside a run, or with tracing off, it does nothing."""
    with _step(name, kind) as step:
        yield step


@contextmanager
def _step(name: str, kind: Kind, trace_id: Optional[int] = None) -> Iterator[Step]:
    tracing = _tracing if _run.get() is not None else None
    if tracing is None:
        yield Step(None, False)
        return
    span = tracing.start(name, kind, trace_id=trace_id)
    # An exception's text can quote a prompt, so OpenTelemetry must not record it itself.
    with trace.use_span(
        span, end_on_exit=True, record_exception=False, set_status_on_exception=False
    ):
        try:
            yield Step(span, tracing.rule.capture_content)
        except BaseException as error:
            if not isinstance(error, GeneratorExit):
                _fail(span, type(error).__name__)
            raise


@contextmanager
def trace_run(
    name: str, *, session_id: Optional[str] = None, kind: Kind = "agent"
) -> Iterator[Step]:
    """One run of an agent: a new trace, or part of the request's trace inside a request.

    With tracing off the ids are still set, so the run's log lines share a trace id. In a
    request, and after a failure, the trace id outlives the run: what is logged or notified
    next is about this trace. The next run or request replaces it. The session id never
    outlives the run, because the worker's next job may be another customer's.
    """
    ids, outer = correlation_manager, _run.get()
    in_request = ids.request_id_var.get() and ids.trace_id_var.get()
    trace_id = outer.trace_id if outer else to_trace_id(in_request or None)
    session = (
        session_id or (outer.session_id if outer else None) or ids.session_id_var.get()
    )
    run = _run.set(_Run(session, trace_id))
    tokens: list[tuple[ContextVar[Any], Token[Any]]] = [
        (ids.trace_id_var, ids.trace_id_var.set(format_trace_id(trace_id))),
        (ids.session_id_var, ids.session_id_var.set(session)),
    ]
    keep_trace = bool(in_request)
    try:
        with _step(name, kind, None if outer else trace_id) as step:
            yield step
    except GeneratorExit:
        raise
    except BaseException:
        if not outer and not in_request:
            keep_trace = True
            ids.failed_trace_id_var.set(format_trace_id(trace_id))
        raise
    finally:
        _restore(_run, run)
        for var, token in tokens[1:] if keep_trace else tokens:
            _restore(var, token)
