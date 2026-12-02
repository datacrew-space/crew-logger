# AGENTS.md

crew-logger is an async-first structured logging library for Python (distribution and import name `cl`,
version in `pyproject.toml`) with a sibling TypeScript package in `ts/`. It hides secrets by name in
everything it writes. The repository is private today and will become public: write nothing here, in
docs, in tests or in commit messages that you would not publish.

## Module map (`src/cl/`)

- `logger.py`: `CrewLogger`, the entry point. `_setup_handlers` builds handlers from the config; a handler
  that fails to build is skipped with a warning on stderr, never raised.
- `client/`: `models.py` (`LogEntry`, `LogEntity`, `HTTPDetails`), `enums.py`, `exceptions.py`, `extractors.py`.
- `configs/`: `LogConfig` and its subclasses (`console.py`, `cloud.py`, `multi_handler.py`), `factory.py`.
- `handlers/`: `base.py` (`LogHandler`), `console.py`, `file.py`, `http.py`, `cloud/` (Datadog, LangSmith).
  The AWS, GCP and Azure handlers raise `NotImplementedError` when constructed.
- `decorators.py`: `@log_call`. It writes one record when the call finishes.
- `redaction.py`: name-based redaction, standard library only. `safe.py`: `safe_log_config`.
- `llm.py`, `llm_httpx.py`, `llm_asgi.py`: logging of OpenAI-compatible calls (`httpx` is an optional extra).
- `ts/`: the TypeScript package `crew-logger-ts` (Node 22, npm). It is unpublished.
- `docs/` is the only documentation home (index: `docs/README.md`). `examples/` holds runnable scripts.

## Add a handler

1. Subclass `LogHandler` (`handlers/base.py`) and implement `write(entries)` and `flush()`; override `close()` if
   you hold a resource. See `examples/csv_handler.py` and `handlers/http.py`.
2. Take the rows from `entry.to_dict()`, which is already redacted. Never read `entry` fields directly into output.
3. If it needs configuration, add a `LogConfig` subclass in `configs/` and wire it in `CrewLogger._setup_handlers`.
4. Export it in `handlers/__init__.py` and `cl/__init__.py`, add a test, and document it in `docs/configuration.md`.

## Redaction invariants

- A value is hidden by the NAME it is stored under, never by its content. The replacement is `[REDACTED]`.
- Every path that writes data out goes through `cl.redaction`: `LogEntry.to_dict`, every handler, the `repr`s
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
uv run --python 3.8 pytest tests/ -q          # the supported floor (CI runs it as test (python 3.8))
uv run ruff check . && uv run ruff format --check .
uvx pre-commit run --all-files                # needs: uvx pre-commit install --hook-type pre-commit --hook-type commit-msg
cd ts && npm ci && npm test && npm run build
```

## Releases

release-please releases the Python package only, at the repository root, from Conventional Commit titles on
`main`. The result is a tag and a GitHub release: there is no publish job. See `docs/releasing.md`.
Use a Conventional Commits title (`fix:`, `feat:`, `docs:`, `ci:` ...) for commits and pull requests.

## Do not

- Do not raise the Python floor (3.8.1): no `X | Y` unions at runtime, no `match`, no `asyncio.to_thread`.
- Do not edit `ruff-base.toml` (a verbatim copy of a shared file; the lint job checks drift). Repo rules go in `ruff.toml`.
- Do not add a publish or deploy workflow, a self-hosted runner, `pull_request_target`, secrets or variables.
  Pull requests may come from forks, so CI runs on GitHub-hosted runners only.
- Do not bump the `ci-workflows` pin in one place: `uses:`, `tooling-ref` and the pre-commit `rev` change together.
- Do not log through `print` in library code, catch bare `Exception` around domain operations, or add
  function-local imports.
- Do not put private hostnames, people, email addresses or private-repository links in any file.
- Do not use `--no-verify`.
