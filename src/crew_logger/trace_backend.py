"""The seam between logging and agent tracing. Nothing here needs OpenTelemetry.

``crew_logger.tracing`` (the ``tracing`` extra) registers a backend. The logger asks it
which step is running, and ``LLMCall`` asks it to record a model call as a step. With no
backend registered both answer None and logging behaves exactly as it did before.
"""

from typing import Any, Mapping, Optional, Protocol


class ModelStep(Protocol):
    """A model call being traced."""

    def finish(self, fields: Mapping[str, Any], error_type: Optional[str]) -> None:
        """End the step with the call's safe scalars (``metadata["llm"]``)."""


class TraceBackend(Protocol):
    def current_ids(self) -> Optional[tuple[str, str, Optional[str]]]:
        """The running step's trace id, span id and parent span id, or None outside a run."""

    def start_model_step(self, endpoint: str) -> Optional[ModelStep]:
        """Start a model step under the running step, or None outside a run."""


_backend: Optional[TraceBackend] = None


def set_backend(backend: Optional[TraceBackend]) -> None:
    global _backend  # noqa: PLW0603 - one process, one trace destination
    _backend = backend


def current_ids() -> Optional[tuple[str, str, Optional[str]]]:
    return _backend.current_ids() if _backend else None


def start_model_step(endpoint: str) -> Optional[ModelStep]:
    return _backend.start_model_step(endpoint) if _backend else None
