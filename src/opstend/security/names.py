"""What the places of findings are called: the names the rest of the app uses."""

from __future__ import annotations

from collections.abc import Iterable

from opstend import vulndata
from opstend.i18n import tr
from opstend.security import scanner_trust
from opstend.state import Fleet


def names(fleet: Fleet, targets: Iterable[str]) -> dict[str, str]:
    """Target -> name, only for targets that still exist: one that is missing is gone."""
    known: dict[str, str] = {
        vulndata.TARGET: tr("Vulnerability data"),
        scanner_trust.TARGET: tr("Vulnerability scanner"),
    }
    for machines in (fleet.hosts(), fleet.guests(), fleet.devices()):
        known.update({m.id: m.name for m in machines})
    for service in fleet.services():
        known[service.id] = known[f"service/{service.id}"] = service.name
    for node in fleet.nodes():
        known.setdefault(node.id, f"OpsTend {node.name}")
    for w in fleet.store.list("workload"):
        known[f"workload/{w['id']}"] = w["name"]
    out = {}
    for target in targets:
        if target.startswith("opstend/"):
            out[target] = "OpsTend " + target.removeprefix("opstend/")
        elif target.startswith("pve:") and target.count(":") == 1:
            # A whole cluster, when no node of it is known (`proxmox_checks.cluster_target`).
            out[target] = tr("Cluster {name}", name=target.removeprefix("pve:"))
        elif target in known:
            out[target] = known[target]
    return out
