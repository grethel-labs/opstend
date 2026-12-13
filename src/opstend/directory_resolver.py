"""Nodes ask the Directory for the names of its zone.

Once a Directory is connected, every node resolves the names in its zone
(`cn-0001.ipa.home.arpa`, the names `directory_dns` sets) through it; all other names
stay with the servers the node had (`opstend resolver-apply`, see `resolver`). A node
elsewhere gets it only once the VPN lets it reach the Directory's DNS over UDP and TCP
(`directory_reach`); before that its lookups would only wait for an answer that cannot
come. A job of the policy category `system` sets it per node and checks that the
Directory's own name resolves on the node afterwards; where it does not, the node is put
back as it was.

What was set is kept in the replicated store (`directory/resolvers`), so a new leader
knows it and a Directory that is turned off is taken out of every node again.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend import directory, directory_dns, directory_reach
from opstend.core.jobs import TERMINAL, Context, Job, JobError, Step
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.vpn.manager import Access

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "directory.resolver"
TARGET = "system/directory-resolver"
FEATURE = "directory-resolver"
APPLIED = "resolvers"  # directory/resolvers: node id -> what was set
OPSTEND = "/opt/opstend/current/bin/opstend"
OFF: dict[str, Any] = {"zone": "", "servers": [], "name": ""}
# What an agent from before an update says to a command it does not know yet.
AGENT_OLD = "opstend is not allowed through the agent"
RETRY_AFTER = timedelta(seconds=60)


def applied(rt: Runtime) -> dict[str, dict[str, Any]]:
    return dict((rt.store.get(directory.KIND, APPLIED) or {}).get("nodes") or {})


def _limited(rt: Runtime) -> set[str]:
    """Nodes the VPN limits to OpsTend (nodes elsewhere)."""
    vpn = rt.load_vpn()
    if vpn is None:
        return set()
    return {p.node_id for p in vpn.peers if p.node_id and p.access == Access.CLUSTER}


def _reached(rt: Runtime, address: str) -> bool:
    """Whether nodes elsewhere reach the Directory's DNS through the VPN, UDP included."""
    vpn = rt.load_vpn()
    if vpn is None or not rt.vpn().reach_ready():
        return False
    return any(
        r.name == directory_reach.NAME and r.target == address and 53 in r.udp and 53 in r.tcp
        for r in vpn.reach
    )


def wanted_settings(rt: Runtime) -> dict[str, dict[str, Any]]:
    """What every node that can take it should have (OFF: nothing)."""
    z = directory_dns.zone(rt)
    address = directory.address(rt)
    connection = (rt.store.get(directory.KIND, directory.SETTINGS) or {}).get("connection") or {}
    on = (
        {"zone": z, "servers": [address], "name": str(connection.get("hostname") or "").lower()}
        if z and address and directory_dns._private(address)
        else None
    )
    limited = _limited(rt)
    reached = on is not None and address is not None and _reached(rt, address)
    out: dict[str, dict[str, Any]] = {}
    for node in rt.store.list("node"):
        if node.get("state") == "left" or FEATURE not in (node.get("features") or []):
            continue
        usable = on is not None and (node["id"] not in limited or reached)
        out[node["id"]] = on if usable and on is not None else OFF
    return out


def steps(rt: Runtime) -> list[Step]:
    have = applied(rt)
    out = []
    for node_id, want in sorted(wanted_settings(rt).items()):
        if have.get(node_id, OFF) != want:
            out.append(Step(action=ACTION, params={"node": node_id, **want}))
    return out


def _last(rt: Runtime) -> Job | None:
    done = [j for j in rt.engine.list() if j.target == TARGET and j.state in TERMINAL]
    return max(done, key=lambda j: j.created_at, default=None)


def old_agent(job: Job) -> bool:
    """Whether a job failed only because the node's agent did not know the command yet:
    a self-update restarts the service first and the agent a moment later."""
    return any(AGENT_OLD in (s.error or "") for s in job.steps)


def waits_for_person(rt: Runtime, target: str, last: Job | None) -> bool | None:
    """After a failed job: True when it waits for a person, False when it is proposed
    again by itself (it met an agent from before an update, once within an hour), None
    when it is too early to try again."""
    if last is None or last.state not in ("failed", "rolled_back"):
        return False
    if not old_agent(last):
        return True
    now = datetime.now(UTC)
    if now - last.updated_at < RETRY_AFTER:
        return None
    earlier = [
        j for j in rt.engine.list()
        if j.target == target and j.id != last.id and old_agent(j)
        and now - j.updated_at < timedelta(hours=1)
    ]  # fmt: skip
    return bool(earlier)


def wanted(rt: Runtime) -> list[dict[str, Any]]:
    """A proposal when a node resolves the Directory's zone differently than it should.
    A failed job waits for a person; a declined one is not proposed again as it was."""
    if rt.demo:
        return []
    todo = steps(rt)
    if not todo:
        return []
    last = _last(rt)
    params = [s.params for s in todo]
    if last is not None and last.state == "rejected" and [s.params for s in last.steps] == params:
        return []
    failed = waits_for_person(rt, TARGET, last)
    if failed is None:
        return []
    return [{
        "target": TARGET, "key": TARGET, "ask": failed,
        "title": tr("Let the nodes resolve the Directory's names"),
        "reason": tr(
            "Names in the Directory's zone are asked at the Directory; all other names "
            "stay with the servers each node has"
        ),
        "steps": todo,
    }]  # fmt: skip


def describe(params: dict[str, Any]) -> str:
    if not params["zone"]:
        return tr("{node} no longer asks a Directory for names.", node=params["node"])
    return tr(
        "{node} asks {servers} for names in {zone}; other names as before.",
        node=params["node"],
        servers=", ".join(params["servers"]),
        zone=params["zone"],
    )


async def _apply(rt: Runtime, node_id: str, setting: dict[str, Any]) -> dict[str, Any]:
    try:
        runner = rt.runner_for(node_id)
    except ConnectionError as exc:
        raise JobError(
            tr("{node} cannot be reached: {reason}", node=node_id, reason=str(exc))
        ) from exc
    res = await runner.run(
        [OPSTEND, "resolver-apply"],
        input_data=json.dumps(setting).encode(),
        check=False,
        timeout=60,
    )
    if res.code != 0:
        raise JobError(
            tr(
                "The names could not be set on {node}: {reason}",
                node=node_id,
                reason=" ".join((res.stderr or res.stdout).split())[:200] or "–",
            )
        )
    try:
        out = json.loads(res.stdout)
    except ValueError:
        out = {}
    return out if isinstance(out, dict) else {}


def why(node_id: str, out: dict[str, Any]) -> str:
    """The reason a node found nothing, from its direct question to each server (an
    agent from before the probe sends none: then nothing is added)."""
    probes = [p for p in out.get("probes") or [] if isinstance(p, dict)]
    if not probes:
        return ""
    answers = {str(p.get("answer")) for p in probes}
    server = ", ".join(str(p.get("server")) for p in probes)
    if "addresses" in answers:
        text = tr(
            "The Directory answers {node} directly, but the node's own resolver ({backend}) "
            "did not ask it.",
            node=node_id,
            backend=str(out.get("backend") or "–"),
        )
    elif "refused" in answers:
        text = tr(
            "The Directory ({server}) refused to answer {node}: it does not count the node's "
            "address among its clients.",
            server=server,
            node=node_id,
        )
    elif "nxdomain" in answers:
        text = tr("The Directory ({server}) does not know that name.", server=server)
    elif answers <= {"silent", "unreachable"}:
        text = tr(
            "No answer reached {node} from {server}: check the node's route to the Directory "
            "(through the VPN hub) and the firewalls on the way.",
            node=node_id,
            server=server,
        )
    else:
        text = tr("The Directory ({server}) gave no usable answer.", server=server)
    return " " + text


async def _save(rt: Runtime, node_id: str, setting: dict[str, Any]) -> None:
    nodes = applied(rt)
    if setting["zone"]:
        nodes[node_id] = setting
    else:
        nodes.pop(node_id, None)
    await rt.write({"op": "put", "kind": directory.KIND, "id": APPLIED, "data": {"nodes": nodes}})


def _setting(params: dict[str, Any]) -> dict[str, Any]:
    return {k: params[k] for k in ("zone", "servers", "name")}


class Resolvers:
    name = ACTION
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(directory.KIND, APPLIED)]

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        if wanted_settings(self.rt).get(params["node"]) != _setting(params):
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        return describe(params)

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        node_id = params["node"]
        before = applied(self.rt).get(node_id, OFF)
        out = await _apply(self.rt, node_id, _setting(params))
        resolved = list(out.get("resolved") or [])
        # The Directory's own name lives only in its zone: it resolves only through it.
        # A node that cannot ask it would wait on every lookup; it is put back at once
        # (the engine rolls back only the steps before a failed one).
        if params["zone"] and not resolved:
            await _apply(self.rt, node_id, before)
            raise JobError(
                tr(
                    "{node} could not resolve {name} through the Directory; it was put back "
                    "as it was.",
                    node=node_id,
                    name=params["name"],
                )
                + why(node_id, out)
            )
        await _save(self.rt, node_id, _setting(params))
        return {"before": before, "resolved": resolved}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return applied(self.rt).get(params["node"], OFF) == _setting(params)

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        if "before" in result:
            await _apply(self.rt, params["node"], result["before"])
            await _save(self.rt, params["node"], result["before"])
