"""When a host is gone: start its applications elsewhere from their backups.

An application is offered for recovery when its host has been away for a while and a
complete backup is kept on a healthy node. Recovering loses what changed since that
backup, so by default a person decides. The old host, should it come back, stops its
copy (see `fence`).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from opstend import i18n
from opstend.core.jobs import Step
from opstend.core.models import Host, Node, NodeState, Platform, Trust, trust_of
from opstend.core.policy import Category
from opstend.deploy.needs import DeviceRequest
from opstend.i18n import tr
from opstend.selfmanage.proposal import Proposal
from opstend.workloads import requirements, uses
from opstend.workloads.backups import Backup, data_volumes
from opstend.workloads.models import (
    Environment,
    RecoveryPolicy,
    Workload,
    WorkloadState,
)
from opstend.workloads.plan import Candidate, candidates, reservations

# A reboot or a short network problem must not start a second copy.
AWAY = timedelta(minutes=10)


def host_gone(host_id: str, nodes: list[Node], hosts: list[Host], now: datetime) -> bool:
    """The host was removed from the fleet, or its node has been silent for long enough.

    A host without a node of its own (managed over SSH) is never taken to be gone just
    because no node speaks for it.
    """
    here = [n for n in nodes if n.host_id == host_id]
    if not here:
        # An empty inventory says nothing about any host.
        return bool(hosts) and all(h.id != host_id for h in hosts)
    return all(n.state == NodeState.DOWN and now - n.last_seen > AWAY for n in here)


def cannot_stop_itself(host_id: str, nodes: list[Node]) -> str:
    """Why the old host would not stop its copy by itself when it returns, if so."""
    here = [n for n in nodes if n.host_id == host_id]
    if not here:
        return tr(
            "It was removed from the fleet and cannot stop its copy. Make sure it is switched off or wiped"
        )
    if any("fence" not in n.features for n in here):
        return tr("Its OpsTend is too old to stop its copy by itself. Make sure it is switched off")
    return ""


def usable_backups(w: Workload, records: list[Backup], nodes: list[Node]) -> list[Backup]:
    """Complete backups that can be read now, newest first. One that failed its restore
    test is not offered.
    """
    healthy = {n.id for n in nodes if n.state == NodeState.HEALTHY}
    return sorted(
        (
            b
            for b in records
            if b.workload_id == w.id
            and b.good
            and b.node_id in healthy
            and not (b.restore_test and not b.restore_test.ok)
        ),
        key=lambda b: b.created_at,
        reverse=True,
    )


def judged(
    w: Workload,
    hosts: list[Host],
    nodes: list[Node],
    workloads: list[Workload],
    architectures: list[str] | None = None,
) -> list[Candidate]:
    """Every other Linux host, whether it could take the application now and, if not, why:
    what placement says (`candidates`) and what only the node on it tells."""
    if architectures is None:
        architectures = (w.definition or {}).get("architectures")
    by_host = {n.host_id: n for n in nodes}
    others = [x for x in workloads if x.id != w.id]
    ranked = candidates(
        w,
        [h for h in hosts if h.id != w.host_id and h.platform == Platform.LINUX],
        [],
        reservations(others),
        architectures,
        others,
    )
    for c in ranked:
        node = by_host.get(c.host_id)
        if node is None:
            why = tr("OpsTend does not run on this host")
        elif node.state != NodeState.HEALTHY:
            why = tr("the host is not healthy")
        elif trust_of(node.labels) != Trust.MEMBER:
            why = tr("a managed host does not take over applications")
        elif w.wiring and uses.FEATURE not in node.features:
            # An older OpsTend would start it without what it was given for its services.
            why = tr("OpsTend there is too old to connect it to the services it uses")
        else:
            continue
        c.fits = False
        c.checks.insert(0, {"part": "", "kind": "node", "outcome": "unmet", "text": why})
        c.reasons.insert(0, why)
    return ranked


def places(
    w: Workload,
    hosts: list[Host],
    nodes: list[Node],
    workloads: list[Workload],
    architectures: list[str] | None = None,
) -> list[str]:
    """Hosts that could run it now, best first: healthy, fully trusted, with room; hosts
    at home before hosts elsewhere.
    """
    elsewhere = {n.host_id for n in nodes if n.labels.get("external") == "yes"}
    ranked = judged(w, hosts, nodes, workloads, architectures)
    # A stable sort: within each place the ranking by fit stays.
    return sorted((c.host_id for c in ranked if c.fits), key=lambda host: host in elsewhere)


def short(c: Candidate) -> Any:
    """Why a host does not take it, for an incident: what is not yet promised, in whole numbers,
    so that the text does not change with every look at the host."""
    texts = []
    for check in c.checks:
        if check["outcome"] not in requirements.BLOCKING:
            continue
        if check["kind"] == "memory":
            texts.append(
                tr(
                    "only {free} GB of memory not yet promised to applications",
                    free=max(c.free_memory_mb, 0) // 1024,
                )
            )
        elif check["kind"] == "cpu":
            texts.append(
                tr("only {free} CPU not yet promised to applications", free=int(max(c.free_cpu, 0)))
            )
        else:
            texts.append(check["text"])
    return i18n.joined(texts)


def _device(d: DeviceRequest) -> Any:
    if str(d.kind) != "gpu":
        return tr("a {kind} device", kind=str(d.kind))
    makers: Any = ""
    for maker in d.vendor:
        name = requirements.VENDOR_NAMES[maker]
        makers = tr("{first} or {second}", first=makers, second=name) if makers else name
    api = requirements.API_NAMES.get(d.api or "")
    if makers and api:
        return tr("a GPU ({vendors}, with {api})", vendors=makers, api=api)
    if makers:
        return tr("a GPU ({vendors})", vendors=makers)
    return tr("a GPU with {api}", api=api) if api else tr("a GPU")


def wants(w: Workload) -> Any:
    """What the application needs of a host, in a few words each."""
    memory = w.resources.memory_mb
    out: list[Any] = [
        tr("{gb} GB of memory", gb=math.ceil(memory / 1024))
        if memory >= 1024
        else tr("{mb} MB of memory", mb=memory)
    ]
    out += [_device(d) for d in w.devices if not d.optional]
    parts = [p.requires for p in w.needs.parts] if w.needs else []
    if arch := sorted({a for r in parts for a in r.arch}):
        out.append(tr("{arch} hardware", arch=", ".join(arch)))
    if features := sorted({f for r in parts for f in r.cpu_features}):
        out.append(tr("a processor with {features}", features=", ".join(features)))
    out += [
        tr("Podman {version} or newer", version=r.os.podman_min)
        for r in parts
        if r.os and r.os.podman_min
    ]
    out += [
        tr("a kernel {version} or newer", version=r.os.kernel_min)
        for r in parts
        if r.os and r.os.kernel_min
    ]
    if storage := sum(r.storage_gb for r in parts):
        out.append(tr("{gb} GB free for containers", gb=storage))
    if names := sorted({n for r in parts if r.reach for n in r.reach.internet or []}):
        out.append(tr("a way to {names}", names=", ".join(names)))
    out += [
        tr("a node labelled {label}", label=f"{k}={v}") for r in parts for k, v in r.labels.items()
    ]
    return i18n.joined(out)


def nothing_qualifies(
    w: Workload,
    name: str,
    ranked: list[Candidate],
    nodes: list[Node],
    hosts: list[Host],
    apps: list[Workload],
) -> Any:
    """The explanation a person gets when no other host can take the application. Without
    a final period: the reconciler adds what happens now (`reconciler.both`)."""
    here = next((n for n in nodes if n.host_id == w.host_id), None)
    host = next((h.name for h in hosts if h.id == w.host_id), None) or (
        here.name if here else (w.host_id or "").rpartition(":")[2]
    )
    needs = wants(w)
    others = i18n.joined(
        [tr("{host}: {reasons}", host=c.name, reasons=short(c) or "–") for c in ranked], "; "
    )
    if here is None and not ranked:
        said = tr(
            "{host} is no longer part of the fleet. {name} needs {needs}. There is no other "
            "host in the fleet",
            host=host,
            name=name,
            needs=needs,
        )
    elif here is None:
        said = tr(
            "{host} is no longer part of the fleet. {name} needs {needs}. No other host "
            "qualifies: {hosts}",
            host=host,
            name=name,
            needs=needs,
            hosts=others,
        )
    elif not ranked:
        said = tr(
            "{host} has not answered for 10 minutes. {name} needs {needs}. There is no other "
            "host in the fleet. It starts again by itself when {host} is back",
            host=host,
            name=name,
            needs=needs,
        )
    else:
        said = tr(
            "{host} has not answered for 10 minutes. {name} needs {needs}. No other host "
            "qualifies: {hosts}. It starts again by itself when {host} is back",
            host=host,
            name=name,
            needs=needs,
            hosts=others,
        )
    if using := sorted(x.name for x in apps if any(w.id == given.provider for given in x.wiring)):
        apps_said = ", ".join(using)
        then = (
            tr("Meanwhile {apps} does without it", apps=apps_said)
            if len(using) == 1
            else tr("Meanwhile {apps} do without it", apps=apps_said)
        )
        said = tr("{what}. {then}", what=said, then=then)
    if without := _no_local_models(w, apps):
        said = tr("{what}. {then}", what=said, then=without)
    return said


def _no_local_models(w: Workload, apps: list[Workload]) -> Any:
    """For an AI engine that was the last one of a gateway: whether anything stands in."""
    gateways = {
        x.id for x in apps if any(g.slot == "ai-engine" and g.provider == w.id for g in x.wiring)
    }
    others = {
        g.provider
        for x in apps
        if x.id in gateways
        for g in x.wiring
        if g.slot == "ai-engine" and g.provider != w.id
    }
    if not gateways or any(x.id in others and x.state == WorkloadState.RUNNING for x in apps):
        return ""
    if any(e.gateway in gateways for x in apps for e in x.emergency):
        return tr(
            "Applications you allowed the emergency path get answers for what they mark as "
            "shareable; the others get errors"
        )
    return tr(
        "The emergency path is off: applications that need AI get errors until {name} runs "
        "again. You can allow it for chosen applications",
        name=w.name,
    )


def download(w: Workload) -> Any:
    """What a start elsewhere has to fetch first that no backup holds, if much."""
    size = ((w.definition or {}).get("first_start") or {}).get("download_gb")
    left_out = sorted({v.name for s in w.services for v in s.volumes if not v.backup})
    if not size or not left_out:
        return ""
    return tr(
        "It must download {gb} GB first; the volume {volume} is not in the backup",
        gb=size,
        volume=", ".join(left_out),
    )


def _why(newest: Backup | None, warning: str) -> str:
    what = (
        tr("Its host is gone. It keeps no data, so nothing is lost")
        if newest is None
        else tr(
            "Its host is gone. The newest backup is from {when:%Y-%m-%d %H:%M}; what changed after that is missing",
            when=newest.created_at,
        )
    )
    return tr("{what}. {then}", what=what, then=warning) if warning else what


def propose(
    workloads: list[dict[str, Any]],
    records: list[dict[str, Any]],
    nodes: list[Node],
    hosts: list[Host],
    now: datetime,
    name: Callable[[str], str],
    held: frozenset[str] = frozenset(),  # a cut-off change of the runtime (`comeback.held`)
) -> list[Proposal]:
    out: list[Proposal] = []
    apps = [Workload.model_validate(d) for d in workloads]
    backups = [Backup.model_validate(d) for d in records]
    for w in apps:
        if (
            w.environment != Environment.PRODUCTION
            or w.recovery == RecoveryPolicy.OFF
            or w.state not in (WorkloadState.RUNNING, WorkloadState.FAILED)
            or not w.host_id
            or not host_gone(w.host_id, nodes, hosts, now)
        ):
            continue
        if w.id in held:
            out.append(
                Proposal(
                    Category.RESCHEDULE,
                    f"workload/{w.id}",
                    tr("{name} is down with its host", name=name(w.id)),
                    tr(
                        "A change of its runtime was cut off, so it is not started on another "
                        "host: a second copy of it may exist. Bring its host back."
                    ),
                    [],
                    urgent=True,
                    key=f"recover:{w.id}",
                )
            )
            continue
        stateless = not data_volumes(w)
        found = [] if stateless else usable_backups(w, backups, nodes)
        # Where it did not work before is left out; a person may still choose it.
        ranked = judged(w, hosts, nodes, apps)
        targets = [h for h in places(w, hosts, nodes, apps) if h not in w.recovery_failed]
        key = f"recover:{w.id}"
        if not targets or not (found or stateless):
            why = (
                tr("There is no usable backup on a healthy node")
                if targets
                else tr(
                    "Starting it elsewhere did not work: {reason}",
                    reason=list(w.recovery_failed.values())[-1],
                )
                if w.recovery_failed
                else nothing_qualifies(w, name(w.id), ranked, nodes, hosts, apps)
            )
            out.append(
                Proposal(
                    Category.RESCHEDULE,
                    f"workload/{w.id}",
                    tr("{name} is down with its host", name=name(w.id)),
                    why,
                    [],
                    urgent=True,
                    key=key,
                )
            )
            continue
        newest = found[0] if found else None
        warning = cannot_stop_itself(w.host_id, nodes)
        why = _why(newest, warning)
        if then := download(w):
            why = tr("{what}. {then}", what=why, then=then)
        out.append(
            Proposal(
                Category.RESCHEDULE,
                f"workload/{w.id}",
                tr("Start {name} on another host", name=name(w.id))
                if newest is None
                else tr("Start {name} on another host from its backup", name=name(w.id)),
                why,
                [
                    Step(
                        action="workload.recover",
                        params={
                            "workload": w.id,
                            "backup": newest.id if newest else "",
                            "host": targets[0],
                        },
                    )
                ],
                urgent=True,
                # One open offer per application, whichever host ranks first right now;
                # each host gets its own retries.
                key=key,
                budget=f"{key}:{targets[0]}",
                # Never by itself when the old copy might keep running.
                ask=w.recovery == RecoveryPolicy.ASK or bool(warning),
            )
        )
    return out
