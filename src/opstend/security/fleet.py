"""The security scan of the whole fleet: where the data comes from, what happens when
the source fails, and what stays between runs.

Runs on the leader every six hours, when a person asks for it (at most every ten
minutes), and for one host after its updates were installed.

* **Source.** With the built-in provider OpsTend asks osv.dev, the KEV catalog and EPSS
  itself; with a vulnerability data service (opstend.vulndata) it asks only the service.
  When the service fails, the scan says so with one finding and one incident, keeps
  what it knew, and - unless turned off - asks the public services meanwhile.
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
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx

from opstend import i18n, vulndata
from opstend.core.models import Finding, FindingKind, Severity
from opstend.core.store import Store
from opstend.entry import service as entry_service
from opstend.i18n import tr, trn
from opstend.security import advisories, images, scanner
from opstend.security.cache import Cache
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

# Set by tests: the public services (osv.dev, cisa.gov, first.org) are then asked here.
transport: httpx.AsyncBaseTransport | None = None


def state(store: Store) -> dict[str, Any]:
    return dict(json.loads(store.meta(STATE) or "{}"))


def running(found: dict[str, Any], now: float | None = None) -> bool:
    started = advisories.moment(found.get("started"))
    if started is None or found.get("finished"):
        return False
    return (now or time.time()) - started.timestamp() < RUNNING_AT_MOST


def wait_before_asking(store: Store, now: float | None = None) -> float:
    """Seconds until a person may ask for the next scan (0: now)."""
    now = now or time.time()
    asked = advisories.moment(json.loads(store.meta(REQUEST) or "{}").get("at"))
    if asked is None:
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
    return {
        "provider": settings.get("provider", "builtin"),
        "address": settings.get("address", ""),
        "fallback": settings.get("fallback", True),
        # What the last scan really used: builtin, service, fallback, or none.
        "used": found.get("used"),
        "started": found.get("started"),
        "finished": found.get("finished"),
        "running": running(found) or requested(store),
        "data_updated": found.get("data_updated"),
        "data_age_hours": vulndata.age(found.get("data_updated")),
        "unreachable_since": found.get("unreachable_since"),
        "problem": found.get("problem", ""),
        "hosts": found.get("hosts", 0),
        "images": found.get("images", 0),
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


VULNERABILITY = FindingKind.VULNERABILITY.value
HARDENING = FindingKind.HARDENING.value


async def collect(
    rt: Runtime,
    client: httpx.AsyncClient,
    service: advisories.Client | None,
    cache: Cache,
    only: set[str] | None = None,
) -> Pass:
    """Scan the hosts (all, or `only`) and, in a full run, the images of applications.
    With `service`, `advisories.Unavailable` ends the pass: the service failed.
    """
    done = Pass()
    for host in rt.machines.values():
        if only is not None and host.host_id not in only:
            continue
        done.scanned.add(host.host_id)
        done.hosts += 1
        try:
            result = await scan_host(host, client, service=service, cache=cache)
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
                        error=str(exc) or type(exc).__name__,
                    ),
                    part="host",
                    advice=tr("Check that the host is up and that OpsTend's agent runs on it."),
                )
            )
            continue
        done.findings += result.findings
        done.coverage += result.coverage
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
    workloads = rt.store.list("workload")
    done.findings += advisory_findings(rt.store, workloads)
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
    if runner is None and not any(where.values()):
        # Nothing here can run the scanner: what was known about the images stays.
        done.unknown |= {(t, VULNERABILITY) for t in targets}
        return done
    done.scanned |= targets
    try:
        if service is not None:
            found, coverage = await images.scan_with_service(runner, workloads, service, where)
            done.coverage += coverage
        else:
            found = await images.scan(runner, workloads, where)
    except advisories.Unavailable:
        raise
    except Exception as exc:
        log.warning("the images of applications were not scanned: %s", exc)
        done.unknown |= {(t, VULNERABILITY) for t in targets}
        return done
    done.findings += found
    done.unknown |= {(f.target, VULNERABILITY) for f in found if f.id.startswith("gap-")}
    return done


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
    settings: vulndata.Settings,
    reason: str,
    since: datetime,
    fallback: bool,
    app: str,
    certificate: bool = False,
) -> Finding:
    detail = (
        tr(
            "{address}: {reason}. Until it answers again, OpsTend asks osv.dev, the KEV "
            "catalog and EPSS directly (the built-in lookup).",
            address=settings.address,
            reason=reason,
        )
        if fallback
        else tr(
            "{address}: {reason}. The findings shown are those of the last scan that "
            "worked; new flaws are not found until it answers again.",
            address=settings.address,
            reason=reason,
        )
    )
    advice = (
        tr(
            "The application that ran the service is no longer installed. Under "
            "Applications, System services, go back to the built-in lookup or connect "
            "another service."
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
            "Open the application {name} under Applications and look at its state and logs; "
            "restart it if it stopped. Under System services you can go back to the "
            "built-in lookup.",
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
        severity=Severity.MEDIUM if fallback else Severity.HIGH,
        title=tr(
            "Vulnerability data service not reachable since {since:%Y-%m-%d %H:%M} UTC",
            since=since,
        ),
        detail=detail,
        recommendation=advice,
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


def feed_notice(name: str, error: str) -> Finding:
    return scanner.coverage_gap(
        vulndata.TARGET,
        tr(
            "{feed} could not be downloaded ({error}): findings are ranked without it.",
            feed=name,
            error=error,
        ),
        part=f"feed:{name}",
        advice=tr(
            "Let the leading node reach www.cisa.gov and api.first.org, or connect a "
            "vulnerability data service under Applications, System services."
        ),
    )


# -- the run ---------------------------------------------------------------------------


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


def cache_of(rt: Runtime) -> Cache:
    return Cache(None if rt.demo else rt.data_dir / "cache" / "vulnerabilities.db")


async def _save(rt: Runtime, doc: dict[str, Any]) -> None:
    await rt.write({"op": "meta", "key": STATE, "value": json.dumps(doc, sort_keys=True)})


async def run(rt: Runtime, only: set[str] | None = None) -> dict[str, Any]:
    """Scan the fleet, or only the hosts in `only`, and store the result."""
    now = datetime.now(UTC)
    before = state(rt.store)
    settings = vulndata.load(rt)
    if rt.demo:
        return await _demo(rt, settings, before, now)
    if only is None:
        await _save(rt, {**before, "started": now.isoformat(), "finished": None})
    service = vulndata.client(rt, settings)
    cache = cache_of(rt)
    done: Pass | None = None
    used, reason, certificate = "builtin", None, False
    notices: list[Finding] = []
    kev: set[str] = set()
    epss: dict[str, float] = {}
    try:
        async with httpx.AsyncClient(
            timeout=60, headers={"user-agent": scanner.AGENT}, transport=transport
        ) as client:
            if service is not None:
                try:
                    done = await collect(rt, client, service, cache, only)
                    used = "service"
                except advisories.Unavailable as exc:
                    reason = exc.reason
                    certificate = exc.certificate
                    log.warning("vulnerability data service at %s: %s", settings.address, exc)
                    used = "fallback" if settings.fallback else "none"
            if done is None and used != "none":
                done = await collect(rt, client, None, cache, only)
            if done is not None and used != "service":
                feeds = scanner.ThreatFeeds(client, cache)
                try:
                    await feeds.refresh_kev()
                except (httpx.HTTPError, ValueError) as exc:
                    log.warning("CISA KEV not reachable: %s", exc)
                    notices.append(feed_notice("CISA KEV", str(exc) or type(exc).__name__))
                try:
                    epss = await feeds.epss(f.cve for f in done.findings if f.cve)
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    notices.append(feed_notice("EPSS", str(exc) or type(exc).__name__))
                kev = feeds.kev
        cache.save()
    finally:
        cache.close()

    since = advisories.moment(before.get("unreachable_since")) if reason else None
    if reason:
        since = since or now
        doc = rt.store.get("workload", settings.workload) or {}
        app = "" if doc.get("state") in (None, "removed") else str(doc.get("name", doc["id"]))
        notices.append(
            unreachable_notice(settings, reason, since, used == "fallback", app, certificate)
        )
    updated = min((c.updated for c in done.coverage if c.updated), default=None) if done else None
    if used == "service" and updated is not None and now - updated > STALE_AFTER:
        notices.append(stale_notice(settings, updated, now))

    previous = rt.store.list("finding")
    if done is None:
        # Nothing new is known: every finding stays, and the notice says why.
        docs = {d["id"]: d for d in previous if d["id"] not in (UNREACHABLE, STALE)}
        docs.update(merge([d for d in previous if d["id"] == UNREACHABLE], notices, now))
    elif only is not None:
        ranked = scanner.prioritize(done.findings, kev, epss, exposure(rt))
        docs = merge(
            previous, ranked, now, scanned=done.scanned, unknown=done.unknown, partial=True
        )
    else:
        ranked = scanner.prioritize(done.findings, kev, epss, exposure(rt))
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
        tr(
            "The service at {address} cannot be used: {reason}.",
            address=settings.address,
            reason=reason,
        )
        if reason
        else ""
    )
    doc = {
        "provider": settings.provider,
        "used": used,
        "started": now.isoformat(),
        "finished": datetime.now(UTC).isoformat(),
        "data_updated": updated.isoformat() if updated else None,
        "unreachable_since": since.isoformat() if since else None,
        "problem": str(problem),
        "i18n": i18n.capture({"problem": problem}),
        "hosts": done.hosts if done else before.get("hosts", 0),
        "images": done.images if done else before.get("images", 0),
        "incomplete": len({t for t, _ in done.unknown}) if done else before.get("incomplete", 0),
        "cache": {"hits": cache.hits, "misses": cache.misses},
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
    service = settings.provider != "builtin"
    doc = {
        "provider": settings.provider,
        "used": "service" if service else "builtin",
        "started": now.isoformat(),
        "finished": datetime.now(UTC).isoformat(),
        "data_updated": (now - timedelta(hours=4)).isoformat() if service else None,
        "unreachable_since": None,
        "problem": "",
        "hosts": sum(1 for h in rt.store.list("host") if h.get("platform") == "linux"),
        "images": len(images.images(rt.store.list("workload"))),
        "incomplete": 0,
    }
    await _save(rt, doc)
    return doc
