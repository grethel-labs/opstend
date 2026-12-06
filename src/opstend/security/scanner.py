"""Independent security scans.

* Packages: Trivy when installed (most accurate for OS packages), otherwise the
  OSV database; Arch Linux, which OSV and Trivy do not cover, through the Arch Linux
  security tracker. Every finding notes which source produced it.
* Threat context: CISA KEV (known exploited) and FIRST EPSS (exploit
  probability) raise the priority of findings.
* Hardening: SSH, firewall, automatic updates and listening services.
* Exposure: OpsTend knows which services are published, so it can tell an
  exploitable service on the internet from the same package in a closed VLAN.

Coverage gaps are reported as findings too. A scan that could not run is
never shown as "no vulnerabilities".
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import httpx

from opstend import __version__
from opstend.core.models import Finding, FindingKind, Severity
from opstend.i18n import I18nStr, tr
from opstend.security.cache import Cache

OSV_URL = "https://api.osv.dev/v1"
KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
EPSS_URL = "https://api.first.org/data/v1/epss"
# Who asks: the public services can tell OpsTend apart and limit it on its own.
AGENT = f"OpsTend/{__version__} (+https://github.com/grethel-labs/opstend)"
# osv.dev is a free public service: a few requests at a time, and wait when it says so.
OSV_PARALLEL = 4
OSV_WAIT_MAX = 60.0
KEV_FRESH = 3600.0  # seconds within which the KEV catalog is not asked for again
KEV_USABLE = 7 * 86400.0  # how old a kept copy may be when cisa.gov cannot be reached
EPSS_FRESH = 86400.0  # FIRST publishes new scores once a day
# Distributions for which neither OSV nor Trivy has data (checked on 3 December 2026:
# the list of OSV ecosystems, and the operating systems Trivy 0.76 covers).
NO_SOURCE = {"fedora": "Fedora", "archarm": "Arch Linux ARM"}
# The Arch Linux security tracker: every advisory group (AVG) with its packages, the
# version found affected and the version that fixes it. Only for Arch Linux on x86_64;
# Arch Linux ARM builds its packages itself.
ARCH_TRACKER = "https://security.archlinux.org/issues/all.json"
ARCH_FRESH = 3600.0  # seconds a downloaded copy of the tracker is used
TRACKER_SEVERITY = {
    "Critical": Severity.CRITICAL,
    "High": Severity.HIGH,
    "Medium": Severity.MEDIUM,
    "Low": Severity.LOW,
}


def osv_ecosystem(manager_ecosystem: str, os_release: dict[str, str]) -> str | None:
    vid = os_release.get("VERSION_ID", "")
    os_id = os_release.get("ID", "")
    if os_id == "ubuntu" and vid:
        return (
            f"Ubuntu:{vid}:LTS"
            if vid.split(".")[1:2] == ["04"] and int(vid.split(".")[0]) % 2 == 0
            else f"Ubuntu:{vid}"
        )
    if os_id in ("debian", "raspbian") and vid:
        return f"Debian:{vid}"
    if os_id == "alpine" and vid:
        return "Alpine:v" + ".".join(vid.split(".")[:2])
    if os_id == "rocky" and vid:
        return f"Rocky Linux:{vid.split('.')[0]}"
    if os_id == "almalinux" and vid:
        return f"AlmaLinux:{vid.split('.')[0]}"
    if os_id == "opensuse-tumbleweed":
        # Its own records: the fixed versions of Leap and SLES do not apply to it.
        return "openSUSE:Tumbleweed"
    if manager_ecosystem == "SUSE" or os_id.startswith("opensuse"):
        return "openSUSE" if os_id.startswith("opensuse") else "SUSE"
    if os_id in ("rhel",):
        return "Red Hat"
    return None


def severity_from_cvss(score: float | None) -> Severity:
    if score is None:
        return Severity.MEDIUM
    if score >= 9.0:
        return Severity.CRITICAL
    if score >= 7.0:
        return Severity.HIGH
    if score >= 4.0:
        return Severity.MEDIUM
    return Severity.LOW


def _fid(*parts: str) -> str:
    return "vul-" + hashlib.sha1("|".join(parts).encode(), usedforsecurity=False).hexdigest()[:14]


def parse_trivy(report: dict[str, Any], target: str) -> list[Finding]:
    out = []
    system = (report.get("Metadata") or {}).get("OS") or {}
    if system.get("EOSL"):
        name = f"{system.get('Family', '?')} {system.get('Name', '')}".strip()
        out.append(
            Finding(
                id="eol-" + gap_id(target, f"os:{name}").removeprefix("gap-"),
                target=target,
                kind=FindingKind.CONFIGURATION,
                severity=Severity.HIGH,
                title=tr("{system} gets no security updates any more", system=name),
                detail=tr(
                    "Trivy reports that {system} has reached the end of its support: its "
                    "packages are no longer fixed.",
                    system=name,
                ),
                recommendation=tr(
                    "Move to a release of the distribution that is still supported; for an "
                    "application, use an image built on one."
                ),
            )
        )
    for result in report.get("Results", []) or []:
        for v in result.get("Vulnerabilities", []) or []:
            sev = str(v.get("Severity", "MEDIUM")).lower()
            out.append(
                Finding(
                    id=_fid(target, v.get("VulnerabilityID", ""), v.get("PkgName", "")),
                    target=target,
                    kind=FindingKind.VULNERABILITY,
                    severity=Severity(sev)
                    if sev in Severity.__members__.values()
                    else Severity.MEDIUM,
                    title=f"{v.get('VulnerabilityID')} in {v.get('PkgName')}",
                    detail=(v.get("Title") or v.get("Description") or "")[:500],
                    cve=v.get("VulnerabilityID"),
                    package=v.get("PkgName"),
                    installed=v.get("InstalledVersion"),
                    fixed=v.get("FixedVersion") or None,
                    recommendation=update_advice(v.get("PkgName"), v.get("FixedVersion") or None),
                )
            )
    return out


def cvss3_base(vector: str) -> float | None:
    """The base score of a CVSS 3.0 or 3.1 vector (FIRST's formula), or None."""
    parts = dict(p.split(":", 1) for p in vector.split("/")[1:] if ":" in p)
    try:
        scope = parts["S"] == "C"
        av = {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}[parts["AV"]]
        ac = {"L": 0.77, "H": 0.44}[parts["AC"]]
        pr = {"N": 0.85, "L": 0.68 if scope else 0.62, "H": 0.5 if scope else 0.27}[parts["PR"]]
        ui = {"N": 0.85, "R": 0.62}[parts["UI"]]
        c, i, a = ({"H": 0.56, "L": 0.22, "N": 0.0}[parts[k]] for k in ("C", "I", "A"))
    except KeyError:
        return None
    iss = 1 - (1 - c) * (1 - i) * (1 - a)
    impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if scope else 6.42 * iss
    if impact <= 0:
        return 0.0
    total = impact + 8.22 * av * ac * pr * ui
    # "Round up" to one decimal as the specification defines it.
    return math.ceil(min(1.08 * total if scope else total, 10) * 10 - 1e-9) / 10


WORDS = {
    "negligible": Severity.LOW,
    "low": Severity.LOW,
    "medium": Severity.MEDIUM,
    "moderate": Severity.MEDIUM,
    "high": Severity.HIGH,
    "important": Severity.HIGH,
    "critical": Severity.CRITICAL,
}


def osv_severity(v: dict[str, Any]) -> Severity:
    """What the database says in words, else the CVSS 3 score, else medium."""
    said = [str((v.get("database_specific") or {}).get("severity", "")).lower()]
    score = None
    for s in v.get("severity", []) or []:
        kind, value = str(s.get("type", "")), str(s.get("score", ""))
        if kind == "CVSS_V3" or value.startswith("CVSS:3"):
            score = cvss3_base(value) if score is None else score
        elif not kind.startswith("CVSS"):
            said.append(value.lower())  # a distribution's own rating, e.g. Ubuntu's
    for word in said:
        if word in WORDS:
            return WORDS[word]
    return severity_from_cvss(score)


def fixed_in(v: dict[str, Any], package: str, ecosystem: str | None = None) -> str | None:
    """The version that fixes this package: for its own distribution when the entry
    names one, else whatever the entry says.
    """
    found: dict[bool, str | None] = {}
    for aff in v.get("affected", []) or []:
        named = aff.get("package") or {}
        own = (
            bool(named)
            and named.get("name") == package
            and (ecosystem is None or named.get("ecosystem") == ecosystem)
        )
        found.setdefault(own, None)
        for rng in aff.get("ranges", []) or []:
            for ev in rng.get("events", []) or []:
                if "fixed" in ev:
                    found[own] = ev["fixed"]
    # An entry for its own distribution without a fix means: not fixed there yet,
    # even when a newer release of the distribution has one.
    if True in found:
        return found[True]
    return found.get(False)


def cve_of(v: dict[str, Any]) -> str:
    """The CVE an entry is about: an alias, or the upstream entry a distribution's own
    record refers to (Debian, Ubuntu); else the entry's own id."""
    for field in ("aliases", "upstream"):
        for name in v.get(field, []) or []:
            if str(name).startswith("CVE-"):
                return str(name)
    return str(v.get("id"))


def update_advice(package: str | None, fixed: str | None) -> str:
    if fixed:
        return tr("Update {package} to {version}", package=package or "?", version=fixed)
    return tr("No fix released yet; reduce exposure")


def parse_osv_vuln(
    v: dict[str, Any], target: str, package: str, installed: str, ecosystem: str | None = None
) -> Finding:
    cve = cve_of(v)
    fixed = fixed_in(v, package, ecosystem)
    return Finding(
        # By CVE: a distribution's advisory and its entry for the same CVE are one finding.
        id=_fid(target, str(cve), package),
        target=target,
        kind=FindingKind.VULNERABILITY,
        severity=osv_severity(v),
        title=f"{cve} in {package}",
        detail=(v.get("summary") or "")[:500],
        cve=cve,
        package=package,
        installed=installed,
        fixed=fixed,
        recommendation=update_advice(package, fixed),
    )


def trimmed(v: dict[str, Any]) -> dict[str, Any]:
    """What OpsTend reads of an OSV entry; the long lists of versions are not kept."""
    return {
        "id": v.get("id"),
        "modified": v.get("modified"),
        "aliases": v.get("aliases") or [],
        "upstream": v.get("upstream") or [],
        "summary": (v.get("summary") or "")[:500],
        "severity": v.get("severity") or [],
        "database_specific": {"severity": (v.get("database_specific") or {}).get("severity", "")},
        "affected": [
            {
                "package": {k: (a.get("package") or {}).get(k) for k in ("name", "ecosystem")},
                "ranges": [
                    {"events": [e for e in r.get("events", []) or [] if "fixed" in e]}
                    for r in a.get("ranges", []) or []
                ],
            }
            for a in v.get("affected", []) or []
        ],
    }


class ThreatFeeds:
    """KEV and EPSS, kept between runs. Unreachable feeds are reported, never silently
    skipped: `kev_ok` and `kev_age` say what the answer rests on.
    """

    def __init__(self, client: httpx.AsyncClient | None = None, cache: Cache | None = None) -> None:
        self.client = client or httpx.AsyncClient(timeout=30.0, headers={"user-agent": AGENT})
        self.cache = cache or Cache()
        self.kev: set[str] = set()
        self.kev_ok = False
        self.kev_at: float | None = None  # when the catalog in use was downloaded

    async def refresh_kev(self) -> None:
        """The catalog of known exploited flaws: the kept copy while it is fresh, a
        conditional request after that, and the kept copy again when cisa.gov is down.
        """
        kept = self.cache.kev()
        now = time.time()
        if kept and now - kept["at"] < KEV_FRESH:
            return self._use(kept)
        headers = {"if-none-match": kept["etag"]} if kept and kept.get("etag") else {}
        try:
            resp = await self.client.get(KEV_URL, headers=headers)
            if resp.status_code == 304 and kept:
                self.cache.set_kev(kept["ids"], kept.get("etag", ""), now)
                return self._use({**kept, "at": now})
            resp.raise_for_status()
            ids = sorted({v["cveID"] for v in resp.json().get("vulnerabilities", [])})
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            if kept and now - kept["at"] < KEV_USABLE:
                return self._use(kept)
            raise
        self.cache.set_kev(ids, resp.headers.get("etag", ""), now)
        self._use({"ids": ids, "at": now})

    def _use(self, kept: dict[str, Any]) -> None:
        self.kev, self.kev_ok, self.kev_at = set(kept["ids"]), True, float(kept["at"])

    async def epss(self, cves: Iterable[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        ids = sorted({c for c in cves if c and c.startswith("CVE-")})
        now = time.time()
        missing = []
        for cve in ids:
            kept = self.cache.epss(cve, now - EPSS_FRESH)
            if kept is None:
                missing.append(cve)
            elif kept >= 0:
                out[cve] = kept
        for i in range(0, len(missing), 100):
            chunk = missing[i : i + 100]
            resp = await self.client.get(EPSS_URL, params={"cve": ",".join(chunk)})
            resp.raise_for_status()
            scored = {row["cve"]: float(row["epss"]) for row in resp.json().get("data", [])}
            out.update(scored)
            # A CVE without a score is remembered too (as -1), so it is not asked again.
            self.cache.set_epss({cve: scored.get(cve, -1.0) for cve in chunk}, now)
        return out


async def _osv(client: httpx.AsyncClient, method: str, url: str, **kw: Any) -> httpx.Response:
    """One request to osv.dev. When it says "too many requests", wait as long as it
    asks (at most a minute) and try once more.
    """
    for attempt in (0, 1):
        resp = await client.request(method, url, headers={"user-agent": AGENT}, **kw)
        if resp.status_code != 429 or attempt:
            return resp
        try:
            wait = float(resp.headers.get("retry-after", "5"))
        except ValueError:
            wait = 5.0
        await asyncio.sleep(min(max(wait, 0.0), OSV_WAIT_MAX))
    return resp


async def osv_scan(
    client: httpx.AsyncClient,
    ecosystem: str,
    packages: list[tuple[str, str]],
    target: str,
    cache: Cache | None = None,
) -> list[Finding]:
    """Ask osv.dev about every package. An entry is downloaded once per run and kept
    on disk until osv.dev says it changed, so a second machine with the same packages
    costs one request, not thousands.
    """
    cache = cache or Cache()
    hits: list[tuple[str, str, str, str]] = []  # name, version, id, modified
    for i in range(0, len(packages), 500):
        chunk = packages[i : i + 500]
        queries = [{"package": {"name": n, "ecosystem": ecosystem}, "version": v} for n, v in chunk]
        waiting = list(range(len(chunk)))
        while waiting:
            asked = [queries[k] for k in waiting]
            resp = await _osv(client, "POST", f"{OSV_URL}/querybatch", json={"queries": asked})
            resp.raise_for_status()
            more = []
            for k, result in zip(waiting, resp.json().get("results", []), strict=False):
                name, version = chunk[k]
                for ref in result.get("vulns", []) or []:
                    hits.append((name, version, ref["id"], str(ref.get("modified", ""))))
                # A package with very many entries comes in pages.
                if result.get("next_page_token"):
                    queries[k] = {**queries[k], "page_token": result["next_page_token"]}
                    more.append(k)
            waiting = more
    wanted = {vid: modified for _, _, vid, modified in hits}
    entries: dict[str, dict[str, Any]] = {}
    limit = asyncio.Semaphore(OSV_PARALLEL)

    async def fetch(vid: str, modified: str) -> None:
        kept = cache.vuln(vid, modified)
        if kept is not None:
            entries[vid] = kept
            return
        async with limit:
            detail = await _osv(client, "GET", f"{OSV_URL}/vulns/{vid}")
        if detail.status_code == 200:
            entries[vid] = trimmed(detail.json())
            cache.set_vuln(vid, modified, entries[vid])
        elif detail.status_code != 404:
            detail.raise_for_status()

    await asyncio.gather(*(fetch(vid, modified) for vid, modified in wanted.items()))
    return [
        parse_osv_vuln(entries[vid], target, name, version, ecosystem)
        for name, version, vid, _ in hits
        if vid in entries
    ]


def parse_arch_tracker(groups: Any, packages: list[tuple[str, str]], target: str) -> list[Finding]:
    """Findings of an Arch Linux machine from the tracker's groups: one per CVE of a
    group that names an installed package, when the installed version is older than
    the fixed one, or when the group has no fix yet and is marked vulnerable."""
    from opstend.updates import versions

    if not isinstance(groups, list):
        raise ValueError("unexpected answer of the Arch Linux security tracker")
    installed = dict(packages)
    out: dict[str, Finding] = {}
    for g in groups:
        if not isinstance(g, dict) or g.get("status") == "Not affected":
            continue
        fixed = g.get("fixed") if isinstance(g.get("fixed"), str) else None
        for package in g.get("packages") or []:
            version = installed.get(str(package))
            if version is None:
                continue
            if fixed is not None and versions.alpm(version, fixed) >= 0:
                continue
            if fixed is None and g.get("status") != "Vulnerable":
                continue
            avg = str(g.get("name", "AVG"))[:40]
            for issue in [str(i)[:40] for i in g.get("issues") or []] or [avg]:
                found = Finding(
                    id=_fid(target, issue, str(package)),
                    target=target,
                    kind=FindingKind.VULNERABILITY,
                    severity=TRACKER_SEVERITY.get(str(g.get("severity")), Severity.MEDIUM),
                    title=f"{issue} in {package}",
                    detail=f"{avg} ({g.get('type', 'unknown')})"[:500],
                    cve=issue,
                    package=str(package),
                    installed=version,
                    fixed=fixed,
                    recommendation=update_advice(str(package), fixed),
                )
                out.setdefault(found.id, found)
    return list(out.values())


_tracker: dict[str, Any] = {}  # the last copy of the Arch Linux tracker: {"at", "groups"}


async def arch_scan(
    client: httpx.AsyncClient, packages: list[tuple[str, str]], target: str
) -> list[Finding]:
    """Compare an Arch Linux machine's packages with the Arch Linux security tracker.
    One download serves every machine for an hour."""
    now = time.time()
    if not _tracker or now - float(_tracker["at"]) > ARCH_FRESH:
        resp = await client.get(ARCH_TRACKER, headers={"user-agent": AGENT})
        resp.raise_for_status()
        _tracker.update({"at": now, "groups": resp.json()})
    return parse_arch_tracker(_tracker["groups"], packages, target)


@dataclass
class Exposure:
    """Which targets are reachable from outside, from publications and firewall data."""

    public: set[str]
    lan: set[str]


def _stored(f: Finding, field: str) -> str:
    """A text of a finding with its template again, so that it can become part of
    another sentence and still follow the reader's language.
    """
    value = getattr(f, field) or ""
    meta = f.i18n.get(field)
    return I18nStr(value, meta["t"], meta.get("p", {})) if value and meta else value


def prioritize(
    findings: list[Finding], kev: set[str], epss: dict[str, float], exposure: Exposure
) -> list[Finding]:
    """Raise severity for known exploitation and exposure; lower it for closed targets."""
    for f in findings:
        if f.cve:
            # A finding from the vulnerability data service already says both.
            f.kev = f.kev or f.cve in kev
            f.epss = epss.get(f.cve, f.epss)
        f.exposed = f.target in exposure.public
        if f.kev and f.exposed:
            f.severity = Severity.CRITICAL
            f.recommendation = tr(
                "{advice}. Known exploited and reachable from the internet: act now.",
                advice=_stored(f, "recommendation") or tr("No fix released yet; reduce exposure"),
            )
            f.remember_texts("recommendation")
        elif f.kev or (f.epss or 0) >= 0.2:
            if f.severity in (Severity.LOW, Severity.MEDIUM):
                f.severity = Severity.HIGH
    order = {Severity.CRITICAL: 0, Severity.HIGH: 1, Severity.MEDIUM: 2, Severity.LOW: 3}
    return sorted(findings, key=lambda f: (order[Severity(f.severity)], -(f.epss or 0)))


# --- hardening ---------------------------------------------------------------


def parse_sshd_t(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        if key:
            out[key.lower()] = value.strip().lower()
    return out


def hardening_findings(
    target: str,
    sshd: dict[str, str],
    nft_rules: str,
    listening: list[tuple[str, int, str]],
    auto_updates: bool,
) -> list[Finding]:
    out = []

    def add(code: str, sev: Severity, title: str, detail: str, fix: str) -> None:
        out.append(
            Finding(
                id=f"hard-{code}-{hashlib.sha1(target.encode(), usedforsecurity=False).hexdigest()[:8]}",
                target=target,
                kind=FindingKind.HARDENING,
                severity=sev,
                title=title,
                detail=detail,
                recommendation=fix,
            )
        )

    if sshd.get("passwordauthentication") == "yes":
        add(
            "ssh-password",
            Severity.HIGH,
            "SSH accepts passwords",
            "Password logins can be brute-forced.",
            "Use keys only: PasswordAuthentication no",
        )
    if sshd.get("permitrootlogin") in ("yes",):
        add(
            "ssh-root",
            Severity.MEDIUM,
            "SSH allows root login with a password",
            "Root should log in with a key at most.",
            "PermitRootLogin prohibit-password",
        )
    if "chain input" not in nft_rules or "policy drop" not in nft_rules:
        add(
            "firewall",
            Severity.HIGH,
            "No default-deny host firewall",
            "Every listening service is reachable from all networks.",
            "Enable the OpsTend host firewall profile",
        )
    if not auto_updates:
        add(
            "auto-updates",
            Severity.MEDIUM,
            "Automatic security updates are off",
            "Security fixes wait for manual action.",
            "Let OpsTend apply security updates in the window",
        )
    risky = {
        23: "telnet",
        21: "ftp",
        111: "rpcbind",
        2375: "docker (unencrypted)",
        6379: "redis",
        27017: "mongodb",
        9200: "elasticsearch",
    }
    for addr, port, proc in listening:
        if port in risky and addr in ("0.0.0.0", "::", "*"):  # noqa: S104
            add(
                f"listen-{port}",
                Severity.HIGH,
                f"{risky[port]} listens on all interfaces",
                f"{proc or 'A process'} accepts connections on port {port} from any network.",
                "Bind it to localhost or a service network",
            )
    return out


def parse_ss(text: str) -> list[tuple[str, int, str]]:
    """`ss -Htlnp`: State Recv-Q Send-Q Local:Port Peer:Port Process."""
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        local = parts[3]
        addr, _, port = local.rpartition(":")
        proc = parts[5] if len(parts) > 5 else ""
        name = proc.split('"')[1] if '"' in proc else ""
        try:
            out.append((addr.strip("[]"), int(port), name))
        except ValueError:
            continue
    return out


def gap_id(target: str, part: str) -> str:
    digest = hashlib.sha1(f"{target}|{part}".encode(), usedforsecurity=False).hexdigest()
    return f"gap-{digest[:12]}"


def coverage_gap(target: str, reason: str, *, part: str = "", advice: str | None = None) -> Finding:
    """Something that could not be checked, as a finding. `part` names what was not
    checked (the packages, the hardening, one image): two gaps of one target are two
    findings, and the same gap keeps its id from run to run. `advice` says what to do.
    """
    return Finding(
        id=gap_id(target, part or str(reason)),
        target=target,
        kind=FindingKind.CONFIGURATION,
        severity=Severity.MEDIUM,
        title=tr("Security scan incomplete"),
        detail=reason,
        recommendation=advice
        or tr(
            "Look at the reason above. Until it is solved, nothing is known about this "
            "part: it is not clean."
        ),
    )


def no_source(target: str, os_release: dict[str, str]) -> Finding:
    """A distribution nobody publishes checkable data for."""
    name = NO_SOURCE.get(os_release.get("ID", "")) or os_release.get("PRETTY_NAME") or "this OS"
    return coverage_gap(
        target,
        tr(
            "No vulnerability source for {os}: OSV has no data for it, and Trivy does not "
            "check it.",
            os=name,
        ),
        part="packages",
        advice=tr(
            "Keep its updates installed: OpsTend installs them, but cannot tell which "
            "known flaws its packages have."
        ),
    )


def load_trivy_json(text: str) -> dict[str, Any]:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("unexpected Trivy output")
    return data
