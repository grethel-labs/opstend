"""Where a node is reached (#923). A node is installed with an address in its
configuration file. Once a change of address was confirmed and applied, the cluster's
record of it counts instead, on every node and after every restart."""

from __future__ import annotations

import json
from typing import Any

META = "followed_addresses"  # node id -> the confirmed address


def of(store: Any, node_id: str, configured: str) -> str:
    found: dict[str, str] = json.loads(store.meta(META) or "{}")
    return found.get(node_id) or configured
