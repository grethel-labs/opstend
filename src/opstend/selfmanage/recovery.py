"""When a host is gone: start its applications elsewhere from their backups.

An application is offered for recovery when its host has been away for a while and a
complete backup is kept on a healthy node. Recovering loses what changed since that
backup, so by default a person decides. The old host, should it come back, stops its
copy (see `fence`).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from opstend.core.jobs import Step
from opstend.core.models import Host, Node, NodeState, Platform, Trust, trust_of
from opstend.core.policy import Category
from opstend.i18n import tr
from opstend.selfmanage.proposal import Proposal
from opstend.workloads import uses
from opstend.workloads.backups import Backup, data_volumes
from opstend.workloads.models import (
    Environment,
    RecoveryPolicy,
    Workload,
    WorkloadState,
)
from opstend.workloads.plan import candidates, reservations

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
            and b.state == "complete"
            and b.node_id in healthy
            and not (b.restore_test and not b.restore_test.ok)
        ),
        key=lambda b: b.created_at,
        reverse=True,
    )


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
    trusted = [
        n for n in nodes if n.state == NodeState.HEALTHY and trust_of(n.labels) == Trust.MEMBER
    ]
    healthy = {n.host_id for n in trusted}
    elsewhere = {n.host_id for n in trusted if n.labels.get("external") == "yes"}
    usable = [
        h for h in hosts if h.id in healthy and h.id != w.host_id and h.platform == Platform.LINUX
    ]
    others = [x for x in workloads if x.id != w.id]
    if w.wiring:
        # An older OpsTend would start it without what it was given for its services.
        old = {n.host_id for n in nodes if uses.FEATURE not in n.features}
        usable = [h for h in usable if h.id not in old]
    ranked = candidates(w, usable, [], reservations(others), architectures, others)
    # A stable sort: within each place the ranking by fit stays.
    return sorted((c.host_id for c in ranked if c.fits), key=lambda host: host in elsewhere)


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
        stateless = not data_volumes(w)
        found = [] if stateless else usable_backups(w, backups, nodes)
        # Where it did not work before is left out; a person may still choose it.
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
                else tr("No other host has room for it")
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
        out.append(
            Proposal(
                Category.RESCHEDULE,
                f"workload/{w.id}",
                tr("Start {name} on another host", name=name(w.id))
                if newest is None
                else tr("Start {name} on another host from its backup", name=name(w.id)),
                _why(newest, warning),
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
