"""Firewall policies of a UniFi gateway as a job: `network.unifi_firewall`.

One job adds policies between addresses of the site's networks, or removes some OpsTend
added earlier. UniFi rules hold between two zones, so an address stands for the zone of
the narrowest network it is in, and one change may become one policy per target zone.

The policies are worked out when the job is prepared and are part of it: what a person
approves is exactly what is sent. Each carries a mark of its job in the description. By
that mark OpsTend finds its policies again, also after an answer that never came, and it
removes nothing without such a mark.

Unlike a Proxmox host, a UniFi gateway has no timer of its own that takes a change back:
if OpsTend loses the gateway, only a person can. The preview says so, and a policy that
blocks one of OpsTend's own nodes is refused.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import secrets
from typing import TYPE_CHECKING, Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from opstend import i18n
from opstend.core.jobs import PERSON, Context, Job, JobError, Step
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.network import modules as network_modules
from opstend.network.sources import SourceError
from opstend.network.sources.unifi_api import UnifiApi

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.network.unifi")

ACTION = "network.unifi_firewall"
MARK = re.compile(r"\[opstend:([0-9a-f]{12})\]")
PORT = re.compile(r"^(\d{1,5})(?:-(\d{1,5}))?$")
NUMBERS = {"tcp": 6, "udp": 17}
MOST = 20  # addresses on one side, policies in one job
# What a policy holds that a person approved; UniFi adds id, index and metadata.
KEPT = ("name", "description", "enabled", "action", "source", "destination",
        "ipProtocolScope", "loggingEnabled")  # fmt: skip

Address = ipaddress.IPv4Network


class PolicyChange(BaseModel):
    """Add policies (`source_addresses`, `destination`), or remove OpsTend's own (`remove`)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", max_length=60)
    action: Literal["allow", "block"] = "allow"
    source_addresses: list[str] = Field(default_factory=list, max_length=MOST)
    destination: list[str] = Field(default_factory=list, max_length=MOST)
    protocol: Literal["any", "tcp", "udp", "tcp_udp"] = "any"
    ports: list[str] = Field(default_factory=list, max_length=MOST)
    enabled: bool = True
    remove: list[str] = Field(default_factory=list, max_length=MOST)


class PolicyError(ValueError):
    pass


def source_of(rt: Runtime, source_id: str) -> UnifiApi:
    """The UniFi console a name or id means (or the only one there is)."""
    found = [s for s in network_modules.sources(rt) if isinstance(s, UnifiApi)]
    wanted = source_id.strip().lower()
    match = [s for s in found if wanted in (s.id.lower(), s.name.lower())]
    if not match and len(found) == 1:
        match = found
    if len(match) != 1:
        raise PolicyError(tr("OpsTend knows no UniFi console called {name}.", name=source_id))
    return match[0]


def _address(text: str) -> Address:
    try:
        return ipaddress.IPv4Network(text.strip(), strict=False)
    except ValueError as exc:
        raise PolicyError(
            tr("{address} is not an IPv4 address or network.", address=text[:60])
        ) from exc


def _ports(texts: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for text in texts:
        found = PORT.fullmatch(text.strip())
        first, last = (int(found[1]), int(found[2] or found[1])) if found else (0, 0)
        if not 1 <= first <= last <= 65535:
            raise PolicyError(tr("{port} is not a port or port range.", port=text[:20]))
        out.append(
            {"type": "PORT_NUMBER", "value": first}
            if first == last
            else {"type": "PORT_NUMBER_RANGE", "start": first, "stop": last}
        )
    return out


class Site:
    """The networks and zones of the console, as far as addresses need them."""

    def __init__(self, networks: list[dict[str, Any]], zones: list[dict[str, Any]]) -> None:
        self.names = {str(z["id"]): str(z.get("name") or z["id"]) for z in zones}
        by_network = {str(n): str(z["id"]) for z in zones for n in z.get("networkIds") or []}
        self.networks: list[tuple[Address, str]] = []
        for row in networks:
            ip = row.get("ipv4Configuration") or {}
            zone = row.get("zoneId") or by_network.get(str(row["id"]))
            if zone and "hostIpAddress" in ip and "prefixLength" in ip:
                net = _address(f"{ip['hostIpAddress']}/{ip['prefixLength']}")
                self.networks.append((net, str(zone)))
        self.networks.sort(key=lambda n: -n[0].prefixlen)  # the narrowest first

    def zone(self, address: Address) -> str:
        for net, zone in self.networks:
            if address.subnet_of(net):
                return zone
        raise PolicyError(
            tr("{address} is in no network of this UniFi console.", address=plain(address))
        )

    def grouped(self, texts: list[str]) -> dict[str, list[Address]]:
        out: dict[str, list[Address]] = {}
        for address in map(_address, texts):
            found = out.setdefault(self.zone(address), [])
            if address not in found:
                found.append(address)
        return out


def plain(address: Address) -> str:
    return str(address.network_address) if address.prefixlen == 32 else str(address)


def _match(zone: str, addresses: list[Address], ports: list[dict[str, Any]]) -> dict[str, Any]:
    items = [
        {"type": "IP_ADDRESS" if a.prefixlen == 32 else "SUBNET", "value": plain(a)}
        for a in addresses
    ]
    what: dict[str, Any] = {
        "type": "IP_ADDRESS",
        "ipAddressFilter": {"type": "IP_ADDRESSES", "matchOpposite": False, "items": items},
    }
    if ports:
        what["portFilter"] = {"type": "PORTS", "matchOpposite": False, "items": ports}
    return {"zoneId": zone, "trafficFilter": what}


def policies(change: PolicyChange, site: Site, mark: str) -> list[dict[str, Any]]:
    """The policies to send, one per pair of zones."""
    if not change.name.strip() or not change.name.isprintable():
        raise PolicyError(tr("The policy needs a name."))
    if not change.source_addresses or not change.destination:
        raise PolicyError(tr("Say from which addresses to which the policy holds."))
    if change.ports and change.protocol == "any":
        raise PolicyError(tr("Ports need a protocol: tcp, udp or tcp_udp."))
    ports = _ports(change.ports)
    scope: dict[str, Any] = {"ipVersion": "IPV4"}
    if change.protocol == "tcp_udp":
        scope["protocolFilter"] = {"type": "PRESET", "preset": {"name": "TCP_UDP"}}
    elif change.protocol != "any":
        scope["protocolFilter"] = {
            "type": "PROTOCOL_NUMBER",
            "matchOpposite": False,
            "protocolNumber": NUMBERS[change.protocol],
        }
    sources, targets = site.grouped(change.source_addresses), site.grouped(change.destination)
    pairs = [(a, b) for a in sources for b in targets]
    if len(pairs) > MOST:
        raise PolicyError(tr("These are too many zones for one job. Split the change."))
    action: dict[str, Any] = {"type": "BLOCK"}
    if change.action == "allow":
        # Answers come back; nothing over there may open a connection because of it.
        action = {"type": "ALLOW", "allowReturnTraffic": True}
    out = []
    for i, (a, b) in enumerate(pairs, 1):
        name = change.name.strip() + (f" {i}/{len(pairs)}" if len(pairs) > 1 else "")
        out.append(
            {
                "name": name,
                "description": f"Made by OpsTend [opstend:{mark}]",
                "enabled": change.enabled,
                "action": action,
                "source": _match(a, sources[a], []),
                "destination": _match(b, targets[b], ports),
                "ipProtocolScope": scope,
                "loggingEnabled": False,
            }
        )
    return out


def _nodes(rt: Any) -> list[Address]:
    out = []
    for node in rt.fleet().nodes():
        try:
            out.append(ipaddress.IPv4Network(str(node.address)))
        except ValueError:
            continue  # a name, or IPv6: these policies are IPv4
    return out


def _spares_opstend(rt: Any, change: PolicyChange) -> None:
    if change.action != "block":
        return
    for text in [*change.source_addresses, *change.destination]:
        address = _address(text)
        for node in _nodes(rt):
            if node.subnet_of(address):
                raise PolicyError(
                    tr(
                        "{address} holds {node}, a node of OpsTend. Blocking it could cut "
                        "OpsTend off from the gateway, and then it cannot take this back.",
                        address=plain(address),
                        node=plain(node),
                    )
                )


def is_ours(policy: dict[str, Any]) -> bool:
    origin = (policy.get("metadata") or {}).get("origin", "USER_DEFINED")
    return origin == "USER_DEFINED" and bool(MARK.search(str(policy.get("description") or "")))


def _values(side: dict[str, Any]) -> str:
    items = side.get("trafficFilter", {}).get("ipAddressFilter", {}).get("items") or []
    return ", ".join(str(i.get("value")) for i in items) or "*"


def _port_text(side: dict[str, Any]) -> str:
    items = side.get("trafficFilter", {}).get("portFilter", {}).get("items") or []
    return ", ".join(
        str(i["value"]) if "value" in i else f"{i.get('start')}-{i.get('stop')}" for i in items
    )


def _protocol(policy: dict[str, Any]) -> str:
    found = (policy.get("ipProtocolScope") or {}).get("protocolFilter")
    if not found:
        return ""
    names = {str(v): k for k, v in NUMBERS.items()}
    return names.get(str(found.get("protocolNumber")), "tcp+udp")


def line(policy: dict[str, Any], names: dict[str, str]) -> str:
    """One policy in one line, for the preview."""
    a, b = policy.get("source") or {}, policy.get("destination") or {}
    ports = _port_text(b)
    parts = [
        f"{(policy.get('action') or {}).get('type')} {_values(a)} "
        f"({names.get(str(a.get('zoneId')), '?')}) → {_values(b)} "
        f"({names.get(str(b.get('zoneId')), '?')})",
        _protocol(policy),
        f"port {ports}" if ports else "",
    ]
    return f"{policy.get('name')}: {' '.join(p for p in parts if p)}"


async def build(rt: Runtime, source_id: str, change: PolicyChange, user: str) -> Job:
    """The job, to be previewed. Reads the console, changes nothing."""
    source = source_of(rt, source_id)
    if change.remove:
        if change.source_addresses or change.destination:
            raise PolicyError(tr("Add policies or remove some, not both in one job."))
        there = {str(p["id"]): p for p in await source.policies()}
        for wanted in change.remove:
            if wanted not in there or not is_ours(there[wanted]):
                raise PolicyError(
                    tr("OpsTend removes only UniFi policies it made: {policy} is none.",
                       policy=wanted[:60])
                )  # fmt: skip
        params: dict[str, Any] = {
            "source": source.id,
            "remove": [
                {"id": i, **{k: there[i][k] for k in KEPT if k in there[i]}}
                for i in dict.fromkeys(change.remove)
            ],
        }
        title = tr("Remove firewall policies from {name}", name=source.name)
    else:
        _spares_opstend(rt, change)
        site = Site(await source.networks(), await source.zones())
        params = {"source": source.id, "add": policies(change, site, secrets.token_hex(6))}
        title = tr("Add the firewall policy {policy} on {name}", policy=change.name.strip(),
                   name=source.name)  # fmt: skip
    params[PERSON] = True
    return Job(
        title=title,
        category="network",
        target=f"network_source/{source.id}",
        requested_by=user,
        reason=tr("UniFi firewall policies change only after you approved the preview."),
        steps=[Step(action=ACTION, params=params)],
    )


class UnifiFirewall:
    """Adds or removes the policies a job carries."""

    name = ACTION
    category = "network"
    take_back_unconfirmed = True

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return params

    def _source(self, params: dict[str, Any]) -> UnifiApi:
        for found in network_modules.sources(self.rt):
            if found.id == params["source"] and isinstance(found, UnifiApi):
                return found
        raise JobError(tr("OpsTend has no connection to this UniFi console."))

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        source = self._source(params)
        try:
            names = {str(z["id"]): str(z.get("name") or z["id"]) for z in await source.zones()}
            there = await source.policies()
        except (SourceError, httpx.HTTPError) as exc:
            raise JobError(tr("The UniFi console could not be read: {reason}",
                              reason=i18n.in_one_line(exc, 200) or type(exc).__name__)) from exc  # fmt: skip
        lines = [tr("The firewall of {name}:", name=source.name)]
        for policy in params.get("remove") or []:
            lines.append(f"  - {line(policy, names)}")
        add = params.get("add") or []
        lines += [f"  + {line(policy, names)}" for policy in add]
        if add and not add[0]["enabled"]:
            lines.append(tr("The policy is added switched off: it has no effect yet."))
        elif add and add[0]["action"]["type"] == "ALLOW":
            lines.append(
                tr("Answers come back; the other side cannot open connections because of it.")
            )
        pairs = {(p["source"]["zoneId"], p["destination"]["zoneId"]) for p in add}
        others = [
            str(p.get("name"))
            for p in there
            if p.get("enabled")
            and (p.get("metadata") or {}).get("origin") == "USER_DEFINED"
            and ((p.get("source") or {}).get("zoneId"), (p.get("destination") or {}).get("zoneId"))
            in pairs
        ]
        if others:
            lines.append(
                tr(
                    "Policies you have between the same zones; one that comes first may decide "
                    "instead: {names}.",
                    names=", ".join(others[:10]),
                )
            )
        if params.get("remove"):
            lines.append(
                tr("If this is taken back, the policies are made anew, at the end of the order.")
            )
        lines.append(
            tr(
                "OpsTend reads the policies back and undoes everything if one is not as shown. "
                "A UniFi gateway has no timer that takes a change back by itself: if OpsTend "
                "loses the gateway, only you can undo it, in the UniFi app."
            )
        )
        return "\n".join(lines)

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        source = self._source(params)
        try:
            if params.get("remove"):
                there = {str(p["id"]): p for p in await source.policies()}
                for policy in params["remove"]:
                    now = there.get(policy["id"])
                    if now is not None and not (is_ours(now) and holds(now, policy)):
                        raise JobError(tr("The policy {policy} was changed since the preview.",
                                          policy=policy["name"]))  # fmt: skip
                for policy in params["remove"]:
                    if policy["id"] in there:
                        await source.delete_policy(policy["id"])
                return {"removed": [p["id"] for p in params["remove"]]}
            return {"made": [str((await source.create_policy(p))["id"]) for p in params["add"]]}
        except (SourceError, httpx.HTTPError, KeyError) as exc:
            clean = await self._undo(source, params)
            reason = i18n.in_one_line(exc, 300) or type(exc).__name__
            raise JobError(
                tr("UniFi refused the change: {reason}. Nothing of it was kept.", reason=reason)
                if clean
                else tr(
                    "UniFi refused the change: {reason}. Part of it may still be there; look "
                    "for policies made by OpsTend in the UniFi app.",
                    reason=reason,
                )
            ) from exc

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        there = await self._source(params).policies()
        if params.get("remove"):
            gone = {p["id"] for p in params["remove"]}
            return not any(p["id"] in gone for p in there)
        return all(any(holds(p, wanted) for p in there) for wanted in params["add"])

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        if not await self._undo(self._source(params), params):
            raise JobError(tr("The UniFi policies could not be put back."))

    async def _undo(self, source: UnifiApi, params: dict[str, Any]) -> bool:
        """Whether the console is as before: the job's own policies gone (found by their
        mark, so also one whose answer was lost), the removed ones there again."""
        try:
            there = await source.policies()
            marks = {m[1] for p in params.get("add") or [] if (m := MARK.search(p["description"]))}
            for policy in there:
                found = MARK.search(str(policy.get("description") or ""))
                if found and found[1] in marks and is_ours(policy):
                    await source.delete_policy(str(policy["id"]))
            for policy in params.get("remove") or []:
                if not any(holds(p, policy) for p in there):
                    await source.create_policy({k: v for k, v in policy.items() if k != "id"})
        except (SourceError, httpx.HTTPError) as exc:
            log.warning("could not take back UniFi policies: %s", exc)
            return False
        return True


def holds(there: Any, wanted: Any) -> bool:
    """Whether what the console has says at least what was wanted (it may add fields)."""
    if isinstance(wanted, dict):
        return isinstance(there, dict) and all(
            holds(there.get(k), v) for k, v in wanted.items() if k != "id"
        )
    if isinstance(wanted, list):
        return (
            isinstance(there, list)
            and len(there) == len(wanted)
            and all(any(holds(t, w) for t in there) for w in wanted)
        )
    return bool(there == wanted)
