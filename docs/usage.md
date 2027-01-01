# CrewLogger Usage Guide

A comprehensive guide to using the crew-logger library for structured logging with support for cloud providers, multi-tenancy, and distributed tracing.

## Table of Contents

- [Basic Logging](#basic-logging)
- [Events and Notifications](#events-and-notifications)
- [Configuration](#configuration)
- [Using Decorators](#using-decorators)
- [Correlation and Tracing](#correlation-and-tracing)
- [Common Patterns](#common-patterns)

## Basic Logging

Install and first steps are in [Getting Started](./getting-started.md) and the [README](../README.md#install).


### Creating a Logger

```python
from crew_logger import CrewLogger, ConsoleLogConfig, LogLevel

# Console logger with default settings
config = ConsoleLogConfig(level=LogLevel.INFO)
logger = CrewLogger(config, app_name="my_app")

# Console logger with pretty printing (for development)
config = ConsoleLogConfig(
    level=LogLevel.DEBUG,
    pretty_print=True
)
logger = CrewLogger(config, app_name="my_app")
```

### Log Levels

CrewLogger supports standard log levels in order of increasing severity:

```python
from crew_logger import LogLevel

# Available levels
LogLevel.DEBUG      # Detailed debugging information
LogLevel.INFO       # General informational messages
LogLevel.WARNING    # Warning messages for potential issues
LogLevel.ERROR      # Error messages for failures
LogLevel.CRITICAL   # Critical errors requiring immediate attention
```

### Logging with Context

```python
from crew_logger import LogEntity

# Log with entity information
entity = LogEntity(
    type="dataset",
    id="ds_12345",
    name="Sales Data"
)

await logger.info(
    "Dataset processed successfully",
    entity=entity,
    action="process_dataset",
    duration_ms=1500
)

# Log with extra metadata
await logger.info(
    "User logged in",
    user="user@example.com",
    extra={
        "ip_address": "203.0.113.1",
        "user_agent": "Mozilla/5.0"
    }
)
```

### HTTP Details

```python
from crew_logger import HTTPDetails

http_details = HTTPDetails(
    method="GET",
    url="/api/v1/datasets/12345",
    status_code=200,
    response_size=4096
)

await logger.info(
    "API request completed",
    http_details=http_details,
    duration_ms=250
)
```

## Events and Notifications

An Event records that something happened. A Log is an Event with a level and a message, and a Notification
is an Event someone should be told about. `NotificationLog` is both.

| Class | Adds |
|-------|------|
| `Event` | `id`, `type`, `subject`, `occurred_at`, `status`, `attributes`, `dedupe_key`, `origin`, `app`, `host`, `organization`, `trace_id`, `trace_url`, `session_id` |
| `Log(Event)` | `level`, `message` |
| `Notification(Event)` | `tier` (`progress`, `milestone` or `attention`), `attention_key`, `resolves` |
| `NotificationLog(Log, Notification)` | both |

Subclass to fix what is always the same, next to the code that emits it:

```python
from crew_logger import EventSubject, LogLevel, NotificationLog, Tier


class JobFailed(NotificationLog):
    type: str = "my-app.job.failed"
    tier: Tier = "attention"
    level: LogLevel = LogLevel.ERROR


emitted = await logger.emit(
    JobFailed(
        subject=EventSubject(kind="job", id="j-42"),
        message="nightly import failed",
        status="failed",
        attributes={"rows": 120},
    )
)
emitted.id  # the id every handler wrote
```

Sync code calls `logger.emit_sync(event)`. Both write with the same guarantees as `log` and `log_sync`
(see [When is a line written?](#when-is-a-line-written)), and a handler that fails is reported on stderr,
not raised. Anything that is not an `Event` raises `LogEventError`.

- `type` is dotted lower-case with at least two segments, at most 120 characters.
- `id` is assigned when the object is built. `dedupe_key` is the `id` unless you give one.
- `occurred_at` must carry a timezone. It defaults to now, in UTC.
- `host` defaults to this machine's hostname and `organization` to `OPERATOR_ORGANIZATION`.
- `emit` returns a copy with `app`, `trace_id` and `session_id` filled from the logger and its
  correlation where you left them unset. The `id` does not change.
- `subject.kind` and `subject.id` must not be empty.
- Events are frozen and refuse unknown fields. Put facts in `attributes`: a field your subclass adds is not
  serialised.

### Finding the process that sent a Notification

Every emitted `Notification` (and `NotificationLog`) has a `trace_id`: the one you set, else the
correlation's, else a new one, also with `correlation_enabled=False`. A plain `Event` or `Log` gets only the
correlation's.

`trace_url` is a link to where that process can be seen. Set it on the object, or give the logger a template
([`trace_url`](./configuration.md#trace-links)) that fills it in on each Notification that has none. It must
be an absolute http or https URL of at most 2000 characters, with no user or password in it and no spaces.
`to_dict()` writes it beside `trace_id`, with credential-like query values hidden, and leaves the key out
when there is no link. A Notification is written whether or not it has one.

### What is written

Every entry, Event or not, has an `id` in `to_dict()`. An emitted Event also has an `event` key, the same
data `event.to_dict()` returns. The optional parts are nested, and an absent part is an absent key:

```json
{
  "id": "<event-id>",
  "level": "ERROR",
  "message": "nightly import failed",
  "status": "failed",
  "event": {
    "id": "<event-id>",
    "type": "my-app.job.failed",
    "subject": {"kind": "job", "id": "j-42"},
    "attributes": {"rows": 120},
    "log": {"level": "error", "message": "nightly import failed"},
    "notification": {"tier": "attention", "attention_key": null, "resolves": null}
  }
}
```

(Shortened.) A receiver should decide what it has by which parts are present, never by a class name.

An `Event` or `Notification` with no log part has no level. It is written as `INFO`, with its type and
subject as the message, and handler levels do not filter it out. The plain text line of an emitted Event
ends in `| id=...`.

Which handlers see the Event itself depends on [`accept_events`](./configuration.md#events): console and
file do, network handlers do not unless you turn it on. The whole serialised Event, every field and part, is
redacted like everything else; a secret in free text is not found.

## Configuration

Console, file, multi-handler, Datadog and LangSmith configuration, and the factory functions, are in the
[Configuration Guide](./configuration.md).

## Using Decorators

### Basic Decorator Usage

```python
from crew_logger import log_call, LogLevel

@log_call()
async def process_data(data_id: str):
    """Logs one record when the call finishes."""
    result = await fetch_data(data_id)
    return result

# With custom options
@log_call(
    action_name="process_order",
    log_level=LogLevel.DEBUG,
    include_params=True
)
async def process_order(order_id: str, customer_id: str):
    """Logs with custom action name and includes parameters."""
    return {"order_id": order_id, "status": "processed"}
```

### LogDecoratorConfig

For advanced customization:

```python
from crew_logger import log_call, LogDecoratorConfig

config = LogDecoratorConfig(
    action_name="custom_action",
    level_name="api_call",
    log_level=LogLevel.INFO,
    include_params=True,
    sensitive_params=["password", "api_key", "token"],
    color="green"
)

@log_call(config=config)
async def my_function(user_id: str, password: str):
    """Password will be sanitized in logs."""
    pass
```

### Logger Injection

```python
from crew_logger import log_call, get_logger

# Using logger getter for late binding
@log_call(logger_getter=get_logger)
async def my_function():
    pass

# Using direct logger instance
my_logger = get_logger("my_app")

@log_call(logger=my_logger)
async def another_function():
    pass
```

## Logging OpenAI-compatible calls (`crew_logger.llm`)

`LLMCall` writes one record per LLM call, built from a fixed whitelist of scalar
fields: source label, requested and resolved model, backend, stream flag,
message and tool counts, `max_tokens`, `temperature`, token counts, finish
reason, `ttfb_ms`, `chunk_count`, status code, `error_class` and `error_type`.
Message content, tool arguments, bodies, headers, API keys, upstream text and URL
query strings are never read into the record. The fields live under
`metadata["llm"]`; the conversation key goes in `session_id`.

```python
from crew_logger import LLMCall, get_logger
from crew_logger.llm import adopt_trace_id, resolve_conversation_id, resolve_source

adopt_trace_id(request.headers.get("x-trace-id"))      # join client and gateway lines
async with LLMCall(
    get_logger("gateway"),
    source=resolve_source(request.headers, explicit="gateway"),
    conversation_id=resolve_conversation_id(request.headers, payload.get("metadata")),
    request=payload,
    url=upstream_url,
) as call:
    response = await upstream(payload)
    call.observe(response)            # usage, finish reason, resolved model

# Streaming: the record is written when the stream ends, fails or is closed early.
async for chunk in LLMCall(logger, request=payload).track_stream(upstream_stream):
    yield chunk                       # dicts or raw SSE bytes, passed through untouched
```

If you stop reading a tracked stream early with `break`, wrap it in
`contextlib.aclosing(...)` (or call `await call.finish()`), otherwise the record
is written only when the generator is garbage-collected.

Failures are classified into `rate_limited`, `invalid_message_order`,
`context_length_exceeded`, `upstream_disconnect`, `timeout`, `cancelled`,
`bad_request`, `upstream_error` or `unknown`. Upstream text is used only to pick
the class and is never stored. The OpenAI `user` field is never used as a
conversation key.

### Logging every call from an httpx or `openai` client

Install the `llm` extra (`httpx`), then pass the transport to the client; no call
sites change. Only OpenAI-compatible POST paths (`/chat/completions`,
`/completions`, `/embeddings`, `/responses`, `/messages`) are logged.

<!-- skip-import-check -->
```python
import httpx
from crew_logger.llm_httpx import LLMLoggingTransport  # AsyncLLMLoggingTransport for async

client = httpx.Client(transport=LLMLoggingTransport(source="my-agent"))
# openai.OpenAI(http_client=client)
```

Response bytes are passed through unchanged. Streaming records are written when the
stream ends, fails or is closed. Passing `transport=` to an httpx client bypasses its
environment proxy settings; give the wrapper an inner transport that has your proxy.

### Logging every call a FastAPI/Starlette gateway serves

`LLMLoggingMiddleware` is pure ASGI (no extra to install). Wrap the app and each
OpenAI-compatible POST it serves yields one record, with no per-route code. It
adopts an inbound `X-Trace-Id`, resolves the conversation and source, and
exposes the in-flight call so routing code can add the resolved model and backend.

```python
from fastapi import FastAPI, Request
from crew_logger.llm_asgi import LLMLoggingMiddleware, get_llm_call

app = FastAPI()
app.add_middleware(LLMLoggingMiddleware, source="gateway")  # source is optional

@app.post("/v1/chat/completions")
async def chat(request: Request):
    call = get_llm_call(request.scope)  # or request.state.llm_call
    call.set_resolved(model="qwen3.8-27b", backend="backend-a")
    call.set_source("ollama-adapter")  # wins over the middleware's source
    ...
```

The source is `set_source` (app), then the middleware's `source=`, then the
`X-LLM-Source` header. The conversation id comes from the session headers or
`metadata.user_id`. Request bodies over 1 MB and non-streaming responses over 4 MB
are relayed but never parsed. A client that disconnects mid-stream is recorded as
`cancelled`, unless the terminal SSE event had already been sent. That needs the
app to notice the disconnect: Starlette's `StreamingResponse` listens for
`http.disconnect`, but a raw ASGI app that keeps sending after the client left is
recorded as completed, because servers such as uvicorn drop those sends silently.
An app that returns without sending any response is recorded as `unknown`.
The record is written after the last chunk is forwarded, and a failing logger is
reported through the standard `logging` module instead of breaking the relay.

### Safe `log_call`

The default `log_call` extractors copy a function's `body`, `headers`, `params`
and `url` kwargs into the record, and an exception's text into the message. Use
`safe_log_config()` on routes that carry prompts or tokens:

```python
from crew_logger import log_call, safe_log_config

@log_call(config=safe_log_config(), action_name="chat")
async def chat(**kwargs): ...
```

## Correlation and Tracing

### Using CorrelationManager

```python
from crew_logger import correlation_manager

# Start a new request context
request_id = correlation_manager.start_request()

# Start with parent trace (for distributed tracing)
request_id = correlation_manager.start_request(
    parent_trace_id="abc123"
)

# Get current correlation context
context = correlation_manager.get_current_context()
print(f"Trace ID: {context['trace_id']}")
print(f"Span ID: {context['span_id']}")
```

### Request Lifecycle

```python
from crew_logger import CrewLogger, ConsoleLogConfig

logger = CrewLogger(ConsoleLogConfig(), "my_app")

# Start a request
trace_id = logger.start_request()

try:
    await logger.info("Processing request")
    # Your code here
finally:
    logger.end_request()
```

### Multi-Tenant Context

```python
from crew_logger import MultiTenant

tenant = MultiTenant(
    user_id="user123",
    tenant_id="tenant456",
    organization_id="org789",
    session_id="session_abc"
)

await logger.info(
    "Processing tenant request",
    multi_tenant=tenant
)
```

## Common Patterns

### Global Logger Pattern

```python
from crew_logger import get_logger, set_global_logger, CrewLogger, ConsoleLogConfig

# Option 1: Use default global logger (colored console + /logs file output)
# Override file path with CREW_LOGGER_DEFAULT_LOG_PATH
logger = get_logger("my_app")

# Option 2: Set custom global logger
custom_logger = CrewLogger(
    ConsoleLogConfig(level=LogLevel.DEBUG),
    "my_app"
)
set_global_logger(custom_logger)

# Now get_logger returns the custom logger
logger = get_logger()
```

### Structured Error Logging

```python
async def process_data(data_id: str):
    try:
        result = await fetch_data(data_id)
        await logger.info(
            "Data processed successfully",
            action="process_data",
            entity=LogEntity(type="data", id=data_id),
            duration_ms=elapsed_ms
        )
        return result
    except Exception:
        await logger.exception(
            "Failed to process data",
            action="process_data",
            entity=LogEntity(type="data", id=data_id),
            extra={"data_id": data_id},
        )
        raise
```

### API Request Logging

```python
from crew_logger import log_call, HTTPDetails

@log_call(action_name="api_request")
async def make_api_request(url: str, method: str = "GET"):
    start = time.time()
    response = await http_client.request(method, url)

    await logger.info(
        "API request completed",
        http_details=HTTPDetails(
            method=method,
            url=url,
            status_code=response.status_code,
            response_size=len(response.content)
        ),
        duration_ms=int((time.time() - start) * 1000)
    )

    return response
```

### Application Lifecycle

```python
import asyncio
from crew_logger import CrewLogger, ConsoleLogConfig, LogLevel

async def main():
    # Initialize logger
    config = ConsoleLogConfig(level=LogLevel.INFO)
    logger = CrewLogger(config, "my_app")

    try:
        await logger.info("Application starting")

        # Your application code here
        await run_application()

        await logger.info("Application completed successfully")
    except Exception as e:
        await logger.critical(f"Application failed: {e}")
        raise
    finally:
        # Always close the logger
        await logger.close()

if __name__ == "__main__":
    asyncio.run(main())
```

### Console Color Output

```python
from crew_logger import CrewLogger, ConsoleLogConfig, LogLevel

config = ConsoleLogConfig(level=LogLevel.DEBUG, format="text")
logger = CrewLogger(config, "my_app")

# Default colors based on log level
await logger.debug("Debug - green")
await logger.info("Info - green")
await logger.warning("Warning - yellow")
await logger.error("Error - red")

# Custom colors
await logger.info("Custom blue message", color="blue")
await logger.info("Bold green", color="bold_green")
```

## Choosing a configuration

```
Need logging?
|-- Simple console            -> ConsoleLogConfig
|-- Console + file            -> create_console_file_config()
|-- Datadog or LangSmith      -> create_console_datadog_config() / create_console_langsmith_config()
|-- Several outputs           -> MultiHandlerLogConfig
`-- Log a function's calls    -> the @log_call decorator
```

| Situation | Level |
|-----------|-------|
| Debugging detail | `DEBUG` |
| Normal operations | `INFO` |
| Potential problems | `WARNING` |
| Errors | `ERROR` |
| Critical failures | `CRITICAL` |

## When is a line written?

| Call | When it returns | Console and file | Network handlers (HTTP, Datadog, LangSmith) |
|---|---|---|---|
| `await logger.info(...)` | The entry is already written | Yes, in call order, before the await returns | Queued; sent when `batch_size` entries wait, on the interval flush, on `flush()`/`close()` and at interpreter exit |
| `logger.info_sync(...)` (any `*_sync`), with or without a running loop | The entry is already written | Same | Same. With no loop running they are sent before it returns |

Awaited and sync calls take the same path, so order is the order of the calls.

- Network I/O never happens on the event loop's thread from a log call. The cost of that guarantee is that
  a remote delivery can be lost if the process is killed (no `atexit`) before the next trigger.
- `batch_size` and `max_buffer_size` now apply to that network queue only. Console and file entries are never
  buffered, so a killed process loses none of them. `logger.buffer` is empty between calls.
- `await` calls write on one writer thread, never on the event loop. A stalled stdout (a full pipe nobody
  reads) holds up the coroutine that logged, and every later log call, but other coroutines keep running.
  `*_sync` calls write on the caller's thread and wait for the same lock, so they stay in order with awaited
  calls.
- Awaited calls that arrive while the writer is busy share the next thread hop (at most 256 lines per
  write), so concurrent loggers pay far less per line. Nothing waits for more lines to arrive, and each
  await still returns only after its own line is written. With one coroutine logging at a time the cost is
  unchanged. 10,000 lines, microseconds per line, console / file: 1 coroutine 127 / 410 before, 119 / 358
  after; 10 coroutines 91 / 280 before, 35 / 68 after; 100 coroutines 90 / 277 before, 22 / 32 after.
- If the task awaiting `log()` is cancelled, the line is still written, exactly once, and in order. While
  the writer is stalled, at most `max_buffer_size` lines left behind by cancelled or timed-out awaits are kept.
  The oldest beyond that are dropped, counted in `logger.dropped_entries` and reported on stderr. Lines whose
  caller is still waiting, and `*_sync` lines, are never dropped.
- A `*_sync` call made on the event loop's thread blocks the loop while the writer is stuck, because it
  waits for the same write lock. Use `await` inside async code. How long it waits is the writer's current
  batch (up to the lines that were waiting when it started) plus its own line: entries are written in call
  order, so a sync line cannot be written before the earlier awaited lines, and letting it in between groups
  would not make it return sooner.
- An entry that cannot be rendered is skipped, not retried: a message with a lone surrogate (not valid
  UTF-8), or an `extra` whose `__str__` or `to_dict` raises. Every handler (console, file, HTTP, Datadog,
  LangSmith) formats and encodes each entry on its own, writes the rest in one write, and reports on stderr
  how many entries it skipped and the error type, never the content. Only the skipped entry's own `await`
  returns `False`; the others in the same batch return `True`.
- If stdout is a pipe that nobody reads, interpreter exit can hang. That is true with or without this logger
  (the interpreter flushes stdout at exit); the logger's own exit hook gives up after its time budget, but it
  cannot free a thread blocked in the operating system's write.
- Each call does its own console write (stdout is flushed) and file append. An awaited call also pays a
  thread hop. Measured on one machine, 10,000 lines: console 19 us per call before (buffered) and about 135 us
  now; file 27 us before and about 375 us now. A `*_sync` call is unchanged (about 20 us console, 200 us file).
- A handler you write yourself is treated as remote unless it sets `writes_inline = True` and implements
  `write_blocking`. Do that only for quick local writes.
- A handler that fails is reported on stderr and the call carries on. An entry that cannot be built (for
  example an invalid level) raises.
- Entries pending at normal interpreter exit are delivered by an `atexit` hook, using blocking writes.
  One time budget covers all loggers and handlers: 5 seconds, or `CREW_LOGGER_EXIT_FLUSH_SECONDS`. When it
  runs out, stderr says how many entries were dropped, including entries still waiting on a writer thread that
  is stuck on a full pipe. `kill -9`, a crash or `os._exit` skip the hook;
  `await logger.close()` is still the right way to stop.
- A send cancelled mid-flight (the loop ends while a batch is being sent) puts the batch back for the exit
  flush, so delivery is at-least-once: a batch already on the wire may arrive twice.
- A handler that logs through its own logger from `write` is allowed: its entries wait for the next send.
- After `os.fork` the child starts with no pending entries; the parent still delivers its own.
- Console and file writes happen under one lock, so a slow stdout (a full pipe) blocks every thread that
  logs, and a log call made from a signal handler is written ahead of the batch in progress.

## Common mistakes

1. **Missing `await`.** Every logging method is a coroutine; the `*_sync` variants exist for code outside
   an event loop.
2. **Not closing the logger.** Call `await logger.close()` (or `flush()`) before shutdown, or buffered logs are lost.
3. **Importing only `CrewLogger`.** Import `LogLevel` and the config class too.
4. **Expecting the cloud handlers for AWS, GCP or Azure to work.** They are not implemented; see
   [Configuration](./configuration.md#aws-gcp-and-azure-are-not-implemented).

## Best Practices

1. **Always close the logger** when your application exits
2. **Use structured logging** with entities and context instead of string interpolation
3. **Leverage the decorator** for automatic function logging
4. **Set appropriate log levels** based on environment (DEBUG for dev, INFO/WARNING for prod)
5. **Use correlation IDs** for distributed tracing across services
6. **Sanitize sensitive data** using the `sensitive_params` option in decorators
7. **Batch logs appropriately** to reduce I/O overhead in high-throughput scenarios
8. **Include HTTP details** for API calls to aid debugging
9. **Use multi-tenant context** when building multi-tenant applications

## See Also

- [Getting Started](./getting-started.md)
- [Configuration Guide](./configuration.md)
- [API Reference](./api-reference.md)
- [Best Practices](./best-practices.md)
