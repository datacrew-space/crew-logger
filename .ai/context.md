# CrewLogger AI Context

## Overview

- Package: `cl`
- Purpose: async-first structured logging for Python applications
- Python support: 3.8+
- Primary class: `CrewLogger`
- Common config classes: `ConsoleLogConfig`, `MultiHandlerLogConfig`, `DatadogLogConfig`, `LangSmithLogConfig`

## Preferred Imports

```python
from cl import CrewLogger, ConsoleLogConfig, LogLevel
from cl import LogEntity, HTTPDetails, log_call
```

## Quick Start

```python
import asyncio
from cl import CrewLogger, ConsoleLogConfig, LogLevel

async def main():
    config = ConsoleLogConfig(level=LogLevel.INFO)
    logger = CrewLogger(config, "my_app")
    await logger.info("Application started")
    await logger.close()

asyncio.run(main())
```

## Best Practices

- Await all logging calls.
- Always call `await logger.close()` before shutdown.
- Prefer structured context over string interpolation.
- Use `entity`, `action`, `duration_ms`, and `extra` for metadata.
- Use `@log_call` for automatic function entry/exit logging.

## Common Context Fields

- `action`: operation name
- `entity`: `LogEntity` describing the resource
- `user`: user identifier
- `duration_ms`: elapsed time in milliseconds
- `http_details`: request/response metadata
- `multi_tenant`: tenant context
- `extra`: arbitrary structured metadata
