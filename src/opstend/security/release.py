"""Security coverage of the OpsTend release that actually runs, and of the security
services it depends on.

A release candidate's scan loses meaning as advisories arrive and as nodes run different
versions. So each scan looks at the versions the nodes report *now* (mixed versions
during a rollout or after a rollback included):

* **Evidence tied to the release.** For every running version the two CycloneDX SBOMs
  of that release (Python and web) are read from the release and accepted only when
  `SHA256SUMS` carries the release workflow's Sigstore signature and lists the SBOM's
  digest (the same proof self-update demands). The local node's installed Python
  packages are compared with the SBOM: a differing package is *mismatched* evidence.
  No evidence (offline, unsigned, not found) is a coverage gap, never "clean".
* **The vulnerability data service decides**, as for every image: the SBOMs go to it at
  every scan, so a new advisory for an unchanged release is found without a new release.
* **Security services.** Each system service of the secrets and vulnerability-data slots
  (OpenBao, Advisories) is listed with the exact image digest it runs, the node, and
  whether the scan of that image completed; the findings themselves are the image scan's.

Findings are filed on `opstend/<version>` and name the affected nodes. When the service
or the evidence is unavailable the earlier findings stay (the caller marks the target
unknown).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from importlib import metadata
from typing import Any

import httpx

from opstend.core.models import Finding
from opstend.i18n import said, tr
from opstend.security import advisories, scanner
from opstend.updates import selfupdate

log = logging.getLogger("opstend.security")

SBOMS = ("python", "web")
BASE = "https://github.com/{repo}/releases/download/v{version}/{name}"
LIMIT = 20 * 1024 * 1024
VERSION = re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,3}")
_CACHE: dict[str, list[dict[str, Any]]] = {}  # version -> verified SBOMs (immutable)


def target(version: str) -> str:
    return f"opstend/{version}"


def versions(nodes: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Version -> the nodes that run it (controller and agent are one package). Nodes
    that left, and nodes with no version known, are not listed."""
    found: dict[str, list[str]] = {}
    for n in nodes:
        v = str(n.get("version") or "")
        if n.get("state") == "left" or not VERSION.fullmatch(v):
            continue
        found.setdefault(v, []).append(str(n.get("name") or n.get("id")))
    return {v: sorted(ns) for v, ns in sorted(found.items())}


class Missing(Exception):
    """No verified evidence for a release."""


def verified_sboms(
    version: str,
    get: Any,
) -> list[dict[str, Any]]:
    """The release's SBOMs, each digest-checked against the signed `SHA256SUMS`.
    `get(url, limit)` returns bytes. Raises `Missing` with the reason."""
    if version in _CACHE:
        return _CACHE[version]

    def url(name: str) -> str:
        return BASE.format(repo=selfupdate.REPO, version=version, name=name)

    try:
        sums = get(url("SHA256SUMS"), 1 << 20)
        selfupdate.verify_signature(sums, get(url("SHA256SUMS.sigstore.json"), 1 << 20))
        out = []
        for kind in SBOMS:
            name = f"opstend-{version}-{kind}.cdx.json"
            data = get(url(name), LIMIT)
            import hashlib

            if hashlib.sha256(data).hexdigest() != selfupdate.expected_hash(sums.decode(), name):
                raise Missing(f"{name} does not match the signed manifest")
            out.append(json.loads(data))
    except Missing:
        raise
    except Exception as exc:
        raise Missing(f"{type(exc).__name__}: {exc}"[:200]) from exc
    _CACHE[version] = out
    return out


def installed() -> dict[str, str]:
    """The Python packages installed next to this process: normalised name -> version."""
    return {
        re.sub(r"[-_.]+", "-", str(d.metadata["Name"])).lower(): d.version
        for d in metadata.distributions()
        if d.metadata["Name"]
    }


def differences(sbom: dict[str, Any], have: dict[str, str]) -> list[str]:
    """Packages of the SBOM that are installed in another version here."""
    out = []
    for c in sbom.get("components", []):
        name = re.sub(r"[-_.]+", "-", str(c.get("name") or "")).lower()
        if name in have and str(c.get("version") or "") not in ("", have[name]):
            out.append(f"{name} {have[name]} (release: {c['version']})")
    return sorted(out)


@dataclass
class Row:
    version: str
    nodes: list[str]
    evidence: str = "missing"  # verified | mismatched | missing
    reason: str = ""
    components: int = 0
    findings: int = 0
    mismatched: list[str] = field(default_factory=list)


@dataclass
class Result:
    findings: list[Finding] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    unknown: set[str] = field(default_factory=set)  # targets whose check did not complete
    scanned: set[str] = field(default_factory=set)
    coverage: list[advisories.Coverage] = field(default_factory=list)


def _fetch(client: httpx.Client) -> Any:
    def get(url: str, limit: int) -> bytes:
        resp = client.get(url, follow_redirects=True, timeout=60.0)
        resp.raise_for_status()
        if len(resp.content) > limit:
            raise Missing("download exceeds the size limit")
        return resp.content

    return get


async def check(
    nodes: list[dict[str, Any]],
    service: advisories.Client,
    *,
    own: tuple[str, dict[str, str]] | None = None,
    get: Any = None,
) -> Result:
    """Look at every running version. `own`: this node's (version, installed packages).
    `get`: how release files are read (tests). `advisories.Unavailable` passes up: the
    service failed, nothing of this pass is decided."""
    out = Result()
    client = None if get else httpx.Client()
    fetch = get or _fetch(client)  # type: ignore[arg-type]
    try:
        for version, names in versions(nodes).items():
            row = Row(version, names)
            out.rows.append(row)
            tgt = target(version)
            try:
                boms = await asyncio.to_thread(verified_sboms, version, fetch)
            except Missing as exc:
                row.reason = said(exc)
                out.unknown.add(tgt)
                out.findings.append(
                    scanner.coverage_gap(
                        tgt,
                        tr(
                            "No verified release evidence for OpsTend {version} on {nodes}: "
                            "{reason}",
                            version=version,
                            nodes=", ".join(names),
                            reason=row.reason,
                        ),
                        part="release-evidence",
                        advice=tr(
                            "OpsTend needs the signed SBOMs of this release (release assets on "
                            "GitHub). Until then its known flaws cannot be told; it is not clean."
                        ),
                    )
                )
                continue
            row.evidence = "verified"
            if own and own[0] == version and boms:
                row.mismatched = differences(boms[0], own[1])
                if row.mismatched:
                    row.evidence = "mismatched"
            report = advisories.Report()
            for bom in boms:
                row.components += len(bom.get("components", []))
                report.add(await service.report_bom(bom))
            found = advisories.findings(report, tgt)
            where = tr("Running on: {nodes}.", nodes=", ".join(names))
            for f in found:
                f.detail = f"{f.detail} {where}".strip()
            row.findings = len(found)
            out.findings += found + advisories.gaps(report, tgt, f"OpsTend {version}")
            out.scanned.add(tgt)
            out.coverage += report.coverage
            if row.mismatched:
                out.findings.append(
                    scanner.coverage_gap(
                        tgt,
                        tr(
                            "The packages installed on this node differ from the release "
                            "evidence of OpsTend {version}: {packages}",
                            version=version,
                            packages="; ".join(row.mismatched[:5]),
                        ),
                        part="release-mismatch",
                        advice=tr(
                            "The signed SBOM does not describe what runs here. Reinstall this "
                            "release or update the node."
                        ),
                    )
                )
    finally:
        if client:
            client.close()
    return out


def services(
    workloads: list[dict[str, Any]],
    adapters: dict[str, Any],
    nodes: dict[str, str],
    gaps: set[str],
) -> list[dict[str, Any]]:
    """The security services (slots `secrets`, `vulnerability-data`) with the exact image
    digests they run and whether their image scan completed. `nodes`: host id -> name.
    `gaps`: `workload/<id>` targets whose scan did not complete."""
    out = []
    for w in workloads:
        if w.get("state") in ("removed", "draft"):
            continue
        adapter = adapters.get(w.get("adapter") or "")
        slots = [
            str(s)
            for s in (
                adapter.provides if adapter else (w.get("definition") or {}).get("provides") or []
            )
        ]
        slots = [s for s in slots if s in ("secrets", "vulnerability-data")]
        if not slots:
            continue
        pins = w.get("pins") or {}
        images = [
            {
                "service": s["name"],
                "image": str(pins.get(s["name"]) or s.get("image") or ""),
                "pinned": "@sha256:" in str(pins.get(s["name"]) or s.get("image") or ""),
            }
            for s in w.get("services", [])
        ]
        out.append(
            {
                "workload": w["id"],
                "name": w.get("name") or w["id"],
                "slots": slots,
                "node": nodes.get(str(w.get("host_id") or ""), str(w.get("host_id") or "")),
                "images": images,
                "scanned": f"workload/{w['id']}" not in gaps,
            }
        )
    return out
