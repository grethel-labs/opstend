"""A virtual machine OpsTend made for an application that no record points at any more
(#955): it is found by its name on the server the installation goes to. It is named; it is
taken up again only where it is clearly this application's (made by this fleet, its network
card the one the fleet knows of that node, and at most one set of passwords to go with it),
and only when a person asks for exactly that machine. Nothing here deletes or tries
anything.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from opstend import libvirt_vm as libvirt_server
from opstend.cluster import enrollment
from opstend.core.host_names import name_of
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.workloads import kept
from opstend.workloads.backends import load, proxmox_vm, vm
from opstend.workloads.models import Workload

Ask = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass
class Found:
    name: str
    text: str  # what is there, in words
    why_not: str = ""  # why it cannot be taken up again; "" when it can
    guest: dict[str, Any] | None = None
    secrets: dict[str, str] = field(default_factory=dict)  # setting name -> old secret id


def _old_secrets(store: Store, workload_id: str, names: list[str]) -> dict[str, str] | None:
    """The one stored secret per name; None where there is none or more than one."""
    owned = [
        str(d["id"]) for d in store.list("secret") if d.get("owner") == f"workload/{workload_id}"
    ]
    out = {}
    for name in names:
        of = [i for i in owned if i.rpartition("-")[0] == f"{workload_id}-{name}"]
        if len(of) != 1:
            return None
        out[name] = of[0]
    return out


def fleet_id(rt: Any) -> str:
    """What tells this fleet's machines from another's: not secret."""
    try:
        return enrollment.fingerprint(rt.identity.path("ca.crt").read_bytes())
    except (AttributeError, OSError, ValueError):  # the demo has no authority
        return ""


def mark_for(rt: Any, server: str, workload_id: str) -> dict[str, str]:
    """What a new machine's description says, for a server whose OpsTend reads it."""
    node = rt.store.get("node", server) or {}
    if kept.FEATURE not in (node.get("features") or []):
        return {}
    return {"app": workload_id, "fleet": fleet_id(rt)}


def asker(rt: Any, runtime: str) -> Ask:
    backend: Any = load(runtime)  # of an application with a machine of its own

    async def ask(server: str, request: dict[str, Any]) -> dict[str, Any]:
        return await proxmox_vm.RuntimeFleet(rt, command=backend.command).on_server(
            server, request, 120
        )

    return ask


PREVIEW_WAIT_S = 5.0
REMEMBER_S = 30.0
Seen = dict[tuple[str, str], tuple[float, dict[str, Any] | None]]


def shortly(ask: Ask, seen: Seen) -> Ask:
    """`ask` for a preview: a server that does not answer soon is left alone, and what it
    said, or that it said nothing, is remembered for a moment."""

    async def quick(server: str, request: dict[str, Any]) -> dict[str, Any]:
        key = (server, str(request.get("name")))
        now = time.monotonic()
        if key not in seen or now - seen[key][0] > REMEMBER_S:
            try:
                answer = await asyncio.wait_for(ask(server, request), PREVIEW_WAIT_S)
            except Exception:
                answer = None
            for old in [k for k, (at, _) in seen.items() if now - at > REMEMBER_S]:
                del seen[old]
            seen[key] = (now, answer)
        return seen[key][1] or {"exists": False}

    return quick


async def find(rt: Any, w: Workload, secret_names: list[str], ask: Ask, fleet: str) -> Found | None:
    """The machine of `w`'s name on the server of `w.host_id`, None where there is none."""
    if getattr(rt, "demo", False):
        return None
    name = vm.guest_name(w)
    nodes = rt.store.list("node")
    server = next((n for n in nodes if n.get("host_id") == w.host_id), None)
    if server is None:
        return None
    there = await ask(str(server["id"]), {"action": "look", "name": name})
    if not there.get("exists"):
        return None
    found = Found(
        name=name,
        text=tr("There is already a virtual machine named {machine} on {host}.",
                machine=name, host=name_of(rt.store, str(w.host_id))),
    )  # fmt: skip
    if (
        not there.get("ours")
        or there.get("fleet") not in ("", None, fleet)
        or there.get("app") not in ("", None, w.id)
    ):
        found.why_not = tr(
            "It cannot be shown to be the one this fleet made for {name}: choose another "
            "name, or look at it on its server.",
            name=w.name,
        )
        return found
    mac = str(there.get("mac") or "").lower()
    node = next((n for n in nodes if n.get("name") == name and n.get("host_id")), None)
    host = rt.store.get("host", str(node["host_id"])) if node else None
    if not node or not host or mac not in [str(m).lower() for m in host.get("macs") or []]:
        found.why_not = tr(
            "OpsTend cannot show that it is a node of this fleet, so it is not taken up: "
            "look at it on its server."
        )
        return found
    old = _old_secrets(rt.store, w.id, secret_names)
    if old is None:
        found.why_not = tr(
            "Which of the old passwords belong to its data cannot be told safely, so it is "
            "not taken up: choose another name, or restore from a backup."
        )
        return found
    found.secrets = old
    found.guest = {
        "kind": w.runtime,
        "server": server["id"],
        "node": node["id"],
        "host": node["host_id"],
        "name": name,
        "mac": mac,
        "address": str(host.get("address") or ""),
        **{k: there[k] for k in ("vmid", "pve_node") if there.get(k)},
        **({} if there.get("vmid") else {"domain": libvirt_server.PREFIX + name}),
    }
    return found
