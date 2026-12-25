"""What OpsTend holds of the password manager.

Values are in the memory of the leading node only; the replicated state keeps which entry
stands for which service in which collection, so that a change is known after a restart.
Runs go one after another (one data directory, one sign-in), and after a refused sign-in
OpsTend pauses before the next: Vaultwarden blocks after a few in a row.
"""

from __future__ import annotations

import asyncio
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from opstend.subscriptions import services
from opstend.subscriptions.vault import client, matching, setup
from opstend.subscriptions.vault.errors import VaultUnavailable

if TYPE_CHECKING:
    from opstend.runtime import Runtime

KIND = "vault_entry"  # store: which entry stands for a service; never a value
HOUSEHOLD = "Household"
PERSON = "person:"
USER = 2  # the only role that sees no more than what was shared with it
CONFIRMED = 2
PAUSE = 300.0
LONGEST_PAUSE = 3600.0
RETRY = 60.0  # how long lookups wait after a read that brought nothing
REFUSED = ("sign_in_failed", "wrong_password", "rate_limited")
_clock: Callable[[], float] = time.monotonic


@dataclass(frozen=True)
class Snapshot:
    """One good read, of the set organisation alone. `complete`: the collection of the
    household is among what OpsTend's account sees. Without it the account most likely
    lost its access, so an entry that is not there says nothing: no lookup is answered
    from such a read and no change is noted (`accept`); it only shows what is seen.
    `lost`: what was read before from a collection that is now gone or there twice; its
    record stays and no lookup is answered for it (`confirm_lost`)."""

    collections: dict[str, str]  # name -> id, only names that are there once
    duplicates: tuple[str, ...]
    entries: dict[tuple[str, str], list[client.Item]] = field(repr=False)
    complete: bool = True
    lost: frozenset[tuple[str, str]] = frozenset()  # (collection, service)


@dataclass(frozen=True)
class VaultStatus:
    """No values. `state`: setup (not connected, or the organisation still
    lacks something: see `needs_you`), pending (connected, nothing read since
    the start), ok, sign_in_failed, wrong_role, unreachable, or unsupported (where the
    password manager runs, OpsTend cannot run its client)."""

    connected: bool
    state: str = "pending"
    organisation: str = ""
    collections: list[str] = field(default_factory=list)
    last_sync: str | None = None
    needs_you: list[dict[str, str | None]] = field(default_factory=list)


@dataclass(frozen=True)
class SyncResult:
    status: VaultStatus
    changed: set[tuple[str, str]] = field(default_factory=set)  # (holder, service)


@dataclass
class _Held:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    snapshot: Snapshot | None = None
    state: str = "pending"
    last_sync: str | None = None
    not_before: float = 0.0
    lookup_not_before: float = 0.0
    pause: float = 0.0
    needs: list[dict[str, str | None]] = field(default_factory=list)


_states: weakref.WeakKeyDictionary[Any, _Held] = weakref.WeakKeyDictionary()


def _state(rt: Runtime) -> _Held:
    return _states.setdefault(rt, _Held())


def collection_of(holder: str) -> str:
    """The collection of a holder, "household" or "person:<name>" as the lookup and the
    bindings name them. A bare name is not taken: a person may be called "household"."""
    if holder == "household":
        return HOUSEHOLD
    name = holder.removeprefix(PERSON)
    if not holder.startswith(PERSON) or not name:
        raise ValueError("not a holder of subscriptions")
    return name


def holder_of(collection: str) -> str:
    return "household" if collection == HOUSEHOLD else f"{PERSON}{collection}"


def held(rt: Runtime) -> Snapshot | None:
    return _state(rt).snapshot


def forget(rt: Runtime) -> None:
    """Drop what was read: after a disconnect, or as after a restart."""
    _states.pop(rt, None)


def status(rt: Runtime) -> VaultStatus:
    found = setup.connection(rt)
    if found is None:
        return VaultStatus(connected=False, state="setup")
    state = _state(rt)
    return VaultStatus(
        connected=True,
        state=state.state,
        organisation=found.organisation,
        collections=sorted(state.snapshot.collections) if state.snapshot else [],
        last_sync=state.last_sync,
        needs_you=list(state.needs),
    )


async def sync(rt: Runtime) -> SyncResult:
    """Read now. A read that fails changes nothing that was read before, except that
    what may not be trusted any more is dropped."""
    async with _state(rt).lock:
        changed = await _read(rt)
    return SyncResult(status(rt), changed)


async def current(rt: Runtime) -> Snapshot:
    """What was read, reading once when nothing was. Raises `VaultUnavailable` with the
    state, also while the organisation lacks something (`Snapshot.complete`)."""
    state = _state(rt)
    if state.snapshot is None:
        async with state.lock:
            # Another caller may have read, or failed to, while this one waited.
            if state.snapshot is None and _clock() >= state.lookup_not_before:
                await _read(rt)
    if state.snapshot is None:
        raise VaultUnavailable(state.state)
    if not state.snapshot.complete:
        raise VaultUnavailable("setup")
    return state.snapshot


async def _read(rt: Runtime) -> set[tuple[str, str]]:
    state = _state(rt)
    state.lookup_not_before = _clock() + RETRY
    connection = setup.connection(rt)
    if connection is None or _clock() < state.not_before:
        return set()
    workload = client.provider(rt)
    creds = await setup.credentials(rt) if workload else None
    if workload is None or creds is None:
        state.state = "unreachable"
        return set()
    try:
        contents = await client.read(rt, workload, connection.organisation_id, creds)
    except client.RunFailed as failed:
        if failed.code in REFUSED:
            state.pause = min(state.pause * 2 or PAUSE, LONGEST_PAUSE)
            state.not_before = _clock() + state.pause
        if failed.code in ("sign_in_failed", "wrong_password"):
            state.state, state.snapshot = "sign_in_failed", None
        elif failed.code == client.UNSUPPORTED:  # moved there: nothing old stands in
            state.state, state.snapshot = client.UNSUPPORTED, None
        else:
            state.state = "unreachable"
        return set()
    state.pause = state.not_before = 0.0
    return await accept(rt, connection.organisation_id, contents)


def trouble(
    wanted: str, contents: client.Contents
) -> tuple[str | None, client.Organisation | None]:
    """Why what was read may not be used, and the organisation set. `wanted` is its id,
    or at connecting its name; of several of that name a confirmed one counts, and two
    confirmed ones are not guessed between."""
    found = [o for o in contents.organisations if o.id == wanted]
    if not found:
        named = [o for o in contents.organisations if o.name == wanted]
        found = [o for o in named if o.status == CONFIRMED] or named
    if len(found) != 1:
        return "no_organisation", None
    if found[0].status != CONFIRMED:
        return "not_confirmed", found[0]
    if found[0].role != USER:
        return "wrong_role", found[0]
    return None, found[0]


async def accept(rt: Runtime, wanted: str, contents: client.Contents) -> set[tuple[str, str]]:
    """Take over one read: keep only the set organisation's part, note what changed.
    While something is missing (state `setup`) nothing is noted: an entry OpsTend cannot
    see is not one that changed, and once it is seen again it is compared with what was
    noted before."""
    state = _state(rt)
    why, found = trouble(wanted, contents)
    if why is not None or found is None:
        state.state = "wrong_role" if why == "wrong_role" else "setup"
        state.snapshot = None
        state.needs = [{"kind": why, "collection": None, "service": None}]
        return set()
    ours = [c for c in contents.collections if c.organisation == found.id]
    names = [c.name for c in ours]
    duplicates = tuple(sorted({n for n in names if names.count(n) > 1}))
    collections = {c.name: c.id for c in ours if c.name not in duplicates}
    known = services.known(rt.store)
    entries: dict[tuple[str, str], list[client.Item]] = {}
    needs: list[dict[str, str | None]] = [
        {"kind": "duplicate_collection", "collection": n, "service": None} for n in duplicates
    ]
    for name, cid in sorted(collections.items()):
        items = [i for i in contents.items if i.organisation == found.id and cid in i.collections]
        for service, those in sorted(matching.candidates(items, known.values()).items()):
            if service not in known:
                continue
            entries[name, service] = those
            if len(those) > 1:
                needs.append({"kind": "ambiguous", "collection": name, "service": service})
    if HOUSEHOLD not in names:
        needs.append({"kind": "no_household", "collection": HOUSEHOLD, "service": None})
    # Two of that name are read as little as none.
    complete = HOUSEHOLD in collections
    lost = frozenset(
        (str(d["collection"]), str(d["service"]))
        for d in rt.store.list(KIND)
        if complete and d["collection"] not in collections
    )
    needs += [
        {"kind": "lost_collection", "collection": n, "service": None}
        for n in sorted({name for name, _ in lost})
    ]
    state.snapshot = Snapshot(collections, duplicates, entries, complete, lost)
    state.state = "ok" if complete else "setup"
    state.needs = needs
    state.last_sync = datetime.now(UTC).isoformat()
    return await _note(rt, entries, collections) if complete else set()


async def confirm_lost(rt: Runtime, collection: str) -> set[tuple[str, str]]:
    """A person says the lost `collection` is really gone: its records are dropped, and
    what they stood for counts as removed. Answers those (holder, service). LookupError
    when the last read does not name it as lost."""
    state = _state(rt)
    async with state.lock:
        found = state.snapshot
        lost = {pair for pair in found.lost if pair[0] == collection} if found else set()
        if found is None or not lost:
            raise LookupError(collection)
        for name, service in sorted(lost):
            await rt.write({"op": "delete", "kind": KIND, "id": f"{name}/{service}"})
        state.snapshot = replace(found, lost=found.lost - lost)
        state.needs = [
            n for n in state.needs
            if (n["kind"], n["collection"]) != ("lost_collection", collection)
        ]  # fmt: skip
    return {(holder_of(name), service) for name, service in lost}


async def _note(
    rt: Runtime,
    entries: dict[tuple[str, str], list[client.Item]],
    seen: dict[str, str],
) -> set[tuple[str, str]]:
    """Keep which entry stands for what and say what differs from the last time. Records
    of a collection that is not in `seen` stay: nothing is known of it."""
    now: dict[str, dict[str, Any]] = {
        f"{collection}/{service}": {
            "id": f"{collection}/{service}",
            "collection": collection,
            "service": service,
            "items": sorted([i.id, i.revision] for i in those),
        }
        for (collection, service), those in entries.items()
    }
    before = {d["id"]: d for d in rt.store.list(KIND) if d["collection"] in seen}
    changed = set()
    for key in now.keys() | before.keys():
        if now.get(key) == before.get(key):
            continue
        doc = now.get(key) or before[key]
        changed.add((holder_of(str(doc["collection"])), str(doc["service"])))
        if key in now:
            await rt.write({"op": "put", "kind": KIND, "id": key, "data": now[key]})
        else:
            await rt.write({"op": "delete", "kind": KIND, "id": key})
    return changed
