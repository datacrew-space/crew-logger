"""PROTOTYPE of ADR 0001: let Langfuse's own framework callbacks join our traces.

Needs ``langfuse`` installed by the application. Its client normally exports spans itself,
past our privacy rule. Here it only creates them: our processor is the one that exports.
"""

import os

from langfuse import Langfuse

from .tracing import Tracing

MEDIA_SWITCH = "LANGFUSE_MEDIA_UPLOAD_ENABLED"


def connect_langfuse(
    tracing: Tracing,
    *,
    host: str,
    public_key: str | None = None,
    secret_key: str | None = None,
) -> Langfuse:
    """Register a Langfuse client whose callbacks write into ``tracing``.

    Without keys here, Langfuse reads its own from the environment.

    Langfuse uploads images and files it finds in a prompt through a separate API, while
    the span is being written. No export rule sees that, so it is switched off here unless
    the application captures content.
    """
    if not tracing.rule.capture_content:
        os.environ[MEDIA_SWITCH] = "false"
    return Langfuse(
        base_url=host,
        public_key=public_key,
        secret_key=secret_key,
        tracer_provider=tracing.provider,
        should_export_span=lambda _span: False,
    )
