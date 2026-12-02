# CrewLogger

[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

A flexible, async-first structured logging library for Python with support for multiple handlers, cloud providers, distributed tracing, and multi-tenancy.

## Features

- **Async-first design** - Non-blocking logging for high-performance applications
- **Structured logging** - JSON-based logs with entities, actions, and context
- **Multiple handlers** - Console, file, and cloud output simultaneously
- **Cloud integrations** - Datadog, AWS CloudWatch, GCP, Azure support
- **LangSmith observability** - Stream structured logs alongside LangChain traces
- **Distributed tracing** - Built-in correlation with trace/span IDs
- **Decorator logging** - Automatic function entry/exit logging with `@log_call`
- **Multi-tenant support** - Tenant context for SaaS applications
- **Colored console output** - ANSI colors for better visibility

## Installation

> The distribution is named `cl` (import name `cl`). The name `cl` on PyPI belongs to
> an unrelated project, so `pip install cl` does **not** install this library: install it
> from source as shown below.

```bash
pip install "git+https://github.com/datacrew-space/crew-logger"

# With Datadog support
pip install "cl[datadog] @ git+https://github.com/datacrew-space/crew-logger"

# With LangSmith support
pip install "cl[langsmith] @ git+https://github.com/datacrew-space/crew-logger"

# With all extras
pip install "cl[all] @ git+https://github.com/datacrew-space/crew-logger"
```

## TypeScript

`ts/` holds `crew-logger-ts`, a dependency-free TypeScript sibling that writes the same
Datadog-shaped record and propagates a `trace_id` between browser and backend. It is not published
to a registry; see [ts/README.md](./ts/README.md).

## Quick Start

```python
import asyncio
from cl import CrewLogger, ConsoleLogConfig, LogLevel

async def main():
    config = ConsoleLogConfig(level=LogLevel.INFO)
    logger = CrewLogger(config, "my_app")

    await logger.info("Application started")
    await logger.warning("This is a warning")
    await logger.error("Something went wrong")

    await logger.close()

asyncio.run(main())
```

## Logging from synchronous code

Async code keeps `await logger.info(...)`. Use the `_sync` methods only in sync
code: `log_sync`, `debug_sync`, `info_sync`, `warning_sync`, `error_sync`,
`exception_sync` and `critical_sync`. They take the same arguments as the async
methods and return `None`. Calling the async methods without `await` creates a
coroutine that never runs and logs nothing.

With no running loop the entry is written before the call returns. When called
from a sync function inside a running loop, the write is scheduled without
blocking, and `await logger.flush()` or `await logger.close()` waits for it. A
failed scheduled write is reported on stderr.

## Using the Decorator

```python
from cl import log_call

@log_call(action_name="process", include_params=True)
async def process_data(data_id: str):
    # Automatically logs entry, exit, duration, and errors
    return {"status": "processed"}
```

## Structured Logging with Context

```python
from cl import LogEntity

entity = LogEntity(type="dataset", id="ds_123", name="Sales Data")

await logger.info(
    "Dataset processed",
    entity=entity,
    action="process_dataset",
    duration_ms=1500,
    extra={"rows": 10000}
)
```

## Multi-Handler Configuration

```python
from cl import create_console_file_config

config = create_console_file_config(
    file_path="logs/app.log",
    level=LogLevel.INFO,
    pretty_print=True
)
logger = CrewLogger(config, "my_app")
```

## Documentation

| Document | Description |
|----------|-------------|
| [USAGE.md](./USAGE.md) | Comprehensive usage guide |
| [API_REFERENCE.md](./API_REFERENCE.md) | Complete API documentation |
| [docs/getting-started.md](./docs/getting-started.md) | Step-by-step introduction |
| [docs/configuration.md](./docs/configuration.md) | Configuration options |
| [docs/best-practices.md](./docs/best-practices.md) | Recommended patterns |
| [examples/](./examples/) | Working example scripts |

### For AI Agents

See [.ai/context.md](./.ai/context.md) for a quick reference guide optimized for AI agents.

## Key Components

| Component | Import | Description |
|-----------|--------|-------------|
| `CrewLogger` | `from cl import CrewLogger` | Main logger class |
| `ConsoleLogConfig` | `from cl import ConsoleLogConfig` | Console configuration |
| `LogLevel` | `from cl import LogLevel` | Log levels (DEBUG, INFO, etc.) |
| `LogEntity` | `from cl import LogEntity` | Entity context for logs |
| `HTTPDetails` | `from cl import HTTPDetails` | HTTP request details |
| `log_call` | `from cl import log_call` | Function logging decorator |
| `get_logger` | `from cl import get_logger` | Get global logger |
| `correlation_manager` | `from cl import correlation_manager` | Distributed tracing |

## Log Levels

```python
LogLevel.DEBUG      # Detailed debugging information
LogLevel.INFO       # General informational messages
LogLevel.WARNING    # Warning messages for potential issues
LogLevel.ERROR      # Error messages for failures
LogLevel.CRITICAL   # Critical errors requiring immediate attention
```

## Cloud Integrations

### Datadog

```python
from cl import create_console_datadog_config

config = create_console_datadog_config(
    datadog_api_key="your-api-key",
    datadog_service="my-service",
    datadog_env="production"
)
```

### LangSmith

```python
from cl import create_console_langsmith_config

config = create_console_langsmith_config(
    api_key="your-langsmith-api-key",
    project_name="observability",
    tags=["cl", "staging"]
)

logger = CrewLogger(config, "my_app")
```

## Architecture

See [documentation/architecture.md](./documentation/architecture.md) for design details.

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
