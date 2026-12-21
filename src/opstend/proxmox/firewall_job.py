"""The Proxmox firewall as a job: `proxmox.firewall`.

One action sets what a `Change` says on one level of one Proxmox system - the datacenter,
a node, or a guest, also one OpsTend did not create. It is always a job with a preview:
the preview is the difference between what the level holds and what it would hold, line
by line, and a person approves it (only a person signed in to OpsTend; never the
automation and never an AI). Zorec and the API prepare it through `POST
/api/proxmox/{cluster}/firewall/jobs`; the job is the same.

Turning a firewall on for the first time is the one step that can cut OpsTend, the
person and the cluster off. Before it, the preview proves that what they need stays
reachable (`firewall_safe`), adding a few rules at the top of the datacenter's if it does
not. The change is then made with a deadline: OpsTend's agent on the host arms a timer
(`firewall_guard`) that puts the options back unless OpsTend, after the change, still
reaches the API and every machine it reached before, and says so. That does not depend
on OpsTend living: if OpsTend is cut off, the host takes the change back by itself.

For code that has its own approved job (the LXC backend, say) there is `egress_only`, a
guest that may only speak to the egress proxy and DNS, `step_for` to make it a step of
that job, and `apply_now` to do it at once.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import secrets
import time
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from opstend.adapters.proxmox import Proxmox, ProxmoxError
from opstend.core import machines
from opstend.core.jobs import NOTE, PERSON, Context, Job, JobError, Step
from opstend.core.models import Platform
from opstend.core.store import Store
from opstend.i18n import tr, trn
from opstend.proxmox import firewall, firewall_reach, firewall_watch
from opstend.proxmox import firewall_services as services
from opstend.proxmox.firewall import Level, Place
from opstend.proxmox.firewall_safe import Blocked, Needs, blocked_text, management_change, prove
from opstend.proxmox.firewall_write import (
    Change,
    ChangeError,
    Plan,
    apply,
    effective,
    make_plan,
    target_of,
)
from opstend.workloads.models import Workload
from opstend.workloads.plan import OPSTEND, published

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.proxmox.firewall")
ACTION = "proxmox.firewall"
GUARD_COMMAND = "proxmox-firewall"
DEADLINE = 300  # seconds OpsTend has to confirm a first enabling
FASTEST = 60  # the least a datacenter or node gets; a guest may have less
PROBE_SECONDS = 15


def target(cluster: str, change: Change) -> str:
    if change.scope == "cluster":
        return f"pve:{cluster}"
    return change.name if change.scope == "guest" else f"pve:{cluster}:node:{change.name}"


# -- what has to stay reachable -----------------------------------------------------------


def _ip(value: str) -> str | None:
    try:
        found = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    return None if found.is_loopback or found.is_unspecified else str(found)


def needs_for(
    rt: Runtime,
    cluster: str,
    people: list[str],
    why: dict[str, str] | None = None,
    named: list[str] | None = None,
) -> Needs:
    """Who must keep reaching the Proxmox hosts of `cluster`: the people (the address
    they work from now, and who reaches the hosts today - `why` says how - but no public
    address unless it is among the `named` ones, which a person asked for), OpsTend's own nodes, the Proxmox nodes themselves, and OpsTend's ports."""
    prefix = f"pve:{cluster}:node:"
    members = [
        h.get("address") for h in rt.store.list("host") if str(h.get("id")).startswith(prefix)
    ]
    nodes = [n.address for n in rt.fleet().nodes()]
    web = int(rt.config.listen.web.rpartition(":")[2] or 8443)
    vpn = rt.load_vpn()
    asked = {p for p in (_net(x) for x in named or []) if p}
    seen = {p for p in (_net(x) for x in people) if p} - asked
    left_out = {p for p in seen if firewall_reach.public(p)}
    found = [*sorted(asked), *sorted(seen - left_out)][:100]
    return Needs(
        people=sorted(found),
        why={k: v[:200] for k, v in (why or {}).items() if k in found},
        left_out=sorted(left_out)[:100],
        nodes=sorted({a for a in (_ip(str(x)) for x in nodes) if a}),
        members=sorted({a for a in (_ip(str(x)) for x in members) if a}),
        web_ports=sorted({web, 8443}),
        cluster_port=int(rt.config.listen.cluster.rpartition(":")[2]),
        vpn_port=(getattr(vpn, "listen_port", None) or 51820) if vpn is not None else None,
    )


async def reaching(rt: Runtime, cluster: str) -> dict[str, str]:
    """Who reaches the Proxmox hosts of `cluster` today (`firewall_reach`): network ->
    why. Asked of the agents on its nodes; what they cannot say is left out."""
    prefix = f"pve:{cluster}:node:"
    runners = []
    for doc in rt.store.list("host"):
        node = str(doc.get("id", ""))
        if not node.startswith(prefix):
            continue
        host = _host_of(rt.store, cluster, node.removeprefix(prefix))
        runner = rt.host_runner(host) if host else None
        if runner is not None:
            runners.append(runner)
    web = int(rt.config.listen.web.rpartition(":")[2] or 8443)
    found = await firewall_reach.reaching(
        rt,
        runners,
        web_ports={web, 8443},
        cluster_port=int(rt.config.listen.cluster.rpartition(":")[2]),
    )
    return {r.network: r.why for r in found}


def cluster_of(rt: Any, name: str) -> str:
    """The Proxmox system a name means: its cluster name, one of its nodes (by name or
    id), or - when OpsTend knows only one - that one. Raises `ChangeError` naming the
    systems there are."""
    rt.refresh_integrations()
    clusters = sorted(
        key.split(":")[1]
        for key in rt.integrations.compute
        if key.startswith("pve:") and key.count(":") == 2
    )
    wanted = name.strip()
    if wanted in clusters:
        return wanted
    for doc in rt.store.list("host"):
        host = str(doc.get("id") or "")
        parts = host.split(":")
        if len(parts) == 4 and parts[0] == "pve" and parts[2] == "node":
            if wanted.casefold() in (host.casefold(), parts[3].casefold()) or (
                wanted.casefold() == str(doc.get("name") or "").casefold()
            ):
                if parts[1] in clusters:
                    return parts[1]
    if len(clusters) == 1:
        return clusters[0]
    raise ChangeError(
        tr(
            "No Proxmox system is called {name}. There are: {names}.",
            name=wanted[:60],
            names=", ".join(clusters) or tr("none"),
        )
    )


def _net(value: str) -> str | None:
    try:
        return str(ipaddress.ip_network(value.strip(), strict=False))
    except ValueError:
        return None


# -- planning -------------------------------------------------------------------------------


@dataclass
class Resolved:
    place: Place
    change: Change  # with what the proof added
    current: Level
    plan: Plan
    added: bool  # management rules were added to the change
    nodes: list[str]  # every node of the cluster
    served: list[services.Service] = field(default_factory=list)  # what the hosts serve
    unread: list[str] = field(default_factory=list)  # nodes whose services could not be read
    needs: Needs | None = None  # what must stay reachable (a datacenter or node)


async def resources_of(pve: Proxmox) -> list[dict[str, Any]]:
    return [r for r in await pve.get("/cluster/resources") or [] if isinstance(r, dict)]


async def resolve(
    pve: Proxmox,
    params: dict[str, Any],
    served: list[services.Service] | None = None,
    unread: list[str] | None = None,
) -> Resolved:
    """The change as it will be made: the level read, the plan, and - where the firewall
    is (or becomes) on for a datacenter or node - the proof that management access stays
    open, adding the rules that make it so. Raises `ChangeError` when it cannot."""
    change = Change.model_validate(params["change"]).checked()
    resources = await resources_of(pve)
    nodes = sorted({str(r["node"]) for r in resources if r.get("type") == "node"})
    name = change.name if change.scope == "guest" else (change.name or "")
    place = (
        Place("cluster")
        if change.scope == "cluster"
        else firewall.place_of(resources, name, pve.cluster)
    )
    if place is None or place.kind != change.scope:
        raise ChangeError(tr("{name} is not known to this Proxmox system.", name=name))
    current = await firewall.read_level(pve, place)
    plan = make_plan(place, current, target_of(current, change))
    needs = Needs.model_validate(params["needs"]) if params.get("needs") else None
    served = services.choose(
        served or [], [services.ServiceChoice.model_validate(c) for c in params.get("services", [])]
    )
    if needs is not None:
        served = needs.other_services(served)
        needs = needs.model_copy(update={"services": served})
    added = False
    if needs is not None and place.kind != "guest" and not plan.empty:
        blocked = await _prove(pve, change, place, current, needs, nodes)
        if blocked and place.kind == "cluster":
            more = management_change(needs, current)
            change = change.model_copy(
                update={
                    "ipsets": {**change.ipsets, **more.ipsets},
                    "add_rules": [*more.add_rules, *change.add_rules],
                }
            )
            plan = make_plan(place, current, target_of(current, change))
            blocked = await _prove(pve, change, place, current, needs, nodes)
            added = True
        if blocked:
            raise ChangeError(
                tr(
                    "The firewall would cut off what OpsTend and you need: {what}. Name "
                    "the networks you work from, or change the rules.",
                    what=blocked_text(blocked),
                )
            )
    return Resolved(place, change, current, plan, added, nodes, served, unread or [], needs)


async def _prove(
    pve: Proxmox, change: Change, place: Place, current: Level, needs: Needs, nodes: list[str]
) -> list[Blocked]:
    """What the firewall would drop of `needs`, with `change` made. Nothing is dropped
    where the datacenter's firewall is not on afterwards."""
    if place.kind == "cluster":
        datacenter = target_of(current, change)
    else:
        datacenter = await firewall.read_level(pve, Place("cluster"))
    if not effective("cluster", datacenter.options):
        return []
    rules: dict[str, list[dict[str, Any]]] = {}
    on: set[str] = set()
    for node in nodes:
        own = Place("node", node)
        level = target_of(current, change) if place == own else await firewall.read_level(pve, own)
        rules[node] = level.rules
        if effective("node", level.options):
            on.add(node)
    return prove(needs, rules, datacenter, only=on)


def _who_keeps_access(needs: Needs) -> list[str]:
    """The preview's lines about management: whose networks keep it, and how to add one."""
    named = tr("named in this job, or where you work from now")
    why = {net: needs.why.get(net, named) for net in needs.people}
    why = {net: w for net, w in why.items() if not ipaddress.ip_network(net).is_loopback}
    people = [f"  {net}: {w}" for net, w in why.items() if not firewall_reach.only_attached(w)]
    hosts = [f"  {net}: {w}" for net, w in why.items() if firewall_reach.only_attached(w)]
    lines = (
        [tr("People keep management access (SSH, web interface) from:"), *people]
        if people
        else [tr("OpsTend knows no network that people reach the hosts from.")]
    )
    lines.append(
        tr(
            "From any other network, management is closed. To keep one open, name it in "
            "`management`, for example {example}.",
            example="10.50.0.0/16",
        )
    )
    if hosts:
        lines += [tr("The hosts' own networks keep it as well:"), *hosts]
    return lines


def describe(resolved: Resolved, cluster: str, deadline: int, guarded: bool) -> str:
    """The preview: where, what changes line by line, and what keeps it safe."""
    place, plan = resolved.place, resolved.plan
    where = {
        "cluster": tr("The Proxmox datacenter firewall of {cluster}", cluster=cluster),
        "node": tr("The firewall of the Proxmox node {node}", node=place.node),
        "guest": tr(
            "The firewall of {guest}", guest=f"{place.guest_type} {place.vmid} ({place.node})"
        ),
    }[place.kind]
    if plan.empty:
        return tr("{where} holds this already; nothing changes.", where=where)
    lines = [f"{where}:", *plan.lines]
    if resolved.needs is not None and (resolved.added or plan.enabling):
        lines += _who_keeps_access(resolved.needs)
    if resolved.added:
        lines.append(
            tr(
                "OpsTend adds rules at the top that keep the web interface (8006), SSH and "
                "its own ports open from the addresses it needs, so that nobody is cut off."
            )
        )
    if resolved.added and resolved.needs is not None and resolved.needs.left_out:
        lines.append(
            tr(
                "Public addresses people came from do not get management access by "
                "themselves: {addresses}. Who opens OpsTend under a public name still gets "
                "in; to keep an address open for the hosts, name it in `management`.",
                addresses=", ".join(resolved.needs.left_out),
            )
        )
    if plan.enabling and place.kind != "guest":
        lines += services.describe(resolved.served)
        if resolved.unread:
            lines.append(
                tr(
                    "OpsTend could not read what {nodes} serves (no agent that answers); "
                    "add rules for it yourself.",
                    nodes=", ".join(resolved.unread),
                )
            )
    if plan.enabling and place.kind != "guest":
        lines.append(tr("Everything else to the hosts is dropped."))
    if plan.enabling and place.kind != "guest" and guarded:
        lines.append(
            trn(
                "After turning it on, OpsTend watches for {seconds} second what the firewall "
                "drops (it logs dropped packets on the nodes for that time, then as before) "
                "and takes it all back as soon as a packet from the networks above, to an "
                "open service or to the VPN is dropped. No such drop only means that nobody "
                "who tried was cut off; it does not prove that every network gets through.",
                "After turning it on, OpsTend watches for {seconds} seconds what the firewall "
                "drops (it logs dropped packets on the nodes for that time, then as before) "
                "and takes it all back as soon as a packet from the networks above, to an "
                "open service or to the VPN is dropped. No such drop only means that nobody "
                "who tried was cut off; it does not prove that every network gets through.",
                by="seconds",
                seconds=firewall_watch.WATCH,
            )
        )
    if plan.enabling:
        lines.append(
            tr(
                "This turns the firewall on. The host's agent first sets a timer (seconds: "
                "{deadline}) that turns it off again by itself; OpsTend confirms only "
                "after it still reaches the Proxmox API and every machine it reached before.",
                deadline=deadline,
            )
            if guarded
            else tr(
                "This turns the firewall on. There is no OpsTend agent on this host, so it "
                "cannot be taken back by itself: OpsTend checks afterwards and turns it off "
                "again if it lost a machine."
            )
        )
    return "\n".join(lines)


# -- the action -------------------------------------------------------------------------------


def _host_of(store: Store, cluster: str, node: str) -> str | None:
    """The Linux host OpsTend manages on a Proxmox node (the same machine, `core.machines`
    pairs them; else the same address)."""
    docs = store.list("host")
    paired = machines.pairs(docs).get(f"pve:{cluster}:node:{node}")
    if paired:
        return paired
    doc = store.get("host", f"pve:{cluster}:node:{node}") or {}
    for h in docs:
        if h.get("platform") == Platform.LINUX and h.get("address") == doc.get("address"):
            return str(h["id"])
    return None


def _address_of(store: Store, cluster: str, node: str) -> str:
    doc = store.get("host", f"pve:{cluster}:node:{node}") or {}
    return str(doc.get("address") or "")


async def host_services(rt: Runtime, cluster: str, node: str) -> list[services.Service] | None:
    """What one Proxmox node serves, as its Linux twin's agent reports it (the merged
    machine of `core.machines`: the same address), plus the ports OpsTend's own
    workloads publish on it. None: the node has no agent that answers."""
    host_id = _host_of(rt.store, cluster, node)
    runner = rt.host_runner(host_id) if host_id else None
    if runner is None or host_id is None:
        return None
    try:
        listeners, interfaces, default_dev = await services.read_host(runner)
    except (OSError, TimeoutError) as exc:
        log.info("could not read what %s serves: %s", node, exc)
        return None
    return services.derive(
        listeners,
        interfaces,
        default_dev,
        _address_of(rt.store, cluster, node),
        workloads=_published(rt, host_id),
    )


def _published(rt: Runtime, host_id: str) -> list[tuple[str, int, str]]:
    """(name, port, protocol) of what OpsTend's workloads on this host publish for the LAN
    or the internet - whether they run at this moment or not."""
    out = []
    for doc in rt.store.list("workload"):
        if doc.get("host_id") != host_id:
            continue
        try:
            w = Workload.model_validate(doc)
        except ValueError:
            continue
        out += [(w.name, port, proto) for port, proto in published(w)]
    return out


def deadline_of(params: dict[str, Any], kind: str) -> int:
    """The host's timer: for a datacenter or node long enough for the watch as well."""
    asked = Change.model_validate(params["change"]).deadline
    seconds = DEADLINE if asked is None else asked
    least = max(FASTEST, firewall_watch.WATCH + FASTEST) if kind != "guest" else 30
    return max(seconds, least) if seconds else 0


class FirewallWrite:
    """Set what a `Change` says on one level of the Proxmox firewall."""

    name = ACTION
    category = "network"
    # Made but not confirmed by the readback: taken back by the engine (`Engine._steps`).
    take_back_unconfirmed = True
    watch_seconds = firewall_watch.WATCH
    poll_seconds = firewall_watch.POLL

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    # The Proxmox client: OpsTend's own, and a fresh one to prove the way is open.
    def _pve(self, params: dict[str, Any]) -> Proxmox:
        found = self.rt.proxmox_adapter(str(params["cluster"]))
        if not isinstance(found, Proxmox):
            raise JobError(tr("OpsTend has no connection to this Proxmox system."))
        return found

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return params

    async def _resolve(self, params: dict[str, Any]) -> Resolved:
        try:
            pve = self._pve(params)
            served: list[services.Service] | None = None
            unread: list[str] = []
            change = Change.model_validate(params["change"])
            if params.get("needs") and change.scope != "guest" and "enable" in change.options:
                served, unread = await self._served(params, pve, change)
            return await resolve(pve, params, served, unread)
        except ChangeError as exc:
            raise JobError(str(exc)) from exc
        except (ProxmoxError, OSError) as exc:
            raise JobError(
                tr("The Proxmox firewall could not be read: {reason}", reason=str(exc)[:200])
            ) from exc

    async def _served(
        self, params: dict[str, Any], pve: Proxmox, change: Change
    ) -> tuple[list[services.Service], list[str]]:
        """What the hosts of the change serve (every node of the cluster for the
        datacenter), read from each host's agent. A node without an agent is named."""
        cluster = str(params["cluster"])
        nodes = (
            [change.name]
            if change.scope == "node"
            else sorted(
                {str(r["node"]) for r in await resources_of(pve) if r.get("type") == "node"}
            )
        )
        found: list[list[services.Service]] = []
        unread: list[str] = []
        for node in nodes:
            got = await host_services(self.rt, cluster, node)
            if got is None:
                unread.append(node)
            else:
                found.append(got)
        return services.union(found), unread

    def _agent(self, params: dict[str, Any], resolved: Resolved) -> Any:
        """The runner of the host agent that arms the way back, or None. A datacenter
        change can be taken back from any node of the cluster."""
        cluster = str(params["cluster"])
        nodes = [resolved.place.node] if resolved.place.node else resolved.nodes
        for node in nodes:
            host = _host_of(self.rt.store, cluster, node)
            runner = self.rt.host_runner(host) if host else None
            if runner is not None:
                return runner
        return None

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        resolved = await self._resolve(params)
        deadline = deadline_of(params, resolved.place.kind)
        guarded = self._agent(params, resolved) is not None and deadline > 0
        if resolved.plan.enabling and resolved.place.kind != "guest" and not guarded:
            raise JobError(
                tr(
                    "The first enabling of a datacenter or node firewall needs OpsTend's "
                    "agent on a node of this Proxmox system, to take it back by itself."
                )
            )
        return describe(resolved, str(params["cluster"]), deadline, guarded)

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        resolved = await self._resolve(params)
        if resolved.plan.empty:  # made already (by a person, or by an earlier run)
            return {"skipped": tr("The firewall holds this already.")}
        step = next((s for s in ctx.job.steps if s.action == ACTION and s.params == params), None)
        if step is not None and step.effect:
            deadline = deadline_of(params, resolved.place.kind)
            agent = self._agent(params, resolved)
            if (
                describe(
                    resolved, str(params["cluster"]), deadline, agent is not None and deadline > 0
                )
                != step.effect
            ):
                raise JobError(tr("The firewall changed after the preview. Create a new preview."))
        plan = resolved.plan
        pve = self._pve(params)
        before = {"options": resolved.current.options, "rules": resolved.current.rules}
        result: dict[str, Any] = {
            "before": before,
            "where": asdict(resolved.place),
            "change": resolved.change.model_dump(mode="json", exclude_defaults=True),
        }
        try:
            await apply(pve, plan.ops)
            if plan.enable:
                result["guard"], watched = await self._enable(params, resolved, pve)
                if watched:
                    result["watch"] = watched
                    result[NOTE] = watched["note"]
        except Exception as exc:
            await self._undo(pve, resolved)
            raise JobError(
                tr("The firewall change was taken back: {reason}", reason=str(exc)[:300])
            ) from exc
        return result

    async def _enable(
        self, params: dict[str, Any], resolved: Resolved, pve: Proxmox
    ) -> tuple[str, dict[str, Any]]:
        """The first enabling, with the host's timer armed first, OpsTend's check and the
        watch of what the firewall drops after. Raises (and takes it back) when OpsTend
        lost anything or somebody who must get through was dropped."""
        place = resolved.place
        watched = place.kind != "guest" and resolved.needs is not None
        nodes = [place.node] if place.node else resolved.nodes
        logs = await self._log_on(pve, nodes) if watched else {}
        try:
            return await self._enable_watched(params, resolved, pve, watched)
        finally:
            await self._log_back(pve, logs)

    async def _log_on(self, pve: Proxmox, nodes: list[str]) -> dict[str, str | None]:
        """Log what the nodes' firewalls drop, for the watch: node -> what it was."""
        was: dict[str, str | None] = {}
        for node in nodes:
            options = (await firewall.read_level(pve, Place("node", node))).options
            before = options.get("log_level_in")
            if before in (None, "", "nolog"):
                was[node] = before
                await pve.put(f"/nodes/{node}/firewall/options", log_level_in="info")
        return was

    async def _log_back(self, pve: Proxmox, was: dict[str, str | None]) -> None:
        """Put the nodes' logging back as it was, also when the job failed. A node that
        cannot be reached keeps logging, which is harmless; it is said in OpsTend's log."""
        for node, before in was.items():
            try:
                if before:
                    await pve.put(f"/nodes/{node}/firewall/options", log_level_in=before)
                else:
                    await pve.put(f"/nodes/{node}/firewall/options", delete="log_level_in")
            except Exception as exc:
                log.warning("the firewall log of %s stays on: %s", node, exc)

    async def _enable_watched(
        self, params: dict[str, Any], resolved: Resolved, pve: Proxmox, watched: bool
    ) -> tuple[str, dict[str, Any]]:
        plan, place = resolved.plan, resolved.place
        deadline = deadline_of(params, place.kind)
        runner = self._agent(params, resolved) if deadline else None
        if runner is None and place.kind != "guest":
            raise JobError(tr("OpsTend's agent on this Proxmox system does not answer."))
        before = await self._probe(pve, resolved.served)
        connected = await self._connections(runner) if watched else ""
        guard_id = secrets.token_hex(6)
        restore = {k: was for k, (was, _now) in plan.options.items()}
        if runner is not None:
            await self._guard(runner, "arm", guard_id, deadline, resolved, restore)
        since = time.time() - 1
        seen: dict[str, Any] = {}
        try:
            await apply(pve, plan.enable)
            after = await self._probe(pve, resolved.served)
            lost = sorted(before - after)
            if lost:
                raise JobError(
                    tr(
                        "OpsTend lost contact with {machines} after turning the firewall on.",
                        machines=", ".join(lost[:5]),
                    )
                )
            if not effective(place.kind, (await firewall.read_level(pve, place)).options):
                raise JobError(tr("The firewall did not turn on."))
            # The readback before the host's timer is let go: confirmed and then found
            # half made, the firewall stayed on once and cut people off.
            if not await self._holds(pve, params, resolved):
                raise JobError(tr("Proxmox does not hold what was written."))
            if watched and runner is not None and resolved.needs is not None:
                seen = await self._watch(runner, guard_id, resolved, since, connected)
        except Exception:
            if runner is not None:
                # If this fails too, the host's timer still takes it back.
                try:
                    await self._guard(runner, "restore", guard_id, deadline, resolved, restore)
                except Exception as exc:
                    log.warning("the way back could not be used at once: %s", exc)
            raise
        if runner is not None:
            answer = await self._guard(runner, "confirm", guard_id, deadline, resolved, restore)
            if answer.get("state") != "confirmed":
                raise JobError(
                    tr("The host had already taken the change back: {state}.", state=str(answer))
                )
        return ("confirmed" if runner is not None else "unguarded"), seen

    async def _connections(self, runner: Any) -> str:
        try:
            answer = await runner.run(firewall_reach.CONNECTIONS, check=False, timeout=20)
        except (OSError, TimeoutError) as exc:
            log.info("could not list the connections: %s", exc)
            return ""
        return str(answer.stdout) if answer.code == 0 else ""

    async def _watch(
        self, runner: Any, guard_id: str, resolved: Resolved, since: float, connected: str
    ) -> dict[str, Any]:
        """Watch what the firewall drops for `watch_seconds`; raise at the first drop of
        what must get through. Returns what was seen, for the result."""
        needs, served = resolved.needs or Needs(), resolved.served
        end = time.monotonic() + self.watch_seconds
        came: set[str] = set()
        drops: list[dict[str, Any]] = []
        while True:
            answer = await self._guard(runner, "drops", guard_id, 0, resolved, {}, since=since)
            drops = [d for d in answer.get("drops") or [] if isinstance(d, dict)]
            cut = firewall_watch.unintended(drops, needs, served)
            if cut:
                raise JobError(
                    tr(
                        "The firewall dropped what must get through: {what}.",
                        what=firewall_watch.drops_text(cut),
                    )
                )
            came |= firewall_watch.came_from(
                connected, await self._connections(runner), needs, served
            )
            left = end - time.monotonic()
            if left <= 0:
                break
            await asyncio.sleep(min(self.poll_seconds, left))
        networks = ", ".join(sorted(came)) or tr("none")
        note = trn(
            "Watched for {seconds} seconds: {count} packet dropped as the change wanted, "
            "none that must get through. New connections came from: {networks}. This does "
            "not prove that every network gets through, only that nobody who tried was cut "
            "off.",
            "Watched for {seconds} seconds: {count} packets dropped as the change wanted, "
            "none that must get through. New connections came from: {networks}. This does "
            "not prove that every network gets through, only that nobody who tried was cut "
            "off.",
            seconds=self.watch_seconds,
            count=len(drops),
            networks=networks,
        )
        return {
            "seconds": self.watch_seconds,
            "dropped": len(drops),
            "cut_off": [],
            "came_from": sorted(came),
            "note": note,
        }

    async def _guard(
        self,
        runner: Any,
        op: str,
        id_: str,
        seconds: int,
        resolved: Resolved,
        restore: dict[str, str | None],
        since: float = 0.0,
    ) -> dict[str, Any]:
        place = resolved.place
        body: dict[str, Any] = {"op": op, "id": id_}
        if op == "drops":
            body["since"] = since
        if op == "arm":
            body |= {
                "seconds": seconds,
                "where": {
                    "kind": place.kind, "node": place.node, "vmid": place.vmid,
                    "guest_type": place.guest_type,
                },
                "restore": restore,
            }  # fmt: skip
        answer = await runner.run(
            [OPSTEND, GUARD_COMMAND], check=False, input_data=json.dumps(body).encode(), timeout=60
        )
        if answer.code != 0:
            raise JobError(
                tr(
                    "The host's agent could not use its timer: {reason}",
                    reason=(answer.stderr.strip().splitlines() or ["?"])[-1][:200],
                )
            )
        found = json.loads(answer.stdout or "{}")
        return found if isinstance(found, dict) else {}

    async def _probe(self, pve: Proxmox, served: list[services.Service] | None = None) -> set[str]:
        """What OpsTend reaches now, with new connections (an open one would carry on
        through a firewall that drops new ones): every URL of the Proxmox system, every
        host agent, and every service port the hosts serve (a TCP connection; a real DNS
        query for port 53 over UDP)."""
        found: set[str] = set()

        async def api(url: str) -> None:
            fresh = pve.fresh(url)
            try:
                async with asyncio.timeout(PROBE_SECONDS):
                    await fresh.get("/version")
                found.add(f"proxmox {url}")
            except Exception as exc:  # not reached: it is not in the set
                log.info("no new connection to %s: %s", url, type(exc).__name__)
            finally:
                await fresh.close()

        async def agent(host_id: str, runner: Any) -> None:
            try:
                answer = await runner.run(
                    ["cat", "/proc/loadavg"], check=False, timeout=PROBE_SECONDS
                )
                if answer.code == 0:
                    found.add(f"host {host_id}")
            except Exception as exc:
                log.info("no answer from host %s: %s", host_id, type(exc).__name__)

        async def ports() -> None:
            found.update(await services.probe(served or [], PROBE_SECONDS))

        jobs = [*(api(u) for u in pve.urls), ports()]
        for host_id in list(self.rt.machines):
            runner = self.rt.host_runner(host_id)
            if runner is not None:
                jobs.append(agent(host_id, runner))
        await asyncio.gather(*jobs)
        return found

    async def _undo(self, pve: Proxmox, resolved: Resolved) -> None:
        """Put the level back as it was read (best effort: a failure to reach Proxmox
        leaves the host's own timer to do it)."""
        try:
            now = await firewall.read_level(pve, resolved.place)
            back = make_plan(resolved.place, now, resolved.current)
            await apply(pve, [*back.ops, *back.enable])
        except Exception as exc:
            log.warning("the firewall could not be put back at once: %s", exc)

    async def _holds(self, pve: Proxmox, params: dict[str, Any], resolved: Resolved) -> bool:
        made = {
            "cluster": params["cluster"],
            "change": resolved.change.model_dump(mode="json", exclude_defaults=True),
        }
        return (await resolve(pve, made)).plan.empty

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        """Read the level back: nothing is left to do for what was made."""
        made = {"cluster": params["cluster"], "change": result["change"]}
        resolved = await resolve(self._pve(params), made)
        return resolved.plan.empty

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        before = result.get("before")
        if not before:
            return
        pve = self._pve(params)
        place = Place(**result["where"])
        now = await firewall.read_level(pve, place)
        was = Level(
            dict(before["options"]), list(before["rules"]), now.aliases, now.ipsets, now.groups
        )
        back = make_plan(place, now, was)
        await apply(pve, [*back.ops, *back.enable])


# -- making the job -----------------------------------------------------------------------------


def params_of(cluster: str, change: Change, needs: Needs | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {
        "cluster": cluster,
        "change": change.model_dump(mode="json", exclude_defaults=True),
    }
    if needs is not None:
        params["needs"] = needs.model_dump(mode="json", exclude_defaults=True)
    return params


def step_for(cluster: str, change: Change, *, person: bool = True) -> Step:
    """The step of a job that makes `change`. `person`: only a person may approve the
    job (the default). Code that carries its own job, which its own approval covers,
    passes `person=False`."""
    params = params_of(cluster, change.checked())
    if person:
        params[PERSON] = True
    return Step(action=ACTION, params=params)


def build(
    rt: Runtime,
    cluster: str,
    change: Change,
    user: str,
    people: list[str],
    reach: dict[str, str] | None = None,
) -> Job:
    """The job for `change`, to be previewed. `people`: the addresses and networks of
    the person (what must stay open when the firewall comes on); `reach`: who else
    reaches the hosts today, and how (`reaching`)."""
    change = change.checked()
    reach = reach or {}
    needs = (
        needs_for(rt, cluster, [*people, *reach], reach, change.management)
        if change.scope != "guest"
        else None
    )
    choices = [c.model_dump(mode="json", exclude_defaults=True) for c in change.services]
    change = change.model_copy(update={"management": [], "services": []})
    params = params_of(cluster, change, needs)
    if choices:
        params["services"] = choices
    params[PERSON] = True
    name = {
        "cluster": tr("Change the Proxmox datacenter firewall"),
        "node": tr("Change the firewall of the Proxmox node {node}", node=change.name),
        "guest": tr("Change the firewall of {guest}", guest=change.name),
    }[change.scope]
    return Job(
        title=name,
        category="network",
        target=target(cluster, change),
        requested_by=user,
        reason=tr(
            "Proxmox firewall rules are set by OpsTend, always after you approved the preview."
        ),
        steps=[Step(action=ACTION, params=params)],
    )


# -- for workloads ------------------------------------------------------------------------------


def egress_only(
    guest: str,
    proxy: str,
    *,
    proxy_port: int | None = None,
    dns: list[str] | None = None,
    inbound: list[dict[str, Any]] | None = None,
    dhcp: bool = False,
) -> Change:
    """A guest that may speak only to the egress proxy (an address, a network or an
    alias; `proxy_port` narrows it to one port) and to DNS, and receives only what
    `inbound` rules name (rules of the type `in`). Everything else is dropped, in both
    directions; answers to what the guest was asked are let through by Proxmox itself.
    The guest's network card needs `firewall=1`, and the datacenter's firewall must be on
    for the rules to apply (`firewall` findings say when it is not)."""
    rules: list[dict[str, Any]] = [{**r, "type": "in"} for r in inbound or []]
    out: dict[str, Any] = {
        "type": "out",
        "action": "ACCEPT",
        "dest": proxy,
        "comment": "OpsTend: egress proxy",
    }
    if proxy_port:
        out |= {"proto": "tcp", "dport": str(proxy_port)}
    rules.append(out)
    for server in dns or []:
        for proto in ("udp", "tcp"):
            rules.append(
                {
                    "type": "out", "action": "ACCEPT", "dest": server, "proto": proto,
                    "dport": "53", "comment": "OpsTend: DNS",
                }
            )  # fmt: skip
    options: dict[str, str | int | bool | None] = {
        "enable": 1, "policy_in": "DROP", "policy_out": "DROP", "dhcp": 1 if dhcp else 0,
    }  # fmt: skip
    return Change(scope="guest", name=guest, options=options, rules=rules)


async def apply_now(pve: Proxmox, change: Change) -> Plan:
    """Make `change` at once, without a job of its own: for code whose own job was
    approved with the preview of this change in it (`step_for` shows the effect). Idempotent;
    returns what was done (empty: nothing). The first enabling of a datacenter or node
    firewall is never made this way."""
    change = change.checked()
    resolved = await resolve(pve, params_of(pve.cluster, change))
    if resolved.plan.enabling and resolved.place.kind != "guest":
        raise JobError(tr("Turning on a datacenter or node firewall needs a job with a deadline."))
    await apply(pve, [*resolved.plan.ops, *resolved.plan.enable])
    return resolved.plan
