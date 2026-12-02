"""Backward-compatible entity extraction helper.

.. deprecated::
    ``extract_entity_from_args`` predates the ``EntityExtractor`` port. New code
    should pass ``LogDecoratorConfig(entity_extractor=...)`` using an
    :class:`crew_logger.client.extractors.EntityExtractor` instead of relying on this
    helper. Framework-specific object inspection (previously hard-coded for one
    framework's entities) now lives in the caller's own extractor.
"""

import warnings
from typing import Any, Optional, Tuple

from .client.models import LogEntity


def _extract_entity_id_from_params(kwargs: dict) -> Optional[Tuple[str, str]]:
    """Derive ``(entity_type, entity_id)`` from any ``*_id`` keyword argument.

    Example: ``dataset_id="abc"`` -> ``("dataset", "abc")``.
    """
    for param_name, param_value in kwargs.items():
        if param_name.endswith("_id") and isinstance(param_value, str):
            return param_name[: -len("_id")], param_value
    return None


def extract_entity_from_args(args: Any, kwargs: Any) -> Optional[LogEntity]:
    """Best-effort ``LogEntity`` from a function's positional/keyword arguments.

    .. deprecated::
        Prefer ``LogDecoratorConfig(entity_extractor=...)`` using an
        :class:`crew_logger.client.extractors.EntityExtractor`. This helper performs only
        generic extraction and no longer inspects framework-specific objects.

    Resolution order:

    1. A ``LogEntity`` (or entity ``dict``) passed as ``entity=``.
    2. A ``LogEntity`` passed positionally.
    3. A ``*_id`` keyword argument (e.g. ``dataset_id="abc"`` -> type ``dataset``).

    Args:
        args: The positional arguments of the wrapped call.
        kwargs: The keyword arguments of the wrapped call.

    Returns:
        Optional[LogEntity]: The extracted entity, or ``None`` if none is found.

    Example:
        >>> extract_entity_from_args((), {"entity": {"type": "dataset", "id": "1"}})
        LogEntity(type='dataset', id='1', name=None, additional_info={})
    """
    warnings.warn(
        "extract_entity_from_args is deprecated; pass LogDecoratorConfig("
        "entity_extractor=...) using crew_logger.client.extractors.EntityExtractor instead.",
        DeprecationWarning,
        stacklevel=2,
    )

    kwargs_dict = kwargs if isinstance(kwargs, dict) else {}

    # 1. Explicit entity passed as ``entity=`` (LogEntity or entity dict).
    if "entity" in kwargs_dict:
        try:
            candidate = LogEntity.from_any(kwargs_dict["entity"])
        except TypeError:
            candidate = None
        if candidate:
            return candidate

    # 2. A LogEntity passed positionally.
    for arg in args or ():
        if isinstance(arg, LogEntity):
            return arg

    # 3. Fall back to a ``*_id`` keyword argument.
    result = _extract_entity_id_from_params(kwargs_dict)
    if result:
        entity_type, entity_id = result
        return LogEntity(type=entity_type, id=entity_id)

    return None
