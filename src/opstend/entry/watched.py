"""Which ports of other servers a server has to watch for what it sends on.

A port that a server keeps for the public entry, or for the applications wired to an AI
engine, is open to the addresses of the servers these run on. Such a server also sends on
what its containers and virtual machines open, under that same address. So it is told
which ports these are, and drops what it would send on to them without an approved way
(`entry.hostside.watch_lines`)."""

from __future__ import annotations

from opstend.entry.hostside import Guard, Reach, Watched


def per_host(
    guards: dict[str, list[Guard]],
    ways: dict[str, set[Reach]],
    addresses: dict[str, str],
) -> dict[str, list[Watched]]:
    """`guards`: by the server that keeps the port; `ways`: the approved ways of the
    applications on each server; `addresses`: of each server."""
    found: dict[str, dict[tuple[str, int, str], set[str]]] = {}
    for target, held in guards.items():
        for g in held:
            # A virtual machine with an approved way is sent on by its server too.
            approved = {
                addresses.get(host, "")
                for host, reach in ways.items()
                if g.protocol == "tcp"
                and any((r.address, r.port) == (g.address, g.port) for r in reach)
            }
            for host, address in addresses.items():
                if host == target or address not in g.sources:
                    continue
                key = (g.address, g.port, g.protocol)
                found.setdefault(host, {}).setdefault(key, set()).update(
                    s for s in (*g.sources, *approved) if s
                )
    return {
        host: [
            Watched(
                address=address,
                port=port,
                protocol="udp" if protocol == "udp" else "tcp",
                sources=tuple(sources),
            )
            for (address, port, protocol), sources in sorted(ports.items())
        ]
        for host, ports in sorted(found.items())
    }
