"""Every node reaches the fleet's Directory.

Local nodes reach it through the local network. A node elsewhere (a VPS, the public
entry) is limited to OpsTend by the VPN hub; for the Directory the hub lets it through to
the Directory's own ports only (DNS, Kerberos, LDAP, HTTPS), and the node routes the
Directory's address into the tunnel (`vpn.manager.Reach`). This job keeps that list
equal to the selected Directory: it adds the address when a Directory is connected,
replaces it when the address changes, and removes it when the Directory is turned off.
It runs by itself under the presets "balanced" and "full" (policy category `system`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from opstend import directory
from opstend.core.jobs import TERMINAL, Context, Job, JobError, Step
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.vpn.manager import Reach

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "directory.reach"
TARGET = "system/directory-reach"
NAME = "directory"
# FreeIPA: DNS, Kerberos, LDAP, HTTPS (web interface and JSON-RPC), kpasswd, LDAPS.
PORTS_TCP = [53, 88, 389, 443, 464, 636]
PORTS_UDP = [53, 88, 464]


def wanted_reach(rt: Runtime) -> list[Reach]:
    """The fleet services every node should reach, with the Directory as it is now."""
    vpn = rt.load_vpn()
    others = [r for r in (vpn.reach if vpn else []) if r.name != NAME]
    address = directory.address(rt)
    mine = [Reach(name=NAME, target=address, tcp=PORTS_TCP, udp=PORTS_UDP)] if address else []
    return sorted(others + mine, key=lambda r: (r.name, r.target))


def step(rt: Runtime) -> Step:
    return Step(
        action=ACTION, params={"reach": [r.model_dump(mode="json") for r in wanted_reach(rt)]}
    )


def _last(rt: Runtime) -> Job | None:
    done = [j for j in rt.engine.list() if j.target == TARGET and j.state in TERMINAL]
    return max(done, key=lambda j: j.created_at, default=None)


def wanted(rt: Runtime) -> list[dict[str, Any]]:
    """A proposal when the VPN's list differs from what the Directory needs. A job that
    failed waits for a person; one a person declined is not proposed again until the
    Directory changes.
    """
    vpn = rt.load_vpn()
    if rt.demo or vpn is None or not any(p.node_id for p in vpn.peers):
        return []
    want = wanted_reach(rt)
    if vpn.reach == want:
        return []
    last = _last(rt)
    params = step(rt).params
    if last is not None and last.steps and last.steps[0].params == params:
        if last.state == "rejected":
            return []
    failed = last is not None and last.state in ("failed", "rolled_back")
    return [{
        "target": TARGET, "key": TARGET, "ask": failed,
        "title": tr("Let every node reach the Directory"),
        "reason": tr(
            "Nodes elsewhere reach only OpsTend through the VPN; the Directory's DNS, "
            "Kerberos and LDAP ports have to be let through for them"
        ),
        "steps": [step(rt)],
    }]  # fmt: skip


def describe(params: dict[str, Any]) -> str:
    targets = [r["target"] for r in params["reach"] if r["name"] == NAME]
    if not targets:
        return tr("Nodes elsewhere no longer reach a Directory through the VPN.")
    return tr(
        "Nodes elsewhere reach the Directory at {address} through the VPN, on TCP {tcp} "
        "and UDP {udp} only.",
        address=targets[0],
        tcp=", ".join(str(p) for p in PORTS_TCP),
        udp=", ".join(str(p) for p in PORTS_UDP),
    )


class Reachable:
    name = ACTION
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(directory.KIND, directory.SETTINGS)]

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        if step(self.rt).params != params:
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        return describe(params)

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        vpn = self.rt.load_vpn()
        if vpn is None:
            raise JobError(tr("There is no VPN."))
        before = [r.model_dump(mode="json") for r in vpn.reach]
        missed = await self.rt.vpn().set_reach([Reach.model_validate(r) for r in params["reach"]])
        return {"before": before, "missed": missed}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        vpn = self.rt.load_vpn()
        return vpn is not None and [r.model_dump(mode="json") for r in vpn.reach] == params["reach"]

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        if "before" in result:
            await self.rt.vpn().set_reach([Reach.model_validate(r) for r in result["before"]])
