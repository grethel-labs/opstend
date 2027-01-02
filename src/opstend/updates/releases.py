"""Which OpsTend release is the newest, and which nodes lag behind it.

The leader asks GitHub now and then. What it learns is kept as one note; the offers to
update are worked out from it and from what each node runs, so they disappear by
themselves once a node is up to date, and the inventory of the hosts, which is read
and replaced on its own, never overwrites them.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

import httpx

from opstend.core.models import Node, Update
from opstend.i18n import tr
from opstend.updates.selfupdate import (
    PYTHON,
    REPO,
    RUNTIME_FEATURE,
    Layout,
    SelfUpdater,
    UpdateError,
    newer,
    should_move,
)

META = "releases"  # {"latest": "1.2.3" | "", "checked_at": iso, "error": str, "channel": str}
MAJOR_SEEN = "releases.major_seen"  # the major version whose note a person put away
# From this feature on, a node can be updated from the web app.
FEATURE = "self-update"


def look(
    channel: str = "stable",
    client: httpx.Client | None = None,
    since: str = "",
    before: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Ask for the newest release, and with `since` (the oldest version a node runs) for
    every release after it with its date. Never raises: a failed look is a fact to show.
    What the last look (`before`) listed stays while this one cannot say."""
    record: dict[str, Any] = {"latest": "", "error": "", "channel": channel,
                              "checked_at": datetime.now(UTC).isoformat()}  # fmt: skip
    kept = (before or {}).get("releases") if (before or {}).get("channel") == channel else None
    try:
        updater = SelfUpdater(Layout(), "0.0.0", client=client)
        found = updater.listed(since, channel) if since else None
        major = updater.newer_major
        if found is not None:
            kept = [[r.version, r.published] for r in found]
        if found:
            record["latest"] = found[0].version
        else:
            newest = updater.check(channel)
            record["latest"] = newest.version if newest else ""
        if updater.newer_major or major:
            record["major"] = updater.newer_major or major
    except (httpx.HTTPError, UpdateError, ValueError, KeyError, TypeError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"[:300]
        if (before or {}).get("major"):
            record["major"] = (before or {})["major"]
    if kept is not None:
        record["releases"] = kept
    return record


def install_url(version: str) -> str:
    """The installer of this release."""
    return f"https://github.com/{REPO}/releases/download/v{version}/install.sh"


def notes_url(version: str) -> str:
    return f"https://github.com/{REPO}/releases/tag/v{version}"


def substituted(have: str, version: str) -> str:
    """What to tell where a new node gets another version than the fleet runs."""
    return tr(
        "The fleet's version {have} has no published release: this command installs {version}.",
        have=have,
        version=version,
    )


def join_release(version: str, client: httpx.Client | None = None) -> tuple[str, bool]:
    """The version a new node is to install, given the fleet's: that one, or, where it has
    no published release, the newest of the same major (then True). Where GitHub cannot be
    asked, the fleet's."""
    updater = SelfUpdater(
        Layout(), "0.0.0", client=client or httpx.Client(timeout=10, follow_redirects=True)
    )
    try:
        if updater.published(version):
            return version, False
        newest = updater.check()
    except (httpx.HTTPError, UpdateError, ValueError, KeyError, TypeError):
        return version, False
    return (newest.version, True) if newest else (version, False)


def oldest(versions: Iterable[str]) -> str:
    """The oldest of these versions; "" without one that can be compared."""
    best = ""
    for v in versions:
        try:
            if v and (not best or newer(best, v)):
                best = v
        except ValueError:
            continue
    return best


def known(meta: str | None) -> dict[str, Any]:
    return dict(json.loads(meta or "{}"))


def line(version: str) -> str:
    """The major version of a release, as text."""
    return version.partition(".")[0]


def behind(version: str, latest: str) -> bool:
    try:
        return bool(version) and bool(latest) and newer(latest, version)
    except ValueError:  # a build whose version is not SemVer: nothing to offer
        return False


def offers(meta: str | None, nodes: Iterable[Node]) -> list[Update]:
    latest = str(known(meta).get("latest", ""))
    nodes = list(nodes)
    found = [
        Update(
            id=f"opstend:{node.id}",
            target=node.id,
            kind="opstend",
            current=node.version,
            available=latest,
        )
        for node in nodes
        if behind(node.version, latest)
    ]
    # A node updated by an earlier version's code arrives on that version's Python, and
    # a leader that is not yet on the new version does not even hear of it. Nobody asks
    # such a node again by itself, so the rollout offers the same version once more:
    # the node then moves onto OpsTend's current Python (see `Backend._self_update`).
    for node in nodes:
        if (
            latest
            and node.version == latest
            and RUNTIME_FEATURE in node.features
            and should_move(node.python)
        ):
            was = str((node.python or {}).get("version", "?"))
            found.append(
                Update(
                    id=f"opstend:{node.id}",
                    target=node.id,
                    kind="opstend",
                    current=node.version,
                    available=latest,
                    notes=f"Python {was} -> {PYTHON}",
                )
            )
    return found
