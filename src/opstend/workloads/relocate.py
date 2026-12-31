"""Move an application from one runtime to another: Podman on the host, a container or a
VM of its own on Proxmox, a VM on a plain Linux host (issue #306, phase P5).

It is the same idea as `move` (a copy while it runs, a short stop for what changed, then
the checks), with what a change of runtime adds:

- the two sides have different backends (`Target.backend`) and the new side may have to be
  made first (a VM, whose guest joins the fleet) and can be taken away again (`Target.discard`);
- the old copy is **not** removed. It stays, stopped and set not to start again, for the
  hold time (14 days unless set otherwise, 0 is allowed), so that one click brings it back
  (`go_back`); only after that it is cleaned up (`clean_up`);
- the application's old address and ports keep working and it gets its name in the
  Directory's DNS (`Target.reach`, made by the caller: it is the forwarder on the host and
  the DNS record);
- a failed step returns to the old copy by itself, whatever the step.

The job never starts by itself: `preview` says what would happen, and a person approves it.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import Field

from opstend import agent_rules
from opstend.adapters.runner import CommandError, Runner
from opstend.core import inflight
from opstend.core.jobs import TookBack
from opstend.core.models import HostDevice, Model
from opstend.i18n import joined, said, tr, trn
from opstend.secrets import Vault
from opstend.workloads import (
    access_today,
    apply_settings,
    guest_forward,
    ingress,
    manager,
    plan,
    volume_owner,
)
from opstend.workloads.backends import Backend, publishes_on_host, runtime_of, traits_of
from opstend.workloads.models import Workload, WorkloadState
from opstend.workloads.move import Pull, Side, _address
from opstend.workloads.plan import read_only_stopped, volume_owners, volume_ref

log = logging.getLogger("opstend.relocate")

KIND = "relocation"  # store: one record per application, while the old copy is kept
DEFAULT_HOLD_DAYS = 14
MAX_HOLD_DAYS = 365
# Rough copy speed for the preview (bytes per second): a LAN or a local disk.
COPY_RATE = 40_000_000

Note = Callable[[str], Awaitable[None]]


class State:
    """Where a relocation is. The old copy exists in HELD, and only there (and while the
    job runs)."""

    RUNNING = "running"
    HELD = "held"  # moved; the old copy waits stopped
    BACK = "back"  # taken back to the old runtime
    DONE = "done"  # the old copy is gone
    FAILED = "failed"  # nothing changed: the application runs where it ran
    LEFT = "left"  # taken back, but the new place could not be removed yet


class Relocation(Model):
    """One application's change of runtime, kept while the old copy is."""

    workload: str
    from_runtime: str
    to_runtime: str
    from_host: str
    to_host: str
    state: str = State.RUNNING
    started_at: str = ""
    switched_at: str = ""
    hold_days: int = DEFAULT_HOLD_DAYS
    hold_until: str = ""
    bytes: int = 0
    # The application's definition before the move: the way back restores it.
    before: dict[str, Any] = Field(default_factory=dict)
    guest: dict[str, Any] = Field(default_factory=dict)
    never_used: bool = False  # `guest` was begun, and nothing of the application got there
    message: str = ""


def now() -> datetime:
    return datetime.now(UTC)


def hold_until(days: int, at: datetime | None = None) -> str:
    """When the old copy may go: `days` after the switch ("" is never set for 0, the old copy
    may go at once)."""
    if not 0 <= days <= MAX_HOLD_DAYS:
        raise ValueError(
            tr("The hold time in days is a number from 0 to {max}.", max=MAX_HOLD_DAYS)
        )
    return ((at or now()) + timedelta(days=days)).isoformat()


def due(record: Relocation, at: datetime | None = None) -> bool:
    """Whether the hold time of a kept old copy is over."""
    if record.state != State.HELD or not record.hold_until:
        return False
    return datetime.fromisoformat(record.hold_until) <= (at or now())


def in_old_place(record: Relocation, w: Workload) -> bool:
    """The note says an old copy is kept, and the application runs there: a restore put
    it back (earlier releases), or a way back was cut off between its two notes. There is
    no old copy then, and nothing may be deleted as one."""
    there = w.host_id == record.from_host and runtime_of(w) == record.from_runtime
    return record.state == State.HELD and there


# --- volumes on either side ------------------------------------------------------------


# --- what the two sides are ------------------------------------------------------------


@dataclass
class Target:
    """Where the application goes and how it is made there."""

    backend: Backend
    side: Side
    workload: Workload  # the definition on the new side (runtime and host set)
    runtime: str
    # Make what has to exist before the units can (a VM and its node); returns what to keep
    # of it (`Relocation.guest`). Called once.
    prepare: Callable[[], Awaitable[dict[str, Any]]] | None = None
    # Take the new side away again (the VM); `purge` also deletes its data.
    discard: Callable[[bool], Awaitable[None]] | None = None
    # Make the old address and ports keep working and give the name: runs after the new side
    # runs and passed its checks; `undo` is what to call when a later step fails.
    reach: Callable[[], Awaitable[Callable[[], Awaitable[None]] | None]] | None = None
    # What takes the forwarders and the name away again, made from the stored record when
    # the way back is asked for (the closure `reach` returns is gone by then).
    unreach: Callable[[], Awaitable[None]] | None = None
    devices: list[HostDevice] = field(default_factory=list)
    peers: dict[str, Workload] = field(default_factory=dict)
    # The machine that could not be taken away again (`Relocation.guest`), and why.
    left: dict[str, Any] = field(default_factory=dict)
    left_why: str = ""


# --- the preview -----------------------------------------------------------------------


def preview(
    current: Workload,
    to_runtime: str,
    *,
    from_runtime: str,
    target_host_name: str,
    data_bytes: int | None,
    new_address: str = "",
    stateless: bool,
    hold_days: int = DEFAULT_HOLD_DAYS,
    offered: dict[str, str] | None = None,
    name_in_directory: str = "",
) -> dict[str, Any]:
    """What a person approves: what moves, how long it is down, how much data, the new
    address and what stays reachable how. Plain words, no side effects."""
    problems: list[str] = []
    reason = (offered or {}).get(to_runtime, "")
    if reason:
        problems.append(reason)
    if current.state not in ("running", "stopped"):
        problems.append(tr("Only a running or a stopped application can be moved."))
    volumes = volume_owners(current)
    ports = [
        {"service": s.name, "port": p.container, "exposure": str(p.exposure)}
        for s in current.services
        for p in s.ports
        if str(p.exposure) in ("lan", "public")
    ]
    seconds = None if data_bytes is None else max(10, round(data_bytes / COPY_RATE / 4) + 10)
    keeps: list[str] = []
    if ports and not traits_of(to_runtime).own_machine:  # nothing passes them on to a VM (#921)
        keeps.append(
            tr(
                "The ports on the host stay the same: the host passes them on to the new "
                "place, and the public entry reaches it as before."
            )
        )
    if name_in_directory:
        keeps.append(tr("It gets the name {name} in the Directory.", name=name_in_directory))
    return {
        "workload": current.id,
        "from": from_runtime or "podman",
        "to": to_runtime,
        "target": target_host_name,
        "units": [s.name for s in current.services],
        "volumes": sorted(volumes),
        "data_bytes": data_bytes,
        "stateless": stateless,
        "downtime_s": 0 if current.state == "stopped" else seconds,
        "address": new_address,
        "stays_reachable": keeps,
        "old_copy": {
            "kept_days": hold_days,
            "text": trn(
                "The old copy stays stopped for {days} day, and one click brings the "
                "application back. Data written meanwhile in the new place comes back "
                "with it.",
                "The old copy stays stopped for {days} days, and one click brings the "
                "application back. Data written meanwhile in the new place comes back "
                "with it.",
                by="days",
                days=hold_days,
            )
            if hold_days
            else tr(
                "The old copy is deleted as soon as the application runs in the new place. "
                "After that there is no way back to it."
            ),
        },
        "problems": problems,
        "fits": not problems,
    }


def is_stateless(w: Workload) -> bool:
    """No data volumes: nothing to copy, nothing lost on the way."""
    return not volume_owners(w)


def move_order(items: list[tuple[str, Workload]]) -> list[str]:
    """The ids of applications in the order to propose them: those without data first,
    then the smallest first (fewest volumes), so a first try risks the least."""
    return [
        wid
        for wid, w in sorted(
            items,
            key=lambda x: (
                len(volume_owners(x[1])),
                sum(1 for _ in x[1].services),
                x[0],
            ),
        )
    ]


# --- running ---------------------------------------------------------------------------


async def wait_running(
    backend: Backend,
    runner: Runner,
    names: list[str],
    *,
    attempts: int = 12,
    pause: float = 5.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> list[str]:
    """The units that do not run, once they had time to start: it looks again, as a unit
    that was just started may need a few seconds (also a container that answered "refused"
    until now). An empty list is success."""
    down = list(names)
    for attempt in range(attempts):
        if attempt:
            await sleep(pause)
        found = await backend.states(runner, down, timeout=120)
        down = [n for n in down if not (n in found and found[n].running)]
        if not down:
            return []
    return down


async def _stop_units(backend: Backend, runner: Runner, names: list[str]) -> None:
    # Entry points first, so nothing new arrives while the services stop.
    for name in reversed(names):
        await backend.stop(runner, [name], grace=30, timeout=90, check=True)


async def _owner(runner: Runner, action: str, name: str, volumes: list[str]) -> None:
    """`opstend volume-owner`: the data of a container made again follows the user range
    Podman gives the new one (`workloads.volume_owner`)."""
    done = await runner.run(
        [plan.OPSTEND, "volume-owner"],
        check=False,
        input_data=plan.volume_owner_request(action, name, volumes).encode(),
        timeout=3600,
    )
    if done.code:
        raise RuntimeError(volume_owner.explain(done.stderr, name))


def _create_again(command: list[str], policy: str) -> tuple[list[str], set[str]]:
    """The `podman create` for a container made by `command`, with `policy`, and the
    networks it names."""
    at = next(i for i, a in enumerate(command) if a in ("create", "run"))
    kept: list[str] = []
    skip = False
    for i, arg in enumerate(command[at + 1 :], at + 1):
        if skip:
            skip = False
        elif arg == "--restart" and i + 1 < len(command):
            skip = True
        elif not arg.startswith("--restart=") and arg not in ("--detach", "-d", "--replace"):
            kept.append(arg)
    named = {
        value.split(":", 1)[0]
        for flag, value in itertools.pairwise(kept)
        if flag in ("--network", "--net")
    } | {a.split("=", 1)[1].split(":", 1)[0] for a in kept if a.startswith("--network=")}
    head = ["podman", *command[1:at], "create", f"--restart={policy}"]
    return [*head, *kept], named or {"podman"}


async def _made_again(
    runner: Runner, names: list[str], policy: str, owned: dict[str, list[str]]
) -> None:
    """Create stopped containers again from the commands that made them, with `policy`,
    for a Podman that cannot change one (4.x has no `podman update --restart`). Volumes,
    secrets and images stay; networks joined later are joined again. The old ones are set
    aside and removed only when all new ones stand with their data; otherwise they come
    back as they were. `names` in the order the containers start."""
    look = (
        '{"command":{{json .Config.CreateCommand}},"networks":{{json .NetworkSettings.Networks}},'
        '"id":{{json .ID}}}'
    )
    made: dict[str, dict[str, Any]] = {}
    for name in names:
        seen = await runner.run(["podman", "container", "inspect", "--format", look, name])
        made[name] = json.loads(seen.stdout)
    closed: list[str] = []
    aside: list[str] = []
    created: list[str] = []
    try:
        for name in names:
            if name in owned:
                closed.append(name)
                await _owner(runner, "prepare", name, owned[name])
        for name in names:
            await runner.run(["podman", "rename", name, name + agent_rules.SET_ASIDE])
            aside.append(name)
        for name in names:
            command, named = _create_again([str(a) for a in made[name]["command"]], policy)
            created.append(name)
            await runner.run(command, timeout=900)
            for network, given in (made[name]["networks"] or {}).items():
                if network in named:
                    continue
                aliases = [
                    x
                    for alias in (given or {}).get("Aliases") or []
                    if not str(made[name]["id"]).startswith(alias)
                    for x in ("--alias", alias)
                ]
                await runner.run(["podman", "network", "connect", *aliases, network, name])
            if name in owned:
                await _owner(runner, "follow", name, owned[name])
    except BaseException as exc:
        # Also when the job is ended meanwhile: the old containers must be there again.
        problems = await inflight.to_the_end(_as_they_were(runner, created, aside, closed, owned))
        if problems and isinstance(exc, Exception):
            raise RuntimeError(
                tr(
                    "{error} Putting the containers back as they were failed too: {why}",
                    error=said(exc, 300),
                    why="; ".join(problems)[:600],
                )
            ) from exc
        raise
    # Those that share another's user range go first.
    for name in reversed(names):
        await runner.run(["podman", "rm", name + agent_rules.SET_ASIDE])


async def _as_they_were(
    runner: Runner,
    created: list[str],
    aside: list[str],
    closed: list[str],
    owned: dict[str, list[str]],
) -> list[str]:
    """Undo `_made_again` halfway; what could not be undone."""
    problems: list[str] = []

    async def attempt(argv: list[str]) -> None:
        try:
            await runner.run(argv, timeout=300)
        except (CommandError, PermissionError) as exc:
            log.warning("putting containers back: %s", exc)
            problems.append(said(exc, 200))

    for name in reversed(created):
        await attempt(["podman", "rm", "-f", "--ignore", name])
    for name in aside:
        await attempt(["podman", "rename", name + agent_rules.SET_ASIDE, name])
    for name in closed:
        try:
            await _owner(runner, "follow", name, owned[name])
        except (CommandError, PermissionError, RuntimeError) as exc:
            log.warning("giving the data of %s back: %s", name, exc)
            problems.append(said(exc, 200))
    return problems


async def _set_policies(
    backend: Backend, runner: Runner, w: Workload, names: list[str], policy: str
) -> None:
    """Whether the units `names` of `w` start with the machine. Raises when that could not
    be set."""
    unset = []
    for name in names:
        try:
            code = await backend.set_restart_policy(runner, name, policy)
        except PermissionError:
            code = -1  # an agent that does not allow `podman update`
        if code != 0:
            unset.append(name)
    if not unset:
        return
    if not backend.traits.volumes_on_host:  # nothing is made anew beside its data
        raise RuntimeError(
            tr("It could not be set whether {name} starts with the machine.", name=unset[0])
        )
    await _made_again(runner, unset, policy, plan.owned_volumes(w))


async def relocate(
    current: Workload,
    source: Side,
    target: Target,
    vault: Vault,
    pull: Pull,
    *,
    hold_days: int = DEFAULT_HOLD_DAYS,
    restore_old: Callable[[], Awaitable[None]] | None = None,
    say: Note | None = None,
    placed: Note | None = None,
    starting: Callable[[], Awaitable[None]] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    settle: float = 3.0,
) -> Relocation:
    """Move `current` (on `source`) to `target`. Returns the record to keep while the old
    copy waits. On any failure everything made is taken away, the old copy runs again and
    the error is raised with that said."""
    backend = backend_of(current)
    names = backend.units(current)
    volumes = volume_owners(current)
    was_running = current.state != "stopped"
    moved = target.workload
    there = target.backend
    record = Relocation(
        workload=current.id,
        from_runtime=runtime_of(current),
        to_runtime=target.runtime,
        from_host=source.host_id,
        to_host=target.side.host_id,
        started_at=now().isoformat(),
        hold_days=hold_days,
        before=current.model_dump(mode="json"),
    )

    async def tell(text: str) -> None:
        if say is not None:
            await say(text)

    if moved.address:
        await _address(target.side.runner, "check", moved.address)

    # 1. The new side, made while the application keeps running.
    undo_reach: Callable[[], Awaitable[None]] | None = None
    made = False
    begun = False  # whether anything of the new units may have been made
    passed_on = False  # whether forwarders to them may have been made
    # What could not be put back: the job says "taken back" only when this stays empty.
    left: list[str] = []

    async def clean_target() -> None:
        nonlocal undo_reach
        if undo_reach is not None:
            try:
                await undo_reach()
            except Exception as exc:  # the rest is cleaned in any case
                left.append("reach")
                log.warning("undoing the reachability of %s failed: %s", current.id, exc)
            undo_reach = None
        # Only what this move made itself, and never where the new units would be the old
        # ones: a VM's side is the old host until `prepare` has returned, and there the
        # names, and so the data, are the application's own.
        same_place = target.side.host_id == source.host_id and (
            target.prepare is not None or there.name == backend.name
        )
        if begun and same_place:
            left.append("units")
        elif begun:
            try:
                if passed_on or publishes_on_host(moved):
                    await there.remove(moved, target.side.runner, purge=True)
                else:  # the forwarders are still the old place's, which uses them
                    gone = there.removal_plan(moved, purge_data=True)
                    await there.execute(gone, target.side.runner, vault)
            except Exception as exc:
                left.append("units")
                log.warning("removing the new units of %s failed: %s", current.id, exc)
        if made and target.discard is not None:
            try:
                await target.discard(True)
            except Exception as exc:  # the old place comes back in any case
                left.append("machine")
                target.left = dict(target.workload.guest or {})
                target.left_why = said(exc, 300)
                log.warning("the machine made for %s stays: %s", current.id, said(exc, 200))

    async def still_reached() -> None:
        """After the new place went: on the same host its forwarders have the names of the
        old ones, and went with them (or replaced them). Made again where one is missing,
        and measured: only then nothing is left to do."""
        if not was_running or not ingress.ports(current):
            return
        try:
            await _ways_in_again(backend, current, source, vault, restore_old)
        except Exception as exc:
            left.append("forwarders")
            log.warning("the ports of %s do not answer again: %s", current.id, exc)

    def failure(text: str, exc: BaseException) -> RuntimeError:
        clean = not left and not getattr(exc, "left_behind", False)
        if "forwarders" in left:
            shut = tr("Its ports do not answer. Start the application again; that opens them.")
            text = joined([text, shut], " " if text.endswith(".") else ". ")
        return TookBack(text) if clean else RuntimeError(text)

    stats = {"bytes": 0, "final_bytes": 0}
    try:
        if target.prepare is not None:
            await tell(tr("Preparing the new place"))
            made = True  # set first: a prepare that fails half way is discarded too
            record.guest = await target.prepare()
            record.to_host = target.side.host_id  # a VM's place is known only now
        if placed is not None:
            await placed(target.side.host_id)
        policy = "always" if was_running else "no"
        await tell(tr("Making the new units"))
        steps = there.create_plan(
            moved,
            moved.bind(target.side.address),
            target.devices,
            target.peers,
            start=False,
            restart=policy,
            dns=target.side.dns,
        )
        begun = True
        await there.execute(steps, target.side.runner, vault)
        await there.fetch_probe(target.side.runner)
        await manager.fetch_forwarder(moved, target.side.runner)
        owners = {
            v: (volume_ref(backend, current, v, c), volume_ref(there, moved, v, c))
            for v, c in volumes.items()
        }
        source_maps = {v: await backend.id_map(source.runner, c) for v, c in volumes.items()}
        target_maps = {v: await there.id_map(target.side.runner, c) for v, c in volumes.items()}
        passes: dict[str, dict[str, Any]] = {}
        # A Proxmox container's volumes are on its server only while it is stopped: there
        # the data is copied once, in the pause.
        at_once = read_only_stopped(backend)
        if not at_once:
            await tell(tr("Copying the data while the application runs"))
        for volume in [] if at_once else volumes:
            out = await pull(
                target.side.node_id,
                owners[volume][0],
                source.node_id,
                {"idmap": source_maps[volume]},
                {"idmap": target_maps[volume], "into": owners[volume][1]},
            )
            passes[volume] = out["manifest"]
            stats["bytes"] += out["bytes"]
    except BaseException as exc:

        async def as_before() -> None:
            await clean_target()
            await still_reached()

        await inflight.to_the_end(as_before())
        if not isinstance(exc, Exception):
            raise  # the job was ended: it says so
        why = exc.args[0] if exc.args and isinstance(exc.args[0], str) else said(exc, 300)
        raise failure(why, exc) from exc

    stopped_at = time.monotonic()
    old_address_removed = False
    off: list[str] = []
    try:
        if was_running:
            await tell(tr("Stopping the application for the last copy"))
            await _stop_units(backend, source.runner, names)
        for volume in volumes:
            out = await pull(
                target.side.node_id,
                owners[volume][0],
                source.node_id,
                {"idmap": source_maps[volume]} | ({} if at_once else {"previous": passes[volume]}),
                {"idmap": target_maps[volume], "into": owners[volume][1]},
            )
            stats["final_bytes"] += out["bytes"]
            stats["bytes"] += out["bytes"] if at_once else 0
        if current.address:
            await _address(source.runner, "remove", current.address)
            old_address_removed = True
        if moved.address:
            await _address(target.side.runner, "add", moved.address)
        await _free_ports(current, moved, source, target.side)
        if was_running:
            if starting is not None:
                await starting()
            await tell(tr("Starting the application in its new place"))
            await there.start_all(target.side.runner, names_of(there, moved), moved.network_name)
            await sleep(settle)
            down = await wait_running(
                there, target.side.runner, names_of(there, moved), sleep=sleep
            )
            if down:
                raise RuntimeError(
                    tr("These containers do not run on the target: {names}", names=", ".join(down))
                )
            moved.tests = await manager.smoke_tests(moved, target.side.runner, vault=vault)
            failed = [t for t in moved.tests if not t["ok"]]
            if failed:
                raise RuntimeError(manager.checks_failed(failed))
            await apply_settings.apply_all(moved, target.side.runner, vault)
        passed_on = True
        if target.reach is not None:
            await tell(tr("Keeping the old address and giving the name"))
            undo_reach = await target.reach()
        await manager.verify_ingress(
            moved, target.side.runner, moved.bind(target.side.address), backend_ready=was_running
        )
        ready_at = time.monotonic()
        record.bytes = stats["bytes"]
        # The old copy stays: stopped, and not to start again by itself. Only when that
        # holds is the move done: else everything goes back. On the same host the
        # forwarders are the new place's by now (they carry the same names).
        # (A machine's ports are passed on by the old host too: `Target.reach`.)
        apart = target.side.host_id != source.host_id and target.reach is None
        off = [n for n in names if "-in-" not in n or apart]
        await _set_policies(backend, source.runner, current, off, "no")
    except BaseException as exc:
        log.warning("relocation of %s failed, going back: %s", current.id, exc)

        async def way_back() -> None:
            await clean_target()
            if current.address and old_address_removed:
                try:
                    await _address(source.runner, "add", current.address)
                except Exception as inner:
                    left.append("address")
                    log.warning("the old address of %s is not back: %s", current.id, inner)
            try:
                await restore_forwarders(backend, current, source, vault, restore_old)
            except Exception as inner:  # the units must start in any case
                left.append("forwarders")
                log.warning("making the old forwarders of %s again failed: %s", current.id, inner)
            if off:
                try:
                    await _set_policies(
                        backend, source.runner, current, off, "always" if was_running else "no"
                    )
                except Exception as inner:  # it starts below in any case
                    left.append("policy")
                    log.warning("restart policy of %s not set back: %s", current.id, inner)
            if was_running:
                await backend.start_all(source.runner, names, current.network_name, check=False)
                try:  # `check=False` says nothing: look whether it runs
                    if await wait_running(backend, source.runner, names, sleep=sleep):
                        left.append("not running")
                except Exception as inner:
                    left.append("not running")
                    log.warning("whether %s runs again is not known: %s", current.id, inner)
            await still_reached()

        await inflight.to_the_end(way_back())
        if isinstance(exc, asyncio.CancelledError):
            raise  # the job was ended: it says so
        raise failure(
            tr(
                "The move failed and the application runs in its old place again: {error}",
                error=said(exc, 300),
            ),
            exc,
        ) from exc

    switched = now()
    record.switched_at = switched.isoformat()
    record.hold_until = hold_until(hold_days, switched)
    record.state = State.HELD if hold_days > 0 else State.DONE
    kept = trn(
        "The old copy is kept for {days} day.",
        "The old copy is kept for {days} days.",
        by="days",
        days=hold_days,
    )
    away = ready_at - stopped_at
    pause = tr(
        "The application was down for about {stop} s.",
        stop=round(away) if away >= 10 else round(away, 1),
    )
    # From when it was told to stop until its checks passed in the new place.
    record.message = joined(
        [tr("Moved."), pause if was_running else "", kept if hold_days > 0 else ""], " "
    )
    if hold_days == 0:

        async def clear_away() -> None:
            await clean_up_old(current, backend, source, moved)
            try:
                await ports_stay(moved, source, vault, target.reach)
            except Exception as exc:  # it did move, and the old copy is gone
                log.warning("the ports of %s after the old copy went: %s", moved.id, exc)
                record.message = joined([record.message, shut_since(moved, exc)], " ")

        await inflight.past_return(clear_away())
    return record


def backend_of(w: Workload) -> Backend:
    from opstend.workloads.backends import backend_for

    return backend_for(w)


def names_of(backend: Backend, w: Workload) -> list[str]:
    """The units of `w` in the order they start. A place that publishes on its own host
    (Podman, also in a virtual machine) has its entry forwarders among them; where each
    unit has an address of its own, they are left to the ingress code (#921)."""
    own = getattr(backend, "publishes_on_host", True)
    return [n for n in backend.units(w) if own or "-in-" not in n]


async def _free_ports(current: Workload, moved: Workload, source: Side, to: Side) -> None:
    """A Proxmox container with internet access has forwarders for what is published
    (#1024); Podman on the same host listens there itself. The entry makes them again where
    the move fails."""
    same = to.host_id == source.host_id
    if same and not publishes_on_host(current) and publishes_on_host(moved):
        if not ingress.ports(current):
            for cmd in guest_forward.removal_plan(current):
                await to.runner.run(cmd.argv, check=False)


async def keep_reach(w: Workload, side: Side) -> None:
    """The old copy's forwarders had the names of the new place's: after the old copy went,
    the new place's forwarders are made again (a no-op for what runs with Podman)."""
    if not publishes_on_host(w):
        await manager.forward_ports(w, side.runner, w.bind(side.address))


async def clean_up_old(
    old: Workload, backend: Backend, side: Side, now: Workload | None = None
) -> None:
    """A copy that is not used any more goes for good, with its data. `now`: the application
    where it runs. What passes its ports on has the same names in both places; on the same
    host it is left alone, for it is not this copy's any more."""
    held: frozenset[str] = frozenset()
    if now is not None:
        held = guest_forward.held_by(now, side.host_id, publishes_on_host(now))
    if held:
        await manager.remove(old, side.runner, True, held)
    else:
        await backend.remove(old, side.runner, purge=True)


def shut_since(w: Workload, exc: BaseException) -> str:
    return tr(
        "The old copy of {name} is removed, but its ports do not answer. Start {name} again; "
        "that opens them. {why}",
        name=w.name,
        why=said(exc, 300),
    )


async def ports_stay(
    now: Workload,
    side: Side,
    vault: Vault,
    reach: Callable[[], Awaitable[Any]] | None = None,
) -> None:
    """After another copy of a running application went from `side`: its ports there still
    answer. What passes them on is made again only where it is missing."""
    from opstend.workloads.backends import backend_for

    if now.guest:
        if reach is None:
            return  # nothing here passes anything on to its machine
        if (now.guest.get("forwarded") or {}).get("way") == "host":
            await reach()  # not by containers: opened again, and measured there
            return
    ports = ingress.ports(now)
    if now.state == "stopped" or not ports:
        return
    names = [ingress.container_name(now.id, port.container) for _, port in ports]
    found = await backend_for().states(side.runner, names, timeout=60, strict=True)
    if not all(n in found and found[n].running for n in names):
        if reach is not None:
            await reach()
        else:
            await old_ways_in(backend_of(now), now, side, vault)
    # Asked as for Podman: where its units have addresses of their own, `verify_ingress`
    # would make the forwarders anew first, and nothing answered for that moment.
    here = now.model_copy(update={"runtime": "", "guest": None, "host_id": side.host_id})
    await manager.verify_ingress(here, side.runner, now.bind(side.address))


async def restore_forwarders(
    backend: Backend,
    w: Workload,
    side: Side,
    vault: Vault,
    restore: Callable[[], Awaitable[None]] | None,
) -> None:
    """The new place's forwarders have the names of the old ones and replaced them; make the
    old ones again before the old copy starts. Podman makes its own from the definition."""
    if restore is not None:
        await restore()
        return
    if not backend.traits.shares_host_ports or not ingress.ports(w):
        return
    steps: list[Any] = []
    net = w.entry_network()
    how = ["--label", "opstend.published=yes"] if w.hands_out_keys() else ["--opt", "isolate=true"]
    steps.append(
        plan.Command(
            [
                "podman", "network", "create", "--label", f"opstend.workload={w.id}", *how,
                *(x for s in side.dns for x in ("--dns", s)), net,
            ],
            "",
            check=False,
        )
    )  # fmt: skip
    for service, port in ingress.ports(w):
        cfg = ingress.config_name(w.id, port.container)
        steps.append(plan.Command(["podman", "secret", "rm", cfg], "", check=False))
        steps.append(
            plan.Command(
                ["podman", "secret", "create", cfg, "-"],
                "",
                stdin_text=ingress.config(service.name, port.container),
            )
        )
        steps.append(
            plan.Command(
                plan.forwarder_command(w, service, port, w.bind(side.address)),
                "",
            )
        )
    await backend.execute(steps, side.runner, vault)


async def _ways_in_again(
    backend: Backend,
    w: Workload,
    side: Side,
    vault: Vault,
    restore: Callable[[], Awaitable[None]] | None,
) -> None:
    """The ports of `w`, which runs: its forwarders are there and answer, or are made again
    and then answer. Raises when they do not."""
    from opstend.workloads.backends import backend_for

    names = [ingress.container_name(w.id, port.container) for _, port in ingress.ports(w)]
    found = await backend_for().states(side.runner, names, timeout=60, strict=True)
    if not all(n in found and found[n].running for n in names):
        await restore_forwarders(backend, w, side, vault, restore)
    # Where the units have addresses of their own, this makes the forwarders itself.
    await manager.verify_ingress(w, side.runner, w.bind(side.address))


async def old_ways_in(
    backend: Backend,
    w: Workload,
    side: Side,
    vault: Vault,
    restore: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """A new place on the same host, once removed, took what passes the ports on to the old
    copy with it (the names are the same): make that again and start the old copy."""
    await restore_forwarders(backend, w, side, vault, restore)
    await keep_reach(w, side)
    if w.state != "stopped":
        await backend.start_all(side.runner, backend.units(w), w.network_name, check=False)


async def go_back(
    record: Relocation,
    now_workload: Workload,
    old_side: Side,
    new: Target,
    vault: Vault,
    pull: Pull,
    *,
    restore_old: Callable[[], Awaitable[None]] | None = None,
    remake: Callable[[Workload, Workload], Awaitable[None]] | None = None,
    say: Note | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    commit: Callable[[Workload], Awaitable[None]] | None = None,
) -> Workload:
    """The way back during the hold time: stop the new copy, bring what was written there
    to the old one, start and check it, have it noted (`commit`), and only then take the
    new place away. Until it is noted, a failure or an ended job leaves the application in
    the new place; after that, what could not be removed is kept in the record (`LEFT`).
    Returns the definition to keep: the one from before the move, with the access of
    today (`access_today`)."""
    if record.state != State.HELD:
        raise RuntimeError(tr("There is no old copy to go back to."))
    then = Workload.model_validate(record.before)
    # Data goes back; who reaches it and whether it runs are what they are today.
    before = access_today.keep(then, now_workload)
    if now_workload.keep_stopped or now_workload.state == "stopped":
        before.state = WorkloadState.STOPPED
    elif before.state == "stopped":
        before.state = WorkloadState.RUNNING
    # What was said before the move is about another time and, at worst, another place.
    before.message = ""
    before.i18n.pop("message", None)
    old_backend = backend_of(before)
    new_backend = new.backend
    old_names = old_backend.units(before)
    new_names = names_of(new_backend, now_workload)
    volumes = volume_owners(before)

    async def tell(text: str) -> None:
        if say is not None:
            await say(text)

    was_running = before.state != "stopped"
    await tell(tr("Stopping the application in the new place"))
    try:
        await _stop_units(new_backend, new.side.runner, new_names)
        for volume, owner in volumes.items():
            source_maps = await new_backend.id_map(new.side.runner, owner)
            old_maps = await old_backend.id_map(old_side.runner, owner)
            await pull(
                old_side.node_id,
                volume_ref(new_backend, now_workload, volume, owner),
                new.side.node_id,
                {"idmap": source_maps},
                {"idmap": old_maps, "into": volume_ref(old_backend, before, volume, owner)},
            )
        # The new place stays whole until the old copy runs and is noted.
        if now_workload.address:
            await _address(new.side.runner, "remove", now_workload.address, check=False)
        if before.address:
            await _address(old_side.runner, "add", before.address)
        if new.unreach is not None:
            await new.unreach()
        if remake is not None and access_today.differs(then, before):
            await tell(tr("Making the containers of the old place again, with today's access"))
            await remake(then, before)
        await restore_forwarders(old_backend, before, old_side, vault, restore_old)
        unset = ""
        try:
            await _set_policies(
                old_backend, old_side.runner, before, old_names, "always" if was_running else "no"
            )
        except (CommandError, PermissionError, RuntimeError) as exc:
            # The way back goes on: the data is there again and the application must run.
            log.warning("restart policy of %s not set: %s", before.id, exc)
            unset = tr(
                "It could not be set whether {name} starts with the machine: {why}",
                name=before.name, why=said(exc, 200),
            )  # fmt: skip
            await tell(unset)
        if was_running:
            await tell(tr("Starting the application in its old place"))
            await old_backend.start_all(old_side.runner, old_names, before.network_name)
            down = await wait_running(old_backend, old_side.runner, old_names, sleep=sleep)
            if down:
                raise RuntimeError(
                    tr("These containers do not run on the target: {names}", names=", ".join(down))
                )
            before.tests = await manager.smoke_tests(before, old_side.runner, vault=vault)
            failed = [t for t in before.tests if not t["ok"]]
            if failed:
                raise RuntimeError(manager.checks_failed(failed))
            await apply_settings.apply_all(before, old_side.runner, vault)
        await manager.verify_ingress(
            before, old_side.runner, before.bind(old_side.address), backend_ready=was_running
        )
    except BaseException as exc:
        log.warning("taking %s back failed, it stays in the new place: %s", before.id, exc)

        async def stay() -> None:
            # The old copy off again first: the two must never run side by side.
            try:
                await _stop_units(old_backend, old_side.runner, old_names)
                await _set_policies(old_backend, old_side.runner, before, old_names, "no")
                if before.address:
                    await _address(old_side.runner, "remove", before.address, check=False)
            except Exception as inner:  # the application must run again in any case
                log.warning("the old copy of %s was not set back: %s", before.id, inner)
            if now_workload.address:
                await _address(new.side.runner, "add", now_workload.address, check=False)
            try:
                if was_running:
                    await new_backend.start_all(
                        new.side.runner, new_names, now_workload.network_name, check=False
                    )
            except Exception as inner:  # the job says why the way back failed, not this
                log.warning("the new place of %s did not start: %s", before.id, inner)
            # On the same host the old copy's ways in had the same names and replaced those
            # of a new place that publishes no port of its own.
            try:
                await keep_reach(now_workload, new.side)
                if new.reach is not None:
                    await new.reach()
            except Exception as inner:
                log.warning("the ports of %s are not passed on: %s", before.id, inner)

        await inflight.to_the_end(stay())
        if isinstance(exc, asyncio.CancelledError):
            raise  # the job was ended: it says so
        raise RuntimeError(
            tr(
                "Going back failed and the application stays in its new place: {error}",
                error=said(exc, 300),
            )
        ) from exc

    async def leave() -> None:
        """Note where the application runs now, then take the new place away."""
        record.state = State.BACK
        record.message = unset
        if commit is not None:
            await commit(before)
        try:
            same = new.side.host_id == old_side.host_id
            try:
                await clean_up_old(now_workload, new_backend, new.side, before if same else None)
            except Exception as exc:
                if new.discard is None:
                    raise
                log.warning("units of %s stay until their machine goes: %s", before.id, exc)
            if new.discard is not None:
                await new.discard(True)
            if same:
                await ports_stay(before, old_side, vault, restore_old)
        except Exception as exc:
            record.state = State.LEFT
            record.guest = dict(now_workload.guest or record.guest)
            record.message = tr(
                "{name} runs in its old place again, but the new place could not be removed: {why}",
                name=before.name,
                why=said(exc, 200),
            )
            await tell(record.message)

    await inflight.past_return(leave())
    return before
