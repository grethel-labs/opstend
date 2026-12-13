"""The CI summary of Trivy reports: sanitized, a failed scan is never clean."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("trivy_report", ROOT / "scripts/ci/trivy_report.py")
assert spec and spec.loader
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)

SECRET = "AKIAIOSFODNN7EXAMPLE"  # the synthetic key from AWS's documentation


def write(path: Path, results: list[dict]) -> str:
    path.write_text(json.dumps({"SchemaVersion": 2, "Results": results}))
    return str(path)


def synthetic(tmp_path: Path) -> str:
    return write(
        tmp_path / "s.json",
        [
            {
                "Target": "src/app.py",
                "Secrets": [
                    {
                        "RuleID": "aws-access-key-id",
                        "Severity": "CRITICAL",
                        "Title": "AWS Access Key ID",
                        "StartLine": 3,
                        "Match": f"key = {SECRET}",
                        "Code": {"Lines": [{"Content": SECRET}]},
                    }
                ],
            },
            {
                "Target": "Containerfile",
                "Misconfigurations": [
                    {"ID": "DS002", "Severity": "HIGH", "Title": "root user", "StartLine": 1}
                ],
            },
        ],
    )


def test_findings_are_reported_without_the_secret(tmp_path, capsys):
    out = tmp_path / "evidence.json"
    sums = tmp_path / "SHA256SUMS"
    sums.write_text("ab" * 32 + "  opstend.whl\n")
    code = report.main(
        ["--check", "source", synthetic(tmp_path), "--evidence", str(out), "--assets", str(sums)]
    )
    shown = capsys.readouterr().out
    assert code == 0  # baseline: reported, not blocking
    assert "aws-access-key-id" in shown and "src/app.py:3" in shown
    assert SECRET not in shown and SECRET not in out.read_text()
    evidence = json.loads(out.read_text())
    assert evidence["result"] == "reported"
    assert evidence["assets"] == {"opstend.whl": "ab" * 32}


def test_enforcement_blocks_at_the_threshold(tmp_path):
    assert report.main(["--check", "source", synthetic(tmp_path), "--enforce", "CRITICAL"]) == 1
    only_high = write(
        tmp_path / "h.json",
        [{"Target": "x", "Misconfigurations": [{"ID": "A", "Severity": "HIGH"}]}],
    )
    assert report.main(["--check", "source", only_high, "--enforce", "CRITICAL"]) == 0


def test_a_clean_report_is_clean(tmp_path, capsys):
    clean = write(tmp_path / "c.json", [{"Target": "x"}])
    assert report.main(["--check", "source", clean, "--enforce", "LOW"]) == 0
    assert "clean" in capsys.readouterr().out


@pytest.mark.parametrize("content", [None, "not json", "[]"])
def test_a_failed_scan_is_not_clean(tmp_path, capsys, content):
    path = tmp_path / "f.json"
    if content is not None:
        path.write_text(content)
    code = report.main(["--check", "wheel", str(path)])
    shown = capsys.readouterr().out
    assert code == 2
    assert "scan failed" in shown and "clean" not in shown.replace("scan failed", "")


def test_the_install_script_pins_what_it_installs():
    lines = (ROOT / "scripts/ci/install-trivy.sh").read_text().splitlines()
    assert 'ISSUER="https://token.actions.githubusercontent.com"' in lines
    text = "\n".join(lines)
    assert "sha256sum -c" in text and "cosign verify-blob" in text
    assert '--certificate-identity "$IDENTITY" --certificate-oidc-issuer "$ISSUER"' in text
