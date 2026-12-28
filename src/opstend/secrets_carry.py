"""Access data younger than the backup OpsTend's OpenBao is restored to (#932): the
restore would lose it while OpsTend keeps pointing at it. It is read from the running
OpenBao before the restore, held in memory only - never in a job, a log or the cluster's
data - and written back afterwards where the restored OpenBao differs."""

from __future__ import annotations

import asyncio
import copy
import json
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from opstend.core.jobs import NOTE, TERMINAL
from opstend.core.store import Store
from opstend.i18n import joined, tr, trn

if TYPE_CHECKING:
    from opstend.runtime import Runtime
    from opstend.workloads.backups import Backup

# The clock of OpenBao's host may differ a little: candidates are only proposed by time,
# what is written is decided by comparing the values after the restore.
SLACK = timedelta(seconds=30)
# How many entries the question and the messages name; the job keeps all of them.
MOST = 12
Mode = Literal["all", "new", "none"]
# While this is recorded, the entries of its names are not yet as they were.
CARRY = "openbao_carry"
# How long the restored OpenBao may take to be open again: a person may have to type
# their key shares.
UNSEAL_WAIT = 30 * 60
# How long writing back is tried again: right after unsealing OpenBao may not serve yet.
WRITE_PATIENCE = 60
_sleep = asyncio.sleep
_clock = time.monotonic


class Held(dict[str, dict[str, str]]):
    """Path -> fields. Never shows a value when printed or logged."""

    def __repr__(self) -> str:
        return f"Held({sorted(self)})"


def _entries(bao: Any) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """Path -> (metadata, its present version), from the metadata alone: no value is read."""
    found = {}
    for path in bao.tree(""):
        try:
            meta = bao.metadata(path)
        except KeyError:
            continue
        current = (meta.get("versions") or {}).get(str(meta.get("current_version")), {})
        found[path] = (meta, current)
    return found


def _readable(bao: Any) -> set[str]:
    return {
        path
        for path, (_, current) in _entries(bao).items()
        if not current.get("destroyed") and not current.get("deletion_time")
    }


def younger(bao: Any, since: datetime) -> dict[str, str]:
    """Path -> "new", "changed" or "deleted" since `since`."""
    after = since - SLACK
    found = {}
    for path, (meta, current) in _entries(bao).items():
        deleted = str(current.get("deletion_time") or "")
        if deleted:
            if datetime.fromisoformat(deleted) > after:
                found[path] = "deleted"
        elif not current.get("destroyed") and (
            datetime.fromisoformat(str(meta.get("updated_time"))) > after
        ):
            created = datetime.fromisoformat(str(meta.get("created_time")))
            found[path] = "changed" if created < since else "new"
    return found


def collect(bao: Any, since: datetime) -> Held:
    """The values to carry. An entry deleted meanwhile is left out; any other failure to
    read is raised, so that nothing is restored without them."""
    held = Held()
    for path, how in younger(bao, since).items():
        if how == "deleted":
            continue
        try:
            held[path] = bao.fields(path)[0]
        except KeyError:
            continue
    return held


def _version(bao: Any, path: str) -> int:
    try:
        return int(bao.metadata(path).get("current_version") or 0)
    except KeyError:
        return 0


def _updated(bao: Any, path: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(bao.metadata(path).get("updated_time")))
    except (KeyError, ValueError):
        return None


def write_back(bao: Any, held: Held, mode: Mode, began: datetime, written: set[str]) -> list[str]:
    """After the restore: write what the restored OpenBao lacks ("new") or also holds
    differently ("all"), and note it in `written` (this can be run again). What was
    stored since `began` is newer than what is held and is left. Returns the entries
    that now have the backup's value instead of the one held."""
    older = []
    for path, wanted in sorted(held.items()):
        try:
            there, version = bao.fields(path)
        except KeyError:  # none, or its newest version is deleted
            there, version = None, _version(bao, path)
        if there == wanted:
            continue
        stored = _updated(bao, path)
        if there is not None and stored is not None and stored > began:
            continue
        if mode == "new" and there is not None:
            older.append(path)
            continue
        bao.write_fields(path, wanted, cas=version)
        if bao.fields(path)[0] != wanted:
            raise RuntimeError(path)
        written.add(path)
    return older


def before_note(store: Store, safety: str) -> str:
    """Where the state before the restore is."""
    taken = store.get("backup", safety) or {}
    return tr(
        "What was there before this restore is a backup of its own, of {when:%Y-%m-%d %H:%M}.",
        when=datetime.fromisoformat(str(taken.get("created_at"))),
    )


def _noted(result: dict[str, Any], notes: list[str]) -> dict[str, Any]:
    if result.get(NOTE):
        notes = [result[NOTE], *notes]
    return {**result, NOTE: joined(notes, " ")} if notes else result


def pending(store: Store) -> dict[str, Any] | None:
    """The restore whose younger entries are not written back yet, while its job runs."""
    kept = json.loads(store.meta(CARRY) or "null")
    if not kept:
        return None
    job = store.get("job", str(kept.get("job")))
    return None if job is None or job.get("state") in TERMINAL else kept


def listed(store: Store, paths: list[str], most: int | None = MOST) -> str:
    """The names of entries for people: grouped by where they are, with the application
    that needs them where OpsTend knows one. Names only, never a value."""
    owned = {d.get("path"): str(d.get("owner", "")) for d in store.list("secret") if d.get("path")}
    apps = {d["id"]: str(d.get("name") or d["id"]) for d in store.list("workload")}
    shown = sorted(paths)[:most]
    groups: dict[str, list[str]] = {}
    for path in shown:
        where, _, name = path.rpartition("/")
        app = apps.get(owned.get(path, "").rsplit("/", 1)[-1])
        head = f"{where}/ ({app})" if app else f"{where}/"
        groups.setdefault(head, []).append(name)
    said: Any = "; ".join(f"{head} {', '.join(names)}" for head, names in groups.items())
    if len(paths) > len(shown):
        more = len(paths) - len(shown)
        said = joined(
            [said, trn("and {count} more entry", "and {count} more entries", count=more)], " "
        )
    return said


def being_restored() -> str:
    return tr("OpenBao is being restored right now. Try again when that job has ended.")


def missing(names: str, when: datetime | None) -> str:
    """What to do about entries that could not be written back."""
    return tr(
        "These entries of OpenBao are younger than the backup and were not written back: {names}. The backup taken before this restore, of {when:%Y-%m-%d %H:%M}, holds them: restore that one to get them.",
        names=names,
        when=when,
    )


def cut_off(names: str, when: datetime | None) -> str:
    """What to look at after a restore that was cut off: it is not known how far it came."""
    return tr(
        "The restore of OpenBao was cut off. These entries may be missing or old there: {names}. The backup taken before the restore, of {when:%Y-%m-%d %H:%M}, holds them: if they are, restore that one.",
        names=names,
        when=when,
    )


def question(params: dict[str, Any], restore: str, store: Store) -> str:
    """What a person approves: `restore`, and for OpsTend's OpenBao what `look` found."""
    if "accesses" not in params:
        return restore
    said = [tr("{sentence}.", sentence=restore)]
    entries, mode = params.get("entries"), params.get("newer", "all")
    if params.get("other_keys"):
        said.append(
            tr(
                "This backup is from an earlier setup of OpenBao: today's unseal keys do not open it, and OpsTend's own login does not work there. To come back, restore the backup taken before this restore."
            )
        )
    if entries is None:
        said.append(
            tr(
                "OpsTend cannot reach OpenBao to compare: whatever was stored after the backup is lost, and OpsTend cannot name it."
            )
        )
        entries = {}
    elif not entries.get("new") and not entries.get("changed"):
        said.append(tr("Nothing new or changed was stored since the backup."))
    new, changed = entries.get("new") or [], entries.get("changed") or []
    if new:
        names = listed(store, new)
        said.append(
            tr("New since the backup, and lost: {names}.", names=names)
            if mode == "none"
            else tr("New since the backup, and written back: {names}.", names=names)
        )
    if changed:
        names = listed(store, changed)
        said.append(
            tr("Changed since the backup, and written back as they are now: {names}.", names=names)
            if mode == "all"
            else tr(
                "Changed since the backup, and set to the backup's value: {names}.", names=names
            )
        )
    if (new or changed) and mode != "none":
        said.append(
            tr(
                "Only what differs after the restore is written; an entry stored just before the backup may be named too."
            )
        )
    if entries.get("deleted"):
        said.append(
            tr(
                "Deleted since the backup, and there again afterwards: {names}.",
                names=listed(store, entries["deleted"]),
            )
        )
    if entries.get("deleted"):
        said.append(tr("Whatever else was deleted since the backup comes back too."))
    elif params.get("entries") is not None:
        said.append(tr("Whatever was deleted since the backup comes back."))
    if params.get("manual"):
        said.append(
            tr(
                "Unsealing the restored OpenBao needs the key shares that were valid at the time of the backup."
            )
        )
    said.append(
        tr(
            "Only the entries OpsTend manages are compared and written back; whatever else is in OpenBao is as it was at the backup."
        )
    )
    said.append(
        tr(
            "While this runs, OpsTend stores nothing in OpenBao; what another program stores there then may be lost."
        )
    )
    if params["accesses"]:
        said.append(
            tr(
                "The login of these programs was made or renewed after the backup and stops working: {names}. Give them a new one afterwards.",
                names=", ".join(params["accesses"]),
            )
        )
    if params.get("manual") and (new or changed) and mode != "none":
        said.append(
            tr(
                "Somebody with the key shares has to unseal OpenBao within half an hour; otherwise nothing is written back, and the backup taken before this restore holds these entries."
            )
        )
    elif params.get("manual"):
        said.append(tr("Somebody with the key shares has to unseal OpenBao afterwards."))
    return joined(said, " ")


def accesses_since(store: Store, since: datetime) -> list[str]:
    """Accesses of programs outside OpsTend made or renewed since `since`: their login
    does not survive the restore, and OpsTend does not keep it."""
    after = since.timestamp()  # both are OpsTend's own clock
    return sorted(
        str(d.get("name"))
        for d in store.list("app_access")
        if float(d.get("renewed_at") or 0) > after
    )


def openbao_app(rt: Runtime) -> str:
    """The application that is OpsTend's own OpenBao, "" when it runs none."""
    from opstend import secretstore

    kept = secretstore.load(rt)
    return kept.workload if kept.provider == "managed" else ""


async def look(rt: Runtime, record: Backup) -> dict[str, Any]:
    """What restoring `record` would lose, for the question a person approves: names only.
    {} when it is not a backup of OpsTend's OpenBao."""
    from opstend import secretstore

    if record.workload_id != openbao_app(rt):
        return {}
    since = record.created_at
    found: dict[str, Any] = {"accesses": accesses_since(rt.store, since)}
    workload = rt.store.get("workload", record.workload_id) or {}
    if workload.get("created_at") and datetime.fromisoformat(str(workload["created_at"])) > since:
        found["other_keys"] = True
    found["manual"] = secretstore.load(rt).unseal == "manual"
    bao = secretstore.client(rt)
    if bao is None:
        if rt.demo:  # the demo has no OpenBao to ask: nothing is younger there
            found["entries"] = {}
        return found
    try:
        how = await asyncio.to_thread(younger, bao, since)
        found["entries"] = {
            kind: sorted(p for p, k in how.items() if k == kind)
            for kind in ("new", "changed", "deleted")
        }
    except Exception:  # unreachable or sealed: said in the question
        found["entries"] = None
    return found


async def restore(
    rt: Runtime,
    job_id: str,
    record: Backup,
    mode: Mode,
    do: Callable[..., Awaitable[dict[str, Any]]],
    gone: Callable[[], Awaitable[bool]] | None = None,
) -> dict[str, Any]:
    """`do` restores `record`; around it, the younger entries of OpsTend's OpenBao are
    carried over. `gone` says whether its data is not on its host any more: then there is
    nothing to read from it first."""
    from opstend import openbao, secretstore

    if record.workload_id != openbao_app(rt):
        return await do()
    kept: dict[str, Any] = {
        "job": job_id,
        "workload": record.workload_id,
        "paths": [],
        "replacing": False,
    }

    async def keep() -> None:
        await rt.write({"op": "meta", "key": CARRY, "value": json.dumps(kept)})

    async def replacing() -> None:
        kept["replacing"] = True
        await keep()

    # First, so that nothing is stored between the reading and the restore. Cleared not
    # in a `finally`: a job cut off (OpsTend stops, somebody ends it) keeps the record,
    # from which its names are said afterwards.
    began = datetime.now(UTC)
    await keep()
    cleared = {"op": "meta", "key": CARRY, "value": "null"}
    safety, names, written = "", [], set[str]()
    older: list[str] = []
    back: list[str] = []
    try:
        held, there = Held(), None
        bao = secretstore.client(rt)
        if mode != "none" and bao is not None:
            try:
                held = await asyncio.to_thread(collect, bao, record.created_at)
                there = await asyncio.to_thread(_readable, bao)
            except openbao.Unavailable:
                if gone is None or not await gone():
                    raise
        names = kept["paths"] = sorted(held)
        await keep()
        result = await do(replacing=replacing)
        safety = str(result.get("safety_backup") or "")
        if held:
            if secretstore.load(rt).unseal == "manual":
                await rt.engine.progress(
                    job_id,
                    tr(
                        "Waiting for somebody to unseal OpenBao with the key shares; what is younger than the backup is written back then."
                    ),
                )
            older, back = await _written_back(rt, held, mode, began, there or set(), written)
    except Exception as exc:
        await rt.write(cleared)
        if not (safety and names):  # nothing was to carry, or the restore was undone
            raise
        taken = rt.store.get("backup", safety) or {}
        when = datetime.fromisoformat(str(taken.get("created_at")))
        raise RuntimeError(missing(listed(rt.store, names), when)) from exc
    await rt.write(cleared)
    if mode == "none":
        return _noted(result, [before_note(rt.store, safety)] if safety else [])
    notes = []
    if written:
        notes.append(
            tr(
                "Entries younger than the backup were written back: {names}.",
                names=listed(rt.store, sorted(written)),
            )
        )
    if back:
        notes.append(
            tr(
                "Entries deleted since the backup are there again: {names}.",
                names=listed(rt.store, back),
            )
        )
    if older:
        notes.append(
            tr(
                "These entries have the value of the backup: {names}.",
                names=listed(rt.store, older),
            )
        )
        notes.append(before_note(rt.store, safety))
    return _noted(result, notes)


async def _written_back(
    rt: Runtime,
    held: Held,
    mode: Mode,
    began: datetime,
    there: set[str],
    written: set[str],
) -> tuple[list[str], list[str]]:
    """`write_back` on the restored OpenBao, tried again for a while when it fails to
    answer. Returns the entries with the backup's value and those that are back."""
    from opstend import openbao

    until = None
    while True:
        bao = copy.copy(await _open_again(rt))
        bao.guard = None  # this is the writing everything else waits for
        try:
            older = await asyncio.to_thread(write_back, bao, held, mode, began, written)
            back = await asyncio.to_thread(_readable, bao) - there - set(held)
            return older, sorted(back)
        except openbao.Unavailable:
            until = _clock() + WRITE_PATIENCE if until is None else until
            if _clock() >= until:
                raise
        await _sleep(3)


async def _open_again(rt: Runtime) -> Any:
    """The restored OpenBao, once it is unsealed."""
    from opstend import openbao, secretstore

    until = _clock() + UNSEAL_WAIT
    while True:
        bao = secretstore.client(rt)
        if bao is None:  # the slot was changed meanwhile
            raise openbao.Unavailable(tr("OpenBao is sealed"))
        try:
            status = await asyncio.to_thread(bao.status)
            if status.sealed and secretstore.load(rt).unseal == "auto":
                await asyncio.to_thread(secretstore.watch_sync_with, rt, bao)
            elif not status.sealed:
                return bao
        except openbao.Unavailable:
            if _clock() >= until:
                raise
        if _clock() >= until:
            raise openbao.Unavailable(tr("OpenBao is sealed"))
        await _sleep(5)
