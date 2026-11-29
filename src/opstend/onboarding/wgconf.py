"""Use a client configuration from your own WireGuard server.

Servers such as wg-easy, OPNsense, a Fritz!Box or a plain `wg-quick` setup export a
file for every client. Those files may contain commands (`PostUp` …) that wg-quick
would run as root, so OpsTend reads only the WireGuard settings it knows and refuses
anything else. The result is the same validated configuration OpsTend's own VPN
uses; nothing from the file reaches a shell.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field

from opstend.i18n import tr
from opstend.vpn import system

INTERFACE_KEYS = {"privatekey", "address", "dns", "mtu", "listenport"}
PEER_KEYS = {"publickey", "presharedkey", "allowedips", "endpoint", "persistentkeepalive"}
MAX_SIZE = 16 * 1024


class ConfigError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason  # safe to show


@dataclass
class ClientConfig:
    config: system.SystemConfig
    address: str  # the new host's address in the VPN
    notes: list[str] = field(default_factory=list)


def _sections(text: str) -> list[tuple[str, dict[str, list[str]]]]:
    sections: list[tuple[str, dict[str, list[str]]]] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            name = line.strip("[]").strip().lower()
            if name not in ("interface", "peer"):
                raise ConfigError(tr("Unknown section [{name}].", name=name[:20]))
            sections.append((name, {}))
            continue
        if not sections or "=" not in line:
            raise ConfigError(tr("This is not a WireGuard configuration."))
        key, value = (part.strip() for part in line.split("=", 1))
        allowed = INTERFACE_KEYS if sections[-1][0] == "interface" else PEER_KEYS
        if key.lower() not in allowed:
            raise ConfigError(
                tr(
                    "The line “{key}” is not accepted. Settings that run commands or change routing tables are refused; remove it and try again.",
                    key=key[:30],
                )
            )
        sections[-1][1].setdefault(key.lower(), []).append(value)
    return sections


def _one(values: dict[str, list[str]], key: str) -> str | None:
    found = values.get(key)
    return found[-1] if found else None


def _list(values: dict[str, list[str]], key: str) -> list[str]:
    return [v.strip() for line in values.get(key, []) for v in line.split(",") if v.strip()]


def parse(text: str, local_networks: list[str]) -> ClientConfig:
    """The validated configuration for the new host, and what was changed."""
    if len(text) > MAX_SIZE:
        raise ConfigError(tr("The configuration is too large."))
    sections = _sections(text)
    interfaces = [v for name, v in sections if name == "interface"]
    peers = [v for name, v in sections if name == "peer"]
    if len(interfaces) != 1 or not peers:
        raise ConfigError(tr("The configuration needs one [Interface] and at least one [Peer]."))
    own = interfaces[0]
    notes: list[str] = []
    addresses = [a for a in _list(own, "address") if ":" not in a]
    if not addresses:
        raise ConfigError(tr("The [Interface] has no IPv4 address."))
    address = ipaddress.IPv4Interface(addresses[0])
    if own.get("dns"):
        notes.append(tr("The DNS setting is not applied; the host keeps its own DNS."))
    wg_peers = []
    for values in peers:
        allowed = []
        for net in _list(values, "allowedips"):
            if ":" in net:
                continue  # IPv6 is not used by the cluster
            if ipaddress.ip_network(net, strict=False).prefixlen == 0:
                allowed += local_networks
                notes.append(
                    tr(
                        "“All traffic” was narrowed to your local networks ({networks}), so the host keeps its own internet connection.",
                        networks=", ".join(local_networks),
                    )
                )
            else:
                allowed.append(net)
        keepalive = _one(values, "persistentkeepalive")
        try:
            wg_peers.append(
                system.WgPeer(
                    public_key=_one(values, "publickey") or "",
                    preshared_key=_one(values, "presharedkey"),
                    allowed_ips=sorted(set(allowed)),
                    endpoint=_one(values, "endpoint"),
                    keepalive=int(keepalive) if keepalive and keepalive != "off" else 25,
                )
            )
        except ValueError as exc:
            raise ConfigError(
                tr(
                    "A [Peer] is invalid: only private networks may go through the VPN, and keys and endpoint must be valid."
                )
            ) from exc
    port = _one(own, "listenport")
    try:
        config = system.SystemConfig(
            role=system.Role.PEER,
            address=str(address),
            private_key=_one(own, "privatekey"),
            listen_port=int(port) if port else None,
            peers=wg_peers,
        )
    except ValueError as exc:
        raise ConfigError(
            tr("The [Interface] needs a valid private key and a private address.")
        ) from exc
    if not config.private_key:
        raise ConfigError(tr("The [Interface] needs a valid private key and a private address."))
    return ClientConfig(config, str(address.ip), notes)
