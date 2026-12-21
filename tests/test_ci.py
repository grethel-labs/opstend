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


def test_browser_installs_read_only_ubuntus_package_sources():
    """`playwright install --with-deps` runs apt-get update; a package source the runner
    image adds for other tools (packages.microsoft.com answered 403) must not fail it. The
    shared browser workflow turns them off (grethel-labs/repo-guard#4);
    the docs job installs a browser itself and does the same, with the same script."""
    pinned = jobs("ci.yml")["browsers"]["uses"].rsplit("@", 1)[1]
    assert pinned != "2cdd51dd0d772c0a03393a4d98cb93e16574f6bb", "before the fix"
    steps = next(iter(jobs("docs.yml").values()))["steps"]
    names = [s.get("name", "") for s in steps]
    turned_off = names.index("Read only Ubuntu's package sources")
    install = next(i for i, s in enumerate(steps) if "playwright install" in s.get("run", ""))
    assert turned_off < install
    assert steps[turned_off]["env"]["SOURCES"] == "/etc/apt"
    assert "Turned off for this job" in steps[turned_off]["run"]
