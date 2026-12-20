"""OpsTend's own copies in the storage outside the fleet, brought back onto a fresh machine.

The person gives the storage's details, the repository password and the recovery code
on the machine's first screen, or to `opstend recovery fetch`. They are used for this
one restore and kept nowhere: the storage's settings come back with the state itself.

Finding and fetching run as root through `opstend offsite` (restic, the same rules as
every copy outside). Root puts the copy into the join staging folder, owned by the
service and readable by it only. What comes back is untrusted: its size is bounded (the
limit of any copy, as on the command line), and it is checked and opened exactly like a
file given to `opstend recovery restore`. The restored
state is staged next to the running one-node cluster and replaces it at the next start
(`setup.apply_pending_join`), the same way joining another OpsTend does.
"""

from __future__ import annotations

import base64
import binascii
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opstend import setup
from opstend.disaster import archive, rebuild
from opstend.i18n import tr
from opstend.workloads import offsite, outside

TIMEOUT = 900.0


class TooLarge(ValueError):
    pass


def listed(found: dict[str, Any]) -> list[dict[str, Any]]:
    """The copies as the storage named them, newest first, with nothing else in them."""
    out = []
    for item in found.get("copies") or []:
        out.append(
            {
                "snapshot": str(item["snapshot"]),
                "time": str(item["time"]),
                "name": str(item["name"]),
                "bytes": int(item["bytes"]),
                # Read back and checked since it went there (see `offsite.verify`).
                "verified": bool(item.get("verified")),
            }
        )
    return sorted(out, key=lambda c: c["time"], reverse=True)


async def find(
    runner: Any,
    target: dict[str, Any],
    secrets: dict[str, str],
    keep: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """The copies of OpsTend's state in this storage, newest first. `keep` is told the
    rclone remote when the operation changed it (a rotated token)."""
    answer = await outside.call(runner, outside.request("states", target, secrets), TIMEOUT)
    if keep and answer.get("remote"):
        keep(str(answer["remote"]))
    return listed(answer)


def decoded(answer: dict[str, Any], limit: int) -> bytes:
    try:
        blob = base64.b64decode(str(answer.get("copy", "")), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise archive.ArchiveError("this is not a copy of OpsTend's state") from exc
    if len(blob) > limit:
        raise TooLarge(f"the copy is larger than {limit} bytes")
    archive.facts(blob)
    return blob


def delivered(data_dir: Path) -> bytes:
    """The copy root put into the staging folder; it is removed once read."""
    path = data_dir / setup.STAGING / offsite.DELIVERED
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as handle:
            blob = handle.read(archive.MAX_ARCHIVE + 1)
    finally:
        path.unlink(missing_ok=True)
    if len(blob) > archive.MAX_ARCHIVE:
        raise TooLarge(f"the copy is larger than {archive.MAX_ARCHIVE} bytes")
    archive.facts(blob)
    return blob


async def fetch(
    runner: Any,
    target: dict[str, Any],
    secrets: dict[str, str],
    snapshot: str,
    data_dir: Path,
    keep: Callable[[str], None] | None = None,
) -> bytes:
    """One copy, checked like a file: bounded in size and in the format of a copy."""
    body = outside.request(
        "state-fetch", target, secrets, snapshot=snapshot, limit=archive.MAX_ARCHIVE, deliver=True
    )
    answer = await outside.call(runner, body, TIMEOUT)
    if keep and answer.get("remote"):
        keep(str(answer["remote"]))
    return delivered(data_dir)


class Unusable(ValueError):
    """The restore cannot go on; the text is for people (translated with `tr`)."""


def _check_name(payload: dict[str, Any], take_over: str) -> None:
    """The controller to replace, said in the reader's language before restore says it."""
    nodes = payload["state"]["docs"].get("node", {})
    if not take_over:
        return
    me = take_over if take_over.startswith("node-") else f"node-{take_over}"
    if me not in nodes or not setup.NODE_NAME.fullmatch(me.removeprefix("node-")):
        names = ", ".join(sorted(str(n.get("name") or i) for i, n in nodes.items()))
        raise Unusable(
            tr(
                "This copy has no machine named {name}. Take one of: {names}",
                name=take_over[:45],
                names=names,
            )
        )


def stage(
    data_dir: Path,
    blob: bytes,
    code: str,
    *,
    address: str,
    cluster_port: int,
    take_over: str = "",
) -> dict[str, Any]:
    """Open the copy with the recovery code and restore it into the staging folder. The
    running one-node cluster stays untouched until the next start; a copy that does not
    open, or does not restore, leaves nothing behind.
    """
    found = archive.facts(blob)
    payload = archive.open_copy(blob, code)
    _check_name(payload, take_over)
    staging = data_dir / setup.STAGING
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(mode=0o700, parents=True)
    try:
        done = rebuild.restore(
            staging, payload, address=address, cluster_port=cluster_port, take_over=take_over
        )
        setup.mark_ready(data_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return {**done, "cluster": found["cluster"], "created": found["created"]}


def staged(data_dir: Path) -> bool:
    """A restore or a join waits for the next start."""
    return (data_dir / setup.STAGING / setup.READY).exists()
