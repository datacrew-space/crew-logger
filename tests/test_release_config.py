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


def test_release_workflow_has_only_the_release_job():
    jobs = _release_workflow().split("\njobs:\n", 1)[1]
    assert re.findall(r"^  ([\w-]+):$", jobs, re.MULTILINE) == ["release"]
    assert "pypi" not in jobs.lower()
    assert "twine" not in jobs.lower()


def test_release_job_is_skipped_while_the_runner_variable_is_unset():
    assert "if: ${{ vars.CI_RUNS_ON != '' }}" in _release_workflow()
