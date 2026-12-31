"""Backups in the demo: the records are real, nothing is copied."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from opstend.core.models import NodeState, utcnow
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.workloads import configure, locations, porting, updates
from opstend.workloads.backups import (
    KIND,
    Backup,
    BackupKind,
    Format,
    RestoreTest,
    VolumeCopy,
    data_volumes,
)
from opstend.workloads.models import NetworkPolicy, Workload, WorkloadState


def make(store: Store, w: Workload, kind: str, age: timedelta = timedelta(0)) -> Backup:
    node = next(
        (
            n
            for n in store.list("node")
            if n.get("host_id") != w.host_id and n.get("state") == NodeState.HEALTHY
        ),
        None,
    )
    volumes = [
        VolumeCopy(volume=full, name=name, files=214 + 37 * index, bytes=18_400_000 * (index + 1))
        for index, (full, (name, _)) in enumerate(sorted(data_volumes(w).items()))
    ]
    if not volumes:
        raise RuntimeError(tr("This application has no data to back up."))
    # The first backup of an application stores everything, each later one what changed.
    earlier = any(d.get("workload_id") == w.id for d in store.list(KIND))
    size = sum(v.bytes for v in volumes)
    record = Backup(
        id=uuid.uuid4().hex[:12],
        workload_id=w.id,
        name=w.name,
        kind=BackupKind(kind),
        state="complete",
        created_at=datetime.now(UTC) - age,
        host_id=w.host_id or "",
        stored_on=str((node or {}).get("host_id") or w.host_id or ""),
        node_id=str((node or {}).get("id") or ""),
        volumes=volumes,
        workload=w.model_dump(mode="json"),
        downtime_s=1.4,
        format=Format.RESTIC,
        repo_snapshot=uuid.uuid4().hex,
        added_bytes=size // 40 if earlier else size // 2,
    )
    store.put(KIND, record.id, record.model_dump(mode="json"))
    return record


def _update(store: Store, w: Workload, images: dict[str, str]) -> dict[str, Any]:
    before = make(store, w, BackupKind.BEFORE_UPDATE)
    new = updates.updated(w, images)
    new.message = tr(
        "Updated: {versions}.",
        versions=", ".join(f"{n} {updates.reference(i)[1]}" for n, i in images.items()),
    )
    new.remember_texts("message")
    store.put("workload", w.id, new.model_dump(mode="json"))
    if doc := store.get(updates.KIND, w.id):
        doc["items"] = [i for i in doc["items"] if images.get(i["service"]) != i["candidate"]]
        store.put(updates.KIND, w.id, doc)
    return {"backup": before.id}


def _redefine(store: Store, w: Workload, p: dict[str, Any]) -> dict[str, Any]:
    """An adapter update in the demo: the application as the newer version describes it."""
    from opstend.actions import adapter_of
    from opstend.workloads import redefine

    found = adapter_of(store, w.id)
    if found is None or found.version != p["adapter"] or not redefine.is_newer(w, found):
        raise RuntimeError(
            tr(
                "The preview is out of date: the catalog has another version of the adapter by now. Nothing was changed; check for updates again and approve the new offer."
            )
        )
    new, _notes = redefine.rebuilt(w, found, redefine.stored(w))
    if p.get("failed"):  # not installed: only described anew, the deploy step follows
        store.put("workload", w.id, new.model_dump(mode="json"))
        return {}
    before = make(store, w, BackupKind.BEFORE_UPDATE)
    new.message = tr("Updated to version {version} of its adapter.", version=found.version)
    new.i18n.pop("message", None)
    new.remember_texts("message")
    store.put("workload", w.id, new.model_dump(mode="json"))
    return {"backup": before.id, "adapter": found.version}


def _configure(store: Store, w: Workload, p: dict[str, Any]) -> dict[str, Any]:
    from opstend.actions import running_adapter

    new = configure.reconfigured(
        w,
        running_adapter(store, w.id),
        p["settings"],
        p["secrets"],
        p.get("subscriptions"),
        p.get("memory"),
    )
    if p.get("ports"):
        new = porting.chosen(new, porting.merged(w, p["ports"]))
    if p.get("failed"):
        store.put("workload", w.id, new.model_dump(mode="json"))
        return {}
    new.message = tr("The new settings are in use.")
    new.i18n.pop("message", None)
    new.remember_texts("message")
    store.put("workload", w.id, new.model_dump(mode="json"))
    return {}


def carry_out(store: Store, action: str, p: dict[str, Any]) -> dict[str, Any]:
    w = Workload.model_validate(store.get("workload", p["workload"]))
    if action == "workload.update" and p.get("adapter"):
        return _redefine(store, w, p)
    if action == "workload.update":
        return _update(store, w, p["images"])
    if action == "workload.run_action":
        return {"output": "Demo: the command is not run.\ndone"}
    if action == "workload.configure":
        return _configure(store, w, p)
    if action == "workload.egress":
        w.network = NetworkPolicy.model_validate(p["network"])
        store.put("workload", w.id, w.model_dump(mode="json"))
        return {}
    if action == "workload.rewire":
        return {}
    if action == "workload.recover":
        old = w.host_id or ""
        w.host_id, w.state = p["host"], WorkloadState.RUNNING
        w.abandoned_on = [old]
        w.message = tr("Moved while stopped.")
        w.remember_texts("message")
        store.put("workload", w.id, w.model_dump(mode="json"))
        return {"from": old, "to": p["host"]}
    if action == "workload.backup":
        return {"backup": make(store, w, p.get("kind") or "manual").id}
    if action == "workload.offsite_fetch":
        return {"backup": p["snapshot"]}
    if action == "workload.disk_checked":
        return {}
    if action in ("workload.delete_aside", "workload.put_back_aside"):
        return {}
    if action == "workload.delete_set_aside":
        return {"backups_deleted": 0}
    doc = store.get(KIND, p["backup"])
    if doc is None:
        raise RuntimeError(tr("This backup no longer exists."))
    record = Backup.model_validate(doc)
    if action == "workload.delete_backup":
        store.delete(KIND, record.id)
    elif action == "workload.offsite_push":
        if loc := locations.chosen(store, p.get("location")):
            copied = {"state": "copied", "at": utcnow().isoformat(), "snapshot": "0" * 64}
            record.outside = {**(record.outside or {}), loc.id: copied}
            store.put(KIND, record.id, record.model_dump(mode="json"))
    elif action == "workload.offsite_verify":
        loc = locations.chosen(store, p.get("location"))
        if loc and not p.get("state_only"):
            outside = dict(record.outside or {})
            verified_copy: dict[str, Any] = dict(outside.get(loc.id, {}))
            if verified_copy.get("state") == "copied":
                verified_copy["verified"] = {"at": utcnow().isoformat(), "checked": ["demo"]}
                verified_copy.pop("verify_failed", None)
                record.outside = {**outside, loc.id: verified_copy}
                store.put(KIND, record.id, record.model_dump(mode="json"))
    elif action == "workload.verify_backup":
        record.restore_test = RestoreTest(ok=True, host_id=record.host_id)
        store.put(KIND, record.id, record.model_dump(mode="json"))
    else:
        make(store, w, BackupKind.BEFORE_RESTORE)
        w.message = tr("Restored to the backup of {when:%Y-%m-%d %H:%M}.", when=record.created_at)
        w.remember_texts("message")
        store.put("workload", w.id, w.model_dump(mode="json"))
    return {"backup": record.id}
