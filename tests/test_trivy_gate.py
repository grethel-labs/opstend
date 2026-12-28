"""Trivy's secret and configuration findings hold a merge and a release back; a scan that
could not run holds neither, and says so (docs/ci-scanning.md)."""

from __future__ import annotations

import json

from test_ci import jobs, release_runs
from test_trivy_report import report, synthetic, write


def test_known_vulnerabilities_of_components_are_reported_not_blocking(tmp_path):
    found = write(
        tmp_path / "v.json",
        [{"Target": "x", "Vulnerabilities": [{"VulnerabilityID": "C", "Severity": "CRITICAL"}]}],
    )
    assert report.main(["--check", "sbom", found, "--enforce", "HIGH"]) == 0


def test_findings_block_also_when_another_check_could_not_run(tmp_path):
    out = tmp_path / "evidence.json"
    args = ["--check", "source", synthetic(tmp_path), "--check", "sbom", str(tmp_path / "none")]
    assert report.main([*args, "--enforce", "HIGH", "--evidence", str(out)]) == 1
    assert json.loads(out.read_text())["result"] == "blocked"


def runs(job: str) -> str:
    return " ".join(
        step.get("run", "")
        for step in jobs("ci.yml" if job == "trivy" else "release.yml")[job]["steps"]
    )


def test_both_scans_enforce_and_the_gates_wait_for_them():
    assert "--enforce HIGH" in runs("trivy") and "--enforce HIGH" in runs("scan")
    assert "trivy" in jobs("ci.yml")["ci-ok"]["needs"]
    for job in (jobs("ci.yml")["trivy"], jobs("release.yml")["scan"]):
        assert "continue-on-error" not in job
    assert not release_runs("publish", scan="failure")
    assert release_runs("publish", scan="success")


def test_a_scan_that_could_not_run_is_shown_and_holds_nothing():
    release = jobs("release.yml")
    assert "not checked" in runs("publish")
    shown = release["scan-missing"]
    assert shown["needs"] == ["scan", "publish"] and "needs.scan.outputs.checked" in shown["if"]
    unchecked = jobs("ci.yml")["trivy-unchecked"]
    assert "github.event_name != 'push'" in unchecked["if"]
    assert "trivy-unchecked" not in jobs("ci.yml")["ci-ok"]["needs"]
