# Contributing

Thanks for helping. Small pull requests are easiest to review.

## Set up

You need Python 3.8.1 or newer (CI runs 3.13), [uv](https://docs.astral.sh/uv/) and, for the
TypeScript package, Node 22.

```bash
uv sync
uv run pytest tests/
uv run ruff check .
uv run ruff format --check .
cd ts && npm ci && npm test
```

Install the git hooks once per clone: `uvx pre-commit install --hook-type pre-commit --hook-type commit-msg`.

## Rules

- Add a test for every change. A bug fix starts with a failing test that reproduces it.
- The public API and the log record shape are a compatibility contract: changes are additive.
- Do not use Python 3.9+ syntax (`X | Y` unions, `match`): the package supports 3.8.1.
- `ruff-base.toml` is a copy of a shared file; do not edit it. Add repository rules to `ruff.toml`.
- Use a Conventional Commits title for your pull request (`fix: ...`, `feat: ...`).
- Pull requests from forks run on GitHub-hosted runners only and have no access to secrets.
- Never put real tokens, keys or personal data in tests or examples. Use `example.com` addresses.

## Security issues

Report them privately; see [SECURITY.md](SECURITY.md).
