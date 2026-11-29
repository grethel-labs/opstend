"""A fixed LAN address that belongs to a workload and moves with it.

Run as root through the host agent (``opstend service-address``). Only addresses
OpsTend added itself are ever removed, and an address that another machine answers
for is never claimed. The list is stored so a reboot restores it before the
containers start.
"""

from __future__ import annotations

import ipaddress
import json
import os
import shutil
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, field_validator

from opstend.vpn import system

STORE = Path("/etc/opstend/addresses.json")


class Action(StrEnum):
    CHECK = "check"
    ADD = "add"
    REMOVE = "remove"


def lan_address(value: str) -> str:
    """An IPv4 address with its prefix, inside a private network, such as 192.168.1.50/24."""
    try:
        iface = ipaddress.IPv4Interface(value)
    except ValueError as exc:
        raise ValueError(
            f"{value!r} is not an address with prefix, such as 192.168.1.50/24"
        ) from exc
    network = iface.network
    if "/" not in value or not 8 <= network.prefixlen <= 30:
        raise ValueError("give the address with its network prefix (/8 to /30)")
    if not iface.ip.is_private or iface.ip.is_loopback or iface.ip.is_link_local:
        raise ValueError("the fixed address must be a private LAN address")
    if iface.ip in (network.network_address, network.broadcast_address):
        raise ValueError("this is the network or broadcast address")
    return iface.with_prefixlen


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Action
    address: str

    @field_validator("address")
    @classmethod
    def _address(cls, value: str) -> str:
        return lan_address(value)


def stored() -> list[str]:
    try:
        return [lan_address(a) for a in json.loads(STORE.read_text())]
    except (OSError, ValueError):
        return []


def _store(addresses: list[str]) -> None:
    system._write_private(STORE, json.dumps(sorted(set(addresses))))


def _configured_here(ip: str) -> bool:
    links = json.loads(system._run(["ip", "-j", "-4", "addr", "show"]).stdout)
    return any(a.get("local") == ip for link in links for a in link.get("addr_info", []))


def _add(address: str) -> str:
    ip = str(ipaddress.IPv4Interface(address).ip)
    iface = system._lan_interface(address)
    if system._held_elsewhere(iface, ip):
        raise RuntimeError(f"{ip} is already used by another machine")
    system._run(["ip", "addr", "replace", f"{ip}/32", "dev", iface])
    if shutil.which("arping"):
        system._run(["arping", "-U", "-c", "3", "-I", iface, ip], check=False)
    return f"{ip} on {iface}"


def apply(request: Request) -> str:
    if os.geteuid() != 0:
        raise PermissionError("must run as root")
    mine = stored()
    ip = str(ipaddress.IPv4Interface(request.address).ip)
    ours = any(str(ipaddress.IPv4Interface(a).ip) == ip for a in mine)
    if request.action == Action.REMOVE:
        if not ours:
            return f"{ip} was not added by OpsTend; left alone"
        system._remove_vip(request.address)
        _store([a for a in mine if str(ipaddress.IPv4Interface(a).ip) != ip])
        return f"{ip} released"
    if not ours and _configured_here(ip):
        raise RuntimeError(f"{ip} is this machine's own address; choose a free one")
    iface = system._lan_interface(request.address)
    if request.action == Action.CHECK:
        return f"{ip} can be used on {iface}"
    done = _add(request.address)
    _store([*mine, request.address])
    system._service(True)
    return done


def restore() -> list[str]:
    """At boot: bring the stored addresses back, unless someone else holds them now."""
    done = []
    for address in stored():
        try:
            done.append(_add(address))
        except (RuntimeError, OSError) as exc:
            done.append(str(exc))
    return done
