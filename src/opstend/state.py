"""Typed read access to the replicated state, plus derived views.

The API, Zorec and the automation read the fleet through this facade, so all
of them see the same facts and the same derived network insights.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, TypeVar

from pydantic import BaseModel

from opstend.adapters.base import Bridge
from opstend.core import machines
from opstend.core.host_names import named
from opstend.core.models import (
    Client,
    Device,
    Finding,
    FirewallRule,
    Guest,
    Host,
    Network,
    Node,
    Publication,
    Service,
    Tunnel,
    Update,
)
from opstend.core.store import Store
from opstend.network import analysis, graph
from opstend.updates import host_security, releases

T = TypeVar("T", bound=BaseModel)
ROUTER = "router:"  # ids of the devices `network.router` makes of hosts


@dataclass
class Fleet:
    store: Store
    _cache: dict[str, Any] = field(default_factory=dict)

    def _all(self, kind: str, model: type[T]) -> list[T]:
        return [model.model_validate(d) for d in self.store.list(kind)]

    def nodes(self) -> list[Node]:
        return self._all("node", Node)

    @cached_property
    def same(self) -> dict[str, str]:
        """Proxmox node id -> Linux host id where one machine is known twice."""
        return machines.pairs(self.store.list("host"))

    def host_id(self, wanted: str) -> str:
        """The id a host is known under now (an old Proxmox node id leads to its machine)."""
        return machines.resolve(wanted, self.same)

    def hosts(self) -> list[Host]:
        """Every machine once, a node's host under the node's name (`core.host_names`). A
        Proxmox server OpsTend runs on is one machine (`core.machines`)."""
        found = machines.merge(self._all("host", Host), self.same)
        return named(found, self.store.list("node"))

    def guests(self) -> list[Guest]:
        return machines.regroup(self._all("guest", Guest), self.same)

    def devices(self) -> list[Device]:
        """Every network device. A managed Linux router is one of the hosts, so it is
        named as that host is (its source only knows the name the machine reports)."""
        found = self._all("device", Device)
        if not any(d.id.startswith(ROUTER) for d in found):
            return found
        names = {h.id: h.name for h in self.hosts()}
        for d in found:
            if d.id.startswith(ROUTER):
                d.name = names.get(self.host_id(d.id.removeprefix(ROUTER)), d.name)
        return found

    def clients(self) -> list[Client]:
        return self._all("client", Client)

    def networks(self) -> list[Network]:
        return self._all("network", Network)

    def firewall(self) -> list[FirewallRule]:
        return self._all("firewall", FirewallRule)

    def services(self) -> list[Service]:
        return self._all("service", Service)

    def findings(self) -> list[Finding]:
        """The open findings: what is there now."""
        return [
            self._retarget(f)
            for f in self.store.models("finding", Finding)
            if f.resolved_at is None
        ]

    def findings_to_count(self) -> list[Finding]:
        """`findings()` without copies, for counting and looking up only: the objects are
        the ones the store remembers. Never change one, and never pass one on."""
        return [
            self._retarget(f)
            for f in self.store.remembered_never_change("finding", Finding)
            if f.resolved_at is None
        ]

    def finding_targets(self) -> set[str]:
        """What the findings are about, open and fixed ones."""
        return {
            self.same.get(f.target, f.target)
            for f in self.store.remembered_never_change("finding", Finding)
        }

    def _retarget(self, f: Finding) -> Finding:
        return (
            f.model_copy(update={"target": self.host_id(f.target)}) if f.target in self.same else f
        )

    def resolved_findings(self) -> list[Finding]:
        """Findings a scan no longer found (fixed); kept for 30 days, newest first."""
        gone = [f for f in self.store.models("finding", Finding) if f.resolved_at is not None]
        return sorted(
            (self._retarget(f) for f in gone),
            key=lambda f: f.resolved_at or f.first_seen,
            reverse=True,
        )

    def updates(self) -> list[Update]:
        """Every pending update. Where the package manager does not mark security
        updates, OpsTend's vulnerability data does (see `updates.host_security`)."""
        # A Proxmox node that is a Linux host as well: its packages count once, where
        # OpsTend installs them (the agent's list).
        found = [u for u in self._all("update", Update) if u.target not in self.same]
        host_security.mark(self.store, found, self.store.list("host"), self.findings_to_count())
        return found + releases.offers(self.store.meta(releases.META), self.nodes())

    def tunnels(self) -> list[Tunnel]:
        return self._all("tunnel", Tunnel)

    def publications(self) -> list[Publication]:
        return self._all("publication", Publication)

    def bridges(self) -> list[Bridge]:
        seen: set[tuple[str, str]] = set()
        out = []
        for d in self.store.list("bridge"):
            b = Bridge(**d)
            b.host_id = self.host_id(b.host_id)
            if (b.host_id, b.name) not in seen:  # the agent and Proxmox both report vmbr0
                seen.add((b.host_id, b.name))
                out.append(b)
        return out

    def voters(self) -> list[str]:
        return [n.host_id for n in self.nodes() if n.voter and n.host_id]

    @cached_property
    def graph(self) -> graph.NetworkGraph:
        return graph.build(
            devices=self.devices(),
            clients=self.clients(),
            networks=self.networks(),
            firewall=self.firewall(),
            hosts=self.hosts(),
            guests=self.guests(),
            bridges=self.bridges(),
            tunnels=self.tunnels(),
            publications=self.publications(),
        )

    @cached_property
    def insights(self) -> list[analysis.Insight]:
        return analysis.analyze(self.graph, self.devices(), self.voters())

    def find(self, text: str) -> list[tuple[str, str, str]]:
        """Search every object by name, id or address. Returns (kind, id, name)."""
        needle = text.lower().strip()
        if not needle:
            return []
        out: list[tuple[str, str, str]] = []
        for kind, items in (
            ("host", self.hosts()),
            ("guest", self.guests()),
            ("device", self.devices()),
            ("service", self.services()),
        ):
            for item in items:
                hay = " ".join(
                    str(getattr(item, a, "") or "") for a in ("id", "name", "address", "hostname")
                )
                if needle in hay.lower():
                    out.append((kind, item.id, item.name))
        for c in self.clients():
            if needle in f"{c.mac} {c.name or ''} {c.ip or ''}".lower():
                out.append(("client", f"client:{c.mac}", c.name or c.mac))
        return out
