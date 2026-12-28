"""The way out of an application's Proxmox containers follows its network rules, also for
containers made before those rules were as they are now: what they may reach is made again
and read back, without a restart. A rule a person added stays, and stays before ours."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from opstend import i18n
from opstend.adapters.proxmox import Proxmox
from opstend.adapters.runner import Runner
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.proxmox import firewall, firewall_write, lxc_guest
from opstend.workloads import backends, entry_ports
from opstend.workloads.backends import proxmox_lxc
from opstend.workloads.models import Egress, Workload

# meta key: {"closed": {application: {"at": when, "made": when it was installed}},
#            "off": {application: why the rules do not apply}}
NOTES = "guest-network"
CLOSED_FOR = 30 * 24 * 3600  # how long the page says that OpsTend closed it


class Failed(RuntimeError):
    """The rules could not be made or did not read back as made."""


def _ours(rule: dict[str, Any]) -> bool:
    return rule.get("type") == "out" and rule.get("comment") in lxc_guest.WAY_OUT


async def _rules(pve: Proxmox, node: str, vmid: int) -> list[dict[str, Any]]:
    rows = await pve.get(f"/nodes/{node}/lxc/{vmid}/firewall/rules") or []
    return [firewall.normal_rule(r) for r in sorted(rows, key=lambda r: int(r["pos"]))]


class _Writes:
    """Changes to the rules of one guest by position. `entry_ports` or a person may change
    the same list meanwhile, so each call first reads it, goes on only where it is as this
    run left it, and names that state (`digest`): a position never hits another rule."""

    def __init__(self, pve: Proxmox, node: str, vmid: int, rules: list[dict[str, Any]]) -> None:
        self.pve, self.vmid = pve, vmid
        self.root = f"/nodes/{node}/lxc/{vmid}/firewall/rules"
        self.rules = list(rules)  # as they are to be before the next call

    async def _named(self) -> dict[str, str]:
        rows = sorted(await self.pve.get(self.root) or [], key=lambda r: int(r["pos"]))
        if [firewall.normal_rule(r) for r in rows] != self.rules:
            raise Failed(
                tr("The firewall rules of container {vmid} changed meanwhile.", vmid=self.vmid)
            )
        digest = rows[0].get("digest") if rows else None
        return {"digest": str(digest)} if digest else {}

    async def add(self, rule: dict[str, Any]) -> None:
        """Behind all others. Proxmox puts a new rule on top: switched off there, moved
        down, then switched on, so that a drop never stands before what it lets through."""
        data = {k: firewall.text(v) for k, v in rule.items()}
        off = firewall.normal_rule({**rule, "enable": 0})
        end = len(self.rules)
        await self.pve.post(self.root, **{**data, "enable": "0"}, **await self._named())
        self.rules.insert(0, off)
        if end:
            await self.pve.put(f"{self.root}/0", moveto=str(end + 1), **await self._named())
            self.rules.append(self.rules.pop(0))
        await self.pve.put(f"{self.root}/{end}", enable=str(rule["enable"]), **await self._named())
        self.rules[end] = rule

    async def remove(self, pos: int) -> None:
        await self.pve.delete(f"{self.root}/{pos}", **await self._named())
        del self.rules[pos]


async def fit(pve: Proxmox, node: str, vmid: int, facts: dict[str, Any]) -> bool:
    """Make the end of this guest's way out as `facts` say. True when the guest had the
    internet although the local network is not allowed to it, and nothing dropped that.

    The new rules are added behind the old ones and only then are the old ones taken away,
    so that at no time, and after a call that fails, less is dropped than before or after."""
    current = await _rules(pve, node, vmid)
    kept = [r for r in current if not _ours(r)]
    tail = [firewall_write.clean_rule(r) for r in lxc_guest.way_out_rules(facts)]
    wanted = kept + tail
    if wanted == current:
        return False
    was_open = (
        bool(facts.get("internet") and not facts.get("lan"))
        and not any(
            _ours(r) and r.get("comment") == lxc_guest.LOCAL_NETWORK and r["enable"]
            for r in current
        )
    )  # fmt: skip
    writes = _Writes(pve, node, vmid, current)
    for rule in tail:
        await writes.add(rule)
    for pos in reversed([i for i, r in enumerate(current) if _ours(r)]):
        await writes.remove(pos)
    if await _rules(pve, node, vmid) != wanted:
        raise Failed(tr("The firewall rules of container {vmid} read back differently.", vmid=vmid))
    return was_open


def _kept(store: Store) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    try:
        found = json.loads(store.meta(NOTES) or "{}")
        return dict(found.get("closed", {})), dict(found.get("off", {}))
    except (ValueError, AttributeError, TypeError):
        return {}, {}


def _said_still(store: Store, workload_id: str, entry: Any, now: float) -> bool:
    """Whether the note on a closed network is about the application that is installed
    now, and recent."""
    doc = store.get("workload", workload_id)
    return (
        doc is not None
        and isinstance(entry, dict)
        and entry.get("made") == doc.get("created_at")
        and now - float(entry.get("at", 0)) < CLOSED_FOR
    )


def notes(store: Store, workload_id: str, now: float | None = None) -> list[str]:
    """What a person should know about the way out of an application's containers."""
    doc = store.get("workload", workload_id) or {}
    if (doc.get("network") or {}).get("lan"):
        return []
    closed, off = _kept(store)
    out = []
    if reason := off.get(workload_id):
        out.append(i18n.stored(reason["text"], reason.get("i18n")))
    now = time.time() if now is None else now
    if _said_still(store, workload_id, closed.get(workload_id), now):
        out.append(
            tr(
                "Its containers could reach your local network although its network rules do "
                "not allow that. OpsTend has closed it. If the application needs it, switch on "
                "“May reach devices in your local network” in its network rules. "
                "Connections it already has open end when you restart the application."
            )
        )
    return out


async def _keep(
    store: Store,
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    workload_id: str,
    lost: bool,
    off: str,
) -> None:
    closed, reasons = _kept(store)
    now = time.time()
    # Removed applications and old news leave.
    wanted_closed = {k: v for k, v in closed.items() if _said_still(store, k, v, now)}
    if lost:
        made = (store.get("workload", workload_id) or {}).get("created_at")
        wanted_closed[workload_id] = {"at": now, "made": made}
    wanted = {k: v for k, v in reasons.items() if k != workload_id and store.get("workload", k)}
    if off:
        said = tr("Its local network is not closed: {reason}", reason=off)
        wanted[workload_id] = {"text": str(said), **i18n.capture({"i18n": said})}
    if (wanted_closed, wanted) == (closed, reasons):
        return
    value = json.dumps({"closed": wanted_closed, "off": wanted})
    await write({"op": "meta", "key": NOTES, "value": value})


async def apply(
    store: Store,
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    runner: Runner,
    workload_id: str,
) -> None:
    """`fit` for every container of an application that has a way out, and keep what a
    person should know."""
    doc = store.get("workload", workload_id)
    if doc is None or doc.get("runtime") != "proxmox-lxc":
        return
    w = Workload.model_validate(doc)
    if Egress(w.network.egress) == Egress.NONE:
        return
    backend = proxmox_lxc.backend(backends.CONTEXT)
    found = await backend.call(
        runner,
        {"action": "network", "workload": w.id, "lan": w.network.lan,
         "ways": [[a, p] for a, p in w.ways()]},
        timeout=60,
    )  # fmt: skip
    node = str(found.get("node") or "")
    off = ""
    lost = False
    for unit in (found.get("units") or {}).values():
        facts = unit["firewall"]
        if not facts.get("internet"):
            continue
        vmid = int(unit["vmid"])
        pve = await backend.pve_of(node, vmid)
        async with proxmox_lxc.rules_lock(f"pve:{pve.cluster}:{vmid}"):
            lost = await fit(pve, node, vmid, facts) or lost
        off = off or await entry_ports.switched_off(pve, node, vmid)
    await _keep(store, write, w.id, lost, "" if w.network.lan else off)
