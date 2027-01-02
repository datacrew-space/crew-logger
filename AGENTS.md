# AGENTS.md

crew-logger is an async-first structured logging library for Python (distribution `crew-logger`, import `crew_logger`,
version in `pyproject.toml`) with a sibling TypeScript package in `ts/`. It hides secrets by name in
everything it writes. The repository is private today and will become public: write nothing here, in
docs, in tests or in commit messages that you would not publish.

## Module map (`src/crew_logger/`)

- `logger.py`: `CrewLogger`, the entry point. `_setup_handlers` builds handlers from the config; a handler
  that fails to build is skipped with a warning on stderr, never raised.
- `client/`: `models.py` (`LogEntry`, `LogEntity`, `HTTPDetails`), `enums.py`, `exceptions.py`, `extractors.py`.
- `configs/`: `LogConfig` and its subclasses (`console.py`, `cloud.py`, `multi_handler.py`), `factory.py`.
- `handlers/`: `base.py` (`LogHandler`), `console.py`, `file.py`, `http.py`, `cloud/` (Datadog).
  The AWS, GCP and Azure handlers raise `NotImplementedError` when constructed.
- `events.py`: the `Event`, `Log`, `Notification` and `NotificationLog` classes sent with `CrewLogger.emit`.
- `trace_links.py`: the check and fill for `trace_url` links and templates.
- `delivery.py`: `Delivery`, the one path a Notification is sent through, `Message` and the `Destination` protocol.
- `slack.py`: `SlackDestination`, which posts a `Message` to one Slack channel.
- `decorators.py`: `@log_call`. It writes one record when the call finishes.
- `redaction.py`: name-based redaction, standard library only. `safe.py`: `safe_log_config`.
- `notification_policies.py`: repeat policies for notifications (`always`, `limit`, `back_off`, pauses);
  `notification_store.py` is its SQLite record.
- `notification_api.py`: the FastAPI router over those policies (`fastapi` is an optional extra; the core never
  imports it).
- `llm.py`, `llm_httpx.py`, `llm_asgi.py`: logging of OpenAI-compatible calls (`httpx` is an optional extra).
- `ts/`: the TypeScript package `crew-logger-ts` (Node 22, npm). It is unpublished.
- `docs/` is the only documentation home (index: `docs/README.md`). `examples/` holds runnable scripts.

## Add a handler

1. Subclass `LogHandler` (`handlers/base.py`) and implement `write(entries)` and `flush()`; override `close()` if
   you hold a resource. See `examples/csv_handler.py` and `handlers/http.py`.
2. Take the rows from `entry.to_dict()`, which is already redacted. Never read `entry` fields directly into output.
3. If it needs configuration, add a `LogConfig` subclass in `configs/` and wire it in `CrewLogger._setup_handlers`.
4. Export it in `handlers/__init__.py` and `crew_logger/__init__.py`, add a test, and document it in `docs/configuration.md`.

## Redaction invariants

- A value is hidden by the NAME it is stored under, never by its content. The replacement is `[REDACTED]`.
- Every path that writes data out goes through `crew_logger.redaction`: `LogEntry.to_dict`, every handler, the `repr`s
  and the decorator parameters. A new output path must call it, and needs a test that a fake `api_key` does not
  appear in what is written.
- The defaults cannot be turned off; callers only add names (`register_sensitive_names`).
- Redaction never mutates its input, is bounded in depth, is cycle safe, and keeps the log event when reading
  a value raises an ordinary error.
- Behaviour changes to the name list need a `CHANGELOG.md` entry and a `SECURITY.md` update.
- Tests build fake credentials; never paste a real or realistic-looking token.

## Commands

```bash
uv sync
uv run pytest tests/ -q                       # full suite
uv run ruff check . && uv run ruff format --check .
uvx pre-commit run --all-files                # needs: uvx pre-commit install --hook-type pre-commit --hook-type commit-msg
cd ts && npm ci && npm test && npm run build
```

## Releases

release-please releases the Python package only, at the repository root, from Conventional Commit titles on
`main`. The result is a tag and a GitHub release. `publish.yml` then uploads the Python package to PyPI
with trusted publishing. See `docs/releasing.md`.
Use a Conventional Commits title (`fix:`, `feat:`, `docs:`, `ci:` ...) for commits and pull requests.

## Do not

- Python 3.13 is the minimum (`requires-python >=3.13`). Do not add code or CI jobs for older versions.
- Do not edit `ruff-base.toml` (a verbatim copy of a shared file; the lint job checks drift). Repo rules go in `ruff.toml`.
- Do not add another publish or deploy workflow, `pull_request_target`, or any secret or variable beyond the
  standard CI app ones and `PYPI_PUBLISH_ENABLED`, the shared switch for `publish.yml`. Workflows may use these.
  Only the owner may create them or turn them on.
- Pull requests may come from forks, so pull request workflows run on GitHub-hosted runners only. `release.yml`
  and `publish.yml` never run on pull requests; only they may use the runner in `CI_RUNS_ON`.
- Do not rename `publish.yml` or its `pypi` environment: PyPI's trusted publisher names both.
- The CI app workflows follow the app-baseline scaffold. Comment each deviation in the workflow file.
- Do not bump the `ci-workflows` pin in one place: `uses:`, `tooling-ref` and the pre-commit `rev` change together.
  Renovate opens one pull request that moves them all (`renovate.json`, shared preset); `tests/test_ci_pins.py` checks it.
- Do not log through `print` in library code, catch bare `Exception` around domain operations, or add
  function-local imports.
- Do not put private hostnames, people, email addresses or private-repository links in any file.
- Do not use `--no-verify`.
