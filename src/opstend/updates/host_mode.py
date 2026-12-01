"""Which updates of a Linux machine OpsTend installs by itself, in the maintenance window.

Some package managers say which updates fix security problems (apt, dnf); there
OpsTend installs those by itself. Others do not (apk, zypper on Tumbleweed, pacman).
Installing nothing there would leave known holes open, so on Alpine and openSUSE OpsTend
installs everything. Arch changes too much at once for that and waits for a person.
Each machine can be set otherwise.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from opstend.i18n import tr

KIND = "host_settings"  # one document per machine: {"id", "updates"}


class Mode(StrEnum):
    AUTO = "auto"  # what suits the distribution, see DEFAULT
    SECURITY = "security"
    ALL = "all"
    MANUAL = "manual"  # only when a person starts it


DEFAULT = {
    "apt": Mode.SECURITY,
    "dnf": Mode.SECURITY,
    "zypper": Mode.ALL,
    "apk": Mode.ALL,
    "pacman": Mode.MANUAL,
}
# Where security updates can be told apart and installed alone.
# zypper could (patches), but OpsTend does not read them yet, and Tumbleweed has none.
KNOWS_SECURITY = {"apt", "dnf"}


def manager_of(host: Any) -> str:
    tags = host.get("tags", []) if isinstance(host, dict) else host.tags
    return next((t.split("=", 1)[1] for t in tags if t.startswith("pkg=")), "")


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
    if mode == Mode.SECURITY and manager not in KNOWS_SECURITY:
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
        "knows_security": manager in KNOWS_SECURITY,
        "manager": manager,
        "why": why(manager),
    }


def why(manager: str) -> str:
    if manager in ("apt", "dnf"):
        return tr("This distribution marks security updates, so they can be installed alone.")
    if manager in ("apk", "zypper"):
        return tr(
            "This distribution does not mark security updates reliably, so all updates are "
            "installed to close known holes."
        )
    if manager == "pacman":
        return tr("Arch changes much at once; updates wait until you start them.")
    return tr("OpsTend does not know how to update this machine by itself.")
