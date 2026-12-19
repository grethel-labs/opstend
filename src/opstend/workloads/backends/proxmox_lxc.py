"""Proxmox containers (LXC made from the application's OCI image) as the runtime of units.

Filled in by the following commits of this branch.
"""

from __future__ import annotations

from typing import Any

from opstend.workloads.backends import Kind


class ProxmoxLxcBackend:
    name: str = "proxmox-lxc"
    kind: Kind = Kind.CONTAINER

    def unavailable(self, w: Any, host: Any, store: Any) -> str:
        return "not ready yet"


PROXMOX_LXC = ProxmoxLxcBackend()
