"""The Proxmox server that carries OpsTend's own container (or VM), issue #992.

It joins the fleet as a managed node, and unlike any other managed node it may run the
system services: whoever is root there can read the guest anyway, and the guest itself
may not be able to run containers. The proof is the way it got its join code: only root
on that server can reach into the guest, where `opstend carrier-join` asks the running
OpsTend with a key that only root and OpsTend can read. A node that merely says it is the
carrier, or any other managed node, is not.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

from opstend.core.models import Node, Trust, trust_of

META = "carrier"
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


def is_carrier(store: Any, node: Node) -> bool:
    found = recorded(store)
    return (
        found.get("node") == node.id
        and found.get("address") == node.address
        and trust_of(node.labels) == Trust.MANAGED
    )
