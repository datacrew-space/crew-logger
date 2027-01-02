# Changelog

## [3.0.0](https://github.com/datacrew-space/crew-logger/compare/v2.1.0...v3.0.0) (2027-01-02)


### ⚠ BREAKING CHANGES

* **tracing:** add optional agent tracing (ADR 0001) ([#55](https://github.com/datacrew-space/crew-logger/issues/55))
* the `langsmith` extra, LangSmithLogConfig, LangSmithHandler, create_langsmith_config, create_console_langsmith_config and create_console_file_langsmith_config are removed with no replacement. Stay on crew-logger<3 if you need them. See "Migrating from 2.x" in the README.

### Features

* remove the LangSmith handler and extra ([#48](https://github.com/datacrew-space/crew-logger/issues/48)) ([8273a01](https://github.com/datacrew-space/crew-logger/commit/8273a01ed65c40e0c0eb4dd05e9c613806c1daa2))
* send a Notification to a Slack channel ([#56](https://github.com/datacrew-space/crew-logger/issues/56)) ([2169200](https://github.com/datacrew-space/crew-logger/commit/216920091c93db88625970fe00e2f6b56d6e0f81)), closes [#47](https://github.com/datacrew-space/crew-logger/issues/47)
* send a recorded Notification to a Destination ([#52](https://github.com/datacrew-space/crew-logger/issues/52)) ([2a550f9](https://github.com/datacrew-space/crew-logger/commit/2a550f929625a5dff88bd059ce4d6a479473933f))
* **tracing:** add optional agent tracing (ADR 0001) ([#55](https://github.com/datacrew-space/crew-logger/issues/55)) ([3a47865](https://github.com/datacrew-space/crew-logger/commit/3a47865e183bfe7303044d8563bfd438ae625fe9))


### Documentation

* propose optional agent tracing (ADR 0001) ([#50](https://github.com/datacrew-space/crew-logger/issues/50)) ([92a968a](https://github.com/datacrew-space/crew-logger/commit/92a968aec190312c0e3208a1679e0b15e053d2ed))

## [2.1.0](https://github.com/datacrew-space/crew-logger/compare/v2.0.1...v2.1.0) (2027-01-02)


### Features

* **events:** add Event, Log, Notification and NotificationLog ([#35](https://github.com/datacrew-space/crew-logger/issues/35)) ([77adfa0](https://github.com/datacrew-space/crew-logger/commit/77adfa0a876c8f499b6722699d6bf804cc107e0d))
* pause API router for notification policies ([#41](https://github.com/datacrew-space/crew-logger/issues/41)) ([149e7f3](https://github.com/datacrew-space/crew-logger/commit/149e7f3f0f9b33f8774aa2634c0cb3fc6a6206ae))
* repeat policies for notifications ([#37](https://github.com/datacrew-space/crew-logger/issues/37)) ([dd83156](https://github.com/datacrew-space/crew-logger/commit/dd8315661f07bcbe9a770fa9d39c47e2a80362f1))
* say that a notification condition is over without ending its pause ([#43](https://github.com/datacrew-space/crew-logger/issues/43)) ([48fc9b2](https://github.com/datacrew-space/crew-logger/commit/48fc9b2ef57fe1bf0bdf5282941331398504b1b7))

## [2.0.1](https://github.com/datacrew-space/crew-logger/compare/v2.0.0...v2.0.1) (2026-12-29)


### Documentation

* **license:** name DataCrew LLC as the copyright holder ([#29](https://github.com/datacrew-space/crew-logger/issues/29)) ([a612ae6](https://github.com/datacrew-space/crew-logger/commit/a612ae69337f1e48d96ba82c74a7c15e942d4d74))

## 2.0.0

The package has a new name and is on PyPI, and a log call now writes its line before it returns. To upgrade
from 1.x, follow "Migrating from 1.x" in the README.

### Breaking

- The package is renamed. The distribution is `crew-logger` and the import is `crew_logger`
  (was `cl` for both). There is no `cl` shim; `cl` 1.x wheels are untouched. Also renamed:
  `CL_DEFAULT_LOG_PATH` is now `CREW_LOGGER_DEFAULT_LOG_PATH` (no fallback to the old name), the default log
  file is `/logs/crew_logger.log` (was `/logs/cl.log`), and the LangSmith default project and tag are
  `crew-logger` (were `cl`). See "Migrating from 1.x" in the README.
- Python 3.13 or newer is required (`requires-python >=3.13`); 3.8 to 3.12 are no longer
  supported. The package metadata uses the SPDX form (`license = "MIT"`, setuptools >= 77). The license
  is unchanged (MIT) and LICENSE is still in the wheel.
- `await logger.info(...)` (and every awaited level method) now has the same guarantee as the sync
  methods: the entry is written to the console and file handlers, in call order, before the await returns.
  Before, awaited entries sat in a buffer until a batch, the interval, `flush()`/`close()` and could be lost
  in a killed process. The write runs on one ordered writer thread, so a stalled stdout slows that coroutine,
  not the event loop. If the awaiting task is cancelled the line is still written, exactly once. Network
  handlers stay queued and batched. `batch_size`, `max_buffer_size` and `flush_interval` now apply to the
  network queue only, and `logger.buffer` is empty between calls (code that read it must read the handler
  output instead). An awaited call costs a thread hop plus the write: about 135 us to the console and 375 us to a file, up from
  19 and 27 us when entries were buffered (10,000 lines, one machine).
- A `*_sync` call that cannot build its entry (for example an invalid level) now raises in a running
  loop too; it used to print `sync log write failed` on stderr. A handler that fails is still reported on
  stderr, not raised.

### Added

- The package is on PyPI: `pip install crew-logger`.
- `LogHandler.writes_inline` and `LogHandler.write_blocking()` (default: runs `write` on a private
  loop; overridden by the console, file, HTTP, Datadog and LangSmith handlers). Custom handlers are unchanged:
  they are treated as remote.
- New examples with tests: `print_to_console.py`, `csv_handler.py`, `api_handler.py`
  (plus `demo_activity_server.py`). The CSV sample keeps every field (error, trace id, and an `extra` JSON
  column for the rest) and defuses formulas after leading whitespace. The API sample retries only
  retryable failures and sends a stable `Idempotency-Key` per batch.

### Changed

- Lines left behind by cancelled or timed-out `await log.x()` calls while the writer is stalled are capped at
  `max_buffer_size`; the oldest are dropped, counted in `logger.dropped_entries` and reported on stderr.
  Documented that a `*_sync` call on the loop thread blocks while the writer is stuck, and that exit can hang
  on a full stdout pipe. New Linux tests cover signal re-entry and fork after an awaited log.
- Awaited log calls that arrive while the writer thread is busy now share one thread hop (at most 256 lines
  per write, no waiting for more). With 10 concurrent coroutines a line costs about 35 us to the console and
  69 us to a file instead of 91 and 280; one coroutine at a time is unchanged. Order, exactly-once on
  cancel and per-handler failure reporting are unchanged.
- Rewrote the README: install, quick start, output chooser, decorators, secret hiding and its
  limits, configuration, LLM logging, TypeScript status. It no longer lists AWS, GCP and Azure as
  supported (they are not implemented).

### Fixed

- A `*_sync` call (`log.warning_sync(...)`, `log_sync`, the `@log_call` sync path, `LLMCall.finish_sync`)
  made inside a running event loop only scheduled a task that buffered the entry, so nothing was printed
  on return, nor on the interval, only after `await log.flush()`. The entry is now written to the console
  and file handlers before the call returns, in call order, with or without a loop. Network handlers are
  queued off the event loop (never blocked on) and sent on a full batch, the interval flush,
  `flush()`/`close()` and at interpreter exit. See "When is a line written?" in `docs/usage.md`.
- The console handler did not flush stdout, so with a piped stdout (a container, a process manager)
  lines were lost when the process was killed. It now flushes after every batch.
- The interval flush never restarted after the loop it started on was closed (a logger built under
  one `asyncio.run` and used under the next); it is now restarted on the current loop.
- Entries still buffered at normal interpreter exit are now delivered (an `atexit` hook, blocking
  writes). Previously they were dropped unless the program called `await logger.close()`.
- A handler that logs through its own logger no longer deadlocks at a
  full batch; a send cancelled when its loop ends is put back and delivered at exit instead of lost; the
  exit flush has one total budget (5 s, `CREW_LOGGER_EXIT_FLUSH_SECONDS`) and reports dropped entries; a
  forked child no longer redelivers the parent's pending entries (`LogHandler.after_fork`).
- One entry that cannot be rendered (a message with a lone surrogate, an `extra` whose `__str__`
  raises) made the console and file handlers lose the rest of its batch, and told the other awaiters
  `False` (or `True` on older versions). Handlers now format and encode each entry on its own, skip the bad
  one with a count and error type on stderr, and write the rest. Only the bad entry's own await returns
  `False`. The HTTP, Datadog and LangSmith handlers skip a bad entry the same way.
- `LogEntry.create` stamped the machine's local time with a `Z` suffix. The `timestamp` is now real
  UTC (same `YYYY-MM-DDTHH:MM:SS.ffffffZ` shape). Records written by earlier versions on a non-UTC machine
  still hold local time.

## 1.7.0

Secrets are now hidden by name in everything crew-logger writes. Name based only: no value-pattern detection.

- New `cl.redaction` module (standard library only): case, separator and camelCase insensitive name
  matching; recursion through dicts, lists, tuples, sets, dataclasses and pydantic models; JSON and form
  bodies and URL userinfo, query and fragment; bounded depth, cycle safe, input never mutated; when an
  ordinary error (AttributeError, TypeError, ValueError, ...) is raised while reading a value, that value is
  replaced and the event is kept. Custom exception types raised by caller code can still propagate.
- Also hidden: `api_keys` style plurals, `client_key`, `app_key`, `consumer_key`, `subscription_key`,
  `ssh_key`, `auth`, `auth_header`, `token_value`, `cred`/`creds`. A parameter named `auth` is now hidden
  instead of logged as `<TypeName>`.
- Applied in `LogEntry.to_dict` (`extra`, `metadata`, entity, error, `http_details`), the Datadog handler,
  the `HTTPDetails`, `LogEntry` and `LogEntity` reprs, `DefaultResultProcessor` and `_sanitize_params`.
- New `cl.register_sensitive_names(*names)`. A custom `sensitive_params` now adds to the defaults.
- Behaviour change: `to_dict` returns lists for tuples and sets (JSON-equal).
- Behaviour change: the Datadog handler now sends the redacted, length-capped bodies (`request_body` 8000,
  `response_body` 2000 characters) instead of the full bodies.
- Behaviour change: the decorator placeholder is `[REDACTED]` instead of `***`.
- Token counts (`total_tokens`, ...) and `key`, `session_id`, `author` are still logged.
- SECURITY.md lists what is still not covered (free-text messages, exception text).

## 1.6.0

First public copy of the source. The Python package keeps the distribution and import name `cl` and
its 1.6.0 behaviour. The TypeScript package `crew-logger-ts` is at 0.1.1.

- Examples, test fixtures and docs use neutral names; no behaviour change.
- Install instructions use a source install: the name `cl` on PyPI is an unrelated project.
- Packaging, publishing and agent files from the earlier private repository are not included.
