"""The firewall of a Proxmox container follows what is published. A port meant for the
public that the public entry serves is for the server only, which passes it on and keeps it
for the entry (`entry.hostside`); the container's own rule must not be wider than that.
Nothing published, or no longer: the port is as open as before."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from opstend import i18n
from opstend.adapters.proxmox import Proxmox
from opstend.adapters.runner import Runner
from opstend.core.store import Store
from opstend.entry import service as entry_service
from opstend.i18n import tr
from opstend.proxmox import firewall
from opstend.workloads import backends
from opstend.workloads.backends import proxmox_lxc
from opstend.workloads.backends.proxmox_lxc import ENTRY, OPEN, server_sources
from opstend.workloads.models import Exposure, Workload

NOTES = "guest-published"  # meta key: {workload: [what a person should know]}


class Failed(RuntimeError):
    """The rules could not be made or did not read back as made."""


def entry_only(
    store: Store, adapters: dict[str, Any], workload_id: str
) -> set[tuple[str, str, int]]:
    """(unit, protocol, port) of this application that the public entry serves now."""
    doc = store.get("workload", workload_id)
    if doc is None or not entry_service.entries(store, adapters):
        return set()
    w = Workload.model_validate(doc)
    out = set()
    for p in entry_service.live_for(store, workload_id):
        protocol = "udp" if p.protocol == "udp" else "tcp"
        port = entry_service._port(w, p.service, p.port, protocol)
        if port is not None and port.exposure == Exposure.PUBLIC:
            out.add((w.container(str(p.service)), protocol, port.container))
    return out


def _wanted_rule(
    rule: dict[str, Any], only: set[tuple[str, int]], sources: list[str], hold: bool = False
) -> dict[str, Any] | None:
    """What one rule of the guest should be; None when it is not one of ours to change. A
    rule a person narrowed or widened (a source of their own, several ports) stays theirs."""
    if rule.get("comment") not in (OPEN, ENTRY) or rule.get("type") != "in":
        return None
    if not str(rule.get("dport") or "").isdigit():
        return None
    port = (str(rule.get("proto")), int(rule["dport"]))
    if rule["comment"] == OPEN and rule.get("source"):
        return None
    if port in only and sources:
        return {**rule, "source": ",".join(sources), "comment": ENTRY}
    # `hold`: an entry may still serve what is not published, so nothing opens yet.
    if rule["comment"] == ENTRY and port not in only and not hold:
        return {**{k: v for k, v in rule.items() if k != "source"}, "comment": OPEN}
    return None


def _left(rules: list[dict[str, Any]], only: set[tuple[str, int]], vmid: int) -> list[str]:
    """Published ports whose rule was changed by hand, so it cannot be restricted."""
    out = []
    for rule in rules:
        if rule.get("comment") != OPEN or rule.get("type") != "in":
            continue
        dport = str(rule.get("dport") or "")
        hand = bool(rule.get("source")) or not dport.isdigit()
        ports = {port for proto, port in only if proto == str(rule.get("proto"))}
        if hand and (ports if not dport.isdigit() else int(dport) in ports):
            out.append(
                tr(
                    "The firewall rule for port {port} of container {vmid} was changed by "
                    "hand, so that port is not restricted to the public entry.",
                    port=dport,
                    vmid=vmid,
                )
            )
    return out


async def set_rules(
    pve: Proxmox,
    node: str,
    vmid: int,
    only: set[tuple[str, int]],
    sources: list[str],
    hold: bool = False,
) -> list[str]:
    """Change OpsTend's rules for published ports in place, one at a time: each write names
    the state it was read from, so a rule somebody added meanwhile is never hit in its place.
    Every other rule stays as it is, and where it is. Gives what could not be restricted."""
    root = f"/nodes/{node}/lxc/{vmid}/firewall/rules"
    refused: Exception | None = None
    attempts = 0
    while True:
        rows = sorted(await pve.get(root) or [], key=lambda r: int(r["pos"]))
        rules = [firewall.normal_rule(r) for r in rows]
        pending = [
            (row, rule, wanted)
            for row, rule in zip(rows, rules, strict=True)
            if (wanted := _wanted_rule(rule, only, sources, hold)) is not None and wanted != rule
        ]
        if not pending:
            return _left(rules, only, vmid)
        attempts += 1
        if attempts > len(rows) + 4:
            raise Failed(
                tr("The firewall rules of container {vmid} read back differently.", vmid=vmid)
            ) from refused
        row, rule, wanted = pending[0]
        data = {k: firewall.text(v) for k, v in wanted.items()}
        if "source" in rule and "source" not in wanted:
            data["delete"] = "source"
        if row.get("digest"):
            data["digest"] = str(row["digest"])
        try:
            await pve.put(f"{root}/{int(row['pos'])}", **data)
        except Exception as exc:  # changed meanwhile, or refused: read again
            refused = exc


async def switched_off(pve: Proxmox, node: str, vmid: int) -> str:
    """Which switch keeps the guest's rules from applying, in words; "" when they do."""
    base = f"/nodes/{node}/lxc/{vmid}"

    def on(value: Any) -> bool:
        return str(value) in ("1", "True", "true")

    if not on((await pve.get("/cluster/firewall/options") or {}).get("enable", 0)):
        return tr("The Proxmox firewall of the data centre is off.")
    if not on((await pve.get(f"{base}/firewall/options") or {}).get("enable", 0)):
        return tr("The firewall of container {vmid} is off.", vmid=vmid)
    net = str((await pve.get(f"{base}/config") or {}).get("net0", ""))
    if "firewall=1" not in net.split(","):
        return tr("The network card of container {vmid} has no firewall.", vmid=vmid)
    return ""


async def converge(
    w: Workload,
    only: set[tuple[str, str, int]],
    units: list[dict[str, Any]],
    runner: Runner,
    declared: str,
    node: str,
    pve_of: Callable[[str, int], Awaitable[Proxmox]],
    hold: bool = False,
) -> tuple[list[str], list[str]]:
    """Make the rules of every container of `w` fit what is published. Gives (why the
    published ports are not kept to the entry although the rules say so, what else a person
    should know); raises when the rules could not be changed."""
    off: list[str] = []
    said: list[str] = []
    for unit in units:
        vmid = int(unit["vmid"])
        ports = {(proto, port) for name, proto, port in only if name == unit.get("unit")}
        public = any(
            p.exposure == Exposure.PUBLIC
            for s in w.services
            for p in s.ports
            if w.container(s.name) == unit.get("unit")
        )
        if not public:
            continue
        pve = await pve_of(node, vmid)
        sources: list[str] = []
        if ports:
            address = str(unit.get("address") or "")
            sources = await server_sources(runner, address, [declared])
            if not sources:
                said.append(
                    tr(
                        "OpsTend could not find the address the server speaks to container "
                        "{vmid} from, so its published ports stay open to its network.",
                        vmid=vmid,
                    )
                )
        said += await set_rules(pve, node, vmid, ports, sources, hold)
        if ports and (reason := await switched_off(pve, node, vmid)):
            off.append(reason)
    return off, said


async def apply(
    store: Store, adapters: dict[str, Any], runner_of: Callable[[str], Runner], workload_id: str
) -> tuple[list[str], list[str]]:
    """`converge` for an application that runs as Proxmox containers; nothing for others."""
    doc = store.get("workload", workload_id)
    if doc is None or doc.get("runtime") != "proxmox-lxc":
        return [], []
    w = Workload.model_validate(doc)
    host_id = str(w.host_id or "")
    if not any(p.exposure == Exposure.PUBLIC for s in w.services for p in s.ports):
        return [], []
    backend = proxmox_lxc.backend(backends.CONTEXT)
    runner = runner_of(host_id)
    units = (await backend.call(runner, {"action": "state", "workload": w.id}, timeout=60)).get(
        "units"
    ) or []
    probe = (store.get(proxmox_lxc.HOST_KIND, host_id) or {}).get("probe") or {}
    if not probe.get("node"):
        probe = await backend.probe(runner)
    declared = str((probe.get("settings") or {}).get("host_address") or "")
    return await converge(
        w,
        entry_only(store, adapters, w.id),
        units,
        runner,
        declared,
        str(probe.get("node") or ""),
        backend.pve_of,
        hold=bool(entry_service.lingering(store, adapters)),
    )


def refusal(
    store: Store, adapters: dict[str, Any], workload_id: str, service: str, port: int, protocol: str
) -> str:
    """Why this port cannot be published, known before the job: the last look at the host
    says its data centre firewall is off. The job reads the switches themselves."""
    doc = store.get("workload", workload_id)
    if doc is None or doc.get("runtime") != "proxmox-lxc":
        return ""
    if not entry_service.entries(store, adapters):
        return ""
    w = Workload.model_validate(doc)
    found = entry_service._port(w, service, port, "udp" if protocol == "udp" else "tcp")
    if found is None or found.exposure != Exposure.PUBLIC:
        return ""
    probe = (store.get(proxmox_lxc.HOST_KIND, str(w.host_id or "")) or {}).get("probe")
    if not probe or proxmox_lxc.firewall_enforces(probe):
        return ""
    return cannot_keep(tr("The Proxmox firewall of the data centre is off."))


def cannot_keep(reason: str) -> str:
    return tr(
        "The port cannot be kept to the public entry: {reason} Switch it on first (Security, "
        "Proxmox firewall).",
        reason=reason,
    )


async def keep_note(
    store: Store,
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    workload_id: str,
    said: list[str],
) -> None:
    """Keeps the sentences with their templates, so that each reader gets their language."""
    found = _notes(store)
    kept = [{"text": str(s), **i18n.capture({"i18n": s})} for s in said]
    if found.get(workload_id, []) == kept:
        return
    found[workload_id] = kept
    if not kept:
        del found[workload_id]
    await write({"op": "meta", "key": NOTES, "value": json.dumps(found)})


def _notes(store: Store) -> dict[str, list[dict[str, Any]]]:
    try:
        return dict(json.loads(store.meta(NOTES) or "{}"))
    except ValueError:
        return {}


def notes(store: Store, workload_id: str) -> list[str]:
    return [i18n.stored(n["text"], n.get("i18n")) for n in _notes(store).get(workload_id, [])]
