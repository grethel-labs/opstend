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
from typing import Any

from opstend.core.store import Store

KIND = "kept-data"

Write = Callable[[dict[str, Any]], Awaitable[Any]]


def holds(doc: dict[str, Any] | None) -> bool:
    """Whether this record is of a removed application whose data is still there."""
    return (
        doc is not None
        and doc.get("state") == "removed"
        and bool(doc.get("has_data") or doc.get("guest"))
    )


async def remember(write: Write, store: Store, doc: dict[str, Any] | None) -> None:
    """Note `doc` before anything writes over it; does nothing where no data is kept."""
    if not holds(doc):
        return
    assert doc is not None
    before = store.get(KIND, doc["id"]) or {}
    at = before.get("at") if before.get("record") == doc else None
    data = {"id": doc["id"], "record": doc, "at": at or datetime.now(UTC).isoformat()}
    await write({"op": "put", "kind": KIND, "id": doc["id"], "data": data})


def secrets_of(store: Store, workload_id: str) -> set[str]:
    """The secrets the kept data was made with."""
    found = store.get(KIND, workload_id) or {}
    return set(((found.get("record") or {}).get("secrets") or {}).values())


async def drop_draft(write: Write, store: Store, workload_id: str) -> None:
    """Take a draft that never started out of the store, with the secrets sealed for it.
    Where it was written over a removed application with data, that one comes back."""
    doc = store.get("workload", workload_id) or {}
    keep = secrets_of(store, workload_id)
    for secret_id in sorted(set((doc.get("secrets") or {}).values()) - keep):
        found = store.get("secret", secret_id)
        if found is not None and found.get("owner") == f"workload/{workload_id}":
            await write({"op": "delete", "kind": "secret", "id": secret_id})
    before = store.get(KIND, workload_id)
    if before is None:
        await write({"op": "delete", "kind": "workload", "id": workload_id})
    else:
        data = before["record"]
        await write({"op": "put", "kind": "workload", "id": workload_id, "data": data})
