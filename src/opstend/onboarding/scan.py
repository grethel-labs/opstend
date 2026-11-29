"""Find hosts that can be added: Proxmox VE, Linux servers, UniFi and waiting OpsTend nodes.

The scan reads only public banners (SSH greeting, the Proxmox API server header,
UniFi status) in private networks. Nothing is logged in to and nothing is changed.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import re
import socket
import ssl
from collections.abc import Iterable
from typing import Any

from opstend.cluster.discovery import Prober, scan_targets

OS_HINTS = (
    (r"Debian-\S*deb13", "Debian 13"),
    (r"Debian-\S*deb12", "Debian 12"),
    (r"Debian", "Debian"),
    (r"Ubuntu-3ubuntu1[3-9]", "Ubuntu 24.04+"),
    (r"Ubuntu", "Ubuntu"),
    (r"Raspbian", "Raspberry Pi OS"),
    (r"FreeBSD", "FreeBSD"),
    (r"Windows", "Windows"),
    (r"dropbear", "embedded Linux"),
)


def os_hint(banner: str) -> str:
    for pattern, name in OS_HINTS:
        if re.search(pattern, banner, re.I):
            return name
    return "Linux"


def suggested_networks(addresses: Iterable[str], extra: Iterable[str] = ()) -> list[str]:
    """The /24 of every known node address plus configured subnets (private only)."""
    out: list[str] = []
    for cidr in extra:
        out.append(str(ipaddress.ip_network(cidr, strict=False)))
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        if ip.version == 4 and ip.is_private and not ip.is_loopback:
            out.append(str(ipaddress.ip_network(f"{ip}/24", strict=False)))
    return list(dict.fromkeys(out))


async def reverse_name(address: str) -> str | None:
    loop = asyncio.get_running_loop()
    with contextlib.suppress(OSError, TimeoutError):
        name, _ = await asyncio.wait_for(loop.getnameinfo((address, 0), socket.NI_NAMEREQD), 1.5)
        return name.split(".")[0]
    return None


async def certificate_fingerprint(address: str, port: int, timeout: float = 15) -> tuple[str, str]:
    """SHA-256 fingerprint and PEM of the server certificate, for the person to confirm."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # we only read the certificate; trust comes from the person
    _reader, writer = await asyncio.wait_for(
        asyncio.open_connection(address, port, ssl=ctx), timeout
    )
    try:
        sslobj = writer.get_extra_info("ssl_object")
        der = sslobj.getpeercert(binary_form=True)
    finally:
        writer.close()
    if not der:
        raise ConnectionError("the server sent no certificate")
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i : i + 2] for i in range(0, 64, 2)), ssl.DER_cert_to_PEM_cert(der)


def describe(candidate: Any, name: str | None, managed: dict[str, str]) -> dict[str, Any]:
    detail = dict(candidate.detail)
    kind = candidate.kind
    os_name = None
    if kind == "linux":
        os_name = os_hint(detail.get("ssh", ""))
        if os_name == "Windows":
            kind = "other"
    return {
        "address": candidate.address,
        "kind": kind,
        "name": name or candidate.name,
        "os": os_name,
        "detail": detail,
        "managed": managed.get(candidate.address),
    }


async def scan(
    cidrs: Iterable[str], managed: dict[str, str], prober: Prober | None = None
) -> list[dict[str, Any]]:
    """All candidates in `cidrs`, one entry per address (the most specific kind wins)."""
    hosts = scan_targets(cidrs)
    prober = prober or Prober()
    found: dict[str, Any] = {}
    rank = {"opstend-node": 0, "proxmox": 1, "unifi": 2, "linux": 3}
    for group in await asyncio.gather(*(prober.probe(h) for h in hosts)):
        for c in sorted(group, key=lambda c: rank.get(c.kind, 9)):
            found.setdefault(c.address, c)
    names = await asyncio.gather(*(reverse_name(a) for a in found))
    out = [describe(c, n, managed) for (_, c), n in zip(found.items(), names, strict=True)]
    return sorted(
        out,
        key=lambda e: (
            e["managed"] is not None,
            tuple(int(p) for p in e["address"].split(".")) if "." in e["address"] else (),
        ),
    )
