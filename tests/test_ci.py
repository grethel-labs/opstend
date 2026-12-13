"""Regression tests for the CI and signed release job graphs."""

import re
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def jobs(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())["jobs"]


def test_parallel_checks_are_required_and_each_browser_project_runs_once():
    ci = jobs("ci.yml")
    required = set(ci["ci-ok"]["needs"])
    assert {"checks", "docs", "python", "cluster", "entry", "rehearsal", "browsers"} <= required
    matrix = ci["python"]["strategy"]["matrix"]
    assert matrix["half"] == [1, 2]
    assert set(matrix["python"]) == {row["python"] for row in matrix["include"]}
    config = (ROOT / "web/playwright.config.ts").read_text()
    projects = re.findall(r'^\s*\{ name: "([^"]+)"', config, re.MULTILINE)
    scheduled = ci["browsers"]["strategy"]["matrix"]["include"]
    # The prompt budget test reads the recordings made by the online demo server.
    assert any({"unit", "online-demo"} <= set(row["projects"].split()) for row in scheduled)
    assert Counter(projects) == Counter(
        name for row in scheduled for name in row["projects"].split()
    )


def test_shared_workflows_are_pinned_and_signing_waits_for_ci_and_plan():
    ci = jobs("ci.yml")
    release = jobs("release.yml")
    for job in (ci["checks"], ci["browsers"], release["plan"]):
        assert re.fullmatch(
            r"grethel-labs/repo-guard/\.github/workflows/[a-z-]+\.yml@[a-f0-9]{40}", job["uses"]
        )
    assert release["ci"]["uses"] == "./.github/workflows/ci.yml"
    assert "needs" not in release["plan"]
    assert set(release["build"]["needs"]) == {"ci", "plan"}
    assert "github.event_name == 'push'" in release["build"]["if"]
    assert "needs.build.result == 'success'" in release["publish"]["if"]
