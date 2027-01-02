"""The version lives in several places; a release PR must move all of them together."""

import json
import re
from pathlib import Path

import crew_logger

ROOT = Path(__file__).resolve().parent.parent
VERSION = re.compile(r'^version\s*=\s*"([^"]+)"', re.MULTILINE)


def _manifest_version():
    manifest = json.loads(
        (ROOT / ".release-please-manifest.json").read_text(encoding="utf8")
    )
    return manifest["."]


def _pyproject_version():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf8")
    return VERSION.search(text).group(1)


def _lock_version():
    text = (ROOT / "uv.lock").read_text(encoding="utf8")
    entry = re.search(r'^name = "crew-logger"\n(version = "[^"]+")', text, re.MULTILINE)
    assert entry is not None, "uv.lock has no entry for the crew-logger package"
    return VERSION.search(entry.group(1)).group(1)


def test_manifest_pyproject_lock_and_module_agree():
    versions = {
        "manifest": _manifest_version(),
        "pyproject.toml": _pyproject_version(),
        "uv.lock": _lock_version(),
        "__version__": crew_logger.__version__,
    }
    assert len(set(versions.values())) == 1, versions


def test_release_config_releases_only_the_python_package_at_the_root():
    config = json.loads(
        (ROOT / "release-please-config.json").read_text(encoding="utf8")
    )
    assert list(config["packages"]) == ["."]
    package = config["packages"]["."]
    assert package["package-name"] == "crew-logger"
    assert package["exclude-paths"] == ["ts"]
    assert config["bump-minor-pre-major"] is True
    extra = package["extra-files"]
    assert any(isinstance(e, dict) and e["path"] == "uv.lock" for e in extra)


def _release_workflow():
    return (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf8")


def test_release_workflow_releases_and_starts_publish_but_never_uploads():
    jobs = _release_workflow().split("\njobs:\n", 1)[1]
    assert re.findall(r"^  ([\w-]+):$", jobs, re.MULTILINE) == [
        "release",
        "start-publish",
    ]
    assert "pypi" not in jobs.lower()
    assert "twine" not in jobs.lower()
    assert "id-token" not in jobs


def test_publish_is_started_on_the_tag_only_after_a_release():
    job = _release_workflow().split("\n  start-publish:\n", 1)[1]
    assert "needs: release\n" in job
    assert "if: needs.release.outputs.release-created == 'true'" in job
    assert 'gh workflow run publish.yml --ref "$TAG"' in job
    assert re.findall(r"^      ([\w-]+): (?:read|write)$", job, re.MULTILINE) == [
        "actions"
    ]


def test_publish_is_not_started_twice_when_the_release_token_is_set():
    job = _release_workflow().split("\n  start-publish:\n", 1)[1]
    assert "HAS_RELEASE_TOKEN: ${{ secrets.RELEASE_PLEASE_TOKEN != '' }}" in job
    assert "if: env.HAS_RELEASE_TOKEN != 'true'" in job


def test_release_job_is_skipped_while_the_runner_variable_is_unset():
    assert "if: ${{ vars.CI_RUNS_ON != '' }}" in _release_workflow()
