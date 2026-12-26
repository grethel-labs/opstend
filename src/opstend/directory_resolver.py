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

On a node without systemd-resolved, containers keep the DNS servers the node had before
the Directory (Podman's DNS would hand on the Directory's refusal of every other name).
The node says which (`containers` in its answer); they are kept per node beside what was
set (`containers`), and the networks OpsTend creates on that node's host later get them
(`container_dns`, `podman network create --dns`). A node with no other server: the job
says its containers cannot resolve public names. A node from before says nothing: its
networks are created as before. A node that resolved the zone before it could say is
asked once more after its update.
"""

from __future__ import annotations

import ipaddress
import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend import directory, directory_dns, directory_reach, i18n
from opstend.core.jobs import NOTE, TERMINAL, Context, Job, JobError, JobState, Step
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.vpn.manager import Access

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "directory.resolver"
TARGET = "system/directory-resolver"
FEATURE = "directory-resolver"
# The node says which DNS servers its containers keep (`containers` in its answer).
CONTAINERS_FEATURE = "directory-resolver-containers"
APPLIED = "resolvers"  # directory/resolvers: node id -> what was set
CONTAINERS = "containers"  # directory/resolvers: node id -> DNS servers its containers ask
OPSTEND = "/opt/opstend/current/bin/opstend"
OFF: dict[str, Any] = {"zone": "", "servers": [], "name": ""}
# What an agent from before an update says to a command it does not know yet.
AGENT_OLD = "opstend is not allowed through the agent"
RETRY_AFTER = timedelta(seconds=60)


def applied(rt: Runtime) -> dict[str, dict[str, Any]]:
    return dict((rt.store.get(directory.KIND, APPLIED) or {}).get("nodes") or {})


def container_dns(store: Store, host_id: str) -> list[str]:
    """The DNS servers containers on `host_id` ask (beside Podman's own names): the
    servers its node had before the Directory. Empty: Podman's default (the host's)."""
    node = next((n for n in store.list("node") if n.get("host_id") == host_id), None)
    if node is None:
        return []
    kept = (store.get(directory.KIND, APPLIED) or {}).get(CONTAINERS) or {}
    return list(kept.get(node["id"]) or [])


def _servers(out: dict[str, Any]) -> list[str] | None:
    """The servers a node's answer names for its containers, addresses only; None from a
    node that does not say (a version from before)."""
    containers = out.get("containers")
    if not isinstance(containers, dict):
        return None
    found: list[str] = []
    for s in containers.get("servers") or []:
        try:
            found.append(str(ipaddress.ip_address(str(s))))
        except ValueError:
            continue
    return found[:3]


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
    kept = (rt.store.get(directory.KIND, APPLIED) or {}).get(CONTAINERS) or {}
    # Set before the node said which servers its containers keep: once more.
    tell = {
        n["id"] for n in rt.store.list("node") if CONTAINERS_FEATURE in (n.get("features") or [])
    }
    out = []
    for node_id, want in sorted(wanted_settings(rt).items()):
        again = bool(want["zone"]) and node_id in tell and node_id not in kept
        if have.get(node_id, OFF) != want or again:
            out.append(Step(action=ACTION, params={"node": node_id, **want}))
    return out


def _last(rt: Runtime) -> Job | None:
    # A withdrawn job (a stale preview) changed nothing: the one before it counts.
    done = [
        j for j in rt.engine.list()
        if j.target == TARGET and j.state in TERMINAL and j.state != JobState.CANCELLED
    ]  # fmt: skip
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
            tr("{node} cannot be reached: {reason}", node=node_id, reason=i18n.said(exc))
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
        text += said(out.get("resolvectl"))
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


def said(view: object) -> str:
    """What systemd-resolved on the node said about the name, with its global protocols
    (DNS over TLS, DNSSEC); empty for a node that does not use it or does not say."""
    if not isinstance(view, dict):
        return ""
    query = str(view.get("query") or "").strip()
    status = view.get("status")
    lines = [str(x) for x in status] if isinstance(status, list) else []
    protocols = next(
        (
            x.removeprefix("Global: Protocols: ")
            for x in lines
            if x.startswith("Global: Protocols:")
        ),
        "–",
    )
    if not query and protocols == "–":
        return ""

    def glob(key: str) -> str:
        prefix = f"Global: {key}: "
        return next((x.removeprefix(prefix) for x in lines if x.startswith(prefix)), "") or "–"

    return " " + tr(
        "systemd-resolved says: {said} (its protocols: {protocols}; global servers: "
        "{servers}; global domains: {domains}).",
        said=query or "–",
        protocols=protocols,
        servers=glob("DNS Servers"),
        domains=glob("DNS Domain"),
    )


def containers_note(node_id: str, out: dict[str, Any]) -> str:
    """What the job says about the node's containers: no server to keep, or networks that
    did not take them. Empty when all is well, or the node does not say."""
    containers = out.get("containers")
    if not isinstance(containers, dict):
        return ""
    said = []
    if out.get("zone") and not _servers(out):
        said.append(
            tr(
                "Containers on {node} cannot resolve public names: the node has no DNS "
                "server besides the Directory.",
                node=node_id,
            )
        )
    failed = [str(n) for n in containers.get("failed") or []]
    if failed:
        said.append(
            tr(
                "These Podman networks on {node} did not take the DNS servers: {networks}.",
                node=node_id,
                networks=", ".join(failed)[:300],
            )
        )
    return " ".join(said)


async def _save(
    rt: Runtime, node_id: str, setting: dict[str, Any], out: dict[str, Any] | None = None
) -> None:
    record = dict(rt.store.get(directory.KIND, APPLIED) or {})
    nodes = dict(record.get("nodes") or {})
    kept = dict(record.get(CONTAINERS) or {})
    servers = _servers(out or {})
    if setting["zone"]:
        nodes[node_id] = setting
    else:
        nodes.pop(node_id, None)
    if setting["zone"]:
        kept[node_id] = servers or []  # also empty: the node was asked
    else:
        kept.pop(node_id, None)
    data: dict[str, Any] = {"nodes": nodes}
    if kept:
        data[CONTAINERS] = kept
    await rt.write({"op": "put", "kind": directory.KIND, "id": APPLIED, "data": data})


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
        await _save(self.rt, node_id, _setting(params), out)
        result: dict[str, Any] = {"before": before, "resolved": resolved}
        if isinstance(out.get("containers"), dict):
            result["containers"] = out["containers"]
        if note := containers_note(node_id, out):
            result[NOTE] = note
        return result

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return applied(self.rt).get(params["node"], OFF) == _setting(params)

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        if "before" in result:
            out = await _apply(self.rt, params["node"], result["before"])
            await _save(self.rt, params["node"], result["before"], out)
