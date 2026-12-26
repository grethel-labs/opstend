"""Trust in the scanner itself: which Trivy image OpsTend may run, and the proof.

The scanner is a software dependency like any other. It runs as a container of a fixed
digest (`images.TRIVY`); this module decides, without asking Trivy, whether that digest
may be used:

* **Approval by exact digest.** `trivy_policy.json` names the approved releases: the
  digest of the multi-architecture index and of the platform manifest of each supported
  architecture. A pin that is not the platform manifest of an approved index is refused.
  The file is changed by a reviewed pull request (Renovate or by hand); an operator can
  revoke a digest at once, without a release, in `/etc/opstend/scanner-policy.json`.
* **Publisher identity.** Upstream signs the index with Sigstore (keyless, as an OCI
  referrer, the DSSE bundle `application/vnd.dev.sigstore.bundle.v0.3+json`). The proof
  is that bundle, verified against the identity of Trivy's release workflow for that
  exact version and the GitHub Actions issuer, and its statement must name the index
  digest. The bundles and the index are shipped in `trivy_evidence/`, so an offline
  fleet or a registry mirror verifies the same way: the registry the image is pulled
  from is never trusted, only the digest.
* **An inventory that does not come from Trivy.** The signed index names, by digest,
  the build's SPDX attestation of each platform image: its operating system packages and
  the Go modules of the scanner binary. `inventory` fetches it, checks every digest,
  and `check_inventory` asks the vulnerability data service about it (the same checker
  as for every other image), together with the advisories GitHub publishes for
  `aquasecurity/trivy`, supply-chain notices included.

Nothing here weakens the scan's availability controls: a refused scanner makes the image
scan report gaps (unknown, never clean); hosts, recovery and the operators' own switches
are untouched.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import platform as _platform
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from opstend.core.models import Finding, FindingKind, Severity
from opstend.i18n import said, tr
from opstend.security import advisories, scanner

log = logging.getLogger("opstend.security")

HERE = Path(__file__).parent
POLICY = HERE / "trivy_policy.json"
EVIDENCE = HERE / "trivy_evidence"
OPERATOR = Path("/etc/opstend/scanner-policy.json")
REGISTRY = "ghcr.io/aquasecurity/trivy"
ISSUER = "https://token.actions.githubusercontent.com"
TARGET = "scanner/trivy"  # what findings about the scanner are filed under
STALE_AFTER = timedelta(days=14)  # a proof that could not be renewed this long is stale
BUNDLE = "application/vnd.dev.sigstore.bundle.v0.3+json"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
VERSION = re.compile(r"\d+\.\d+\.\d+")


_INVENTORIES: dict[tuple[str, str, str], list[dict[str, str]]] = {}  # by signed digest


def identity(version: str) -> str:
    """The certificate identity of Trivy's release workflow for one release."""
    return (
        "https://github.com/aquasecurity/trivy/.github/workflows/"
        f"reusable-release.yaml@refs/tags/v{version}"
    )


@dataclass
class Approved:
    version: str
    index: str
    platforms: dict[str, str]  # architecture -> digest of the platform manifest

    def holds(self, digest: str) -> str | None:
        return next((arch for arch, d in self.platforms.items() if d == digest), None)


@dataclass
class Policy:
    approved: list[Approved] = field(default_factory=list)
    revoked: dict[str, str] = field(default_factory=dict)  # digest -> why
    registry: str = REGISTRY  # where evidence is fetched from: a mirror, or upstream


def load_policy(path: Path = POLICY, operator: Path | None = None) -> Policy:
    """The approved releases (shipped) and what an operator revoked (this host)."""
    data = json.loads(path.read_text())
    out = Policy(
        approved=[
            Approved(a["version"], a["index"], dict(a["platforms"])) for a in data["approved"]
        ],
        revoked=dict(data.get("revoked") or {}),
    )
    extra = OPERATOR if operator is None else operator
    try:
        mine = json.loads(extra.read_text())
    except (OSError, ValueError):
        return out
    if isinstance(mine, dict):
        revoked = mine.get("revoked")
        for digest, why in revoked.items() if isinstance(revoked, dict) else []:
            if DIGEST.fullmatch(str(digest)):
                out.revoked[str(digest)] = str(why)[:200]
        registry = mine.get("registry")
        if isinstance(registry, str) and re.fullmatch(r"[a-z0-9.:/_-]{3,200}", registry):
            out.registry = registry
    return out


def pinned(reference: str) -> str:
    """The digest of an image reference (`name:tag@sha256:...`), or ''."""
    found = DIGEST.search(reference.rpartition("@")[2])
    return found.group(0) if found else ""


# -- verifying ------------------------------------------------------------------------


@dataclass
class Status:
    """What is known about the scanner that runs. `state`: verified | stale |
    unverified (no proof could be checked) | unapproved | revoked."""

    state: str
    digest: str = ""
    version: str = ""
    index: str = ""
    architecture: str = ""
    reason: str = ""
    source: str = ""  # shipped | registry
    identity: str = ""
    checked: str = ""  # when the proof was last verified successfully

    @property
    def usable(self) -> bool:
        return self.state in ("verified", "stale")


class ProofError(Exception):
    """The evidence is not a valid proof for this digest."""


def _verifier(offline: bool = False) -> Any:
    from sigstore.verify import Verifier

    return Verifier.production(offline=offline)


def verify_bundle(index: str, bundle: bytes, expected: str, verifier: Any) -> None:
    """Raise `ProofError` unless `bundle` is a valid Sigstore signature of the index
    digest `index` by the identity `expected` (issuer: GitHub Actions)."""
    from sigstore.models import Bundle
    from sigstore.verify import policy

    try:
        _, payload = verifier.verify_dsse(
            Bundle.from_json(bundle), policy.Identity(identity=expected, issuer=ISSUER)
        )
        statement = json.loads(payload)
    except Exception as exc:
        raise ProofError(f"{type(exc).__name__}: {exc}"[:200]) from exc
    subjects = [(s.get("digest") or {}).get("sha256") for s in statement.get("subject") or [] if s]
    if f"sha256:{subjects[0] if subjects else ''}" != index or len(subjects) != 1:
        raise ProofError("the signed statement names another digest")


def check_index(entry: Approved, raw: bytes) -> None:
    """Raise `ProofError` unless `raw` is the index of the approved digest and lists
    exactly the approved platform manifests."""
    if "sha256:" + hashlib.sha256(raw).hexdigest() != entry.index:
        raise ProofError("the index does not have the approved digest")
    try:
        listed = {
            m["platform"]["architecture"]: m["digest"]
            for m in json.loads(raw)["manifests"]
            if m.get("platform", {}).get("os") == "linux"
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise ProofError("the index is unreadable") from exc
    if listed != entry.platforms:
        raise ProofError("the index lists other platform manifests than approved")


def shipped(index: str) -> tuple[bytes, list[bytes]]:
    """The index and signature bundles that come with OpsTend for an approved digest."""
    folder = EVIDENCE / index.removeprefix("sha256:")
    raw = (folder / "index.json").read_bytes()
    return raw, [p.read_bytes() for p in sorted(folder.glob("bundle-*.json"))]


def prove(entry: Approved, raw: bytes, bundles: list[bytes], verifier: Any) -> None:
    """The whole proof for one approved release: the index is the approved one, and at
    least one bundle is upstream's valid signature of it."""
    check_index(entry, raw)
    errors = []
    for bundle in bundles:
        try:
            verify_bundle(entry.index, bundle, identity(entry.version), verifier)
            return
        except ProofError as exc:
            errors.append(str(exc))
    raise ProofError(errors[0] if errors else "no signature of the index")


def assess(
    reference: str,
    *,
    policy: Policy | None = None,
    verifier: Any = None,
    before: dict[str, Any] | None = None,
    now: datetime | None = None,
    evidence: tuple[bytes, list[bytes]] | None = None,
) -> Status:
    """Whether the scanner `reference` (by digest) may run. `before`: the status stored
    by the last run, to tell a proof that cannot be renewed (stale) from none at all."""
    now = now or datetime.now(UTC)
    policy = policy or load_policy()
    digest = pinned(reference)
    if not digest:
        return Status("unapproved", reason=tr("the scanner is not named by a digest"))
    entry = next((a for a in policy.approved if a.holds(digest) or a.index == digest), None)
    for name in (digest, entry.index if entry else ""):
        if name in policy.revoked:
            return Status(
                "revoked",
                digest=digest,
                version=entry.version if entry else "",
                reason=policy.revoked[name],
            )
    if entry is None:
        return Status(
            "unapproved",
            digest=digest,
            reason=tr("this digest is not one of the approved releases of the scanner"),
        )
    base = Status(
        "verified",
        digest=digest,
        version=entry.version,
        index=entry.index,
        architecture=entry.holds(digest) or "",
        identity=identity(entry.version),
        source="shipped",
    )
    try:
        raw, bundles = evidence or shipped(entry.index)
        prove(entry, raw, bundles, verifier or _verifier())
    except ProofError as exc:
        base.state, base.reason = "unverified", str(exc)
        return base
    except Exception as exc:  # no sigstore, no trust root and no network: not a verdict
        previous = before or {}
        last = advisories.moment(previous.get("checked"))
        base.reason = f"{type(exc).__name__}: {exc}"[:200]
        if previous.get("digest") == digest and last and now - last < STALE_AFTER:
            base.state, base.checked = "stale", last.isoformat()
        else:
            base.state = "unverified"
        return base
    base.checked = now.isoformat()
    return base


# -- evidence from a registry (candidates, mirrors) -----------------------------------


async def _token(client: httpx.AsyncClient, host: str, repo: str) -> dict[str, str]:
    if host != "ghcr.io":
        return {}
    answer = await client.get(f"https://ghcr.io/token?scope=repository:{repo}:pull")
    answer.raise_for_status()
    return {"Authorization": f"Bearer {answer.json()['token']}"}


async def fetch(
    index: str, registry: str = REGISTRY, client: httpx.AsyncClient | None = None
) -> tuple[bytes, list[bytes]]:
    """The index and the signature bundles upstream published for `index`, read from
    `registry` (OCI 1.1 referrers fallback tag). Every blob is checked by its digest."""
    host, _, repo = registry.partition("/")
    own = client is None
    http = client or httpx.AsyncClient(timeout=30.0, follow_redirects=True)
    try:
        head = await _token(http, host, repo)
        base = f"https://{host}/v2/{repo}"
        accept = {"Accept": "application/vnd.oci.image.index.v1+json"}
        manifest_accept = {"Accept": "application/vnd.oci.image.manifest.v1+json"}

        async def get(path: str, digest: str = "", **extra: str) -> bytes:
            answer = await http.get(f"{base}/{path}", headers={**head, **extra})
            answer.raise_for_status()
            if digest and "sha256:" + hashlib.sha256(answer.content).hexdigest() != digest:
                raise ProofError(f"{path} does not have the digest it was asked by")
            return answer.content

        raw = await get(f"manifests/{index}", index, **accept)
        tag = "sha256-" + index.removeprefix("sha256:")
        listing = json.loads(await get(f"manifests/{tag}", **accept))
        bundles = []
        for item in listing.get("manifests", []):
            manifest = json.loads(
                await get(f"manifests/{item['digest']}", item["digest"], **manifest_accept)
            )
            if manifest.get("artifactType") != BUNDLE:
                continue
            for layer in manifest.get("layers", []):
                if layer.get("mediaType") == BUNDLE:
                    bundles.append(await get(f"blobs/{layer['digest']}", layer["digest"]))
        return raw, bundles
    finally:
        if own:
            await http.aclose()


async def candidate(
    version: str, index: str, registry: str = REGISTRY, verifier: Any = None
) -> dict[str, Any]:
    """Check a release that is not approved yet, as a person does it on a lab node before
    a rollout: fetch its evidence from the registry, verify it, and answer with the
    entry for `trivy_policy.json` when it holds. Raises `ProofError` when it does not."""
    if not VERSION.fullmatch(version) or not DIGEST.fullmatch(index):
        raise ProofError("a version like 0.76.2 and an index digest are needed")
    raw, bundles = await fetch(index, registry)
    try:
        listed = {
            m["platform"]["architecture"]: m["digest"]
            for m in json.loads(raw)["manifests"]
            if m.get("platform", {}).get("os") == "linux"
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise ProofError("the index is unreadable") from exc
    entry = Approved(version, index, listed)
    await asyncio.to_thread(prove, entry, raw, bundles, verifier or _verifier())
    return {"version": version, "index": index, "platforms": listed}


# -- the scanner's contents, and what is known about them ------------------------------


def platform_of(entry: Approved, machine: str | None = None) -> str:
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(
        machine or _platform.machine(), machine or _platform.machine()
    )
    return arch if arch in entry.platforms else "amd64"


async def inventory(
    entry: Approved, arch: str, registry: str = REGISTRY, client: httpx.AsyncClient | None = None
) -> list[dict[str, str]]:
    """The packages of the scanner image of `arch` that the signed index vouches for:
    the build's SPDX attestation, reached by digests only. [{purl, name, version}]."""
    key = (entry.index, arch, registry)
    if key in _INVENTORIES:
        return _INVENTORIES[key]
    raw, _ = shipped(entry.index)
    check_index(entry, raw)
    index = json.loads(raw)
    host, _, repo = registry.partition("/")
    own = client is None
    http = client or httpx.AsyncClient(timeout=120.0, follow_redirects=True)
    try:
        head = await _token(http, host, repo)

        async def get(path: str, digest: str) -> bytes:
            answer = await http.get(
                f"https://{host}/v2/{repo}/{path}/{digest}",
                headers={**head, "Accept": "application/vnd.oci.image.manifest.v1+json"},
            )
            answer.raise_for_status()
            if "sha256:" + hashlib.sha256(answer.content).hexdigest() != digest:
                raise ProofError(f"{digest[:19]} is not what its digest says")
            return answer.content

        wanted = entry.platforms[arch]
        att = next(
            m["digest"]
            for m in index["manifests"]
            if (m.get("annotations") or {}).get("vnd.docker.reference.digest") == wanted
        )
        manifest = json.loads(await get("manifests", att))
        layer = next(
            lay
            for lay in manifest["layers"]
            if (lay.get("annotations") or {}).get("in-toto.io/predicate-type")
            == "https://spdx.dev/Document"
        )
        document = json.loads(await get("blobs", layer["digest"]))
    except (StopIteration, KeyError, ValueError) as exc:
        raise ProofError(f"the signed index has no inventory of {arch}") from exc
    finally:
        if own:
            await http.aclose()
    _INVENTORIES[key] = packages(document)
    return _INVENTORIES[key]


def packages(document: dict[str, Any]) -> list[dict[str, str]]:
    """The packages of an in-toto SPDX attestation, from their package URLs."""
    out = []
    for p in (document.get("predicate") or document).get("packages", []):
        for ref in p.get("externalRefs") or []:
            if ref.get("referenceType") == "purl":
                out.append(
                    {
                        "purl": str(ref["referenceLocator"]),
                        "name": str(p.get("name") or ""),
                        "version": str(p.get("versionInfo") or ""),
                    }
                )
                break
    return out


def cyclonedx(entry: Approved, items: list[dict[str, str]]) -> dict[str, Any]:
    """The inventory as the CycloneDX document the data service takes."""
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {"component": {"type": "container", "name": "trivy", "version": entry.version}},
        "components": [
            {"type": "library", "name": i["name"], "version": i["version"], "purl": i["purl"]}
            for i in items
        ],
    }


def finding(severity: Severity, title: str, detail: str, advice: str, part: str) -> Finding:
    return Finding(
        id=scanner.gap_id(TARGET, part).replace("gap-", "scn-"),
        target=TARGET,
        kind=FindingKind.CONFIGURATION,
        severity=severity,
        title=title,
        detail=detail,
        recommendation=advice,
    )


def findings_for(status: Status, nodes: dict[str, str] | None = None) -> list[Finding]:
    """What the pages say when the scanner is not as approved. `nodes`: node -> the
    digest observed there."""
    where = ", ".join(f"{n} ({d[7:19]})" for n, d in sorted((nodes or {}).items()))
    shown = status.digest[:19] or "?"
    if status.state == "verified":
        return []
    if status.state == "revoked":
        return [
            finding(
                Severity.HIGH,
                tr("The scanner {digest} has been revoked", digest=shown),
                tr(
                    "Reason: {reason}. Running on: {nodes}.",
                    reason=status.reason,
                    nodes=where or "-",
                ),
                tr(
                    "Approve a verified replacement (opstend verify-scanner) and update "
                    "OpsTend; the image scan is paused until then."
                ),
                "revoked",
            )
        ]
    if status.state == "unapproved":
        return [
            finding(
                Severity.HIGH,
                tr("The scanner {digest} is not an approved release", digest=shown),
                status.reason,
                tr(
                    "Update OpsTend to a release that approves this scanner, or check a "
                    "candidate with opstend verify-scanner."
                ),
                "unapproved",
            )
        ]
    if status.state == "stale":
        return [
            finding(
                Severity.LOW,
                tr("The proof of the scanner could not be renewed"),
                tr(
                    "Last verified {when}. The check failed: {reason}",
                    when=status.checked[:10],
                    reason=status.reason,
                ),
                tr("Make sure this OpsTend can reach the Sigstore trust root, or has it cached."),
                "stale",
            )
        ]
    return [
        finding(
            Severity.HIGH,
            tr("The scanner {digest} could not be verified", digest=shown),
            status.reason,
            tr(
                "The image scan is paused: what is known about images stays as it was, and "
                "is not counted as clean."
            ),
            "unverified",
        )
    ]


async def observe(runner: Any, reference: str) -> str:
    """The digest of the scanner image as this machine has it ('' if it has none)."""
    try:
        result = await runner.run(
            ["podman", "image", "inspect", "--format", "{{.Digest}}", reference],
            check=False,
            timeout=60,
        )
    except Exception:  # an unreachable machine has no answer
        return ""
    found = DIGEST.search(result.stdout or "") if result.code == 0 else None
    return found.group(0) if found else ""


async def check_inventory(
    status: Status,
    service: advisories.Client,
    *,
    policy: Policy | None = None,
    fetched: list[dict[str, str]] | None = None,
) -> tuple[list[Finding], dict[str, Any]]:
    """Vulnerabilities of what the verified scanner contains, and advisories GitHub
    publishes for Trivy itself, from the vulnerability data service. Returns the
    findings and a summary of what was covered. `advisories.Unavailable` passes up."""
    policy = policy or load_policy()
    entry = next(a for a in policy.approved if a.index == status.index)
    items = fetched
    if items is None:
        items = await inventory(entry, status.architecture, policy.registry)
    report = await service.report_bom(cyclonedx(entry, items))
    out = advisories.findings(report, TARGET)
    out += advisories.gaps(report, TARGET, "trivy " + entry.version)
    from opstend.workloads import upstream

    running = tuple(int(p) for p in entry.version.split("."))
    try:
        found = await upstream.advisories(
            service, "aquasecurity/trivy", running, "v" + entry.version
        )
    except upstream.UpstreamError as exc:
        out.append(
            scanner.coverage_gap(
                TARGET,
                tr(
                    "The advisories of the scanner's own repository could not be read: {why}",
                    why=said(exc) or exc.code,
                ),
                part="repository-advisories",
            )
        )
        found = []
    for a in found:
        out.append(
            Finding(
                id=scanner._fid(TARGET, a.id, "aquasecurity/trivy"),
                target=TARGET,
                kind=FindingKind.VULNERABILITY,
                severity=Severity(a.severity),
                title=f"{a.cve or a.id} in Trivy",
                detail=a.summary,
                cve=a.cve,
                package="aquasecurity/trivy",
                installed=entry.version,
                fixed=a.fixed,
                recommendation=tr("Approve a fixed scanner release."),
            )
        )
    kinds: dict[str, int] = {}
    for i in items:
        kind = i["purl"].partition(":")[2].partition("/")[0]
        kinds[kind] = kinds.get(kind, 0) + 1
    updated = min((c.updated for c in report.coverage if c.updated), default=None)
    summary = {
        "components": len(items),
        "kinds": kinds,
        "data_updated": updated.isoformat() if updated else None,
        "checked": datetime.now(UTC).isoformat(),
        "advisories_read": not any(
            f.id.startswith("gap-") and "advisories" in f.detail for f in out
        ),
    }
    return out, summary


def record(
    status: Status, nodes: dict[str, str], inventory_summary: dict[str, Any] | None
) -> dict[str, Any]:
    """What the last run stored about the scanner (the pages show it)."""
    doc = asdict(status)
    doc["nodes"] = nodes
    doc["observed_at"] = datetime.now(UTC).isoformat()
    if inventory_summary is not None:
        doc["inventory"] = inventory_summary
    return doc


def mismatches(status: Status, nodes: dict[str, str]) -> list[Finding]:
    """Machines whose scanner image is not the one that was verified."""
    odd = {n: d for n, d in nodes.items() if d != status.digest}
    if not odd:
        return []
    return [
        finding(
            Severity.HIGH,
            tr("A node runs another scanner than the verified one"),
            tr(
                "Verified: {digest}. Observed: {nodes}.",
                digest=status.digest[:19],
                nodes=", ".join(f"{n} ({d[:19]})" for n, d in sorted(odd.items())),
            ),
            tr("Remove the image on that node; OpsTend pulls the verified digest again."),
            "mismatch",
        )
    ]
