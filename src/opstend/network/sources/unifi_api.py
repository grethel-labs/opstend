"""Read a UniFi Network site through Ubiquiti's documented local Integration API."""

from __future__ import annotations

import asyncio
import re
from ipaddress import IPv4Interface
from typing import Any
from uuid import UUID

import httpx

from opstend.adapters.unifi import Unifi
from opstend.core.models import (
    Client,
    Device,
    DeviceKind,
    FirewallRule,
    Health,
    Network,
    Observed,
    Port,
    RuleAction,
    Tunnel,
)
from opstend.network.sources import (
    Action,
    Problem,
    Read,
    SourceError,
    SourceSnapshot,
    Unsupported,
    norm_mac,
)
from opstend.network.sources.http import check, client
from opstend.network.sources.merge import Report, merge

TYPE = "unifi"
_DEVICE_KINDS = {
    "gateway": DeviceKind.GATEWAY,
    "switching": DeviceKind.SWITCH,
    "accessPoint": DeviceKind.ACCESS_POINT,
}
_RULE_ACTIONS = {"ALLOW": RuleAction.ALLOW, "BLOCK": RuleAction.DROP, "REJECT": RuleAction.DROP}


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _ref(endpoint: Any, zones: dict[str, str]) -> str:
    # A zone can contain several networks. Keep it as a zone in the rule summary
    # rather than telling the path evaluator that it applies to any network.
    zone = _object(endpoint).get("zoneId")
    return f"zone:{zones.get(zone, zone)}" if isinstance(zone, str) else "zone:?"


def _ports(row: dict[str, Any]) -> list[Port]:
    return [
        Port(
            index=port["idx"],
            name=f"Port {port['idx']}",
            up=port.get("state") == "UP",
            speed_mbps=port.get("speedMbps"),
            max_speed_mbps=port.get("maxSpeedMbps"),
            poe_enabled=_object(port.get("poe")).get("enabled", False),
        )
        for port in _object(row.get("interfaces")).get("ports") or []
        if isinstance(port, dict) and type(port.get("idx")) is int
    ]


def _network(sid: str, row: dict[str, Any]) -> Network:
    config = _object(row.get("ipv4Configuration"))
    interface = None
    if "hostIpAddress" in config and "prefixLength" in config:
        interface = IPv4Interface(f"{config['hostIpAddress']}/{config['prefixLength']}")
    return Network(
        id=f"{sid}:{row['id']}", name=row["name"], vlan=row.get("vlanId"),
        subnet=str(interface.network) if interface else None,
        gateway=str(interface.ip) if interface else None,
        isolated=row.get("isolationEnabled", False), source=TYPE, source_id=sid,
    )  # fmt: skip


def _tunnels(sid: str, rows: list[dict[str, Any]], devices: list[Device]) -> list[Tunnel]:
    """Site-to-site VPNs from the gateway. The API names neither their state nor the
    other side, so both stay unknown."""
    gateway = next((d.id for d in devices if d.kind == DeviceKind.GATEWAY), "unifi-gateway")
    return [
        Tunnel(
            id=f"unifi-vpn:{row['id']}",
            name=str(row.get("name") or row["id"]),
            kind=str(row.get("type") or "vpn").lower(),
            a_host=gateway,
            b_host=f"unifi-vpn-peer:{row['id']}",
            up=None,
            source="unifi",
            source_id=sid,
        )
        for row in rows
    ]


def join_tunnels(private: list[Tunnel], official: list[Tunnel]) -> list[Tunnel]:
    """The private API's tunnels (with the other side and its networks), and those only the
    official API lists. Their ids differ, so the same tunnel is known by its name."""
    names = {t.name for t in private}
    return [*private, *(t for t in official if t.name not in names)]


def parse(
    sid: str, site: str, parts: dict[Read, list[dict[str, Any]]], zones: dict[str, str]
) -> SourceSnapshot:
    """Map documented response fields into the shared inventory, leaving unknowns empty."""
    devices = []
    device_macs = {
        row["id"]: norm_mac(str(row.get("macAddress") or "")) for row in parts[Read.DEVICES]
    }
    for row in parts[Read.DEVICES]:
        mac = device_macs[row["id"]]
        if not mac:
            continue
        features = row.get("features")
        kind = next(
            (kind for feature, kind in _DEVICE_KINDS.items()
             if isinstance(features, list) and feature in features),
            DeviceKind.OTHER,
        )  # fmt: skip
        health = {"ONLINE": Health.OK, "OFFLINE": Health.CRITICAL}.get(
            str(row.get("state")), Health.UNKNOWN
        )
        devices.append(
            Device(
                id=f"unifi:{mac}",
                mac=mac,
                kind=kind,
                name=row.get("name") or mac,
                model=row.get("model") or "",
                address=row.get("ipAddress") or None,
                firmware=row.get("firmwareVersion") or "",
                health=health,
                site=site,
                observed=Observed(source="unifi-network-api"),
                ports=_ports(row),
                uplink_mac=device_macs.get(_object(row.get("uplink")).get("deviceId")),
            )
        )
    networks = [_network(sid, row) for row in parts[Read.NETWORKS]]
    clients = []
    for row in parts[Read.CLIENTS]:
        mac = norm_mac(str(row.get("macAddress") or ""))
        if mac:
            clients.append(
                Client(
                    mac=mac,
                    name=row.get("name"),
                    ip=row.get("ipAddress"),
                    wired=row.get("type") == "WIRED",
                    device_mac=device_macs.get(row.get("uplinkDeviceId")),
                )
            )
    rules = []
    gaps = []
    for row in parts[Read.FIREWALL]:
        action = _RULE_ACTIONS.get(str(_object(row.get("action")).get("type")))
        if action is None:
            gaps = [Read.FIREWALL.value]
            continue
        rules.append(
            FirewallRule(
                id=f"{sid}:{row['id']}",
                name=row["name"],
                action=action,
                src=_ref(row.get("source"), zones),
                dst=_ref(row.get("destination"), zones),
                enabled=row.get("enabled", True),
                order=row.get("index", 1000),
                source=TYPE,
                source_id=sid,
            )
        )
    return SourceSnapshot(devices=devices, networks=networks, clients=clients, firewall=rules,
                          gaps=gaps)  # fmt: skip


class UnifiApi:
    """The local UniFi Network Integration API with an API key and HTTPS."""

    type = TYPE
    reads = frozenset(
        {
            Read.DEVICES,
            Read.PORTS,
            Read.LINKS,
            Read.CLIENTS,
            Read.NETWORKS,
            Read.FIREWALL,
            Read.TUNNELS,
        }
    )
    actions = frozenset({Action.DEVICE_RESTART, Action.POE_CYCLE})

    def __init__(
        self,
        source_id: str,
        name: str,
        url: str,
        key: str,
        *,
        controller_site: str = "default",
        unifi_os: bool = True,
        private_api: bool = False,
        cert_pem: str | None = None,
        site: str = "default",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        address = httpx.URL(url)
        if (
            address.scheme != "https" or not address.host or address.userinfo
            or address.path not in ("", "/") or address.query or address.fragment
        ):  # fmt: skip
            raise ValueError("UniFi Network API requires an HTTPS controller address")
        if not key.strip():
            raise ValueError("UniFi Network API requires an API key")
        if private_api and not unifi_os:
            raise ValueError("Private API key authentication requires UniFi OS")
        self.id, self.name, self.site = source_id, name, site
        self.official = not private_api
        self._controller_site = controller_site
        self._prefix = ("/proxy/network" if unifi_os else "") + "/integration/v1"
        self._client = client(str(address), cert_pem, transport=transport, legacy_self_signed=True)
        self._client.headers.update({"X-API-Key": key, "Accept": "application/json"})
        self._private = (
            Unifi(str(address), "", "", cert_pem=cert_pem, transport=transport,
                  source_id=source_id, name=name, location=site, api_key=key)
            if private_api else None
        )  # fmt: skip
        if self._private is not None:
            self.actions = self.actions | self._private.actions
            self.reads = self.reads | self._private.reads

    async def firewall_api(self) -> dict[str, Any]:
        """What the controller serves for its firewall, from its own OpenAPI document
        (`api-docs/integration.json`): path -> methods, and whether policies can be
        created, changed and removed. Read only: it shows what OpsTend could do there."""
        spec_path = self._prefix.removesuffix("/integration/v1") + "/api-docs/integration.json"
        out: dict[str, Any] = {"version": "", "paths": {}, "writes_policies": False}
        try:
            response = await self._client.get(spec_path)
        except httpx.HTTPError as exc:
            return {**out, "problem": type(exc).__name__}
        if response.status_code != 200:
            return {**out, "problem": f"HTTP {response.status_code}"}
        try:
            spec = _object(response.json())
        except ValueError:
            return {**out, "problem": "not JSON"}
        verbs = {"get", "post", "put", "patch", "delete"}
        paths = {
            str(path): sorted(m.upper() for m in _object(ops) if m in verbs)
            for path, ops in _object(spec.get("paths")).items()
            if "/firewall/" in str(path)
        }
        methods = {m for p, ms in paths.items() if "/firewall/policies" in p for m in ms}
        return {
            "version": str(_object(spec.get("info")).get("version") or "")[:40],
            "paths": dict(sorted(paths.items())),
            "writes_policies": {"POST", "DELETE"} <= methods and bool({"PUT", "PATCH"} & methods),
        }

    # -- firewall policies (`opstend.network.unifi_firewall`) ------------------------------

    async def policies(self) -> list[dict[str, Any]]:
        return await self._pages(f"{await self._site_path()}/firewall/policies")

    async def zones(self) -> list[dict[str, Any]]:
        return await self._pages(f"{await self._site_path()}/firewall/zones")

    async def networks(self) -> list[dict[str, Any]]:
        """The networks with their addresses and zone."""
        path = f"{await self._site_path()}/networks"
        gaps: set[str] = set()
        rows = await self._details(
            path, await self._pages(path), asyncio.Semaphore(8), gaps, Read.NETWORKS
        )
        if gaps:
            raise SourceError(Problem.ANSWER)
        return rows

    async def create_policy(self, body: dict[str, Any]) -> dict[str, Any]:
        path = f"{self._prefix}/{await self._site_path()}/firewall/policies"
        response = await self._client.post(path, json=body)
        if response.status_code == 400:  # it says what it does not take
            try:
                said = str(_object(response.json()).get("message") or "")
            except ValueError:
                said = ""
            raise SourceError(Problem.ANSWER, said[:300] or "HTTP 400")
        return _object(check(response))

    async def delete_policy(self, policy_id: str) -> None:
        path = f"{self._prefix}/{await self._site_path()}/firewall/policies/{UUID(policy_id)}"
        response = await self._client.delete(path)
        if response.status_code != 404 and not response.is_success:
            check(response)
            raise SourceError(Problem.ANSWER, f"HTTP {response.status_code}")

    async def _pages(self, path: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        while True:
            result = _object(check(await self._client.get(
                f"{self._prefix}/{path}", params={"offset": len(rows), "limit": 100}
            )))  # fmt: skip
            batch, total = result.get("data"), result.get("totalCount")
            if (
                not isinstance(batch, list) or type(total) is not int or total < 0
                or result.get("offset") != len(rows)
                or any(not isinstance(row, dict) or not isinstance(row.get("id"), str)
                       for row in batch)
            ):  # fmt: skip
                raise SourceError(Problem.ANSWER)
            rows.extend(batch)
            if len(rows) >= total:
                return rows
            if not batch:
                raise SourceError(Problem.ANSWER)

    async def _optional(self, path: str, gaps: set[str], read: Read) -> list[dict[str, Any]]:
        try:
            return await self._pages(path)
        except SourceError as exc:
            if exc.problem not in (Problem.PERMISSION, Problem.ANSWER):
                raise
            gaps.add(read.value)
            return []

    async def snapshot(self) -> SourceSnapshot:
        prefix = await self._site_path()
        gaps: set[str] = set()
        devices = await self._pages(f"{prefix}/devices")
        clients = await self._optional(f"{prefix}/clients", gaps, Read.CLIENTS)
        networks = await self._optional(f"{prefix}/networks", gaps, Read.NETWORKS)
        rules = await self._optional(f"{prefix}/firewall/policies", gaps, Read.FIREWALL)
        zones = (
            await self._optional(f"{prefix}/firewall/zones", gaps, Read.FIREWALL) if rules else []
        )
        # Listed since UniFi Network 10.1; older controllers report it as a gap.
        tunnels = await self._optional(f"{prefix}/vpn/site-to-site-tunnels", gaps, Read.TUNNELS)
        limit = asyncio.Semaphore(8)
        devices = await self._details(
            f"{prefix}/devices", devices, limit, gaps, Read.PORTS, Read.LINKS
        )
        networks = await self._details(f"{prefix}/networks", networks, limit, gaps, Read.NETWORKS)
        snapshot = parse(
            self.id, self.site,
            {Read.DEVICES: devices, Read.CLIENTS: clients,
             Read.NETWORKS: networks, Read.FIREWALL: rules},
            {row["id"]: row["name"] for row in zones if isinstance(row.get("name"), str)},
        )  # fmt: skip
        snapshot.tunnels = _tunnels(self.id, tunnels, snapshot.devices)
        snapshot.gaps = sorted(gaps.union(snapshot.gaps))
        if self._private is not None:
            private = await self._private.snapshot()
            combined = merge([Report(self.id, TYPE, self.site, private),
                              Report(self.id, TYPE, self.site, snapshot)])  # fmt: skip
            return SourceSnapshot(
                devices=combined.devices, networks=combined.networks, clients=combined.clients,
                firewall=combined.firewall, tunnels=join_tunnels(private.tunnels, snapshot.tunnels),
                gaps=snapshot.gaps,
            )  # fmt: skip
        return snapshot

    async def _details(
        self,
        path: str,
        rows: list[dict[str, Any]],
        limit: asyncio.Semaphore,
        gaps: set[str],
        *reads: Read,
    ) -> list[dict[str, Any]]:
        async def detail(row: dict[str, Any]) -> dict[str, Any]:
            try:
                async with limit:
                    response = await self._client.get(f"{self._prefix}/{path}/{UUID(row['id'])}")
                found = _object(check(response))
                if found.get("id") != row["id"]:
                    raise SourceError(Problem.ANSWER)
                # The overview's feature list and the detail's feature object have different shapes.
                return {**row, **found, "features": row.get("features")}
            except SourceError as exc:
                if exc.problem not in (Problem.PERMISSION, Problem.ANSWER):
                    raise
            except ValueError:
                pass
            gaps.update(read.value for read in reads)
            return row

        # Drain all requests before the caller can close the HTTP client on failure.
        completed = await asyncio.gather(*(detail(row) for row in rows), return_exceptions=True)
        for result in completed:
            if isinstance(result, BaseException):
                raise result
        return [result for result in completed if isinstance(result, dict)]

    async def _site_path(self) -> str:
        sites = await self._pages("sites")
        matches = [row for row in sites if self._controller_site in (
            row["id"], row.get("internalReference"), row.get("name")
        )]  # fmt: skip
        if len(matches) != 1:
            raise SourceError(Problem.ANSWER)
        if self._private is not None:
            ref = matches[0].get("internalReference")
            if not isinstance(ref, str) or re.fullmatch(r"[a-zA-Z0-9_-]+", ref) is None:
                raise SourceError(Problem.ANSWER)
            self._private.unifi_site = ref
        try:
            return f"sites/{UUID(matches[0]['id'])}"
        except ValueError as exc:
            raise SourceError(Problem.ANSWER) from exc

    async def act(
        self, action: Action, target: dict[str, Any], params: dict[str, Any]
    ) -> dict[str, Any]:
        if action not in self.actions:
            raise Unsupported(f"UniFi Network API cannot {action}")
        prefix = await self._site_path()
        if self._private is not None and action not in UnifiApi.actions:
            return await self._private.act(action, target, params)
        mac = norm_mac(str(target.get("mac") or ""))
        devices = await self._pages(f"{prefix}/devices")
        matches = [row for row in devices if mac and norm_mac(
            str(row.get("macAddress") or "")) == mac]  # fmt: skip
        if len(matches) != 1:
            raise SourceError(Problem.ANSWER)
        path = f"{self._prefix}/{prefix}/devices/{UUID(matches[0]['id'])}"
        command = "RESTART"
        if action == Action.POE_CYCLE:
            path += f"/interfaces/ports/{int(params['port'])}"
            command = "POWER_CYCLE"
        response = await self._client.post(f"{path}/actions", json={"action": command})
        if not response.is_success:
            response.raise_for_status()
        return {}

    async def undo(
        self, action: Action, target: dict[str, Any], params: dict[str, Any], result: dict[str, Any]
    ) -> None:
        """Only changes carried out by the private API can have a rollback."""
        if self._private is not None and action not in UnifiApi.actions:
            await self._site_path()
            await self._private.undo(action, target, params, result)

    async def close(self) -> None:
        await self._client.aclose()
        if self._private is not None:
            await self._private.close()
