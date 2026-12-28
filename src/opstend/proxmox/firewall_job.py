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
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from opstend import i18n
from opstend.adapters.proxmox import Proxmox, ProxmoxError
from opstend.core import machines
from opstend.core.jobs import NOTE, PERSON, Context, Job, JobError, Step, TookBack
from opstend.core.models import Platform
from opstend.core.store import Store
from opstend.i18n import as_said, joined, tr, trn
from opstend.proxmox import (
    firewall,
    firewall_access,
    firewall_confirm,
    firewall_left,
    firewall_named,
    firewall_reach,
    firewall_watch,
)
from opstend.proxmox import firewall_services as services
from opstend.proxmox.firewall import Level, Place
from opstend.proxmox.firewall_safe import (
    IPSET,
    Blocked,
    Needs,
    blocked_text,
    management_change,
    prove,
)
from opstend.proxmox.firewall_write import (
    Change,
    ChangeError,
    Plan,
    apply,
    bare,
    effective,
    elsewhere,
    make_plan,
    network,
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
    removed: list[str] | None = None,
    asking: list[str] | None = None,
) -> Needs:
    """Who must keep reaching the Proxmox hosts of `cluster`: the people (the address
    they work from now - `asking` -, and who reaches the hosts today - `why` says how - but
    no public address unless it is among the `named` ones, which a person asked for, and
    nothing in the `removed` networks), OpsTend's own nodes, the Proxmox nodes themselves,
    and OpsTend's ports."""
    prefix = f"pve:{cluster}:node:"
    members = [
        h.get("address") for h in rt.store.list("host") if str(h.get("id")).startswith(prefix)
    ]
    nodes = [n.address for n in rt.fleet().nodes()]
    web = int(rt.config.listen.web.rpartition(":")[2] or 8443)
    vpn = rt.load_vpn()
    asked = {p for p in (_net(x) for x in named or []) if p}
    seen = {p for p in (_net(x) for x in people) if p} - asked
    gone = {p for p in (_net(x) for x in removed or []) if p} - asked
    seen = {p for p in seen if not firewall_access.inside(p, gone)}
    left_out = {p for p in seen if firewall_reach.public(p)}
    here = {p for p in (_net(x) for x in asking or []) if p}
    found = [*sorted(asked), *sorted(seen - left_out)][:100]
    return Needs(
        people=sorted(found),
        why={k: v[:200] for k, v in (why or {}).items() if k in found or k in gone},
        left_out=sorted(left_out)[:100],
        named=sorted(asked),
        removed=sorted(gone),
        asking=sorted(p for p in here if not ipaddress.ip_network(p).is_loopback)[:10],
        nodes=sorted({a for a in (_ip(str(x)) for x in nodes) if a}),
        members=sorted({a for a in (_ip(str(x)) for x in members) if a}),
        web_ports=sorted({web, 8443}),
        cluster_port=int(rt.config.listen.cluster.rpartition(":")[2]),
        vpn_port=(getattr(vpn, "listen_port", None) or 51820) if vpn is not None else None,
    )


async def reaching(rt: Runtime, cluster: str) -> tuple[list[firewall_reach.Reach], list[str]]:
    """Who reaches the Proxmox hosts of `cluster` today (`firewall_reach`). Asked of the
    agents on its nodes; what they cannot say is left out. And the nodes of OpsTend that
    did not say who signed in on them."""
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
    signed_in, unheard = await firewall_reach.sign_ins(rt)
    reach = await firewall_reach.reaching(
        rt,
        runners,
        web_ports={web, 8443},
        cluster_port=int(rt.config.listen.cluster.rpartition(":")[2]),
        signed_in=signed_in,
    )
    return reach, unheard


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
    # The management list (`firewall_access`): what it holds and lets in after the change,
    # and - the firewall being on or off already - what the change adds and takes out.
    kept: list[str] = field(default_factory=list)
    gained: list[str] = field(default_factory=list)
    lost: list[str] = field(default_factory=list)
    still: dict[str, str] = field(default_factory=dict)  # taken out, but gets in through this
    on: bool = False  # the datacenter's firewall, after the change
    # What is kept about who named a network (`firewall_named`), and the sign-ins of the job.
    records: dict[str, dict[str, Any]] = field(default_factory=dict)
    signed: dict[str, str] = field(default_factory=dict)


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
    found = Resolved(place, change, current, plan, False, nodes, served, unread or [], needs)
    if needs is not None and place.kind == "cluster":
        await _keep_access(pve, found, needs)
    elif needs is not None and place.kind == "node":
        datacenter = await firewall.read_level(pve, Place("cluster"))
        found.on = effective("cluster", datacenter.options)
        found.kept = firewall_access.members(datacenter)
        if not plan.empty and (blocked := await _newly_blocked(pve, found, needs)):
            raise ChangeError(
                tr(
                    "The firewall would cut off what OpsTend and you need: {what}. A node takes "
                    "its networks from the datacenter: add them there first (Systems → Proxmox "
                    "clusters, “Who keeps access”), or change the rules.",
                    what=blocked_text(blocked),
                )
            )
        if any(firewall_access.inside(n, found.kept) is None for n in needs.named):
            raise elsewhere()
    return found


async def _keep_access(pve: Proxmox, found: Resolved, needs: Needs) -> None:
    """Make the datacenter change keep management access: take out of the list what the
    person took out, add what they named, and add what the change would cut off. Changes
    `found`; raises `ChangeError` when somebody who is needed would be cut off."""
    current, change = found.current, found.change
    was = firewall_access.members(current)
    if needs.removed:
        absent = [n for n in needs.removed if n not in was]
        if absent and effective("cluster", current.options):
            raise ChangeError(
                tr(
                    "{network} is not in the list of networks that keep access.",
                    network=", ".join(absent),
                )
            )
        if IPSET in current.ipsets:
            left = firewall_access.without(current, needs.removed)
            change = change.model_copy(update={"ipsets": {**change.ipsets, IPSET: left}})
    found.change = change
    target = target_of(current, change)
    found.plan = make_plan(found.place, current, target)
    found.on = effective("cluster", target.options)
    missing = [n for n in needs.named if n not in firewall_access.members(target)]
    if found.plan.empty and not missing:
        found.kept = was
        return
    if needs.removed:
        await _refuse_cutting_off(pve, found, needs)
    blocked = await _newly_blocked(pve, found, needs)
    # A node whose own firewall is off drops nothing now, but may be turned on later: the
    # list is there for it already.
    later = found.plan.enabling and await _prove(
        pve, change, found.place, current, needs, found.nodes, every=True
    )
    if (blocked or missing or later) and found.on:
        cut = {b.source for b in blocked}
        all_ = found.plan.enabling and bool(blocked or later)
        people = [p for p in needs.people if all_ or p in needs.named or p in cut]
        more = management_change(needs.model_copy(update={"people": people}), target)
        change = change.model_copy(
            update={
                "ipsets": {**change.ipsets, **more.ipsets},
                "add_rules": [*more.add_rules, *change.add_rules],
            }
        )
    elif missing:  # off: only the list, for when the firewall comes on
        entries = firewall_access.without(target, [])
        change = change.model_copy(update={"ipsets": {**change.ipsets, IPSET: entries + missing}})
    found.change = change
    made = target_of(current, change)
    found.plan = make_plan(found.place, current, made)
    found.added = made.rules != target.rules
    if blocked and (blocked := await _newly_blocked(pve, found, needs)):
        raise ChangeError(
            tr(
                "The firewall would cut off what OpsTend and you need: {what}. Name "
                "the networks you work from, or change the rules.",
                what=blocked_text(blocked),
            )
        )
    now = firewall_access.members(made)
    closed = await _closed(pve, found, needs, [*now, *needs.removed])
    found.kept = [n for n in now if n not in closed]
    found.gained = [n for n in now if n not in was and n in needs.people]
    found.lost = [n for n in was if n not in now]
    if found.on:
        found.still = {
            n: firewall_access.inside(n, now) or "" for n in found.lost if n not in closed
        }


async def _refuse_cutting_off(pve: Proxmox, found: Resolved, needs: Needs) -> None:
    """The person may not take out the network they work from, nor one OpsTend needs."""
    asked = needs.model_copy(update={"people": sorted({*needs.people, *needs.asking})})
    needed = {*needs.nodes, *needs.members}
    for b in await _newly_blocked(pve, found, asked):
        if (b.source in needs.asking or b.source in needed) and firewall_access.inside(
            b.source, needs.removed
        ):
            raise ChangeError(
                firewall_access.cannot_leave(b.source, needs.removed, b.source in needed)
            )


async def _newly_blocked(pve: Proxmox, found: Resolved, needs: Needs) -> list[Blocked]:
    """What the change would drop of `needs`. A person's network that does not get through
    today counts only when it is named in the job: the firewall being on, nobody comes in
    without a person saying so."""
    place, current = found.place, found.current
    after = await _prove(pve, found.change, place, current, needs, found.nodes)
    if not after:
        return []
    same = Change(scope=place.kind, name=found.change.name)
    before = {
        (b.node, b.source, b.proto, b.ports)
        for b in await _prove(pve, same, place, current, needs, found.nodes)
    }
    people = set(needs.people) - {*needs.named, *needs.nodes, *needs.members}
    return [
        b
        for b in after
        if b.source not in people or (b.node, b.source, b.proto, b.ports) not in before
    ]


async def _closed(pve: Proxmox, found: Resolved, needs: Needs, networks: list[str]) -> set[str]:
    """Which of `networks` do not get to SSH and the web interface after the change."""
    closed: set[str] = set()
    for i in range(0, len(networks), 100):  # as many as `Needs` takes
        asked = Needs(people=networks[i : i + 100], members=needs.members)
        blocked = await _prove(pve, found.change, found.place, found.current, asked, found.nodes)
        closed |= {b.source for b in blocked if b.ports in ("22", "8006")}
    return closed & set(networks)


async def _prove(
    pve: Proxmox,
    change: Change,
    place: Place,
    current: Level,
    needs: Needs,
    nodes: list[str],
    *,
    every: bool = False,
) -> list[Blocked]:
    """What the firewall would drop of `needs`, with `change` made. Nothing is dropped
    where the datacenter's firewall is not on afterwards, nor on a node whose own is off
    (`every`: as if it were on)."""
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
    return prove(needs, rules, datacenter, only=None if every else on)


def _why(resolved: Resolved) -> dict[str, str]:
    """Why each network of the list, and each the change touches, is there."""
    needs = resolved.needs
    if needs is None:
        return {}
    named = {bare(n) for n in needs.named}
    # What the list held as the job found it: only that "was there already".
    before = (
        firewall_access.members(resolved.current)
        if resolved.place.kind == "cluster"
        else resolved.kept
    )
    was = {bare(n) for n in before}
    out = {}
    for net in dict.fromkeys([*needs.people, *resolved.kept, *resolved.lost, *resolved.gained]):
        now = needs.why.get(net, "")
        if bare(net) in was:
            record = resolved.records.get(bare(net))
            signed = resolved.signed.get(net)
            out[net] = firewall_named.reason(net, now, record, signed, bare(net) in named)
    return out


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
    if resolved.needs is not None and plan.enabling:
        lines += firewall_access.describe_enabling(resolved.needs, resolved.kept, _why(resolved))
        if place.kind == "node" and resolved.on:
            lines += firewall_access.describe_node(resolved.kept)
    elif resolved.needs is not None and (resolved.gained or resolved.lost):
        lines += firewall_access.describe_change(
            resolved.needs, resolved.gained, resolved.lost, resolved.still, _why(resolved)
        )
        if not resolved.on:
            lines.append(tr("The datacenter firewall is off: this counts once it is on."))
    if resolved.added:
        lines.append(
            tr(
                "OpsTend adds rules at the top that keep the web interface (8006), SSH and "
                "its own ports open from the addresses it needs, so that nobody is cut off."
            )
        )
    left_out = firewall_access.left_out(resolved.needs, resolved.kept) if resolved.needs else []
    if plan.enabling and left_out:
        lines.append(
            tr(
                "Public addresses people came from do not get management access by "
                "themselves: {addresses}. Who opens OpsTend under a public name still gets "
                "in; to keep an address open for the hosts, add it under Systems → Proxmox "
                "clusters, “Who keeps access”.",
                addresses=", ".join(left_out),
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
    if plan.enabling and guarded and resolved.change.confirm == "person":
        lines.append(
            trn(
                "This turns the firewall on. The host's agent first sets a timer ({count} minute) "
                "that turns it off again by itself. OpsTend checks that it still reaches "
                "everything, and then waits for you: open SSH and the web interface of the "
                "hosts from your place and press “I can get in” under Systems → Proxmox "
                "clusters. Without that, the host turns the firewall off.",
                "This turns the firewall on. The host's agent first sets a timer ({count} minutes) "
                "that turns it off again by itself. OpsTend checks that it still reaches "
                "everything, and then waits for you: open SSH and the web interface of the "
                "hosts from your place and press “I can get in” under Systems → Proxmox "
                "clusters. Without that, the host turns the firewall off.",
                count=deadline // 60,
            )
        )
    elif plan.enabling:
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


def _beyond(now: list[dict[str, Any]], held: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The drops of `now` that are not among those `held`, each counted as often as the
    log has it."""

    def key(drop: dict[str, Any]) -> tuple[str, ...]:
        return tuple(str(drop.get(k)) for k in ("at", "src", "dst", "proto", "dport", "iface"))

    left = Counter(key(d) for d in held)
    new: list[dict[str, Any]] = []
    for drop in now:
        if left[key(drop)] > 0:
            left[key(drop)] -= 1
        else:
            new.append(drop)
    return new


class FirewallWrite:
    """Set what a `Change` says on one level of the Proxmox firewall."""

    name = ACTION
    category = "network"
    # Made but not confirmed by the readback: taken back by the engine (`Engine._steps`).
    take_back_unconfirmed = True
    watch_seconds = firewall_watch.WATCH
    poll_seconds = firewall_watch.POLL
    ask_seconds = 2.0  # how often it looks for the person's confirmation
    grace_seconds = 60.0  # after the end, for a host that does not answer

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
            found = await resolve(pve, params, served, unread)
            found.records = firewall_named.records(self.rt.store, str(params["cluster"]))
            found.signed = dict(params.get("signed") or {})
            return found
        except ChangeError as exc:
            raise JobError(i18n.said(exc)) from exc
        except (ProxmoxError, OSError) as exc:
            raise JobError(
                tr("The Proxmox firewall could not be read: {reason}", reason=i18n.said(exc, 200))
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
        """The runner of the host agent that arms the way back, or None."""
        host = self._agent_host(params, resolved)
        return self.rt.host_runner(host) if host else None

    def _agent_host(self, params: dict[str, Any], resolved: Resolved) -> str | None:
        """The host whose agent arms the way back. A datacenter change can be taken back
        from any node of the cluster."""
        cluster = str(params["cluster"])
        nodes = [resolved.place.node] if resolved.place.node else resolved.nodes
        for node in nodes:
            host = _host_of(self.rt.store, cluster, node)
            if host and self.rt.host_runner(host) is not None:
                return host
        return None

    def survives_restart(self, params: dict[str, Any]) -> bool:
        """Only a change that waits for a person: it keeps what it needs to carry on."""
        return firewall_confirm.by_person(params)

    def success_notice(
        self, params: dict[str, Any], output: dict[str, Any]
    ) -> tuple[str, str] | None:
        """What to tell whoever approved it once it worked (title, text): only for a
        datacenter or node firewall that was turned on and watched."""
        watch = output.get("watch") or {}
        if "unseen" not in watch:
            return None
        where = output.get("where") or {}
        title = tr(
            "The Proxmox firewall of {name} is on", name=where.get("node") or params.get("cluster")
        )
        if not watch["unseen"]:
            return title, tr(
                "It drops packets as the change wanted. While it was watched, new connections "
                "came from every network people use."
            )
        return title, tr(
            "It drops packets as the change wanted. While it was watched, OpsTend saw no new "
            "connection from {networks}. Please open SSH and the web interface from there "
            "once.",
            networks=", ".join(watch["unseen"]),
        )

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        return (await self.look(params))[1]

    async def look(self, params: dict[str, Any]) -> tuple[Resolved, str]:
        """The change as it would be made, and its preview."""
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
        return resolved, describe(resolved, str(params["cluster"]), deadline, guarded)

    async def access(
        self, params: dict[str, Any], resolved: Resolved, seen: dict[str, str]
    ) -> dict[str, Any]:
        """Who keeps management access with the change made, for the page: networks with
        the reason, what may be added, what was left out, and what the hosts serve."""
        needs = resolved.needs
        if needs is None:
            return {}
        asked = [*resolved.kept, *needs.people]
        closed = await _closed(self._pve(params), resolved, needs, asked)
        store = self.rt.store
        found = firewall_access.shown(
            needs,
            resolved.kept,
            closed,
            {kind: store.list(kind) for kind in ("network", "tunnel")},
            {str(d.get("id")): str(d.get("name") or "") for d in store.list("network_source")},
            seen,
            _why(resolved),
            {n: str(r.get("job") or "") for n, r in resolved.records.items() if r.get("at")},
        )
        return {
            **found,
            "on": resolved.on,
            "left_out": firewall_access.left_out(needs, resolved.kept),
            "unheard": needs.unheard,
            "services": firewall_access.served(resolved.served),
            "unread": resolved.unread,
            "confirm": resolved.change.confirm or "opstend",
            "confirm_held": firewall_confirm.not_yet(self.rt),
        }

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        begun = self.rt.store.get(firewall_confirm.WAIT, ctx.job.id)
        if begun is not None and firewall_confirm.by_person(params):
            return await self._carry_on(params, ctx, begun)
        resolved = await self._resolve(params)
        if resolved.plan.empty:  # made already (by a person, or by an earlier run)
            return {"skipped": tr("The firewall holds this already.")}
        step = next((s for s in ctx.job.steps if s.action == ACTION and s.params == params), None)
        if step is not None and step.effect:
            deadline = deadline_of(params, resolved.place.kind)
            agent = self._agent(params, resolved)
            guarded = agent is not None and deadline > 0
            found = await as_said(
                step.effect,
                partial(self._resolve, params),
                lambda r: describe(r, str(params["cluster"]), deadline, guarded),
            )
            if found is None:
                raise JobError(tr("The firewall changed after the preview. Create a new preview."))
            resolved = found
        plan = resolved.plan
        pve = self._pve(params)
        before = {
            "options": resolved.current.options,
            "rules": resolved.current.rules,
            "management": resolved.current.ipsets.get(IPSET),
        }
        result: dict[str, Any] = {
            "before": before,
            "where": asdict(resolved.place),
            "change": resolved.change.model_dump(mode="json", exclude_defaults=True),
        }
        reached = await self._probe(pve) if resolved.lost else set()
        noted = await self._note(params, ctx, resolved)
        wait = await self._begin(params, ctx, resolved, before)
        left: list[str] = []  # what of the change may still be there after it failed
        try:
            await apply(pve, plan.ops)
            if resolved.lost:
                self._still_reached(reached, await self._probe(pve))
            if plan.enable:
                result["guard"], watched = await self._enable(params, resolved, pve, wait, left)
                if watched:
                    result["watch"] = watched
                    result[NOTE] = watched["note"]
                if wait is not None:
                    await self._wait(ctx, wait, pve, result, left)
        except firewall_confirm.LostLead:
            raise
        except Exception as exc:
            back = await self._undo(pve, resolved)
            clean = (
                back
                and not left
                and await self._nothing_left(pve, resolved.place, lambda _now: resolved.current)
            )
            await self._ended(wait, exc, clean)
            if clean:
                await firewall_left.drop(self.rt, ctx.job.id)
            raise self._taken_back(exc, back, clean) from exc
        if noted is not None:
            await firewall_left.done(self.rt, ctx.job.id, noted["cluster"], noted["where"])
        return result

    async def _note(
        self, params: dict[str, Any], ctx: Context, resolved: Resolved
    ) -> dict[str, Any] | None:
        """Before the first write of a first enabling, note what the level holds and what is
        about to be written (`firewall_left`). Without the note nothing is written."""
        if not resolved.plan.enabling or resolved.place.kind == "guest":
            return None
        written = target_of(resolved.current, resolved.change)
        note = firewall_left.of(
            ctx.job.id, str(params["cluster"]), resolved.place, resolved.current, written
        )
        try:
            await firewall_left.keep(self.rt, note)
        except Exception as exc:
            raise JobError(
                tr(
                    "OpsTend could not note what it is about to write, so nothing was "
                    "changed: {reason}",
                    reason=i18n.said(exc, 200),
                )
            ) from exc
        return note

    async def _nothing_left(
        self, pve: Proxmox, place: Place, was: Callable[[Level], Level]
    ) -> bool:
        """Proven by reading it: nothing is left to do to get the level to what it `was`
        (given what it holds now). False when in doubt."""
        try:
            now = await firewall.read_level(pve, place)
            return make_plan(place, now, was(now)).empty
        except Exception as exc:
            log.info("could not read what is left of the change: %s", exc)
            return False

    @staticmethod
    def _taken_back(why: Exception, back: bool, clean: bool) -> JobError:
        """What the job says. `back`: whether Proxmox answered when the rest was put back;
        the host's timer only turns the firewall off. `clean`: proven that nothing of the
        change is left."""
        said = tr("The firewall change was taken back: {reason}", reason=i18n.said(why, 300))
        if back:
            return TookBack(said) if clean else JobError(said)
        rest = tr(
            "Proxmox did not answer when OpsTend put the rest back. Rules and networks it "
            "wrote may still be there; a new preview starts from them."
        )
        return JobError(joined([said, rest], " "))

    # -- a person confirms (`firewall_confirm`) ------------------------------------------

    async def _keep(self, wait: dict[str, Any]) -> None:
        await self.rt.write(
            {"op": "put", "kind": firewall_confirm.WAIT, "id": wait["id"], "data": dict(wait)}
        )

    async def _begin(
        self, params: dict[str, Any], ctx: Context, resolved: Resolved, before: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Write down what a restart needs, before anything is changed."""
        if not resolved.plan.enabling or resolved.change.confirm != "person":
            return None
        place = resolved.place
        cluster = str(params["cluster"])
        await firewall_confirm.forget(self.rt, (cluster, asdict(place)))
        names = [place.node] if place.node else resolved.nodes
        prefix = f"pve:{cluster}:node:"
        address = {
            str(h["id"]).removeprefix(prefix): str(h.get("address") or "")
            for h in self.rt.store.list("host")
            if str(h.get("id")).startswith(prefix)
        }
        wait = {
            "id": ctx.job.id,
            "cluster": cluster,
            "state": firewall_confirm.MAKING,
            "guard": secrets.token_hex(6),
            "host": self._agent_host(params, resolved),
            "until": (
                datetime.now(UTC) + timedelta(seconds=deadline_of(params, place.kind))
            ).isoformat(),
            "where": asdict(place),
            "before": before,
            "change": resolved.change.model_dump(mode="json", exclude_defaults=True),
            "nodes": [{"name": n, "address": address.get(n, "")} for n in names],
            "served": [s.model_dump(mode="json") for s in resolved.served],
            "logs": {},
            "logged": False,  # `logs` says what every node's log level was
            "reached": [],
        }
        await self._keep(wait)
        return wait

    async def _ended(self, wait: dict[str, Any] | None, why: Exception, clean: bool) -> None:
        """It was taken back: a restart before the job is saved must not begin again."""
        if wait is None:
            return
        try:
            ended = {"state": firewall_confirm.ENDED, "why": i18n.said(why, 300), "clean": clean}
            await self._keep({**wait, **ended})
        except Exception as exc:
            log.warning("could not note that the firewall was taken back: %s", exc)

    async def _carry_on(
        self, params: dict[str, Any], ctx: Context, wait: dict[str, Any]
    ) -> dict[str, Any]:
        """After a restart, or on the node that leads now: wait on, or take back what was
        stopped before it waited."""
        pve = self._pve(params)
        result: dict[str, Any] = {k: wait[k] for k in ("before", "where", "change")}
        # What may still be there beyond the level itself. In doubt it is named: a change of
        # other lists is not noted here, and neither is what the log levels were unless
        # `_enable` got as far as putting them back.
        left: list[str] = []
        change = Change.model_validate(wait["change"])
        if change.aliases or change.groups or set(change.ipsets) - {IPSET}:
            left.append("lists")
        try:
            if wait["state"] == firewall_confirm.ENDED:
                if not wait.get("clean"):
                    left.append("earlier")
                raise JobError(str(wait["why"]))
            if wait["state"] == firewall_confirm.MAKING:
                try:
                    await self._let_go(wait, "restore")
                except Exception:
                    left.append("timer")
                    raise
                if not (await self._log_back(pve, wait["logs"]) and wait.get("logged")):
                    left.append("log")
                raise JobError(tr("OpsTend stopped before it had checked the firewall."))
            if not wait.get("logs_back"):
                left.append("log")
            result["guard"] = "waiting"
            if wait.get("watch"):
                result["watch"] = wait["watch"]
                result[NOTE] = wait["watch"]["note"]
            await self._wait(ctx, wait, pve, result, left)
        except firewall_confirm.LostLead:
            raise
        except Exception as exc:
            back = True
            try:
                await self.rollback(params, ctx, result)
            except Exception as failed:
                log.warning("the firewall could not be put back at once: %s", failed)
                back = False
            place = Place(**wait["where"])
            clean = (
                back
                and not left
                and await self._nothing_left(
                    pve, place, lambda now: self._before(now, place, wait["before"])
                )
            )
            await self._ended(wait, exc, clean)
            if clean:
                await firewall_left.drop(self.rt, ctx.job.id)
            raise self._taken_back(exc, back, clean) from exc
        await firewall_left.done(self.rt, ctx.job.id, wait["cluster"], wait["where"])
        return result

    async def _wait(
        self,
        ctx: Context,
        wait: dict[str, Any],
        pve: Proxmox,
        result: dict[str, Any],
        left: list[str],
    ) -> None:
        """Wait for the person, then check once more and confirm to the host. Raises when
        nobody confirmed, or OpsTend no longer gets in."""
        end = firewall_confirm.until(wait)
        await self.rt.engine.progress(
            ctx.job.id,
            tr(
                "The firewall is on and waits for you until {time:%H:%M} UTC: open SSH "
                "and the web interface of the hosts, then press “I can get in” under Systems → Proxmox "
                "clusters. Without that the host turns it off again.",
                time=end,
            ),
        )
        try:
            said = await self._said(ctx, wait, end)
            await self.rt.engine.progress(
                ctx.job.id, tr("{person} gets in. OpsTend checks once more.", person=said["by"])
            )
            served = [services.Service.model_validate(s) for s in wait["served"]]
            self._still_reached(set(wait["reached"]), await self._probe(pve, served))
            if not firewall_confirm.leads(self.rt, ctx.job):
                raise firewall_confirm.LostLead
            state = await self._let_go(wait, "confirm")
            if state != "confirmed":
                raise JobError(
                    tr("The confirmation came too late: the host had already turned it off.")
                )
        except firewall_confirm.LostLead:
            raise
        except Exception:
            try:  # if this fails too, the host's timer still takes it back
                await self._let_go(wait, "restore")
            except Exception as exc:
                log.warning("the way back could not be used at once: %s", exc)
                left.append("timer")
            raise
        result["guard"] = "confirmed"
        result["confirmed_by"] = said["by"]
        done = tr("{person} confirmed that they get in.", person=said["by"])
        result[NOTE] = joined([done, result[NOTE]], " ") if result.get(NOTE) else done

    async def _said(self, ctx: Context, wait: dict[str, Any], end: datetime) -> dict[str, Any]:
        """The person's confirmation. The host's timer decides when it is too late, not
        this clock: only when the host does not answer either, a little after the end."""
        while True:
            if not firewall_confirm.leads(self.rt, ctx.job):
                raise firewall_confirm.LostLead
            said = self.rt.store.get(firewall_confirm.CONFIRMED, ctx.job.id)
            if said is not None:
                return dict(said)
            try:
                state = await self._let_go(wait, "status")
            except (JobError, OSError, TimeoutError) as exc:
                log.info("the host did not say how its timer stands: %s", exc)
                state = "armed"
            late = datetime.now(UTC) > end + timedelta(seconds=self.grace_seconds)
            if state != "armed" or late:
                raise JobError(tr("Nobody confirmed in time that they get in."))
            await asyncio.sleep(self.ask_seconds)

    async def _let_go(self, wait: dict[str, Any], op: str) -> str:
        """`confirm`, `restore` or `status` of the timer on the host that armed it."""
        runner = self.rt.host_runner(wait["host"])
        if runner is None:
            raise JobError(tr("OpsTend's agent on this Proxmox system does not answer."))
        answer = await self._ask_guard(runner, {"op": op, "id": wait["guard"]})
        return str(answer.get("state"))

    async def _enable(
        self,
        params: dict[str, Any],
        resolved: Resolved,
        pve: Proxmox,
        wait: dict[str, Any] | None = None,
        left: list[str] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """The first enabling, with the host's timer armed first, OpsTend's check and the
        watch of what the firewall drops after. Raises (and takes it back) when OpsTend
        lost anything or somebody who must get through was dropped."""
        place = resolved.place
        watched = place.kind != "guest" and resolved.needs is not None
        nodes = [place.node] if place.node else resolved.nodes
        left = [] if left is None else left
        try:
            logs = await self._log_on(pve, nodes) if watched else {}
        except Exception:
            left.append("log")  # some node may have been switched on already
            raise
        if wait is not None:
            wait |= {"logs": logs, "logged": True}
            await self._keep(wait)
        try:
            return await self._enable_watched(params, resolved, pve, watched, wait, left)
        finally:
            back = await self._log_back(pve, logs)
            if not back:
                left.append("log")
            if wait is not None and wait["state"] == firewall_confirm.WAITING:
                wait["logs_back"] = back
                await self._keep(wait)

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

    async def _log_back(self, pve: Proxmox, was: dict[str, str | None]) -> bool:
        """Put the nodes' logging back as it was, also when the job failed. A node that
        cannot be reached keeps logging, which is harmless; it is said in OpsTend's log, and
        the answer is False."""
        back = True
        for node, before in was.items():
            try:
                if before:
                    await pve.put(f"/nodes/{node}/firewall/options", log_level_in=before)
                else:
                    await pve.put(f"/nodes/{node}/firewall/options", delete="log_level_in")
            except Exception as exc:
                log.warning("the firewall log of %s stays on: %s", node, exc)
                back = False
        return back

    async def _enable_watched(
        self,
        params: dict[str, Any],
        resolved: Resolved,
        pve: Proxmox,
        watched: bool,
        wait: dict[str, Any] | None,
        left: list[str],
    ) -> tuple[str, dict[str, Any]]:
        plan, place = resolved.plan, resolved.place
        deadline = deadline_of(params, place.kind)
        runner = self._agent(params, resolved) if deadline else None
        if runner is None and place.kind != "guest":
            raise JobError(tr("OpsTend's agent on this Proxmox system does not answer."))
        before = await self._probe(pve, resolved.served)
        connected = await self._connections(runner) if watched else ""
        guard_id = wait["guard"] if wait is not None else secrets.token_hex(6)
        restore = {k: was for k, (was, _now) in plan.options.items()}
        # What the logs hold already. Their lines carry the hosts' clocks, which may differ
        # from OpsTend's: what is new is told by comparing, never by the time.
        readers = self._readers(params, resolved, runner) if watched and runner else {}
        held = {
            node: await self._held(node, reader, guard_id, resolved)
            for node, reader in readers.items()
        }
        if runner is not None:
            await self._guard(runner, "arm", guard_id, deadline, resolved, restore)
        seen: dict[str, Any] = {}
        try:
            await apply(pve, plan.enable)
            self._still_reached(before, await self._probe(pve, resolved.served))
            if not effective(place.kind, (await firewall.read_level(pve, place)).options):
                raise JobError(tr("The firewall did not turn on."))
            # The readback before the host's timer is let go: confirmed and then found
            # half made, the firewall stayed on once and cut people off.
            if not await self._holds(pve, params, resolved):
                raise JobError(tr("Proxmox does not hold what was written."))
            if watched and runner is not None and resolved.needs is not None:
                seen = await self._watch(runner, guard_id, resolved, readers, held, connected)
            if wait is not None:
                # From here on a restart waits on. The timer stays armed: a person decides.
                wait |= {
                    "state": firewall_confirm.WAITING,
                    "reached": sorted(before),
                    "watch": seen,
                }
                await self._keep(wait)
                return "waiting", seen
        except Exception:
            if runner is not None:
                # If this fails too, the host's timer still takes it back.
                try:
                    await self._guard(runner, "restore", guard_id, deadline, resolved, restore)
                except Exception as exc:
                    log.warning("the way back could not be used at once: %s", exc)
                    left.append("timer")
            raise
        if runner is not None:
            answer = await self._guard(runner, "confirm", guard_id, deadline, resolved, restore)
            if answer.get("state") != "confirmed":
                raise JobError(
                    tr("The host had already taken the change back: {state}.", state=str(answer))
                )
        return ("confirmed" if runner is not None else "unguarded"), seen

    @staticmethod
    def _still_reached(before: set[str], after: set[str]) -> None:
        if lost := sorted(before - after):
            raise JobError(
                tr(
                    "OpsTend lost contact with {machines} after the change of the firewall.",
                    machines=", ".join(lost[:5]),
                )
            )

    async def _connections(self, runner: Any) -> str:
        try:
            answer = await runner.run(firewall_watch.CONNECTIONS, check=False, timeout=20)
        except (OSError, TimeoutError) as exc:
            log.info("could not list the connections: %s", exc)
            return ""
        return str(answer.stdout) if answer.code == 0 else ""

    async def _watch(
        self,
        runner: Any,
        guard_id: str,
        resolved: Resolved,
        readers: dict[str, Any],
        held: dict[str, list[dict[str, Any]]],
        connected: str,
    ) -> dict[str, Any]:
        """Watch what the firewalls drop beyond what their logs `held`, for `watch_seconds`; raise at the first drop of
        what must get through. Returns what was seen, for the result."""
        needs, served = resolved.needs or Needs(), resolved.served
        end = time.monotonic() + self.watch_seconds
        people = firewall_access.people_networks(needs, resolved.kept)
        came: set[str] = set()
        reached: set[str] = set()
        drops: list[dict[str, Any]] = []
        while True:
            drops = [
                drop
                for node, reader in readers.items()
                for drop in _beyond(await self._drops(reader, guard_id, resolved), held[node])
            ]
            cut = firewall_watch.unintended(drops, needs, served)
            if cut:
                raise JobError(
                    tr(
                        "The firewall dropped what must get through: {what}.",
                        what=firewall_watch.drops_text(cut),
                    )
                )
            now = await self._connections(runner)
            came |= firewall_watch.came_from(connected, now, needs, served)
            reached |= firewall_watch.reached_from(connected, now, needs, served, people)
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
            "unseen": [
                net
                for net in people
                if net not in reached and not firewall_watch.only_hosts(net, needs)
            ],
            "note": note,
        }

    def _readers(self, params: dict[str, Any], resolved: Resolved, runner: Any) -> dict[str, Any]:
        """Node -> the agent that reads its firewall log: every node of the change that
        OpsTend has an agent on. One the preview names as unreadable is left out."""
        nodes = [resolved.place.node] if resolved.place.node else resolved.nodes
        readers: dict[str, Any] = {}
        for node in nodes:
            host = _host_of(self.rt.store, str(params["cluster"]), node)
            found = self.rt.host_runner(host) if host and node not in resolved.unread else None
            if found is not None:
                readers[node] = found
        return readers or {nodes[0]: runner}

    async def _held(
        self, node: str, runner: Any, guard_id: str, resolved: Resolved
    ) -> list[dict[str, Any]]:
        """What a node's firewall log holds before the enabling."""
        try:
            return await self._drops(runner, guard_id, resolved)
        except (JobError, OSError, TimeoutError, ValueError) as exc:
            raise JobError(
                tr(
                    "The firewall log of {node} could not be read, so what the firewall "
                    "drops could not be watched. Nothing was turned on: {reason}",
                    node=node,
                    reason=i18n.said(exc, 200),
                )
            ) from exc

    async def _drops(self, runner: Any, guard_id: str, resolved: Resolved) -> list[dict[str, Any]]:
        """Every dropped packet the host's firewall log holds, the newest ones at most."""
        answer = await self._guard(runner, "drops", guard_id, 0, resolved, {})
        return [d for d in answer.get("drops") or [] if isinstance(d, dict)]

    async def _guard(
        self,
        runner: Any,
        op: str,
        id_: str,
        seconds: int,
        resolved: Resolved,
        restore: dict[str, str | None],
    ) -> dict[str, Any]:
        place = resolved.place
        body: dict[str, Any] = {"op": op, "id": id_}
        if op == "arm":
            body |= {
                "seconds": seconds,
                "where": {
                    "kind": place.kind, "node": place.node, "vmid": place.vmid,
                    "guest_type": place.guest_type,
                },
                "restore": restore,
            }  # fmt: skip
        return await self._ask_guard(runner, body)

    async def _ask_guard(self, runner: Any, body: dict[str, Any]) -> dict[str, Any]:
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

    async def _undo(self, pve: Proxmox, resolved: Resolved) -> bool:
        """Put the level back as it was read (best effort: a failure to reach Proxmox
        leaves the host's own timer to turn it off). Returns whether it was put back."""
        try:
            now = await firewall.read_level(pve, resolved.place)
            back = make_plan(resolved.place, now, resolved.current)
            await apply(pve, [*back.ops, *back.enable])
        except Exception as exc:
            log.warning("the firewall could not be put back at once: %s", exc)
            return False
        return True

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
        if resolved.plan.empty:
            await self._keep_reasons(params, ctx)
        return resolved.plan.empty

    async def _keep_reasons(self, params: dict[str, Any], ctx: Context) -> None:
        """Who named what, once the job worked. The change stands either way."""
        named = list((params.get("needs") or {}).get("named") or [])
        try:
            await firewall_named.settle(
                self.rt,
                str(params["cluster"]),
                ctx.job.id,
                named,
                str(params.get("named_by") or ""),
                dict(params.get("signed") or {}),
            )
        except Exception as exc:
            log.warning("could not keep who named the networks: %s", exc)

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        before = result.get("before")
        if not before:
            return
        pve = self._pve(params)
        place = Place(**result["where"])
        now = await firewall.read_level(pve, place)
        back = make_plan(place, now, self._before(now, place, before))
        await apply(pve, [*back.ops, *back.enable])
        # Proxmox first: a note that cannot be dropped keeps nothing from being taken back. The
        # sweep drops it once its network is gone.
        try:
            await firewall_named.forget(self.rt, ctx.job.id)
        except Exception as exc:
            log.warning("could not drop who named the networks: %s", exc)

    @staticmethod
    def _before(now: Level, place: Place, before: dict[str, Any]) -> Level:
        """The level as the job found it, as far as it noted it: the rest as it is `now`."""
        ipsets = dict(now.ipsets)
        if "management" in before and place.kind == "cluster":
            ipsets.pop(IPSET, None)
            if before["management"] is not None:
                ipsets[IPSET] = list(before["management"])
        return Level(
            dict(before["options"]), list(before["rules"]), now.aliases, ipsets, now.groups
        )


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


def _who_confirms(rt: Runtime, change: Change, person: str) -> Change:
    """The change with who confirms it, and for how long. Asked for in the web app, a first
    enabling waits for the person; a node of an earlier version would not keep that."""
    enables = change.scope != "guest" and firewall.text(change.options.get("enable")) == "1"
    if not enables:
        if change.confirm == "person":
            raise ChangeError(
                tr("A person confirms only when the datacenter's or a node's firewall comes on.")
            )
        return change
    if change.confirm == "opstend" or not (change.confirm or person):
        return change.model_copy(update={"confirm": None})
    if held := firewall_confirm.not_yet(rt):
        if change.confirm == "person":
            raise ChangeError(held)
        return change
    seconds = firewall_confirm.MINUTES * 60 if change.deadline is None else change.deadline
    least, most = firewall_confirm.MIN_SECONDS, firewall_confirm.MAX_SECONDS
    if not least <= seconds <= most:
        raise ChangeError(
            tr(
                "Give yourself between {least} and {most} minutes to confirm.",
                least=least // 60,
                most=most // 60,
            )
        )
    return change.model_copy(update={"confirm": "person", "deadline": seconds})


def build(
    rt: Runtime,
    cluster: str,
    change: Change,
    user: str,
    people: list[str],
    reach: dict[str, str] | None = None,
    person: str = "",
    unheard: list[str] | None = None,
    signed: dict[str, str] | None = None,
) -> Job:
    """The job for `change`, to be previewed. `people`: the addresses and networks of
    the person (what must stay open when the firewall comes on); `reach`: who else
    reaches the hosts today, and how (`reaching`); `person`: who named the networks of
    `change.management`, when a person did (not a token or an AI); `unheard`: OpsTend's
    nodes that did not say who signed in on them."""
    change = _who_confirms(rt, change.checked(), person)
    named = [network(x) for x in change.management]
    why = dict(reach or {})
    for net in (n for n in map(_net, people) if n and n not in why):
        why[net] = tr("where you work from now")
    said = tr("named by {person}", person=person) if person else tr("named in this job")
    for net in named:
        why[net] = joined([why[net], said]) if net in (reach or {}) else said
    removed = change.management_remove
    needs = (
        needs_for(rt, cluster, [*people, *(reach or {})], why, named, removed, people)
        if change.scope != "guest"
        else None
    )
    if needs is not None and unheard:
        needs = needs.model_copy(update={"unheard": unheard})
    choices = [c.model_dump(mode="json", exclude_defaults=True) for c in change.services]
    change = change.model_copy(update={"management": [], "management_remove": [], "services": []})
    params = params_of(cluster, change, needs)
    if needs is not None and needs.named and person:
        params["named_by"] = person
    if needs is not None and signed:
        params["signed"] = signed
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
