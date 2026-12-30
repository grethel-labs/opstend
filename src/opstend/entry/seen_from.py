"""The address a server has toward its own virtual machine.

An entry beside the machine's server reaches it with that address. It is not the server's
address in the local network where the machine is on a network of its own (NAT, an internal
bridge), so the machine's guard has to admit it too. The server is asked, never the machine.
"""

from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, Any

from opstend.core.store import Store
from opstend.workloads.backends import traits_of
from opstend.workloads.models import Workload

if TYPE_CHECKING:
    from opstend.entry.service import Ctx

# store meta: "server host/machine address" -> the server's address toward it
SEEN_FROM = "entry.seen-from"


def stored(store: Store) -> dict[str, str]:
    try:
        return {str(k): str(v) for k, v in json.loads(store.meta(SEEN_FROM) or "{}").items()}
    except (ValueError, AttributeError, TypeError):
        return {}


def server_of(store: Store, w: Workload) -> str:
    """The host of the server that runs the virtual machine of `w`, or "": also for one
    behind its server, which passes the ports on itself."""
    guest, traits = w.guest or {}, traits_of(w.runtime)
    if not traits.own_machine or traits.behind_server or not guest.get("server"):
        return ""
    node = store.get("node", str(guest["server"])) or {}
    return str(node.get("host_id") or "")


def toward(store: Store, entry_host: str, w: Workload, address: str) -> set[str]:
    """What an entry on `entry_host` comes from at `address` beyond its server's own."""
    if not entry_host or server_of(store, w) != entry_host:
        return set()
    found = stored(store).get(f"{entry_host}/{address}")
    return {found} if found else set()


async def _ask(ctx: Ctx, host_id: str, address: str) -> str | None:
    """ "" when the server names no address of its own; None when it cannot be asked."""
    runner = ctx.runner(host_id)
    try:
        route = await runner.run(["ip", "-j", "-4", "route", "get", address], check=False)
        shown = await runner.run(["ip", "-j", "-4", "addr", "show"], check=False)
    except Exception:
        return None
    if route.code != 0 or shown.code != 0:
        return None
    with contextlib.suppress(ValueError, AttributeError, TypeError):
        own = {a.get("local") for card in json.loads(shown.stdout) for a in card["addr_info"]}
        source = str(json.loads(route.stdout)[0].get("prefsrc") or "")
        return source if source in own else ""
    return None


async def look_up(ctx: Ctx, entry_hosts: set[str], published: list[Workload]) -> None:
    """Ask the servers of the entries about their virtual machines that are published.
    A server that does not answer keeps what was known."""
    if not ctx.live:
        return
    known = stored(ctx.store)
    now: dict[str, str] = {}
    for w in published:
        server = server_of(ctx.store, w)
        host: dict[str, Any] = ctx.store.get("host", w.host_id or "") or {}
        address = str(host.get("address") or "")
        if server not in entry_hosts or not address:
            continue
        key = f"{server}/{address}"
        said = await _ask(ctx, server, address)
        if said := known.get(key, "") if said is None else said:
            now[key] = said
    if now != known:
        value = json.dumps(now, sort_keys=True)
        await ctx.write({"op": "meta", "key": SEEN_FROM, "value": value})
