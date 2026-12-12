"""OpsTend's site VPN as tunnels: one from the hub to every peer, for the network
overview and the topology map. The leader derives them with every inventory round."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from opstend.core.models import Node, Tunnel
from opstend.vpn.manager import Access, Vpn

# WireGuard renews a session every two minutes while it is in use, and peers keep it in
# use (keepalive): a handshake older than this means the tunnel is gone.
UP_SECONDS = 180


def derive(vpn: Vpn, status: dict[str, Any] | None, nodes: list[Node], now: int) -> list[Tunnel]:
    """The tunnels of `vpn`; `status` is what the hub reports (None: it did not answer)."""
    host_of = {n.id: n.host_id or n.id for n in nodes}
    by_name = {n.name: n.host_id or n.id for n in nodes}
    live = {p.get("public_key"): p for p in (status or {}).get("peers", [])}
    hub = host_of.get(vpn.hub_node, vpn.hub_node)
    out = []
    for peer in vpn.peers:
        other = (peer.node_id and host_of.get(peer.node_id)) or by_name.get(peer.name)
        seen = live.get(peer.public_key) or {}
        at = int(seen.get("latest_handshake") or 0)
        up = None if status is None else bool(at) and now - at < UP_SECONDS
        out.append(
            Tunnel(
                id=f"vpn:{peer.address}",
                name=peer.name,
                a_host=hub,
                b_host=other or f"vpn-peer:{peer.name}",
                networks=list(vpn.networks) if peer.access == Access.NETWORK else [],
                up=up,
                handshake_at=datetime.fromtimestamp(at, UTC) if at else None,
                source="vpn",
                source_id="site",
                remote=seen.get("endpoint") or peer.endpoint,
            )
        )
    return out
