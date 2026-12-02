# Changelog

## 1.7.0

Secrets are now hidden by name in everything crew-logger writes. Name based only: no value-pattern detection.

- New `cl.redaction` module (standard library only): case, separator and camelCase insensitive name
  matching; recursion through dicts, lists, tuples, sets, dataclasses and pydantic models; JSON and form
  bodies and URL userinfo, query and fragment; bounded depth, cycle safe, input never mutated; on error the
  value is dropped and the event is kept.
- Applied in `LogEntry.to_dict` (`extra`, `metadata`, entity, error, `http_details`), the Datadog handler,
  the `HTTPDetails`, `LogEntry` and `LogEntity` reprs, `DefaultResultProcessor` and `_sanitize_params`.
- New `cl.register_sensitive_names(*names)`. A custom `sensitive_params` now adds to the defaults.
- Behaviour change: the decorator placeholder is `[REDACTED]` instead of `***`.
- Token counts (`total_tokens`, ...) and `key`, `session_id`, `author` are still logged.
- SECURITY.md lists what is still not covered (free-text messages, exception text).

## 1.6.0

First public copy of the source. The Python package keeps the distribution and import name `cl` and
its 1.6.0 behaviour. The TypeScript package `crew-logger-ts` is at 0.1.1.

- Examples, test fixtures and docs use neutral names; no behaviour change.
- Install instructions use a source install: the name `cl` on PyPI is an unrelated project.
- Packaging, publishing and agent files from the earlier private repository are not included.
