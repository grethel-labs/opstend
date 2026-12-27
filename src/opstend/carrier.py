"""The Proxmox server that carries OpsTend's own container (or VM), issue #992.

It joins the fleet as a managed node, and unlike any other managed node it may run the
system services: whoever is root there can read the guest anyway, and the guest itself
may not be able to run containers. The proof is the way it got its join code: only root
on that server can reach into the guest, where `opstend carrier` asks the running OpsTend
with a key that only root and OpsTend can read. The code is short-lived and works once, and
what is recorded counts only for the node that then speaks from the server's own address
(where its messages really come from, not what it says about itself). The same code used
anywhere else joins an ordinary managed node. So does a node that merely says it is the
carrier.

When the guest moves to another server of a Proxmox cluster, what runs on the old one keeps
running and stays managed; nothing new of OpsTend's own services is placed there.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

from opstend.core.models import Guest, Node, Trust, trust_of

META = "carrier"
CODE_MINUTES = 10
KEY_FILE = "local.key"
HEADER = "x-opstend-local"


def key(data_dir: Path) -> str:
    """The key of the local door, made by whoever asks first (root or the service)."""
    path = data_dir / KEY_FILE
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        value = secrets.token_hex(32)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600)
        path.write_text(value)
        return value


def recorded(store: Any) -> dict[str, str]:
    return dict(json.loads(store.meta(META) or "{}"))


def is_carrier(store: Any, node: Node, seen: str | None) -> bool:
    """`seen`: the address the node's messages come from."""
    found = recorded(store)
    return (
        found.get("node") == node.id
        and found.get("address") == node.address
        and seen == node.address
        and trust_of(node.labels) == Trust.MANAGED
    )


def moved_to(store: Any, node: Node, guests: list[Guest]) -> str | None:
    """The host that runs OpsTend's guest now, when Proxmox shows it on another one than
    `node`'s. None while it is where it was, or Proxmox does not say."""
    found = recorded(store)
    where = {
        g.host_id
        for g in guests
        if g.native_id == found.get("vmid") and g.name == found.get("guest") and not g.template
    }
    if not where or node.host_id in where:
        return None
    return sorted(where)[0]
