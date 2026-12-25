"""Every pin of the shared CI must be the same commit, and Renovate must be set up to move them together."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PINS = re.compile(
    r"ci-workflows/(?:\.github/workflows|actions)/[\w.-]+@(\S+)"
    r"|tooling-ref:\s*(\S+)"
    r"|repo: https://github\.com/datacrew-space/ci-workflows\n\s*rev:\s*(\S+)"
)


def _pins(text):
    return ["".join(groups) for groups in PINS.findall(text)]


def _files():
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    return [*workflows, ROOT / ".pre-commit-config.yaml"]


def test_all_ci_workflows_pins_are_one_commit():
    pins = {path.name: _pins(path.read_text(encoding="utf8")) for path in _files()}
    assert pins[".pre-commit-config.yaml"], "the pre-commit rev was not found"
    assert pins["ci.yml"], "the ci.yml pins were not found"
    assert len(pins["publish.yml"]) == 5, (
        "two workflows with a tooling-ref each, and one action"
    )
    commits = {pin for found in pins.values() for pin in found}
    assert len(commits) == 1, pins
    assert re.fullmatch(r"[0-9a-f]{40}", commits.pop())


def test_renovate_extends_the_shared_preset():
    config = json.loads((ROOT / "renovate.json").read_text(encoding="utf8"))
    preset = "github>datacrew-space/ci-workflows//configs/renovate-ci-workflows"
    assert preset in config["extends"]
