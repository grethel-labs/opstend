"""Turn Trivy's JSON into a sanitized summary for CI, and decide the exit code.

    trivy_report.py --check NAME REPORT.json [--check ...] [--enforce SEVERITY]
                    [--evidence FILE --assets SHA256SUMS]

Only rule, severity, file, line and title leave this script: never Trivy's `Match`,
`Code` or `Layer` fields, which can hold the secret itself. A report that is missing or
unreadable is a failed scan (exit 2), never a clean one. With `--enforce`, secrets and
misconfigurations at the threshold block (exit 1); known vulnerabilities of components are
only reported (docs/ci-scanning.md).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

ORDER = ["UNKNOWN", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
KINDS = {
    "Secrets": ("secret", "RuleID"),
    "Misconfigurations": ("misconfig", "ID"),
    "Vulnerabilities": ("vulnerability", "VulnerabilityID"),
}


class ScanFailed(Exception):
    """The report is missing or unreadable: nothing is known."""


def load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ScanFailed(f"{path.name}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("Results", []), list):
        raise ScanFailed(f"{path.name}: not a Trivy report")
    return data


def rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    """The findings of a report, reduced to what is safe to show."""
    out: list[dict[str, Any]] = []
    for result in report.get("Results") or []:
        for key, (kind, ident) in KINDS.items():
            for item in result.get(key) or []:
                severity = str(item.get("Severity") or "UNKNOWN").upper()
                cause = item.get("CauseMetadata") or {}
                out.append(
                    {
                        "kind": kind,
                        "target": str(result.get("Target") or ""),
                        "id": str(item.get(ident) or ""),
                        "severity": severity if severity in ORDER else "UNKNOWN",
                        "line": item.get("StartLine") or cause.get("StartLine") or 0,
                        "title": str(item.get("Title") or item.get("PkgName") or "")[:120],
                    }
                )
    return out


def at_least(found: list[dict[str, Any]], threshold: str) -> list[dict[str, Any]]:
    floor = ORDER.index(threshold)
    return [r for r in found if ORDER.index(r["severity"]) >= floor]


def pinned() -> str:
    """The version `install-trivy.sh` installs: the one place CI names it."""
    text = Path(__file__).with_name("install-trivy.sh").read_text()
    found = re.search(r"^VERSION=(\S+)$", text, re.MULTILINE)
    return found[1] if found else ""


def sums(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        digest, _, name = line.strip().partition("  ")
        if digest and name:
            out[name.strip().lstrip("*")] = digest
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", nargs=2, action="append", metavar=("NAME", "REPORT"), required=True)
    ap.add_argument("--enforce", choices=ORDER[1:], default="")
    ap.add_argument("--evidence", type=Path)
    ap.add_argument("--assets", type=Path, help="SHA256SUMS of the scanned release files")
    args = ap.parse_args(argv)

    lines = ["| Check | Result | Findings |", "| --- | --- | --- |"]
    details: list[str] = []
    evidence: dict[str, Any] = {"scanner": {"version": pinned()}, "checks": {}}
    failed, blocking = [], 0
    for name, path in args.check:
        try:
            found = rows(load(Path(path)))
        except ScanFailed as exc:
            failed.append(name)
            lines.append(f"| {name} | scan failed | {exc} |")
            evidence["checks"][name] = {"result": "failed"}
            print(f"::error title=Trivy scan failed::{name}: scan produced no usable report")
            continue
        counts = {s: sum(r["severity"] == s for r in found) for s in ORDER}
        hit = at_least(found, args.enforce) if args.enforce else []
        # Known vulnerabilities of components are the dependency audits' to block.
        hit = [r for r in hit if r["kind"] != "vulnerability"]
        blocking += len(hit)
        text = ", ".join(f"{n} {s.lower()}" for s, n in counts.items() if n) or "none"
        lines.append(f"| {name} | {'findings' if found else 'clean'} | {text} |")
        evidence["checks"][name] = {"result": "findings" if found else "clean", "counts": counts}
        for r in sorted(found, key=lambda r: -ORDER.index(r["severity"]))[:50]:
            where = f"{r['target']}:{r['line']}" if r["line"] else r["target"]
            details.append(f"| {name} | {r['severity']} | {r['kind']} | {r['id']} | {where} |")
    out = ["## Trivy", "", *lines]
    if details:
        out += ["", "| Check | Severity | Kind | Rule | Where |", "| --- | --- | --- | --- | --- |"]
        out += details
    summary = "\n".join(out)
    print(summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(summary + "\n")
    if args.evidence:
        if args.assets:
            evidence["assets"] = sums(args.assets.read_text())
        evidence["result"] = "blocked" if blocking else ("failed" if failed else "reported")
        args.evidence.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n")
    if blocking:
        return 1  # what was found blocks, whatever else could not be checked
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
