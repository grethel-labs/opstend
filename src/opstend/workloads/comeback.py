"""An application a job takes down comes back, or stays as it was (#953).

Before a job replaces what runs, it leaves a mark in the store: the definition as it was,
how far it got (`Phase`), and the key its commands carry. The job removes the mark when it
is done. A mark that no job works on any more (the node lost the lead, restarted, or the
job was cut off) is settled by the leader (`settle`), and only once it is shown that no
command of the earlier run can still act (`prove_quiet`): an application with data never
runs twice.

A kind of its own, so that a node of an earlier version leaves it alone.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from opstend import i18n
from opstend.adapters.runner import Runner
from opstend.core import inflight
from opstend.core.jobs import Job, JobState
from opstend.core.store import Store
from opstend.i18n import joined, tr
from opstend.workloads.backends import Can, backend_for
from opstend.workloads.backends import podman as podman_backend
from opstend.workloads.backups import images
from opstend.workloads.models import Workload
from opstend.workloads.plan import OPSTEND

log = logging.getLogger("opstend.comeback")

KIND = "comeback"
# The mark of a change of the runtime, apart: no other job writes over it or clears it.
RUNTIME = "comeback-runtime"
# Copies an earlier cut-off move left, whose mark a later job replaced (`keep_left`).
LEFT = "comeback-left"
# What would stop, make again or write into an application such a change left behind.
CHANGES = frozenset(
    f"workload.{name}"
    for name in (
        "update", "configure", "egress", "rewire", "network", "close", "reopen", "deploy",
        "first_start", "move", "restore", "recover", "own_data", "relocate",
        "relocate_back", "relocate_clean", "put_back_aside",
    )
)  # fmt: skip
DISK_RESERVE = 1024**3  # bytes that stay free where images are kept

Write = Callable[[dict[str, Any]], Awaitable[Any]]


class Phase(StrEnum):
    DOWN = "down"  # taken down; nothing of the new state has run
    STARTED = "started"  # the new state has run against the data
    WRITING = "writing"  # a backup is being written into the data


class Action(StrEnum):
    START_OLD = "start-old"
    RESTORE_BACKUP = "restore-backup"
    ASK = "ask"  # a person decides
    DROP = "drop"  # about something past
    MOVE_BACK = "move-back"  # the copy on the other host goes, then the old one starts
    MOVE_FINISH = "move-finish"  # the other host has it: the old containers go
    CLEAN = "clean"  # it runs on the old host: a copy left on the other one goes
    RUNTIME = "runtime"  # a change of the runtime goes back or is finished (`resume`)


class Mark(BaseModel):
    id: str  # the application
    job: str = ""
    key: str = ""  # the key of the job's commands, to be sealed before anything is done
    host_id: str
    other: str = ""  # the host a move takes it to
    phase: Phase = Phase.DOWN
    before: dict[str, Any]  # the application as it was
    after: dict[str, Any]  # the application as the job was making it
    was_running: bool
    has_data: bool = True
    was_well: bool = True  # it came up before the job: the way back has to as well
    backup: str | None = None  # the copy taken before the new state ran
    asks: bool = False  # nothing more is done by itself
    told: bool = False  # and the person was told so
    cleanup: bool = False  # only the copy a move left on the other host is still to go
    ran: bool = False  # the new copy may have run: its data stays
    ran_at: str = ""  # since when, for a change of the runtime
    off: bool = False  # its new machine was switched off and seen off (`silent_machine`)
    # A change of the runtime (`resume`): until it is settled, the application is held.
    runtime_change: bool = False
    back: bool = False  # such a change on the way back to the runtime it came from
    since: str = ""  # when it began; "" in a mark of 1.168 and earlier
    hold_days: int = 0  # how long the old copy is kept after it


# States an application has while a job replaces it. Anything else, somebody or something
# else gave it: that is not overwritten.
_UNDER_WAY = frozenset({"backing-up", "updating", "restoring", "deploying", "failed"})


# States that say a job works on it.
_BUSY_SAYING = frozenset({"backing-up", "updating", "restoring", "deploying", "moving"})


def decide(mark: Mark, current: dict[str, Any] | None) -> Action:
    """What to do about a mark that no job works on, given the application as it is."""
    if mark.runtime_change:
        return _decide_runtime(mark, current)
    if (
        mark.other
        and mark.other != mark.host_id
        and mark.phase != Phase.STARTED
        and current is not None
        and current.get("host_id") == mark.host_id
        and (mark.cleanup or current.get("state") not in _UNDER_WAY | {"moving"})
    ):
        # Somebody took it into operation again. The copy must not start when its host
        # comes back, so the mark stays until that is removed.
        return Action.CLEAN
    if mark.cleanup:
        return Action.DROP
    if (
        current is None
        or current.get("state") not in _UNDER_WAY | ({"moving"} if mark.other else set())
        or current.get("host_id") != mark.host_id
    ):
        return Action.DROP
    if mark.other:
        return Action.MOVE_FINISH if mark.phase == Phase.STARTED else Action.MOVE_BACK
    if mark.phase == Phase.WRITING:
        return Action.ASK  # half written data must not be started
    if mark.phase == Phase.DOWN or not mark.has_data:
        return Action.START_OLD
    if mark.backup:
        return Action.RESTORE_BACKUP  # as the job itself goes back
    return Action.START_OLD if images(mark.after) == images(mark.before) else Action.ASK


# A new copy that ran longer than this before anybody came for it holds data of its own.
FRESH = timedelta(minutes=10)


def _decide_runtime(mark: Mark, current: dict[str, Any] | None) -> Action:
    if current is None or current.get("state") == "removed":
        return Action.DROP
    switched = current.get("runtime", "") != mark.before.get("runtime", "")
    if not mark.since:  # an earlier version noted too little to act by itself
        return Action.DROP if switched else Action.ASK
    # A machine only switched off has nothing anybody could have written to keep.
    if not switched and not mark.back and mark.ran and not mark.off:
        if datetime.now(UTC) - datetime.fromisoformat(mark.ran_at) > FRESH:
            return Action.ASK
    return Action.RUNTIME


def half_written(store: Store, workload_id: str) -> Mark | None:
    """The mark of a cut-off job that may have left the data half written."""
    if not (found := store.get(KIND, workload_id)):
        return None
    mark = Mark.model_validate(found)
    return mark if mark.asks and mark.phase == Phase.WRITING else None


def half_said() -> str:
    return tr("Its data may be half changed, so it is not started. Restore a backup.")


def held(store: Store, workload_id: str) -> str:
    """Why nothing of it is started by hand ("" when it may be): it is being moved, or a
    move was cut off, and either copy may be the wrong one to start."""
    if not (found := store.get(RUNTIME, workload_id)):
        return ""
    if found.get("asks"):
        return check_both()
    job = store.get("job", str(found.get("job") or "")) or {}
    if job.get("state") in ("running", "verifying"):
        return _moving(Mark.model_validate(found))
    return tr(
        "A move was cut off. The data it had before is untouched. OpsTend puts the "
        "application right by itself as soon as its computers answer; you need not do "
        "anything."
    )


def _moving(mark: Mark) -> str:
    """What is said while the move is under way, as it should be."""
    if mark.back or not mark.was_running:
        return tr("The application is being moved right now. The job shows how far it is.")
    before = Workload.model_validate(mark.before)
    if backend_for(before).why_not(Can.READ_WHILE_RUNNING, before.name):
        return tr(
            "The application is being moved right now. It stands still until its data is "
            "copied. The job shows how far it is."
        )
    return tr(
        "The application is being moved right now. It goes on running and stands still only "
        "briefly at the end. The job shows how far it is."
    )


def check_both() -> str:
    """Said where OpsTend cannot settle it by itself."""
    return tr(
        "A move was cut off. The data it had before is untouched. It is not started, and "
        "not moved again: a second copy of it may exist. Check both places."
    )


# So long the job of a cut-off move says that OpsTend is still looking.
LOOKS = timedelta(minutes=15)


def _stopped() -> str:
    return tr("The node that ran this job stopped before it finished.")


async def job_says(ops: Any, mark: Mark, *result: str) -> None:
    """What became of a move, on the job whose leader ended; without `result`: that it is
    looked at. Only over what was said of that end, never over the outcome of a job that
    ended in another way. The log gets an entry of its own, with its time."""
    found = ops.store.get("job", mark.job) if mark.job else None
    if found is None:
        return
    job = Job.model_validate(found)
    if job.state != JobState.FAILED or job.ended_by or not _about_the_end(job):
        return
    if result:
        said = joined([_stopped(), *result], " ")
    elif datetime.now(UTC) - job.updated_at < LOOKS:
        looks = tr("OpsTend is looking what became of it and writes it here.")
        said = joined([_stopped(), looks], " ")
    else:
        said = tr("The node that ran this job stopped before it finished. Check the target.")
    if job.message == said:
        return
    job.message = said  # `updated_at` stays: it is when the job ended
    job.remember_texts("message")
    data = job.model_dump(mode="json")
    await ops.write({"op": "put", "kind": "job", "id": job.id, "data": data})
    if result and (audit := getattr(ops, "audit", None)) is not None:
        audit("opstend", "job.settled", job.target, "ok", job.id)


def _about_the_end(job: Job) -> bool:
    meta = job.i18n.get("message")
    shown = i18n.render(meta, i18n.DEFAULT) if meta else job.message
    return shown.startswith("The node that ran this job stopped before it finished.")


def refused(store: Store, action: str, params: dict[str, Any]) -> str:
    """Why this step is not carried out ("" when it is): see `held`."""
    if action == "service.restart":  # self-management, of one that crashed or failed
        service = store.get("service", str(params.get("service", ""))) or {}
        return held_down(store, str(service.get("workload_id", "")))
    if action not in CHANGES and not (
        action == "workload.power" and params.get("action") != "stop"
    ):
        return ""
    return held(store, str(params.get("workload", "")))


def held_down(store: Store, workload_id: str) -> str:
    """Like `held`, for what brings back an application that should run: one that runs
    and only crashed may be restarted, one that failed or was stopped may not."""
    if (store.get("workload", workload_id) or {}).get("state") == "running":
        return ""
    return held(store, workload_id)


def _kind(mark: Mark) -> str:
    return RUNTIME if mark.runtime_change else KIND


async def put(write: Write, mark: Mark) -> None:
    data = mark.model_dump(mode="json")
    await write({"op": "put", "kind": _kind(mark), "id": mark.id, "data": data})


async def keep_left(write: Write, store: Store, workload_id: str) -> None:
    """Before a job writes its own mark over one of a move that left a copy behind: that
    one is kept apart, so that the copy is still removed (`settle_left`)."""
    if not (found := store.get(KIND, workload_id)):
        return
    mark = Mark.model_validate(found)
    if mark.other and mark.other != mark.host_id and (mark.cleanup or mark.phase != Phase.STARTED):
        data = mark.model_copy(update={"cleanup": True, "asks": False}).model_dump(mode="json")
        await write({"op": "put", "kind": LEFT, "id": left_id(mark), "data": data})


def left_id(mark: Mark) -> str:
    return f"{mark.id}@{mark.other}"


async def settle_left(
    store: Store,
    write: Write,
    busy: Callable[[], set[str]],
    held: set[str],
    prove_quiet: Callable[[Mark], Awaitable[bool | None]],
    act: Callable[[Action, Mark], Awaitable[None]],
) -> None:
    """Remove the copies kept apart, once their computers answer. One on the computer the
    application lives on now is no leftover any more."""
    for found in store.list(LEFT):
        mark = Mark.model_validate(found)
        target = f"workload/{mark.id}"
        if target in busy():
            continue
        gone = {"op": "delete", "kind": LEFT, "id": left_id(mark)}
        current = store.get("workload", mark.id)
        if current is None or current.get("state") == "removed":
            await write(gone)
            continue
        if current.get("host_id") == mark.other:
            await write(gone)
            continue
        latest = store.get(KIND, mark.id)
        if latest and latest.get("other") == mark.other:
            continue  # the later move to the same computer sees to it
        held.add(target)
        try:
            if await prove_quiet(mark.model_copy(update={"host_id": mark.other})) is not True:
                continue
            # Asking took a while: looked at again.
            current = store.get("workload", mark.id) or {}
            if target in busy() or current.get("host_id") == mark.other:
                continue
            # A key of its own, as for every run: a later leader seals it first.
            mark = mark.model_copy(update={"key": secrets.token_hex(16)})
            data = mark.model_dump(mode="json")
            await write({"op": "put", "kind": LEFT, "id": left_id(mark), "data": data})
            try:
                with inflight.tagged(mark.key, False):
                    await act(Action.CLEAN, mark)
            except Exception:
                log.warning("the copy of %s stays for now", mark.id, exc_info=True)
                continue
            await write(gone)
        finally:
            held.discard(target)


async def advance(write: Write, store: Store, workload_id: str, phase: Phase) -> None:
    if found := store.get(KIND, workload_id):
        await put(write, Mark.model_validate(found | {"phase": phase}))


async def made(write: Write, store: Store, workload_id: str, after: dict[str, Any]) -> None:
    """The new place exists (a VM, with its host): what a later run needs to know of it."""
    if found := store.get(RUNTIME, workload_id):
        await put(write, Mark.model_validate(found | {"after": after}))


async def started(write: Write, store: Store, workload_id: str) -> None:
    """The new copy is about to start: from now on it may hold data of its own."""
    if found := store.get(RUNTIME, workload_id):
        at = datetime.now(UTC).isoformat()
        await put(write, Mark.model_validate(found | {"ran": True, "ran_at": at}))


async def left_to_a_person(
    write: Write, store: Store, workload_id: str, *, told: bool = False
) -> None:
    if found := store.get(KIND, workload_id) or store.get(RUNTIME, workload_id):
        await put(write, Mark.model_validate(found | {"asks": True, "told": told}))


async def clear(write: Write, workload_id: str) -> None:
    await write({"op": "delete", "kind": KIND, "id": workload_id})


async def release(write: Write, workload_id: str) -> None:
    """The change of the runtime ended, or the application is gone."""
    await write({"op": "delete", "kind": RUNTIME, "id": workload_id})


async def quiet(runner: Runner, mark: Mark) -> bool | None:
    """Whether no command of the earlier run can act on this machine any more: its key is
    sealed there first, then asked what runs (`Registry.seal`). None: it cannot be shown."""
    if not mark.key:
        return None
    try:
        found = await runner.commands(mark.key, seal=True)
    except Exception as exc:  # out of reach: asked again later
        log.info("could not ask about the commands of %s: %s", mark.id, exc)
        return False
    return None if found is None else not found


async def settle(
    store: Store,
    write: Write,
    busy: Callable[[], set[str]],
    held: set[str],
    prove_quiet: Callable[[Mark], Awaitable[bool | None]],
    act: Callable[[Action, Mark], Awaitable[None]],
    tell: Callable[[Mark, str], Awaitable[None]],
) -> None:
    """Settle every mark no job works on. `busy` names what running jobs touch now;
    `held` takes what is being brought back, so that no job starts on it meanwhile.
    `prove_quiet`: True when no command of the earlier run can act any more, False when
    one still may (asked again later), None when that cannot be shown at all. `tell` is
    told why nothing was done: "waiting", "unproven", "ask" or "failed"."""
    for found in [*store.list(KIND), *store.list(RUNTIME)]:
        target = f"workload/{found['id']}"
        if target in busy():
            continue
        held.add(target)
        try:
            await _settle_one(store, write, found, busy, prove_quiet, act, tell)
        finally:
            held.discard(target)


async def _settle_one(
    store: Store,
    write: Write,
    found: dict[str, Any],
    busy: Callable[[], set[str]],
    prove_quiet: Callable[[Mark], Awaitable[bool | None]],
    act: Callable[[Action, Mark], Awaitable[None]],
    tell: Callable[[Mark, str], Awaitable[None]],
) -> None:
    mark = Mark.model_validate(found)
    first = decide(mark, store.get("workload", mark.id))
    drop = release if mark.runtime_change else clear
    if first == Action.DROP:
        await drop(write, mark.id)
        return
    if first == Action.CLEAN:
        await _clean(store, write, mark, prove_quiet, act)
        return
    if mark.asks:
        busy_saying = (store.get("workload", mark.id) or {}).get("state") in _BUSY_SAYING
        if not mark.told and busy_saying:
            # Nobody was told (1.168.2 noted `asks` first): the application still says
            # that something works on it, and nothing may be done while it does.
            await tell(mark, "ask" if mark.phase == Phase.WRITING else "failed")
            await put(write, mark.model_copy(update={"told": True}))
        return
    quiet = await prove_quiet(mark)
    if quiet is False:
        await tell(mark, "waiting")
        return
    # Asking the machines took a while: looked at again.
    if (now := store.get(_kind(mark), mark.id)) is None or f"workload/{mark.id}" in busy():
        return
    mark = Mark.model_validate(now)
    action = decide(mark, store.get("workload", mark.id))
    if action == Action.DROP:
        await drop(write, mark.id)
        return
    if quiet is None or action == Action.ASK:
        # Told first: cut in between, the next leader tells it again rather than never.
        asking = mark.model_copy(update={"asks": True, "told": True})
        await tell(asking, "unproven" if quiet is None else "ask")
        await put(write, asking)
        return
    # A key of its own, so that a further change of leader can seal this run too.
    mark = mark.model_copy(update={"key": secrets.token_hex(16)})
    await put(write, mark)
    try:
        with inflight.tagged(mark.key, False):
            await act(action, mark)
    except Exception:
        log.warning("could not bring %s back", mark.id, exc_info=True)
        await tell(mark.model_copy(update={"asks": True}), "failed")
        await left_to_a_person(write, store, mark.id, told=True)
        return
    await drop(write, mark.id)


async def _clean(
    store: Store,
    write: Write,
    mark: Mark,
    prove_quiet: Callable[[Mark], Awaitable[bool | None]],
    act: Callable[[Action, Mark], Awaitable[None]],
) -> None:
    """Remove the copy a cut-off move left, once its host answers. Nothing is said of
    it: the application runs, and a host out of reach is asked again later."""
    if not mark.cleanup:
        mark = mark.model_copy(update={"cleanup": True, "asks": False})
        await put(write, mark)
    # Only the copy's host has to show that nothing of the job acts there any more.
    if await prove_quiet(mark.model_copy(update={"host_id": mark.other})) is not True:
        return
    if decide(mark, store.get("workload", mark.id)) != Action.CLEAN:  # looked at again
        return
    # A key of its own, as for every run: a later leader seals it before anything else.
    mark = mark.model_copy(update={"key": secrets.token_hex(16)})
    await put(write, mark)
    try:
        with inflight.tagged(mark.key, False):
            await act(Action.CLEAN, mark)
    except Exception:
        log.warning("the copy of %s stays for now", mark.id, exc_info=True)
        return
    await clear(write, mark.id)


async def fetch(
    plan: list[Any], runner: Runner, run: Callable[[list[Any]], Awaitable[Any]], *, missing: bool
) -> list[Any]:
    """Download what `plan` needs, before anything is taken down, and return the rest of
    the plan. `run` carries commands of a plan out. `missing`: only what is not there yet
    (the way back, or after it was downloaded for this change); otherwise a tag that
    moved is followed, as the plan itself would."""
    # A machine that replaced a lost one has no Podman yet: preparing it comes first.
    if ready := [c for c in plan if c.argv == [OPSTEND, "prepare-containers"]]:
        await run(ready)
        plan = [c for c in plan if c not in ready]
    for command in (c for c in plan if getattr(c, "fetches", False)):
        try:
            await run([command])
        except Exception:
            if not missing:
                raise
            log.warning("the images could not be fetched ahead", exc_info=True)
    plan = [c for c in plan if not getattr(c, "fetches", False)]
    pulls = [c for c in plan if podman_backend.is_pull(c.argv)]
    new: list[str] = []  # downloaded here: removed again if the disk got too full
    try:
        for command in pulls:
            image = command.argv[-1]
            present = await podman_backend.image_exists(runner, image)
            if present and missing:
                continue
            await _room(runner)
            await run([command])
            if not present:
                new.append(image)
            await _room(runner)
    except BaseException:
        for image in new:
            await podman_backend.remove_image(runner, image)
        raise
    return [c for c in plan if c not in pulls]


async def _room(runner: Runner) -> None:
    """A download must not fill the disk under what runs on it."""
    free = await podman_backend.storage_free(runner)
    if free is not None and free < DISK_RESERVE:
        raise RuntimeError(
            tr(
                "Too little space is free on the computer of this application to download "
                "what is needed. The application was left as it is."
            )
        )
