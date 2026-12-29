"""The data of a removed application stays findable (#955).

A removal that keeps the data leaves the application's record as `removed`. Installing
under the same name writes over it before anybody has approved anything, so the record as
it was is noted here first, and comes back when that installation is rejected or discarded.
A kind of its own, so that a node of an earlier version leaves it alone. It holds no secret
values: the secrets stay sealed where they are.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from opstend.core.host_names import name_of
from opstend.core.models import Host, NodeState
from opstend.core.store import Store
from opstend.i18n import joined, tr
from opstend.workloads import guests, holdback
from opstend.workloads.backends import vm
from opstend.workloads.models import Workload, WorkloadState
from opstend.workloads.plan import MEMORY_SHARE, Reserved, memory_committed, reservations

if TYPE_CHECKING:
    from opstend.runtime import Runtime
    from opstend.workloads.catalog import Adapter
    from opstend.workloads.manager import InstallRequest

# In a node's feature list: it leaves kept secrets alone when such an installation is refused.
FEATURE = "kept-data"
KIND = "kept-data"
# A removal that deleted the data but not the backups, as the person chose it: their ids
# and the passwords they were made with. Its own entry, not a field of the record, which
# an earlier version would refuse to read.
BACKUPS = "kept-backups"

Write = Callable[[dict[str, Any]], Awaitable[Any]]


def holds(doc: dict[str, Any] | None) -> bool:
    """Whether this record is of a removed application whose data is still there."""
    return (
        doc is not None
        and doc.get("state") == "removed"
        and bool(doc.get("has_data") or doc.get("guest"))
    )


def machines(docs: list[dict[str, Any]]) -> set[str]:
    """The hosts that are the switched-off virtual machines of kept data."""
    return {
        str(d["guest"]["host"]) for d in docs if holds(d) and (d.get("guest") or {}).get("host")
    }


def off(store: Store) -> list[dict[str, Any]]:
    """The nodes that are the machines of kept data and are not running. Nothing is
    expected of one: OpsTend keeps it off."""
    resting = machines(store.list("workload"))
    return [
        n
        for n in store.list("node")
        if n.get("host_id") in resting and n.get("state") != NodeState.HEALTHY
    ]


def old_nodes(rt: Runtime) -> list[str]:
    """The nodes that do not know kept data and so could lose its passwords."""
    resting = holdback.asleep(rt.store)
    return [name for name in holdback.old_nodes(rt, FEATURE) if name not in resting]


def behind_text(rt: Runtime, names: list[str]) -> str:
    """Why the old data is left alone while `names` are older, and what helps."""
    text = tr(
        "Update OpsTend on these nodes first: {names}. An older one could lose the "
        "passwords of the old data.",
        names=", ".join(names),
    )
    if not (gone := removable(rt.store, names)):
        return text
    also = tr(
        "A node that will not come back can be removed from the fleet instead: {names}.",
        names=", ".join(gone),
    )
    return joined([text, also], " ")


def removable(store: Store, names: list[str]) -> list[str]:
    """Those of `names` that are down and hold no application and no data."""
    used: set[str] = set()
    for d in store.list("workload"):
        if d.get("state") != "removed" or holds(d):
            used |= {str(d.get("host_id")), str((d.get("guest") or {}).get("host"))}
    return [
        str(n.get("name"))
        for n in store.list("node")
        if n.get("name") in names
        and n.get("state") == NodeState.DOWN
        and str(n.get("host_id")) not in used
    ]


async def remember(write: Write, store: Store, doc: dict[str, Any] | None) -> None:
    """Note `doc` before anything writes over it; does nothing where no data is kept."""
    if doc is None or not holds(doc):
        return
    before = store.get(KIND, doc["id"]) or {}
    at = before.get("at") if before.get("record") == doc else None
    data = {"id": doc["id"], "record": doc, "at": at or datetime.now(UTC).isoformat()}
    await write({"op": "put", "kind": KIND, "id": doc["id"], "data": data})


def find(store: Store, workload_id: str) -> dict[str, Any] | None:
    """The record of the removed application `workload_id` whose data is still there. A
    leader of an earlier version may have taken the record itself away: then the note."""
    doc = store.get("workload", workload_id)
    if holds(doc):
        return doc
    note = store.get(KIND, workload_id) if doc is None else None
    return note.get("record") if note else None


async def hold(write: Write, workload_id: str, secret_ids: list[str]) -> None:
    """Old secrets a draft takes up although no record of the application is left: they
    stay when the draft goes."""
    data = {"id": workload_id, "record": None, "secrets": secret_ids,
            "at": datetime.now(UTC).isoformat()}  # fmt: skip
    await write({"op": "put", "kind": KIND, "id": workload_id, "data": data})


async def forget(write: Write, store: Store, workload_id: str) -> None:
    if store.get(KIND, workload_id) is not None:
        await write({"op": "delete", "kind": KIND, "id": workload_id})


async def keep_backups(write: Write, store: Store, record: dict[str, Any]) -> None:
    """Note the backups of `record` that stay, and the passwords they were made with."""
    ident = record["id"]
    data = {
        "id": ident,
        "record": record,
        "secrets": sorted((record.get("secrets") or {}).values()),
        "backups": sorted(b["id"] for b in store.list("backup") if b.get("workload_id") == ident),
        "at": datetime.now(UTC).isoformat(),
    }
    await write({"op": "put", "kind": BACKUPS, "id": ident, "data": data})


async def forget_backups(write: Write, store: Store, workload_id: str) -> None:
    if store.get(BACKUPS, workload_id) is not None:
        await write({"op": "delete", "kind": BACKUPS, "id": workload_id})


def held_backups(store: Store, workload_id: str) -> set[str]:
    """The backups a person kept: no retention rule takes them, only the person."""
    return set((store.get(BACKUPS, workload_id) or {}).get("backups") or [])


def _setting(workload_id: str, secret_id: str) -> str:
    return secret_id.rpartition("-")[0].removeprefix(f"{workload_id}-")


def passwords(store: Store, workload_id: str, adapter: str, names: list[str]) -> dict[str, str]:
    """For an installation under the name of kept backups: the stored secret, per setting
    of `names`, the backups were made with."""
    mark = store.get(BACKUPS, workload_id)
    if not mark or (mark.get("record") or {}).get("adapter") != adapter:
        return {}
    return {
        _setting(workload_id, i): i
        for i in mark.get("secrets") or []
        if _setting(workload_id, i) in names and store.get("secret", i) is not None
    }


def other_passwords(store: Store, workload_id: str, backup_id: str) -> list[str]:
    """The settings whose password the application has another one for than when this
    kept backup was made."""
    mark = store.get(BACKUPS, workload_id) or {}
    if backup_id not in (mark.get("backups") or []):
        return []
    now = (store.get("workload", workload_id) or {}).get("secrets") or {}
    then = set(mark.get("secrets") or [])
    return sorted(_setting(workload_id, i) for i in now.values() if i not in then)


def secrets_of(store: Store, workload_id: str) -> set[str]:
    """The secrets the kept data or the kept backups were made with."""
    found = store.get(KIND, workload_id) or {}
    record = found.get("record") or {}
    mark = store.get(BACKUPS, workload_id) or {}
    return {
        *(record.get("secrets") or {}).values(),
        *(found.get("secrets") or []),
        *(mark.get("secrets") or []),
    }


async def drop_draft(write: Write, store: Store, workload_id: str) -> None:
    """Take a draft that never started out of the store, with the secrets sealed for it.
    Where it was written over a removed application with data, that one comes back."""
    doc = store.get("workload", workload_id) or {}
    keep = secrets_of(store, workload_id)
    for secret_id in sorted(set((doc.get("secrets") or {}).values()) - keep):
        found = store.get("secret", secret_id)
        if found is not None and found.get("owner") == f"workload/{workload_id}":
            await write({"op": "delete", "kind": "secret", "id": secret_id})
    note = store.get(KIND, workload_id) or {}
    mark = store.get(BACKUPS, workload_id) or {}
    if (data := note.get("record") or mark.get("record")) is None:
        await write({"op": "delete", "kind": "workload", "id": workload_id})
        await forget(write, store, workload_id)
    else:
        await write({"op": "put", "kind": "workload", "id": workload_id, "data": data})


def revived(record: dict[str, Any], address: str | None) -> Workload:
    """The application as it was removed, ready to be deployed again: the same version,
    settings, secrets, data, computer and machine. Only its own address may differ."""
    w = Workload.model_validate(
        record | ({"address": address} if address else {}) | {"message": "", "i18n": {}}
    )
    w.state, w.started_at, w.expires_at = WorkloadState.DRAFT, None, None
    w.never_held_data = False
    return w


def _same(w: Workload, adapter: Adapter, name: str, value: Any) -> bool:
    if isinstance(value, bool):
        value = "true" if value else "false"
    held = w.settings.get(name)
    if held is None:  # it was left to the adapter's own value
        held = next((s.default for s in adapter.settings if s.name == name), None)
        if isinstance(held, bool):
            held = "true" if held else "false"
    return str(held) == str(value)


def _host_name(rt: Runtime, host_id: str) -> str:
    return name_of(rt.store, host_id)


def missing(rt: Runtime, w: Workload) -> list[str]:
    """What keeps the kept data from being taken up again, in words."""
    out = []
    if gone := sorted(n for n, i in w.secrets.items() if rt.store.get("secret", i) is None):
        out.append(
            tr(
                "The data of {name} was made with passwords or keys that OpsTend no longer "
                "has: {names}. Restore the data from a backup, or delete it.",
                name=w.name,
                names=", ".join(gone),
            )
        )
    server = guests.server_host(rt, w.guest) if w.guest else str(w.host_id)
    if rt.store.get("host", str(w.host_id)) is None or rt.store.get("host", server) is None:
        out.append(
            tr(
                "The computer that holds the data of {name} is no longer part of the fleet. "
                "Add it again, or restore from a backup under another name.",
                name=w.name,
            )
        )
    if old := old_nodes(rt):
        out.append(behind_text(rt, old))
    return out


def room(rt: Runtime, w: Workload, server: Host, others: list[Workload]) -> list[str]:
    """Whether the server of a kept virtual machine has the memory to start it again."""
    held = reservations(others).get(server.id, Reserved())
    free = int(server.capacity.memory_mb * MEMORY_SHARE) - memory_committed(server, held)
    needed = vm.size_for(w).memory_mb
    if server.capacity.memory_mb <= 0 or free >= needed:
        return []
    return [
        tr(
            "{host} has only {free} MB memory free, and the machine of {name} needs "
            "{needed} MB. Stop or move something there, then install again.",
            host=name_of(rt.store, server.id),
            free=max(free, 0),
            name=w.name,
            needed=needed,
        )
    ]


def contradictions(rt: Runtime, w: Workload, req: InstallRequest, adapter: Adapter) -> list[str]:
    """What the request asks that the kept data does not allow, in words."""
    if adapter.id != w.adapter:
        return [
            tr(
                "The data kept under the name {name} is of another application. Choose "
                "another name, or delete that data first.",
                name=w.name,
            )
        ]
    given = req.model_fields_set
    differs = sorted(
        {
            *req.secrets,
            *(k for k, v in req.settings.items() if v is not None and not _same(w, adapter, k, v)),
        }
    )
    if "subscriptions" in given and req.subscriptions and req.subscriptions != w.subscriptions:
        differs = sorted({*differs, *req.subscriptions})
    if "runtime" in given and req.runtime and req.runtime != w.runtime:
        differs.append("runtime")
    out = []
    if differs:
        out.append(
            tr(
                "{name} is installed with its old data as it was. Leave these out, and change "
                "them afterwards: {names}. Or choose another name to start without the data.",
                name=w.name,
                names=", ".join(differs),
            )
        )
    server = (w.guest or {}).get("host") == w.host_id and w.guest
    if req.host and not server and req.host != w.host_id:
        out.append(
            tr(
                "The data of {name} is on {host}: it can only be installed there again. "
                "Move it afterwards, or choose another name to start without the data.",
                name=w.name,
                host=_host_name(rt, str(w.host_id)),
            )
        )
    return out
