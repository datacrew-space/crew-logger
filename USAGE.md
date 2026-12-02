# CrewLogger Usage Guide

A comprehensive guide to using the cl library for structured logging with support for cloud providers, multi-tenancy, and distributed tracing.

## Table of Contents

- [Installation](#installation)
- [Quick Start](#quick-start)
- [Basic Logging](#basic-logging)
- [Configuration Options](#configuration-options)
- [Using Decorators](#using-decorators)
- [Correlation and Tracing](#correlation-and-tracing)
- [Multi-Handler Setup](#multi-handler-setup)
- [Cloud Integrations](#cloud-integrations)
- [Common Patterns](#common-patterns)

## Installation

```bash
pip install "git+https://github.com/datacrew-space/crew-logger"

# With Datadog support
pip install "cl[datadog] @ git+https://github.com/datacrew-space/crew-logger"

# With LangSmith support
pip install "cl[langsmith] @ git+https://github.com/datacrew-space/crew-logger"

# With all extras
pip install "cl[all] @ git+https://github.com/datacrew-space/crew-logger"
```

## Quick Start

```python
import asyncio
from cl import CrewLogger, ConsoleLogConfig, LogLevel

async def main():
    # Create a simple console logger
    config = ConsoleLogConfig(level=LogLevel.INFO)
    logger = CrewLogger(config, app_name="my_app")

    # Log messages at different levels
    await logger.info("Application started")
    await logger.warning("This is a warning")
    await logger.error("Something went wrong")

    # Always close the logger when done
    await logger.close()

asyncio.run(main())
```

## Basic Logging

### Creating a Logger

```python
from cl import CrewLogger, ConsoleLogConfig, LogLevel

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
from cl import LogLevel

# Available levels
LogLevel.DEBUG      # Detailed debugging information
LogLevel.INFO       # General informational messages
LogLevel.WARNING    # Warning messages for potential issues
LogLevel.ERROR      # Error messages for failures
LogLevel.CRITICAL   # Critical errors requiring immediate attention
```

### Logging with Context

```python
from cl import LogEntity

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
        "ip_address": "192.168.1.1",
        "user_agent": "Mozilla/5.0"
    }
)
```

### HTTP Details

```python
from cl import HTTPDetails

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

## Configuration Options

### ConsoleLogConfig

```python
from cl import ConsoleLogConfig, LogLevel

config = ConsoleLogConfig(
    level=LogLevel.INFO,           # Minimum log level
    format="json",                 # Output format: "json" or "text"
    pretty_print=False,            # Pretty print JSON output
    batch_size=100,                # Logs to buffer before flush
    flush_interval=30,             # Seconds between auto-flushes
    correlation_enabled=True,      # Enable correlation tracking
    include_traceback=True         # Include stack traces for errors
)
```

### MultiHandlerLogConfig

```python
from cl import ConsoleLogConfig, LogLevel, MultiHandlerLogConfig
from cl.configs import HandlerConfig

datadog_config = DatadogLogConfig(
    api_key="your-key",
    service="my-service",
    env="production",
    level=LogLevel.INFO,
)

config = MultiHandlerLogConfig(
    level=LogLevel.INFO,
    handlers=[
        HandlerConfig(
            type="console",
            config=ConsoleLogConfig(level=LogLevel.INFO, format="text", pretty_print=True),
        ),
        HandlerConfig(
            type="file",
            config=ConsoleLogConfig(
                level=LogLevel.INFO,
                output_mode="file",
                destination="logs/app.log",
                pretty_print=False,
            ),
        ),
    ],
)
```

### Factory Functions

For convenience, use the built-in factory functions:

```python
from cl import (
    create_console_config,
    create_file_config,
    create_console_file_config,
    create_console_datadog_config,
    create_console_langsmith_config,
    LogLevel
)

# Simple console configuration
config = create_console_config(level=LogLevel.DEBUG)

# File-only configuration
config = create_file_config(
    file_path="logs/app.log",
    level=LogLevel.INFO
)

# Console + File
config = create_console_file_config(
    file_path="logs/app.log",
    level=LogLevel.INFO,
    pretty_print=True
)

# Console + Datadog
config = create_console_datadog_config(
    datadog_api_key="your-api-key",
    datadog_service="my-service",
    datadog_env="production"
)

# Console + LangSmith
config = create_console_langsmith_config(
    api_key="your-langsmith-api-key",
    project_name="observability",
    tags=["cl", "staging"]
)
```

## Using Decorators

### Basic Decorator Usage

```python
from cl import log_call, LogLevel

@log_call()
async def process_data(data_id: str):
    """Automatically logs function entry and exit."""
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
from cl import log_call, LogDecoratorConfig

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
from cl import log_call, get_logger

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

## Logging OpenAI-compatible calls (`cl.llm`)

`LLMCall` writes one record per LLM call, built from a fixed whitelist of scalar
fields: source label, requested and resolved model, backend, stream flag,
message and tool counts, `max_tokens`, `temperature`, token counts, finish
reason, `ttfb_ms`, `chunk_count`, status code, `error_class` and `error_type`.
Message content, tool arguments, bodies, headers, API keys, upstream text and URL
query strings are never read into the record. The fields live under
`metadata["llm"]`; the conversation key goes in `session_id`.

```python
from cl import LLMCall, get_logger
from cl.llm import adopt_trace_id, resolve_conversation_id, resolve_source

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
from cl.llm_httpx import LLMLoggingTransport  # AsyncLLMLoggingTransport for async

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
from cl.llm_asgi import LLMLoggingMiddleware, get_llm_call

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
from cl import log_call, safe_log_config

@log_call(config=safe_log_config(), action_name="chat")
async def chat(**kwargs): ...
```

## Correlation and Tracing

### Using CorrelationManager

```python
from cl import correlation_manager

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
from cl import CrewLogger, ConsoleLogConfig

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
from cl import MultiTenant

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

## Multi-Handler Setup

### Console + File

```python
from cl import CrewLogger, create_console_file_config

config = create_console_file_config(
    file_path="logs/application.log",
    level=LogLevel.INFO,
    pretty_print=True
)

logger = CrewLogger(config, "my_app")
```

Add per-log tags for LangSmith:

```python
await logger.info(
    "LangSmith log with extra tags",
    extra={"langsmith_tags": ["experiment:A", "tenant:demo"]},
)
```

### Console + Cloud

```python
from cl import CrewLogger, create_console_datadog_config

config = create_console_datadog_config(
    datadog_api_key="your-api-key",
    datadog_service="my-service",
    datadog_env="production"
)

logger = CrewLogger(config, "my_app")
```

### Custom Multi-Handler

```python
from cl import (
    ConsoleLogConfig,
    DatadogLogConfig,
    CrewLogger,
    LogLevel,
    MultiHandlerLogConfig,
)
from cl.configs import HandlerConfig

config = MultiHandlerLogConfig(
    level=LogLevel.INFO,
    handlers=[
        HandlerConfig(
            type="console",
            config=ConsoleLogConfig(level=LogLevel.INFO, pretty_print=True),
        ),
        HandlerConfig(
            type="file",
            config=ConsoleLogConfig(
                level=LogLevel.INFO,
                output_mode="file",
                destination="logs/app.log",
                pretty_print=False,
            ),
        ),
        HandlerConfig(
            type="cloud",
            config=datadog_config,
            platform_config=datadog_config.to_platform_config(),
        )
    ]
)

logger = CrewLogger(config, "my_app")
```

## Cloud Integrations

### Datadog

```python
from cl import CrewLogger, DatadogLogConfig

config = DatadogLogConfig(
    api_key="your-datadog-api-key",
    service="my-service",
    env="production",
    level=LogLevel.INFO
)

logger = CrewLogger(config, "my_app")
```

### LangSmith

```python
from cl import CrewLogger, create_console_langsmith_config

config = create_console_langsmith_config(
    api_key="your-langsmith-api-key",
    project_name="observability",
    tags=["cl", "production"]
)

logger = CrewLogger(config, "my_app")
```

### AWS CloudWatch (Coming Soon)

```python
from cl import CrewLogger, AWSCloudWatchLogConfig

config = AWSCloudWatchLogConfig(
    log_group="my-log-group",
    log_stream="my-log-stream",
    aws_region="us-east-1",
    level=LogLevel.INFO
)

logger = CrewLogger(config, "my_app")
```

### GCP Logging (Coming Soon)

```python
from cl import CrewLogger, GCPLoggingConfig

config = GCPLoggingConfig(
    project_id="my-project",
    log_name="my-log",
    level=LogLevel.INFO
)

logger = CrewLogger(config, "my_app")
```

## Common Patterns

### Global Logger Pattern

```python
from cl import get_logger, set_global_logger, CrewLogger, ConsoleLogConfig

# Option 1: Use default global logger (colored console + /logs file output)
# Override file path with CL_DEFAULT_LOG_PATH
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
from cl import log_call, HTTPDetails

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
from cl import CrewLogger, ConsoleLogConfig, LogLevel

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
from cl import CrewLogger, ConsoleLogConfig, LogLevel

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

- [API Reference](./API_REFERENCE.md) - Complete API documentation
- [Examples](./examples/) - Working example scripts
- [Architecture](./documentation/architecture.md) - Design and architecture details
- [AI Agent Guide](./.ai/context.md) - Quick reference for AI agents
