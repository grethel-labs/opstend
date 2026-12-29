"""What each thing on a host is to the fleet (docs/design-memory-guard.md, 4.1), and the
parts of the host's memory. Pure: what is known about the fleet is handed in."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from opstend.memory_guard import order
from opstend.memory_guard.order import THROWAWAY_PREFIXES
from opstend.proxmox import core_guest, directory_vm, guest_vm

# Given up last to first.
CLASSES = ("opstend", "system", "base", "production", "people", "unknown", "test", "throwaway")
FIRST = 5  # of the planned order, those shown
# The proxies OpsTend puts beside an application carry its name (`plan`, `ingress`).
PROXY = re.compile(r"(.+?)-(?:egress|in-\d+)")
ENGINE_SLOT = "ai-engine"  # a system service, but not one the others need


@dataclass(frozen=True)
class Known:
    """What OpsTend made: the class of each application by its id and by the names of its
    containers, and the VMs that carry the Directory."""

    applications: dict[str, str] = field(default_factory=dict)
    containers: dict[str, str] = field(default_factory=dict)
    directory_vms: frozenset[str] = frozenset()


def application_class(provides: list[str], environment: str, trial: bool) -> str:
    if trial:
        return "throwaway"
    if environment == "sandbox":
        return "test"
    if any(slot != ENGINE_SLOT for slot in provides):
        return "system"
    return "production"


def known(
    workloads: list[dict[str, Any]], trials: list[dict[str, Any]], nodes: list[dict[str, Any]]
) -> Known:
    applications: dict[str, str] = {}
    containers: dict[str, str] = {}
    # A removed application keeps its entry in the store; nothing of it runs any more.
    documents = [(w, False) for w in workloads if w.get("state") != "removed"]
    documents += [(t["sandbox"], True) for t in trials]
    for doc, trial in documents:
        definition = doc.get("definition") or {}
        kind = application_class(
            list(definition.get("provides") or []),
            str(doc.get("environment") or "production"),
            trial,
        )
        applications[doc["id"]] = kind
        for service in doc.get("services") or []:
            containers[f"{doc['id']}-{service['name']}"] = kind
    directory = frozenset(
        n["name"] for n in nodes if (n.get("labels") or {}).get("role") == "directory"
    )
    return Known(applications, containers, directory)


def class_of(group: dict[str, Any], fleet: Known) -> str:
    kind, name, tags = group["kind"], str(group["name"]), set(group.get("tags") or [])
    if kind == "service":
        if name.startswith("opstend"):
            return "opstend"
        return "base" if group.get("base") == "yes" else "unknown"
    # As in `rank._wanted`: a guest's name counts only with OpsTend's mark on the guest.
    ours = kind == "container" or any(t.startswith("wl-") or t == guest_vm.TAG for t in tags)
    if ours and name.startswith(THROWAWAY_PREFIXES):
        return "throwaway"
    if kind == "container":
        if found := fleet.containers.get(name):
            return found
        beside = PROXY.fullmatch(name)
        return fleet.applications.get(beside[1], "unknown") if beside else "unknown"
    if kind in ("vm", "lxc"):
        if directory_vm.TAG in tags or name in fleet.directory_vms:
            return "system"
        for tag in tags:
            if tag.startswith("wl-"):
                return fleet.applications.get(tag[3:], "unknown")
        if "workstation" in tags:
            return "people"
        if core_guest.TAG in tags:
            return "opstend"
    return "unknown"


def parts(memory: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The memory of the host in parts that add up to it; None when the host did not say
    how much it has and how much is free. What is shared is counted by each that uses it,
    so the classes are scaled down where they would add up to more than is in use."""
    total, available = memory.get("total_mb"), memory.get("available_mb")
    if total is None or available is None:
        return None
    gtt = min(memory.get("gtt_used_mb") or 0, max(total - available, 0))
    used = max(total - available - gtt, 0)
    sums = {c: sum(r["rss_mb"] for r in rows if r["class"] == c) for c in CLASSES}
    assigned = sum(sums.values())
    if assigned > used:
        sums = {c: v * used // assigned for c, v in sums.items()}
    out = [{"key": c, "mb": v} for c, v in sums.items() if v]
    if memory.get("gtt_used_mb") is not None:
        out.append({"key": "gtt", "mb": gtt})
    out.append({"key": "unassigned", "mb": used - sum(sums.values())})
    out.append({"key": "free", "mb": total - used - gtt})
    return out


def view(facts: dict[str, Any], fleet: Known) -> dict[str, Any]:
    rows = [{**g, "class": class_of(g, fleet)} for g in facts["groups"]]
    return {
        "known": True,
        "at": facts["at"],
        "memory": facts["memory"],
        "parts": parts(facts["memory"], rows),
        "rows": rows,
        "left_out": facts["left_out"],
        "guard": facts["guard"],
        "events": facts["events"]
        and [
            # An older agent names no actor: it only told what the kernel did.
            {
                "actor": "kernel",
                **e,
                "class": class_of(e["group"], fleet) if e.get("group") else None,
            }
            for e in facts["events"]
        ],
        # What would be ended first with OpsTend's order; nothing is set yet.
        "would": would_first(facts["memory"], rows),
        "found": facts.get("found"),
    }


def would_first(memory: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    total = memory.get("total_mb")
    return None if not total else order.would(rows, total)[:FIRST]
