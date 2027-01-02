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

_TOKEN = re.compile(r"[A-Za-z0-9._:/@+-]{1,128}")
# One or two words: "hunt-turn", "chat gpt-x", "GET /items/{id}". A sentence is not a name.
_NAME = re.compile(r"[\w.:/<>{}@+-]{1,96}( [\w.:/<>{}@+-]{1,96})?")


def _token(value: Any) -> Any:
    """``value`` if it is a number or an identifier, else None. Free text is neither."""
    if isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if _TOKEN.fullmatch(value) and redact(value) == value else None
    if isinstance(value, Sequence):
        kept = [_token(item) for item in value]
        return None if None in kept else kept
    return None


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
            if _TOKEN.fullmatch(key)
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
            kept = _numbers(value) if key in _JSON_NUMBERS else _token(value)
            if kept is not None:
                out[key] = kept
        return out

    def _content(self, attributes: Optional[Mapping[str, Any]]) -> dict[str, Any]:
        """Everything, with values redacted by name."""
        return dict(redact(dict(attributes or {})))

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
            name = span.name if _NAME.fullmatch(span.name) else WITHHELD
        return ReadableSpan(
            name=name,
            context=span.context,
            parent=span.parent,
            resource=Resource(
                self.attributes(span.resource.attributes, SAFE_RESOURCE)
            ),
            attributes=attributes,
            events=events,
            links=[Link(link.context) for link in span.links],
            kind=span.kind,
            status=status,
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=InstrumentationScope(scope.name, scope.version)
            if scope
            else None,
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
