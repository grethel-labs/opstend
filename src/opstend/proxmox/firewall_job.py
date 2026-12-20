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
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from opstend.adapters.proxmox import Proxmox, ProxmoxError
from opstend.core.jobs import PERSON, Context, Job, JobError, Step
from opstend.core.models import Platform
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.proxmox import firewall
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
from opstend.workloads.plan import OPSTEND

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


def needs_for(rt: Runtime, cluster: str, people: list[str]) -> Needs:
    """Who must keep reaching the Proxmox hosts of `cluster`: the people (the address
    they work from now and what they named), OpsTend's own nodes, the Proxmox nodes
    themselves, and OpsTend's ports."""
    prefix = f"pve:{cluster}:node:"
    members = [
        h.get("address") for h in rt.store.list("host") if str(h.get("id")).startswith(prefix)
    ]
    nodes = [n.address for n in rt.fleet().nodes()]
    web = int(rt.config.listen.web.rpartition(":")[2] or 8443)
    vpn = rt.load_vpn()
    return Needs(
        people=sorted({p for p in (_net(x) for x in people) if p}),
        nodes=sorted({a for a in (_ip(str(x)) for x in nodes) if a}),
        members=sorted({a for a in (_ip(str(x)) for x in members) if a}),
        web_ports=sorted({web, 8443}),
        cluster_port=int(rt.config.listen.cluster.rpartition(":")[2]),
        vpn_port=(getattr(vpn, "listen_port", None) or 51820) if vpn is not None else None,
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


async def resources_of(pve: Proxmox) -> list[dict[str, Any]]:
    return [r for r in await pve.get("/cluster/resources") or [] if isinstance(r, dict)]


async def resolve(pve: Proxmox, params: dict[str, Any]) -> Resolved:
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
    return Resolved(place, change, current, plan, added, nodes)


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
    if resolved.added:
        lines.append(
            tr(
                "OpsTend adds rules at the top that keep the web interface (8006), SSH and "
                "its own ports open from the addresses it needs, so that nobody is cut off."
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
    """The Linux host OpsTend manages on a Proxmox node (the same address)."""
    doc = store.get("host", f"pve:{cluster}:node:{node}") or {}
    for h in store.list("host"):
        if h.get("platform") == Platform.LINUX and h.get("address") == doc.get("address"):
            return str(h["id"])
    return None


def deadline_of(params: dict[str, Any], kind: str) -> int:
    asked = Change.model_validate(params["change"]).deadline
    seconds = DEADLINE if asked is None else asked
    return max(seconds, FASTEST if kind != "guest" else 30) if seconds else 0


class FirewallWrite:
    """Set what a `Change` says on one level of the Proxmox firewall."""

    name = ACTION
    category = "network"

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
            return await resolve(self._pve(params), params)
        except ChangeError as exc:
            raise JobError(str(exc)) from exc
        except (ProxmoxError, OSError) as exc:
            raise JobError(
                tr("The Proxmox firewall could not be read: {reason}", reason=str(exc)[:200])
            ) from exc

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
                result["guard"] = await self._enable(params, resolved, pve)
        except Exception as exc:
            await self._undo(pve, resolved)
            raise JobError(
                tr("The firewall change was taken back: {reason}", reason=str(exc)[:300])
            ) from exc
        return result

    async def _enable(self, params: dict[str, Any], resolved: Resolved, pve: Proxmox) -> str:
        """The first enabling, with the host's timer armed first and OpsTend's check
        after. Raises (and takes it back) when OpsTend lost anything."""
        plan, place = resolved.plan, resolved.place
        deadline = deadline_of(params, place.kind)
        runner = self._agent(params, resolved) if deadline else None
        if runner is None and place.kind != "guest":
            raise JobError(tr("OpsTend's agent on this Proxmox system does not answer."))
        before = await self._probe(pve)
        guard_id = secrets.token_hex(6)
        restore = {k: was for k, (was, _now) in plan.options.items()}
        if runner is not None:
            await self._guard(runner, "arm", guard_id, deadline, resolved, restore)
        try:
            await apply(pve, plan.enable)
            after = await self._probe(pve)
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
        return "confirmed" if runner is not None else "unguarded"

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

    async def _probe(self, pve: Proxmox) -> set[str]:
        """What OpsTend reaches now, with new connections (an open one would carry on
        through a firewall that drops new ones): every URL of the Proxmox system, and
        every host agent."""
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

        jobs = [api(u) for u in pve.urls]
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


def build(rt: Runtime, cluster: str, change: Change, user: str, people: list[str]) -> Job:
    """The job for `change`, to be previewed. `people`: the addresses and networks of
    the person (what must stay open when the firewall comes on)."""
    change = change.checked()
    needs = (
        needs_for(rt, cluster, [*people, *change.management]) if change.scope != "guest" else None
    )
    change = change.model_copy(update={"management": []})
    params = params_of(cluster, change, needs)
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
