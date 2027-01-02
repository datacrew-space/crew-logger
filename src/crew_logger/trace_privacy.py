"""What a span may carry when it leaves the process: an allow list, applied at export.

Everything not listed is dropped, so an attribute a framework adds later is withheld until
someone allows it. The same rule covers a span's name, attributes, events, links, status,
resource and instrumentation scope, because content can sit in any of them.
"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Optional

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import Link, Status

from .redaction import redact

WITHHELD = "[withheld]"

RUN_PARENT = 1
"""The stand-in parent of a run's first span. It is not a real span and never leaves."""

# The names OpenTelemetry and Langfuse give to facts about a step. OpenTelemetry still marks
# its AI names "Development", so this table is the one place to change them.
SAFE_ATTRIBUTES = frozenset(
    {
        "session.id",
        "error.type",
        "gen_ai.operation.name",
        "gen_ai.provider.name",
        "gen_ai.request.model",
        "gen_ai.request.temperature",
        "gen_ai.request.max_tokens",
        "gen_ai.response.model",
        "gen_ai.response.finish_reasons",
        "gen_ai.response.time_to_first_chunk",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.tool.name",
        "gen_ai.agent.name",
        "langfuse.observation.type",
        "langfuse.observation.level",
        "langfuse.observation.model.name",
        "langfuse.observation.usage_details",
        "langfuse.observation.cost_details",
        "langfuse.observation.completion_start_time",
        "langfuse.trace.name",
        "langfuse.internal.as_root",
        "langfuse.internal.is_app_root",
        "langfuse.environment",
        "langfuse.release",
    }
)
SAFE_RESOURCE = frozenset(
    {
        "service.name",
        "service.version",
        "deployment.environment.name",
        "telemetry.sdk.language",
        "telemetry.sdk.name",
        "telemetry.sdk.version",
    }
)
_JSON_NUMBERS = frozenset(
    {"langfuse.observation.usage_details", "langfuse.observation.cost_details"}
)

_TOKEN = re.compile(r"[A-Za-z0-9._:@+-]{1,128}")
# A model is often "provider/model"; nothing else may hold a slash, which would pass a file path.
_MODEL = re.compile(r"[A-Za-z0-9._:-]{1,64}(/[A-Za-z0-9._:-]{1,64}){0,2}")
_MODEL_NAMES = frozenset(
    {
        "gen_ai.request.model",
        "gen_ai.response.model",
        "langfuse.observation.model.name",
    }
)
_USAGE = re.compile(
    r"(input|output|total|cache|reasoning|prompt|completion)[a-z0-9_]{0,40}"
)
_REASON = re.compile(r"[a-z_]{1,32}")
_KEY_SHAPE = re.compile(
    r"(?i)\b(sk|pk|ghp|gho|ghs|github_pat|xox[a-z]|glpat|akia|eyj)[-_a-z0-9]{12,}"
)
# One or two words: "hunt-turn", "chat gpt-x", "GET /items/{id}". A sentence is not a name.
_NAME = re.compile(r"[\w.:/<>{}@+-]{1,96}( [\w.:/<>{}@+-]{1,96})?")


def _matches(value: Any, pattern: re.Pattern[str]) -> bool:
    return bool(
        isinstance(value, str)
        and pattern.fullmatch(value)
        and not _KEY_SHAPE.search(value)
        and redact(value) == value
    )


def _safe(key: str, value: Any) -> Any:
    """``value`` if it is a number or one identifier, else None.

    A list is refused, because a list of words is a sentence. Finish reasons are the exception.
    """
    if isinstance(value, (bool, int, float)):
        return value
    if key == "gen_ai.response.finish_reasons" and isinstance(value, (list, tuple)):
        fits = len(value) <= 4 and all(_matches(item, _REASON) for item in value)
        return list(value) if fits else None
    return value if _matches(value, _MODEL if key in _MODEL_NAMES else _TOKEN) else None


def _numbers(value: Any) -> Optional[str]:
    """A JSON object of counts, rebuilt from its numbers only."""
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    return json.dumps(
        {
            key: number
            for key, number in parsed.items()
            if _USAGE.fullmatch(key)
            and isinstance(number, (int, float))
            and not isinstance(number, bool)
        }
    )


class PrivacyRule:
    """Decides what leaves. ``allow`` names extra attributes an application vouches for."""

    def __init__(
        self, allow: Iterable[str] = (), *, capture_content: bool = False
    ) -> None:
        self._allowed = SAFE_ATTRIBUTES | frozenset(allow)
        self.capture_content = capture_content

    def attributes(
        self, attributes: Optional[Mapping[str, Any]], names: frozenset[str]
    ) -> dict[str, Any]:
        out = {}
        for key, value in (attributes or {}).items():
            if key not in names:
                continue
            kept = _numbers(value) if key in _JSON_NUMBERS else _safe(key, value)
            if kept is not None:
                out[key] = kept
        return out

    def _content(self, attributes: Optional[Mapping[str, Any]]) -> dict[str, Any]:
        """Everything, with values redacted by name."""
        return dict(redact(dict(attributes or {})))

    @staticmethod
    def _scope(scope: InstrumentationScope) -> InstrumentationScope:
        """The name and version of the library that made the span."""
        version = scope.version if _matches(scope.version, _TOKEN) else None
        return InstrumentationScope(
            scope.name if _matches(scope.name, _TOKEN) else WITHHELD, version
        )

    def apply(self, span: ReadableSpan) -> ReadableSpan:
        scope = span.instrumentation_scope
        if self.capture_content:
            attributes = self._content(span.attributes)
            events: list[Event] = [
                Event(e.name, self._content(e.attributes), e.timestamp)
                for e in span.events
            ]
            status = Status(span.status.status_code, redact(span.status.description))
            name = redact(span.name)
        else:
            attributes = self.attributes(span.attributes, self._allowed)
            events = []
            status = Status(span.status.status_code)
            name = span.name if _matches(span.name, _NAME) else WITHHELD
        return ReadableSpan(
            name=name,
            context=span.context,
            parent=None
            if span.parent and span.parent.span_id == RUN_PARENT
            else span.parent,
            resource=Resource(self.attributes(span.resource.attributes, SAFE_RESOURCE)),
            attributes=attributes,
            events=events,
            links=[Link(link.context) for link in span.links],
            kind=span.kind,
            status=status,
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=self._scope(scope) if scope else None,
        )


class PrivateExporter(SpanExporter):
    """Applies the rule to every span before handing it to the real exporter."""

    def __init__(self, inner: SpanExporter, rule: PrivacyRule) -> None:
        self._inner = inner
        self._rule = rule

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._inner.export([self._rule.apply(span) for span in spans])

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self._inner.force_flush(timeout_millis)
