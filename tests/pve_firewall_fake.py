"""A Proxmox VE that keeps its firewall in memory, for the tests of the firewall writing.

It answers the calls `proxmox.firewall` and `proxmox.firewall_write` make, the way the
API of Proxmox VE 9 does (rules by position, options with `delete`, IP sets with members,
security groups), and records every write."""

from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import parse_qs, unquote

import httpx

from opstend.adapters.proxmox import Proxmox

BASE = re.compile(
    r"^(?P<base>/cluster/firewall|/nodes/[^/]+/firewall|/nodes/[^/]+/(?:qemu|lxc)/\d+/firewall)"
    r"(?P<rest>/.*)?$"
)


class Level:
    def __init__(self) -> None:
        self.options: dict[str, Any] = {}
        self.rules: list[dict[str, Any]] = []
        self.aliases: dict[str, dict[str, Any]] = {}
        self.ipsets: dict[str, list[dict[str, Any]]] = {}
        self.groups: dict[str, list[dict[str, Any]]] = {}


def bare(cidr: str) -> str:
    """How Proxmox stores an address: `10.0.0.1/32` reads back as `10.0.0.1`."""
    address, _, prefix = cidr.partition("/")
    full = "128" if ":" in address else "32"
    return address if prefix == full else cidr


class FakePve:
    def __init__(self, nodes: tuple[str, ...] = ("cn-1",), guests: dict[int, str] | None = None):
        self.nodes = list(nodes)
        self.guests = guests if guests is not None else {9740: "lxc"}
        self.levels: dict[str, Level] = {}
        self.writes: list[tuple[str, str, dict[str, str]]] = []
        self.down: set[str] = set()  # base URLs that do not answer a new connection
        self.fail_on: str | None = None  # a write whose path contains this fails with 500
        self.on_delete: list[Any] = []  # called before a delete is carried out
        self.transport = httpx.MockTransport(self.handle)

    def level(self, base: str) -> Level:
        return self.levels.setdefault(base, Level())

    def client(self, url: str = "https://192.0.2.2:8006") -> Proxmox:
        return Proxmox(url, "opstend@pve!opstend", "s", cluster="home", transport=self.transport)

    def resources(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = [
            {"type": "node", "node": n, "status": "online"} for n in self.nodes
        ]
        out += [
            {"type": kind, "vmid": vmid, "node": self.nodes[0], "name": f"t-{vmid}"}
            for vmid, kind in self.guests.items()
        ]
        return out

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode().split("?")[0].removeprefix("/api2/json")
        method = request.method
        host = f"{request.url.scheme}://{request.url.host}:{request.url.port}"
        if host in self.down:
            raise httpx.ConnectError("unreachable")
        if path == "/version":
            return self.ok({"version": "9.3.1"})
        if path == "/cluster/resources":
            return self.ok(self.resources())
        if "/config" in path:
            return self.ok({"net0": "name=eth0,firewall=1"})
        found = BASE.match(path)
        if not found:
            return httpx.Response(404, json={"errors": path})
        data = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        rest = found["rest"] or ""
        if method == "DELETE" and "digest" in request.url.params:
            data["digest"] = request.url.params["digest"]
        if method != "GET":
            self.writes.append((method.lower(), path, data))
            if self.fail_on and self.fail_on in path:
                return httpx.Response(500, json={"errors": "boom"})
        level = self.level(found["base"])
        if method == "DELETE":
            for hook in self.on_delete:
                hook(level, rest)
            if "digest" in data and data.pop("digest") != self.digest_of(level, rest):
                return httpx.Response(500, json={"errors": "detected modified configuration"})
        return self.ok(self.dispatch(method, level, rest, data))

    @staticmethod
    def digest_of(level: Level, rest: str) -> str:
        """Like Proxmox: one digest over the whole list a rule stands in."""
        parts = [unquote(p) for p in rest.split("/") if p]
        rules = level.groups[parts[1]] if parts[0] == "groups" else level.rules
        return hashlib.sha1(repr(rules).encode(), usedforsecurity=False).hexdigest()

    def ok(self, data: Any) -> httpx.Response:
        return httpx.Response(200, json={"data": data})

    def dispatch(self, method: str, level: Level, rest: str, data: dict[str, str]) -> Any:
        parts = [unquote(p) for p in rest.split("/") if p]
        head = parts[0] if parts else ""
        if head == "options":
            if method == "GET":
                return dict(level.options)
            for key in (data.pop("delete", "") or "").split(","):
                level.options.pop(key, None)
            level.options.update(data)
            return None
        if head == "rules" or (head == "groups" and len(parts) >= 2):
            rules = level.rules if head == "rules" else level.groups[parts[1]]
            tail = parts[1:] if head == "rules" else parts[2:]
            return self.rules(method, rules, tail, data)
        if head == "aliases":
            return self.aliases(method, level, parts[1:], data)
        if head == "ipset":
            return self.ipset(method, level, parts[1:], data)
        if head == "groups":
            if method == "GET":
                return [{"group": g} for g in level.groups]
            if method == "POST":
                level.groups[data["group"]] = []
            else:
                del level.groups[parts[1]]
            return None
        raise AssertionError(f"unexpected {method} {rest}")

    @staticmethod
    def rules(
        method: str, rules: list[dict[str, Any]], tail: list[str], data: dict[str, str]
    ) -> Any:
        if method == "GET":
            digest = hashlib.sha1(repr(rules).encode(), usedforsecurity=False).hexdigest()
            return [{**r, "pos": i, "digest": digest} for i, r in enumerate(rules)]
        if method == "POST":
            # Proxmox puts a new rule at the top.
            rules.insert(0, {k: v for k, v in data.items() if k != "pos"})
        elif method == "PUT" and "moveto" in data:
            # `moveto` N: before the rule that stands at N now (Proxmox VE 9.3, observed).
            at, to = int(tail[0]), int(data["moveto"])
            rules.insert(to if to <= at else to - 1, rules.pop(at))
        elif method == "PUT":
            rule = rules[int(tail[0])]
            for key in (data.pop("delete", "") or "").split(","):
                rule.pop(key, None)
            rule.update(data)
        else:
            del rules[int(tail[0])]
        return None

    @staticmethod
    def aliases(method: str, level: Level, tail: list[str], data: dict[str, str]) -> Any:
        if method == "GET":
            return [{"name": n, **a} for n, a in level.aliases.items()]
        if method == "POST":
            level.aliases[data["name"]] = {k: v for k, v in data.items() if k != "name"}
        elif method == "PUT":
            level.aliases[tail[0]].update(data)
        else:
            del level.aliases[tail[0]]
        return None

    @staticmethod
    def ipset(method: str, level: Level, tail: list[str], data: dict[str, str]) -> Any:
        if not tail:
            if method == "GET":
                return [{"name": n} for n in level.ipsets]
            level.ipsets[data["name"]] = []
            return None
        name = tail[0]
        if len(tail) == 1:
            if method == "GET":
                return [dict(m) for m in level.ipsets[name]]
            if method == "POST":
                # Like Proxmox: a single address is kept without its /32 (or /128).
                level.ipsets[name].append({**data, "cidr": bare(data["cidr"])})
            else:
                del level.ipsets[name]
            return None
        cidr = tail[1]
        level.ipsets[name] = [m for m in level.ipsets[name] if m["cidr"] != cidr]
        return None
