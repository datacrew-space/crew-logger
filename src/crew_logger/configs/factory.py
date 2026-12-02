"""Factory helpers for creating common logger configurations.

The preferred entry point is :func:`build_config`, which composes any set of
handler configs into one logger config. The named ``create_*_config`` helpers
are thin, backward-compatible shims over it for the most common combinations.
"""

from typing import Any, List, Optional

from ..client.enums import LogLevel
from ..client.exceptions import LogConfigError
from .base import LogConfig
from .cloud import DatadogLogConfig, LangSmithLogConfig
from .console import ConsoleLogConfig
from .multi_handler import HandlerConfig, MultiHandlerLogConfig


def _min_level(*levels: LogLevel) -> LogLevel:
    """Return the least-severe level among the provided levels."""
    all_levels = list(LogLevel)
    return min(levels, key=lambda lv: all_levels.index(lv))


def build_config(
    *handlers: LogConfig,
    level: Optional[LogLevel] = None,
    **shared: Any,
) -> LogConfig:
    """Compose one or more handler configs into a single logger config.

    A lone handler is returned unchanged; multiple handlers are wrapped in a
    :class:`MultiHandlerLogConfig`. The global ``level`` defaults to the
    least-severe handler level so no handler is starved of records it wants.

    Args:
        *handlers: One or more ``LogConfig`` instances (console, file, cloud).
        level: Global floor level; defaults to the least-severe handler level.
        **shared: Extra ``LogConfig`` fields for the outer multi-handler config
            (e.g. ``batch_size``, ``flush_interval``, ``correlation_enabled``).

    Returns:
        LogConfig: The lone handler, or a ``MultiHandlerLogConfig`` wrapping all.

    Example:
        >>> cfg = build_config(
        ...     ConsoleLogConfig(pretty_print=True),
        ...     DatadogLogConfig(api_key="..."),
        ...     level=LogLevel.DEBUG,
        ... )
    """
    if not handlers:
        raise LogConfigError("build_config requires at least one handler config")

    if len(handlers) == 1 and not shared and level is None:
        return handlers[0]

    global_level = (
        level if level is not None else _min_level(*[h.level for h in handlers])
    )
    return MultiHandlerLogConfig(
        handlers=[HandlerConfig(type=h.output_mode, config=h) for h in handlers],
        level=global_level,
        **shared,
    )


def _console_cfg(
    level: LogLevel, pretty_print: bool, **kwargs: Any
) -> ConsoleLogConfig:
    return ConsoleLogConfig(level=level, pretty_print=pretty_print, **kwargs)


def _file_cfg(file_path: str, level: LogLevel, **kwargs: Any) -> ConsoleLogConfig:
    return ConsoleLogConfig(
        level=level,
        output_mode="file",
        destination=file_path,
        pretty_print=False,
        **kwargs,
    )


def _datadog_cfg(
    level: LogLevel,
    *,
    api_key: Optional[str],
    app_key: Optional[str],
    site: str,
    service: str,
    env: str,
    **kwargs: Any,
) -> DatadogLogConfig:
    return DatadogLogConfig(
        api_key=api_key,
        app_key=app_key,
        site=site,
        service=service,
        env=env,
        level=level,
        **kwargs,
    )


def create_console_config(
    level: LogLevel = LogLevel.INFO, pretty_print: bool = True, **kwargs: Any
) -> ConsoleLogConfig:
    """Create a simple console configuration."""
    return _console_cfg(level, pretty_print, **kwargs)


def create_file_config(
    file_path: str, level: LogLevel = LogLevel.INFO, **kwargs: Any
) -> ConsoleLogConfig:
    """Create a file configuration."""
    return _file_cfg(file_path, level, **kwargs)


def create_console_file_config(
    file_path: str,
    level: LogLevel = LogLevel.INFO,
    pretty_print: bool = True,
    console_level: Optional[LogLevel] = None,
    file_level: Optional[LogLevel] = None,
    **kwargs: Any,
) -> LogConfig:
    """Create a configuration that logs to both console and file.

    Per-handler levels override the shared ``level`` baseline.
    """
    return build_config(
        _console_cfg(console_level or level, pretty_print, **kwargs),
        _file_cfg(file_path, file_level or level, **kwargs),
        **kwargs,
    )


def create_console_datadog_config(
    datadog_api_key: Optional[str] = None,
    datadog_app_key: Optional[str] = None,
    datadog_site: str = "datadoghq.com",
    datadog_service: str = "crew_logger",
    datadog_env: str = "production",
    level: LogLevel = LogLevel.INFO,
    pretty_print: bool = True,
    console_level: Optional[LogLevel] = None,
    datadog_level: Optional[LogLevel] = None,
    **kwargs: Any,
) -> LogConfig:
    """Create a configuration that logs to both console and Datadog.

    Per-handler levels override the shared ``level`` baseline.
    """
    return build_config(
        _console_cfg(console_level or level, pretty_print, **kwargs),
        _datadog_cfg(
            datadog_level or level,
            api_key=datadog_api_key,
            app_key=datadog_app_key,
            site=datadog_site,
            service=datadog_service,
            env=datadog_env,
            **kwargs,
        ),
        **kwargs,
    )


def create_langsmith_config(
    api_key: Optional[str] = None,
    api_url: Optional[str] = None,
    project_name: str = "crew-logger",
    run_type: str = "tool",
    tags: Optional[List[str]] = None,
    level: LogLevel = LogLevel.INFO,
    **kwargs: Any,
) -> LangSmithLogConfig:
    """Create a single LangSmith logging configuration.

    Args:
        api_key: Explicit LangSmith key. Falls back to env defaults when omitted.
        api_url: Override the LangSmith API endpoint.
        project_name: Destination project shown in LangSmith UI.
        run_type: Logical run type (e.g., ``"tool"`` or ``"chain"``).
        tags: Static tags to apply to every run; defaults to ``["crew-logger"]``.
        level: Minimum log level for buffered entries.
        **kwargs: Additional `LogConfig` overrides (batch size, flush interval, etc.).

    Returns:
        LangSmithLogConfig: Config ready to pass to ``CrewLogger`` or multi-handler factories.
    """
    return LangSmithLogConfig(
        api_key=api_key,
        api_url=api_url,
        project_name=project_name,
        run_type=run_type,
        tags=tags or ["crew-logger"],
        level=level,
        **kwargs,
    )


def create_console_langsmith_config(
    api_key: Optional[str] = None,
    api_url: Optional[str] = None,
    project_name: str = "crew-logger",
    run_type: str = "tool",
    tags: Optional[List[str]] = None,
    level: LogLevel = LogLevel.INFO,
    pretty_print: bool = True,
    **kwargs: Any,
) -> LogConfig:
    """Create a dual console + LangSmith configuration."""
    return build_config(
        _console_cfg(level, pretty_print, **kwargs),
        create_langsmith_config(
            api_key=api_key,
            api_url=api_url,
            project_name=project_name,
            run_type=run_type,
            tags=tags,
            level=level,
            **kwargs,
        ),
        level=level,
        **kwargs,
    )


def create_console_file_langsmith_config(
    file_path: str,
    api_key: Optional[str] = None,
    api_url: Optional[str] = None,
    project_name: str = "crew-logger",
    run_type: str = "tool",
    tags: Optional[List[str]] = None,
    level: LogLevel = LogLevel.INFO,
    pretty_print: bool = True,
    **kwargs: Any,
) -> LogConfig:
    """Create a console + file + LangSmith configuration."""
    return build_config(
        _console_cfg(level, pretty_print, **kwargs),
        _file_cfg(file_path, level, **kwargs),
        create_langsmith_config(
            api_key=api_key,
            api_url=api_url,
            project_name=project_name,
            run_type=run_type,
            tags=tags,
            level=level,
            **kwargs,
        ),
        level=level,
        **kwargs,
    )


def create_console_file_datadog_config(
    file_path: str,
    datadog_api_key: Optional[str] = None,
    datadog_app_key: Optional[str] = None,
    datadog_site: str = "datadoghq.com",
    datadog_service: str = "crew_logger",
    datadog_env: str = "production",
    level: LogLevel = LogLevel.INFO,
    pretty_print: bool = True,
    console_level: Optional[LogLevel] = None,
    file_level: Optional[LogLevel] = None,
    datadog_level: Optional[LogLevel] = None,
    **kwargs: Any,
) -> LogConfig:
    """Create a configuration that logs to console, file, and Datadog.

    Per-handler levels override the shared ``level`` baseline.
    """
    return build_config(
        _console_cfg(console_level or level, pretty_print, **kwargs),
        _file_cfg(file_path, file_level or level, **kwargs),
        _datadog_cfg(
            datadog_level or level,
            api_key=datadog_api_key,
            app_key=datadog_app_key,
            site=datadog_site,
            service=datadog_service,
            env=datadog_env,
            **kwargs,
        ),
        **kwargs,
    )


def create_file_datadog_config(
    file_path: str,
    datadog_api_key: Optional[str] = None,
    datadog_app_key: Optional[str] = None,
    datadog_site: str = "datadoghq.com",
    datadog_service: str = "crew_logger",
    datadog_env: str = "production",
    level: LogLevel = LogLevel.INFO,
    file_level: Optional[LogLevel] = None,
    datadog_level: Optional[LogLevel] = None,
    **kwargs: Any,
) -> LogConfig:
    """Create a configuration that logs to file and Datadog.

    Per-handler levels override the shared ``level`` baseline.
    """
    return build_config(
        _file_cfg(file_path, file_level or level, **kwargs),
        _datadog_cfg(
            datadog_level or level,
            api_key=datadog_api_key,
            app_key=datadog_app_key,
            site=datadog_site,
            service=datadog_service,
            env=datadog_env,
            **kwargs,
        ),
        **kwargs,
    )
