# crew-logger

[![Python 3.13+](https://img.shields.io/badge/python-3.13+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/datacrew-space/crew-logger/blob/main/LICENSE)

Structured, async-first logging for Python services. You log a message plus named fields; crew-logger
adds a timestamp, level, trace ids and the app name, hides secrets by name, and writes one JSON (or
text) record to the places you choose: the console, a file, an HTTP endpoint, Datadog, or a
handler you write in twenty lines.

**Who it is for:** teams that run Python services (APIs, workers, agents) and want every log line to be
a queryable record, with secrets kept out of it by default, and one way to send those records to more
than one place.

**What it is not:** a drop-in replacement for the standard `logging` module (there is no `logging`
bridge), and not a log server. The distribution name is `crew-logger` and the import name is `crew_logger`.

| | |
|---|---|
| Python | 3.13 or newer |
| Required packages | `pydantic`, `typing-extensions`, `requests` |
| License | MIT |

## Install

```bash
pip install crew-logger                 # or: uv add crew-logger
pip install "crew-logger[llm]"          # optional: httpx transport for LLM call logging
pip install "crew-logger[datadog]"      # optional: Datadog handler
```

The distribution name is `crew-logger`. The old distribution name `cl` is gone (see
[Migrating from 1.x](#migrating-from-1x)).

Check that it worked:

```bash
python -c "import crew_logger; print(crew_logger.__version__)"
```

Samples here import names from `crew_logger` directly. If you prefer a short alias, `import crew_logger as cl`
is your own choice in your own code; the package does not ship a `cl` module.

## Quick start (60 seconds)

```python
import asyncio

from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel


async def main():
    logger = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO, format="text"), "my_app")

    await logger.info("order paid", action="charge", user="u-42", duration_ms=130)
    await logger.warning("card nearly expired", user="u-42")
    await logger.error("payment failed", error="card declined")

    await logger.close()  # flushes anything still buffered


asyncio.run(main())
```

It prints one colored line per call:

```text
[2026-12-02T15:11:12.824805Z] INFO crew_logger.my_app: order paid
[2026-12-02T15:11:12.825621Z] WARNING crew_logger.my_app: card nearly expired
[2026-12-02T15:11:12.826108Z] ERROR crew_logger.my_app: payment failed | error=card declined
```

Things to know on day one:

- Every log method is a coroutine: `await logger.info(...)`. In plain synchronous code use
  `logger.info_sync(...)` (also `debug_sync`, `warning_sync`, `error_sync`, `exception_sync`,
  `critical_sync`, `log_sync`). Calling an async method without `await` logs nothing.
- Extra keyword arguments become fields in the record (under `extra`). Use them for context instead of
  building a long message string.
- What a call guarantees when it returns (details in [Usage](https://github.com/datacrew-space/crew-logger/blob/main/docs/usage.md#when-is-a-line-written)):
  `await logger.warning(...)` and `logger.warning_sync(...)` have both written the entry to the console and
  the file, in call order, even inside a running event loop. Network handlers (HTTP, Datadog)
  never block the event loop: their entries are queued and sent when `batch_size` wait, on the interval, on
  `flush()`/`close()` and at exit. Call `await logger.close()` before the program exits.
- The app name is prefixed: `my_app` is recorded as `crew_logger.my_app`.
- `format="json"` (the default) prints the full record as JSON. `format="text"` prints the message line
  (and the error text) only, so fields passed as keyword arguments are not shown there.

## Choose an output

| You want to... | Use | Runnable sample |
|---|---|---|
| See logs while developing, or move away from `print()` | `ConsoleLogConfig` (text or JSON) | [examples/print_to_console.py](https://github.com/datacrew-space/crew-logger/blob/main/examples/print_to_console.py) |
| Keep a plain file | `create_file_config("logs/app.log")`, or both outputs with `create_console_file_config(...)` | [examples/custom_handlers.py](https://github.com/datacrew-space/crew-logger/blob/main/examples/custom_handlers.py) |
| Open the logs in a spreadsheet | A small custom handler built on `LogHandler` | [examples/csv_handler.py](https://github.com/datacrew-space/crew-logger/blob/main/examples/csv_handler.py) |
| Send logs to a service over HTTP, such as an activity log | `HttpLogHandler` | [examples/api_handler.py](https://github.com/datacrew-space/crew-logger/blob/main/examples/api_handler.py) |
| Send logs to Datadog | `create_console_datadog_config(...)` (extra `datadog`) | [examples/example_datadog_simple.py](https://github.com/datacrew-space/crew-logger/blob/main/examples/example_datadog_simple.py) |

AWS CloudWatch, Google Cloud Logging and Azure Log Analytics have config classes but are **not
implemented**: building a logger for one prints a warning on stderr and that output is skipped. The
Datadog handler is not run against the live service by this repository's tests.

The print, CSV and HTTP samples are small, run with only crew-logger installed, and each has a test in
[tests/test_examples.py](https://github.com/datacrew-space/crew-logger/blob/main/tests/test_examples.py). Each one logs a fake `api_key` and shows it written as
`[REDACTED]`.

### A handler is a small class

Anything that can take a batch of entries is a handler. This one prints a line per entry:

```python
import asyncio
from typing import List

from crew_logger import ConsoleLogConfig, CrewLogger, LogEntry, MultiHandlerLogConfig
from crew_logger.handlers.base import LogHandler


class OneLineHandler(LogHandler):
    async def write(self, entries: List[LogEntry]) -> bool:
        for entry in entries:
            print(entry.level.value, entry.message)
        return True  # True means the batch was written

    async def flush(self) -> bool:
        return True


async def main():
    # handlers=[] starts a logger with no built-in output; then add your own.
    logger = CrewLogger(MultiHandlerLogConfig(handlers=[]), "my_app")
    logger.handlers.append(OneLineHandler(ConsoleLogConfig()))
    await logger.info("hello from a custom handler")
    await logger.close()


asyncio.run(main())
```

If a handler raises, the logger reports it on stderr and carries on; a handler that returns `False` is
counted as failed. Either way a broken log destination does not crash your app, and the failed batch is
**dropped**, not queued for later. The [CSV](https://github.com/datacrew-space/crew-logger/blob/main/examples/csv_handler.py) and [HTTP](https://github.com/datacrew-space/crew-logger/blob/main/examples/api_handler.py)
samples show a file writer that drops no field and a network writer that retries only timeouts, connection
errors, 429 and 5xx (never other 4xx), sends one `Idempotency-Key` per batch, and can block a log call for up to
attempts x timeout plus backoff. The key only prevents duplicates if the server honours it; without that, a
retry after a timeout can store a batch twice.

## Decorators

`@log_call` writes one record when the function finishes: its duration, `success` or `error`, and the
exception if one was raised (the exception is re-raised). It works on sync and async functions.

```python
import asyncio

from crew_logger import ConsoleLogConfig, CrewLogger, LogLevel, log_call, set_global_logger

logger = CrewLogger(ConsoleLogConfig(level=LogLevel.INFO), "my_app")
set_global_logger(logger)  # the decorator logs to the global logger unless given one


@log_call(action_name="charge", include_params=True)
async def charge(*, order_id, api_key):
    return {"status": "ok"}


async def main():
    await charge(order_id="A-1", api_key="demo-key-not-real-123")
    await logger.close()  # without this the record can stay in the buffer


asyncio.run(main())
```

- `include_params=True` adds the function's **keyword** arguments to `extra.parameters`. Positional
  arguments are not recorded. Secret-looking names are `[REDACTED]`, and values that are not strings or
  numbers appear as their type name (`<dict>`).
- Pass `logger=...` to use a specific logger, or `logger_getter=...` to look one up at call time.
- Without `set_global_logger`, `get_logger()` creates a default logger that writes to the console and to
  `/logs/crew_logger.log` (change the path with the `CREW_LOGGER_DEFAULT_LOG_PATH` environment variable). If that file
  cannot be created, the file output is skipped with a warning.
- For routes that handle prompts, bodies or signed URLs, pass `config=safe_log_config()` (from `crew_logger`):
  it records only the method, a URL with the query removed, and the status code.

## Migrating from 2.x

3.0.0 removes LangSmith. These names are gone, with no replacement in crew-logger: the `langsmith` extra,
`LangSmithLogConfig`, `LangSmithHandler`, `create_langsmith_config`, `create_console_langsmith_config` and
`create_console_file_langsmith_config`. A config whose `cloud_provider` is `"langsmith"` prints an
"Unknown cloud provider" warning on stderr and that output is skipped.

The handler copied each log line to LangSmith as a separate run, so it never traced an agent. To trace an
agent, use the LangSmith or Langfuse SDK in your application. If you still need the handler, stay on
`crew-logger<3`.

## Migrating from 1.x

crew-logger 2.0.0 renames the package, needs Python 3.13 or newer, and writes console and file lines before
a log call returns. This table lists what to change; the full list is in the 2.0.0 entry of the changelog.

| | 1.x | 2.0.0 |
|---|---|---|
| Install | `pip install "cl @ git+..."` | `pip install crew-logger` (extras: `crew-logger[llm]`, ...) |
| Import | `import cl`, `from cl import ...` | `import crew_logger`, `from crew_logger import ...` |
| Submodules | `cl.handlers.base`, `cl.redaction`, ... | `crew_logger.handlers.base`, `crew_logger.redaction`, ... |
| Default log path variable | `CL_DEFAULT_LOG_PATH` | `CREW_LOGGER_DEFAULT_LOG_PATH` (the old name is ignored) |
| Default log file | `/logs/cl.log` | `/logs/crew_logger.log` |
| Buffering | Entries buffered for `batch_size` or `flush_interval` before any handler saw them | Console and file are written by the call itself (`await` uses a writer thread, so the loop is not blocked). `batch_size`, `max_buffer_size` and `flush_interval` now govern only network handlers; `logger.buffer` is empty between calls |
| stderr prefix of the logger's own warnings | `[cl.logger] ...` | `[crew_logger.logger] ...` (anything that matches on the old text must change) |
| mypy override | `module = "cl.*"` | `module = "crew_logger.*"` |
| Python | 3.8 or newer | 3.13 or newer |
| A `*_sync` call with an invalid entry (for example an unknown level) inside a running loop | Printed `sync log write failed` on stderr | Raises, as it already did without a loop |

There is no `cl` compatibility package and no shim: `import cl` fails once you install 2.0.0. The old `cl`
1.x wheels stay where they are, so pin them until you migrate. Uninstall `cl` before installing
`crew-logger` so the old package does not linger in the environment.

## Secret hiding, and its limits

Since 1.7.0 crew-logger replaces a value with `[REDACTED]` when the **name** it is stored under looks
like a credential. Matching ignores case, `_`, `-`, spaces and camelCase, so `api_key`, `X-API-Key` and
`openaiApiKey` all match. It covers API keys, tokens, secrets, passwords, authorization and cookie
headers, private keys, credentials and connection strings. Counters such as `total_tokens` and names
such as `key`, `session_id` and `author` are kept.

```python
import asyncio

from crew_logger import ConsoleLogConfig, CrewLogger, register_sensitive_names


async def main():
    logger = CrewLogger(ConsoleLogConfig(), "my_app")
    register_sensitive_names("ssn")  # add your own names; the defaults cannot be turned off

    fake = "not-a-real-value"
    await logger.info("signed in", api_key=fake, ssn=fake, plan="pro")
    # the record has: "extra": {"api_key": "[REDACTED]", "ssn": "[REDACTED]", "plan": "pro"}

    await logger.close()


asyncio.run(main())
```

It applies to `extra`, `metadata`, the entity, the error, HTTP details, decorator parameters and every
built-in handler. A handler you write is covered too if it builds its output from `entry.to_dict()`, as
the samples do.

What it does **not** do (the full list is in [SECURITY.md](https://github.com/datacrew-space/crew-logger/blob/main/SECURITY.md)):

- It never looks at what a value looks like. A secret inside a message
  (`logger.info(f"key is {key}")`) or inside exception text is written as is. Pass it as a named field
  instead.
- It does not catch bodies that are neither JSON nor form-encoded, or URL query names that are not on
  its list.
- A value stored under a name that does not look like a credential (`note="<a token>"`) is not hidden.
- The TypeScript package has no redaction.

## Configuration

Build a config object, then pass it to `CrewLogger(config, "app_name")`.

```python
from crew_logger import ConsoleLogConfig, LogLevel, create_console_file_config

console_only = ConsoleLogConfig(
    level=LogLevel.INFO,        # DEBUG, INFO, WARNING, ERROR, CRITICAL
    format="json",              # "json" or "text"
    pretty_print=False,         # indent the JSON for reading
    batch_size=100,             # write after this many buffered entries
    flush_interval=30,          # or every this many seconds
    max_buffer_size=1000,       # flush early past this size
    correlation_enabled=True,   # attach trace and span ids
    include_traceback=True,     # include stack traces on errors
)

console_and_file = create_console_file_config(
    file_path="logs/app.log",
    level=LogLevel.INFO,
    pretty_print=False,
)
```

Other helpers: `create_console_config`, `create_file_config`, `create_console_datadog_config`, and `build_config` / `MultiHandlerLogConfig` to combine outputs. Each
output can have its own level. See [docs/configuration.md](https://github.com/datacrew-space/crew-logger/blob/main/docs/configuration.md) for every option.

Context you can attach to a call: `user=`, `action=`, `duration_ms=`, `status=`,
`entity=LogEntity(type="dataset", id="ds_1", name="Sales")`, `error=` or `exc_info=True`, and
`metadata={...}` for your own payload. `logger.start_request()` starts a trace; entries logged
afterwards carry its `trace_id`.

## LLM logging

`LLMCall` writes one safe record per LLM call: model, endpoint, token counts, finish reason, timing and
status. It never reads message text, tool arguments, headers or API keys.

```python
import asyncio

from crew_logger import ConsoleLogConfig, CrewLogger, LLMCall


async def main():
    logger = CrewLogger(ConsoleLogConfig(), "agent")
    request = {"model": "demo-model", "messages": [{"role": "user", "content": "hi"}]}

    async with LLMCall(logger, source="demo", request=request) as call:
        response = {"model": "demo-model", "usage": {"total_tokens": 3}}  # your client call
        call.observe(response)  # records usage, finish reason, resolved model

    await logger.close()


asyncio.run(main())
```

The record lives under `metadata["llm"]`. For code that makes or serves LLM requests there are two
drop-ins with no call-site changes: `crew_logger.llm_httpx.LLMLoggingTransport` (and an async variant) for
`httpx` and the `openai` SDK, and `crew_logger.llm_asgi.LLMLoggingMiddleware` for any ASGI app. The httpx
transport needs the `llm` extra. Streaming responses are handled. Details are in the module docstrings
of `crew_logger.llm`, `crew_logger.llm_httpx` and `crew_logger.llm_asgi`.

## TypeScript package

[`ts/`](https://github.com/datacrew-space/crew-logger/tree/main/ts) holds `crew-logger-ts` (version 0.1.1), a dependency-free TypeScript sibling that writes
the same Datadog-shaped record and passes a `trace_id` between browser and backend. It is **not
published to any registry**; build it from source, see [ts/README.md](https://github.com/datacrew-space/crew-logger/blob/main/ts/README.md). It has no
redaction.

## Development

```bash
uv sync
uv run pytest tests/
uv run ruff check .
uv run ruff format --check .
cd ts && npm ci && npm test
```

See [CONTRIBUTING.md](https://github.com/datacrew-space/crew-logger/blob/main/CONTRIBUTING.md). Report security problems privately, see
[SECURITY.md](https://github.com/datacrew-space/crew-logger/blob/main/SECURITY.md).

## More documentation

| Document | Description |
|----------|-------------|
| [docs/getting-started.md](https://github.com/datacrew-space/crew-logger/blob/main/docs/getting-started.md) | Step-by-step introduction |
| [docs/usage.md](https://github.com/datacrew-space/crew-logger/blob/main/docs/usage.md) | Longer usage guide |
| [docs/configuration.md](https://github.com/datacrew-space/crew-logger/blob/main/docs/configuration.md) | Every configuration option |
| [docs/api-reference.md](https://github.com/datacrew-space/crew-logger/blob/main/docs/api-reference.md) | API reference |
| [docs/best-practices.md](https://github.com/datacrew-space/crew-logger/blob/main/docs/best-practices.md) | Recommended patterns |
| [docs/architecture.md](https://github.com/datacrew-space/crew-logger/blob/main/docs/architecture.md) | Design notes |
| [docs/console-colors.md](https://github.com/datacrew-space/crew-logger/blob/main/docs/console-colors.md) | Console colours |
| [docs/releasing.md](https://github.com/datacrew-space/crew-logger/blob/main/docs/releasing.md) | How releases work |
| [examples/](https://github.com/datacrew-space/crew-logger/tree/main/examples) | All example scripts |
| [CHANGELOG.md](https://github.com/datacrew-space/crew-logger/blob/main/CHANGELOG.md) | Release notes |

Coding agents working in this repository should read [AGENTS.md](https://github.com/datacrew-space/crew-logger/blob/main/AGENTS.md).

## License

MIT. See [LICENSE](https://github.com/datacrew-space/crew-logger/blob/main/LICENSE).
