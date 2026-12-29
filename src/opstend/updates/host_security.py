"""Which pending updates of a Linux machine fix security issues.

Some package managers say so themselves (`MARKED`): apt and dnf, and zypper on openSUSE
Leap and SUSE Linux Enterprise through patches of the category "security".

On Alpine, openSUSE Tumbleweed and Arch Linux nothing in the package manager says so.
There OpsTend compares each update with its vulnerability data (`DATA`): an update fixes
a security issue when an open finding of the machine names its package (or the source
package it was built from), the installed version is older than the version that fixes
the flaw and the new version reaches it. The findings come from the security scan,
that is from the vulnerability data service: OSV's records for Alpine and Tumbleweed,
its copy of the Arch Linux security tracker for Arch and, package by package, for Arch
Linux ARM (which builds the same versions of most packages; the ones only it has are not
covered, see `Linux.uncovered`).

When that data is missing, old or could not be reached, nothing is called a security
update: `problem()` says why, and in the mode "security" nothing is installed.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from opstend import i18n
from opstend.core.models import Finding, Update
from opstend.i18n import tr
from opstend.updates import versions

TAG = "security"  # host tag: where the knowledge of security updates comes from
MARKED = "marked"
DATA = "data"
# Distributions whose package manager marks security updates, by os-release ID.
PATCHES = {"opensuse-leap", "sles", "sled", "sles_sap"}
# Distributions whose updates OpsTend compares with its vulnerability data.
WITH_DATA = {
    ("apk", "alpine"),
    ("zypper", "opensuse-tumbleweed"),
    ("pacman", "arch"),
    ("pacman", "archarm"),
}
SCAN = "security.scan"  # store meta written by opstend.security.fleet
CHECKED = "checked"  # in it: host id -> {"at": iso time, "complete": bool}
OLDEST = timedelta(hours=24)  # older data does not decide any more


class Unknown(RuntimeError):
    """Nobody can tell which updates fix security issues right now."""


def source_for(manager: str, os_id: str) -> str:
    """Where this machine's knowledge of security updates comes from, or ""."""
    if manager in ("apt", "dnf") or (manager == "zypper" and os_id in PATCHES):
        return MARKED
    if (manager, os_id) in WITH_DATA:
        return DATA
    return ""


def _tags(host: Any) -> list[str]:
    return list(host.get("tags", []) if isinstance(host, dict) else host.tags)


def source_of(host: Any) -> str:
    """The source recorded with the machine's inventory; apt and dnf mark their
    updates whatever else is known."""
    tags = _tags(host)
    found = next((t.split("=", 1)[1] for t in tags if t.startswith(f"{TAG}=")), None)
    if found is not None:
        return found
    manager = next((t.split("=", 1)[1] for t in tags if t.startswith("pkg=")), "")
    return MARKED if manager in ("apt", "dnf") else ""


def _fixes(text: str | None) -> list[str]:
    """A finding's fixed versions: one, or several for several branches."""
    return [v.strip() for v in (text or "").split(",") if v.strip()]


def fixes(manager: str, update: Update, findings: Iterable[Finding]) -> bool:
    """Whether installing `update` fixes a flaw one of `findings` names."""
    name = update.id.split(":")[-1]
    names = {name, update.source} - {""}
    for f in findings:
        if f.target != update.target or f.package not in names or f.resolved_at is not None:
            continue
        for fixed in _fixes(f.fixed):
            try:
                if (
                    versions.compare(manager, update.current, fixed) < 0
                    and versions.compare(manager, update.available, fixed) >= 0
                ):
                    return True
            except (ValueError, IndexError):
                continue  # a version nobody can compare decides nothing
    return False


def _checked(store: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    scan = json.loads(store.meta(SCAN) or "{}")
    return scan, dict(scan.get(CHECKED) or {})


def problem(store: Any, host: Any, now: datetime | None = None) -> str:
    """Why OpsTend cannot tell the security updates of this machine apart right now;
    empty when it can, or when its package manager says so itself."""
    if source_of(host) != DATA:
        return ""
    host_id = host["id"] if isinstance(host, dict) else host.id
    scan, checked = _checked(store)
    mine = checked.get(host_id) or {}
    if scan.get("used") == "none" and scan.get("problem"):
        reason = i18n.localize(scan).get("problem", "")
        return tr(
            "The vulnerability data could not be reached at the last scan: {reason} "
            "Until it can, OpsTend cannot tell which updates fix security issues.",
            reason=reason,
        )
    if not mine:
        return tr(
            "OpsTend has not yet compared the packages of this machine with its "
            "vulnerability data, so it cannot tell yet which updates fix security issues."
        )
    if not mine.get("complete"):
        gap = next(
            (
                i18n.localize(f).get("detail", "")
                for f in store.list("finding")
                if f.get("target") == host_id
                and str(f.get("id", "")).startswith("gap-")
                and not f.get("resolved_at")
            ),
            "",
        )
        return tr(
            "The last comparison of its packages with the vulnerability data did not "
            "complete ({reason}), so OpsTend cannot tell which updates fix security issues.",
            reason=gap or "-",
        )
    at = datetime.fromisoformat(str(mine.get("at")))
    if (now or datetime.now(UTC)) - at > OLDEST:
        return tr(
            "The last comparison of its packages with the vulnerability data is from "
            "{time:%Y-%m-%d %H:%M}, more than a day ago, so OpsTend cannot tell which updates fix "
            "security issues.",
            time=at,
        )
    return ""


def manager_of(host: Any) -> str:
    return next((t.split("=", 1)[1] for t in _tags(host) if t.startswith("pkg=")), "")


def mark(store: Any, updates: list[Update], hosts: Iterable[Any], findings: list[Finding]) -> None:
    """Set `security` on the package updates of machines whose package manager does not
    say it, from the vulnerability data. Nothing is marked where the data is unknown."""
    by_id = {(h["id"] if isinstance(h, dict) else h.id): h for h in hosts}
    known: dict[str, bool] = {}
    of_host: dict[str, list[Finding]] = {}  # each update looks at its own machine's only
    for f in findings:
        of_host.setdefault(f.target, []).append(f)
    for u in updates:
        host = by_id.get(u.target)
        if u.kind != "package" or host is None or source_of(host) != DATA:
            continue
        if u.target not in known:
            known[u.target] = not problem(store, host)
        u.security = known[u.target] and fixes(manager_of(host), u, of_host.get(u.target, []))


def picker(store: Any, host: Any) -> Callable[[list[dict[str, Any]]], list[str]]:
    """For installing: from a fresh list of updates (as `Linux.updates` gives them), the
    names of those that fix security issues. Raises `Unknown` when nobody can tell."""

    def pick(found: list[dict[str, Any]]) -> list[str]:
        why = problem(store, host)
        if why:
            raise Unknown(why)
        host_id = host["id"] if isinstance(host, dict) else host.id
        manager = manager_of(host)
        findings = [
            Finding.model_validate(f)
            for f in store.list("finding")
            if f.get("target") == host_id and f.get("package")
        ]
        names = []
        for u in found:
            update = Update(
                id=f"{host_id}:{u['name']}",
                target=host_id,
                kind="package",
                current=u["current"],
                available=u["available"],
                source=u.get("source", ""),
            )
            if fixes(manager, update, findings):
                names.append(u["name"])
        return sorted(set(names))

    return pick
