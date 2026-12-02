# CrewLogger Examples

This directory contains runnable example scripts demonstrating various features of the crew-logger library.

## Quick Start

Install crew-logger first (it is not on PyPI; see the [main README](../README.md#install)):
```bash
pip install "crew-logger @ git+https://github.com/datacrew-space/crew-logger"
```

Then run any example:
```bash
python basic_usage.py
python advanced_logging.py
python custom_handlers.py
```

## Start here: print, CSV, API

Three small samples, each tested in `tests/test_examples.py`. Each logs a fake `api_key` and shows it
written as `[REDACTED]`. They need only crew-logger.

| Sample | Shows | Run |
|---|---|---|
| [`print_to_console.py`](print_to_console.py) | Moving from `print()` to the real console handler, text and JSON formats | `python print_to_console.py` |
| [`csv_handler.py`](csv_handler.py) | A custom handler: fixed header written once, correct quoting, `newline=""`, append, spreadsheet formula protection, no field dropped (the rest go into an `extra` JSON column) | `python csv_handler.py out.csv` |
| [`api_handler.py`](api_handler.py) | The real `HttpLogHandler`: bearer token from `ACTIVITY_LOG_TOKEN`, batching, timeout, non-2xx as failure, retry only for timeouts, connection errors, 429 and 5xx, one idempotency key per batch, never crashing the app | `python api_handler.py` |

`api_handler.py` runs against a throwaway local server (`demo_activity_server.py`) unless you set
`ACTIVITY_LOG_URL` and `ACTIVITY_LOG_TOKEN`. Its payload is `{"entries": [...]}` sent to a generic
`/api/v1/logs` style endpoint; a real service decides who the entries belong to from the token, not from
the body.

## Example Scripts

### `basic_usage.py`
**Difficulty:** Beginner

Demonstrates fundamental crew-logger usage:
- Creating a logger with console output
- Logging at different levels (DEBUG, INFO, WARNING, ERROR, CRITICAL)
- Adding context to log messages
- Using LogEntity for structured entity logging
- Proper cleanup with `logger.close()`

```bash
python basic_usage.py
```

### `advanced_logging.py`
**Difficulty:** Intermediate to Advanced

Demonstrates advanced features:
- Multi-handler configuration (console + file)
- HTTP details logging for API monitoring
- Correlation tracking for distributed tracing
- Multi-tenant context for SaaS applications
- Using `@log_call` decorator with sensitive parameter masking
- Error handling patterns

```bash
python advanced_logging.py
```

### `custom_handlers.py`
**Difficulty:** Intermediate

Demonstrates handler configurations:
- Console handler with JSON and text formats
- File handler setup
- Multi-handler configuration
- Batch size and flush interval options
- Log level filtering
- Colored console output

```bash
python custom_handlers.py
```

### `example_console_colors.py`
**Difficulty:** Beginner

Demonstrates console color features:
- Default colors based on log level
- Custom colors for messages
- Styled colors (bold, dim, etc.)
- Using colors with decorators

### `example_datadog_simple.py`
**Difficulty:** Intermediate

Demonstrates Datadog integration:
- Setting up Datadog handler
- Sending logs to Datadog
- Environment and service tagging

### `example_enhanced_logging.py`
**Difficulty:** Intermediate

Demonstrates enhanced logging features:
- `level_name` for custom categorization
- Optional `action` field
- Method passing for HTTP operations

### `example_global_logger_injection.py`
**Difficulty:** Intermediate

Demonstrates global logger patterns:
- Setting up a global logger
- Logger injection in decorators
- Accessing logger across modules

## Notebook Policy

This repository intentionally does not include Jupyter notebooks.
Use the Python scripts in this folder for all runnable examples.

## Common Patterns

### Quick Console Logging
```python
import asyncio
from crew_logger import CrewLogger, ConsoleLogConfig, LogLevel

async def main():
    config = ConsoleLogConfig(level=LogLevel.INFO)
    logger = CrewLogger(config, "my_app")
    await logger.info("Hello, crew-logger!")
    await logger.close()

asyncio.run(main())
```

### Using the Global Logger
```python
from crew_logger import get_logger

logger = get_logger("my_app")
# Now use logger anywhere in your code
```

### Decorator-based Logging
```python
from crew_logger import log_call

@log_call(action_name="process", include_params=True)
async def process_data(data_id: str):
    return {"status": "done"}
```

## See Also

- [Usage guide](../docs/usage.md) - Comprehensive usage guide
- [API reference](../docs/api-reference.md) - Complete API documentation
- [Getting started](../docs/getting-started.md) - Imports and a first logger
