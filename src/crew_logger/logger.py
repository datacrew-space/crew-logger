"""
CrewLogger - Enhanced Structured Logging System

This is the main logger implementation that provides structured logging
with support for multiple handlers, correlation tracking, and cloud integrations.

The CrewLogger class is the primary entry point for logging operations. It supports:
- Async logging methods (debug, info, warning, error, critical)
- Multiple output handlers (console, file, cloud)
- Automatic buffering and flushing
- Correlation tracking for distributed tracing

Example:
    >>> import asyncio
    >>> from crew_logger import CrewLogger, ConsoleLogConfig, LogLevel
    >>>
    >>> async def main():
    ...     config = ConsoleLogConfig(level=LogLevel.INFO)
    ...     logger = CrewLogger(config, "my_app")
    ...     await logger.info("Application started")
    ...     await logger.close()
    >>>
    >>> asyncio.run(main())

Note:
    All logging methods are async and must be awaited. Always call
    logger.close() when shutting down to ensure all buffered logs are flushed.
"""

import asyncio
import atexit
import contextlib
import contextvars
import dataclasses
import os
import sys
import threading
import time
import traceback
import weakref
from asyncio import Task
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Set

from . import trace_links
from .client.enums import LogLevel
from .client.exceptions import LogConfigError, LogEventError
from .client.models import LogEntry, correlation_manager
from .configs.base import LogConfig, check_trace_url
from .configs.console import ConsoleLogConfig
from .configs.multi_handler import HandlerConfig, MultiHandlerLogConfig
from .events import Event, Log, Notification
from .handlers.base import LogHandler
from .handlers.cloud.aws import AWSCloudWatchHandler
from .handlers.cloud.azure import AzureLogAnalyticsHandler
from .handlers.cloud.datadog import DatadogHandler
from .handlers.cloud.gcp import GCPLoggingHandler
from .handlers.cloud.langsmith import LangSmithHandler
from .handlers.console import ConsoleHandler
from .handlers.file import FileHandler
from .redaction import redact


class CrewLogger:
    """
    Enhanced logger with structured logging and multiple handlers.

    The main logger class for crew-logger that provides async-first structured
    logging with support for multiple output handlers, correlation tracking,
    and automatic buffering.

    Args:
        config: Configuration object (ConsoleLogConfig, DatadogLogConfig, etc.)
        app_name: Name of the application for log identification

    Attributes:
        config: The logger configuration
        app_name: Application name used in logs
        handlers: List of active log handlers
        buffer: Buffer for pending log entries
        correlation_manager: Manager for distributed tracing

    Example:
        >>> import asyncio
        >>> from crew_logger import CrewLogger, ConsoleLogConfig, LogLevel
        >>>
        >>> async def main():
        ...     config = ConsoleLogConfig(level=LogLevel.INFO)
        ...     logger = CrewLogger(config, "my_app")
        ...
        ...     await logger.info("Hello, world!")
        ...     await logger.info("User logged in", user="alice@example.com")
        ...     await logger.error("Something failed", extra={"code": 500})
        ...
        ...     await logger.close()
        >>>
        >>> asyncio.run(main())

    Note:
        - The level methods are async and must be awaited; ``await`` only buffers
          the entry. The ``*_sync`` variants write to console and file before they
          return (see ``docs/usage.md``, "When is a line written?")
        - Always call close() to flush buffered logs before shutdown
        - Use start_request()/end_request() for request lifecycle tracking
    """

    def __init__(self, config: LogConfig, app_name: str):
        """
        Initialize the CrewLogger with configuration and app name.

        Args:
            config: A LogConfig instance (ConsoleLogConfig, DatadogLogConfig, etc.)
                that defines the logging behavior and output destinations.
            app_name: Name of the application, used as a prefix in log entries
                for identification in multi-service environments.

        Raises:
            LogConfigError: If the configuration is invalid.
            LogTraceURLError: If ``config.trace_url`` is not a usable template.

        Example:
            >>> from crew_logger import CrewLogger, ConsoleLogConfig, LogLevel
            >>> config = ConsoleLogConfig(level=LogLevel.DEBUG, pretty_print=True)
            >>> logger = CrewLogger(config, "my_service")

        Note:
            The logger attempts to start a background flush task if an event loop
            is running. If not, the task starts on the first log call.
        """
        # Again here: a config subclass's own __post_init__ may not call super().
        check_trace_url(config.trace_url)
        self.config = config
        self.app_name = app_name
        self.handlers: List[LogHandler] = []
        self.buffer: List[LogEntry] = []
        self.correlation_manager = correlation_manager
        self.flush_task: Optional[Task[None]] = None
        # Strong references to sync-method writes scheduled on a running loop.
        # asyncio keeps only weak references to tasks, so without this a write
        # can be garbage-collected before it runs.
        self._pending_sync_tasks: Set[Task[Any]] = set()
        # Entries already handed to the inline (console, file) handlers and still
        # waiting for the deferred (network) handlers. Guarded by ``_lock`` with
        # ``buffer``. See ``_drain_to_inline`` and ``_send_deferred``.
        # One FIFO per deferred handler, so a cancelled or failed send puts back
        # exactly what that handler did not get (no duplicates to the others).
        self._deferred: Dict[LogHandler, List[LogEntry]] = {}
        # Guards ``buffer`` and ``_deferred`` only. Held for list operations,
        # never across a write and never across an await.
        self._lock = threading.RLock()
        # Serialises writes to the inline handlers (console, file), so threads
        # cannot interleave or reorder lines. Taken outside ``_lock``. Held for
        # the duration of a write, on the caller's thread for ``*_sync`` calls
        # and on the writer thread for awaited ones.
        self._io_lock = threading.RLock()
        # Entries whose awaiting caller was cancelled or timed out before the
        # writer got to them. They are still written, but only this many are kept
        # (``max_buffer_size``) while the writer is stalled. Guarded by ``_lock``.
        self._abandoned: List[LogEntry] = []
        # Entries dropped from ``_abandoned`` over the logger's life.
        self.dropped_entries = 0
        # The writer hop that has been submitted but has not yet taken the buffer,
        # with its loop. Awaits that arrive meanwhile wait on it instead of
        # submitting their own. Guarded by ``_lock``.
        self._queued_drain: Optional[tuple[Any, Future[Any]]] = None
        # Entries whose awaiting caller still wants a verdict, and the subset of
        # those an inline handler did not write. Both are ids of live entries, so
        # each await learns about its own line only. Guarded by ``_lock``.
        self._awaited: Set[int] = set()
        self._failed: Set[int] = set()
        # Single thread that writes awaited entries, so a slow stdout or disk
        # never blocks the event loop. Created on first use.
        self._writer: Optional[ThreadPoolExecutor] = None
        # One asyncio.Lock per loop keeps deferred batches in order when flushes
        # overlap. Keyed weakly so a closed loop does not leak.
        self._send_locks: weakref.WeakKeyDictionary[Any, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )
        _LIVE_LOGGERS.add(self)

        # Validate configuration
        config.validate_config()

        # Initialize handlers based on config
        self._setup_handlers()

        # Try to start background flush task if event loop is available
        # No event loop: the task is started by the first log call made on a loop.
        self._ensure_flush_task()

    def _setup_handlers(self) -> None:
        """
        Setup handlers based on configuration.

        Initializes the appropriate log handlers (console, file, cloud) based
        on the configuration provided to the logger. Never raises: a handler
        that fails to construct (e.g. a FileHandler pointed at an unwritable
        path, or a misconfigured cloud provider) is skipped with a warning on
        stderr instead of raising out of __init__ and crashing the whole app.
        A logging backend misconfiguration must never take the caller down.
        """
        # Get handler configurations from the config
        handler_configs = self.config.get_handler_configs()

        for handler_config in handler_configs:
            handler_type = handler_config["type"]
            config = handler_config["config"]
            cloud_config = handler_config.get("cloud_config")

            try:
                if handler_type == "console":
                    self.handlers.append(ConsoleHandler(config))
                elif handler_type == "file":
                    self.handlers.append(FileHandler(config))
                elif handler_type == "cloud":
                    if cloud_config:
                        cloud_provider = cloud_config.get("cloud_provider")
                        if cloud_provider == "datadog":
                            self.handlers.append(DatadogHandler(config))
                        elif cloud_provider == "aws":
                            self.handlers.append(AWSCloudWatchHandler(config))
                        elif cloud_provider == "gcp":
                            self.handlers.append(GCPLoggingHandler(config))
                        elif cloud_provider == "azure":
                            self.handlers.append(AzureLogAnalyticsHandler(config))
                        elif cloud_provider == "langsmith":
                            self.handlers.append(LangSmithHandler(config))
                        else:
                            raise LogConfigError(
                                f"Unknown cloud provider: {cloud_provider}"
                            )
                    else:
                        raise LogConfigError("Cloud handler missing cloud_config")
                else:
                    raise LogConfigError(f"Unknown handler type: {handler_type}")
            except Exception as e:  # noqa: BLE001
                print(  # noqa: T201  # last resort: the logger itself failed
                    f"[crew_logger.logger] failed to initialize '{handler_type}' log "
                    f"handler, continuing without it: {e}",
                    file=sys.stderr,
                )

    def _start_flush_task(self) -> None:
        """
        Start the background flush task.

        Creates an asyncio task that periodically flushes buffered log entries
        to all handlers based on the configured flush_interval.
        """
        if self.flush_task is None:
            self.flush_task = asyncio.create_task(self._periodic_flush())

    def _ensure_flush_task(self) -> None:
        """Make sure the interval flush is running on the current loop, if any.

        Replaces a task that is finished or whose loop has been closed (a logger
        built under one ``asyncio.run`` and used under the next would otherwise
        never flush on the interval again). A task on another live loop is left
        alone.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = self.flush_task
        if task is not None and not task.done() and not task.get_loop().is_closed():
            return
        self.flush_task = loop.create_task(self._periodic_flush())

    def _build_error_payload(self, context: Dict[str, Any]) -> Optional[Dict[str, Any]]:  # noqa: C901  # flat exception-shape branch table
        """Build structured error payload from exc_info/error inputs."""
        error_payload: Dict[str, Any] = {}
        error_value = context.pop("error", None)
        exception_value = context.pop("exception", None)
        exc_info = context.pop("exc_info", None)

        if isinstance(error_value, dict):
            error_payload.update(error_value)
        elif isinstance(error_value, BaseException):
            error_payload["type"] = type(error_value).__name__
            error_payload["message"] = str(error_value)
        elif error_value is not None:
            error_payload["message"] = str(error_value)

        if isinstance(exception_value, BaseException):
            error_payload.setdefault("type", type(exception_value).__name__)
            error_payload.setdefault("message", str(exception_value))
            if self.config.include_traceback:
                error_payload["stack"] = "".join(
                    traceback.format_exception(
                        type(exception_value),
                        exception_value,
                        exception_value.__traceback__,
                    )
                )

        if exc_info:
            info_tuple = None
            if exc_info is True:
                info_tuple = sys.exc_info()
            elif isinstance(exc_info, BaseException):
                info_tuple = (type(exc_info), exc_info, exc_info.__traceback__)
            elif isinstance(exc_info, tuple):
                info_tuple = exc_info

            if info_tuple and info_tuple[0] is not None:
                error_payload.setdefault("type", info_tuple[0].__name__)
                if info_tuple[1] is not None:
                    error_payload.setdefault("message", str(info_tuple[1]))
                if self.config.include_traceback:
                    error_payload["stack"] = "".join(
                        traceback.format_exception(*info_tuple)
                    )

        return error_payload or None

    def _make_entry(
        self, level: LogLevel, message: str, context: Dict[str, Any]
    ) -> Optional[LogEntry]:
        """Build the entry for one call, or return None if every handler filters it.

        Synchronous on purpose: both the async methods and the ``*_sync`` methods
        use it, so they build identical entries (correlation, error payload,
        app name, unrecognised kwargs in ``extra``).
        """
        # Use the least-severe handler level as the floor so handlers
        # configured to DEBUG are not starved by a higher global config.level.
        min_handler_level = min(
            (h.config.level for h in self.handlers),
            key=lambda lv: list(LogLevel).index(lv),
            default=self.config.level,
        )
        if not min_handler_level.should_log(level):
            return None

        # Normalize error details (exc_info / error / exception)
        error_payload = self._build_error_payload(context)
        if error_payload:
            context["error"] = error_payload

        correlation = context.get("correlation")
        if self.config.correlation_enabled and correlation is None:
            correlation = self.correlation_manager.get_or_create_correlation()

        request_id = context.get("request_id")
        session_id = context.get("session_id")
        if self.config.correlation_enabled:
            request_id = request_id or self.correlation_manager.request_id_var.get()
            session_id = session_id or self.correlation_manager.session_id_var.get()

        # Both app-name spellings are honoured, explicit `app_name=` winning
        # over the legacy `logger=` override. Restored from the released 1.4.0
        # behaviour: the refactor that introduced the keyword-by-keyword
        # `LogEntry.create(...)` below derived the name from `logger=` alone,
        # which silently dropped `app_name=` — a caller passing it got the
        # default and no error. Verified against the deployed 1.4.0 in
        # a downstream consumer, which pops both and prefers the explicit one.
        app_name = (
            context.get("app_name")
            or context.get("logger")
            or f"crew_logger.{self.app_name}"
        )

        # Keys the keyword-by-keyword call below consumes explicitly. Anything
        # else a caller passed is UNRECOGNISED context and belongs in `extra` —
        # `logger.info("processing", document_uid="doc-1")` must reach the entry.
        #
        # Restored after a regression. The retired
        # `LogEntry.create(..., **context)` line carried this by splatting the
        # whole dict; a later change deleted that line to fix a NameError and the explicit
        # call below never replaced the forwarding. Two tests in
        # test_schema_hardening.py caught it — `extra` silently lost every loose
        # kwarg, and `metadata=` was dropped entirely, since the explicit call
        # never named it. Callers log with kwargs like `document_uid=` throughout,
        # so this would have emptied log context on the next deploy.
        named_fields = {
            "logger",
            "app_name",
            "user",
            "action",
            "level_name",
            "entity",
            "status",
            "duration_ms",
            "multi_tenant",
            "http_details",
            "extra",
            "color",
            "error",
            "metadata",
            "correlation",
            "request_id",
            "session_id",
        }
        passthrough = {k: v for k, v in context.items() if k not in named_fields}
        merged_extra = {**(context.get("extra") or {}), **passthrough}

        # Create log entry
        return LogEntry.create(
            level=level,
            message=message,
            app_name=app_name,
            user=context.get("user"),
            action=context.get("action"),
            level_name=context.get("level_name"),
            entity=context.get("entity"),
            status=context.get("status", "info"),
            duration_ms=context.get("duration_ms"),
            request_id=request_id,
            session_id=session_id,
            correlation=correlation,
            multi_tenant=context.get("multi_tenant"),
            http_details=context.get("http_details"),
            extra=merged_extra,
            metadata=context.get("metadata"),
            color=context.get("color"),
            error=context.get("error"),
        )

    def _make_event_entry[E: Event](self, event: E) -> tuple[E, LogEntry]:
        """Complete ``event`` from the logger and correlation, and build its entry.

        The entry takes its message and status from the serialised (redacted) Event,
        and redacts the values it copies from the Event itself.
        """
        if not isinstance(event, Event):
            raise LogEventError(f"emit takes an Event, not {type(event).__name__}")

        correlation = request_id = session_id = None
        if self.config.correlation_enabled:
            correlation = self.correlation_manager.get_or_create_correlation()
            request_id = self.correlation_manager.request_id_var.get()
            session_id = self.correlation_manager.session_id_var.get()

        defaults = {
            "app": self.app_name,
            "trace_id": correlation.trace_id if correlation else None,
            "session_id": session_id,
        }
        update = {k: v for k, v in defaults.items() if getattr(event, k) is None}
        if isinstance(event, Notification):
            # Whoever is told must be able to find the process that told them.
            trace_id = (
                event.trace_id
                or defaults["trace_id"]
                or self.correlation_manager.generate_trace_id()
            )
            update["trace_id"] = trace_id
            if event.trace_url is None and self.config.trace_url is not None:
                # Redacted first: percent-encoding would hide a credential from redact().
                update["trace_url"] = trace_links.fill(
                    self.config.trace_url, redact(trace_id)
                )
        emitted = event.model_copy(update=update)
        # Values copied from the Event are redacted as bare values, which hides URL
        # and form credentials. A registered name does not blank the ids.
        if correlation:
            # The Event names its own trace: this logger's spans are not its parents.
            foreign = correlation.trace_id != emitted.trace_id
            correlation = dataclasses.replace(
                correlation,
                trace_id=redact(emitted.trace_id),
                parent_span_id=None if foreign else correlation.parent_span_id,
            )

        data = emitted.to_dict()
        # A registered name can replace a whole part with the redaction text.
        if isinstance(emitted, Log):
            level, part = emitted.level, data["log"]
            message = part["message"] if isinstance(part, dict) else part
        else:
            level, part = LogLevel.INFO, data["subject"]
            if isinstance(part, dict):
                part = f"{part['kind']}/{part['id']}"
            message = f"{data['type']} {part}"
        entry = LogEntry.create(
            level=level,
            message=message,
            app_name=f"crew_logger.{redact(emitted.app)}",
            status=data["status"] or "info",
            correlation=correlation,
            request_id=request_id,
            session_id=redact(emitted.session_id),
        )
        return emitted, dataclasses.replace(entry, id=redact(emitted.id), event=data)

    async def log(self, level: LogLevel, message: str, **context: Any) -> bool:
        """
        Log a message with structured context.

        Creates a log entry with the specified level, message, and context.
        When the await returns, the entry has been written to the console and
        file handlers, in call order, by a writer thread: the event loop is not
        blocked by a slow stdout or disk. Cancelling the awaiting task does not
        cancel the write; the line is still written exactly once. Handlers that
        do network I/O get the entry queued, and it is sent when ``batch_size``
        entries are waiting, on the interval flush, by ``flush()``/``close()``
        and at interpreter exit.

        Args:
            level: The log level (DEBUG, INFO, WARNING, ERROR, CRITICAL).
            message: The log message text.
            **context: Additional context for the log entry:
                - logger (str): Custom logger name (default: "crew_logger.{app_name}")
                - user (str): User identifier
                - action (str): Action being performed
                - entity (LogEntity): Entity being operated on
                - status (str): Status of the operation (default: "info")
                - duration_ms (int): Duration in milliseconds
                - error (dict | Exception): Structured error details or exception instance
                - exc_info (bool | Exception | tuple): Capture traceback details
                - request_id (str): Optional request identifier override
                - session_id (str): Optional session identifier override
                - multi_tenant (MultiTenant): Multi-tenant context
                - http_details (HTTPDetails): HTTP request/response details
                - extra (dict): Additional metadata (also the destination for
                  any unrecognized kwarg — see LogEntry.create())
                - metadata (dict): Generic app-specific structured payload,
                  distinct from extra
                - color (str): Console output color
                - app_name (str): Override for this entry's app_name; wins
                  over the legacy ``logger`` context key

        Returns:
            bool: True if every console and file handler accepted the entry.

        Example:
            >>> await logger.log(
            ...     LogLevel.INFO,
            ...     "User action completed",
            ...     user="alice@example.com",
            ...     action="update_profile",
            ...     duration_ms=150,
            ...     extra={"field": "email"}
            ... )
            True

        Note:
            Messages below the configured log level are silently ignored.
            ``max_buffer_size`` caps the network queue; ``batch_size`` is the
            size of a network batch.
        """

        entry = self._make_entry(level, message, context)
        if entry is None:
            return True
        return await self._write(entry)

    async def emit[E: Event](self, event: E) -> E:
        """Emit an Event, with the same write guarantees as :meth:`log`.

        Args:
            event: An :class:`~crew_logger.events.Event` or a subclass of it. An
                Event with no level is written as INFO and is not level filtered.

        Returns:
            The emitted Event: the same ``id``, with ``app``, ``trace_id`` and
            ``session_id`` filled in where they were unset. A Notification always
            has a ``trace_id``, and gets ``trace_url`` from the config's template.

        Raises:
            LogEventError: ``event`` is not an Event.

        Example:
            >>> emitted = await logger.emit(
            ...     Event(type="my-app.job.seen", subject=EventSubject(kind="job", id="1"))
            ... )
        """
        emitted, entry = self._make_event_entry(event)
        await self._write(entry)
        return emitted

    def emit_sync[E: Event](self, event: E) -> E:
        """Synchronous :meth:`emit`, with the same write guarantees as :meth:`log_sync`."""
        emitted, entry = self._make_event_entry(event)
        self._write_sync(entry)
        return emitted

    async def _write(self, entry: LogEntry) -> bool:
        """The awaited write path shared by :meth:`log` and :meth:`emit`."""
        self._ensure_flush_task()

        # Prevent unbounded growth of the network queue if sends keep failing.
        if self._pending() >= self.config.max_buffer_size:
            await self._send_deferred()

        # Appended before the first await, so the order of calls is the order of
        # lines, whichever thread writes them. Written to the console and file
        # handlers on the writer thread; the loop keeps running while it does.
        # Network handlers are queued.
        try:
            success = await self._drain_off_loop(entry)
        except asyncio.CancelledError:
            self._abandon(entry)
            raise
        if self._pending() >= self.config.batch_size:
            success = await self._send_deferred() and success
        return success

    def _abandon(self, entry: LogEntry) -> None:
        """Note that ``entry``'s caller gave up while it is still waiting for the writer.

        The write still happens. If the writer is stalled and more than
        ``max_buffer_size`` such entries pile up, the oldest are dropped and
        counted (``dropped_entries``, reported on stderr). Entries whose caller
        is still waiting, and ``*_sync`` entries, are never dropped.
        """
        with self._lock:
            if not any(e is entry for e in self.buffer):
                return  # already written
            self._abandoned.append(entry)
            excess = len(self._abandoned) - self.config.max_buffer_size
            if excess <= 0:
                return
            doomed = self._abandoned[:excess]
            del self._abandoned[:excess]
            self.buffer[:] = [e for e in self.buffer if not any(e is d for d in doomed)]
            self.dropped_entries += excess
        print(  # noqa: T201  # last resort: the logger itself failed
            f"[crew_logger.logger] dropped {excess} log entries from cancelled "
            f"awaits: the writer is stalled and {self.config.max_buffer_size} are kept "
            f"({self.dropped_entries} dropped so far)",
            file=sys.stderr,
        )

    async def flush(self) -> bool:
        """
        Flush buffered entries to all handlers.

        Immediately writes all buffered log entries to configured handlers.
        This is useful when you need to ensure logs are written before
        an operation completes.

        Returns:
            bool: True if all handlers successfully flushed.

        Example:
            >>> await logger.info("Important message")
            >>> await logger.flush()  # Ensure it's written immediately
            True

        Note:
            Logs are also auto-flushed based on batch_size and flush_interval.
            A per-handler write/flush failure is caught and reported to
            stderr rather than propagated — a logging backend outage must
            never take down the caller. Other handlers still get a chance to
            receive the batch.
        """
        await self._await_pending_sync_writes()
        return await self._flush_buffer()

    async def _flush_buffer(self) -> bool:
        """Hand every buffered entry to every handler. Never waits on scheduled flushes.

        Internal threshold and periodic flushes use this: a scheduled flush that
        waited on its siblings from inside ``log()`` would deadlock.
        """
        success = await self._drain_off_loop()
        return await self._send_deferred() and success

    def _writer_pool(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._writer is None:
                self._writer = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="crew-logger-writer"
                )
            return self._writer

    async def _drain_off_loop(self, entry: Optional[LogEntry] = None) -> bool:
        """Append ``entry`` (if any) and wait for the writer thread to write it.

        Awaits that arrive while a hop is submitted but has not yet taken the
        buffer share that hop, so under load several entries cost one thread
        hop. A hop that is already writing is never joined: later entries get
        the next one. Nothing waits for more entries to arrive. Each caller
        returns only after the hop that took its entry has finished.

        Shielded: if the caller is cancelled the hop still runs, so an entry
        already in the buffer is written exactly once. The one writer thread and
        ``_io_lock`` keep awaited and sync writes in call order.
        """
        loop = asyncio.get_running_loop()
        with self._lock:
            if entry is not None:
                self.buffer.append(entry)
                self._awaited.add(id(entry))
            queued = self._queued_drain
            if queued is not None and queued[0] is loop and not queued[1].done():
                future = queued[1]
            else:
                future = loop.run_in_executor(
                    self._writer_pool(), self._drain_to_inline
                )
                future.add_done_callback(_retrieve_drain_result)
                self._queued_drain = (loop, future)
        try:
            success = await asyncio.shield(future)
        except asyncio.CancelledError:
            if entry is not None:
                self._forget(entry)
            raise
        if entry is None:
            return success
        return not self._forget(entry)

    def _forget(self, entry: LogEntry) -> bool:
        """Stop tracking ``entry``'s verdict; True if a handler did not write it."""
        with self._lock:
            self._awaited.discard(id(entry))
            failed = id(entry) in self._failed
            self._failed.discard(id(entry))
            return failed

    def _take_group(self) -> List[LogEntry]:
        """Remove up to ``_MAX_WRITE_GROUP`` entries from the front of the buffer.

        Queues them for the deferred handlers in the same step, under ``_lock``.
        """
        with self._lock:
            entries = self.buffer[:_MAX_WRITE_GROUP]
            del self.buffer[: len(entries)]
            if self._abandoned:
                waiting = {id(e) for e in self.buffer}
                self._abandoned[:] = [e for e in self._abandoned if id(e) in waiting]
            live = set(self.handlers)
            for stale in [h for h in self._deferred if h not in live]:
                del self._deferred[stale]
            for handler in self.handlers:
                if handler.writes_inline:
                    continue
                filtered = _entries_for(handler, entries)
                if filtered:
                    self._deferred.setdefault(handler, []).extend(filtered)
            return entries

    def _drain_to_inline(self, lock_timeout: Optional[float] = None) -> bool:
        """Synchronously hand the buffer to the inline handlers, in order.

        Inline handlers (``LogHandler.writes_inline``: console, file) do local
        writes, so they are called directly. Entries are then queued for the
        deferred handlers (anything that does network I/O). Order holds because
        the buffer is only drained from the front, under ``_io_lock``, and every
        entry is appended to it in call order. The buffer is emptied before any
        handler runs, so a call made from inside a handler (a signal handler
        that logs) sees only its own entry and cannot repeat a batch.

        ``_io_lock`` is held across the writes: a slow stdout makes every thread
        that logs wait, by design (it keeps lines whole and ordered). The event
        loop is not one of them: awaited calls come here on the writer thread.
        ``lock_timeout`` lets the exit hook give up instead of waiting forever
        on a writer stuck on a full pipe; it then returns False with the buffer
        untouched.
        """
        if not self._io_lock.acquire(
            timeout=-1 if lock_timeout is None else lock_timeout
        ):
            return False
        try:
            with self._lock:
                self._queued_drain = None
                total = len(self.buffer)
            success = True
            while total > 0:
                entries = self._take_group()
                if not entries:
                    break
                total -= len(entries)
                for handler in self.handlers:
                    if not handler.writes_inline:
                        continue
                    filtered = _entries_for(handler, entries)
                    if not filtered:
                        continue
                    try:
                        rejected = handler.write_entries(filtered)
                    except Exception as e:  # noqa: BLE001  # a handler must never take the caller down
                        _report_handler_failure(handler, e)
                        rejected = filtered
                    if rejected:
                        success = False
                        self._mark_failed(rejected)
            return success
        finally:
            self._io_lock.release()

    def _mark_failed(self, rejected: List[LogEntry]) -> None:
        """Record which awaited entries an inline handler did not write."""
        with self._lock:
            self._failed.update(id(e) for e in rejected if id(e) in self._awaited)

    def _pending(self) -> int:
        """Entries waiting for the busiest deferred handler."""
        with self._lock:
            return max((len(q) for q in self._deferred.values()), default=0)

    def _take(self, handler: LogHandler) -> List[LogEntry]:
        with self._lock:
            return self._deferred.pop(handler, [])

    def _requeue(self, handler: LogHandler, entries: List[LogEntry]) -> None:
        """Put entries back at the front, ahead of anything queued meanwhile."""
        if not entries:
            return
        with self._lock:
            self._deferred[handler] = entries + self._deferred.get(handler, [])

    def _send_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._send_locks.get(loop)
        if lock is None:
            lock = self._send_locks[loop] = asyncio.Lock()
        return lock

    async def _send_deferred(self) -> bool:
        """Deliver queued entries to the deferred handlers without blocking the loop.

        Serialised per loop so overlapping flushes cannot swap two batches. A
        handler that logs through this logger while it is being written to is
        recognised (``_sending``) and its entries wait for the next send instead
        of deadlocking on the lock. If the send is cancelled (``asyncio.run``
        cancelling its tasks at exit) the batch goes back to the front of the
        queue, so the exit flush still delivers it. A batch that was already on
        the wire when cancelled may then be sent twice: at-least-once.
        """
        if _sending.get():
            return True
        async with self._send_lock():
            success = True
            token = _sending.set(True)
            try:
                for handler in [h for h in self.handlers if not h.writes_inline]:
                    entries = self._take(handler)
                    if not entries:
                        continue
                    try:
                        if not await handler.write(entries):
                            success = False
                        if not await handler.flush():
                            success = False
                    except asyncio.CancelledError:
                        self._requeue(handler, entries)
                        raise
                    except Exception as e:  # noqa: BLE001  # a handler must never take the caller down
                        _report_handler_failure(handler, e)
                        success = False
            finally:
                _sending.reset(token)
            return success

    def _flush_at_exit(self, deadline: Optional[float] = None) -> int:
        """Last-chance delivery at interpreter exit. Blocking, no event loop needed.

        Uses ``write_blocking`` so a handler does not depend on an executor that
        the interpreter has already shut down. Each blocking write runs on a
        daemon thread that is abandoned when ``deadline`` (a ``time.monotonic``
        value) passes. Returns the number of entries that were not delivered.
        """
        dropped = 0
        timeout = None if deadline is None else max(deadline - time.monotonic(), 0.0)
        if not self._drain_to_inline(lock_timeout=timeout):
            with self._lock:
                dropped += len(self.buffer)
                self.buffer.clear()
        for handler in list(self._deferred):
            entries = self._take(handler)
            if not entries:
                continue
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                dropped += len(entries)
                continue
            outcome: List[BaseException] = []

            def work(
                h: LogHandler = handler,
                batch: List[LogEntry] = entries,
                errors: List[BaseException] = outcome,
            ) -> None:
                try:
                    h.write_blocking(batch)
                except Exception as e:  # noqa: BLE001  # a handler must never take the caller down
                    errors.append(e)

            thread = threading.Thread(target=work, daemon=True)
            thread.start()
            thread.join(remaining)
            if thread.is_alive():
                dropped += len(entries)
            elif outcome:
                _report_handler_failure(handler, outcome[0])
        return dropped

    def _reset_after_fork(self) -> None:
        """Child side of ``os.fork``: forget the parent's pending work.

        The parent still owns and will deliver its buffered and queued entries;
        a child that kept them would deliver them again at exit. The locks may
        have been held by a thread that does not exist in the child, so they are
        replaced, not released.
        """
        self._lock = threading.RLock()
        self._io_lock = threading.RLock()
        self._writer = None
        self._queued_drain = None
        self._awaited = set()
        self._failed = set()
        self._abandoned = []
        self.buffer = []
        self._deferred = {}
        self._send_locks = weakref.WeakKeyDictionary()
        self._pending_sync_tasks = set()
        self.flush_task = None
        for handler in self.handlers:
            handler.after_fork()

    async def _await_pending_sync_writes(self) -> None:
        """Wait for sync-method writes scheduled on this loop.

        Skips the calling task itself (a scheduled write can trigger a flush when
        the buffer fills) and tasks that belong to another loop. Failures are
        reported by each task's own done callback, so they are not re-raised here.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        current = asyncio.current_task()
        while True:
            pending = [
                t
                for t in self._pending_sync_tasks
                if t is not current and not t.done() and t.get_loop() is loop
            ]
            if not pending:
                return
            await asyncio.gather(*pending, return_exceptions=True)

    async def _periodic_flush(self) -> None:
        """
        Background task to periodically flush logs.

        Runs continuously, flushing the buffer at intervals defined by
        config.flush_interval seconds.
        """
        while True:
            await asyncio.sleep(self.config.flush_interval)
            await self._flush_buffer()

    # Convenience methods for different log levels.
    # See log() for the full set of ``context`` options; these just fix the level.
    async def debug(self, message: str, **context: Any) -> bool:
        """Log a DEBUG message (see :meth:`log` for ``context`` options).

        Example:
            >>> await logger.debug("Processing item", item_id="123")
        """
        return await self.log(LogLevel.DEBUG, message, **context)

    async def info(self, message: str, **context: Any) -> bool:
        """Log an INFO message (see :meth:`log` for ``context`` options).

        Example:
            >>> await logger.info("User logged in", user="alice@example.com")
        """
        return await self.log(LogLevel.INFO, message, **context)

    async def warning(self, message: str, **context: Any) -> bool:
        """Log a WARNING message (see :meth:`log` for ``context`` options).

        Example:
            >>> await logger.warning("Resource usage high", usage_percent=85)
        """
        return await self.log(LogLevel.WARNING, message, **context)

    async def error(self, message: str, **context: Any) -> bool:
        """Log an ERROR message (see :meth:`log` for ``context`` options).

        Example:
            >>> await logger.error("Database connection failed", error_code="E001")
        """
        return await self.log(LogLevel.ERROR, message, **context)

    async def exception(self, message: str, **context: Any) -> bool:
        """Log an ERROR message with exception context.

        Pass ``exc_info=True`` (the default here) to capture the current traceback.

        Example:
            >>> try:
            ...     raise ValueError("boom")
            ... except Exception:
            ...     await logger.exception("Failed to process request", exc_info=True)
        """
        context.setdefault("exc_info", True)
        return await self.log(LogLevel.ERROR, message, **context)

    async def critical(self, message: str, **context: Any) -> bool:
        """Log a CRITICAL message (see :meth:`log` for ``context`` options).

        Example:
            >>> await logger.critical("Database unavailable", service="postgres")
        """
        return await self.log(LogLevel.CRITICAL, message, **context)

    # Synchronous level methods. Use these only from sync code; async code keeps
    # ``await logger.info(...)``.
    def log_sync(self, level: LogLevel, message: str, **context: Any) -> None:
        """Synchronous :meth:`log`; returns ``None``.

        When this returns, the entry has been handed to the console and file
        handlers, in call order, whether or not an event loop is running: those
        are local writes and are done inline. Entries buffered earlier by
        ``await logger.info(...)`` are handed over first, so order is kept.

        Handlers that do network I/O are never called on the event loop. Their
        entries are queued and sent by the batch trigger, the interval flush,
        ``flush()``/``close()`` and at interpreter exit. With no loop running in
        this thread they are sent before this returns.

        Raises whatever building the entry raises (for example an invalid level).
        A handler that fails is reported on stderr, not raised.
        """
        entry = self._make_entry(level, message, context)
        if entry is not None:
            self._write_sync(entry)

    def _write_sync(self, entry: LogEntry) -> None:
        """The blocking write path shared by :meth:`log_sync` and :meth:`emit_sync`."""
        with self._lock:
            self.buffer.append(entry)
        self._drain_to_inline()
        self._deliver_deferred_from_sync()

    def _deliver_deferred_from_sync(self) -> None:
        """Send queued entries after a ``*_sync`` call, never blocking a running loop."""
        if not self._pending():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # No loop in this thread: nothing to block, so deliver before returning.
            asyncio.run(self._send_deferred())
            return
        self._ensure_flush_task()
        if self._pending() >= self.config.batch_size:
            task = loop.create_task(self._send_deferred())
            self._pending_sync_tasks.add(task)
            task.add_done_callback(self._pending_sync_tasks.discard)
            task.add_done_callback(_report_sync_write_failure)

    def debug_sync(self, message: str, **context: Any) -> None:
        """Synchronous :meth:`debug`."""
        self.log_sync(LogLevel.DEBUG, message, **context)

    def info_sync(self, message: str, **context: Any) -> None:
        """Synchronous :meth:`info`."""
        self.log_sync(LogLevel.INFO, message, **context)

    def warning_sync(self, message: str, **context: Any) -> None:
        """Synchronous :meth:`warning`."""
        self.log_sync(LogLevel.WARNING, message, **context)

    def error_sync(self, message: str, **context: Any) -> None:
        """Synchronous :meth:`error`."""
        self.log_sync(LogLevel.ERROR, message, **context)

    def exception_sync(self, message: str, **context: Any) -> None:
        """Synchronous :meth:`exception`: records the exception being handled."""
        if context.get("exc_info", True) is True:
            # Capture now: a scheduled write runs after the except block exits.
            context["exc_info"] = sys.exc_info()
        self.log_sync(LogLevel.ERROR, message, **context)

    def critical_sync(self, message: str, **context: Any) -> None:
        """Synchronous :meth:`critical`."""
        self.log_sync(LogLevel.CRITICAL, message, **context)

    def start_request(
        self, parent_trace_id: Optional[str] = None, auth: Any = None
    ) -> str:
        """
        Start a new request context for correlation tracking.

        Creates a new trace/span context for distributed tracing. Call this
        at the beginning of a request to track related log entries.

        Args:
            parent_trace_id: Parent trace ID from upstream service for
                distributed tracing continuity.
            auth: Authentication context (optional).

        Returns:
            str: The new request ID.

        Example:
            >>> request_id = logger.start_request()
            >>> # ... handle request ...
            >>> logger.end_request()
        """
        return self.correlation_manager.start_request(parent_trace_id, auth)

    def end_request(self) -> None:
        """
        End the current request context.

        Note:
            This method is intentionally a no-op. Context variables are
            automatically managed by the CorrelationManager and are reset
            when start_request() is called again. This method exists for
            API completeness and future extension.
        """
        # No action required: context variables are managed by CorrelationManager

    async def close(self) -> None:
        """
        Clean up resources and close all handlers.

        Cancels the background flush task, performs a final flush of any
        buffered logs, and closes all handlers. Always call this before
        shutting down the application.

        Example:
            >>> try:
            ...     await logger.info("Application running")
            ... finally:
            ...     await logger.close()

        Note:
            Failing to call close() may result in lost log entries.
        """
        # Cancel the interval flush if it runs on this loop (a task on another
        # loop cannot be awaited from here; it ends with that loop).
        task = self.flush_task
        if task is not None:
            if task.get_loop() is asyncio.get_running_loop():
                task.cancel()
                # Awaiting a task we just cancelled always raises CancelledError.
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            self.flush_task = None

        # Final flush (also awaits pending scheduled sync writes)
        await self.flush()

        # Close handlers
        for handler in self.handlers:
            await handler.close()


def _entries_for(handler: LogHandler, entries: List[LogEntry]) -> List[LogEntry]:
    """What ``handler`` is sent out of ``entries``.

    Ordinary entries are passed on as they are (an await's verdict is tracked by
    object identity). A handler that does not accept events gets a Log without its
    ``event``, and none of the Events that have no level. Those skip the level filter.
    """
    selected: List[LogEntry] = []
    for entry in entries:
        event = entry.event
        if event is not None and "log" not in event:
            if handler.config.accept_events:
                selected.append(entry)
        elif handler.config.level.should_log(entry.level):
            if event is not None and not handler.config.accept_events:
                entry = dataclasses.replace(entry, event=None)
            selected.append(entry)
    return selected


def _report_handler_failure(handler: LogHandler, exc: BaseException) -> None:
    """Report a failed handler write on stderr and carry on."""
    print(  # noqa: T201  # last resort: the logger itself failed
        f"[crew_logger.logger] log handler {type(handler).__name__} failed "
        f"during write, continuing: {type(exc).__name__}: {exc}",
        file=sys.stderr,
    )


_LIVE_LOGGERS: weakref.WeakSet[CrewLogger] = weakref.WeakSet()


_sending: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "crew_logger_sending", default=False
)

DEFAULT_EXIT_FLUSH_SECONDS = 5.0

# Most entries handed to a handler in one write. A drain takes the entries that
# were waiting when it started, in groups of at most this many.
_MAX_WRITE_GROUP = 256


def _exit_flush_budget() -> float:
    """Total seconds the exit flush may take, across all loggers and handlers.

    ``CREW_LOGGER_EXIT_FLUSH_SECONDS`` overrides the default of 5. A container
    usually gives a process about 10 seconds between SIGTERM and SIGKILL.
    """
    raw = os.getenv("CREW_LOGGER_EXIT_FLUSH_SECONDS")
    if raw is None:
        return DEFAULT_EXIT_FLUSH_SECONDS
    try:
        return max(0.0, float(raw))
    except ValueError:
        return DEFAULT_EXIT_FLUSH_SECONDS


def _flush_all_at_exit() -> None:
    """atexit hook: hand every live logger's pending entries to its handlers.

    One time budget covers all loggers and handlers. When it runs out, the
    entries not yet delivered are counted and reported on stderr.
    """
    budget = _exit_flush_budget()
    deadline = time.monotonic() + budget
    dropped = 0
    for logger in list(_LIVE_LOGGERS):
        dropped += logger._flush_at_exit(deadline)
    if dropped:
        print(  # noqa: T201  # last resort: the logger itself failed
            f"[crew_logger.logger] exit flush gave up after {budget:g}s; "
            f"dropped {dropped} entries",
            file=sys.stderr,
        )


def _reset_all_after_fork() -> None:
    for logger in list(_LIVE_LOGGERS):
        logger._reset_after_fork()


atexit.register(_flush_all_at_exit)
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_all_after_fork)


def _retrieve_drain_result(future: "Future[Any]") -> None:
    """Done callback: mark a writer-thread failure as seen (it is reported by the caller)."""
    if not future.cancelled():
        future.exception()


def _report_sync_write_failure(task: "Task[Any]") -> None:
    """Done callback: surface a failed scheduled send on stderr, never swallow it."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        print(  # noqa: T201  # last resort: the logger itself failed
            f"[crew_logger.logger] sync log write failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )


def _drive_emit(logger: Any, make_coro: Callable[[], Any]) -> None:
    """Drive an emit coroutine from a synchronous context. The one bridge.

    If an event loop is already running in this thread (a sync function called
    from async code) the emit is scheduled without blocking the caller. The task
    is held in ``logger._pending_sync_tasks`` until done so it cannot be garbage
    collected, and ``flush()``/``close()`` await it. A failure inside it is
    reported to stderr.

    Otherwise the emit runs to completion and flushes, so a standalone sync call
    does not lose buffered entries when the temporary loop closes.
    """
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None

    if running_loop is not None:
        pending = logger._pending_sync_tasks
        task = running_loop.create_task(make_coro())
        pending.add(task)
        task.add_done_callback(pending.discard)
        task.add_done_callback(_report_sync_write_failure)
        return

    async def _run_and_flush() -> None:
        await make_coro()
        flush = getattr(logger, "flush", None)
        if flush is not None:
            await flush()

    asyncio.run(_run_and_flush())


DEFAULT_LOG_PATH = os.getenv("CREW_LOGGER_DEFAULT_LOG_PATH", "/logs/crew_logger.log")


def _build_default_config() -> MultiHandlerLogConfig:
    console_config = ConsoleLogConfig(
        level=LogLevel.INFO,
        format="text",
        pretty_print=False,
    )
    file_config = ConsoleLogConfig(
        level=LogLevel.INFO,
        output_mode="file",
        destination=DEFAULT_LOG_PATH,
        format="json",
        pretty_print=False,
    )

    return MultiHandlerLogConfig(
        handlers=[
            HandlerConfig(type="console", config=console_config),
            HandlerConfig(type="file", config=file_config),
        ],
        level=LogLevel.INFO,
    )


# Global logger instance
_global_logger: Optional[CrewLogger] = None


def get_logger(app_name: str = "crew_logger") -> CrewLogger:
    """
    Get or create the global logger instance.

    Returns the existing global logger, or creates a new one with default
    console + file configuration if none exists.

    Args:
        app_name: Application name for the logger (default: "crew_logger").
            Only used when creating a new logger.

    Returns:
        CrewLogger: The global logger instance.

    Example:
        >>> from crew_logger import get_logger
        >>> logger = get_logger("my_app")
        >>> await logger.info("Using global logger")

    Note:
        The default global logger writes to console (colored text) and to
        ``DEFAULT_LOG_PATH`` (JSON). Override ``CREW_LOGGER_DEFAULT_LOG_PATH``
        to change the file destination, or use set_global_logger() with a
        pre-configured CrewLogger instance.
    """
    global _global_logger
    if _global_logger is None:
        config = _build_default_config()
        _global_logger = CrewLogger(config, app_name)

    return _global_logger


def set_global_logger(logger: CrewLogger) -> None:
    """
    Set the global logger instance.

    Replaces the global logger with a custom configured instance.
    Use this to customize the global logger behavior.

    Args:
        logger: A pre-configured CrewLogger instance.

    Example:
        >>> from crew_logger import CrewLogger, ConsoleLogConfig, LogLevel, set_global_logger
        >>> config = ConsoleLogConfig(level=LogLevel.DEBUG, pretty_print=True)
        >>> custom_logger = CrewLogger(config, "my_app")
        >>> set_global_logger(custom_logger)
    """
    global _global_logger
    _global_logger = logger
