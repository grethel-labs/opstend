"""Which updates of a Linux machine OpsTend installs by itself, in the maintenance window.

Where OpsTend can tell security updates apart (see `updates.host_security`), it installs
those by itself: apt and dnf mark them, zypper on openSUSE Leap and SUSE Linux
Enterprise through patches, and on Alpine, openSUSE Tumbleweed and Arch Linux OpsTend
compares each update with its vulnerability data.

On Alpine and openSUSE "automatic" installs all updates while that data is missing:
installing nothing would leave known holes open. The mode "security" chosen on purpose
installs nothing then, and the machine's update view says why.

Arch Linux supports only complete upgrades. In the mode "security" a pending security
update brings all updates; without one it waits. Because that still changes much at once,
Arch waits for a person unless the mode is chosen. Each machine can be set otherwise.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from opstend.i18n import joined, tr
from opstend.updates import host_security, host_way_back

# One document per machine: {"id", "updates", "keep_passwords", "declined_job"}.
KIND = "host_settings"


class Mode(StrEnum):
    AUTO = "auto"  # what suits the distribution, see DEFAULT
    SECURITY = "security"
    ALL = "all"
    MANUAL = "manual"  # only when a person starts it


DEFAULT = {
    "apt": Mode.SECURITY,
    "dnf": Mode.SECURITY,
    "zypper": Mode.SECURITY,
    "apk": Mode.SECURITY,
    "pacman": Mode.MANUAL,
}
# Where security updates can be told apart: by the package manager (apt, dnf, zypper
# on Leap and SLES) or by OpsTend's vulnerability data (apk on Alpine, zypper on
# Tumbleweed, pacman on Arch Linux). Which one a machine has: `host_security.source_of`.
KNOWS_SECURITY = {"apt", "dnf", "zypper", "apk", "pacman"}
# Where "automatic" installs everything while the vulnerability data is missing.
ALL_WITHOUT_DATA = {"apk", "zypper"}


def manager_of(host: Any) -> str:
    return host_security.manager_of(host)


def knows_security(host: Any) -> bool:
    return manager_of(host) in KNOWS_SECURITY and bool(host_security.source_of(host))


def chosen(store: Any, host_id: str) -> Mode:
    doc = store.get(KIND, host_id) or {}
    try:
        return Mode(doc.get("updates", Mode.AUTO))
    except ValueError:
        return Mode.AUTO


def effective(store: Any, host: Any) -> Mode:
    host_id = host["id"] if isinstance(host, dict) else host.id
    mode = chosen(store, host_id)
    manager = manager_of(host)
    if mode == Mode.AUTO:
        mode = DEFAULT.get(manager, Mode.MANUAL)
        if mode == Mode.SECURITY and manager in ALL_WITHOUT_DATA:
            if not knows_security(host) or host_security.problem(store, host):
                return Mode.ALL  # as long as it cannot tell, everything closes the holes
    if mode == Mode.SECURITY and not knows_security(host):
        return Mode.MANUAL  # it cannot tell; doing nothing is the honest answer
    return mode


def describe(store: Any, host: Any) -> dict[str, Any]:
    """For the app: what is chosen, what follows from it, and why."""
    manager = manager_of(host)
    host_id = host["id"] if isinstance(host, dict) else host.id
    return {
        "chosen": chosen(store, host_id),
        "effective": effective(store, host),
        "default": DEFAULT.get(manager, Mode.MANUAL),
        "knows_security": knows_security(host),
        "manager": manager,
        "why": why(host),
        # Why the security updates cannot be told apart right now; empty when they can.
        "problem": host_security.problem(store, host),
        "way_back": way_back(store, host_id),
    }


def way_back(store: Any, host_id: str) -> str:
    """What OpsTend does before it installs updates here, to be able to go back."""
    found = host_way_back.find(store, host_id)
    if found.way == host_way_back.PROXMOX:
        guest = store.get("guest", found.guest) or {}
        text = tr(
            "Before installing updates, OpsTend takes a Proxmox snapshot of {guest} and goes "
            "back to it if the update or the check after it fails.",
            guest=guest.get("name", found.guest),
        )
        if found.lend:
            vote = tr("Its OpsTend node gives up its vote until the update proved good.")
            text = joined([text, vote], " ")
        if found.apps:
            stop = tr("Its applications stop before the snapshot and start again after the check.")
            text = joined([text, stop], " ")
        return text
    if found.way == host_way_back.SNAPPER:
        return tr(
            "Before installing updates, OpsTend takes a snapper snapshot and goes back to it "
            "if the update or the check after it fails."
        )
    return tr("No way back on this host: {reason}.", reason=found.reason)


def why(host: Any) -> str:
    manager, source = manager_of(host), host_security.source_of(host)
    if source == host_security.MARKED:
        return tr("This distribution marks security updates, so they can be installed alone.")
    if source == host_security.DATA and manager == "pacman":
        return tr(
            "OpsTend compares each update with the Arch Linux security tracker. Arch "
            "supports only complete upgrades: in the mode for security updates, a pending "
            "security update brings all updates, and without one the machine waits. "
            "Automatically, updates wait until you start them."
        )
    if source == host_security.DATA:
        return tr(
            "This distribution does not mark security updates; OpsTend compares each "
            "update with its vulnerability data and installs those that fix a known flaw. "
            "Automatically, all updates are installed while that data is missing."
        )
    if manager in ("apk", "zypper"):
        return tr(
            "This distribution does not mark security updates reliably, so all updates are "
            "installed to close known holes."
        )
    if manager == "pacman":
        return tr("Arch changes much at once; updates wait until you start them.")
    return tr("OpsTend does not know how to update this machine by itself.")
