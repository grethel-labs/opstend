"""The way back of a host update: a snapshot before, a check after, and going back.

Before OpsTend installs the updates of a Linux machine, it takes a way back where one
exists:

* **Proxmox**: the machine is a VM or container on a Proxmox VE that OpsTend manages
  (recognised by its network cards: a MAC address of the machine is one of the guest's).
  OpsTend takes a Proxmox snapshot of the guest and, to go back, rolls the guest back
  and starts it again. Not when OpsTend itself runs on the machine: going back would also
  turn back OpsTend's own data.
* **snapper**: openSUSE and SUSE Linux Enterprise with a btrfs root that snapper manages
  (their default). OpsTend takes a pre and a post snapshot and, to go back, runs
  `snapper rollback` and reboots. /var is a subvolume of its own there, so OpsTend's own
  data is not turned back.

ZFS roots are left out: a running root file system cannot be rolled back safely from
inside, and how a machine boots another dataset differs from one setup to the next.

After the update OpsTend checks the machine: if the update asks for it, it reboots;
the machine's agent must answer and its OpsTend node, if any, be healthy within the
reboot patience; no service may have failed that did not fail before. If the package
manager fails or the check fails, OpsTend goes back. Once the update proved good, the
snapshots of earlier updates are removed and the newest is kept as the way back until
the next update proved good.

Without a way back the job preview says so before anyone approves.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from opstend.core.jobs import Step
from opstend.i18n import tr

KIND = "host_way_back"  # store: host id -> the way back of its last update
PROXMOX = "proxmox"
SNAPPER = "snapper"
TAG = "rollback"  # host tag from the inventory: rollback=snapper
# Distributions whose btrfs layout `snapper rollback` boots from.
SNAPPER_OS = {"opensuse-leap", "opensuse-tumbleweed", "sles", "sled", "sles_sap"}
SNAPPER_DESCRIPTION = "OpsTend update"
RETRY_REFUSED = timedelta(days=7)  # a snapshot Proxmox refused is tried again after this

# The states of a way back.
TAKEN = "taken"
PROVED = "proved"  # the update proved good: the way back is kept, but not taken
WENT_BACK = "went_back"


@dataclass
class Way:
    way: str = ""  # PROXMOX, SNAPPER or "" (none)
    reason: str = ""  # without a way back: why
    guest: str = ""  # PROXMOX: the guest id


def _tags(doc: dict[str, Any]) -> list[str]:
    return list(doc.get("tags") or [])


def guest_of(store: Any, host: dict[str, Any]) -> list[str]:
    """The Proxmox guests that are this machine, by MAC address."""
    macs = {m.lower() for m in host.get("macs") or []}
    return [
        g["id"]
        for g in store.list("guest")
        if str(g.get("id", "")).startswith("pve:")
        and macs & {str(n.get("mac") or "").lower() for n in g.get("nics") or []}
    ]


def find(store: Any, host_id: str, now: datetime | None = None) -> Way:
    """The way back an update of this machine can take, or why there is none."""
    host = store.get("host", host_id) or {}
    if host.get("platform") != "linux":
        return Way(reason=tr("OpsTend takes no snapshot of a Proxmox host itself"))
    last = store.get(KIND, host_id) or {}
    refused = last.get("refused") or {}
    recently = (
        bool(refused)
        and (now or datetime.now(UTC)) - datetime.fromisoformat(str(refused.get("at")))
        < RETRY_REFUSED
    )
    reasons: list[str] = []
    guests = guest_of(store, host)
    if len(guests) == 1:
        if any(n.get("host_id") == host_id for n in store.list("node")):
            reasons.append(
                tr(
                    "OpsTend itself runs on it, and going back to a Proxmox snapshot would "
                    "also turn back OpsTend's own data"
                )
            )
        elif recently and refused.get("way") == PROXMOX:
            reasons.append(
                tr(
                    "Proxmox could not take a snapshot of it on {date} ({reason})",
                    date=str(refused.get("at"))[:10],
                    reason=refused.get("reason") or "-",
                )
            )
        else:
            return Way(PROXMOX, guest=guests[0])
    elif len(guests) > 1:
        reasons.append(tr("more than one guest in Proxmox has one of its network cards"))
    if f"{TAG}={SNAPPER}" in _tags(host):
        if recently and refused.get("way") == SNAPPER:
            reasons.append(
                tr(
                    "snapper could not take a snapshot on {date} ({reason})",
                    date=str(refused.get("at"))[:10],
                    reason=refused.get("reason") or "-",
                )
            )
        else:
            return Way(SNAPPER)
    if not reasons:
        reasons.append(
            tr(
                "it is not a VM or container on a Proxmox VE that OpsTend manages, and its "
                "root file system has no snapper snapshots (openSUSE)"
            )
        )
    return Way(reason="; ".join(reasons))


def steps(host_id: str, security_only: bool, way: Way) -> list[Step]:
    """The steps of a host update: way back, update, check, keep."""
    patch = Step(
        action="host.patch",
        params={"host": host_id, "security_only": security_only, "way_back": way.way},
    )
    if not way.way:
        return [patch]
    take = {"host": host_id, "way": way.way, "security_only": security_only}
    if way.guest:
        take["guest"] = way.guest
    return [
        Step(action="host.update_snapshot", params=take),
        patch,
        Step(action="host.update_check", params={"host": host_id, "way": way.way}),
        Step(action="host.update_keep", params={"host": host_id, "way": way.way}),
    ]


def snapshot_name(job_id: str) -> str:
    """A Proxmox snapshot name: a letter first, at most 40 characters."""
    return "opstend-update-" + re.sub(r"[^A-Za-z0-9_-]", "", job_id)[:24]


def parse_failed_units(text: str) -> set[str]:
    """`systemctl list-units --failed --plain --no-legend`: the unit is the first word."""
    return {line.split()[0] for line in text.splitlines() if line.split()}


def parse_number(text: str) -> int:
    """`snapper --print-number`: the number of the snapshot it made."""
    m = re.search(r"^\s*(\d+)\s*$", text, re.M)
    if m is None:
        raise ValueError("snapper did not say the number of its snapshot")
    return int(m.group(1))


def parse_snapper_configs(text: str) -> bool:
    """`snapper list-configs`: whether a configuration covers the root file system."""
    for line in text.splitlines():
        cols = [c.strip() for c in line.split("|")]
        if len(cols) >= 2 and cols[1] == "/":
            return True
    return False


def record(store: Any, host_id: str) -> dict[str, Any]:
    return dict(store.get(KIND, host_id) or {"id": host_id})


def taken(
    before: dict[str, Any], job_id: str, way: str, at: datetime, **found: Any
) -> dict[str, Any]:
    """The record after a way back was taken. A way back of an earlier update that proved
    good is removed once this update proved good; one that was never confirmed is
    removed too (its update failed and went back, or never finished)."""
    earlier = list(before.get("earlier") or [])
    current = before.get("current")
    if current:
        earlier.append(current)
    return {
        "id": before["id"],
        "current": {"job": job_id, "way": way, "state": TAKEN, "at": at.isoformat(), **found},
        "earlier": earlier,
    }
