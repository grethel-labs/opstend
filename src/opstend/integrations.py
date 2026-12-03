"""Build adapters from the configuration and collect one inventory snapshot."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from opstend.adapters.base import Compute, Inventory
from opstend.adapters.linux import Linux
from opstend.adapters.proxmox import Proxmox
from opstend.adapters.runner import Runner, ssh_prefix
from opstend.adapters.unifi import Unifi
from opstend.config import Config, read_secret

log = logging.getLogger("opstend.integrations")


def _pem(path: str | None) -> str | None:
    return Path(path).read_text() if path else None


@dataclass
class Integrations:
    compute: dict[str, Compute] = field(default_factory=dict)  # host id prefix -> adapter
    linux: dict[str, Linux] = field(default_factory=dict)  # host id -> adapter
    unifi: dict[str, Unifi] = field(default_factory=dict)  # site -> adapter
    proxmox: list[Proxmox] = field(default_factory=list)
    local: set[str] = field(default_factory=set)  # host ids of this node's own machine
    # Integrations added in the web app: id -> (document hash, compute prefix, adapter)
    stored: dict[str, tuple[str, str, Proxmox]] = field(default_factory=dict)
    # Proxmox from this node's configuration file: compute prefix -> what other nodes may
    # know about it (the token stays in the file, on this node).
    configured: dict[str, dict[str, str]] = field(default_factory=dict)
    # Prefixes whose last collection failed; their documents stay as they were.
    missed: set[str] = field(default_factory=set)

    def refresh(self, docs: list[dict[str, Any]], reveal: Callable[[str], str]) -> None:
        """Apply integrations from the replicated store, changing the maps in place."""
        wanted = {d["id"]: d for d in docs if d.get("type") == "proxmox"}
        for key in [k for k in self.stored if k not in wanted]:
            _, prefix, adapter = self.stored.pop(key)
            self.compute.pop(prefix, None)
            if adapter in self.proxmox:
                self.proxmox.remove(adapter)
        for key, doc in wanted.items():
            digest = json.dumps(doc, sort_keys=True)
            if key in self.stored and self.stored[key][0] == digest:
                continue
            try:
                pve = Proxmox(
                    doc["urls"][0],
                    doc["token_id"],
                    reveal(doc["secret_id"]),
                    cluster=doc["cluster"],
                    cert_pem=doc.get("cert_pem"),
                    fallback_urls=doc["urls"][1:],
                )
            except (KeyError, ValueError, IndexError) as exc:
                log.error("proxmox integration %s disabled: %s", key, exc)
                continue
            prefix = f"pve:{doc['cluster']}:"
            old = self.stored.get(key)
            if old:
                self.compute.pop(old[1], None)
                if old[2] in self.proxmox:
                    self.proxmox.remove(old[2])
            self.proxmox.append(pve)
            self.compute[prefix] = pve
            self.stored[key] = (digest, prefix, pve)

    @classmethod
    def from_config(cls, config: Config) -> Integrations:
        out = cls()
        for p in config.integrations.proxmox:
            try:
                pve = Proxmox(
                    p.url,
                    p.token_id,
                    read_secret(p.token_secret_file) or "",
                    cluster=p.cluster,
                    cert_pem=_pem(p.cert_file),
                )
            except (OSError, ValueError) as exc:
                log.error("proxmox %s disabled: %s", p.name, exc)
                continue
            out.proxmox.append(pve)
            out.compute[f"pve:{p.cluster}:"] = pve
            out.configured[f"pve:{p.cluster}:"] = {
                "name": p.name,
                "cluster": p.cluster,
                "url": p.url,
                "site": p.site,
            }
        if config.node.manage_self and not any(lx.local for lx in config.integrations.linux):
            from opstend.agent import AgentRunner

            host_id = f"linux:{config.node.name}"
            out.linux[host_id] = Linux(
                host_id, config.node.address, AgentRunner(), site=config.node.site
            )
            out.compute[f"{host_id}:"] = out.linux[host_id]
            out.local.add(host_id)
        for lx in config.integrations.linux:
            host_id = f"linux:{lx.name}"
            if lx.local:
                from opstend.agent import AgentRunner

                runner: Runner = AgentRunner()
            else:
                runner = Runner(
                    ssh=ssh_prefix(lx.address, lx.ssh_user, lx.ssh_key_file, lx.known_hosts)
                )
            adapter = Linux(host_id, lx.address, runner, site=lx.site)
            if lx.local:
                out.local.add(host_id)
            out.linux[host_id] = adapter
            out.compute[f"{host_id}:"] = adapter
        for u in config.integrations.unifi:
            try:
                out.unifi[u.site] = Unifi(
                    u.url,
                    u.username,
                    read_secret(u.password_file) or "",
                    site=u.unifi_site,
                    unifi_os=u.unifi_os,
                    cert_pem=_pem(u.cert_file),
                )
            except OSError as exc:
                log.error("unifi %s disabled: %s", u.name, exc)
        return out

    async def collect_own(self) -> dict[str, dict[str, dict[str, Any]]]:
        """This node's own machine; every node reports it itself."""
        merged = Inventory()
        for host_id in sorted(self.local):
            _merge(merged, await self.linux[host_id].inventory())
        return _kinds(merged)

    @staticmethod
    def prefix_of(pve: Proxmox) -> str:
        return f"pve:{pve.cluster}:"

    async def collect_proxmox(self, prefixes: set[str]) -> dict[str, dict[str, dict[str, Any]]]:
        """Only the Proxmox clusters with these prefixes. A cluster that does not answer
        is noted in `missed`."""
        merged = Inventory()
        self.missed = set()
        for pve in self.proxmox:
            prefix = self.prefix_of(pve)
            if prefix not in prefixes:
                continue
            try:
                inv = await pve.inventory()
            except Exception as exc:
                log.warning("proxmox inventory of %s failed: %s", prefix.rstrip(":"), exc)
                self.missed.add(prefix)
                continue
            _merge(merged, inv)
        return _kinds(merged)

    async def collect(self, skip: set[str] | None = None) -> dict[str, dict[str, dict[str, Any]]]:
        """Everything else: Proxmox, UniFi and Linux hosts reached over SSH (leader only).
        Proxmox clusters in `skip` are read by another node."""
        wanted = {self.prefix_of(pve) for pve in self.proxmox} - (skip or set())
        out = await self.collect_proxmox(wanted)
        merged = Inventory()
        for host_id, lx in self.linux.items():
            if host_id not in self.local:
                _merge(merged, await lx.inventory())
        for kind, docs in _kinds(merged).items():
            out[kind].update(docs)
        devices: dict[str, Any] = {}
        clients: dict[str, Any] = {}
        networks: dict[str, Any] = {}
        rules: dict[str, Any] = {}
        for site, unifi in self.unifi.items():
            try:
                snap = await unifi.snapshot()
            except Exception as exc:
                log.warning("unifi %s failed: %s", site, exc)
                continue
            for d in snap["devices"]:
                d.site = site
                devices[d.id] = d.model_dump(mode="json")
            clients.update({c.mac: c.model_dump(mode="json") for c in snap["clients"]})
            networks.update({n.id: n.model_dump(mode="json") for n in snap["networks"]})
            rules.update({r.id: r.model_dump(mode="json") for r in snap["firewall"]})
        if self.unifi:
            out.update(
                {"device": devices, "client": clients, "network": networks, "firewall": rules}
            )
        return out


def _kinds(merged: Inventory) -> dict[str, dict[str, dict[str, Any]]]:
    return {
        "host": {h.id: h.model_dump(mode="json") for h in merged.hosts},
        "guest": {g.id: g.model_dump(mode="json") for g in merged.guests},
        "bridge": {f"{b.host_id}/{b.name}": b.__dict__ for b in merged.bridges},
        "update": {u.id: u.model_dump(mode="json") for u in merged.updates},
    }


def _merge(into: Inventory, inv: Inventory) -> None:
    into.hosts += inv.hosts
    into.guests += inv.guests
    into.bridges += inv.bridges
    into.updates += inv.updates
    into.errors += inv.errors
