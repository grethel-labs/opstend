"""Client of a vulnerability data service (https://github.com/grethel-labs/advisories).

The service keeps its own copy of the OSV data, the CISA KEV catalog and the EPSS
scores and answers over HTTP, so that OpsTend's scan needs no internet. OpsTend uses:

* ``POST /v1/report``: a list of packages (the packages of a host) or a CycloneDX
  document (the contents of an image) in; findings with severity, fixed versions, KEV
  and EPSS, and the *coverage* per ecosystem out. An ecosystem the service could not
  answer comes back as ``source: none``: nothing is known about it, which is never the
  same as "no findings".
* ``GET /readyz`` and ``GET /v1/status``: whether its first load is complete, and how
  old its data is.
* ``POST /v1/query`` with the ecosystem ``GIT`` and
  ``GET /v1/repositories/github/{owner}/{name}/advisories``: OSV's records of an
  application's source repository at a tag, and the advisories GitHub publishes for
  it (see workloads.upstream). The service asks those sources and keeps the answers.
* ``POST /v1/threats``: KEV and EPSS of the CVE ids of those advisories.

Every request carries ``Authorization: Bearer <key>``. The key is never part of a log
line or an error text. TLS is verified, against the stored certificate authority when
there is one. The service is somebody else's program: every answer is checked before
anything is taken from it.
"""

from __future__ import annotations

import asyncio
import json
import ssl
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from opstend.core.models import Finding, FindingKind, Severity
from opstend.i18n import said, tr, trn
from opstend.security import scanner

# One request carries at most this many packages; a service that finds it too large
# (413) gets them in smaller parts.
CHUNK = 1000
THREATS = 1000  # CVE ids per question about KEV and EPSS
SMALLEST = 50
WAIT_MAX = 60.0  # how long a "too many requests" answer may ask OpsTend to wait
UNMAPPED = "unmapped:"  # coverage label of what the service cannot map to any data
OS_PACKAGES = {"rpm", "deb", "apk", "alpm"}  # package URL types of distributions
# A package every Debian mirror knows flaws of: asked to prove that answers are real.
# Asked to prove that a service answers: a package of each kind of host OpsTend
# manages, in a version that has known flaws. The first one the service mirrors is used.
SAMPLES = (
    {"ecosystem": "Debian:12", "name": "openssl", "version": "3.0.11-1~deb12u2"},
    {"ecosystem": "Ubuntu:22.04:LTS", "name": "openssl", "version": "3.0.2-0ubuntu1"},
    {"ecosystem": "Alpine:v3.18", "name": "openssl", "version": "3.1.0-r0"},
)
SAMPLE = SAMPLES[0]
LEVELS = {
    "low": Severity.LOW,
    "medium": Severity.MEDIUM,
    "high": Severity.HIGH,
    "critical": Severity.CRITICAL,
    # Unknown is not harmless: shown as medium.
    "unknown": Severity.MEDIUM,
}
ORDER = [Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL]


class Unavailable(RuntimeError):
    """The service did not answer, or not in a way OpsTend can use. `reason` is a
    sentence part for people, in the reader's language.
    """

    def __init__(
        self, reason: str, status: int | None = None, *, certificate: bool = False
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status
        self.certificate = certificate  # its certificate was not accepted


class TooLarge(Unavailable):
    """The service refused the size of a request (413)."""


def moment(value: Any) -> datetime | None:
    """An RFC 3339 time from an answer, or None."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@dataclass
class Coverage:
    ecosystem: str
    source: str  # mirror | upstream | none
    updated: datetime | None
    packages: int = 0
    # The newest advisory the mirror holds for exactly this release (services from 0.2).
    newest: datetime | None = None


@dataclass
class Report:
    findings: list[dict[str, Any]] = field(default_factory=list)
    coverage: list[Coverage] = field(default_factory=list)

    def add(self, other: Report) -> None:
        self.findings += other.findings
        known = {c.ecosystem: c for c in self.coverage}
        for c in other.coverage:
            if c.ecosystem in known:
                known[c.ecosystem].packages += c.packages
            else:
                self.coverage.append(c)

    def oldest(self) -> datetime | None:
        """The oldest refresh among the data that answered."""
        times = [c.updated for c in self.coverage if c.updated and c.source != "none"]
        return min(times) if times else None


def parse_report(data: Any) -> Report:
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise Unavailable(tr("its answer is not a report"))
    coverage = []
    for item in data.get("coverage") or []:
        if not isinstance(item, dict) or not item.get("ecosystem"):
            continue
        source = str(item.get("source", "none"))
        coverage.append(
            Coverage(
                ecosystem=str(item["ecosystem"])[:100],
                # A word OpsTend does not know is not trusted to mean "answered".
                source=source if source in ("mirror", "upstream") else "none",
                updated=moment(item.get("updated")),
                packages=int(item.get("packages") or 0)
                if isinstance(item.get("packages"), int)
                else 0,
                newest=moment(item.get("newest")),
            )
        )
    return Report([f for f in data["findings"] if isinstance(f, dict)], coverage)


@dataclass
class Status:
    """What `/v1/status` says, read tolerantly: its exact fields are the service's."""

    ready: bool | None = None
    version: str = ""
    updated: datetime | None = None  # the oldest refresh among its sources
    progress: float | None = None  # per cent of the load under way, when it says
    phase: str = ""
    ecosystems: tuple[str, ...] = ()  # what it has loaded, when it says

    def as_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "version": self.version,
            "updated": self.updated.isoformat() if self.updated else None,
            "progress": self.progress,
            "phase": self.phase,
        }


def parse_status(data: Any) -> Status:
    if not isinstance(data, dict):
        raise Unavailable(tr("its status is not readable"))
    times: list[datetime] = []
    shares: list[float] = []

    def walk(value: Any, depth: int) -> None:
        if depth > 4:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if key in ("updated", "last_updated", "updated_at") and (at := moment(item)):
                    times.append(at)
                elif key == "progress" and isinstance(item, (int, float)) and depth > 0:
                    shares.append(float(item))
                else:
                    walk(item, depth + 1)
        elif isinstance(value, list):
            for item in value[:200]:
                walk(item, depth + 1)

    walk(data, 0)
    # The service lists what it mirrors, each with `loaded`: the share that is done.
    listed = [e for e in data.get("ecosystems") or [] if isinstance(e, dict) and e.get("name")]
    loaded = tuple(str(e["name"])[:100] for e in listed if e.get("loaded") is True)
    progress = data.get("progress")
    if not isinstance(progress, (int, float)) or isinstance(progress, bool):
        progress = sum(shares) / len(shares) if shares else None
    if progress is None and any(isinstance(e.get("loaded"), bool) for e in listed):
        progress = len(loaded) / len(listed)
    if progress is not None:
        progress = round(progress * 100 if progress <= 1 else progress, 1)
        progress = max(0.0, min(100.0, progress))
    phase = next(
        (str(data[k])[:120] for k in ("phase", "state", "message") if isinstance(data.get(k), str)),
        "",
    )
    ready = data.get("ready")
    return Status(
        ready=ready if isinstance(ready, bool) else None,
        version=str(data.get("version") or "")[:40],
        updated=min(times) if times else None,
        progress=progress,
        phase=phase,
        ecosystems=loaded,
    )


class Client:
    def __init__(
        self,
        address: str,
        key: str,
        ca_pem: str = "",
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 120.0,
    ) -> None:
        self.address = address.rstrip("/")
        self._key = key
        self._ca_pem = ca_pem
        self._transport = transport
        self.timeout = timeout

    def __repr__(self) -> str:  # never the key
        return f"advisories.Client({self.address!r})"

    def _http(self, timeout: float) -> httpx.AsyncClient:
        verify: ssl.SSLContext | bool = True
        if self._ca_pem and self.address.startswith("https://"):
            # Exactly this authority, not the public ones as well.
            verify = ssl.create_default_context(cadata=self._ca_pem)
        return httpx.AsyncClient(
            base_url=self.address,
            headers={
                # No header without a key: httpx refuses "Bearer " itself, in words
                # nobody understands.
                **({"authorization": f"Bearer {self._key}"} if self._key else {}),
                "accept": "application/json",
                "user-agent": scanner.AGENT,
            },
            timeout=httpx.Timeout(timeout, connect=10.0),
            verify=verify,
            transport=self._transport,
            follow_redirects=False,
        )

    async def _call(
        self, method: str, path: str, body: Any = None, timeout: float | None = None
    ) -> httpx.Response:
        """One request. A rate limit is waited out once; everything else that is not a
        usable answer becomes `Unavailable` with a reason for people.
        """
        try:
            async with self._http(timeout or self.timeout) as http:
                for attempt in (0, 1):
                    resp = await http.request(method, path, json=body)
                    if resp.status_code != 429 or attempt:
                        break
                    await asyncio.sleep(_wait(resp))
        except ssl.SSLError as exc:
            raise Unavailable(
                tr("its certificate was not accepted ({error})", error=said(exc)), certificate=True
            ) from None
        except httpx.TimeoutException:
            raise Unavailable(tr("it did not answer in time")) from None
        except httpx.HTTPError as exc:
            # The text of a connection error names the address at most, never a header.
            detail = str(exc) or type(exc).__name__
            if "CERTIFICATE_VERIFY_FAILED" in detail:
                raise Unavailable(
                    tr("its certificate was not accepted ({error})", error=detail[:200]),
                    certificate=True,
                ) from None
            raise Unavailable(tr("no connection ({error})", error=detail[:200])) from None
        if resp.status_code in (401, 403):
            said_why = (
                tr("it refused the key")
                if self._key
                else tr("OpsTend has no key for it: none is stored, or it cannot be read now")
            )
            raise Unavailable(said_why, resp.status_code)
        if resp.status_code == 413:
            raise TooLarge(tr("the request was too large for it"), 413)
        if resp.status_code == 429:
            raise Unavailable(tr("it answers too many requests right now"), 429)
        if resp.status_code >= 400:
            raise Unavailable(
                tr(
                    "it answered with an error (HTTP {status}: {message})",
                    status=resp.status_code,
                    message=_error_text(resp),
                ),
                resp.status_code,
            )
        return resp

    async def ready(self) -> bool:
        """Whether its first load is complete (`/readyz` answers 200)."""
        try:
            await self._call("GET", "/readyz", timeout=15.0)
        except Unavailable as exc:
            if exc.status == 503:
                return False
            raise
        return True

    async def status(self) -> Status:
        resp = await self._call("GET", "/v1/status", timeout=15.0)
        return parse_status(_json(resp))

    async def vuln(self, vuln_id: str) -> dict[str, Any] | None:
        """One OSV record as the service holds it; None when it holds none by that id."""
        try:
            resp = await self._call("GET", f"/v1/vulns/{quote(vuln_id, safe='')}", timeout=30.0)
        except Unavailable as exc:
            if exc.status == 404:
                return None
            raise
        doc = _json(resp)
        return doc if isinstance(doc, dict) else None

    async def report(self, packages: list[dict[str, str]]) -> Report:
        """Findings for a list of packages (`{ecosystem, name, version}` each)."""
        total = Report()
        size = CHUNK
        start = 0
        while start < len(packages):
            part = packages[start : start + size]
            try:
                resp = await self._call("POST", "/v1/report", {"packages": part})
            except TooLarge:
                if size <= SMALLEST:
                    raise
                size = max(SMALLEST, size // 2)
                continue
            total.add(parse_report(_json(resp)))
            start += len(part)
        return total

    async def report_bom(self, bom: dict[str, Any]) -> Report:
        """Findings for the components of a CycloneDX document."""
        if bom.get("bomFormat") != "CycloneDX":
            raise ValueError("not a CycloneDX document")
        return parse_report(_json(await self._call("POST", "/v1/report", bom)))

    async def repository_advisories(self, repo: str) -> list[dict[str, Any]]:
        """The security advisories GitHub publishes for `owner/name`, as GitHub writes
        them; the service asks GitHub and keeps the answer for a while."""
        owner, _, name = repo.partition("/")
        path = (f"/v1/repositories/github/{quote(owner, safe='')}/{quote(name, safe='')}"
                "/advisories")  # fmt: skip
        data = _json(await self._call("GET", path, timeout=30.0))
        if not isinstance(data, dict) or not isinstance(data.get("advisories"), list):
            raise Unavailable(tr("its answer is not a list of advisories"))
        return [a for a in data["advisories"] if isinstance(a, dict)]

    async def osv_query(self, query: dict[str, Any]) -> dict[str, Any]:
        """The service's answer to one query of the OSV API (`/v1/query`): for the
        ecosystem GIT, OSV's records of a repository at a tag."""
        data = _json(await self._call("POST", "/v1/query", query, timeout=30.0))
        if not isinstance(data, dict):
            raise Unavailable(tr("its answer is not JSON"))
        return data

    async def threats(self, cves: list[str]) -> dict[str, tuple[bool, float | None]]:
        """KEV (listed or not) and EPSS score of CVE ids known from elsewhere."""
        out: dict[str, tuple[bool, float | None]] = {}
        for start in range(0, len(cves), THREATS):
            data = _json(await self._call("POST", "/v1/threats",
                                          {"cves": cves[start : start + THREATS]}))  # fmt: skip
            for item in (data.get("threats") if isinstance(data, dict) else None) or []:
                if not isinstance(item, dict) or not isinstance(item.get("cve"), str):
                    continue
                score = _part(item, "epss").get("score")
                out[item["cve"]] = (
                    _part(item, "kev").get("listed") is True,
                    float(score) if isinstance(score, (int, float)) else None,
                )
        return out

    async def check(self) -> dict[str, Any]:
        """Prove that the service is usable: it is ready, and a real question gets a
        real answer. Returns what the page shows; raises `Unavailable` otherwise.
        """
        status = await self.status()
        ready = status.ready if status.ready is not None else await self.ready()
        if not ready:
            raise Unavailable(
                tr("it is still loading its data ({progress} %)", progress=status.progress)
                if status.progress is not None
                else tr("it is still loading its data")
            )
        sample = next(
            (s for s in SAMPLES if s["ecosystem"].split(":")[0] in status.ecosystems), SAMPLE
        )
        answer = await self.report([sample])
        covered = next((c for c in answer.coverage if c.ecosystem == sample["ecosystem"]), None)
        if covered is None or covered.source == "none":
            raise Unavailable(tr("it has no data for {ecosystem}", ecosystem=sample["ecosystem"]))
        if not answer.findings:
            raise Unavailable(
                tr(
                    "it knows no flaw of {package} {version}, which has several: its data is "
                    "incomplete",
                    package=sample["name"],
                    version=sample["version"],
                )
            )
        updated = covered.updated or status.updated
        return {
            **status.as_dict(),
            "ready": True,
            "updated": updated.isoformat() if updated else None,
            "sample": {
                "package": f"{sample['name']} {sample['version']}",
                "ecosystem": covered.ecosystem,
                "findings": len(answer.findings),
                "source": covered.source,
            },
        }


def _wait(resp: httpx.Response) -> float:
    try:
        return min(max(float(resp.headers.get("retry-after", "5")), 0.0), WAIT_MAX)
    except ValueError:
        return 5.0


def _json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except (ValueError, json.JSONDecodeError):
        raise Unavailable(tr("its answer is not JSON")) from None


def _error_text(resp: httpx.Response) -> str:
    """The service's own words for an error: `{"error": {"code", "message"}}`."""
    try:
        error = resp.json().get("error") or {}
        return str(error.get("message") or error.get("code") or "")[:200] or "-"
    except (ValueError, AttributeError):
        return "-"


# -- from a report to findings ---------------------------------------------------------


def findings(report: Report, target: str) -> list[Finding]:
    """The findings of a report on `target`. Two entries for the same CVE in the same
    package (a distribution's advisory and its entry for the CVE) are one finding.
    """
    best: dict[str, Finding] = {}
    for item in report.findings:
        package = _part(item, "package")
        name = str(package.get("name") or "?")[:200]
        cve = str(item.get("cve") or item.get("id") or "?")[:80]
        severity = _part(item, "severity")
        kev = _part(item, "kev")
        epss = _part(item, "epss")
        score = epss.get("score")
        fixes = [str(v)[:80] for v in item.get("fixed") or [] if isinstance(v, (str, int, float))]
        fixed = ", ".join(fixes[:3]) or None
        found = Finding(
            id=scanner._fid(target, cve, name),
            target=target,
            kind=FindingKind.VULNERABILITY,
            severity=LEVELS.get(str(severity.get("level", "unknown")).lower(), Severity.MEDIUM),
            title=f"{cve} in {name}",
            detail=str(item.get("summary") or "")[:500],
            cve=cve,
            package=name,
            installed=str(package.get("version") or "")[:80] or None,
            fixed=fixed,
            kev=kev.get("listed") is True,
            epss=float(score)
            if isinstance(score, (int, float)) and not isinstance(score, bool) and 0 <= score <= 1
            else None,
            recommendation=scanner.update_advice(name, fixed),
        )
        known = best.get(found.id)
        if known is None or _rank(found) > _rank(known):
            best[found.id] = found
    return list(best.values())


def _part(item: dict[str, Any], key: str) -> dict[str, Any]:
    value = item.get(key)
    return value if isinstance(value, dict) else {}


def _rank(f: Finding) -> tuple[int, bool, bool]:
    return (ORDER.index(Severity(f.severity)), f.kev, f.fixed is not None)


def gaps(report: Report, target: str, what: str = "") -> list[Finding]:
    """An ecosystem the service could not answer is a gap: unknown, not clean."""
    out = []
    for c in report.coverage:
        if c.source != "none":
            continue
        if c.ecosystem.startswith(UNMAPPED):
            kind = c.ecosystem.removeprefix(UNMAPPED)
            if kind.split("/")[0] in OS_PACKAGES:
                out.append(
                    scanner.coverage_gap(
                        target,
                        trn(
                            "No vulnerability data exists for {count} system package of {what} "
                            "({kind}): nothing is known about it.",
                            "No vulnerability data exists for {count} system packages of "
                            "{what} ({kind}): nothing is known about them.",
                            count=c.packages,
                            what=what or target,
                            kind=kind,
                        ),
                        part=f"packages:{c.ecosystem}:{what}",
                        advice=tr(
                            "OSV has no data for this distribution (Fedora and Arch Linux ARM "
                            "are two of them). Keep it up to date: which known flaws its packages "
                            "have cannot be told."
                        ),
                    )
                )
            continue
        out.append(
            scanner.coverage_gap(
                target,
                trn(
                    "The vulnerability data service has no data for {ecosystem}: nothing is "
                    "known about {count} package of {what}.",
                    "The vulnerability data service has no data for {ecosystem}: nothing is "
                    "known about {count} packages of {what}.",
                    ecosystem=c.ecosystem,
                    count=c.packages,
                    what=what or target,
                ),
                part=f"packages:{c.ecosystem}:{what}",
                advice=tr(
                    "Add {ecosystem} to the data the service mirrors, or let it ask osv.dev for "
                    "what it does not have. OSV itself has no data for Fedora and Arch Linux ARM.",
                    ecosystem=c.ecosystem,
                ),
            )
        )
    return out


def notes(report: Report, target: str, what: str = "") -> list[Finding]:
    """Contents the service cannot map to any vulnerability data and that are not the
    packages of a distribution (it counts them under labels that start with
    `unmapped:`): a package URL of a kind OSV has no ecosystem for, an entry without
    package URL. No source knows more about them, so this is said once per kind, as a
    low finding; packages of a distribution without data are a gap (see `gaps`).
    """
    out = []
    for c in report.coverage:
        if c.source != "none" or not c.ecosystem.startswith(UNMAPPED):
            continue
        kind = c.ecosystem.removeprefix(UNMAPPED)
        if kind.split("/")[0] in OS_PACKAGES:
            continue
        out.append(
            Finding(
                id="note-" + scanner.gap_id(target, f"{c.ecosystem}:{what}").removeprefix("gap-"),
                target=target,
                kind=FindingKind.CONFIGURATION,
                severity=Severity.LOW,
                title=tr("Contents that no vulnerability data covers"),
                detail=trn(
                    "{count} entry of {what} cannot be looked up: there is no vulnerability data "
                    "for contents of this kind ({kind}).",
                    "{count} entries of {what} cannot be looked up: there is no "
                    "vulnerability data for contents of this kind ({kind}).",
                    count=c.packages,
                    what=what or target,
                    kind=kind,
                ),
                recommendation=tr(
                    "No source of vulnerability data knows more about them. Keep the image "
                    "up to date."
                ),
            )
        )
    return out


def no_coverage(target: str, what: str, names: dict[str, str]) -> Finding:
    """Packages of a host that no vulnerability data speaks for, though the rest of the host
    has data (Arch Linux ARM: its own repositories and kernels). Said once per host, as a
    low finding: updates of these packages are never called security updates, and it does
    not keep the other packages from being classified."""
    shown = sorted(names)
    listed = ", ".join(shown[:12]) + (f", +{len(shown) - 12}" if len(shown) > 12 else "")
    return Finding(
        id="note-" + scanner.gap_id(target, f"no-coverage:{what}").removeprefix("gap-"),
        target=target,
        kind=FindingKind.CONFIGURATION,
        severity=Severity.LOW,
        title=tr("Packages that no vulnerability data covers"),
        detail=trn(
            "{count} package of {what} is not covered by any vulnerability data: {names}. "
            "Nobody publishes advisories for packages that only Arch Linux ARM builds, so "
            "nothing is known about their flaws, and their updates are not marked as "
            "security updates.",
            "{count} packages of {what} are not covered by any vulnerability data: {names}. "
            "Nobody publishes advisories for packages that only Arch Linux ARM builds, so "
            "nothing is known about their flaws, and their updates are not marked as "
            "security updates.",
            count=len(shown),
            what=what,
            names=listed,
        ),
        recommendation=tr(
            "Keep them up to date. The other packages of this machine are checked against the "
            "Arch Linux security tracker."
        ),
    )


# A release without a new advisory for this long has most likely lost its security support.
SILENT_DAYS = 365


def unsupported(
    report: Report, target: str, what: str = "", now: datetime | None = None
) -> list[Finding]:
    """A distribution release that has had no new advisory for a year: few findings then
    mean that nobody looks any more, not that it is safe."""
    now = now or datetime.now(UTC)
    out = []
    for c in report.coverage:
        if c.source != "mirror" or c.newest is None or ":" not in c.ecosystem:
            continue
        newest = c.newest if c.newest.tzinfo else c.newest.replace(tzinfo=UTC)
        if (now - newest).days < SILENT_DAYS:
            continue
        out.append(
            Finding(
                id="eol-" + scanner.gap_id(target, f"{c.ecosystem}:{what}").removeprefix("gap-"),
                target=target,
                kind=FindingKind.CONFIGURATION,
                severity=Severity.HIGH,
                title=tr("{ecosystem} gets no security advisories any more", ecosystem=c.ecosystem),
                detail=trn(
                    "The newest advisory for {ecosystem} is from {date}. Its {count} package in "
                    "{what} is probably no longer fixed, and new flaws in it are not recorded, "
                    "so few findings do not mean it is safe.",
                    "The newest advisory for {ecosystem} is from {date}. Its {count} packages "
                    "in {what} are probably no longer fixed, and new flaws in them are not "
                    "recorded, so few findings do not mean they are safe.",
                    ecosystem=c.ecosystem,
                    date=newest.date().isoformat(),
                    count=c.packages,
                    what=what or target,
                ),
                recommendation=tr(
                    "Move to a release of the distribution that is still supported; for an "
                    "application, use an image built on one."
                ),
            )
        )
    return out
