"""Whether this machine reaches the names an application requires (`requires.reach`).

`opstend reach-probe` reads `{"hosts": [...]}` and prints which of them accept a
connection on port 443. With `{"targets": [{"address", "port"}]}`, the targets the public
entry forwards TCP to, it prints for each why no connection opened ("" when one did). It
runs through the agent, so it takes names and addresses and nothing else, sends nothing,
and never connects to the machine itself or to its link (where cloud metadata lives).
"""

from __future__ import annotations

import ipaddress
import socket
from concurrent.futures import ThreadPoolExecutor

from pydantic import Field, field_validator

from opstend.core.models import Model
from opstend.deploy.needs import NAME

PORT = 443
TIMEOUT = 5.0
MOST = 64


def _off_limits(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast


class Target(Model):
    address: ipaddress.IPv4Address
    port: int = Field(ge=1, le=65535)

    @field_validator("address")
    @classmethod
    def _elsewhere(cls, value: ipaddress.IPv4Address) -> ipaddress.IPv4Address:
        if _off_limits(value):
            raise ValueError("a target outside this host is expected")
        return value


class Request(Model):
    hosts: list[str] = Field(default_factory=list, max_length=MOST)
    targets: list[Target] = Field(default_factory=list, max_length=MOST)

    @field_validator("hosts")
    @classmethod
    def _names(cls, value: list[str]) -> list[str]:
        for name in value:
            if name.startswith("*") or not NAME.fullmatch(name):
                raise ValueError(f"{name!r} is not a host name")
        return value


def _one(name: str) -> bool:
    try:
        found = socket.getaddrinfo(name, PORT, type=socket.SOCK_STREAM)
        for *_, address in found:
            ip = ipaddress.ip_address(address[0])
            if _off_limits(ip):
                continue
            try:
                with socket.create_connection((str(ip), PORT), timeout=TIMEOUT):
                    return True
            except OSError:
                continue
    except OSError:
        return False
    return False


def probe(names: list[str]) -> dict[str, bool]:
    if not names:
        return {}
    with ThreadPoolExecutor(max_workers=16) as pool:
        return dict(zip(names, pool.map(_one, names), strict=True))


def _why(target: Target) -> str:
    try:
        with socket.create_connection((str(target.address), target.port), timeout=TIMEOUT):
            return ""
    except ConnectionRefusedError:
        return "refused"
    except TimeoutError:
        return "timeout"
    except OSError:
        return "no_route"


def answer(wanted: Request) -> dict[str, bool] | dict[str, str]:
    if not wanted.targets:
        return probe(wanted.hosts)
    with ThreadPoolExecutor(max_workers=16) as pool:
        found = pool.map(_why, wanted.targets)
        return {f"{t.address}:{t.port}": why for t, why in zip(wanted.targets, found, strict=True)}
