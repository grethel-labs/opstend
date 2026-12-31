"""The security scan of the whole fleet: where the data comes from, what happens when
the source fails, and what stays between runs.

Runs on the leader every six hours, when a person asks for it (at most every ten
minutes), and for one host after its updates were installed.

* **Source.** The vulnerability data service (opstend.vulndata), and nothing else: it
  answers with severity, KEV and EPSS. Without one, or when it fails, the scan says
  since when and why with one finding and one incident ("vulnerability data
  unavailable"), keeps every vulnerability finding it knew, and still checks the
  hardening of the hosts, which needs no data.
* **What stays.** A finding keeps its `first_seen` as long as it is found again. One
  that is gone is kept as resolved (`resolved_at`) for 30 days, so people see what was
  fixed. A target whose check did not complete keeps its findings: unknown is neither
  clean nor fixed.

The state of the last run is in the replicated store (`STATE`), so every node shows it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend import directory_backup, i18n, vulndata
from opstend.cluster.consensus import Role
from opstend.core.models import Finding, FindingKind, Severity
from opstend.core.store import Store
from opstend.entry import service as entry_service
from opstend.i18n import said, tr, trn
from opstend.network.sources.proxmox_firewall import problem_text
from opstend.onboarding.proxmox import own_token
from opstend.proxmox import on_node as pve_on_node
from opstend.security import advisories, images, proxmox_checks, release, scanner, scanner_trust
from opstend.security.run import scan_host
from opstend.updates import host_security
from opstend.workloads import upstream

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.security")

STATE = "security.scan"  # store meta: what the last scan did
REQUEST = "security.scan.request"  # store meta: a person asked for a scan
EVERY = 6 * 3600.0
KEEP_RESOLVED = timedelta(days=30)
RESOLVABLE = (FindingKind.VULNERABILITY.value, FindingKind.HARDENING.value)
MANUAL_EVERY = 600.0  # seconds between two scans people ask for
RUNNING_AT_MOST = 3 * 3600.0  # a scan that "runs" longer than this died with its node
STALE_AFTER = timedelta(days=7)  # data of a service older than this is said to be old
UNREACHABLE = "vulndata-unreachable"
STALE = "vulndata-stale"


def state(store: Store) -> dict[str, Any]:
    return dict(json.loads(store.meta(STATE) or "{}"))


def running(found: dict[str, Any], now: float | None = None) -> bool:
    started = advisories.moment(found.get("started"))
    if started is None or found.get("finished"):
        return False
    return (now or time.time()) - started.timestamp() < RUNNING_AT_MOST


def wait_before_asking(store: Store, now: float | None = None) -> float:
    """Seconds until a person may ask for the next scan (0: now). A scan OpsTend asked
    for itself (after switching the vulnerability data) does not count."""
    now = now or time.time()
    request = json.loads(store.meta(REQUEST) or "{}")
    asked = advisories.moment(request.get("at"))
    if asked is None or request.get("by") == "system":
        return 0.0
    return max(0.0, MANUAL_EVERY - (now - asked.timestamp()))


def requested(store: Store) -> bool:
    """Whether a person asked for a scan that has not started yet."""
    asked = json.loads(store.meta(REQUEST) or "{}").get("at") or ""
    return bool(asked) and asked > (state(store).get("started") or "")


def shown(store: Store) -> dict[str, Any]:
    """What the pages show about the scan: where its data came from and how old it is."""
    found = i18n.localize(state(store))
    settings = json.loads(store.meta(vulndata.CONFIG) or "{}")
    wait = wait_before_asking(store)
    provider = settings.get("provider") or "none"
    return {
        "provider": "none" if provider == "builtin" else provider,
        "address": settings.get("address", ""),
        # Kept for clients of 1.0: there is nothing to fall back to any more.
        "fallback": False,
        # What the last scan used: service, or none (no data: its vulnerability findings
        # are those known before). builtin and fallback: a scan of an OpsTend that still
        # had the built-in lookup.
        "used": found.get("used"),
        "started": found.get("started"),
        "finished": found.get("finished"),
        "running": running(found) or requested(store),
        "data_updated": found.get("data_updated"),
        "data_age_hours": vulndata.age(found.get("data_updated")),
        # Since when there is no usable data: the service failed, or there is none.
        "unreachable_since": found.get("unreachable_since")
        or (settings.get("since") if provider in ("none", "builtin") else None),
        "problem": found.get("problem", ""),
        "hosts": found.get("hosts", 0),
        "images": found.get("images", 0),
        "release": found.get("release") or {},
        "incomplete": found.get("incomplete", 0),
        "next_request_in": round(wait),
    }


# -- what stays between runs -----------------------------------------------------------


def merge(
    previous: list[dict[str, Any]],
    found: list[Finding],
    now: datetime,
    *,
    scanned: set[str] | None = None,
    unknown: set[tuple[str, str]] | None = None,
    partial: bool = False,
) -> dict[str, dict[str, Any]]:
    """The findings to store after a run.

    `scanned`: the targets this run looked at. `unknown`: (target, kind) pairs whose
    check did not complete. `partial`: only `scanned` was looked at (one host after its
    updates); everything else stays as it is.

    A finding found again keeps its `first_seen`. One that is gone from a target that
    was checked is resolved and kept for 30 days. One whose check did not complete
    stays open. One whose target is no longer managed is dropped.
    """
    unknown = unknown or set()
    fresh = {f.id: f for f in found}
    out: dict[str, dict[str, Any]] = {}
    for old in previous:
        target, kind = str(old.get("target")), str(old.get("kind"))
        if old["id"] in fresh:
            continue
        if partial and (scanned is None or target not in scanned):
            out[old["id"]] = old
        elif old.get("resolved_at"):
            at = advisories.moment(old["resolved_at"])
            if at is not None and now - at < KEEP_RESOLVED:
                out[old["id"]] = old
        elif (target, kind) in unknown:
            out[old["id"]] = old
        elif kind in RESOLVABLE and (scanned is None or target in scanned):
            out[old["id"]] = {**old, "resolved_at": now.isoformat()}
    before = {old["id"]: old for old in previous}
    for f in found:
        known = before.get(f.id)
        if known is not None and not known.get("resolved_at") and known.get("first_seen"):
            f.first_seen = advisories.moment(known["first_seen"]) or f.first_seen
        out[f.id] = f.model_dump(mode="json")
    return out


# -- one pass over the fleet -----------------------------------------------------------


@dataclass
class Pass:
    findings: list[Finding] = field(default_factory=list)
    scanned: set[str] = field(default_factory=set)
    unknown: set[tuple[str, str]] = field(default_factory=set)
    coverage: list[advisories.Coverage] = field(default_factory=list)
    hosts: int = 0
    images: int = 0
    scanner: dict[str, Any] = field(default_factory=dict)  # see scanner_trust.record
    release: dict[str, Any] = field(default_factory=dict)  # see release_coverage


VULNERABILITY = FindingKind.VULNERABILITY.value
HARDENING = FindingKind.HARDENING.value
CONFIGURATION = FindingKind.CONFIGURATION.value


async def collect(
    rt: Runtime, service: advisories.Client | None, only: set[str] | None = None
) -> Pass:
    """Scan the hosts (all, or `only`) and, in a full run, the images of applications.
    `advisories.Unavailable` ends the pass: the service failed. Without a service only
    the hardening of hosts is checked; every vulnerability stays as it was known.
    """
    done = Pass()
    for host in rt.machines.values():
        if only is not None and host.host_id not in only:
            continue
        done.scanned.add(host.host_id)
        done.hosts += 1
        try:
            result = await scan_host(host, service=service)
        except advisories.Unavailable as exc:
            if exc.status != 422:
                raise
            # The service answers, but not for this list: a gap of this host only.
            done.unknown |= {(host.host_id, VULNERABILITY), (host.host_id, HARDENING)}
            done.findings.append(_refused(host.host_id, exc))
            continue
        except Exception as exc:
            done.unknown |= {(host.host_id, VULNERABILITY), (host.host_id, HARDENING)}
            done.findings.append(
                scanner.coverage_gap(
                    host.host_id,
                    tr(
                        "This host could not be scanned: {error}",
                        error=said(exc) or type(exc).__name__,
                    ),
                    part="host",
                    advice=tr("Check that the host is up and that OpsTend's agent runs on it."),
                )
            )
            continue
        done.findings += result.findings
        done.coverage += result.coverage
        if service is None:
            done.unknown.add((host.host_id, VULNERABILITY))
        for gap in result.findings:
            if gap.id.startswith("gap-"):
                kind = (
                    HARDENING
                    if gap.id == scanner.gap_id(host.host_id, "hardening")
                    else VULNERABILITY
                )
                done.unknown.add((host.host_id, kind))
    if only is not None:
        return done
    await proxmox(rt, done)
    await directory_rules(rt, done)
    workloads = rt.store.list("workload")
    done.findings += await threatened(rt.store, advisory_findings(rt.store, workloads), service)
    if service is not None:
        await release_coverage(rt, done, service, workloads)
    else:  # unknown, not clean: what was found about the running versions stays
        for v in release.versions(rt.store.list("node")):
            done.unknown.add((release.target(v), VULNERABILITY))
    targets = {f"workload/{w}" for owners in images.images(workloads).values() for w in owners}
    done.images = len(images.images(workloads))
    # An image is scanned where it runs: that machine has Podman and the image already.
    # The leader's own machine is the last resort.
    hosts = {w["id"]: str(w.get("host_id") or "") for w in workloads}
    where = {
        ref: [
            rt.machines[h].runner
            for h in sorted({hosts.get(o, "") for o in owners} - {""})
            if h in rt.machines
        ]
        for ref, owners in images.images(workloads).items()
    }
    own = next(iter(sorted(rt.integrations.local)), "")
    runner = rt.machines[own].runner if own in rt.machines else None
    # The scanner is checked first (scanner_trust): one that is not an approved, verified
    # release runs nothing, not even the checks that need no vulnerability data; what was
    # known about the images stays, as unknown, never as clean.
    status = (
        await trusted(rt, done)
        if runner is not None or any(where.values())
        else scanner_trust.Status("unverified", reason="no machine can run the scanner")
    )
    if not status.usable:
        done.unknown |= {(t, VULNERABILITY) for t in targets}
        done.unknown |= {(t, CONFIGURATION) for t in targets}
        if status.digest:
            done.findings += [
                scanner.coverage_gap(
                    t,
                    tr(
                        "The scanner is not trusted: {reason}", reason=status.reason or status.state
                    ),
                    part="scanner",
                    advice=tr("See the finding about the scanner; the next scan tries again."),
                )
                for t in sorted(targets)
            ]
        return done
    # Secrets and the configuration of the images need no vulnerability data.
    checked = await images.check_images(runner, workloads, where)
    done.findings += checked.findings
    done.unknown |= checked.unknown
    if service is None or (runner is None and not any(where.values())):
        # Nothing here can run the scanner: what was known about the images stays.
        done.unknown |= {(t, VULNERABILITY) for t in targets}
        return done
    done.scanned |= targets
    try:
        found, coverage = await images.scan_with_service(runner, workloads, service, where)
        done.coverage += coverage
        await observed(rt, done, status, set(hosts.values()) | {own}, service)
    except advisories.Unavailable:
        raise
    except Exception as exc:
        log.warning("the images of applications were not scanned: %s", exc)
        done.unknown |= {(t, VULNERABILITY) for t in targets}
        return done
    done.findings += found
    done.unknown |= {(f.target, VULNERABILITY) for f in found if f.id.startswith("gap-")}
    return done


DIRECTORY = "directory"  # the target of what is found about the Directory itself


async def directory_rules(rt: Runtime, done: Pass) -> None:
    """Who the Directory lets sign in. It is only reported: OpsTend does not change the
    Directory's rules."""
    from opstend import directory

    try:
        everyone = await directory.everyone_may_sign_in(rt)
    except Exception as exc:  # unknown, not clean
        done.unknown.add((DIRECTORY, HARDENING))
        done.findings.append(
            scanner.coverage_gap(
                DIRECTORY,
                tr(
                    "The Directory's sign-in rules could not be read: {error}",
                    error=said(exc) or type(exc).__name__,
                ),
                part="hardening",
                advice=tr("Check the connection to the Directory on its page."),
            )
        )
        return
    if everyone is None:
        return  # no Directory: what was found about one is dropped
    done.scanned.add(DIRECTORY)
    if everyone:
        done.findings.append(scanner.directory_open(DIRECTORY))


async def proxmox(rt: Runtime, done: Pass) -> None:
    """The security of each Proxmox system itself (proxmox_checks). One that does not
    answer keeps what was found before: its nodes and guests are unknown, not clean."""
    for pve in rt.integrations.proxmox:
        # OpsTend keeps its role only where it added the system with its own token in the
        # web app (as `proxmox.on_node.own`); the configuration file's are the person's.
        stored = any(entry[2] is pve for entry in rt.integrations.stored.values())
        own_role = stored and own_token(pve.token_id)
        try:
            facts = await proxmox_checks.gather(pve, own_role=own_role)
        except Exception as exc:
            log.warning("proxmox %s was not checked: %s", pve.cluster, exc)
            prefix = f"pve:{pve.cluster}:"
            known = sorted(
                d["id"]
                for kind in ("host", "guest")
                for d in rt.store.list(kind)
                if str(d.get("id", "")).startswith(prefix)
            )
            nodes = [t for t in known if t.startswith(f"{prefix}node:")]
            done.unknown |= {(t, k) for t in known for k in (HARDENING, CONFIGURATION)}
            done.findings.append(
                scanner.coverage_gap(
                    nodes[0] if nodes else f"pve:{pve.cluster}",
                    tr(
                        "Proxmox cluster {cluster} could not be checked: {problem}.",
                        cluster=pve.cluster,
                        problem=problem_text(exc),
                    ),
                    part="proxmox",
                    advice=tr("Check that Proxmox answers; the next scan tries again."),
                )
            )
            continue
        done.findings += proxmox_checks.findings(facts)
        done.scanned |= proxmox_checks.targets(facts)
        done.unknown |= proxmox_checks.unknown(facts)
        # What OpsTend's role lacks, for every node: self-management proposes the update.
        if (absent := proxmox_checks.lacking(facts)) is not None:
            key = pve_on_node.role_key(pve.cluster)
            value = json.dumps({"missing": absent})
            if rt.store.meta(key) != value:
                await rt.write({"op": "meta", "key": key, "value": value})


async def trusted(rt: Runtime, done: Pass) -> scanner_trust.Status:
    """Whether the scanner of the image scan is an approved release with a valid proof.
    The result, with its findings, goes into `done`."""
    before = state(rt.store).get("scanner") or {}
    status = await asyncio.to_thread(scanner_trust.assess, images.TRIVY, before=before)
    done.findings += scanner_trust.findings_for(status, before.get("nodes"))
    done.scanner = scanner_trust.record(status, before.get("nodes") or {}, before.get("inventory"))
    return status


async def observed(
    rt: Runtime,
    done: Pass,
    status: scanner_trust.Status,
    hosts: set[str],
    service: advisories.Client,
) -> None:
    """Record the scanner identity as the machines that ran it have it, and check what it
    contains, independently of Trivy, with the vulnerability data service."""
    nodes: dict[str, str] = {}
    for host in sorted(hosts):
        if host in rt.machines:
            digest = await scanner_trust.observe(rt.machines[host].runner, images.TRIVY)
            if digest:
                nodes[host] = digest
    done.findings += scanner_trust.mismatches(status, nodes)
    summary = (done.scanner or {}).get("inventory")
    try:
        found, summary = await scanner_trust.check_inventory(status, service)
        done.findings += found
        done.scanned.add(scanner_trust.TARGET)
    except advisories.Unavailable:
        raise
    except Exception as exc:
        log.warning("the contents of the scanner were not checked: %s", exc)
        done.unknown.add((scanner_trust.TARGET, VULNERABILITY))
        done.findings.append(
            scanner.coverage_gap(
                scanner_trust.TARGET,
                tr(
                    "What the scanner contains could not be checked: {error}",
                    error=said(exc) or type(exc).__name__,
                ),
                part="inventory",
            )
        )
    done.scanner = scanner_trust.record(status, nodes, summary)


async def release_coverage(
    rt: Runtime, done: Pass, service: advisories.Client, workloads: list[dict[str, Any]]
) -> None:
    """Coverage of the OpsTend versions the nodes run and of the security services
    (opstend.security.release). What cannot be checked keeps its earlier findings."""
    nodes = rt.store.list("node")
    try:
        have = await release.inventories(rt, nodes)
        found = await release.check(nodes, service, inventories=have)
    except advisories.Unavailable:
        raise
    except Exception as exc:
        log.warning("the running OpsTend versions were not checked: %s", exc)
        done.unknown |= {(release.target(v), VULNERABILITY) for v in release.versions(nodes)}
        return
    done.findings += found.findings
    done.scanned |= found.scanned
    done.unknown |= {(t, VULNERABILITY) for t in found.unknown}
    done.coverage += found.coverage
    done.release = {
        "checked": datetime.now(UTC).isoformat(),
        "versions": [asdict(r) for r in found.rows],
    }


def advisory_findings(store: Store, workloads: list[dict[str, Any]]) -> list[Finding]:
    """Findings from the security advisories of the applications' own software, as read
    when OpsTend last looked for new versions (see workloads.upstream). Where they could
    not be read that time, the findings known before stay."""
    names = {w["id"]: str(w.get("name") or w["id"]) for w in workloads
             if w.get("state") not in ("removed", "draft")}  # fmt: skip
    previous = [d for d in store.list("finding") if str(d.get("id", "")).startswith("adv-")]
    out: list[Finding] = []
    for doc in store.list(upstream.KIND):
        notes = upstream.AppNotes.model_validate(doc)
        if notes.id not in names:
            continue
        out += upstream.findings(notes, names[notes.id])
        if upstream.unknown(notes):
            known = {f.id for f in out}
            out += [
                Finding.model_validate(d)
                for d in previous
                if d.get("target") == f"workload/{notes.id}"
                and not d.get("resolved_at")
                and d["id"] not in known
            ]
    return out


async def threatened(
    store: Store, found: list[Finding], service: advisories.Client | None
) -> list[Finding]:
    """The advisories of applications with KEV and EPSS, which they do not carry: from
    the service, else as known before (no data is not "not exploited")."""
    cves = sorted({f.cve for f in found if f.cve})
    known: dict[str, tuple[bool, float | None]] = {}
    if service is not None and cves:
        try:
            known = await service.threats(cves)
        except advisories.Unavailable as exc:
            if exc.status != 404:
                raise
            log.info("the vulnerability data service has no KEV and EPSS for single CVE ids")
    before = {d["id"]: d for d in store.list("finding") if str(d.get("id", "")).startswith("adv-")}
    for f in found:
        if f.cve in known:
            f.kev, f.epss = known[f.cve]
        elif f.id in before:
            f.kev, f.epss = bool(before[f.id].get("kev")), before[f.id].get("epss")
    return found


def _refused(target: str, exc: advisories.Unavailable) -> Finding:
    return scanner.coverage_gap(
        target,
        tr("The vulnerability data service did not take this list of packages: {reason}",
           reason=exc.reason),
        part="packages",
        advice=tr("Look at the logs of the service; the next scan tries again."),
    )  # fmt: skip


# -- notices about the source ----------------------------------------------------------


def unreachable_notice(
    settings: vulndata.Settings, reason: str, since: datetime, app: str, certificate: bool = False
) -> Finding:
    """The service in use does not answer."""
    detail = tr(
        "{address}: {reason}. The findings shown are those of the last scan that worked; "
        "new flaws are not found until it answers again.",
        address=settings.address,
        reason=reason,
    )
    advice = (
        tr(
            "The application that ran the service is no longer installed. Under "
            "Applications, System services, let OpsTend run it again or connect your own."
        )
        if settings.provider == "managed" and not app
        else tr(
            "The certificate of {name} is no longer the one OpsTend knows, for example "
            "because its data was made anew. Under Applications, System services, "
            "Vulnerability data, read its connection again.",
            name=app,
        )
        if settings.provider == "managed" and certificate
        else tr(
            "OpsTend restarts {name} and moves it when its host is gone, like every "
            "application. Its state and logs are under Applications.",
            name=app,
        )
        if settings.provider == "managed"
        else tr(
            "Check that the service runs and that its address, key and certificate "
            "authority under Applications, System services are still right; Test there "
            "says what fails."
        )
    )
    return Finding(
        id=UNREACHABLE,
        target=vulndata.TARGET,
        kind=FindingKind.CONFIGURATION,
        severity=Severity.HIGH,
        title=tr(
            "Vulnerability data unavailable since {since:%Y-%m-%d %H:%M} UTC",
            since=since,
        ),
        detail=detail,
        recommendation=advice,
    )


def unavailable_notice(since: datetime, reason: str, setting_up: bool) -> Finding:
    """The slot has no service (yet)."""
    return Finding(
        id=UNREACHABLE,
        target=vulndata.TARGET,
        kind=FindingKind.CONFIGURATION,
        severity=Severity.MEDIUM if setting_up else Severity.HIGH,
        title=tr(
            "Vulnerability data unavailable since {since:%Y-%m-%d %H:%M} UTC",
            since=since,
        ),
        detail=tr(
            "{reason} Until there is data, no new flaws are found; the vulnerabilities "
            "found before stay, and hosts are still checked for hardening.",
            reason=reason,
        ),
        recommendation=tr(
            "Under Applications, System services, Vulnerability data: see what is under way, "
            "or let OpsTend run the service, or connect your own."
        ),
    )


def stale_notice(settings: vulndata.Settings, updated: datetime, now: datetime) -> Finding:
    return Finding(
        id=STALE,
        target=vulndata.TARGET,
        kind=FindingKind.CONFIGURATION,
        severity=Severity.MEDIUM,
        title=trn(
            "Vulnerability data is {days} day old",
            "Vulnerability data is {days} days old",
            days=(now - updated).days,
            by="days",
        ),
        detail=tr(
            "The service at {address} last refreshed its data on {when:%Y-%m-%d}. Flaws "
            "published since then are not found.",
            address=settings.address,
            when=updated,
        ),
        recommendation=tr(
            "Check that the service can download its data: its state and logs say why a "
            "refresh fails."
        ),
    )


# -- the run ---------------------------------------------------------------------------


def boot_notices(nodes: list[dict[str, Any]]) -> list[Finding]:
    """Computers whose containers started without the workload firewall."""
    return [
        Finding(
            id=f"boot-rules:{node.get('host_id') or node['id']}",
            target=str(node.get("host_id") or node["id"]),
            kind=FindingKind.CONFIGURATION,
            severity=Severity.HIGH,
            title=tr(
                "{name} started its containers without the workload firewall",
                name=str(node.get("name") or node["id"]),
            ),
            detail=tr(
                "At the last start the rules could not be loaded before the containers, so "
                "ports of applications may have been open for a while. The computer's journal "
                "says why (journalctl -u podman-restart)."
            ),
        )
        for node in nodes
        if (node.get("address_note") or {}).get("boot_rules")
    ]


def exposure(rt: Runtime) -> scanner.Exposure:
    """What the internet reaches. Facts, not labels: the public entries that are live
    now and open to addresses outside private networks, the application behind each,
    and the host the entry runs on. With a reverse proxy of your own OpsTend does not
    know which machine that is, so no host is named for it.
    """
    adapters = dict(rt.adapters())
    entry_apps = entry_service.entries(rt.store, adapters)
    provider = entry_service.provider(rt.store, adapters)
    # Without an entry and without a proxy of your own, nothing serves a name: public
    # entries that are still stored (their entry was removed) reach nobody.
    served = provider != "none"
    live = [
        p
        for p in rt.fleet().publications()
        if served and p.state == "live" and images.open_to_the_internet(p.access)
    ]
    public = {f"service/{p.service_id}" for p in live}
    if provider != "external":
        public |= {p.proxy_host for p in live if p.proxy_host}
    public |= {e.host_id for e in entry_apps if e.host_id}
    public |= images.reached_from_the_internet(
        rt.store.list("workload"),
        rt.store.list("node"),
        rt.store.list("publication") if served else [],
        {e.id for e in entry_apps},
    )
    return scanner.Exposure(public, set())


async def _save(rt: Runtime, doc: dict[str, Any]) -> None:
    await rt.write({"op": "meta", "key": STATE, "value": json.dumps(doc, sort_keys=True)})


async def run(rt: Runtime, only: set[str] | None = None) -> dict[str, Any]:
    """Scan the fleet, or only the hosts in `only`, and store the result."""
    now = datetime.now(UTC)
    before = state(rt.store)
    led, term = rt.raft.role == Role.LEADER, rt.raft.term
    hosts = {h["id"] for h in rt.store.list("host")}
    settings = vulndata.load(rt)
    if rt.demo:
        return await _demo(rt, settings, before, now)
    if only is None:
        await _save(rt, {**before, "started": now.isoformat(), "finished": None})
    service = vulndata.client(rt, settings)
    # A text in every language (`tr`), not a plain string: the pages show it to each
    # reader in their own.
    used, reason, certificate = "none", "", False
    notices: list[Finding] = []
    done: Pass | None = None
    if service is not None:
        try:
            done = await collect(rt, service, only)
            used = "service"
        except advisories.Unavailable as exc:
            reason, certificate = exc.reason, exc.certificate
            log.warning("vulnerability data service at %s: %s", settings.address, exc)
    if done is None:
        # No data: the hardening of hosts is still checked; vulnerabilities stay.
        done = await collect(rt, None, only)

    since: datetime | None = None
    if reason:
        since = advisories.moment(before.get("unreachable_since")) or now
        doc = rt.store.get("workload", settings.workload) or {}
        app = "" if doc.get("state") in (None, "removed") else str(doc.get("name", doc["id"]))
        notices.append(unreachable_notice(settings, reason, since, app, certificate))
    elif service is None:
        missing = vulndata.gap(rt) or {}
        since = advisories.moment(missing.get("since")) or now
        reason = missing.get("reason") or ""
        notices.append(unavailable_notice(since, reason, vulndata.pending_job(rt) is not None))
    updated = min((c.updated for c in done.coverage if c.updated), default=None)
    if used == "service" and updated is not None and now - updated > STALE_AFTER:
        notices.append(stale_notice(settings, updated, now))
    me = rt.config.node.id  # the leader sends no heartbeat to itself
    notices += boot_notices(
        [
            {**n, "address_note": rt.own_address_note} if n["id"] == me else n
            for n in rt.store.list("node")
        ]
    )

    notices += entry_service.closed_names(rt.store, dict(rt.adapters()))
    notices += directory_backup.notices(rt)

    if done.release:
        names = {str(n.get("host_id") or n["id"]): str(n.get("name") or n["id"])
                 for n in rt.store.list("node")}  # fmt: skip
        names = {h["id"]: str(h.get("name") or h["id"]) for h in rt.store.list("host")} | names
        gaps = {f.target for f in done.findings if f.id.startswith("gap-")}
        done.release["services"] = release.services(
            rt.store.list("workload"), dict(rt.adapters()), names, gaps
        )
    if led and (rt.raft.role != Role.LEADER or rt.raft.term != term):
        # The lead moved while this ran: the new leader scans again. Nothing of this pass
        # is stored, and it stays unfinished.
        log.warning("the lead moved during a security scan; its result is not kept")
        return before
    # A machine removed while this ran took its findings along: they do not come back.
    removed = hosts - {h["id"] for h in rt.store.list("host")}
    done.scanned -= removed
    done.findings = [f for f in done.findings if f.target not in removed]
    previous = rt.store.list("finding")
    ranked = scanner.prioritize(done.findings, exposure(rt))
    if only is not None:
        docs = merge(
            previous, ranked, now, scanned=done.scanned, unknown=done.unknown, partial=True
        )
    else:
        network = [i.finding() for i in rt.fleet().insights]
        docs = merge(
            previous, [*ranked, *network, *notices], now, scanned=done.scanned, unknown=done.unknown
        )
    await rt.write({"op": "replace", "kind": "finding", "docs": docs})
    checked = _checked(rt, done, now)
    if only is not None:
        await _save(rt, {**state(rt.store), host_security.CHECKED: checked})
        return before
    problem = (
        tr("The service at {address} cannot be used: {reason}.", address=settings.address,
           reason=reason)
        if used != "service" and service is not None
        else reason
    )  # fmt: skip
    doc = {
        "provider": settings.provider,
        "used": used,
        "started": now.isoformat(),
        "finished": datetime.now(UTC).isoformat(),
        "data_updated": updated.isoformat() if updated else None,
        "unreachable_since": since.isoformat() if since else None,
        "problem": problem,
        "i18n": i18n.capture({"problem": problem}),
        "hosts": done.hosts,
        "images": done.images,
        "scanner": done.scanner or state(rt.store).get("scanner") or {},
        "release": done.release or state(rt.store).get("release") or {},
        "incomplete": len({t for t, _ in done.unknown}) if used == "service" else 0,
        host_security.CHECKED: checked,
    }
    await _save(rt, doc)
    return doc


def _checked(rt: Runtime, done: Pass | None, now: datetime) -> dict[str, Any]:
    """When the packages of each machine were last compared with the vulnerability
    data, and whether that completed: what tells security updates apart where the
    package manager does not (updates.host_security)."""
    checked = dict(state(rt.store).get(host_security.CHECKED) or {})
    for host_id in done.scanned if done else ():
        if host_id in rt.machines:
            complete = (host_id, VULNERABILITY) not in done.unknown if done else False
            checked[host_id] = {"at": now.isoformat(), "complete": complete}
    return {h: v for h, v in checked.items() if h in rt.machines}


async def _demo(
    rt: Runtime, settings: vulndata.Settings, before: dict[str, Any], now: datetime
) -> dict[str, Any]:
    """The demo scans nothing: its findings are example data. It shows what a run
    looks like.
    """
    await _save(rt, {**before, "started": now.isoformat(), "finished": None})
    await asyncio.sleep(rt.demo_delay * 3)
    service = settings.provider != "none"
    missing = None if service else vulndata.gap(rt)
    doc = {
        "provider": settings.provider,
        "used": "service" if service else "none",
        "started": now.isoformat(),
        "finished": datetime.now(UTC).isoformat(),
        "data_updated": (now - timedelta(hours=4)).isoformat() if service else None,
        "unreachable_since": missing["since"] if missing else None,
        "problem": missing["reason"] if missing else "",
        "i18n": i18n.capture({"problem": missing["reason"] if missing else ""}),
        "hosts": sum(1 for h in rt.store.list("host") if h.get("platform") == "linux"),
        "images": len(images.images(rt.store.list("workload"))),
        "incomplete": 0,
    }
    await _save(rt, doc)
    return doc
