"""Backups of the Directory OpsTend runs in its own VM (part 8c of
docs/design-directory-vm.md, and #1327).

The job **Back up the Directory** (`directory.backup`), proposed by self-management
once a night:

1. the VM's agent runs `opstend directory-serve` with `backup`: `ipa-backup --data
   --online` while FreeIPA keeps running, moved into the volume
   `opstend-directory-realm-backup` (`directory_serve.backup`);
2. another node of the fleet copies that volume into its backups, as those of the
   application `directory-realm`: a restic repository whose password OpsTend keeps
   sealed, so each night adds only what changed;
3. the newest seven are kept, older ones are deleted on the keeping node.

Once a week, and after the image or the certificate authority changed, the job also takes
the **whole state**: the data volume, which holds the keys of the certificate authority and
the configuration too. FreeIPA stands still for the second pass of that copy; the VM
starts it again by itself should the job not (`directory_serve.stop`). The newest two
are kept.

Both are backup records like an application's, of `directory-realm` and
`directory-realm-full` (two names: each is thinned out by itself), so that they go to the
storage locations outside the fleet the same way. An earlier version kept its list in
`directory/backups`; that is still read, and ages out. See docs/managed-directory.md.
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
from opstend.core import inflight
from opstend.core.jobs import Context, JobError, JobState, Step
from opstend.core.models import (
    Finding,
    FindingKind,
    Node,
    NodeState,
    Platform,
    Severity,
    Trust,
    trust_of,
)
from opstend.core.store import Store
from opstend.directory_serve import BACKUP_VOLUME, IMAGE_VOLUME, VOLUME
from opstend.i18n import joined, said, tr, trn
from opstend.workloads import backups
from opstend.workloads.backups import Backup, BackupKind, Format, VolumeCopy

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger(__name__)

ACTION = "directory.backup"
TARGET = "system/directory-backup"
DOC = "backups"  # directory/backups
WORKLOAD = backups.DIRECTORY_DATA  # the backups are kept as those of this application
FULL = backups.DIRECTORY_FULL  # and the copies of the whole state as those of this one
# Their names inside the backups: of the data volume, and of the image it runs.
FULL_VOLUME = "opstend-directory-realm-full-data"
IMAGE_COPY = "opstend-directory-realm-full-image"
KEEP = 7
KEEP_FULL = 2
FULL_EVERY = timedelta(days=7)
# What a whole copy of a realm holds at least: without one of these it is no copy of it.
ESSENTIAL = ("etc/ipa/ca.crt", "etc/dirsrv/", "var/lib/pki/")
TRIES = "whole"  # how the last whole copies went (directory.KIND)
GIVE_UP = 3  # failures, after which one is tried weekly only
EVERY = timedelta(hours=24)
RETRY = timedelta(hours=6)
NIGHT = range(1, 5)  # local hours, as for the applications' backups
OPSTEND = "/opt/opstend/current/bin/opstend"


def _records(rt: Runtime, workload: str) -> list[Backup]:
    found = (
        Backup.model_validate(d)
        for d in rt.store.list(backups.KIND)
        if d.get("workload_id") == workload
    )
    return sorted(found, key=lambda b: b.created_at, reverse=True)


def records(rt: Runtime) -> list[dict[str, Any]]:
    """The Directory's data backups, newest first."""
    listed = (rt.store.get(directory.KIND, DOC) or {}).get("backups") or []
    own = [
        {"id": b.id, "node": b.node_id, "name": b.workload.get("settings", {}).get("name"),
         "bytes": b.bytes, "snapshot": b.repo_snapshot, "created_at": b.created_at.isoformat()}
        for b in _records(rt, WORKLOAD)
        if b.good and b.kind != BackupKind.FETCHED
    ]  # fmt: skip
    return sorted([*own, *listed], key=lambda r: str(r["created_at"]), reverse=True)


def _ca(rt: Runtime) -> str:
    settings = rt.store.get(directory.KIND, directory.SETTINGS) or {}
    return str((settings.get("connection") or {}).get("ca_sha256") or "")


def full_records(rt: Runtime) -> list[Backup]:
    """The copies of the whole state that are complete, newest first."""
    return [b for b in _records(rt, FULL) if b.good and b.kind != BackupKind.FETCHED]


def full_due(rt: Runtime, now: datetime) -> bool:
    """Weekly, and at once after the image or the certificate authority changed. One
    that failed is tried once a night, and weekly after the third time."""
    tried = _tries(rt)
    if failures := int(tried.get("failures") or 0):
        wait = FULL_EVERY if failures >= GIVE_UP else EVERY
        return now - datetime.fromisoformat(tried["tried"]) >= wait - timedelta(hours=1)
    full = next(iter(full_records(rt)), None)
    if full is None or now - full.created_at >= FULL_EVERY - timedelta(hours=1):
        return True
    then = full.workload.get("settings", {})
    data = next((b for b in _records(rt, WORKLOAD) if b.good), None)
    image = data.workload.get("settings", {}).get("image") if data else ""
    ca = _ca(rt)
    return bool(image and image != then.get("image")) or bool(ca and ca != then.get("ca_sha256"))


def outside_state(rt: Runtime) -> dict[str, str | None]:
    """When the newest backup of each kind reached a storage location outside the fleet."""
    out: dict[str, str | None] = {}
    for kind, ident in (("data", WORKLOAD), ("full", FULL)):
        reached = [
            str(state.get("at") or "")
            for b in _records(rt, ident)
            for state in (b.outside or {}).values()
            if isinstance(state, dict) and state.get("state") == "copied"
        ]
        out[kind] = max(reached, default=None)
    return out


def held_by(rt: Runtime, record: Backup) -> bool:
    """Whether the node that keeps this backup could pass it on now. After the loss of
    machines the records of what they kept are still there."""
    node = rt.store.get("node", record.node_id) or {}
    return bool(node.get("host_id")) and node.get("state") == NodeState.HEALTHY


def current_records(rt: Runtime, workload: str) -> list[Backup]:
    """The records of one kind of copy, newest first, without those a copy brought back
    stands in for. After the loss of a machine a record still names it, and its successor
    of the same name has none of the files."""
    found = _records(rt, workload)
    replaced = {b.fetched_from for b in found if b.fetched_from and b.good and held_by(rt, b)}
    return [b for b in found if b.id not in replaced]


def whole_copies(rt: Runtime) -> list[dict[str, str]]:
    """The copies of the whole state a restore can start from, newest first."""
    return [
        {"id": b.id, "created_at": b.created_at.isoformat()}
        for b in current_records(rt, FULL)
        if b.good and held_by(rt, b)
    ]


def last_whole(rt: Runtime) -> dict[str, Any] | None:
    """The newest complete copy of the whole state, and whether the image is in it."""
    full = next(iter(full_records(rt)), None)
    if full is None:
        return None
    return {
        "at": full.created_at.isoformat(),
        "image": any(v.name == "image" for v in full.volumes),
    }


def _tries(rt: Runtime) -> dict[str, Any]:
    return rt.store.get(directory.KIND, TRIES) or {}


async def _full_tried(rt: Runtime, reason: str) -> None:
    """Note how the whole copy went; "" for one that was made."""
    before = int(_tries(rt).get("failures") or 0)
    doc = (
        {"failures": before + 1, "tried": datetime.now(UTC).isoformat(), "error": reason}
        if reason
        else {}
    )
    await rt.write({"op": "put", "kind": directory.KIND, "id": TRIES, "data": doc})


def notices(rt: Runtime) -> list[Finding]:
    """A whole copy that keeps failing."""
    tried = _tries(rt)
    doc = vm(rt)
    if doc is None or int(tried.get("failures") or 0) < GIVE_UP:
        return []
    full = next(iter(full_records(rt)), None)
    last = (
        tr("There is no complete copy of the whole state yet.")
        if full is None
        else tr(
            "The last complete one, of {when:%Y-%m-%d %H:%M}, holds the image of FreeIPA.",
            when=full.created_at,
        )
    )
    failed = trn(
        "The last {count} try failed: {reason} It is now tried once a week.",
        "The last {count} tries failed: {reason} It is now tried once a week.",
        count=int(tried["failures"]),
        reason=str(tried.get("error") or ""),
    )
    return [
        Finding(
            id="directory-whole",
            target=str(doc.get("host") or ""),
            kind=FindingKind.CONFIGURATION,
            severity=Severity.HIGH,
            title=tr("The Directory's whole state is not being copied"),
            detail=joined([failed, last], " "),
        )
    ]


def vm(rt: Runtime) -> dict[str, Any] | None:
    """The Directory VM, when it is the Directory the fleet uses."""
    from opstend import directory_vm

    doc = directory_vm.standing(rt)
    managed = directory.managed(rt) or {}
    if not doc or managed.get("vm") != doc.get("vmid") or directory.selected(rt) != "directory":
        return None
    return doc


def keeper(rt: Runtime, source: str, whole: bool = False) -> Node | None:
    """Another healthy Linux node keeps the backups: the one of last time first, then one
    of the fleet's own sites rather than one elsewhere.

    `whole`: the copy holds the keys of the certificate authority. It never goes to a
    machine that is only managed, and elsewhere only when no node here can keep it."""
    hosts = {d["id"]: d for d in rt.store.list("host")}
    usable = [
        n
        for n in (Node.model_validate(d) for d in rt.store.list("node"))
        if n.id != source
        and n.host_id
        and n.state == NodeState.HEALTHY
        and hosts.get(n.host_id, {}).get("platform") == Platform.LINUX
        and not (whole and trust_of(n.labels) == Trust.MANAGED)
    ]
    last = next((r["node"] for r in records(rt)), None)
    if whole:
        usable.sort(key=lambda n: (n.labels.get("external") == "yes", n.id != last, n.name))
    else:
        usable.sort(key=lambda n: (n.id != last, n.labels.get("external") == "yes", n.name))
    return usable[0] if usable else None


def step(doc: dict[str, Any], full: bool = False) -> Step:
    return Step(action=ACTION, params={"vmid": doc["vmid"], **({"full": True} if full else {})})


def _last_job(rt: Runtime) -> Any:
    jobs = rt.engine.list(target=TARGET)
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
        "steps": [step(doc, full_due(rt, now))], "key": TARGET, "ask": False,
    }]  # fmt: skip


async def _key(rt: Runtime, workload: str = WORKLOAD) -> str:
    """The password of the Directory's backup repositories, made with the first backup and
    sealed in OpsTend's own store, like an application's."""
    sid = backups.key_id(workload)
    if rt.store.get("secret", sid) is None:
        value = backups.new_key()
        sealed = rt.vault.inside(
            sid, value, label=f"backups of {workload}: repository password", owner="backups"
        )
        await rt.write({"op": "put", "kind": "secret", "id": sid, "data": sealed})
        return value
    return await asyncio.to_thread(rt.vault.reveal, sid)


async def _serve(rt: Runtime, node: str, action: str) -> dict[str, Any]:
    """One action of `opstend directory-serve` on the VM; raises with what it said."""
    try:
        runner = rt.runner_for(node)
    except ConnectionError as exc:
        raise JobError(
            tr("{node} cannot be reached: {reason}", node=node, reason=said(exc))
        ) from exc
    res = await runner.run(
        [OPSTEND, "directory-serve"],
        input_data=json.dumps({"action": action}).encode(),
        check=False,
        timeout=1900,
    )
    if res.code != 0:
        raise RuntimeError(" ".join((res.stderr or res.stdout).split())[-300:] or "–")
    try:
        out = json.loads(res.stdout)
    except ValueError:
        out = {}
    return out if isinstance(out, dict) else {}


async def _on_vm(rt: Runtime, node: str) -> dict[str, Any]:
    try:
        out = await _serve(rt, node, "backup")
    except RuntimeError as exc:
        raise JobError(tr("The Directory could not be backed up: {reason}", reason=exc)) from exc
    if out.get("volume") != BACKUP_VOLUME:
        raise JobError(tr("The Directory's VM did not say where its backup is."))
    return out


def processor(rt: Runtime, host_id: str) -> str:
    """The architecture a host reported, "" when it has not."""
    tags = (rt.store.get("host", host_id) or {}).get("tags") or []
    return next((t.split("=", 1)[1] for t in tags if t.startswith("arch=")), "")


def _record(
    rt: Runtime, doc: dict[str, Any], storage: Node, workload: str, bid: str,
    volumes: list[VolumeCopy], snapshot: str, settings: dict[str, Any],
) -> Backup:  # fmt: skip
    """A backup record of the Directory, as an application's. What is needed to bring it
    back travels in it, and so with every copy of it."""
    about = {
        "fqdn": doc.get("fqdn", ""),
        "address": doc.get("address", ""),
        "network": doc.get("network", ""),
        "nameservers": doc.get("nameservers") or [],
        "ca_sha256": _ca(rt),
        "arch": processor(rt, str(doc.get("host") or "")),
        **settings,
    }
    return Backup(
        id=bid,
        workload_id=workload,
        name="Directory",
        kind=BackupKind.SCHEDULED,
        state="complete",
        host_id=doc.get("host", ""),
        stored_on=storage.host_id or "",
        node_id=storage.id,
        volumes=volumes,
        format=Format.RESTIC,
        repo_snapshot=snapshot,
        workload={"id": workload, "name": "Directory", "settings": about, "services": []},
    )


async def _keep_record(rt: Runtime, record: Backup) -> None:
    await rt.write(
        {"op": "put", "kind": backups.KIND, "id": record.id,
         "data": record.model_dump(mode="json")}
    )  # fmt: skip


async def _thin(rt: Runtime, workload: str, keep: int) -> None:
    """Older ones go, on the node that keeps them. One that cannot be removed stays listed
    and is tried again the next time."""
    key = await _key(rt, workload)
    mine = [b for b in _records(rt, workload) if b.good and b.kind != BackupKind.FETCHED]
    for old in mine[keep:]:
        try:
            await backups.store_call(
                rt.runner_for(old.node_id), "delete", key, workload=workload, backup=old.id
            )
        except Exception as exc:
            log.warning("Directory backup %s stays for now: %s", old.id, exc)
            continue
        await rt.write({"op": "delete", "kind": backups.KIND, "id": old.id})


def _nobody() -> str:
    return tr(
        "No node may keep the Directory's whole state: it holds the keys of the "
        "certificate authority, so only a node that is trusted in full gets it."
    )


class _Down(JobError):
    """The Directory did not come back after standing still: the job must say so."""


def _complete(manifest: dict[str, Any]) -> dict[str, Any]:
    """The files of a copy, if it holds what a realm cannot be without."""
    files = manifest.get("files", {})
    if not all(any(part in name for name in files) for part in ESSENTIAL):
        raise JobError(tr("The copy does not hold the Directory, and it was removed."))
    return files


async def _whole(rt: Runtime, doc: dict[str, Any], storage: Node) -> Backup:
    """The data volume, copied while FreeIPA runs and then what changed while it stands
    still. Nothing is recorded unless it stood still until the copy was complete."""
    node = doc["node"]
    if not _ca(rt):
        raise JobError(
            tr(
                "The whole state was not copied: OpsTend does not know the Directory's "
                "certificate authority. Read its connection again on System services."
            )
        )
    try:
        # Asked first: an earlier version on the VM stops here, before anything is stopped.
        found = await _serve(rt, node, "ids")
        saved = await _serve(rt, node, "save-image")
    except RuntimeError as exc:
        raise JobError(
            tr(
                "The whole state was not copied: the VM could not say what is needed for "
                "it. Update OpsTend on it, then try again. Details: {reason}",
                reason=exc,
            )
        ) from exc
    runner = rt.runner_for(storage.id)
    key = await _key(rt, FULL)
    bid = secrets.token_hex(8)
    into = {"into": f"backup:{FULL}/{bid}/{FULL_VOLUME}", "idmap": [], "mirror": True}
    options = {"idmap": [str(x) for x in found.get("idmap") or []]}
    try:
        await backups.store_call(runner, "begin", key, workload=FULL, backup=bid)
        # The image first, then the data while it runs: a node without room for them fails
        # now, with the Directory untouched.
        image = await rt.pull_volume(
            storage.id,
            IMAGE_VOLUME,
            node,
            {"idmap": []},
            {"into": f"backup:{FULL}/{bid}/{IMAGE_COPY}", "idmap": [], "mirror": True},
        )
        if not any(n.endswith("index.json") for n in image["manifest"].get("files", {})):
            raise JobError(tr("The copy does not hold the image of FreeIPA, and was removed."))
        first = await rt.pull_volume(storage.id, VOLUME, node, options, into)
        # Checked before anything stands still: a wrong expectation costs no downtime.
        _complete(first["manifest"])
        stood = {}
        try:
            await _serve(rt, node, "stop")
            second = await rt.pull_volume(
                storage.id, VOLUME, node,
                {**options, "previous": first["manifest"], "keep_as": bid}, into,
            )  # fmt: skip
        finally:
            # Also when the stop only half happened: it must run afterwards. Should this
            # not arrive either, the VM's own timer starts it.
            try:
                stood = await inflight.to_the_end(_serve(rt, node, "resume"))
            except Exception as exc:
                log.warning("the Directory is left to its own timer to start: %s", exc)
                raise _Down(
                    tr(
                        "The Directory did not start again after the copy. Its VM starts "
                        "it by itself within half an hour. Details: {reason}",
                        reason=said(exc, 300),
                    )
                ) from exc
        if stood.get("held") is not True:
            raise JobError(
                tr(
                    "The whole state is not complete: the Directory had started again "
                    "before the copy was finished, so the copy was removed. The last good "
                    "one stays."
                )
            )
        files = _complete(second["manifest"])
        done = await backups.store_call(
            runner, "commit", key, workload=FULL, backup=bid, volumes=[FULL_VOLUME, IMAGE_COPY]
        )
    except BaseException as exc:
        with contextlib.suppress(Exception):
            await backups.store_call(runner, "delete", key, workload=FULL, backup=bid)
        if isinstance(exc, Exception) and not isinstance(exc, JobError):
            raise JobError(
                tr("The whole state was not copied: {reason}", reason=said(exc, 300))
            ) from exc
        raise
    volume = VolumeCopy(
        volume=FULL_VOLUME, name="data", files=len(files),
        bytes=backups.data_size(second["manifest"]),
        sent=int(first.get("bytes") or 0) + int(second.get("bytes") or 0),
    )  # fmt: skip
    image_copy = VolumeCopy(
        volume=IMAGE_COPY, name="image", files=len(image["manifest"].get("files", {})),
        bytes=backups.data_size(image["manifest"]), sent=int(image.get("bytes") or 0),
    )  # fmt: skip
    record = _record(
        rt, doc, storage, FULL, bid, [volume, image_copy], str(done.get("snapshot") or ""),
        {"image": str(found.get("image") or ""), "image_id": str(saved.get("image_id") or "")},
    )  # fmt: skip
    await _keep_record(rt, record)
    await _thin(rt, FULL, KEEP_FULL)
    return record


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
        text = tr(
            "Back up the Directory while it runs and keep the newest {keep} backups on "
            "another node.",
            keep=KEEP,
        )
        doc = vm(self.rt)
        if not params.get("full") or doc is None:
            return text
        stands = tr(
            "Then copy its whole state, with the keys of its certificate authority: the "
            "Directory stands still for a short moment, and sign-ins with its accounts "
            "fail during it."
        )
        keeps = keeper(self.rt, doc["node"], whole=True)
        if keeps is None:
            where = [_nobody()]
        elif keeps.labels.get("external") == "yes":
            where = [
                tr(
                    "The whole state, with these keys, is kept on {node}, which is at "
                    "another site: no node here may keep it.",
                    node=keeps.name,
                )
            ]
        else:
            where = []
        return joined([text, stands, *where], " ")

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
        try:
            await backups.store_call(runner, "begin", key, workload=WORKLOAD, backup=bid)
            pulled = await rt.pull_volume(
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
        volume = VolumeCopy(
            volume=BACKUP_VOLUME, name="backup", bytes=int(made.get("bytes") or 0),
            sent=int(pulled.get("bytes") or 0),
        )  # fmt: skip
        record = _record(
            rt, doc, storage, WORKLOAD, bid, [volume], str(done.get("snapshot") or ""),
            {"image": str(made.get("image") or ""), "name": str(made.get("backup") or "")},
        )  # fmt: skip
        await _keep_record(rt, record)
        await self._thin_data(key)
        out = {"backup": bid, "node": storage.id, "bytes": record.bytes}
        if params.get("full"):
            out.update(await self._full(doc))
        return out

    async def _full(self, doc: dict[str, Any]) -> dict[str, str]:
        """The whole copy has tries of its own: the night's data backup counts without
        it, and the Directory is not stopped again and again."""
        rt = self.rt
        try:
            storage = keeper(rt, doc["node"], whole=True)
            if storage is None:
                raise JobError(_nobody())
            made = (await _whole(rt, doc, storage)).id
        except JobError as exc:
            reason = said(exc, 600)
            await _full_tried(rt, reason)
            if isinstance(exc, _Down):
                raise
            return {"full_error": reason}
        await _full_tried(rt, "")
        return {"full": made}

    async def _thin_data(self, key: str) -> None:
        """Seven in all, those of an earlier version's list among them."""
        rt = self.rt
        listed = list((rt.store.get(directory.KIND, DOC) or {}).get("backups") or [])
        keep = {r["id"] for r in records(rt)[:KEEP]}
        for old in listed:
            if old["id"] in keep:
                continue
            try:
                await backups.store_call(
                    rt.runner_for(old["node"]), "delete", key, workload=WORKLOAD, backup=old["id"]
                )
            except Exception as exc:
                log.warning("Directory backup %s stays for now: %s", old["id"], exc)
                continue
            await _save(rt, [r for r in listed if r["id"] != old["id"]])
            listed = [r for r in listed if r["id"] != old["id"]]
        newest = [b for b in _records(rt, WORKLOAD) if b.good and b.kind != BackupKind.FETCHED]
        for gone in (b for b in newest if b.id not in keep):
            try:
                await backups.store_call(
                    rt.runner_for(gone.node_id), "delete", key, workload=WORKLOAD, backup=gone.id
                )
            except Exception as exc:
                log.warning("Directory backup %s stays for now: %s", gone.id, exc)
                continue
            await rt.write({"op": "delete", "kind": backups.KIND, "id": gone.id})

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return any(r["id"] == result.get("backup") for r in records(self.rt))

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        # A backup takes nothing away; it stays until newer ones replace it.
        return None
