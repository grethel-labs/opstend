"""Whether a node is a virtual machine that its server says is switched off. Then nothing
runs on it, and nobody waits for a command there (#971).

Only a clear "off" counts. A paused or hibernated machine goes on with its command once it
is woken, and an answer that cannot be had changes nothing.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from opstend.logtext import one_line
from opstend.workloads import comeback, guests

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger(__name__)


def _machines(rt: Runtime, node: str) -> list[dict[str, Any]]:
    """The machines OpsTend made that are this node, also one a move is making now."""
    docs = rt.store.list("workload") + [
        m.get("after") or {} for m in rt.store.list(comeback.RUNTIME)
    ]
    found = [doc.get("guest") or {} for doc in docs]
    return [g for g in found if g.get("node") == node and ("vmid" in g or "domain" in g)]


async def _off(rt: Runtime, guest: dict[str, Any]) -> bool:
    if "vmid" in guest:
        path = f"/nodes/{guest['pve_node']}/qemu/{int(guest['vmid'])}/status/current"
        now = dict(await guests._any_adapter(rt, guest).get(path) or {})
        # The name: a number is given out again. A lock: hibernated, or being worked on.
        return (
            now.get("status") == "stopped"
            and now.get("name") == guest["name"]
            and not now.get("lock")
        )
    res = await rt.runner_for(str(guest["server"])).run(
        ["virsh", "domstate", "--reason", str(guest["domain"])], check=False, timeout=20
    )
    state = res.stdout.strip()
    return res.code == 0 and state.startswith("shut off") and "(saved)" not in state


async def switched_off(rt: Runtime, node: str) -> bool:
    try:
        found = _machines(rt, node)
        # Two records of one node that disagree are no answer.
        return bool(found) and all([await _off(rt, g) for g in found])
    except Exception as exc:
        log.info(
            "whether the machine of %s is off cannot be told: %s", one_line(node), one_line(exc)
        )
        return False
