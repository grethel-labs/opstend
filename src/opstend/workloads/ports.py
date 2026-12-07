"""Ports that programs already hold on a host, read from the host itself.

An application cannot start when something else listens on a port it publishes: a
program on every address (`0.0.0.0`) blocks that port on each address of the host,
including the fixed address of an application; a program on one address blocks only
that address. OpsTend knows the ports of its own applications and of itself; what else
runs on a machine only the machine knows, so the pre-flight asks it (`ss`).
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("opstend.ports")

# What `ss` prints for "every IPv4 address": 0.0.0.0, and * when one socket serves IPv4
# and IPv6. `[::]` is IPv6 only, which a published IPv4 port does not meet.
EVERY_ADDRESS = "0.0.0.0"  # noqa: S104 - the address meaning all addresses
LISTENERS = ["ss", "-Htulnp"]
PROGRAM = re.compile(r'\(\("([^"]+)"')


@dataclass(frozen=True)
class Listener:
    """A socket something listens on."""

    address: str
    port: int
    protocol: str  # tcp or udp
    program: str = ""  # empty when the machine did not say

    @property
    def everywhere(self) -> bool:
        return self.address == EVERY_ADDRESS


def parse_listeners(output: str) -> list[Listener]:
    """The listening sockets of `ss -Htulnp`: Netid State Recv-Q Send-Q Local Peer Process."""
    found = []
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[0] not in ("tcp", "udp"):
            continue
        address, _, port = fields[4].rpartition(":")
        address = address.strip("[]").partition("%")[0]
        if not port.isdigit():
            continue
        program = PROGRAM.search(" ".join(fields[6:]))
        found.append(
            Listener(
                EVERY_ADDRESS if address == "*" else address,
                int(port),
                fields[0],
                program.group(1) if program else "",
            )
        )
    return found


async def read_listeners(runner: Any, timeout: float = 15) -> list[Listener] | None:
    """What listens on the machine behind `runner`; None when it could not be asked (that
    is not "nothing": the deployment itself will then show what is taken)."""
    try:
        seen = await asyncio.wait_for(runner.run(LISTENERS, check=False, timeout=timeout), timeout)
    except Exception as exc:  # a host that does not answer, however it fails
        log.info("could not read what listens on a host: %s", exc)
        return None
    return parse_listeners(seen.stdout) if seen.code == 0 else None
