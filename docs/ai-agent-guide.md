# CrewLogger - AI Agent Integration Guide

A guide specifically optimized for AI agents integrating with the cl library.

## Quick Facts

| Aspect | Detail |
|--------|--------|
| **Language** | Python 3.8+ |
| **Type** | Async-first structured logging |
| **Main Class** | `CrewLogger` |
| **Config Class** | `ConsoleLogConfig`, `DatadogLogConfig`, etc. |
| **Decorator** | `@log_call` |
| **Package** | `cl` |

## Package Installation (pip)

```bash
pip install "git+https://github.com/datacrew-space/crew-logger"
pip install "cl[datadog] @ git+https://github.com/datacrew-space/crew-logger"
pip install "cl[langsmith] @ git+https://github.com/datacrew-space/crew-logger"
```

> Use the package root imports (`from cl import ...`) when integrating
> into external projects that only have the installed wheel.

## Import Patterns

```python
# Most common imports
from cl import CrewLogger, ConsoleLogConfig, LogLevel

# With entities
from cl import CrewLogger, ConsoleLogConfig, LogLevel, LogEntity

# With decorators
from cl import log_call, LogDecoratorConfig

# With HTTP details
from cl import HTTPDetails

# With correlation
from cl import correlation_manager, Correlation

# Full import
from cl import (
    CrewLogger,
    ConsoleLogConfig,
    LogLevel,
    LogEntity,
    HTTPDetails,
    Correlation,
    MultiTenant,
    log_call,
    get_logger,
    set_global_logger,
    correlation_manager,
)
```

## Minimal Working Example

```python
import asyncio
from cl import CrewLogger, ConsoleLogConfig, LogLevel

async def main():
    config = ConsoleLogConfig(level=LogLevel.INFO)
    logger = CrewLogger(config, "my_app")
    await logger.info("Hello")
    await logger.close()

asyncio.run(main())
```

## Exception Logging (Best Practice)

```python
try:
    await run_job()
except Exception:
    await logger.exception("Job failed", extra={"job_id": "job_123"})
    raise
```

## Method Signatures

### CrewLogger Constructor

```python
CrewLogger(config: LogConfig, app_name: str)
```

### Logging Methods

```python
await logger.debug(message: str, **context) -> bool
await logger.info(message: str, **context) -> bool
await logger.warning(message: str, **context) -> bool
await logger.error(message: str, **context) -> bool
await logger.critical(message: str, **context) -> bool
await logger.log(level: LogLevel, message: str, **context) -> bool
```

### Context Parameters

| Parameter | Type | Description |
|-----------|------|-------------|
| `action` | `str` | Action name |
| `entity` | `LogEntity` | Entity being operated on |
| `user` | `str` | User identifier |
| `duration_ms` | `int` | Duration in milliseconds |
| `http_details` | `HTTPDetails` | HTTP request/response |
| `multi_tenant` | `MultiTenant` | Tenant context |
| `extra` | `dict` | Additional metadata |
| `color` | `str` | Console color |

### Lifecycle Methods

```python
await logger.flush() -> bool    # Flush buffered logs
await logger.close() -> None    # Cleanup and close
logger.start_request() -> str   # Start trace context
logger.end_request() -> None    # End trace context
```

## Common Configuration Patterns

### Development

```python
config = ConsoleLogConfig(level=LogLevel.DEBUG, pretty_print=True)
```

### Production Console

```python
config = ConsoleLogConfig(level=LogLevel.INFO)
```

### Console + File

```python
from cl import create_console_file_config
config = create_console_file_config(file_path="logs/app.log", level=LogLevel.INFO)
```

### Console + Datadog

```python
from cl import create_console_datadog_config
config = create_console_datadog_config(
    datadog_api_key="key",
    datadog_service="service",
    datadog_env="production"
)
```

### Console + LangSmith

```python
from cl import create_console_langsmith_config
config = create_console_langsmith_config(
    api_key="your-langsmith-api-key",
    project_name="observability",
    tags=["cl", "production"]
)

# Per-run tags
await logger.info(
    "Tagged event",
    extra={"langsmith_tags": ["experiment:A", "tenant:demo"]},
)
```

## Decorator Usage

### Basic

```python
from cl import log_call

@log_call()
async def my_function():
    pass
```

### With Options

```python
@log_call(
    action_name="custom_action",
    log_level=LogLevel.DEBUG,
    include_params=True,
    sensitive_params=["password", "token"]
)
async def my_function(user_id: str, password: str):
    pass
```

## Entity Creation

```python
entity = LogEntity(
    type="dataset",      # Required: entity type
    id="ds_123",         # Optional: identifier
    name="My Dataset",   # Optional: human name
    additional_info={}   # Optional: extra metadata
)
```

## HTTP Details

```python
http = HTTPDetails(
    method="POST",
    url="/api/data",
    status_code=201,
    response_size=1024
)

await logger.info("API call", http_details=http)
```

## Error Handling

```python
try:
    result = await operation()
except Exception as e:
    await logger.error(
        f"Failed: {e}",
        extra={"error_type": type(e).__name__}
    )
    raise
```

## Global Logger

```python
from cl import get_logger, set_global_logger

# Get default
logger = get_logger("my_app")
# Defaults to colored console output + /logs file output
# Override file path with CL_DEFAULT_LOG_PATH

# Set custom
custom_logger = CrewLogger(config, "my_app")
set_global_logger(custom_logger)
```

## File Structure

```
cl/
├── __init__.py          # All exports
├── logger.py            # CrewLogger class
├── decorators.py        # @log_call
├── client/
│   ├── models.py        # LogEntity, HTTPDetails, etc.
│   ├── enums.py         # LogLevel
│   └── exceptions.py    # Error types
├── configs/
│   ├── console.py       # ConsoleLogConfig
│   ├── cloud.py         # DatadogLogConfig, etc.
│   └── factory.py       # Factory functions
└── handlers/
    ├── console.py       # ConsoleHandler
    ├── file.py          # FileHandler
    └── cloud/           # Cloud handlers
```

## Common Mistakes to Avoid

1. **Missing await** - All logging methods are async
2. **Not closing logger** - Always call `await logger.close()`
3. **Using sync in async** - Use async logging in async code
4. **Forgetting to import** - Import LogLevel, not just CrewLogger

## Decision Tree

```
Need logging?
├── Simple console → ConsoleLogConfig
├── Console + file → create_console_file_config()
├── Cloud logging → DatadogLogConfig or create_console_datadog_config()
├── Multiple outputs → MultiHandlerLogConfig
└── Automatic function logging → @log_call decorator
```

## Log Level Selection

| Situation | Level |
|-----------|-------|
| Debugging info | `DEBUG` |
| Normal operations | `INFO` |
| Potential issues | `WARNING` |
| Errors | `ERROR` |
| Critical failures | `CRITICAL` |

## Performance Notes

- Logs are buffered (default: 100 logs before flush)
- Auto-flush every 30 seconds
- Call `flush()` for immediate output
- Use higher log levels in production

## Related Files

- [USAGE.md](../USAGE.md) - Comprehensive examples
- [API_REFERENCE.md](../API_REFERENCE.md) - Complete API docs
- [.ai/context.md](../.ai/context.md) - Quick reference
- [.ai/examples.yaml](../.ai/examples.yaml) - Structured examples
