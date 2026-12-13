"""A license report for an image, on request (#236).

Bound to the exact image: the report names the image ID (the digest of its configuration,
or the local ID of one OpsTend built) and the scanner that wrote it. It lists the licenses
Trivy found, the package or file each comes from, and what it could not classify
("unknown"). Packages are always looked at; looking at loose files too (`extended`, with
Trivy's `--license-full`) takes longer and is only done when asked, and the report says
which scope it has.

The scan is the constrained one of `opstend.security.isolated`: no network, read-only.
Nothing is blocked by default. A license policy is a list of categories a person names
for one request; the report then says which licenses violate it, and nothing else
changes by itself.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from opstend.i18n import tr
from opstend.security import images, isolated

# Trivy's classification (Google's license classifier), most to least demanding.
CATEGORIES = ("forbidden", "restricted", "reciprocal", "notice", "permissive", "unencumbered",
              "unknown")  # fmt: skip
MAX_ENTRIES = 5000


def reduce(raw: dict[str, Any]) -> dict[str, Any]:
    """The fields that stay of Trivy's report: not the license texts it can carry."""
    found: list[dict[str, Any]] = []
    for result in raw.get("Results") or []:
        for item in result.get("Licenses") or []:
            category = str(item.get("Category") or "unknown").lower()
            found.append(
                {
                    "license": str(item.get("Name") or "")[:120],
                    "category": category if category in CATEGORIES else "unknown",
                    "package": str(item.get("PkgName") or "")[:120],
                    "file": str(item.get("FilePath") or "")[:200],
                    "confidence": float(item.get("Confidence") or 0),
                }
            )
    found.sort(key=lambda d: (d["category"], d["license"], d["package"], d["file"]))
    return {"licenses": found[:MAX_ENTRIES], "truncated": len(found) > MAX_ENTRIES}


PACKAGES = isolated.Mode("licenses", scanners="license", reduce=reduce)
EXTENDED = isolated.Mode("licenses-files", scanners="license", extra=("--license-full",),
                         reduce=reduce)  # fmt: skip


def build(
    done: isolated.Outcome, ref: str, extended: bool, deny: list[str] | None = None
) -> dict[str, Any]:
    """The report as stored: bound to the image, with its scope, and a status that tells
    a finished scan from one that was not."""
    out: dict[str, Any] = {
        "reference": ref,
        "image_id": done.image_id,
        "scanner": done.scanner,
        "scope": "packages and loose files" if extended else "packages",
        "at": datetime.now(UTC).isoformat(),
        "policy": None,
    }
    if done.report is None:
        out.update(status="incomplete", kind=done.kind, reason=str(done.reason), licenses=[])
        return out
    entries = done.report["licenses"]
    out.update(
        status="complete",
        licenses=entries,
        truncated=bool(done.report.get("truncated")),
        counts={c: sum(1 for e in entries if e["category"] == c) for c in CATEGORIES},
        unknown=sum(1 for e in entries if e["category"] == "unknown"),
    )
    if deny:
        bad = [e for e in entries if e["category"] in deny]
        out["policy"] = {"deny": sorted(set(deny)), "violations": bad, "violated": bool(bad)}
    return out


async def report(
    runner: object, ref: str, extended: bool = False, deny: list[str] | None = None
) -> dict[str, Any]:
    """Scan `ref` (a registry reference or `built:<id>`) and return the report."""
    done = await isolated.scan(runner, images.TRIVY, ref, EXTENDED if extended else PACKAGES)
    return build(done, ref, extended, deny)


def invalid(deny: list[str]) -> str:
    bad = [c for c in deny if c not in CATEGORIES]
    return str(tr("Unknown license categories: {names}", names=", ".join(bad))) if bad else ""
