"""Nightly backups of the Directory OpsTend runs in its own VM (part 8c of
docs/design-directory-vm.md).

The job **Back up the Directory** (`directory.backup`), proposed by self-management
once a night:

1. the VM's agent runs `opstend directory-serve` with `backup`: `ipa-backup --data
   --online` while FreeIPA keeps running, moved into the volume
   `opstend-directory-realm-backup` (`directory_serve.backup`);
2. another node of the fleet copies that volume into its backups, as those of the
   application `directory-realm`: a restic repository whose password OpsTend keeps
   sealed, so each night adds only what changed;
3. the newest seven are kept, older ones are deleted on the keeping node.

What is kept (`directory/backups`) names the backups and where they are, never a
password. Restoring is `ipa-restore` inside the container with the backup put back into
its data volume; see docs/managed-directory.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from opstend import directory
from opstend.core.jobs import Context, JobError, JobState, Step
from opstend.core.models import Node, NodeState, Platform
from opstend.core.store import Store
from opstend.directory_serve import BACKUP_VOLUME
from opstend.i18n import said, tr
from opstend.workloads import backups

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger(__name__)

ACTION = "directory.backup"
TARGET = "system/directory-backup"
DOC = "backups"  # directory/backups
WORKLOAD = "directory-realm"  # the backups are kept as those of this application
KEEP = 7
EVERY = timedelta(hours=24)
RETRY = timedelta(hours=6)
NIGHT = range(1, 5)  # local hours, as for the applications' backups
OPSTEND = "/opt/opstend/current/bin/opstend"


def records(rt: Runtime) -> list[dict[str, Any]]:
    """The Directory's backups, newest first."""
    found = (rt.store.get(directory.KIND, DOC) or {}).get("backups") or []
    return sorted(found, key=lambda r: str(r["created_at"]), reverse=True)


def vm(rt: Runtime) -> dict[str, Any] | None:
    """The Directory VM, when it is the Directory the fleet uses."""
    from opstend import directory_vm

    doc = directory_vm.current(rt)
    managed = directory.managed(rt) or {}
    if not doc or managed.get("vm") != doc.get("vmid") or directory.selected(rt) != "directory":
        return None
    return doc


def keeper(rt: Runtime, source: str) -> Node | None:
    """Another healthy Linux node keeps the backups: the one of last time first, then one
    of the fleet's own sites rather than one elsewhere."""
    hosts = {d["id"]: d for d in rt.store.list("host")}
    usable = [
        n
        for n in (Node.model_validate(d) for d in rt.store.list("node"))
        if n.id != source
        and n.host_id
        and n.state == NodeState.HEALTHY
        and hosts.get(n.host_id, {}).get("platform") == Platform.LINUX
    ]
    last = next((r["node"] for r in records(rt)), None)
    usable.sort(key=lambda n: (n.id != last, n.labels.get("external") == "yes", n.name))
    return usable[0] if usable else None


def step(doc: dict[str, Any]) -> Step:
    return Step(action=ACTION, params={"vmid": doc["vmid"]})


def _last_job(rt: Runtime) -> Any:
    jobs = [j for j in rt.engine.list() if j.target == TARGET]
    return max(jobs, key=lambda j: j.created_at) if jobs else None


def wanted(rt: Runtime, now: datetime | None = None) -> list[dict[str, Any]]:
    """A proposal once a night; at once when there is none yet or the last is two days
    old. After a failed backup the next one waits six hours."""
    doc = None if rt.demo else vm(rt)
    if doc is None:
        return []
    now = now or datetime.now(UTC)
    newest = next(iter(records(rt)), None)
    last = datetime.fromisoformat(newest["created_at"]) if newest else None
    if last and now - last < EVERY - timedelta(minutes=30):
        return []
    job = _last_job(rt)
    if job is not None and job.state == JobState.FAILED and now - job.created_at < RETRY:
        return []
    overdue = last is None or now - last > EVERY * 2
    local = now.astimezone(ZoneInfo(rt.governor.policy.window.timezone))
    if not overdue and local.hour not in NIGHT:
        return []
    return [{
        "target": TARGET, "title": tr("Back up the Directory"),
        "reason": tr("no backup yet") if last is None
        else tr("last backup {last:%Y-%m-%d %H:%M}", last=last),
        "steps": [step(doc)], "key": TARGET, "ask": False,
    }]  # fmt: skip


async def _key(rt: Runtime) -> str:
    """The password of the Directory's backup repositories, made with the first backup and
    sealed in OpsTend's own store, like an application's."""
    sid = backups.key_id(WORKLOAD)
    if rt.store.get("secret", sid) is None:
        value = backups.new_key()
        sealed = rt.vault.inside(
            sid, value, label=f"backups of {WORKLOAD}: repository password", owner="backups"
        )
        await rt.write({"op": "put", "kind": "secret", "id": sid, "data": sealed})
        return value
    return await asyncio.to_thread(rt.vault.reveal, sid)


async def _on_vm(rt: Runtime, node: str) -> dict[str, Any]:
    try:
        runner = rt.runner_for(node)
    except ConnectionError as exc:
        raise JobError(
            tr("{node} cannot be reached: {reason}", node=node, reason=said(exc))
        ) from exc
    res = await runner.run(
        [OPSTEND, "directory-serve"],
        input_data=json.dumps({"action": "backup"}).encode(),
        check=False,
        timeout=1900,
    )
    if res.code != 0:
        raise JobError(
            tr(
                "The Directory could not be backed up: {reason}",
                reason=" ".join((res.stderr or res.stdout).split())[-300:] or "–",
            )
        )
    try:
        out = json.loads(res.stdout)
    except ValueError:
        out = {}
    if not isinstance(out, dict) or out.get("volume") != BACKUP_VOLUME:
        raise JobError(tr("The Directory's VM did not say where its backup is."))
    return out


async def _save(rt: Runtime, kept: list[dict[str, Any]]) -> None:
    await rt.write({"op": "put", "kind": directory.KIND, "id": DOC, "data": {"backups": kept}})


class BackUp:
    name = ACTION
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(directory.KIND, DOC)]

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        return tr(
            "Back up the Directory while it runs and keep the newest {keep} backups on "
            "another node.",
            keep=KEEP,
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        rt = self.rt
        doc = vm(rt)
        if doc is None or doc.get("vmid") != params["vmid"]:
            raise JobError(tr("OpsTend runs no Directory VM to back up."))
        if rt.store.get("workload", WORKLOAD) is not None:
            raise JobError(
                tr(
                    "An application is named {name}, which the Directory's backups use.",
                    name=WORKLOAD,
                )
            )
        storage = keeper(rt, doc["node"])
        if storage is None:
            raise JobError(tr("No other node of the fleet can keep the Directory's backups."))
        made = await _on_vm(rt, doc["node"])
        runner = rt.runner_for(storage.id)
        key = await _key(rt)
        bid = secrets.token_hex(8)
        kept = records(rt)
        try:
            await backups.store_call(runner, "begin", key, workload=WORKLOAD, backup=bid)
            await rt.pull_volume(
                storage.id,
                BACKUP_VOLUME,
                doc["node"],
                {"idmap": []},
                {"into": f"backup:{WORKLOAD}/{bid}/{BACKUP_VOLUME}", "idmap": [], "mirror": True},
            )
            done = await backups.store_call(
                runner, "commit", key, workload=WORKLOAD, backup=bid, volumes=[BACKUP_VOLUME]
            )
        except BaseException:
            with contextlib.suppress(Exception):
                await backups.store_call(runner, "delete", key, workload=WORKLOAD, backup=bid)
            raise
        record = {
            "id": bid, "node": storage.id, "name": made.get("backup"),
            "bytes": int(made.get("bytes") or 0), "snapshot": str(done.get("snapshot") or ""),
            "created_at": datetime.now(UTC).isoformat(),
        }  # fmt: skip
        kept = [record, *kept]
        for old in kept[KEEP:]:
            try:
                await backups.store_call(
                    rt.runner_for(old["node"]), "delete", key, workload=WORKLOAD, backup=old["id"]
                )
            except Exception as exc:  # it stays listed and is tried again next night
                log.warning("Directory backup %s stays for now: %s", old["id"], exc)
                continue
            kept.remove(old)
        await _save(rt, kept)
        return {"backup": bid, "node": storage.id, "bytes": record["bytes"]}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return any(r["id"] == result.get("backup") for r in records(self.rt))

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        # A backup takes nothing away; it stays until newer ones replace it.
        return None
