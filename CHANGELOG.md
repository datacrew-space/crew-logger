# Changelog

## Unreleased

- Changed: the name matcher, the walker and the JSON, form and URL handling now come from the shared
  `crew-redact` package; `crew_logger.redaction` keeps only the `[REDACTED]` text, the default `Redactor`
  and the module functions (`redact`, `redact_body`, `redact_url`, `is_sensitive_name`,
  `register_sensitive_names`; `Redactor`, `CIRCULAR`, `MAX_DEPTH`, `WALK_ERRORS` and `matches_default_names` are re-exported).
  What is hidden is unchanged (checked against the previous code over the test suite and about 80000
  generated cases: no difference). New dependency `crew-redact>=0.1.0,<0.2`; it is not published yet, so uv
  reads it from Git, pinned to one commit in `[tool.uv.sources]`. Plain `pip` needs it installed first.
- Fixed: redacting hostile JSON-like text (an unterminated or colon-less key full of escaped quotes) took time
  that grew with the square of its length (about 11 seconds for 40 KB); it is now linear.

- Breaking: the package is renamed. The distribution is `crew-logger` and the import is `crew_logger`
  (was `cl` for both). There is no `cl` shim; `cl` 1.x wheels are untouched. Also renamed:
  `CL_DEFAULT_LOG_PATH` is now `CREW_LOGGER_DEFAULT_LOG_PATH` (no fallback to the old name), the default log
  file is `/logs/crew_logger.log` (was `/logs/cl.log`), and the LangSmith default project and tag are
  `crew-logger` (were `cl`). See "Migrating from 1.x" in the README.

- Fixed: `LogEntry.create` stamped the machine's local time with a `Z` suffix. The `timestamp` is now real
  UTC (same `YYYY-MM-DDTHH:MM:SS.ffffffZ` shape). Records written by earlier versions on a non-UTC machine
  still hold local time.
- Rewrote the README: install from source, quick start, output chooser, decorators, secret hiding and its
  limits, configuration, LLM logging, TypeScript status. It no longer lists AWS, GCP and Azure as
  supported (they are not implemented).
- New examples with tests: `print_to_console.py`, `csv_handler.py`, `api_handler.py`
  (plus `demo_activity_server.py`). The CSV sample keeps every field (error, trace id, and an `extra` JSON
  column for the rest) and defuses formulas after leading whitespace. The API sample retries only
  retryable failures and sends a stable `Idempotency-Key` per batch.
- Breaking: Python 3.13 or newer is required (`requires-python >=3.13`); 3.8 to 3.12 are no longer
  supported. The package metadata uses the SPDX form (`license = "MIT"`, setuptools >= 77). The license
  is unchanged (MIT) and LICENSE is still in the wheel.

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
