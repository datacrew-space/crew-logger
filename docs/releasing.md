# Releasing

Releases use [release-please](https://github.com/googleapis/release-please) through the shared
workflow of `datacrew-space/ci-workflows` (its `docs/release.md` explains the details). A release is a
git tag and a GitHub release; `.github/workflows/publish.yml` then uploads the Python package to
[PyPI](https://pypi.org/project/crew-logger/).

## How a release happens

1. Pull requests are squash-merged to `main` with a Conventional Commits title.
2. `.github/workflows/release.yml` runs on that push. It opens or updates one release PR that bumps the
   version and writes `CHANGELOG.md`.
3. Merging the release PR creates the tag (`vX.Y.Z`) and the GitHub release.

`fix:` bumps the patch version and `feat:` the minor version. Before 1.0 a breaking change (`feat!:`)
bumps the minor version too (`bump-minor-pre-major`). `docs`, `chore`, `ci`, `test`, `style` and
`refactor` commits alone open no release PR.

## How it reaches PyPI

`publish.yml` builds the sdist and wheel once, checks that the tag is `v` plus the version of both, and
uploads those files with `uv publish` through PyPI trusted publishing (OIDC). No PyPI token is stored.
It starts in one of two ways:

- **A GitHub release is published.** GitHub does not start workflows for events made with the default
  `GITHUB_TOKEN`. A release that release-please creates with that token therefore starts **nothing**.
  It starts the publish run only when `RELEASE_PLEASE_TOKEN` is set (below), or when a person publishes
  the release by hand.
- **A manual run on the tag.** In Actions, choose Publish, Run workflow, and pick the tag (not a branch)
  in the "Use workflow from" list, or run `gh workflow run publish.yml --ref vX.Y.Z`. A run on a branch
  fails the tag check. Use this when the release did not start the run.

The tag must contain `publish.yml`, so a tag made before the workflow reached `main` cannot be published.
PyPI never accepts the same file name twice: to replace a bad release, release a new version. If an upload
stops half way, re-run the failed job; files already on PyPI are skipped.

The run uses `ubuntu-latest`, unless the person who started it is listed in `CI_TRUSTED_ACTORS` and
`CI_RUNS_ON` is set; then it uses that runner.

## What is released

Only the Python package `crew-logger`, at the repository root. The TypeScript package in `ts/`
(`crew-logger-ts`, 0.1.1) is not in the manifest, for these reasons:

- It is unpublished and has no publish job of its own, so a tag for it would announce nothing a user can install.
- It is still an experiment at 0.1.x; its version can be put under release-please later by adding a
  `ts` package to the config, which changes no existing file.
- The root package lists `exclude-paths: ["ts"]`, so a commit that touches only `ts/` does not bump the
  Python version. (This option is documented by release-please but has not been run against this
  repository; if the first release PR lists `ts/` commits, remove the line and report it.)

## The version in the repository

| File | Holds |
|---|---|
| `.release-please-manifest.json` | the last released version (seeded at 1.7.0) |
| `pyproject.toml` | the package version, bumped by the release PR |
| `uv.lock` | the package's own `crew-logger` entry, bumped by the release PR so `uv lock --check` still passes |
| `src/crew_logger/__init__.py` | `__version__`, bumped by the release PR |

`tests/test_release_config.py` fails when these disagree. No marker or `extra-files` entry is needed for
`__version__`: release-please 17.11.2's python strategy reads the project name from `pyproject.toml`
(`crew-logger`) and rewrites `__version__ = "x.y.z"` in `src/crew_logger/__init__.py` (it tries
`<name>/__init__.py` and `src/<name>/__init__.py` for the name as written and with `-` turned into `_`,
so `crew-logger` finds `src/crew_logger/`). Confirmed from the strategy source (`strategies/python.js`),
not yet run against this repository. If the import name ever differs from the distribution name by more
than hyphens versus underscores, add `# x-release-please-version` on that line and the path to
`extra-files`.

## The first release

No tag exists. The manifest says `1.7.0` (already released) and `bootstrap-sha` points at the commit that
carries that version, so the first changelog starts after it. The Python floor was raised to 3.13 in a
`feat!:` commit, so the first release PR proposes **2.0.0** (`bump-minor-pre-major` only softens breaking
changes below 1.0). The pull request that raised it must be squash-merged with a title that keeps the `!`,
or the breaking change is lost and release-please proposes 1.8.0. Remove `bootstrap-sha` after that release PR has merged.

`CHANGELOG.md` keeps its history. release-please inserts each new release above the newest numbered
heading, below the hand-written `## Unreleased` section. Before merging the first release PR, move the
bullets of `## Unreleased` under the new release heading (or delete the section if the release notes
already cover them), so nothing is listed twice or left behind.

## What only the owner can set

- Repository variable `CI_RUNS_ON`: a JSON runner label such as `["self-hosted","linux"]`. The shared
  release workflow has no GitHub-hosted fallback, so while the variable is unset the `release` job is
  skipped (not failed) and no release PR appears. The workflow never runs on pull requests, so fork
  code does not reach that runner.
- Repository variable `CI_TRUSTED_ACTORS` (optional): a JSON array of logins whose publish runs may use
  `CI_RUNS_ON`.
- On PyPI, a trusted publisher (a "pending publisher" before the first upload): project `crew-logger`,
  owner `datacrew-space`, repository `crew-logger`, workflow `publish.yml`, environment `pypi`.
- Settings, Environments: an environment named `pypi`, limited to `v*` tags and, if wanted, with a
  required reviewer.
- Repository secret `RELEASE_PLEASE_TOKEN`: a fine-grained token limited to this repository with
  contents, pull requests and issues set to read and write. Without it the release PR is opened with
  the default token and starts no checks; close and reopen it to start them. Never merge past missing
  checks. Without it the release also does not start the publish run.
- Settings, Actions, General: allow GitHub Actions to create and approve pull requests.
- Branch protection: require `ci-ok` and `title / title`.

An agent never sets a secret, a variable or a repository setting.
