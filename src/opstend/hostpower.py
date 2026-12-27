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
from opstend.core.host_names import name_of
from opstend.i18n import said, tr, trn
from opstend.state import Fleet

KIND = "host_reboot"  # store: host id -> {"job", "before", "at"}
PATIENCE = 900.0  # seconds a machine may take to come back
POLL = 5.0
SILENT, SAME, NO_NODE = "silent", "same", "no node"  # what a restart that is not done saw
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
    own = computers.host_of_guest.get(guest_id)
    return {h for h in computers.hosts if own and own in computers.below(h)}


def controllers_inside(store: Any, host_id: str, voters: list[str]) -> list[str]:
    """The names of the controllers that run in virtual machines or containers of this
    computer, where restarting it takes away the majority. Such a restart is allowed (a
    single server with all controllers on it could never restart otherwise), but it is
    said, and a person approves it."""
    from opstend.selfmanage.computers import Computers

    computers = Computers(store)
    machine = computers.fleet.host_id(host_id)
    inside = {h for h in computers.hosts if h != machine and machine in computers.below(h)}
    nodes = store.list("node")
    votes = quorum.from_nodes(nodes, voters)
    host_of = {n["id"]: computers.fleet.host_id(str(n.get("host_id"))) for n in nodes}
    there = [v for v in votes.voters if host_of.get(v) in inside]
    left = [
        n["id"]
        for n in nodes
        if n["id"] in votes.voters
        and n.get("state") == "healthy"
        and host_of[n["id"]] not in inside | {machine}
    ]
    if not there or votes.decides(left):
        return []
    return sorted(name_of(store, host_of[v]) for v in there)


def _voters(store: Any) -> list[str]:
    return [n["id"] for n in store.list("node") if n.get("voter")]


def needs_a_person(store: Any, host_id: str) -> bool:
    return bool(controllers_inside(store, host_id, _voters(store)))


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
    fleet = Fleet(store)
    machine = fleet.host_id(host_id)
    doc = store.get("host", host_id) or {}
    if doc.get("platform") == "proxmox" and not (machine != host_id and answers(store, machine)):
        cannot = tr("Whether packages are being installed there right now cannot be checked")
        text = _and(text, cannot)
    if inside := controllers_inside(store, host_id, _voters(store)):
        note = tr(
            "Controllers run on {name} as virtual machines or containers: {names}. Until they "
            "are back, OpsTend can change nothing",
            name=name,
            names=", ".join(inside),
        )
        text = _and(text, note)
    return or_refused(store, host_id, text)


def _and(text: str, note: str) -> str:
    """The next sentence of a preview, which has no full stop at its end."""
    if str(text).endswith("."):
        return tr("{text} {note}", text=text, note=note)
    return tr("{text}. {note}", text=text, note=note)


def answers(store: Any, host_id: str) -> bool:
    """Whether OpsTend runs on this computer and its node answers."""
    nodes = [n for n in store.list("node") if n.get("host_id") == host_id]
    return any(n.get("state") == "healthy" for n in nodes)


def or_refused(store: Any, hosts: str | set[str], text: str) -> str:
    """The preview of what takes computers away: with why it would be refused right now."""
    try:
        check_quorum(store, hosts, _voters(store))
    except RebootRefused as exc:
        return tr("{text}. Not possible now: {reason}", text=text, reason=said(exc))
    return text


def _result(host_id: str, before: str, pve: str) -> dict[str, Any]:
    """What the step keeps; `pve` only where the restart went through Proxmox."""
    return {"host": host_id, "before": before, **({"pve": pve} if pve else {})}


def under_way(store: Any, host_id: str, job_id: str) -> dict[str, Any] | None:
    """The result of a reboot this job began already, before the machine went down."""
    noted = store.get(KIND, host_id) or {}
    if noted.get("job") == job_id:
        return _result(host_id, noted["before"], noted.get("pve", ""))
    return None


async def start(
    store: Any,
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    host_id: str,
    job_id: str,
    before: Callable[[], Awaitable[str]],
    command: Callable[[], Awaitable[Any]],
    pve: str = "",
) -> dict[str, Any]:
    """Reboot once for this job, whoever carries it out. `pve`: the identifier of the
    Proxmox node the restart is sent to, where it goes through Proxmox."""
    found = under_way(store, host_id, job_id)
    if found is not None:
        return found
    was = await before()
    record = {"id": host_id, "job": job_id, "before": was, "at": time.time(), "pve": pve}
    await write({"op": "put", "kind": KIND, "id": host_id, "data": record})
    try:
        await command()
    except packages.Busy:  # it did not restart, and nobody is to think it did
        await write({"op": "delete", "kind": KIND, "id": host_id})
        raise
    return _result(host_id, was, pve)


async def wait_until_back(
    now: Callable[[], Awaitable[str | None]],
    before: str,
    node_healthy: Callable[[], bool],
    patience: float = PATIENCE,
    poll: float = POLL,
    last: list[str] | None = None,
) -> bool:
    """True once the machine reports another boot and its node, if any, is healthy. It
    is looked at once at least. `last`: what was seen last goes in here, when it did not
    come back (`SILENT`, `SAME` or `NO_NODE`)."""
    loop = asyncio.get_running_loop()
    until = loop.time() + patience
    while True:
        try:
            current = await now()
        except Exception:  # still down: no answer is the expected answer
            current, seen = None, SILENT
        else:
            seen = SAME if not current or current == before else NO_NODE
        if current and current != before and node_healthy():
            return True
        if loop.time() >= until:
            if last is not None:
                last.append(seen)
            return False
        await asyncio.sleep(poll)


def waiting_note(name: str, until: str) -> str:
    return tr("Waiting until {time} at the latest for {name} to come back.", name=name, time=until)


def missed_note(seen: str, name: str, until: str) -> str:
    """Why the restart is not done, and what to do."""
    if seen == SILENT:
        return tr(
            "{name} had not come back by {time}: it does not answer. Look at its power and "
            "its screen; a virtual machine shows its screen on the server it runs on.",
            name=name,
            time=until,
        )
    if seen == SAME:
        return tr(
            "{name} had not restarted by {time}: it still runs the same start. Look there "
            "at what holds the restart up.",
            name=name,
            time=until,
        )
    return tr(
        "{name} restarted, but its OpsTend node had not reported again by {time}. Look "
        "there with “journalctl -u opstend”.",
        name=name,
        time=until,
    )
