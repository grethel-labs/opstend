"""A change of the runtime that nobody works on any more goes back or is finished (#975).

The old copy is whole until the change is noted: nothing writes into it, and it was
stopped before the new one started. So going back starts it with its data, after the new
one is shown not to run; what the new one wrote stays where it is. Never both.

Every step leaves a state that this module takes up again from the beginning: the mark
goes only when all of it is done.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from opstend.core.host_names import name_of
from opstend.core.jobs import PERSON, Context, JobError, Step
from opstend.core.policy import Category
from opstend.i18n import joined, said, tr
from opstend.workloads import comeback, relocate
from opstend.workloads.backends import backend_for, runtime_of, traits_of, vm
from opstend.workloads.models import Workload, WorkloadState
from opstend.workloads.move import _address
from opstend.workloads.plan import volume_owners

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger(__name__)

ACTION = "workload.relocate_resume"
NEW, OLD = "new", "old"  # which place a person keeps


class StillRuns(RuntimeError):
    """A copy that must not run could not be shown to be stopped: nothing is started."""


async def settle(ops: Any, mark: comeback.Mark) -> None:
    """What the leader does by itself (`comeback.decide`)."""
    doc = ops.store.get("workload", mark.id)
    switched = doc.get("runtime", "") != mark.before.get("runtime", "")
    if mark.back:
        await (_back_done(ops, mark) if switched else stay(ops, mark, force=False))
    elif switched:
        await _record(ops, mark)
    else:
        await go_back(ops, mark, force=False)


def _sides(mark: comeback.Mark) -> tuple[Workload, Workload]:
    return Workload.model_validate(mark.before), Workload.model_validate(mark.after)


def _made(mark: comeback.Mark) -> bool:
    """Whether the new place exists: a VM is known only once it was made, and units on
    the same computer under the same backend would be the old ones."""
    before, after = _sides(mark)
    if traits_of(after.runtime).own_machine:
        return bool(after.guest)
    return after.host_id != before.host_id or backend_for(after).name != backend_for(before).name


async def _stop(ops: Any, w: Workload, *, force: bool) -> None:
    """The units of `w` run no more, also not after a restart of their computer: seen,
    or else `StillRuns`. `force`: a VM that does not answer is switched off."""
    backend = backend_for(w)
    names = backend.units(w)
    try:
        runner = ops.side(w.host_id or "")[0].runner
        for name in reversed(names):
            await backend.stop(runner, [name], grace=30, timeout=90, check=False)
        await ops.policy(w, runner, names, "no")
        found = await backend.states(runner, names, timeout=120, strict=True)
        if not any(x.running for x in found.values()):
            return
    except Exception as exc:
        log.info("could not stop %s in its %s place: %s", w.id, runtime_of(w), exc)
    if force and w.guest and ops.guests is not None:
        await _unmake(ops, w, purge=False)
        return
    raise _still_runs(ops, w)


def _still_runs(ops: Any, w: Workload) -> StillRuns:
    return StillRuns(
        tr(
            "It could not be made sure that {name} no longer runs on {host}, so it was not "
            "started a second time.",
            name=w.name,
            host=name_of(ops.store, w.host_id or ""),
        )
    )


async def _unmake(ops: Any, w: Workload, *, purge: bool) -> None:
    definition = w.model_dump(mode="json")
    params = {"workload": w.id, "definition": definition, "purge": purge}
    done = await ops.guests("unmake", params)
    if done and done.get("shared"):  # another application's machine too: left as it is
        raise _still_runs(ops, w)


async def _start(ops: Any, w: Workload, *, running: bool) -> None:
    backend = backend_for(w)
    names = backend.units(w)
    side = ops.side(w.host_id or "")[0]
    await relocate.restore_forwarders(backend, w, side, ops.vault, None)
    if w.address:
        await _address(side.runner, "add", w.address, check=False)
    if not running:
        return
    await ops.policy(w, side.runner, names, "always")
    await backend.start_all(side.runner, names, w.network_name)
    if down := await relocate.wait_running(backend, side.runner, names):
        raise RuntimeError(
            tr("These containers do not run on the target: {names}", names=", ".join(down))
        )


async def go_back(ops: Any, mark: comeback.Mark, *, force: bool) -> None:
    """Take it back to where it was before the change."""
    before, after = _sides(mark)
    notes: list[str] = []
    record = None
    discard = False
    switched = ops.store.get("workload", mark.id).get("runtime", "")
    if _made(mark):
        if (
            mark.ran or not mark.since or switched != before.runtime
        ):  # it may hold data of its own: that stays
            if not mark.off:
                await _stop(ops, after, force=force)
            if after.address and not mark.off:
                side = ops.side(after.host_id or "")[0]
                await _address(side.runner, "remove", after.address, check=False)
            if after.guest and ops.guests is not None:
                definition = after.model_dump(mode="json")
                await ops.guests("unreach", {"workload": after.id, "definition": definition})
            if volume_owners(after):
                left = tr(
                    "What was written in the new place on {host} is kept there. “Clean up” "
                    "removes it with its data.",
                    host=name_of(ops.store, after.host_id or ""),
                )
                notes.append(left)
                record = _relocation(mark, relocate.State.LEFT, left)
            elif after.guest:  # no data in it: it goes, or its name is taken for good
                discard = True
        else:
            try:
                await _remove_new(ops, after)
            except Exception as exc:
                if isinstance(exc, StillRuns) or not after.guest:
                    raise
                # Nothing ever ran in that machine: it waits, the application does not.
                log.warning("the machine made for %s stays: %s", mark.id, said(exc, 200))
                left = tr(
                    "The virtual machine made for the move is still there on {host}. "
                    "“Clean up” removes it.",
                    host=name_of(ops.store, before.host_id or ""),
                )
                notes += [left, said(exc, 300)]
                record = _relocation(mark, relocate.State.LEFT, left)
                record.never_used = True
    elif traits_of(after.runtime).own_machine:
        text, record = await _begun(ops, mark, before, after)
        notes.append(text)
    await _start(ops, before, running=mark.was_running)
    state = WorkloadState.RUNNING if mark.was_running else WorkloadState.STOPPED
    cut = tr("A move was cut off.")
    there = tr("The application is in its old place again, with the data it had there.")
    why = joined([cut, there], " ")
    before.state = state
    before.message = joined([why, *notes], " ")
    before.i18n.pop("message", None)
    before.remember_texts("message")
    await ops._put(before)
    if discard:  # only now that it runs again
        try:
            await _remove_new(ops, after)
        except Exception as exc:
            log.warning("the machine of %s stays: %s", before.id, exc)
            left = tr(
                "The virtual machine made for the move is still there on {host}. "
                "“Clean up” removes it.",
                host=name_of(ops.store, before.host_id or ""),
            )
            before.message = joined([why, *notes, left], " ")
            before.i18n.pop("message", None)
            before.remember_texts("message")
            await ops._put(before)
            record = _relocation(mark, relocate.State.LEFT, left)
    if record is not None:  # the leftover has its "Clean up"
        await _keep(ops, record)
        again = tr("First remove what is left with “Clean up”; then you can start the move again.")
        await comeback.job_says(ops, mark, there, again)
    elif notes:  # it says where to look first
        await comeback.job_says(ops, mark, there, *notes)
    else:
        again = tr("You can start the move again.")
        await comeback.job_says(ops, mark, there, again)


async def _begun(
    ops: Any, mark: comeback.Mark, before: Workload, after: Workload
) -> tuple[str, relocate.Relocation | None]:
    """What is said of a machine the change had only begun. Where the server shows the one
    this job made, it gets the "Clean up" of every other leftover (#1240)."""
    name, host = vm.guest_name(before), name_of(ops.store, before.host_id or "")
    guest = None
    if ops.guests is not None and mark.job:
        params = {
            "workload": mark.id, "definition": after.model_dump(mode="json"),
            "host": before.host_id, "job": mark.job,
        }  # fmt: skip
        try:
            guest = ((await ops.guests("begun", params)) or {}).get("guest")
        except Exception as exc:  # going back does not wait for this
            log.info("asking for the begun machine of %s failed: %s", mark.id, exc)
    if not guest:
        said = tr(
            "A virtual machine or system container {name} may have been left half made "
            "on {host}. Check there and delete it.",
            name=name,
            host=host,
        )
        return said, None
    left = tr(
        "The virtual machine {name} was begun for it on {host} and never used. “Clean up” "
        "removes it.",
        name=name,
        host=host,
    )
    there = {**mark.after, "guest": guest, "host_id": guest["host"]}
    record = _relocation(mark.model_copy(update={"after": there}), relocate.State.LEFT, left)
    record.never_used = True
    return left, record


async def _remove_new(ops: Any, after: Workload) -> None:
    """The new place goes with the half copied data: nothing of it ever ran."""
    if after.guest and ops.guests is not None:
        await _unmake(ops, after, purge=True)
        return
    backend = backend_for(after)
    runner = ops.side(after.host_id or "")[0].runner
    await backend.remove(after, runner, purge=True)
    if await backend.states(runner, backend.units(after), timeout=60, strict=True):
        raise _still_runs(ops, after)


async def stay(ops: Any, mark: comeback.Mark, *, force: bool) -> None:
    """A way back that was cut off: the old copy is half written, the new place whole."""
    new, old = _sides(mark)  # of a way back: from the new place to the old one
    await _stop(ops, old, force=force)
    if new.guest and ops.guests is not None:
        await ops.guests("boot", {"workload": new.id, "definition": mark.before})
    await _start(ops, new, running=mark.was_running)
    if new.guest and ops.guests is not None and mark.was_running:
        await ops.guests("forward", {"workload": new.id, "definition": mark.before})
    new.state = WorkloadState.RUNNING if mark.was_running else WorkloadState.STOPPED
    new.message = tr(
        "Going back to its old place was cut off. The application stays in its new place; "
        "go back again when you want to."
    )
    new.i18n.pop("message", None)
    new.remember_texts("message")
    await ops._put(new)
    await comeback.job_says(ops, mark, new.message)


async def _back_done(ops: Any, mark: comeback.Mark) -> None:
    """Noted as back: what may be left of the new place gets its "Clean up"."""
    found = ops.store.get(relocate.KIND, mark.id)
    if found and found.get("state") in (relocate.State.HELD, relocate.State.BACK):
        record = relocate.Relocation.model_validate(found)
        record.state = relocate.State.LEFT
        record.guest = dict(mark.before.get("guest") or record.guest)
        record.message = tr("What is left of the new place is removed with “Clean up”.")
        await _keep(ops, record)
    there = tr("The application is in its old place again.")
    await comeback.job_says(ops, mark, there)


def _relocation(mark: comeback.Mark, state: str, message: str = "") -> relocate.Relocation:
    before, after = _sides(mark)
    at = relocate.now()
    return relocate.Relocation(
        workload=mark.id,
        from_runtime=runtime_of(before),
        to_runtime=runtime_of(after),
        from_host=before.host_id or "",
        to_host=after.host_id or "",
        state=state,
        started_at=mark.since or at.isoformat(),
        switched_at=at.isoformat(),
        hold_days=mark.hold_days,
        hold_until=relocate.hold_until(mark.hold_days, at),
        before=mark.before,
        guest=dict(after.guest or {}),
        message=message,
    )


async def _record(ops: Any, mark: comeback.Mark) -> None:
    """Switched, but the note of the old copy is missing: without it nothing knows of it."""
    there = tr("The move was finished: the application is in its new place.")
    await comeback.job_says(ops, mark, there)
    found = ops.store.get(relocate.KIND, mark.id)
    if found and found.get("started_at", "") >= mark.since:
        return
    doc = ops.store.get("workload", mark.id)
    now = mark.model_copy(update={"after": doc})
    state = relocate.State.HELD if mark.hold_days > 0 else relocate.State.DONE
    await _keep(ops, _relocation(now, state))


async def _keep(ops: Any, record: relocate.Relocation) -> None:
    data = record.model_dump(mode="json")
    await ops.write({"op": "put", "kind": relocate.KIND, "id": record.workload, "data": data})


async def _start_new(ops: Any, mark: comeback.Mark, after: Workload) -> None:
    if after.guest and ops.guests is not None:
        definition = after.model_dump(mode="json")
        await ops.guests("boot", {"workload": after.id, "definition": definition})
    await _start(ops, after, running=mark.was_running)
    if after.guest and ops.guests is not None and mark.was_running:
        definition = after.model_dump(mode="json")
        await ops.guests("forward", {"workload": after.id, "definition": definition})


async def finish(ops: Any, mark: comeback.Mark, *, force: bool) -> None:
    """A person keeps the new place: it is started there, and the old copy noted."""
    before, after = _sides(mark)
    if not _made(mark):
        raise RuntimeError(tr("The new place was never made: take it back to the old one."))
    await _stop(ops, before, force=force)
    try:
        await _start_new(ops, mark, after)
    except Exception as exc:
        if not after.guest:
            raise
        raise RuntimeError(
            tr(
                "{name} could not be started in its virtual machine: {why} Nothing runs at "
                "its old place. Try again when another node leads, or take it back to its "
                "old place.",
                name=before.name,
                why=said(exc, 200),
            )
        ) from exc
    after.state = WorkloadState.RUNNING if mark.was_running else WorkloadState.STOPPED
    after.message = tr("Moved.")
    after.i18n.pop("message", None)
    after.remember_texts("message")
    await ops._put(after)
    state = relocate.State.HELD if mark.hold_days > 0 else relocate.State.DONE
    await _keep(ops, _relocation(mark, state))
    there = tr("The move was finished: the application is in its new place.")
    await comeback.job_says(ops, mark, there)


# -- the click --------------------------------------------------------------------------


def _title(name: str, keep: str) -> str:
    if keep == NEW:
        return tr("Keep {name} in its new place", name=name)
    return tr("Take {name} back to its old place", name=name)


def _places(mark: comeback.Mark) -> list[str]:
    """What a person may choose. `NEW` is the place in the new runtime: kept only where
    the last copy was finished (`ran`), and the only choice for a cut-off way back, whose
    old copy is half written."""
    if mark.back:
        return [NEW]
    return [OLD, NEW] if mark.ran and _made(mark) else [OLD]


def _what(rt: Runtime, mark: comeback.Mark, keep: str) -> str:
    """What the job does, and what may be lost with it: said before anybody approves."""
    before, after = _sides(mark)
    if mark.back:
        return tr(
            "Going back to its old place was cut off. The old copy is stopped; the "
            "application then runs on {host} in its new place, with its data. You can go "
            "back again afterwards.",
            host=name_of(rt.store, before.host_id or ""),
        )
    told = [
        tr(
            "A move was cut off. The place it was not meant to stay in is "
            "stopped first; a virtual machine that does not answer is switched off."
        )
    ]
    if keep == NEW:
        told.append(
            tr(
                "It then runs on {host}, with what was copied or written there. The old copy "
                "is kept.",
                host=name_of(rt.store, after.host_id or ""),
            )
        )
    elif _made(mark) and (mark.ran or not mark.since):
        told.append(
            tr(
                "It then runs on {host} again with the data it had before the change. What was "
                "written in the new place since is missing there; it is kept in the new place.",
                host=name_of(rt.store, before.host_id or ""),
            )
        )
    else:
        told.append(
            tr(
                "It then runs on {host} again with the data it had before the change.",
                host=name_of(rt.store, before.host_id or ""),
            )
        )
        if not _made(mark) and traits_of(after.runtime).own_machine:
            told.append(
                tr(
                    "A half made virtual machine or system container may be left on {host}.",
                    host=name_of(rt.store, before.host_id or ""),
                )
            )
    return joined(told, " ")


def wanted(rt: Runtime) -> list[dict[str, Any]]:
    """Where nothing is done by itself: one offer for each place a person may keep. An
    offer goes when the mark does."""
    offers: list[dict[str, Any]] = []
    for found in rt.store.list(comeback.RUNTIME):
        mark = comeback.Mark.model_validate(found)
        if not mark.asks:
            continue
        name = str(mark.before.get("name") or mark.id)
        for keep in _places(mark):
            offers.append(
                {
                    "category": Category.DEPLOY,
                    "target": f"workload/{mark.id}",
                    "title": _title(name, keep),
                    "reason": _what(rt, mark, keep),
                    "steps": [
                        Step(
                            action=ACTION,
                            params={"workload": mark.id, "keep": keep, PERSON: True},
                        )
                    ],
                    "key": f"runtime-resume:{mark.id}:{keep}",
                    "ask": True,
                }
            )
    return offers


class Resume:
    name = ACTION
    category = str(Category.DEPLOY)

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Any) -> Any:
        # What the offer says, not the versions: what the application says of itself is
        # written again and again while it runs.
        ident = str(params.get("workload", ""))
        mark = store.get(comeback.RUNTIME, ident) or {}
        doc = store.get("workload", ident) or {}
        return [
            params,
            [mark.get(x) for x in ("since", "ran", "back", "asks")],
            [mark.get(x, {}).get("host_id") for x in ("before", "after")],
            [doc.get(x, "") for x in ("runtime", "host_id", "state")],
        ]

    def _mark(self, params: dict[str, Any]) -> comeback.Mark:
        found = self.rt.store.get(comeback.RUNTIME, str(params.get("workload", "")))
        mark = comeback.Mark.model_validate(found) if found is not None else None
        if mark is None or params.get("keep") not in _places(mark):
            raise JobError(tr("No cut-off move is waiting to be settled."))
        return mark

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        return _what(self.rt, self._mark(params), str(params["keep"]))

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        mark = self._mark(params)
        if params.get(PERSON) is not True:
            raise JobError(tr("Only a person settles this, by approving the job."))
        ops = self.rt.backend.backup_ops()  # type: ignore[attr-defined]
        if await ops._quiet(mark) is False:
            raise JobError(
                tr("Commands of the job that was cut off may still be running. Try again later.")
            )
        if mark.back:
            await stay(ops, mark, force=True)
        elif params["keep"] == NEW:
            await finish(ops, mark, force=True)
        else:
            await go_back(ops, mark, force=True)
        await comeback.release(self.rt.write, mark.id)
        return {"workload": mark.id, "keep": params["keep"]}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return self.rt.store.get(comeback.RUNTIME, str(params.get("workload", ""))) is None

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        return None
