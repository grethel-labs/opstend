"""Rebooting a machine, as a job.

A reboot is done when the machine is back with a new boot id (Linux) or a shorter
uptime (Proxmox), and its OpsTend node is healthy again. Before the command goes out,
the job notes that it rebooted: should the leader that runs the job be on that very
machine, the next leader carries the job on and waits, without rebooting a second time.
A reboot that would leave too few controllers to decide is refused.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from opstend import packages
from opstend.cluster import quorum
from opstend.i18n import said, tr, trn
from opstend.state import Fleet

KIND = "host_reboot"  # store: host id -> {"job", "before", "at"}
PATIENCE = 900.0  # seconds a machine may take to come back
POLL = 5.0
BOOT_ID = "/proc/sys/kernel/random/boot_id"


def seconds(value: Any) -> float:
    """A stored time as seconds since 1970; 0 when there is none."""
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


class RebootRefused(RuntimeError):
    pass


# What takes a virtual machine or container away for a while. A virtual machine moves while
# it runs; a container restarts on the way.
_STOPS = ("stop", "shutdown", "reboot", "suspend")


def takes_away(store: Any, action: str, params: dict[str, Any]) -> bool:
    if action == "guest.power":
        return params.get("action") in _STOPS
    if action == "guest.migrate":
        return (store.get("guest", str(params.get("guest"))) or {}).get("kind") == "lxc"
    return action == "guest.snapshot_rollback"


def hosts_in(store: Any, guest_id: str) -> set[str]:
    """The computers that are gone with this virtual machine or container: the one it is,
    and every one that runs inside it."""
    from opstend.selfmanage.computers import Computers

    computers = Computers(store)
    found = {h for h in computers.hosts if guest_id in computers.below(h)}
    if guest_id in computers.host_of_guest:
        found.add(computers.host_of_guest[guest_id])
    return found


def controllers_left(
    store: Any, hosts: str | set[str], voters: list[str]
) -> tuple[int, int] | None:
    """(healthy voters that are not on these machines, how many are needed) when rebooting
    them would leave too few to decide; None when it would not (see cluster.quorum)."""
    fleet = Fleet(store)  # a Proxmox server is one machine under two identifiers
    gone = {fleet.host_id(h) for h in ([hosts] if isinstance(hosts, str) else hosts)}
    nodes = store.list("node")
    votes = quorum.from_nodes(nodes, voters)
    away = {n["id"] for n in nodes if fleet.host_id(str(n.get("host_id"))) in gone}
    healthy = {n["id"] for n in nodes if n.get("state") == "healthy"}
    return quorum.short_without(votes, away, healthy)


def check_quorum(store: Any, hosts: str | set[str], voters: list[str]) -> None:
    short = controllers_left(store, hosts, voters)
    if short is None:
        return  # enough are left, nobody needs it to decide, or a single controller pauses
    left, needed = short
    raise RebootRefused(
        trn(
            "Rebooting it now would leave {left} of {needed} needed controller. Wait until "
            "the others are healthy.",
            "Rebooting it now would leave {left} of {needed} needed controllers. Wait "
            "until the others are healthy.",
            left=left,
            needed=needed,
            by="needed",
        )
    )


async def boot_id(runner: Any) -> str:
    return str((await runner.run(["cat", BOOT_ID], timeout=20)).stdout).strip()


def reboot_command(init: str, anyway: bool = False) -> list[str]:
    if init == "openrc":
        return ["reboot"]
    # --no-block: the command returns before the machine goes down, so its answer arrives.
    # apt holds systemd's inhibitor lock while dpkg runs, and systemd then refuses the
    # reboot even to root: a person who insists has to say so to systemd too (`-i`, which
    # older systemd knows as well as newer).
    return ["systemctl", "--no-block", *(["-i"] if anyway else []), "reboot"]


async def holders(runner: Any) -> str:
    """Who holds a lock of systemd's against restarts, and why, from the table of
    `systemd-inhibit --list`; empty when that cannot be told."""
    try:
        done = await runner.run(
            ["systemd-inhibit", "--list", "--no-pager"], check=False, timeout=20
        )
    except Exception:  # only the reason is missing from the sentence then
        return ""
    head, *rows = str(done.stdout).splitlines() or [""]
    columns = [head.find(name) for name in ("WHO", "UID", "WHAT", "WHY", "MODE")]
    if done.code or -1 in columns:
        return ""
    who, uid, what, why, mode = columns
    found = [
        f"{row[who:uid].strip()}: {row[why:mode].strip()}"
        for row in rows
        if "shutdown" in row[what:why] and row[mode:].startswith("block")
    ]
    return "; ".join(found)[:200]


def describe(store: Any, host_id: str, name: str, anyway: bool = False, cut_off: str = "") -> str:
    """The preview: what happens, and whether it would be refused right now."""
    text = tr("Reboot {h_p}; what runs on it stops until it is back", h_p=name)
    if anyway:
        text = tr(
            "Restart {name} now, even while something still works on it. A job or a package "
            "installation that runs there is cut off; the package management can be damaged "
            "by that, and OpsTend repairs it before its next update there.",
            name=name,
        )
        if cut_off:
            text = tr("{text} Running there now: {jobs}", text=text, jobs=cut_off)
    return or_refused(store, host_id, text)


def or_refused(store: Any, hosts: str | set[str], text: str) -> str:
    """The preview of what takes computers away: with why it would be refused right now."""
    voters = [n["id"] for n in store.list("node") if n.get("voter")]
    try:
        check_quorum(store, hosts, voters)
    except RebootRefused as exc:
        return tr("{text}. Not possible now: {reason}", text=text, reason=said(exc))
    return text


def under_way(store: Any, host_id: str, job_id: str) -> dict[str, Any] | None:
    """The result of a reboot this job began already, before the machine went down."""
    noted = store.get(KIND, host_id) or {}
    if noted.get("job") == job_id:
        return {"host": host_id, "before": noted["before"]}
    return None


async def start(
    store: Any,
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    host_id: str,
    job_id: str,
    before: Callable[[], Awaitable[str]],
    command: Callable[[], Awaitable[Any]],
) -> dict[str, Any]:
    """Reboot once for this job, whoever carries it out."""
    found = under_way(store, host_id, job_id)
    if found is not None:
        return found
    was = await before()
    record = {"id": host_id, "job": job_id, "before": was, "at": time.time()}
    await write({"op": "put", "kind": KIND, "id": host_id, "data": record})
    try:
        await command()
    except packages.Busy:  # it did not restart, and nobody is to think it did
        await write({"op": "delete", "kind": KIND, "id": host_id})
        raise
    return {"host": host_id, "before": was}


async def wait_until_back(
    now: Callable[[], Awaitable[str | None]],
    before: str,
    node_healthy: Callable[[], bool],
    patience: float = PATIENCE,
    poll: float = POLL,
) -> bool:
    """True once the machine reports another boot and its node, if any, is healthy."""
    loop = asyncio.get_running_loop()
    until = loop.time() + patience
    while loop.time() < until:
        try:
            current = await now()
        except Exception:  # still down: no answer is the expected answer
            current = None
        if current and current != before and node_healthy():
            return True
        await asyncio.sleep(poll)
    return False
