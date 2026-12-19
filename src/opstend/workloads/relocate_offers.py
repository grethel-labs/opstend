"""Offers to move applications into guests of their own (issue #306, phase P5).

On a Proxmox host OpsTend proposes, never does by itself, to move each application that
runs with Podman on the host into a container of its own (or a VM, where the person
chose that for it). One proposal per application, applications without data first. A
proposal a person declines is remembered and not made again, until they ask for it.
"""

from __future__ import annotations

from typing import Any

from opstend.core.models import Model
from opstend.i18n import tr
from opstend.workloads import relocate
from opstend.workloads.models import Workload

KIND = "relocation_offer"  # store: one record per application a person answered
DEFAULT_RUNTIME = "proxmox-lxc"
ELIGIBLE_STATES = ("running", "stopped")


class Answer(Model):
    """What a person said to the proposal for one application."""

    workload: str
    declined: bool = True
    at: str = ""
    to_runtime: str = DEFAULT_RUNTIME


def runtime_of(w: Workload) -> str:
    return relocate.runtime_of(w)


def offers(
    workloads: list[Workload],
    hosts: dict[str, dict[str, Any]],
    answers: dict[str, dict[str, Any]],
    offered_on: dict[str, dict[str, str]],
) -> list[dict[str, Any]]:
    """The proposals now, in the order to take them.

    `hosts` maps a host id to its document (a Proxmox host has `platform` "proxmox" or
    facts that say so); `answers` holds the stored `Answer`s by application; `offered_on`
    gives for a host the reason each runtime is not offered ("" when it is), as
    `backends.offered` does. Only applications that run with Podman on a Proxmox host
    whose container runtime is offered are proposed, and only those not declined.
    """
    candidates: list[tuple[str, Workload]] = []
    for w in workloads:
        host = hosts.get(w.host_id or "")
        if host is None or not _is_proxmox(host):
            continue
        if runtime_of(w) != "podman" or str(w.state) not in ELIGIBLE_STATES:
            continue
        if w.created_by == "opstend" and w.id.startswith("opstend-"):
            continue  # OpsTend's own parts move with the core (phase P6)
        answered = answers.get(w.id)
        if answered and answered.get("declined"):
            continue
        if offered_on.get(w.host_id or "", {}).get(DEFAULT_RUNTIME, "x"):
            continue  # the host cannot run it that way (the reason is shown elsewhere)
        candidates.append((w.id, w))
    by_id = dict(candidates)
    out = []
    for position, wid in enumerate(relocate.move_order(candidates), start=1):
        w = by_id[wid]
        stateless = relocate.is_stateless(w)
        out.append(
            {
                "workload": wid,
                "name": w.name,
                "host": w.host_id,
                "to": DEFAULT_RUNTIME,
                "order": position,
                "stateless": stateless,
                "text": (
                    tr(
                        "{name} has no data of its own; moving it into its own container is quick.",
                        name=w.name,
                    )
                    if stateless
                    else tr(
                        "Move {name} into its own container. Its data is copied; the old copy is kept for a while.",
                        name=w.name,
                    )
                ),
            }
        )
    return out


def _is_proxmox(host: dict[str, Any]) -> bool:
    if host.get("platform") == "proxmox":
        return True
    facts = host.get("facts") or {}
    return bool(facts.get("proxmox")) if isinstance(facts, dict) else False
