"""The jobs that move an application between runtimes (issue #306, phase P5).

- `workload.relocate`: move to another runtime of the same host (Podman on the host, a
  Proxmox container). A person approves its preview; nothing here starts by itself.
- `workload.relocate_back`: the way back during the hold time.
- `workload.relocate_clean`: the old copy goes, after the hold time (or at once, by hand).

The engine is `workloads.relocate`; this module reads the store, builds the two sides and
keeps the record of the move (`relocation`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from opstend import secretstore
from opstend.adapters.runner import Runner
from opstend.core import inflight
from opstend.core.host_names import name_of
from opstend.core.jobs import NOTE, Context, JobError
from opstend.core.store import Store
from opstend.entry import callers
from opstend.entry.endpoint import endpoint_of
from opstend.i18n import joined, said, tr, trn
from opstend.workloads import backends, comeback, guest_reach, guests, relocate, runtime_resume
from opstend.workloads.backends import load, runtime_of
from opstend.workloads.guest_reach import side_of
from opstend.workloads.models import ENTRY_LINK, Workload
from opstend.workloads.move import Side
from opstend.workloads.plan import volume_owners

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "workload.relocate"
BACK = "workload.relocate_back"
CLEAN = "workload.relocate_clean"
SETTINGS = "relocation_settings"  # store: {"hold_days": n}, id "default"
CATEGORY = "deploy"
STATES = ("running", "stopped")

log = logging.getLogger("opstend.relocate")

BOOT_WAIT_S = 300  # how long a machine just started may take to answer


def hold_days(store: Store) -> int:
    """The hold time of an old copy: the setting, else 14 days. 0 cleans up at once."""
    doc = store.get(SETTINGS, "default") or {}
    try:
        value = int(doc.get("hold_days", relocate.DEFAULT_HOLD_DAYS))
    except (TypeError, ValueError):
        return relocate.DEFAULT_HOLD_DAYS
    return min(max(value, 0), relocate.MAX_HOLD_DAYS)


def record_of(store: Store, workload_id: str) -> relocate.Relocation | None:
    doc = store.get(relocate.KIND, workload_id)
    return relocate.Relocation.model_validate(doc) if doc else None


async def not_reached_text(rt: Runtime, guest: dict[str, Any], name: str) -> str:
    """Said of a virtual machine the leader does not get to while its server does; else ""."""
    from opstend.cluster import reach_probe

    node, server = str(guest.get("node") or ""), str(guest.get("server") or "")
    if not await reach_probe.only_through(rt, node, server):
        return ""
    leader = rt.config.node.id
    return tr(
        "{leader} cannot reach the virtual machine of {name}: only {server}, the server it "
        "runs on, does. Give {leader} a way into the machine's network, then try again.",
        leader=str((rt.store.get("node", leader) or {}).get("name") or leader),
        name=name,
        server=str((rt.store.get("node", server) or {}).get("name") or server),
    )


async def await_machine(rt: Runtime, guest: dict[str, Any], runner: Runner, name: str) -> None:
    """Wait for a machine that was just started again, and say why where it stays silent."""
    try:
        await _answers(runner)
    except Exception as exc:
        said = ""
        with contextlib.suppress(Exception):  # asking why never takes the place of the failure
            said = await not_reached_text(rt, guest, name)
        raise JobError(
            said
            or tr(
                "The virtual machine of {name} did not answer after it was started again.",
                name=name,
            )
        ) from exc


async def _answers(runner: Runner) -> None:
    """Wait until a machine that may just have been started carries out commands."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + BOOT_WAIT_S
    while True:
        try:
            await runner.run(["cat", "/etc/os-release"], timeout=20)
            return
        except Exception:
            if loop.time() > deadline:
                raise
        await asyncio.sleep(3)


def _workload(store: Store, params: dict[str, Any]) -> Workload:
    doc = store.get("workload", str(params.get("workload", "")))
    if doc is None:
        raise JobError(tr("Workload not found"))
    return Workload.model_validate(doc)


def _port_in_use(w: Workload, store: Store) -> bool:
    """Whether people reach the application at a port of its host, or it is published."""
    if any(str(p.exposure) in ("lan", "public") for s in w.services for p in s.ports):
        return True
    return _published(w, store)


def _published(w: Workload, store: Store) -> bool:
    ends = (endpoint_of(d) for d in store.list("publication"))
    return any(e.kind == "workload" and e.workload == w.id for e in ends)


def _live_names(store: Store, w: Workload) -> list[str]:
    """The names it is publicly reached under."""
    return sorted(
        str(p.get("hostname"))
        for p in store.list("publication")
        if p.get("state") == "live" and endpoint_of(p).workload == w.id
    )


def moved_text(message: str, store: Store, w: Workload) -> str:
    """What a move says when it is done. The time it names is the application's own pause;
    visitors wait until the entry leads to the new place, which is not measured."""
    if not _live_names(store, w):
        return message
    longer = tr(
        "That is how long the application stood still; public access was down longer, "
        "until the entry led to its new place."
    )
    return joined([message, longer], sep=" ")


def _tied_to_others(w: Workload, store: Store) -> bool:
    """Whether it has a direct path to another application, another one has one to it, or
    another one uses it as a service: none of that follows into a machine."""
    others = [
        x for x in store.list("workload") if x["id"] != w.id and str(x.get("state")) != "removed"
    ]
    return bool(w.connections) or any(
        # The entry's own way in does not count: it is made again wherever it runs.
        any(
            c.get("to_workload") == w.id and c.get("reason") != ENTRY_LINK
            for c in x.get("connections") or []
        )
        or any(u.get("provider") == w.id for u in x.get("wiring") or [])
        for x in others
    )


def _port_would_stop(w: Workload, runtime: str, store: Store) -> bool:
    """Whether a port in use would stop answering: the server of a virtual machine passes
    on TCP ports (`guest_reach.passed_on`). A publication has not been seen to work."""
    if not _port_in_use(w, store):
        return False
    # A published one only where its ports are kept to the entry on the whole way
    # (`entry.service.keep_while_moving`); that is shown for Proxmox machines.
    kind = backends.traits_of(runtime)
    if _published(w, store) and (not kind.own_machine or kind.behind_server):
        return True
    there = w.model_copy(update={"runtime": runtime})
    passed_on = {(s.name, p.container) for s, p in guest_reach.passed_on(there)}
    used = {
        (s.name, p.container)
        for s in w.services
        for p in s.ports
        if str(p.exposure) in ("lan", "public")
    }
    return not used <= passed_on or (_published(w, store) and not used)


def refusal(w: Workload, runtime: str, offered: dict[str, str], record: Any, store: Store) -> str:
    """Why this move cannot be made now, in words ("" when it can)."""
    if runtime not in backends.RUNTIMES:
        return tr("Unknown runtime {name}.", name=runtime)
    if held := comeback.held(store, w.id):
        return held
    if runtime_of(w) == runtime:
        return tr("It runs this way already.")
    if str(w.state) not in STATES:
        return tr("Only a running or a stopped application can be moved.")
    if not w.host_id:
        return tr("Choose a host first.")
    if record is not None and record.state == relocate.State.LEFT:
        return tr("First remove what is left of the last move.")
    if record is not None and record.state == relocate.State.HELD:
        return tr(
            "An old copy is still kept from the last move. Go back to it or clean it up first."
        )
    if w.guest:
        return tr("Moving an application out of its own VM is not offered yet.")
    if why := offered.get(runtime, ""):
        return why
    if why := callers.move_problem(store, w, runtime):
        return why
    if w.chosen_ports and not backends.traits_of(runtime).shares_host_ports:
        return tr(
            "{name} publishes a port you chose, which cannot be kept there yet. First put it "
            "back to its default on the application's page.",
            name=w.name,
        )
    # Where no port can be passed on to a virtual machine (#921, #926).
    if backends.traits_of(runtime).own_machine and _port_would_stop(w, runtime, store):
        return tr(
            "{name} cannot move into a virtual machine yet: it is reached at a port of its "
            "host, and that port would stop answering after the move.",
            name=w.name,
        )
    if backends.traits_of(runtime).own_machine and _tied_to_others(w, store):
        return tr(
            "{name} cannot move into a virtual machine: it and other applications reach each "
            "other directly, and that only works on the same host.",
            name=w.name,
        )
    return ""


async def _hold(
    rt: Runtime,
    job_id: str,
    w: Workload,
    after: dict[str, Any],
    *,
    back: bool = False,
    hold_days: int = 0,
) -> None:
    """Noted while the runtime changes: should another leader take the job over, nothing
    of it is started by hand (`comeback.held`)."""
    doc = w.model_dump(mode="json")
    mark = comeback.Mark(
        id=w.id, job=job_id, key=inflight.key(), host_id=str(w.host_id), before=doc,
        after=after, was_running=w.state != "stopped",
        runtime_change=True, back=back, hold_days=hold_days, since=relocate.now().isoformat(),
    )  # fmt: skip
    await comeback.put(rt.write, mark)


async def ports_can_be_kept(rt: Runtime, w: Workload) -> None:
    """Raise where a published application's ports could not be kept to the entry while it
    changes its runtime: then nothing is moved."""
    from opstend.entry import service as entry_service

    # Only a public port is kept to the entry: without one there is nothing to lose.
    public = any(str(p.exposure) == "public" for s in w.services for p in s.ports)
    if not public or not _published(w, rt.store):
        return
    entries = entry_service.entries(rt.store, dict(rt.adapters()))
    nodes = {str(n.get("host_id")): n for n in rt.store.list("node")}
    for e in entries:
        if str(e.state) != "running":
            raise JobError(
                tr("The public entry {name} is not running, so nothing is moved.", name=e.name)
            )
    for host_id in {str(w.host_id), *(str(e.host_id) for e in entries)}:
        name = name_of(rt.store, host_id)
        try:
            runner = rt.host_runner(host_id)
            if runner is None:
                raise ConnectionError
            await runner.run(["cat", "/etc/os-release"], timeout=20)
        except Exception as exc:
            raise JobError(tr("{host} does not answer, so nothing is moved.", host=name)) from exc
        if (nodes.get(host_id, {}).get("address_note") or {}).get("boot_rules"):
            raise JobError(
                tr(
                    "At its last start {host} could not load its rules before its containers, "
                    "so nothing is moved. Restart {host}; then it can be moved.",
                    host=name,
                )
            )


async def _point_entry(rt: Runtime, w: Workload) -> str:
    """The entry leads to where the application is stored now. What fails here is tried
    again in the background; until then the old way still answers. An entry that moved
    itself has no old way: what does not answer in its new place is returned, to be said."""
    from opstend.entry import service as entry_service

    try:
        if any(e.id == w.id for e in entry_service.entries(rt.store, dict(rt.adapters()))):
            silent = await entry_service.moved(rt.entry_ctx(), w.id)
            if silent:
                return tr(
                    "It moved, but these names do not answer yet: {names}. OpsTend keeps trying. "
                    "Reason: {reason}",
                    names=", ".join(silent),
                    reason=next(iter(silent.values())),
                )
        elif _published(w, rt.store):
            await entry_service.sync(rt.entry_ctx(), strict=False)
    except Exception as exc:
        log.warning("the entry does not lead to %s yet: %s", w.id, exc)
        if w.adapter == entry_service.ADAPTER:
            return tr(
                "It moved, but what it serves could not be brought up to date yet. OpsTend "
                "keeps trying. Reason: {reason}",
                reason=said(exc, 300),
            )
    return ""


async def _keep_ports(rt: Runtime, w: Workload) -> None:
    """Before anything starts in the other place: a published application's ports are kept
    to the entry there as well (`entry.service.keep_while_moving`)."""
    from opstend.entry import service as entry_service

    if _published(w, rt.store):
        await entry_service.keep_while_moving(rt.entry_ctx(), w.id)


async def over(write: comeback.Write, workload_id: str) -> None:
    """The change ended here, one way or the other: nothing is held any more. Not by a
    task another leader has taken over."""
    if not inflight.deposed():
        await comeback.release(write, workload_id)


async def out_of_reach_text(rt: Runtime, node_id: str, name: str) -> str:
    """Said by a move into a virtual machine: which voting nodes do not reach it."""
    from opstend.cluster import reach_probe

    if not (blind := await reach_probe.not_from(rt, node_id)):
        return ""
    return tr(
        "{nodes} cannot reach the new virtual machine. While one of them leads, OpsTend "
        "cannot manage {name}.",
        nodes=", ".join(blind),
        name=name,
    )


def _guest_hooks(rt: Runtime, target: relocate.Target, server_host: str) -> None:
    """A VM runtime: the guest is made first (it joins the fleet as a host without a vote),
    and from then on the new place is that host."""

    async def prepare() -> dict[str, Any]:
        # A port that would stop answering is said before anything is made.
        closed = await guest_reach.kept_closed(rt, target.workload, server_host)
        if closed.get("blocked"):
            host = name_of(rt.store, server_host)
            raise JobError(guest_reach.closed_text(target.workload, host, closed["blocked"]))
        try:
            made = await guests.make(rt, target.workload, server_host)
        except BaseException as exc:
            target.left = getattr(exc, "left_guest", {})
            raise
        target.workload.host_id = made["host"]
        target.workload.guest = made["guest"]
        target.side = side_of(rt, made["host"])[0]
        return dict(made["guest"])

    async def discard(purge: bool) -> None:
        if target.workload.guest:
            await guests.unmake(rt, target.workload, target.workload.guest, purge=purge)

    async def reach() -> Callable[[], Awaitable[None]]:
        try:
            await guest_reach.reach(rt, target.workload)
        except BaseException:
            await inflight.to_the_end(unreach())
            raise
        return unreach

    async def unreach() -> None:
        await guest_reach.unreach(rt, target.workload)

    target.prepare, target.discard = prepare, discard
    target.reach, target.unreach = reach, unreach


class Relocate:
    name = ACTION
    category = CATEGORY

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version("workload", str(params.get("workload", "")))]

    def _offered(self, w: Workload) -> dict[str, str]:
        doc = self.rt.store.get("host", w.host_id or "")
        return backends.offered(w, doc, self.rt.store, {"rt": self.rt}) if doc else {}

    def _days(self, params: dict[str, Any]) -> int:
        wanted = params.get("hold_days")
        return hold_days(self.rt.store) if wanted is None else int(wanted)

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        w = _workload(self.rt.store, params)
        runtime = str(params.get("runtime", ""))
        if why := refusal(
            w, runtime, self._offered(w), record_of(self.rt.store, w.id), self.rt.store
        ):
            raise JobError(why)
        await ports_can_be_kept(self.rt, w)
        shown = relocate.preview(
            w,
            runtime,
            from_runtime=runtime_of(w),
            target_host_name=name_of(self.rt.store, w.host_id or ""),
            data_bytes=None,
            stateless=relocate.is_stateless(w),
            hold_days=self._days(params),
        )
        said: dict[str, Any] = {
            "name": w.name,
            "old": shown["from"],
            "new": runtime,
            "down": (
                tr("It has no data to copy.")
                if shown["stateless"]
                else tr(
                    "It stops while its data is copied: a Proxmox container cannot be read while it runs."
                )
                if backends.lacks(shown["from"], backends.Can.READ_WHILE_RUNNING)
                else tr("Its data is copied while it runs; it stops only for the last changes.")
            ),
            "days": shown["old_copy"]["kept_days"],
        }
        more: list[str] = []
        if names := _live_names(self.rt.store, w):
            more.append(
                tr(
                    "Public access ({names}) is down while it moves. If something fails, it "
                    "runs in its old place again.",
                    names=", ".join(names),
                )
            )
        if backends.traits_of(runtime).own_machine:
            there = w.model_copy(update={"runtime": runtime})
            more += await guest_reach.notes(self.rt, there, str(w.host_id))
        in_use = _port_in_use(w, self.rt.store)
        dhcp = backends.takes(runtime, backends.Can.OWN_GATEWAY) and in_use
        if not said["days"]:
            gone = tr(
                "Move {name} from {old} to {new}. {down} The old copy is deleted as soon as "
                "{name} runs in the new place. After that there is no way back to it.",
                **{k: v for k, v in said.items() if k != "days"},
            )
            ports = in_use or not backends.traits_of(runtime).own_machine
            stays = tr("Its ports on the host stay as they are.") if ports else ""
            router = (
                tr(
                    "The virtual machine gets its address by DHCP: reserve it in your router, "
                    "otherwise {name} can no longer be reached after the address changes.",
                    name=w.name,
                )
                if dhcp
                else ""
            )
            return joined([gone, stays, router, *more], " ")
        if dhcp:
            moved = trn(
                "Move {name} from {old} to {new}. {down} The old copy stays stopped for "
                "{days} day and one click brings it back. Its ports on the host stay as "
                "they are. The virtual machine gets its address by DHCP: reserve it in your "
                "router, otherwise {name} can no longer be reached after the address changes.",
                "Move {name} from {old} to {new}. {down} The old copy stays stopped for "
                "{days} days and one click brings it back. Its ports on the host stay as "
                "they are. The virtual machine gets its address by DHCP: reserve it in your "
                "router, otherwise {name} can no longer be reached after the address changes.",
                by="days",
                **said,
            )
            return joined([moved, *more], " ")
        if backends.traits_of(runtime).own_machine and not in_use:
            moved = trn(
                "Move {name} from {old} to {new}. {down} The old copy stays stopped for "
                "{days} day and one click brings it back.",
                "Move {name} from {old} to {new}. {down} The old copy stays stopped for "
                "{days} days and one click brings it back.",
                by="days",
                **said,
            )
            return joined([moved, *more], " ")
        kept = trn(
            "Move {name} from {old} to {new}. {down} The old copy stays stopped for "
            "{days} day and one click brings it back. Its ports on the host stay as "
            "they are.",
            "Move {name} from {old} to {new}. {down} The old copy stays stopped for "
            "{days} days and one click brings it back. Its ports on the host stay as "
            "they are.",
            by="days",
            **said,
        )
        return joined([kept, *more], " ")

    def _target(self, w: Workload, runtime: str, side: Side) -> relocate.Target:
        moved = Workload.model_validate({**w.model_dump(mode="json"), "runtime": runtime})
        moved.runtime = "" if runtime == backends.DEFAULT_RUNTIME else runtime
        target = relocate.Target(
            backend=load(runtime, {"rt": self.rt}), side=side, workload=moved, runtime=runtime
        )
        if backends.traits_of(runtime).own_machine:
            _guest_hooks(self.rt, target, str(w.host_id))
        return target

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        rt = self.rt
        w = _workload(rt.store, params)
        runtime = str(params.get("runtime", ""))
        if why := refusal(w, runtime, self._offered(w), record_of(rt.store, w.id), rt.store):
            raise JobError(why)
        await ports_can_be_kept(rt, w)
        side, _host = side_of(rt, str(w.host_id))
        target = self._target(w, runtime, side)
        doc = w.model_dump(mode="json")

        async def say(text: str) -> None:
            ctx.log(text)

        notes: list[str] = []

        async def placed(host: str) -> None:
            if new := getattr(target, "workload", None):  # by now with its VM, if any
                await comeback.made(rt.write, rt.store, w.id, new.model_dump(mode="json"))
            await _keep_ports(rt, w)
            await secretstore.makes_ready(rt, ctx.job.id, w.id, host)
            if (new := getattr(target, "workload", None)) and new.guest:
                if blind := await out_of_reach_text(rt, str(new.guest.get("node")), new.name):
                    ctx.log(blind)
                    notes.append(blind)

        new = "" if runtime == backends.DEFAULT_RUNTIME else runtime
        days = self._days(params)
        await _hold(rt, ctx.job.id, w, {**doc, "runtime": new}, hold_days=days)
        await self._save({**doc, "state": "moving"})

        async def starting() -> None:
            await comeback.started(rt.write, rt.store, w.id)

        try:
            result = await relocate.relocate(
                w,
                side,
                target,
                rt.vault,
                rt.pull_volume,
                hold_days=days,
                say=say,
                placed=placed,
                starting=starting,
            )
        except asyncio.CancelledError:
            # The job was ended (or the service stops): it is not moving any more.
            ended = Workload.model_validate(doc)
            ended.message = tr("Ended before the move was finished.")
            try:
                if stays := await asyncio.shield(self._left(w, target, days)):
                    ended.message = joined([ended.message, *stays], " ")
                ended.remember_texts("message")
                await asyncio.shield(self._save(ended.model_dump(mode="json")))
                await asyncio.shield(over(rt.write, w.id))
            except Exception as exc:  # the job was ended: that is what goes on
                log.warning("the ended move of %s was not noted: %s", w.id, exc)
            raise
        except Exception as exc:
            failed = Workload.model_validate({**doc, "state": doc["state"]})
            failed.message = exc.args[0] if exc.args and isinstance(exc.args[0], str) else said(exc)
            stays = await self._left(w, target, days)
            failed.message = joined([failed.message, *stays], " ")
            failed.remember_texts("message")
            await self._save(failed.model_dump(mode="json"))
            await over(rt.write, w.id)
            if stays:
                raise JobError(failed.message) from exc
            raise
        result.message = moved_text(result.message, rt.store, w)
        target.workload.message = result.message
        target.workload.remember_texts("message")
        await self._save({**target.workload.model_dump(mode="json"), "state": doc["state"]})
        await rt.write(
            {"op": "put", "kind": relocate.KIND, "id": w.id, "data": result.model_dump(mode="json")}
        )
        await over(rt.write, w.id)
        if silent := await _point_entry(rt, target.workload):
            notes.append(silent)
        noted = {NOTE: joined(notes, " ")} if notes else {}
        return {"workload": w.id, "runtime": runtime, "state": result.state, **noted}

    async def _left(self, w: Workload, target: Any, days: int) -> list[str]:
        """The machine a failed move could not take away again gets its "Clean up"; what is
        said of it, nothing where there is none."""
        guest = getattr(target, "left", None)
        if not guest:
            return []
        host = name_of(self.rt.store, w.host_id or "")
        text = tr(
            "The virtual machine made for the move is still there on {host}. "
            "“Clean up” removes it.",
            host=host,
        )
        record = relocate.Relocation(
            workload=w.id,
            from_runtime=runtime_of(w),
            to_runtime=target.runtime,
            from_host=w.host_id or "",
            to_host=str(guest["host"]),
            state=relocate.State.LEFT,
            started_at=relocate.now().isoformat(),
            hold_days=days,
            before=w.model_dump(mode="json"),
            guest=guest,
            never_used=True,  # the application runs in its old place, with all its data
            message=text,
        )
        await self.rt.write(
            {"op": "put", "kind": relocate.KIND, "id": w.id, "data": record.model_dump(mode="json")}
        )
        return [text, *([target.left_why] if target.left_why else [])]

    async def _save(self, doc: dict[str, Any]) -> None:
        await self.rt.write({"op": "put", "kind": "workload", "id": doc["id"], "data": doc})

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        w = _workload(self.rt.store, params)
        return runtime_of(w) == str(params.get("runtime", ""))

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        # What failed went back by itself, inside `relocate`; a record that exists means
        # the old copy is kept and the way back is the person's.
        return None


class Back:
    """The way back during the hold time."""

    name = BACK
    category = CATEGORY

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(relocate.KIND, str(params.get("workload", "")))]

    def _record(self, params: dict[str, Any]) -> relocate.Relocation:
        record = record_of(self.rt.store, str(params.get("workload", "")))
        if record is None or record.state != relocate.State.HELD:
            raise JobError(tr("There is no old copy to go back to."))
        w = _workload(self.rt.store, params)
        if relocate.in_old_place(record, w):
            raise JobError(
                tr(
                    "{name} already runs in its old place, so there is no other copy to go "
                    "back to. Nothing was changed. Cleaning up removes this note and "
                    "deletes nothing.",
                    name=w.name,
                )
            )
        return record

    async def _old_copy_is_there(self, record: relocate.Relocation, w: Workload) -> None:
        before = Workload.model_validate(record.before)
        volumes = volume_owners(before)
        if not volumes:
            return
        side, _host = side_of(self.rt, record.from_host)
        backend = backends.backend_for(before, None, {"rt": self.rt})
        missing = [v for v in volumes if not await backend.volume_exists(side.runner, v)]
        if missing:
            raise JobError(
                tr(
                    "Nothing was changed: the old copy of {name} is not there any more "
                    "({volumes}). {name} stays where it runs now.",
                    name=w.name,
                    volumes=", ".join(sorted(missing)),
                )
            )

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        record = self._record(params)
        w = _workload(self.rt.store, params)
        text = tr(
            "Take {name} back to its old place ({old}). What was written meanwhile is "
            "copied back; the new place is taken away. Who may reach it, and whether it is "
            "stopped, stay as they are today.",
            name=w.name,
            old=record.from_runtime,
        )
        if w.guest and (cut := await not_reached_text(self.rt, w.guest, w.name)):
            text = joined([text, cut], sep=" ")
        if not (names := _live_names(self.rt.store, w)):
            return text
        down = tr(
            "Public access ({names}) is down while it goes back. If something fails, it "
            "stays in its new place.",
            names=", ".join(names),
        )
        return joined([text, down], sep=" ")

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        rt = self.rt
        record = self._record(params)
        if why := comeback.held(self.rt.store, record.workload):
            raise JobError(why)
        w = _workload(rt.store, params)
        await self._old_copy_is_there(record, w)
        side, _host = side_of(rt, record.from_host)
        if w.guest:  # it may be off: what was written there is read from it
            await guests.action(rt, "boot", {"workload": w.id})
            await _answers(side_of(rt, str(w.host_id))[0].runner)
        target = relocate.Target(
            backend=backends.backend_for(w, None, {"rt": rt}),
            side=side_of(rt, str(w.host_id))[0],  # a VM is its own host
            workload=w,
            runtime=runtime_of(w),
            unreach=None,
        )
        if w.guest:

            async def unreach() -> None:
                await guest_reach.unreach(rt, w)

            async def reach() -> None:  # only when the way back fails
                await guest_reach.reach(rt, w)

            target.unreach, target.reach = unreach, reach

            async def discard(purge: bool) -> None:
                await guests.unmake(rt, w, w.guest or {}, purge=purge)

            target.discard = discard

        async def say(text: str) -> None:
            ctx.log(text)

        async def note(before: Workload) -> None:
            await rt.write(
                {
                    "op": "put",
                    "kind": "workload",
                    "id": before.id,
                    "data": before.model_dump(mode="json"),
                }
            )
            await self._keep(record)

        async def remake(was: Workload, now: Workload) -> None:
            ops = rt.backend.backup_ops(ctx.job.id)  # type: ignore[attr-defined]
            backend, plan, at = await ops._prepared(now, missing=True, start=False, restart="no")
            await backend.remove(was, at.runner, purge=False)
            await backend.execute(plan, at.runner, rt.vault)

        # The old place starts its units and passes their settings on again.
        await secretstore.makes_ready(rt, ctx.job.id, w.id, record.from_host)
        await _hold(rt, ctx.job.id, w, record.before, back=True)
        try:
            await _keep_ports(rt, w)
            before = await relocate.go_back(
                record,
                w,
                side,
                target,
                rt.vault,
                rt.pull_volume,
                remake=remake,
                say=say,
                commit=note,
            )
        finally:
            with contextlib.suppress(Exception):  # what ended it goes on
                await over(rt.write, w.id)
        silent = await _point_entry(rt, before)
        if record.state == relocate.State.LEFT:
            before.message = record.message
            before.remember_texts("message")
            await note(before)
            note_text = joined([record.message, *filter(None, [silent])], " ")
            return {"workload": w.id, "runtime": runtime_of(before), NOTE: note_text}
        noted = {NOTE: silent} if silent else {}
        return {"workload": w.id, "runtime": runtime_of(before), **noted}

    async def _keep(self, record: relocate.Relocation) -> None:
        await self.rt.write(
            {
                "op": "put",
                "kind": relocate.KIND,
                "id": record.workload,
                "data": record.model_dump(mode="json"),
            }
        )

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return runtime_of(_workload(self.rt.store, params)) == str(result.get("runtime"))

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        return None


class Clean:
    """The old copy goes: its units and its data."""

    name = CLEAN
    category = CATEGORY

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(relocate.KIND, str(params.get("workload", "")))]

    def _record(self, params: dict[str, Any]) -> relocate.Relocation:
        record = record_of(self.rt.store, str(params.get("workload", "")))
        if record is None or record.state not in (relocate.State.HELD, relocate.State.LEFT):
            raise JobError(tr("There is no old copy to clean up."))
        if record.state == relocate.State.HELD:
            # Never the copy that runs: a way back cut off between its two notes.
            w = _workload(self.rt.store, params)
            if relocate.in_old_place(record, w):
                raise JobError(tr("There is no old copy to clean up."))
        return record

    def _only_a_note(self, params: dict[str, Any]) -> relocate.Relocation | None:
        """The kept "old copy" is the application that runs: nothing may be deleted, and
        the note has to go, or the application could never be moved again."""
        record = record_of(self.rt.store, str(params.get("workload", "")))
        if record is None:
            return None
        return record if relocate.in_old_place(record, _workload(self.rt.store, params)) else None

    async def _data_is_there(self, w: Workload) -> None:
        """The old copy, by hand or when its time is over, goes only once the new place
        is seen to hold the data: else it may be the only one."""
        volumes = volume_owners(w)
        if not volumes:
            return
        try:
            side, _host = side_of(self.rt, str(w.host_id))
            await side.runner.run(["cat", "/etc/os-release"], timeout=20)
            backend = backends.backend_for(w, None, {"rt": self.rt})
            missing = [v for v in volumes if not await backend.volume_exists(side.runner, v)]
        except Exception as exc:
            text = tr(
                "Nothing was deleted: it could not be checked whether {name} has its data "
                "in its new place: {why}",
                name=w.name,
                why=said(exc, 200),
            )
            if w.guest:
                hint = tr(
                    "If the virtual machine or system container of {name} is switched off, "
                    "start it first and then clean up.",
                    name=w.name,
                )
                text = joined([text, hint], " ")
            raise JobError(text) from exc
        if missing:
            raise JobError(
                tr(
                    "Nothing was deleted: the new place of {name} does not hold its data "
                    "({volumes}). The old copy may be the only one.",
                    name=w.name,
                    volumes=", ".join(sorted(missing)),
                )
            )

    async def _keep(self, record: relocate.Relocation) -> None:
        data = record.model_dump(mode="json")
        key = {"op": "put", "kind": relocate.KIND, "id": record.workload}
        await self.rt.write({**key, "data": data})

    async def _remove_left(self, record: relocate.Relocation) -> None:
        """The new place a way back could not take away: its machine, or its units."""
        rt = self.rt
        w = _workload(rt.store, {"workload": record.workload})
        gone = Workload.model_validate(
            {**record.before, "runtime": record.to_runtime, "host_id": record.to_host}
        )
        if record.guest:
            guest = dict(record.guest)
            node = rt.store.get("node", str(guest.get("node") or "")) or {}
            if record.never_used and (node.get("labels") or {}).get("role") != "guest-vm":
                guest["node"] = ""  # it never joined; a computer of that name is another one
            await guests.unmake(rt, gone, guest, purge=True)
        else:
            side, _host = side_of(rt, record.to_host)
            here = w if record.to_host == record.from_host else None
            await relocate.clean_up_old(gone, backends.backend_for(gone), side, here)
        old_side = side_of(rt, record.from_host)[0]
        if record.to_host == record.from_host:
            await relocate.ports_stay(w, old_side, rt.vault)
        else:
            await relocate.keep_reach(w, old_side)

    async def _say_no_more(self, record: relocate.Relocation) -> None:
        """What the application says of the copy that is gone now. Anything said since of
        something else stays."""
        w = _workload(self.rt.store, {"workload": record.workload})
        if record.message and record.message in w.message:
            w.message = ""
            w.remember_texts("message")
            await self._save_guest(w)

    async def _save_guest(self, w: Workload) -> None:
        data = w.model_dump(mode="json")
        await self.rt.write({"op": "put", "kind": "workload", "id": w.id, "data": data})

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        if self._only_a_note(params):
            return tr(
                "Remove the note about an old copy of {name}. Nothing is deleted.",
                name=_workload(self.rt.store, params).name,
            )
        record = self._record(params)
        w = _workload(self.rt.store, params)
        if record.state == relocate.State.LEFT:
            said = tr("Remove what is left of the last move of {name}.", name=w.name)
            if not volume_owners(w) or record.never_used:
                return said
            # After a cut-off change of the runtime this may be data that is nowhere else.
            lost = tr(
                "What {name} wrote in the new place on {host} is deleted with it and cannot "
                "be brought back.",
                name=w.name,
                host=name_of(self.rt.store, record.to_host),
            )
            return joined([said, lost], " ")
        return tr(
            "Delete the old copy of {name} ({old}) with its data. After this there is no way back.",
            name=w.name,
            old=record.from_runtime,
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        rt = self.rt
        record = self._only_a_note(params) or self._record(params)
        if why := comeback.held(self.rt.store, record.workload):
            raise JobError(why)
        if self._only_a_note(params):
            record.state = relocate.State.DONE
            await self._keep(record)
            return {"workload": record.workload}
        if record.state == relocate.State.LEFT:
            await self._remove_left(record)
            await self._say_no_more(record)
            record.state = relocate.State.BACK
            record.message = ""
            await rt.write(
                {
                    "op": "put",
                    "kind": relocate.KIND,
                    "id": record.workload,
                    "data": record.model_dump(mode="json"),
                }
            )
            return {"workload": record.workload}
        await self._data_is_there(_workload(rt.store, {"workload": record.workload}))
        before = Workload.model_validate(record.before)
        side, _host = side_of(rt, record.from_host)
        now = _workload(rt.store, {"workload": record.workload})
        await relocate.clean_up_old(before, backends.backend_for(before), side, now)

        await self._say_no_more(record)
        record.state = relocate.State.DONE
        await rt.write(
            {
                "op": "put",
                "kind": relocate.KIND,
                "id": record.workload,
                "data": record.model_dump(mode="json"),
            }
        )

        async def reach() -> None:
            await guest_reach.reach(rt, now)
            await self._save_guest(now)

        passed = bool((now.guest or {}).get("forwarded"))
        try:
            await relocate.ports_stay(now, side, rt.vault, reach if passed else None)
        except Exception as exc:
            raise JobError(relocate.shut_since(now, exc)) from exc
        return {"workload": record.workload}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        record = record_of(self.rt.store, str(params.get("workload", "")))
        return record is not None and record.state in (relocate.State.DONE, relocate.State.BACK)

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        return None


def register(rt: Runtime) -> None:
    rt.registry.register(Relocate(rt))
    rt.registry.register(Back(rt))
    rt.registry.register(Clean(rt))
    rt.registry.register(runtime_resume.Resume(rt))
