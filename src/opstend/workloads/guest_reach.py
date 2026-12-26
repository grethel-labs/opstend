"""An application moved into a virtual machine keeps its ports on the host that runs the
machine: that host passes each one on (`guest_forward`), and only to an address it has
seen on the machine's own network card. What the machine says about itself is not enough:
a taken-over one could point the host's port at anything (#921)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from opstend.core.host_names import shown
from opstend.core.jobs import JobError
from opstend.core.models import Host
from opstend.i18n import tr
from opstend.workloads import guest_forward, guests, ingress, manager
from opstend.workloads.models import Workload
from opstend.workloads.move import Side

if TYPE_CHECKING:
    from opstend.runtime import Runtime


def side_of(rt: Runtime, host_id: str) -> tuple[Side, Host]:
    """The host an application runs on: its node, its address and its agent."""
    from opstend import directory_resolver

    node = next((n for n in rt.store.list("node") if n.get("host_id") == host_id), None)
    runner = rt.host_runner(host_id)
    doc = rt.store.get("host", host_id)
    if node is None or runner is None or doc is None:
        raise JobError(tr("This needs hosts that run OpsTend themselves (add them as hosts)."))
    host = shown(rt.store, Host.model_validate(doc))
    dns = tuple(directory_resolver.container_dns(rt.store, host_id))
    return Side(host_id, node["id"], host.address, runner, dns), host


async def _run(side: Side, steps: list[Any]) -> None:
    for cmd in steps:
        data = cmd.stdin_text.encode() if cmd.stdin_text is not None else None
        await side.runner.run(cmd.argv, check=cmd.check, input_data=data, timeout=300)


async def _confirm(side: Side, w: Workload, address: str, port: int) -> None:
    """The host talks to the address and then says which card answered."""
    net = guest_forward.network_name(w)
    await side.runner.run(["podman", "network", "create", net], check=False)
    await side.runner.run(
        ["podman", "pull", "--quiet", ingress.IMAGE], check=False, timeout=600
    )  # fmt: skip
    await side.runner.run(
        ["podman", "run", "--rm", "--network", net, "--cap-drop=ALL",
         "--security-opt=no-new-privileges", "--userns=auto", "--read-only",
         "--entrypoint", "busybox", ingress.IMAGE,
         "nc", "-z", "-w", "2", address, str(port)],
        check=False, timeout=60,
    )  # fmt: skip
    found = await side.runner.run(["ip", "-4", "-j", "neigh", "show", address], timeout=20)
    mac = str((w.guest or {}).get("mac") or "").lower()
    seen = {str(e.get("lladdr", "")).lower() for e in json.loads(found.stdout or "[]")}
    if not mac or seen != {mac}:
        raise JobError(
            tr(
                "The host could not confirm that {address} belongs to the virtual machine "
                "of {name}, so none of its ports were passed on to it.",
                address=address,
                name=w.name,
            )
        )


async def reach(rt: Runtime, w: Workload) -> dict[str, Any]:
    """Pass the ports on; safe to run again. Returns (and keeps in `w.guest`) what was
    opened where, {} for an application without ports."""
    guest = w.guest or {}
    ports = [port.container for _, port in ingress.ports(w)]
    if not ports:
        return {}
    side, _host = side_of(rt, guests.server_host(rt, guest))
    address = str(guest.get("address") or "")
    ways = guest_forward.ways_for(w, {"*": address}, inside_ports=True)
    await _confirm(side, w, address, ways[0].target_port)
    for gone in set((guest.get("forwarded") or {}).get("ports") or []) - set(ports):
        await side.runner.run(
            ["podman", "rm", "-f", "--time", "0", ingress.container_name(w.id, gone)], check=False
        )
        await side.runner.run(
            ["podman", "secret", "rm", ingress.config_name(w.id, gone)], check=False
        )
    kept = {"host": side.host_id, "ports": ports}
    w.guest = {**guest, "forwarded": kept}
    bind = w.bind(side.address)
    await _run(side, guest_forward.forward_plan(w, bind, ways, side.dns))
    # Probed where it was opened, as the application's ports on this host always were.
    here = w.model_copy(update={"runtime": "", "guest": None, "host_id": side.host_id})
    await manager.verify_ingress(here, side.runner, bind)
    return kept


async def unreach(rt: Runtime, w: Workload) -> None:
    """Close what `reach` opened; nothing for a machine that never had it."""
    kept = (w.guest or {}).get("forwarded")
    if not kept:
        return
    side, _host = side_of(rt, str(kept["host"]))
    for gone in kept.get("ports") or []:
        await side.runner.run(
            ["podman", "rm", "-f", "--time", "0", ingress.container_name(w.id, gone)], check=False
        )
        await side.runner.run(
            ["podman", "secret", "rm", ingress.config_name(w.id, gone)], check=False
        )
    await side.runner.run(
        ["podman", "network", "rm", "-f", guest_forward.network_name(w)], check=False
    )
    w.guest = {k: v for k, v in (w.guest or {}).items() if k != "forwarded"}
