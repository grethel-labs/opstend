"""The forwarders a public entry needs to an application with internet access in a Proxmox
container (#1024).

Such an application is reached at its own address; its server passes no port on. A
publication asks for exactly that: a forwarder that follows the publication, not the
application. For an entry beside it the forwarder opens nothing on the server; for an
entry elsewhere it listens there and lets that entry in alone. What was made is noted
first, so that what is no longer wanted is taken away, also after a host was away.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from opstend import directory_resolver, i18n
from opstend.core.store import Store
from opstend.workloads import guest_forward, ingress, manager
from opstend.workloads.backends import backend_for, publishes_on_host
from opstend.workloads.models import Egress, Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.entry.service import Ctx

log = logging.getLogger("opstend.entry")

# store kind, one document per "host/application" (the leader and the node that looks
# after it write their own):
# {"ports": {port: [publish, beside, [sources]]}, "address": {service: address}}
MADE = "entry-forwarder"


def follows_publication(w: Workload) -> bool:
    """Whether its forwarders exist for what is published only."""
    return not publishes_on_host(w) and Egress(w.network.egress) == Egress.INTERNET


def made(store: Store) -> dict[str, dict[str, Any]]:
    return {
        str(d["key"]): {k: v for k, v in d.items() if k != "key"}
        for d in store.list(MADE)
        if d.get("key")
    }


def spec(ports: dict[int, guest_forward.Passed]) -> dict[str, Any]:
    return {
        str(port): [p.publish, p.beside, sorted(p.sources)] for port, p in sorted(ports.items())
    }


Wanted = dict[str, dict[int, guest_forward.Passed]]  # "host/application" -> port -> what


def unfinished(store: Store, wanted: Wanted) -> list[str]:
    """What is noted and is to be taken away or was not finished."""
    return [
        k
        for k, v in made(store).items()
        if k not in wanted or v.get("ports") != spec(wanted[k]) or not v.get("address")
    ]


def pending(store: Store, wanted: Wanted) -> bool:
    """Whether something noted is to be taken away or was not finished. What was never
    started shows in what was applied."""
    return bool(unfinished(store, wanted))


async def converge(
    ctx: Ctx, wanted: Wanted, look: str | None = None, only: set[str] | None = None
) -> dict[str, str]:
    """Make what is wanted and take away what is not. With `look`, only that application,
    and its forwarders are checked on the host even where the note says they are there.
    With `only`, the keys that are not in it are left as they are.
    Returns "host/application" -> why it did not work."""
    failed: dict[str, str] = {}
    for key in sorted(set(made(ctx.store)) | set(wanted)):
        host_id, _, workload_id = key.partition("/")
        if (look is not None and workload_id != look) or (only is not None and key not in only):
            continue
        try:
            if key in wanted:
                await _make(ctx, key, host_id, workload_id, wanted[key], look is not None)
            else:
                await _take_away(ctx, key, host_id, workload_id)
        except Exception as exc:  # said by the caller; tried again
            failed[key] = i18n.said(exc, 300)
            log.warning("the forwarders of %s on %s: %s", workload_id, host_id, exc)
    return failed


async def _note(ctx: Ctx, key: str, value: dict[str, Any] | None) -> None:
    if value is None:
        await ctx.write({"op": "delete", "kind": MADE, "id": key})
    else:
        await ctx.write({"op": "put", "kind": MADE, "id": key, "data": {"key": key, **value}})


async def _make(
    ctx: Ctx,
    key: str,
    host_id: str,
    workload_id: str,
    ports: dict[int, guest_forward.Passed],
    look: bool,
) -> None:
    doc = ctx.store.get("workload", workload_id)
    held = made(ctx.store).get(key)
    if doc is None:
        return
    if held and held.get("ports") == spec(ports) and held.get("address") and not look:
        return
    w = Workload.model_validate(doc)
    runner = ctx.runner(host_id)
    backend = backend_for(w)
    found = await backend.states(runner, backend.units(w), timeout=60, strict=True)
    addresses = {
        s.name: next(iter(unit.addresses.values()))
        for s in w.services
        if (unit := found.get(w.container(s.name))) is not None and unit.addresses
    }
    offered = [(s, p) for s, p in ingress.offered(w) if p.container in ports]
    if any(s.name not in addresses for s, _ in offered):
        return  # its guest is not there: the health check says so
    ways = [
        guest_forward.Way(s.name, p.container, addresses[s.name], p.container) for s, p in offered
    ]
    if held and held.get("ports") == spec(ports) and held.get("address") == addresses:
        names = [ingress.container_name(w.id, way.port) for way in ways]
        running = await backend_for().states(runner, names, timeout=60, strict=True)
        if all(n in running and running[n].running for n in names):
            return
    # Noted before anything is made: what is cut off half way is still known to be there.
    await _note(ctx, key, {"ports": spec(ports), "address": {}})
    host = ctx.store.get("host", host_id) or {}
    dns = tuple(directory_resolver.container_dns(ctx.store, host_id))
    bind = w.bind(str(host.get("address") or ""))
    await manager.make_forwarders(w, runner, bind, ways, dns, ports)
    await _note(ctx, key, {"ports": spec(ports), "address": addresses})


async def _take_away(ctx: Ctx, key: str, host_id: str, workload_id: str) -> None:
    held = made(ctx.store).get(key) or {}
    doc = ctx.store.get("workload", workload_id)
    w = Workload.model_validate(doc) if doc else None
    here = w is not None and w.state != WorkloadState.REMOVED and w.host_id == host_id
    if w is not None and here and not publishes_on_host(w) and not follows_publication(w):
        await _note(ctx, key, None)  # without internet access it has its own, made by its jobs
        return
    runner = ctx.runner(host_id)
    # A move to Podman on the same host: the units there carry these names now.
    taken = w is not None and here and publishes_on_host(w)
    ports = [int(port) for port in held.get("ports") or {}]
    for argv in guest_forward.drop_commands(workload_id, ports, taken):
        gone = await runner.run(argv, check=False, timeout=60)
        if argv[1] in ("rm", "secret") or gone.code == 0:
            continue  # the network and the host's rules come last
        said = gone.stderr.lower()
        if argv[1] == "network" and ("not found" in said or "no such network" in said):
            continue
        # The note stays, so this is tried again.
        raise RuntimeError(gone.stderr.strip()[-300:] or f"{argv[1]} failed")
    await _note(ctx, key, None)
