"""Whether this machine reaches the names an application requires (`requires.reach`).

`opstend reach-probe` reads `{"hosts": [...]}` and prints which of them accept a
connection on port 443. It runs through the agent, so it takes names and nothing else,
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


class Request(Model):
    hosts: list[str] = Field(max_length=MOST)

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
            if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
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
