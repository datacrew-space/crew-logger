# CrewLogger Configuration Guide

Complete guide to configuring crew-logger for different use cases.

## Table of Contents

- [Configuration Classes](#configuration-classes)
- [Console Configuration](#console-configuration)
- [File Configuration](#file-configuration)
- [Multi-Handler Configuration](#multi-handler-configuration)
- [Cloud Configurations](#cloud-configurations)
- [Factory Functions](#factory-functions)
- [Common Settings](#common-settings)
- [Environment-Specific Configurations](#environment-specific-configurations)

## Configuration Classes

CrewLogger uses configuration classes to define logging behavior:

| Class | Purpose |
|-------|---------|
| `ConsoleLogConfig` | Console/stdout output |
| `DatadogLogConfig` | Datadog cloud logging |
| `AWSCloudWatchLogConfig` | AWS CloudWatch |
| `GCPLoggingConfig` | Google Cloud Logging |
| `AzureLogAnalyticsConfig` | Azure Log Analytics |
| `LangSmithLogConfig` | LangSmith observability |
| `MultiHandlerLogConfig` | Multiple handlers |

## Console Configuration

### Basic Console Setup

```python
from crew_logger import ConsoleLogConfig, LogLevel

config = ConsoleLogConfig(
    level=LogLevel.INFO
)
```

### All Console Options

```python
config = ConsoleLogConfig(
    # Log level filtering
    level=LogLevel.INFO,           # Minimum level to log

    # Output format
    format="json",                 # "json" or "text"
    pretty_print=False,            # Pretty-print JSON output

    # Buffering
    batch_size=100,                # Queued network entries sent per batch (console/file are never buffered)
    flush_interval=30,             # Seconds between network sends
    max_buffer_size=1000,          # Maximum queued network entries

    # Features
    correlation_enabled=True,      # Enable correlation tracking
    include_traceback=True         # Include stack traces for errors
)
```

### Development vs Production

```python
# Development: Pretty output, all levels
dev_config = ConsoleLogConfig(
    level=LogLevel.DEBUG,
    pretty_print=True
)

# Production: Compact JSON, INFO and above
prod_config = ConsoleLogConfig(
    level=LogLevel.INFO,
    format="json",
    pretty_print=False
)
```

## File Configuration

### Using Factory Function

```python
from crew_logger import create_file_config, LogLevel

config = create_file_config(
    file_path="logs/application.log",
    level=LogLevel.INFO
)
```

### Combined Console + File

```python
from crew_logger import create_console_file_config

config = create_console_file_config(
    file_path="logs/app.log",
    level=LogLevel.INFO,
    pretty_print=True
)
```

### File Handler Notes

- Directory is created automatically if it doesn't exist
- Logs are appended to existing files
- Consider log rotation for production (not built-in)

## Multi-Handler Configuration

### Basic Multi-Handler

```python
from crew_logger import ConsoleLogConfig, LogLevel, MultiHandlerLogConfig
from crew_logger.configs import HandlerConfig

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
    ],
)
```

### Handler Types

| Type | Description |
|------|-------------|
| `"console"` | Standard output |
| `"file"` | File output |
| `"cloud"` | Cloud provider (requires `cloud_config`) |

### Cloud Handler in Multi-Handler

```python
from crew_logger import ConsoleLogConfig, DatadogLogConfig, LogLevel, MultiHandlerLogConfig
from crew_logger.configs import HandlerConfig

datadog_config = DatadogLogConfig(
    api_key="your-api-key",
    service="my-service",
    env="production",
    level=LogLevel.INFO,
)

config = MultiHandlerLogConfig(
    level=LogLevel.INFO,
    handlers=[
        HandlerConfig(type="console", config=ConsoleLogConfig(level=LogLevel.INFO)),
        HandlerConfig(
            type="cloud",
            config=datadog_config,
            platform_config=datadog_config.to_platform_config(),
        ),
    ],
)
```

## Cloud Configurations

### Datadog

```python
from crew_logger import DatadogLogConfig, LogLevel

config = DatadogLogConfig(
    api_key="your-datadog-api-key",
    service="my-service",
    env="production",
    level=LogLevel.INFO,

    # Optional
    source="python",
    hostname="server-01",
    tags=["team:backend", "version:1.0"]
)
```

### Console + Datadog

```python
from crew_logger import create_console_datadog_config

config = create_console_datadog_config(
    datadog_api_key="your-api-key",
    datadog_service="my-service",
    datadog_env="production",
    level=LogLevel.INFO
)
```

### LangSmith

```python
from crew_logger import LangSmithLogConfig, LogLevel

config = LangSmithLogConfig(
    api_key="your-langsmith-api-key",
    project_name="observability",
    tags=["crew-logger", "production"],
    level=LogLevel.INFO,
)
```

Per-run tags:

```python
await logger.info(
    "Tagged LangSmith run",
    extra={"langsmith_tags": ["experiment:A", "tenant:demo"]},
)
```

### Console + LangSmith

```python
from crew_logger import create_console_langsmith_config

config = create_console_langsmith_config(
    api_key="your-langsmith-api-key",
    project_name="observability",
    tags=["crew-logger", "production"],
    level=LogLevel.INFO,
)
```

### AWS, GCP and Azure are not implemented

`AWSCloudWatchLogConfig`, `GCPLoggingConfig` and `AzureLogAnalyticsConfig` exist, but their handlers
raise `NotImplementedError` when constructed. `CrewLogger` catches that, prints a warning on stderr and
runs without that output, so a logger built from one of them writes nothing to the cloud. Use console,
file, Datadog or LangSmith instead.

## Factory Functions

Quick configuration creation:

| Function | Output |
|----------|--------|
| `create_console_config()` | Console only |
| `create_file_config()` | File only |
| `create_console_file_config()` | Console + File |
| `create_console_datadog_config()` | Console + Datadog |
| `create_file_datadog_config()` | File + Datadog |
| `create_console_file_datadog_config()` | All three |
| `create_langsmith_config()` | LangSmith only |
| `create_console_langsmith_config()` | Console + LangSmith |
| `create_console_file_langsmith_config()` | Console + file + LangSmith |

### Examples

```python
from crew_logger import (
    create_console_config,
    create_file_config,
    create_console_file_config,
    create_console_datadog_config,
    create_console_langsmith_config,
    LogLevel
)

# Console only
console = create_console_config(level=LogLevel.DEBUG)

# File only
file = create_file_config(
    file_path="logs/app.log",
    level=LogLevel.INFO
)

# Console + File
both = create_console_file_config(
    file_path="logs/app.log",
    level=LogLevel.INFO,
    pretty_print=True
)

# Console + Datadog
cloud = create_console_datadog_config(
    datadog_api_key="key",
    datadog_service="service",
    datadog_env="prod"
)

# Console + LangSmith
langsmith = create_console_langsmith_config(
    api_key="your-langsmith-api-key",
    project_name="observability",
    tags=["crew-logger", "prod"],
    level=LogLevel.INFO,
)
```

## Common Settings

### Log Level

```python
from crew_logger import LogLevel

# Available levels (in order of severity)
LogLevel.DEBUG      # Most verbose
LogLevel.INFO       # Normal operations
LogLevel.WARNING    # Potential issues
LogLevel.ERROR      # Errors
LogLevel.CRITICAL   # Critical failures
```

### Batch Size and Flush Interval

```python
config = ConsoleLogConfig(
    batch_size=50,        # Send network entries every 50
    flush_interval=10,    # Or every 10 seconds
    max_buffer_size=500   # Maximum queued network entries
)
```

### Events

`accept_events` says whether a handler is sent [Events](./usage.md#events-and-notifications).

| Config | Default |
|--------|---------|
| `ConsoleLogConfig` (console and file) | `True` |
| Datadog, LangSmith, HTTP and other configs | `False` |

With `False`, a `Log` or `NotificationLog` still arrives as an ordinary line, filtered by level, with the same
`id` but without the `event` data or its `attributes`. An `Event` or `Notification` with no level is not sent
to that handler at all. Turn it on to send both:

```python
config = DatadogLogConfig(api_key="your-api-key", accept_events=True)
```

A class you derive from `LogConfig` defaults to `False`; one derived from `ConsoleLogConfig` inherits `True`.

With `accept_events=False` and `correlation_enabled=False`, that ordinary line has neither the trace id nor
the trace link, even for a `NotificationLog`.

### Trace Links

`trace_url` is a template for the link from a
[Notification](./usage.md#finding-the-process-that-sent-a-notification) back to the process that sent it:

```python
config = ConsoleLogConfig(trace_url="https://traces.example.com/t/{trace_id}")
```

`{trace_id}` is replaced by the Notification's trace id, URL-quoted. It is the only placeholder allowed and
it is optional, so a plain link such as one to your source code works. The template must be an absolute http
or https URL with no user or password in it, at most 2000 characters, and `{trace_id}` cannot be in the host
or the port. Anything else raises `LogTraceURLError` (a `LogConfigError`) when the config is built, and again
when the logger is created, which covers a config subclass whose `__post_init__` skips `super()`. There is no default
and no environment variable. If a filled-in link would not meet these rules (a very long trace id), the
Notification is written without one.

The logger reads the setting from the config you give it. With several handlers, set it on the outer one
(`build_config(console, file, trace_url=...)` or `MultiHandlerLogConfig(trace_url=...)`); on a handler's
own config inside it, it has no effect.

### Correlation Tracking

```python
config = ConsoleLogConfig(
    correlation_enabled=True  # Enable trace/span IDs
)
```

## Environment-Specific Configurations

### Using Environment Variables

```python
import os
from crew_logger import ConsoleLogConfig, LogLevel, create_console_datadog_config

env = os.getenv("ENVIRONMENT", "development")

if env == "production":
    config = create_console_datadog_config(
        datadog_api_key=os.getenv("DATADOG_API_KEY"),
        datadog_service=os.getenv("SERVICE_NAME", "my-app"),
        datadog_env="production",
        level=LogLevel.INFO
    )
elif env == "staging":
    config = create_console_file_config(
        file_path="logs/staging.log",
        level=LogLevel.DEBUG,
        pretty_print=False
    )
else:
    # Development
    config = ConsoleLogConfig(
        level=LogLevel.DEBUG,
        pretty_print=True
    )
```

### Configuration Factory Pattern

```python
from crew_logger import (
    LogConfig,
    ConsoleLogConfig,
    LogLevel,
    create_console_datadog_config,
    create_console_file_config
)

def get_logger_config(environment: str) -> LogConfig:
    """Get logger configuration based on environment."""
    configs = {
        "production": lambda: create_console_datadog_config(
            datadog_api_key=os.getenv("DATADOG_API_KEY"),
            datadog_service="my-app",
            datadog_env="production",
            level=LogLevel.INFO
        ),
        "staging": lambda: create_console_file_config(
            file_path="logs/staging.log",
            level=LogLevel.DEBUG
        ),
        "development": lambda: ConsoleLogConfig(
            level=LogLevel.DEBUG,
            pretty_print=True
        )
    }

    factory = configs.get(environment, configs["development"])
    return factory()
```

## See Also

- [Getting Started](./getting-started.md) - Basic setup
- [Best Practices](./best-practices.md) - Recommended patterns
- [API Reference](./api-reference.md) - Complete API documentation
