"""Whether OpsTend's role in a Proxmox system has every privilege it was given
(`onboarding.proxmox.FULL_PRIVILEGES`). A role made before the owner's decision has fewer;
the security scan says so (`security.proxmox_checks`) and stores what is missing in the
store meta `proxmox.role.<cluster>`, so self-management can bring it up to date
(`proxmox.on_node`)."""

from __future__ import annotations

from typing import Any

from opstend.onboarding.proxmox import FULL_PRIVILEGES


def privileges(present: str | list[str] | dict[str, Any]) -> set[str]:
    """The privileges a role has, from the shapes Proxmox gives: `GET /access/roles/{id}`
    answers `{"VM.Audit": 1, …}`, the list of roles and `pveum` a comma-separated text."""
    if isinstance(present, dict):
        return {str(k) for k, v in present.items() if v not in (0, False, "0", None)}
    items = present.split(",") if isinstance(present, str) else present
    return {str(p).strip() for p in items if str(p).strip()}


def missing(present: str | list[str] | dict[str, Any]) -> set[str]:
    """The privileges of `FULL_PRIVILEGES` the role lacks."""
    return set(FULL_PRIVILEGES - privileges(present))
