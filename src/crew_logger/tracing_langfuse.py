"""PROTOTYPE of ADR 0001: let Langfuse's own framework callbacks join our traces.

Imported only when the application installed ``langfuse``. Its client normally exports spans
itself, past our privacy rule. Here it only creates them: our processor is what exports.
"""

import os

from langfuse import Langfuse
from langfuse._client.resource_manager import LangfuseResourceManager
from opentelemetry.sdk.trace import TracerProvider

MEDIA_SWITCH = "LANGFUSE_MEDIA_UPLOAD_ENABLED"

_opened: dict[str, tuple[TracerProvider, bool]] = {}


class LangfuseClientError(RuntimeError):
    """Langfuse already has a client that would send more than the configuration allows."""


def connect(
    provider: TracerProvider,
    capture_content: bool,
    *,
    base_url: str,
    public_key: str,
    secret_key: str,
) -> None:
    """Open the one Langfuse client for this key, writing into ``provider``.

    Langfuse keeps the first client made for a key and ignores the settings of a later one,
    so a client made elsewhere would go on exporting raw content. That is refused.

    It also uploads images and files it finds in a prompt through a separate API, while the
    span is being written. No export rule sees that, so it is off unless content is captured.
    """
    # Langfuse has no public way to ask whether a key already has a client.
    if public_key in LangfuseResourceManager._instances:
        if _opened.get(public_key) == (provider, capture_content):
            return
        raise LangfuseClientError(
            "Langfuse already has a client for this key with other settings. Let"
            " configure_tracing open it first, and restart to change what is captured"
        )
    if not capture_content:
        os.environ[MEDIA_SWITCH] = "false"
    Langfuse(
        base_url=base_url,
        public_key=public_key,
        secret_key=secret_key,
        tracer_provider=provider,
        should_export_span=lambda _span: False,
    )
    _opened[public_key] = (provider, capture_content)
