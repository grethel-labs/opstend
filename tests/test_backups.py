"""Backups: where they go, how they are made, when they are due, and going back."""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from opstend import actions, i18n
from opstend.adapters.runner import Result
from opstend.agent import check
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core import inflight
from opstend.core.jobs import NOTE, Untouched
from opstend.core.models import Host, Node, NodeState, Platform
from opstend.core.policy import Autonomy, Category, Policy
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.secrets import DataKey, Vault
from opstend.selfmanage import backups as planner
from opstend.workloads import backup_ops, backups, comeback, locations, transfer
from opstend.workloads.backends import UnitState, load
from opstend.workloads.backends.podman import STATES
from opstend.workloads.backup_ops import BackupOps, storage_node
from opstend.workloads.backups import (
    Backup,
    BackupKind,
    RestoreTest,
    VolumeCopy,
    data_volumes,
    expired,
)
from opstend.workloads.models import BackupPolicy, Workload, WorkloadState
from opstend.workloads.move import Side
from opstend.workloads.operations import ApplicationOperations
from settings_jobs import settled

BID = "0123456789ab"


def app(**changes):
    return Workload.model_validate(
        {
            "id": "notes",
            "name": "Notes",
            "state": "running",
            "host_id": "linux:a",
            "services": [
                {
                    "name": "db",
                    "image": "docker.io/library/postgres:17",
                    "volumes": [{"name": "db", "path": "/var/lib/postgresql/data"}],
                },
                {
                    "name": "web",
                    "image": "ghcr.io/acme/notes:2.1",
                    "ports": [{"container": 8080, "exposure": "lan"}],
                    "volumes": [{"name": "cache", "path": "/cache", "backup": False}],
                },
            ],
            "tests": [{"name": "web", "service": "web", "port": 8080, "path": "/"}],
            **changes,
        }
    )


# --- the files ------------------------------------------------------------------------


def test_backup_places_are_inside_the_backup_directory_only(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "BACKUP_ROOT", str(tmp_path / "backups"))
    ref = f"backup:notes/{BID}/opstend-notes-db"
    path = transfer.volume_path(ref, create=True)
    assert path == str(tmp_path / "backups" / "notes" / BID / "opstend-notes-db")
    assert (tmp_path / "backups").stat().st_mode & 0o777 == 0o700
    assert transfer.volume_path(ref) == path
    for bad in (
        f"backup:../{BID}/opstend-notes-db",
        "backup:notes/../opstend-notes-db",
        f"backup:notes/{BID}/opstend-../x",
        f"backup:notes/{BID}/etc",
        f"backup:/notes/{BID}/opstend-x",
    ):
        with pytest.raises(ValueError):
            transfer.volume_path(bad, create=True)
    with pytest.raises(ValueError, match="not on this machine"):
        transfer.volume_path(f"backup:other/{BID}/opstend-x")
    assert not transfer.delete_backup("notes", "ffffffffffff")
    assert transfer.delete_backup("notes", BID) and not (tmp_path / "backups" / "notes").exists()
    for bad_pair in (("..", BID), ("notes", ".."), ("notes", "a/b")):
        with pytest.raises(ValueError):
            transfer.delete_backup(*bad_pair)


def test_a_backup_keeps_the_containers_own_user_ids():
    assert transfer.to_container(70, []) == 70 and transfer.to_host(70, []) == 70


def test_the_agent_may_delete_backups_with_nothing_but_the_fixed_command():
    check(["/opt/opstend/current/bin/opstend", "backup-delete"])
    with pytest.raises(PermissionError):
        check(["opstend", "backup-delete", "--all"])


# --- making one ------------------------------------------------------------------------


class Machine:
    """A fake host: remembers what ran, answers inspections and checks."""

    def __init__(self, log, name, web_status="200", fail=""):
        self.log, self.name = log, name
        self.web_status, self.fail = web_status, fail
        self.up = True

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        text = " ".join(argv[:2] if argv[0] != "podman" else argv)
        self.log.append(f"{self.name}: {text}")
        if self.fail and self.fail in text:
            # Podman answers 1 for "no such volume"; other codes are its own failures.
            return Result(argv, 1 if "volume exists" in text else 125, "", "boom")
        if "stop" in argv[:2]:
            self.up = False
        if "start" in argv[:2]:
            self.up = True
        if argv[:2] == ["podman", "inspect"]:
            form = argv[3]
            if "opstend.service" in form:  # asked of the outbound proxy: none
                return Result(argv, 0, "service=\n", "")
            if "IDMappings" in form:
                return Result(argv, 0, json.dumps({"UidMap": ["0:1000:1024"]}), "")
            if form == STATES:
                state = "true\trunning" if self.up else "false\texited"
                lines = "".join(f"{n}\t{state}\t0\t{{}}\t\n" for n in argv[4:])
                return Result(argv, 0, lines, "")
            if "ExitCode" in form:  # a trial
                return Result(argv, 0, "running|0|0|false", "")
            state = "true" if self.up else "false"
            return Result(argv, 0, "".join(f"{n} {state}\n" for n in argv[4:]), "")
        if "--rm" in argv:
            return Result(argv, 0, f"x\n{self.web_status}", "")
        return Result(argv, 0, "", "")


def puller(log, fail_on=0):
    count = [0]

    async def pull(target, volume, source, out, into):
        count[0] += 1
        log.append(f"copy {volume} {source}->{target} into {into['into']} {into['idmap']}")
        if "previous" in out:
            log.append("copy is the second pass")
        if count[0] == fail_on:
            raise RuntimeError("the connection broke")
        files = {".": [0o40755, 4096, 0, 0, 0, 0], "a": [0o100644, 10, 0, 0, 0, 0]}
        return {"manifest": {"files": files}, "bytes": 10, "files": 1}

    return pull


def sides(log, **machine):
    return (
        Side("linux:a", "node-a", "10.0.0.1", Machine(log, "a", **machine)),
        Side("linux:b", "node-b", "10.0.0.2", Machine(log, "b")),
    )


def new_record(w):
    return Backup(
        id=BID,
        workload_id=w.id,
        name=w.name,
        host_id="linux:a",
        stored_on="linux:b",
        node_id="node-b",
        workload=w.model_dump(mode="json"),
    )


def at(log, text):
    return next(i for i, line in enumerate(log) if text in line)


async def test_a_backup_copies_while_running_and_stops_only_for_the_rest(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    source, storage = sides(log)
    w = app()
    record = await backups.create(w, new_record(w), source, storage, puller(log))
    assert record.state == "complete" and [v.name for v in record.volumes] == ["db"]
    # The size of the data, not what the two passes sent together.
    assert record.volumes[0].files == 2 and record.bytes == 10 and record.volumes[0].sent == 20
    assert record.format == "tree" and record.added_bytes is None, "no key: a full copy"
    first = at(log, "copy opstend-notes-db")
    assert f"into backup:notes/{BID}/opstend-notes-db []" in log[first]
    assert first < at(log, "podman stop --time 30 notes-web") < at(log, "second pass")
    assert at(log, "second pass") < at(log, "podman start notes-db")
    assert not any("cache" in line for line in log if line.startswith("copy"))


@pytest.mark.parametrize("fail_on", [1, 2])
async def test_a_broken_copy_leaves_the_application_running_and_no_half_backup(fail_on):
    log = []
    source, storage = sides(log)
    w = app()
    with pytest.raises(RuntimeError, match="connection broke"):
        await backups.create(w, new_record(w), source, storage, puller(log, fail_on))
    assert source.runner.up
    assert "b: /opt/opstend/current/bin/opstend backup-delete" in log


async def test_the_restore_test_runs_sealed_on_the_backups_data(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    source, storage = sides(log)
    w = app(network={"egress": "internet", "lan": True}, address="192.168.1.9/24")
    record = new_record(w)
    record.volumes = [VolumeCopy(volume="opstend-notes-db", name="db")]
    vault = Vault(Store(":memory:"), DataKey.generate())
    outcome = await backups.rehearse(record, w, source, storage, puller(log), vault, settle=0)
    assert outcome.ok, outcome
    assert any(
        f"copy backup:notes/{BID}/opstend-notes-db node-b->node-a into opstend-vfy-{BID}-db" in x
        for x in log
    )
    commands = [x for x in log if x.startswith("a: podman")]
    assert not any("--publish" in c for c in commands)
    assert any("network create" in c and "--internal" in c for c in commands)
    assert not any("service-address" in x for x in log)
    # The application itself is never touched, and the copy is removed with its data.
    assert not any(" notes-web" in c or "opstend-notes-db:" in c for c in commands)
    assert any("volume rm -f opstend-vfy-" in c for c in commands)


# --- choosing, keeping and planning --------------------------------------------------------


def cluster(*nodes):
    store = Store(":memory:")
    for name, site, state, external in nodes:
        host = f"linux:{name}"
        store.put(
            "host", host, Host(id=host, name=name, platform=Platform.LINUX, address="10.0.0.1")
        )
        node = Node(
            id=f"node-{name}",
            name=name,
            address="10.0.0.1",
            host_id=host,
            site=site,
            state=state,
            labels={"external": "yes"} if external else {},
        )
        store.put("node", node.id, node)
    return store


def test_backups_go_to_another_healthy_host_close_by():
    store = cluster(
        ("a", "home", NodeState.HEALTHY, False),
        ("b", "vps", NodeState.HEALTHY, True),
        ("c", "home", NodeState.HEALTHY, False),
        ("d", "home", NodeState.DOWN, False),
    )
    assert storage_node(store, app()).name == "c"
    store.put(
        "backup",
        "x",
        {
            "workload_id": "notes",
            "state": "complete",
            "node_id": "node-b",
            "created_at": "2026-11-01T00:00:00Z",
        },
    )
    assert storage_node(store, app()).name == "b"  # where the earlier ones are
    alone = cluster(("a", "home", NodeState.HEALTHY, False))
    assert storage_node(alone, app()).name == "a"


def made(kind, days, state="complete", tested=None):
    record = new_record(app())
    record.id = f"{days:012d}"
    record.kind, record.state = BackupKind(kind), state
    record.created_at = datetime(2026, 11, 30, tzinfo=UTC) - timedelta(days=days)
    if tested is not None:
        record.restore_test = RestoreTest(ok=tested, at=record.created_at, detail="boom")
    return record


def test_old_backups_go_but_manual_and_the_last_proven_one_stay():
    records = [
        made("scheduled", 1),
        made("scheduled", 2),
        made("scheduled", 3, tested=True),
        made("scheduled", 4),
        made("manual", 30),
        made("before-restore", 5),
        made("before-restore", 6),
        made("scheduled", 7, state="failed"),
    ]
    gone = {int(b.id) for b in expired(records, keep_scheduled=2)}
    assert gone == {4, 6, 7}


NIGHT = datetime(2026, 11, 30, 2, 0, tzinfo=UTC)  # 03:00 in Berlin
NOON = datetime(2026, 11, 30, 11, 0, tzinfo=UTC)


def plans(records, now, **changes):
    docs = [r.model_dump(mode="json") for r in records]
    found = planner.propose(
        [app(**changes).model_dump(mode="json")], docs, now, "Europe/Berlin", str
    )
    return [(p.steps[0].action if p.steps else "needs a person") for p in found]


def test_daily_backups_wait_for_the_night_unless_badly_overdue():
    assert plans([], NIGHT) == ["workload.backup"]
    assert plans([], NOON) == []
    old = made("scheduled", 0, tested=True)
    old.created_at = NIGHT - timedelta(hours=20)
    old.restore_test.at = old.created_at
    assert plans([old], NIGHT) == []
    old.created_at = NIGHT - timedelta(hours=23, minutes=40)
    assert plans([old], NIGHT) == ["workload.backup"]
    old.created_at = NOON - timedelta(days=3)
    assert plans([old], NOON) == ["workload.backup"]
    assert plans([], NOON, backup=BackupPolicy(every_hours=6).model_dump()) == ["workload.backup"]
    assert plans([], NIGHT, backup=BackupPolicy(enabled=False).model_dump()) == []
    assert plans([], NIGHT, environment="sandbox") == []


def test_a_failed_backup_is_not_retried_at_once_and_running_ones_are_left_alone():
    failed = made("scheduled", 0, state="failed")
    failed.created_at = NIGHT - timedelta(hours=1)
    assert plans([failed], NIGHT) == []
    failed.created_at = NIGHT - timedelta(hours=7)
    assert plans([failed], NIGHT) == ["workload.backup"]
    assert plans([made("manual", 0, state="running")], NIGHT) == []


def test_the_newest_backup_is_restore_tested_and_a_failed_test_needs_a_person():
    fresh = made("manual", 0)
    fresh.created_at = NOON - timedelta(hours=1)
    assert plans([fresh], NOON) == ["workload.verify_backup"]
    proven = made("scheduled", 2, tested=True)
    proven.restore_test.at = NOON - timedelta(days=2)
    assert plans([fresh, proven], NOON) == []  # tested two days ago, weekly is enough
    broken = made("manual", 0, tested=False)
    broken.created_at = NOON - timedelta(hours=1)
    assert plans([broken], NOON) == ["needs a person"]


# --- restoring ---------------------------------------------------------------------------------


def operations(log, store, source, storage, pull):
    async def write(command):
        return store.apply(command)

    hosts = {
        side.host_id: (
            side,
            Host(id=side.host_id, name=side.node_id, platform=Platform.LINUX, address=side.address),
        )
        for side in (source, storage)
    }
    return BackupOps(
        store=store,
        write=write,
        vault=Vault(store, DataKey.generate()),
        pull=pull,
        side=lambda h: hosts[h],
        restore_checks=lambda _w: None,
    )


def lab():
    store = cluster(
        ("a", "home", NodeState.HEALTHY, False), ("b", "home", NodeState.HEALTHY, False)
    )
    now = app()
    store.put("workload", now.id, now)
    then = app()
    then.services[1].image = "ghcr.io/acme/notes:2.0"
    record = new_record(then)
    record.state = "complete"
    record.volumes = [VolumeCopy(volume="opstend-notes-db", name="db")]
    store.put("backup", record.id, record)
    return store, record


async def test_restoring_saves_today_first_and_brings_back_the_old_version(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store, record = lab()
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))
    result = await ops.restore(record.id)
    safety = store.get("backup", result["safety_backup"])
    assert safety["kind"] == "before-restore" and safety["state"] == "complete"
    restored = store.get("workload", "notes")
    assert restored["state"] == "running"
    assert restored["services"][1]["image"] == "ghcr.io/acme/notes:2.0"
    assert "Restored to the backup" in restored["message"]
    # The image is downloaded before that already, while the application still runs.
    created = next(i for i, x in enumerate(log) if "podman create" in x and "notes:2.0" in x)
    assert at(log, f"into backup:notes/{safety['id']}/") < created
    assert created < at(log, f"copy backup:notes/{BID}/opstend-notes-db node-b->node-a")


def reading(store, record, action="workload.restore", state="running", job="j1"):
    """A job that reads from `record`, as the engine keeps it."""
    store.put(
        "job",
        job,
        {
            "id": job,
            "title": "Put Notes back",
            "category": "deploy",
            "target": "workload/notes",
            "state": state,
            "steps": [{"action": action, "params": {"backup": record.id}}],
        },
    )


def aged(store, record, kind, days):
    record.kind = BackupKind(kind)
    record.created_at = record.created_at - timedelta(days=days)
    store.put("backup", record.id, record)


async def test_the_backup_taken_before_a_restore_can_itself_be_restored(monkeypatch):
    """#933: the new safety backup must not clear away the one being restored."""
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store, record = lab()
    aged(store, record, "before-restore", 1)
    reading(store, record)
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))
    result = await ops.restore(record.id)
    assert store.get("backup", record.id) and store.get("backup", result["safety_backup"])
    assert store.get("workload", "notes")["state"] == "running"


async def test_what_a_job_reads_goes_with_the_next_clearing_after_the_job(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store, record = lab()
    aged(store, record, "before-restore", 1)
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))
    newer = await ops.backup("notes", "before-restore")
    assert store.get("backup", record.id) is None, "without a job only the newest stays"
    store.put("backup", record.id, record)
    reading(store, record)
    await ops.prune(ops.workload("notes"))
    assert store.get("backup", record.id)
    reading(store, record, state="failed")
    await ops.prune(ops.workload("notes"))
    assert [d["id"] for d in store.list("backup")] == [newer.id]


@pytest.mark.parametrize("state", ["awaiting_approval", "scheduled", "running", "verifying"])
async def test_a_copy_of_before_an_update_stays_while_a_job_waits_for_it(monkeypatch, state):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store, record = lab()
    aged(store, record, "before-update", 3)
    reading(store, record, state=state)
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))
    made = [await ops.backup("notes", "before-update") for _ in range(2)]
    assert store.get("backup", record.id), "two newer ones exist, the job still reads this one"
    assert all(store.get("backup", b.id) for b in made)


async def test_a_person_cannot_delete_what_a_job_reads_and_is_told_which(monkeypatch):
    log = []
    store, record = lab()
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))
    reading(store, record)
    reading(store, record, action="workload.delete_backup", job="j2")
    with pytest.raises(RuntimeError, match="Put Notes back"):
        await ops.delete(record.id)
    assert store.get("backup", record.id) and not [x for x in log if "backup-" in x]
    reading(store, record, state="cancelled")
    await ops.delete(record.id)  # its own deleting job does not hold it
    assert store.get("backup", record.id) is None


async def test_a_backup_that_cannot_be_read_leaves_the_application_as_it_is(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store, record = lab()
    record.format = backups.Format.RESTIC
    store.put("backup", record.id, record)
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))
    asked = []

    async def keeper(runner, op, key, **fields):
        asked.append((op, fields.get("backup")))
        if op == "open" and fields.get("backup") == record.id:
            raise RuntimeError("this backup is not on this machine")
        return {}

    async def no_new(*_args, **_kwargs):
        return None

    monkeypatch.setattr(backups, "store_call", keeper)
    monkeypatch.setattr(ops, "backup", no_new)
    with pytest.raises(RuntimeError, match="not on this machine"):
        await ops.restore(record.id)
    assert store.get("workload", "notes")["state"] == "running"
    assert not [x for x in log if "podman rm" in x or "volume rm" in x or "stop" in x]


async def test_data_that_is_gone_can_be_restored_without_a_safety_backup(monkeypatch):
    """A replaced disk or a rebuilt host: there is nothing left to save first."""
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store, record = lab()
    source, storage = sides(log, fail="volume exists")
    ops = operations(log, store, source, storage, puller(log))
    assert await ops.restore(record.id) == {"safety_backup": ""}
    assert [d["id"] for d in store.list("backup")] == [record.id]
    restored = store.get("workload", "notes")
    assert restored["state"] == "running" and restored["has_data"]
    assert at(log, f"copy backup:notes/{BID}/opstend-notes-db node-b->node-a") >= 0


async def test_a_failed_restore_onto_nothing_leaves_nothing_that_looks_like_data(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store, record = lab()
    source, storage = sides(log, fail="volume exists")
    ops = operations(log, store, source, storage, puller(log, fail_on=1))
    with pytest.raises(RuntimeError, match="Restoring failed"):
        await ops.restore(record.id)
    assert at(log, "podman volume rm -f opstend-notes-db") > at(log, "podman volume create")
    assert store.get("workload", "notes")["state"] == "failed"


async def test_a_failed_restore_goes_back_to_todays_data(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store, record = lab()
    source, storage = sides(log)
    # Passes 1 and 2 make the safety backup; the third copy is the restore itself.
    ops = operations(log, store, source, storage, puller(log, fail_on=3))
    with pytest.raises(RuntimeError, match="runs as before"):
        await ops.restore(record.id)
    after = store.get("workload", "notes")
    assert after["state"] == "running"
    assert after["services"][1]["image"] == "ghcr.io/acme/notes:2.1"
    safety = next(d for d in store.list("backup") if d["kind"] == "before-restore")
    assert any(
        f"copy backup:notes/{safety['id']}/opstend-notes-db node-b->node-a" in x for x in log
    )


def ended_at(log, commands, passes, **given):
    """Copies that work, until a person ends the job during one of them."""
    plain = puller(log, **given)
    done: list[int] = []

    async def pull(*args):
        done.append(1)
        if len(done) == passes:
            commands.stop = True
            raise asyncio.CancelledError
        return await plain(*args)

    return pull


class Counted(Machine):
    @inflight.counted
    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        return await super().run(argv, check=check, input_data=input_data, timeout=timeout, env=env)


async def test_a_backup_ended_while_the_application_is_stopped_starts_it_again(monkeypatch):
    log = []
    commands = inflight.Commands()
    source, storage = sides(log)
    source = Side(source.host_id, source.node_id, source.address, Counted(log, "a"))
    w = app()
    token = inflight.CURRENT.set(commands)
    try:
        with pytest.raises(asyncio.CancelledError):
            await backups.create(w, new_record(w), source, storage, ended_at(log, commands, 2))
    finally:
        inflight.CURRENT.reset(token)
    assert at(log, "podman stop") < at(log, "a: podman start notes-db")


def test_the_record_of_an_ended_backup_says_that_it_was_interrupted():
    from opstend.workloads import backup_ops

    assert str(backup_ops._reason(asyncio.CancelledError())) == "The backup was interrupted."


async def test_a_restore_ended_half_way_goes_back_to_todays_data(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store, record = lab()
    source, storage = sides(log)
    commands = inflight.Commands()
    ops = operations(log, store, source, storage, ended_at(log, commands, 3))
    token = inflight.CURRENT.set(commands)
    try:
        with pytest.raises(asyncio.CancelledError):
            await ops.restore(record.id)
    finally:
        inflight.CURRENT.reset(token)
    after = store.get("workload", "notes")
    assert after["state"] == "running"
    assert after["services"][1]["image"] == "ghcr.io/acme/notes:2.1"
    safety = next(d for d in store.list("backup") if d["kind"] == "before-restore")
    assert any(
        f"copy backup:notes/{safety['id']}/opstend-notes-db node-b->node-a" in x for x in log
    )


async def test_an_interrupted_backup_is_cleaned_up_and_the_application_started():
    log = []
    store, record = lab()
    half = record.model_copy(update={"id": "ffffffffffff", "state": "running"})
    store.put("backup", half.id, half)
    doc = store.get("workload", "notes") | {"state": "backing-up"}
    store.put("workload", "notes", doc)
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))
    await ops.recover({"workload/notes"})  # its job is still running: hands off
    assert store.get("backup", half.id)["state"] == "running"
    await ops.recover(set())
    assert store.get("backup", half.id)["state"] == "failed"
    assert store.get("workload", "notes")["state"] == "running"
    assert "a: podman start notes-web" in log


async def test_an_interrupted_backup_leaves_a_stopped_application_stopped():
    log = []
    store, _record = lab()
    doc = store.get("workload", "notes") | {"state": "backing-up", "keep_stopped": True}
    store.put("workload", "notes", doc)
    source, storage = sides(log)
    await operations(log, store, source, storage, puller(log)).recover(set())
    assert store.get("workload", "notes")["state"] == "stopped"
    assert not any("podman start" in x for x in log)


async def test_a_sandbox_on_a_lost_host_is_one_quiet_line_and_tried_again(caplog):
    """Seen in the lab right after a restore: the host of a sandbox is lost, and every
    round logged a whole traceback."""
    log = []
    store, _record = lab()
    sandbox = app().model_copy(update={"id": "sbx-notes", "host_id": "linux:gone"})
    doc = {"id": sandbox.id, "workload": "notes", "sandbox": sandbox.model_dump(mode="json")}
    store.put(backups.SANDBOX, sandbox.id, doc)
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))
    found = ops.side

    def lost(host):
        if host == "linux:gone":
            raise RuntimeError("This needs hosts that run OpsTend themselves (add them as hosts).")
        return found(host)

    ops.side = lost
    with caplog.at_level("WARNING", logger="opstend.backups"):
        for _ in range(3):
            await ops.recover(set())
    said = [r for r in caplog.records if "sbx-notes" in r.getMessage()]
    assert len(said) == 1 and said[0].exc_info is None, "one line, no traceback"
    assert "stays until its host can be reached" in said[0].getMessage()
    assert store.list(backups.SANDBOX), "kept, to be tried again"
    ops.side = found
    sandbox.host_id = "linux:a"
    store.put(backups.SANDBOX, sandbox.id, {**doc, "sandbox": sandbox.model_dump(mode="json")})
    await ops.recover(set())
    assert not store.list(backups.SANDBOX), "removed once its host is back"


# --- through the API (demo) ----------------------------------------------------------------


def test_back_up_test_and_delete_through_the_api():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        w = app(id="station", host_id=rt.fleet().hosts()[0].id)
        rt.store.put("workload", w.id, w)

        def act(**body):
            r = client.post("/api/workloads/station/actions", json=body)
            assert r.status_code == 200, r.text
            job = r.json()
            client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
            for _ in range(100):
                state = client.get(f"/api/jobs/{job['id']}").json()
                state = state.get("job", state)
                if state["state"] in ("succeeded", "failed", "rolled_back"):
                    assert state["state"] == "succeeded", state
                    return
                client.portal.call(asyncio.sleep, 0.05)
            raise AssertionError("job did not finish")

        act(action="backup")
        listed = client.get("/api/workloads/station/backups").json()
        assert listed["volumes"] == ["db"] and listed["backups"][0]["state"] == "complete"
        first = listed["backups"][0]["id"]
        assert "workload" not in listed["backups"][0]
        kept = rt.store.get("backup", first)
        copy = {"state": "copied", "tree": "9876" * 16, "damage": "untouched"}
        rt.store.put("backup", first, kept | {"outside": {"l1": copy}})
        shown = client.get("/api/workloads/station/backups").json()["backups"][0]["outside"]
        assert shown == {"l1": {"state": "copied", "damage": "untouched"}}
        rt.store.put("backup", first, kept)
        act(action="verify_backup", backup=first)
        assert client.get("/api/workloads/station/backups").json()["backups"][0]["restore_test"][
            "ok"
        ]
        r = client.put("/api/workloads/station/backup-policy", json={"every_hours": 168, "keep": 7})
        settled(client, r)
        assert rt.store.get("workload", "station")["backup"]["every_hours"] == 168
        assert (
            client.put("/api/workloads/station/backup-policy", json={"keep": 0}).status_code == 422
        )
        other = client.post(
            "/api/workloads/station/actions", json={"action": "restore", "backup": "nope"}
        )
        assert other.status_code == 404
        act(action="delete_backup", backup=first)
        assert not client.get("/api/workloads/station/backups").json()["backups"]


async def test_two_jobs_never_work_on_one_application_at_once():
    """Regression (found in the lab): an approved restore test and the automatic one ran in
    the same sandbox at the same time and removed each other's containers.
    """
    from opstend.core.jobs import FunctionAction, Job, JobState, Step

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    release, running, most = asyncio.Event(), set(), []

    async def slow(params, ctx):
        running.add(ctx.job.id)
        most.append(len(running))
        await release.wait()
        running.discard(ctx.job.id)
        return {}

    for name in ("test.data", "test.other"):
        rt.registry.register(FunctionAction(name, "x", describe=lambda p: "x", execute=slow))
    rt.raft.role = __import__("opstend.cluster.consensus", fromlist=["Role"]).Role.LEADER

    async def put(command):
        rt.store.apply(command)

    rt.engine._writer = put
    rt.store.put("service", "wl-notes", {"id": "wl-notes", "workload_id": "notes"})

    async def add(action, target, auto=False, **params):
        job = Job(
            title="t", category="x", target=target, steps=[Step(action=action, params=params)]
        )
        job = await rt.engine.preview(job, auto_approve=auto)
        if not auto:
            job = await rt.engine.approve(job.id, "admin", job.fingerprint)
        return job.id

    first = await add("test.data", "workload/notes", auto=True, workload="notes")
    same = await add("test.data", "workload/notes", workload="notes")
    repair = await add("test.other", "wl-notes", auto=True, service="wl-notes")
    other = await add("test.other", "workload/kuma", workload="kuma")
    await rt.dispatch()
    await rt.dispatch()
    await asyncio.sleep(0.05)
    states = {i: rt.engine.get(i).state for i in (first, same, repair, other)}
    # Only one on this application, and the unrelated one beside it. The one is what a person
    # approved, though the automation's job is older: a person does not queue behind it.
    assert states[same] != JobState.SCHEDULED and states[other] != JobState.SCHEDULED
    assert states[first] == JobState.SCHEDULED and states[repair] == JobState.SCHEDULED
    assert max(most) == 2
    release.set()
    for _ in range(50):
        await asyncio.sleep(0.02)
        await rt.dispatch()
        if all(rt.engine.get(i).state == JobState.SUCCEEDED for i in states):
            break
    assert all(rt.engine.get(i).state == JobState.SUCCEEDED for i in states)


def test_the_cause_is_quoted_not_what_followed_from_it():
    from opstend.workloads.backup_ops import telling_line

    logs = {
        "db": "starting\nPANIC:  could not locate a valid checkpoint record\nshutting down",
        "web": "dial tcp: lookup db: no such host",
    }
    assert telling_line(logs) == ("db", "PANIC:  could not locate a valid checkpoint record")
    assert telling_line({"db": "ready", "web": "error: boom"}) == ("web", "error: boom")
    assert telling_line({"db": "ready\nbye"}) == ("db", "bye") and telling_line({}) is None


async def test_every_node_shows_what_needs_a_person():
    """Regression (found in the lab): only the leader's page listed incidents."""
    from opstend.core.models import Severity
    from opstend.i18n import tr
    from opstend.selfmanage.reconciler import Incident

    leader = Runtime(Config(), demo=True, demo_delay=0.0)

    async def put(command):
        leader.store.apply(command)

    leader.write = put
    first = Incident("a", "workload/x", tr("Needs you."), "d", Severity.HIGH, "needs_operator")
    await leader._publish_incidents([first])
    since = leader.incidents[0]["since"]
    again = Incident("a", "workload/x", tr("Needs you."), "d", Severity.HIGH, "needs_operator")
    await leader._publish_incidents([again])
    assert leader.incidents[0]["since"] == since  # still the same problem since then
    follower = Runtime(Config(), demo=True, demo_delay=0.0)
    follower.store.set_meta("incidents", leader.store.meta("incidents"))
    from opstend import i18n

    shown = i18n.localize(follower.incidents, "de")
    assert (
        shown[0]["title"] == i18n.translate("Needs you.", "de")
        and shown[0]["state"] == "needs_operator"
    )
    await leader._publish_incidents([])
    assert leader.incidents == []


async def test_the_restore_test_is_not_held_back_by_the_backup_that_just_ran():
    """Regression (found in the lab): it showed up as "needs you" for ten minutes."""
    from opstend.core.audit import AuditLog
    from opstend.core.jobs import ActionRegistry, Engine, FunctionAction
    from opstend.core.policy import Governor, Policy
    from opstend.selfmanage.reconciler import Observations, Reconciler

    async def done(params, ctx):
        return {}

    registry = ActionRegistry()
    for name in ("workload.backup", "workload.verify_backup"):
        registry.register(FunctionAction(name, "backup", describe=lambda p: "x", execute=done))
    engine = Engine(Store(), AuditLog(), registry)
    reconciler = Reconciler(Governor(Policy()), engine)
    doc = app().model_dump(mode="json")
    first = await reconciler.act(reconciler.propose(Observations(workloads=[doc]), NIGHT), NIGHT)
    assert [i.state for i in first] == ["handling"]
    await engine.run_due()
    made_now = made("scheduled", 0)
    made_now.created_at = NIGHT
    seen = Observations(workloads=[doc], backups=[made_now.model_dump(mode="json")])
    later = NIGHT + timedelta(seconds=20)
    then = await reconciler.act(reconciler.propose(seen, later), later)
    assert [i.state for i in then] == ["handling"], then


def a_location(lid, kind="s3", **changes):
    from opstend.workloads.locations import Location

    targets = {
        "s3": {"kind": "s3", "endpoint": "https://198.51.100.7", "bucket": lid, "prefix": ""},
        "sftp": {"kind": "sftp", "host": "198.51.100.8", "user": "u", "path": f"/{lid}"},
        "rclone": {"type": "s3", "path": lid},
        "internxt": {"email": "me@example.com", "path": lid},
    }
    return Location(id=lid, name=f"Place {lid}", kind=kind, target=targets[kind], **changes)


def _night_scenarios():
    """Every backup proposal that can come up at night, with a fixed clock."""
    fresh = made("scheduled", 0)
    fresh.created_at = NIGHT - timedelta(hours=1)
    due = made("scheduled", 0)
    due.created_at = NIGHT - timedelta(hours=23, minutes=40)
    copied = made("scheduled", 0)
    copied.created_at = NIGHT - timedelta(hours=1)
    copied.restore_test = RestoreTest(ok=True, at=copied.created_at)
    not_copied = made("scheduled", 0)
    not_copied.created_at = NIGHT - timedelta(hours=1)
    not_copied.restore_test = RestoreTest(ok=True, at=not_copied.created_at)
    not_copied.outside = {"far": {"state": "failed", "at": NIGHT.isoformat(), "error": "boom"}}
    bad_test = made("scheduled", 0, tested=False)
    bad_test.restore_test.detail = ""
    bad_test.created_at = bad_test.restore_test.at = NIGHT - timedelta(hours=1)
    return {
        "no backup yet": ([], None),
        "last backup": ([due], None),
        "a restore test is due": ([fresh], None),
        "copy outside": ([copied], [("far", "Place far", {"node-b"})]),
        "the copy outside failed": ([not_copied], [("far", "Place far", {"node-b"})]),
        "the restore test failed": ([bad_test], None),
    }


@pytest.mark.parametrize("scenario", list(_night_scenarios()))
async def test_every_backup_proposal_of_the_night_is_told_in_every_language(scenario):
    """Regression (found in CI at night): the overview of the German web app said "no backup
    yet" in English, because the incident of a job already under way took the reason from the
    stored job as plain text and lost its template. The clock is fixed inside the night."""
    from opstend import i18n
    from opstend.core.audit import AuditLog
    from opstend.core.jobs import ActionRegistry, Engine, FunctionAction
    from opstend.core.policy import Governor, Policy
    from opstend.selfmanage.reconciler import Reconciler

    records, outside = _night_scenarios()[scenario]
    proposals = planner.propose(
        [app().model_dump(mode="json")],
        [r.model_dump(mode="json") for r in records],
        NIGHT,
        "Europe/Berlin",
        str,
        outside,
    )
    assert proposals, scenario

    async def done(params, ctx):
        return {}

    registry = ActionRegistry()
    for name in ("workload.backup", "workload.verify_backup", "workload.offsite_push"):
        registry.register(FunctionAction(name, "backup", describe=lambda p: "x", execute=done))
    engine = Engine(Store(), AuditLog(), registry)
    reconciler = Reconciler(Governor(Policy()), engine)
    # Asked twice: the second time the job exists, and the incident reads its stored reason.
    first = await reconciler.act(proposals, NIGHT)
    second = await reconciler.act(proposals, NIGHT)
    assert any(i.state == "handling" for i in second) or not any(p.steps for p in proposals)
    for incident in [*first, *second]:
        meta = i18n.capture({"title": incident.title, "detail": incident.detail})
        assert "title" in meta, (scenario, incident.state, str(incident.title))
        assert "detail" in meta, (scenario, incident.state, str(incident.detail))
        for field in meta:
            english = i18n.render(meta[field], "en")
            for lang in ("de", "es", "fr", "it"):
                assert i18n.render(meta[field], lang) != english, (lang, scenario, english)
        # What the web app gets: the text of the reader's language, whatever the node's.
        for lang in ("de", "es", "fr", "it"):
            shown = i18n.localize({"detail": str(incident.detail), "i18n": meta}, lang)
            assert shown["detail"] == i18n.render(meta["detail"], lang), (lang, scenario)


# --- restore tests and updates never overlap ------------------------------------------------
# Regression (found in the lab): a restore test that was due while the application was
# updated ran right after the image switch, on a backup that the update had removed or of
# the images before it, and showed up as a failure.


def _leader_with(store_docs=()):
    from opstend.cluster.consensus import Role

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.raft.role = Role.LEADER

    async def put(command):
        rt.store.apply(command)

    rt.engine._writer = put
    for kind, doc in store_docs:
        rt.store.put(kind, doc.id, doc)
    return rt


def _replace(rt, name, execute):
    from opstend.core.jobs import FunctionAction

    rt.registry._actions[name] = FunctionAction(name, "x", describe=lambda p: name, execute=execute)


async def _job(rt, action, by_person, **params):
    from opstend.core.jobs import Job, Step

    job = Job(title=action, category="x", target=f"workload/{params['workload']}",
              steps=[Step(action=action, params=params)])  # fmt: skip
    job = await rt.engine.preview(job, auto_approve=not by_person)
    if by_person:
        job = await rt.engine.approve(job.id, "admin", job.fingerprint)
    return job.id


async def _until_done(rt, *jobs):
    from opstend.core.jobs import TERMINAL

    for _ in range(100):
        await rt.dispatch()
        await asyncio.sleep(0.01)
        if all(rt.engine.get(j).state in TERMINAL for j in jobs):
            return
    raise AssertionError([rt.engine.get(j).state for j in jobs])


@pytest.mark.parametrize("update_removes_the_backup", [False, True])
async def test_a_restore_test_due_during_an_update_waits_and_is_skipped_not_failed(
    update_removes_the_backup,
):
    from opstend import i18n
    from opstend.core.jobs import JobState, StepState

    record = new_record(app())
    record.kind, record.state = BackupKind.SCHEDULED, "complete"
    rt = _leader_with([("workload", app()), ("backup", record)])
    log, release = [], asyncio.Event()
    ops = operations(log, rt.store, *sides(log), puller(log))

    async def update(params, ctx):
        log.append("update starts")
        await release.wait()
        doc = rt.store.get("workload", "notes")
        doc["services"][1]["image"] = "ghcr.io/acme/notes:2.2"  # the switch
        rt.store.put("workload", "notes", doc)
        if update_removes_the_backup:
            rt.store.delete("backup", record.id)
        log.append("update ends")
        return {}

    async def restore_test(params, ctx):
        log.append("restore test starts")
        return await ops.restore_test(params["workload"], params["backup"], params["scheduled"])

    _replace(rt, "workload.update", update)
    _replace(rt, "workload.verify_backup", restore_test)
    upd = await _job(rt, "workload.update", True, workload="notes", images={"web": "x:2.2"})
    # As the planner makes it (see selfmanage.backups): scheduled, by policy.
    test = await _job(rt, "workload.verify_backup", False, workload="notes",
                      backup=record.id, scheduled=True)  # fmt: skip
    await rt.dispatch()
    await rt.dispatch()
    await asyncio.sleep(0.02)
    assert rt.engine.get(test).state == JobState.SCHEDULED, "it waits for the update"
    assert log == ["update starts"]
    release.set()
    await _until_done(rt, upd, test)
    assert log == ["update starts", "update ends", "restore test starts"]
    done = rt.engine.get(test)
    assert done.state == JobState.SUCCEEDED and done.steps[0].state == StepState.SKIPPED
    said = (
        "Skipped: this backup was removed in the meantime."
        if update_removes_the_backup
        else "Skipped: the application was updated after this backup was made; its next "
        "backup is tested."
    )
    assert done.message == said and done.steps[0].output["skipped"] == said
    shown = i18n.localize(rt.store.get("job", test), "de")["message"]
    assert shown == i18n.translate(said, "de") != said, "kept as a template, shown translated"
    if not update_removes_the_backup:
        assert rt.store.get("backup", record.id)["restore_test"] is None, "nothing was tested"
    # Nothing ran in a sandbox: no container, no copy.
    assert not any(line.startswith(("a:", "b:", "copy")) for line in log)


async def test_an_update_waits_for_a_restore_test_that_runs():
    from opstend.core.jobs import JobState

    record = new_record(app())
    record.state = "complete"
    rt = _leader_with([("workload", app()), ("backup", record)])
    log, release = [], asyncio.Event()

    async def restore_test(params, ctx):
        log.append("restore test starts")
        await release.wait()
        log.append("restore test ends")
        return {"backup": params["backup"]}

    async def update(params, ctx):
        log.append("update starts")
        return {}

    _replace(rt, "workload.verify_backup", restore_test)
    _replace(rt, "workload.update", update)
    test = await _job(rt, "workload.verify_backup", False, workload="notes",
                      backup=record.id, scheduled=True)  # fmt: skip
    await rt.dispatch()
    await asyncio.sleep(0.02)
    upd = await _job(rt, "workload.update", True, workload="notes", images={"web": "x:2.2"})
    for _ in range(3):
        await rt.dispatch()
        await asyncio.sleep(0.01)
    assert rt.engine.get(upd).state == JobState.SCHEDULED, "it waits for the restore test"
    assert log == ["restore test starts"]
    release.set()
    await _until_done(rt, test, upd)
    assert log == ["restore test starts", "restore test ends", "update starts"]
    assert {rt.engine.get(j).state for j in (test, upd)} == {JobState.SUCCEEDED}


@pytest.mark.parametrize(
    ("state", "said"),
    [
        ("updating", "Skipped: the application was being updated."),
        ("moving", "Skipped: the application was being moved."),
        ("restoring", "Skipped: the application was being changed."),
        ("running", None),
    ],
)
async def test_a_restore_test_never_runs_into_a_change_of_the_application(state, said):
    """Also when jobs overlap after all (one of an earlier leader may still be at work)."""
    log = []
    store, record = lab()
    doc = store.get("workload", "notes")
    store.put("workload", "notes", {**doc, "state": state})
    ops = operations(log, store, *sides(log), puller(log))
    for scheduled in (True, False):
        assert ops.why_not_test("notes", record.id, scheduled) == (
            said
            if said or not scheduled
            else "Skipped: the application was updated after this backup was made; its next "
            "backup is tested."
        )
    if said:
        found = await ops.restore_test("notes", record.id, scheduled=False)
        assert found == {"backup": record.id, "skipped": said}
        assert not log, "nothing ran"


async def test_a_backup_a_person_wants_tested_is_tested_whatever_its_version():
    log = []
    store, record = lab()  # a backup of version 2.0; the application runs 2.1
    ops = operations(log, store, *sides(log), puller(log))
    assert ops.why_not_test("notes", record.id, scheduled=False) is None
    store.delete("backup", record.id)
    assert ops.why_not_test("notes", record.id, scheduled=True) == (
        "Skipped: this backup was removed in the meantime."
    )
    with pytest.raises(RuntimeError, match="no longer exists"):
        await ops.restore_test("notes", record.id, scheduled=False)
    store.put("backup", record.id, record)
    with pytest.raises(RuntimeError, match="another application"):
        await ops.restore_test("kuma", record.id, scheduled=False)


def test_the_scheduled_test_takes_the_newest_backup_of_the_application_as_it_runs():
    from opstend.selfmanage import backups as plan

    w = app()
    older = made("scheduled", 2)
    before_update = made("before-update", 0)  # an update's own copy, of today's images
    old_version = made("scheduled", 1)
    old_version.workload["services"][1]["image"] = "ghcr.io/acme/notes:2.0"
    docs = [r.model_dump(mode="json") for r in (before_update, old_version, older)]
    found = plan.propose([w.model_dump(mode="json")], docs, NOON, "Europe/Berlin", str)
    steps = [p.steps[0] for p in found if p.steps]
    assert [(s.action, s.params) for s in steps] == [
        ("workload.verify_backup", {"workload": "notes", "backup": older.id, "scheduled": True})
    ]
    # Only backups of other images or an update's own: none is due for a scheduled test.
    docs = [r.model_dump(mode="json") for r in (before_update, old_version)]
    assert plan.propose([w.model_dump(mode="json")], docs, NOON, "Europe/Berlin", str) == []


async def test_a_skipped_step_is_neither_read_back_nor_a_failure():
    from opstend.core.audit import AuditLog
    from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, Job, JobState, Step
    from opstend.i18n import tr

    read_back = []

    async def skip(params, ctx):
        return {"skipped": tr("Skipped: the application was being updated.")}

    async def check(params, ctx, result):
        read_back.append(params)
        return False

    registry = ActionRegistry()
    registry.register(FunctionAction("t.skip", "x", describe=lambda p: "x", execute=skip,
                                     check=check))  # fmt: skip
    audit = AuditLog()
    engine = Engine(Store(), audit, registry)
    job = await engine.preview(Job(title="t", category="x", target="workload/notes",
                                   steps=[Step(action="t.skip")]), auto_approve=True)  # fmt: skip
    job = await engine.run(job.id)
    assert job.state == JobState.SUCCEEDED and job.steps[0].state == "skipped"
    assert job.message == "Skipped: the application was being updated."
    assert job.i18n["message"]["t"] == "Skipped: the application was being updated."
    assert read_back == []


# --- copies to every storage location ---------------------------------------------------

STATE = "opstend-state-20261212T020000Z.opr"
NEW_REMOTE = "[opstend]\ntype = internxt\nemail = me@example.com\ntoken = NEW-TOKEN\n"


class Reaching(Machine):
    """The keeping host, which reaches the storage: answers `opstend offsite` as told.
    `answers[op]` is a list of (exit code, last stdout line) used up in order; anything
    else succeeds."""

    def __init__(self, log, answers=None):
        super().__init__(log, "b")
        self.sent, self.answers = [], answers or {}

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        if argv[1:] != ["offsite"]:
            return await super().run(argv, check=check, input_data=input_data, timeout=timeout)
        asked = json.loads(input_data)
        self.sent.append(asked)
        if self.answers.get(asked["op"]):
            code, out = self.answers[asked["op"]].pop(0)
        else:
            code, out = 0, {"snapshot": "ab12" * 16, "added_bytes": 5, "name": STATE}
        said = out.get("said", "the storage refused") if code else ""
        return Result(argv, code, json.dumps(out) + "\n", said)


async def storage_lab(*places, keep=None, **answers):
    """A complete backup on node b, and storage locations with sealed secrets; the
    first ones are the backup targets."""
    from opstend.workloads import locations

    log = []
    store, record = lab()
    keeper = Reaching(log, answers)
    source = Side("linux:a", "node-a", "10.0.0.1", Machine(log, "a"))
    ops = operations(log, store, source, Side("linux:b", "node-b", "10.0.0.2", keeper), puller(log))

    async def seal(sid, value):
        doc = ops.vault.seal(sid, value, label="test", owner="offsite")
        await ops.write({"op": "put", "kind": "secret", "id": sid, "data": doc})

    await seal("shared-password", "p" * 24)
    store.set_meta(locations.SHARED, "shared-password")
    for loc in places:
        given = {
            "s3": {"access_key": "AK", "secret_key": "SK"},
            "sftp": {"ssh_key": "KEY"},
            "rclone": {"remote": "[opstend]\ntype = s3\n"},
            "internxt": {"login": "internxt-login", "remote": "[opstend]\ntype = internxt\n"},
        }
        for name, value in given[loc.kind].items():  # fmt: skip
            sid = locations.secret_id(loc.id, name)
            await seal(sid, value)
            loc.secrets[name] = sid
        store.put(locations.KIND, loc.id, loc)
    rules = [{"location": loc.id, "keep": keep or {"daily": 3}} for loc in places]
    store.set_meta(locations.RULES, json.dumps({"backup": {"targets": rules}}))
    return store, record, ops, keeper


@pytest.mark.parametrize("lost", [False, True])
async def test_an_ended_copy_stays_ended_when_it_cannot_be_noted(monkeypatch, lost):
    """Leadership handed over just then: the job ends as ended, not with another error."""
    _store, _record, ops, _keeper = await storage_lab(a_location("l1"))

    async def ended(*_args, **_kwargs):
        raise asyncio.CancelledError

    async def save(_record):
        if lost:
            raise RuntimeError("not the leader any more")

    monkeypatch.setattr(ops, "storage_call", ended)
    monkeypatch.setattr(ops, "save", save)
    with pytest.raises(asyncio.CancelledError):
        await ops.push_outside(BID, "l1")


async def test_push_records_per_location():
    from opstend.workloads import locations

    one, two = a_location("l1"), a_location("l2", "sftp")
    store, record, ops, keeper = await storage_lab(one, two, push=[(0, {"snapshot": "s1" * 32})])
    # Copied before there were locations: the old shape belongs to the location it names.
    record.outside = {"state": "copied", "to": locations.describe(one), "snapshot": "old"}
    store.put("backup", record.id, record)
    done = await ops.push_outside(BID, "l2")
    assert done == {"snapshot": "s1" * 32, "added_bytes": 0}
    copied = store.get("backup", BID)["outside"]
    assert set(copied) == {"l1", "l2"}
    assert copied["l1"]["snapshot"] == "old", "the copy made before is kept"
    assert copied["l2"]["state"] == "copied" and copied["l2"]["snapshot"] == "s1" * 32
    pushed = keeper.sent[0]
    assert pushed["op"] == "push" and pushed["target"]["kind"] == "sftp"
    assert pushed["create"] is False, "only a check creates the repository, on one machine"
    assert pushed["secrets"] == {"password": "p" * 24, "ssh_key": "KEY"}, "the shared password"
    keeper.answers["push"] = [(1, {"refused": "missing"})]
    with pytest.raises(RuntimeError):
        await ops.push_outside(BID, "l1")
    copied = store.get("backup", BID)["outside"]
    assert copied["l1"]["state"] == "failed" and copied["l2"]["state"] == "copied"
    with pytest.raises(RuntimeError, match="no longer exists"):
        await ops.push_outside(BID, "gone")


async def test_append_only_location_is_not_thinned():
    kept, thinned = a_location("l1", append_only=True), a_location("l2")
    _store, _record, ops, keeper = await storage_lab(kept, thinned, keep={"daily": 3, "weekly": 2})
    await ops.push_outside(BID, "l1")
    assert [s["op"] for s in keeper.sent if s["op"] != "state"] == ["push"]
    keeper.sent.clear()
    await ops.push_outside(BID, "l2")
    forget = next(s for s in keeper.sent if s["op"] == "forget")
    assert forget["keep"] == {"daily": 3, "weekly": 2, "monthly": 6}, "the target's own keep"


async def test_the_state_copy_to_an_append_only_location_is_not_thinned():
    """Regression: the state copy always ran `forget --prune`, which an append-only
    REST server refuses, so the copy that had gone there was reported as failed."""
    from opstend.disaster import copies

    kept, thinned = a_location("l1", append_only=True), a_location("l2")
    store, _record, ops, keeper = await storage_lab(kept, thinned)
    store.set_meta(copies.LATEST, json.dumps({"name": STATE}))
    await ops.push_outside(BID, "l1")
    await ops.push_outside(BID, "l2")
    sent = [s for s in keeper.sent if s["op"] == "state"]
    assert [s["thin"] for s in sent] == [False, True]
    assert {s["create"] for s in sent} == {False}, "only a check creates the repository"
    told = json.loads(store.meta(copies.OUTSIDE))
    assert told["l1"]["state"] == "copied" and told["l2"]["state"] == "copied"


async def test_changed_remote_is_sealed_again_and_not_in_record(caplog):
    from opstend import actions
    from opstend.workloads import locations

    loc = a_location("l1", "rclone")
    rotated = NEW_REMOTE.replace("internxt", "s3")
    later = rotated.replace("NEW-TOKEN", "LATER-TOKEN")
    store, _record, ops, keeper = await storage_lab(
        loc, push=[(0, {"snapshot": "s1" * 32, "remote": rotated})],
        forget=[(1, {"refused": "", "remote": later})],
    )  # fmt: skip
    backend = actions.LiveBackend(store, {}, {}, {})
    backend.backup_ops = lambda: ops
    result = await backend.call(
        "workload.offsite_push", {"workload": "notes", "backup": BID, "location": "l1"}
    )
    assert "remote" not in result and "TOKEN" not in json.dumps(result)
    sid = locations.secret_id("l1", "remote")
    # Also kept when the next operation failed: rclone rotated it all the same.
    assert ops.vault.reveal(sid) == later
    retry = next(s for s in keeper.sent if s["op"] == "forget")
    assert retry["secrets"]["remote"] == rotated, "each operation starts from the newest"
    assert "TOKEN" not in json.dumps(store.get("backup", BID))
    assert "TOKEN" not in json.dumps(store.dump()), "sealed, never in the open"
    assert "TOKEN" not in caplog.text


async def test_internxt_signs_in_again_without_code():
    from opstend.workloads import locations

    loc = a_location("ix", "internxt")
    store, _record, ops, keeper = await storage_lab(
        loc, push=[(1, {"refused": "signin"})], **{"sign-in": [(0, {"remote": NEW_REMOTE})]}
    )
    await ops.push_outside(BID, "ix")
    assert [s["op"] for s in keeper.sent][:3] == ["push", "sign-in", "push"]
    signing = keeper.sent[1]
    assert (
        signing["target"]["email"] == "me@example.com" and signing["target"]["kind"] == "internxt"
    )
    assert signing["secrets"] == {"login": "internxt-login"}, "only the login, never a code"
    assert keeper.sent[2]["secrets"]["remote"] == NEW_REMOTE
    assert ops.vault.reveal(locations.secret_id("ix", "remote")) == NEW_REMOTE
    assert store.get("backup", BID)["outside"]["ix"]["state"] == "copied"
    assert not store.list(locations.SIGN_IN), "nobody needs to sign in"


@pytest.mark.parametrize("why", [(1, {"refused": "code"}), (1, {"refused": ""})])
async def test_internxt_code_needed_raises_decision(why):
    """A two-factor code, or a password that was changed: a person signs in again."""
    from opstend.workloads import locations

    loc, other = a_location("ix", "internxt"), a_location("l2")
    store, _record, ops, keeper = await storage_lab(
        loc, other, push=[(1, {"refused": "signin"}), (1, {"refused": "signin"})],
        **{"sign-in": [why]},
    )  # fmt: skip
    with pytest.raises(RuntimeError, match="signs in to Internxt again"):
        await ops.push_outside(BID, "ix")
    assert [d["id"] for d in store.list(locations.SIGN_IN)] == ["ix"]
    keeper.sent.clear()
    with pytest.raises(RuntimeError, match="signs in to Internxt again"):
        await ops.push_outside(BID, "ix")
    assert [s["op"] for s in keeper.sent] == ["push"], "not signed in again and again"
    await ops.push_outside(BID, "l2")  # the other targets go on
    assert store.get("backup", BID)["outside"]["l2"]["state"] == "copied"
    rt = _leader_with()
    for kind in (locations.KIND, locations.SIGN_IN):
        for doc in store.list(kind):
            rt.store.put(kind, doc["id"], doc)
    found = rt._storage_incidents()
    assert [(i.id, i.title, i.state) for i in found] == [
        ("storage-sign-in:ix", "Sign in to Internxt again", "needs_operator")
    ]
    assert "Place ix" in found[0].detail
    # Signed in again (by a person): the next operation works and the decision goes.
    await ops.push_outside(BID, "ix")
    assert store.get("backup", BID)["outside"]["ix"]["state"] == "copied"
    assert not store.list(locations.SIGN_IN)


async def test_old_job_without_location_uses_first_target():
    from opstend import actions
    from opstend.workloads.locations import secret_id

    store, record, ops, keeper = await storage_lab(a_location("l1"), a_location("l2"))
    backend = actions.LiveBackend(store, {}, {}, {})
    backend.backup_ops = lambda: ops
    await backend.call("workload.offsite_push", {"workload": "notes", "backup": BID})
    assert set(store.get("backup", BID)["outside"]) == {"l1"}
    assert keeper.sent[0]["target"]["bucket"] == "l1"
    keeper.sent.clear()
    keeper.answers["fetch"] = [
        (0, {"snapshot": "ab12" * 16, "workload": "notes", "backup": BID, "stored_as": into,
             "record": record.model_dump(mode="json")})
        for into in ("x" * 12, "y" * 12)
    ]  # fmt: skip
    store.delete("backup", BID)
    fetch = {"workload": "notes", "snapshot": "ab12ab12", "node": "node-b"}
    await backend.call("workload.offsite_fetch", fetch)
    assert keeper.sent[0]["target"]["bucket"] == "l1"
    assert set(store.get("backup", "x" * 12)["outside"]) == {"l1"}
    await backend.call("workload.offsite_fetch", {**fetch, "location": "l2"})
    assert keeper.sent[-1]["target"]["bucket"] == "l2"
    # What the preview says, and what makes it stale.
    store.put("backup", record.id, record)
    describe = actions.descriptions(store)["workload.offsite_push"][1]
    when = record.created_at.strftime("%Y-%m-%d %H:%M")
    assert describe({"workload": "notes", "backup": BID}) == (
        f"Copy the backup of Notes from {when} to Place l1"
    )
    assert describe({"workload": "notes", "backup": BID, "location": "l2"}).endswith("Place l2")
    facts = actions.FACTS["workload.offsite_push"]
    old = {"workload": "notes", "backup": BID}
    assert facts(old, store) == actions._backup_facts(old, store), "old jobs stay approved"
    assert facts({**old, "location": "l1"}, store) != facts({**old, "location": "l2"}, store)
    assert secret_id("l1", "x") == "storage:l1:x"


@pytest.mark.parametrize("kind", ["internxt", "s3"])
async def test_two_pushes_to_internxt_do_not_run_together(kind):
    """Internxt rotates its token with every call: one operation per location at a
    time, fleet-wide. Other locations take two copies side by side."""
    from opstend.core.jobs import JobState
    from opstend.workloads import locations

    rt = _leader_with([("workload", app()), ("workload", app(id="wiki", name="Wiki"))])
    loc = a_location("ix", kind)
    rt.store.put(locations.KIND, loc.id, loc)
    rules = {"backup": {"targets": [{"location": "ix"}]}}
    rt.store.set_meta(locations.RULES, json.dumps(rules))
    release, running, most = asyncio.Event(), set(), []

    async def push(params, ctx):
        running.add(ctx.job.id)
        most.append(len(running))
        await release.wait()
        running.discard(ctx.job.id)
        return {}

    _replace(rt, "workload.offsite_push", push)
    one = await _job(rt, "workload.offsite_push", False, workload="notes", backup="b1",
                     location="ix")  # fmt: skip
    # An old job without a location goes to the first target, in the same lane.
    two = await _job(rt, "workload.offsite_push", False, workload="wiki", backup="b2")
    for _ in range(3):
        await rt.dispatch()
        await asyncio.sleep(0.01)
    assert max(most) == (1 if kind == "internxt" else 2)
    release.set()
    await _until_done(rt, one, two)
    assert {rt.engine.get(j).state for j in (one, two)} == {JobState.SUCCEEDED}


async def test_a_job_waits_while_the_web_app_holds_the_lease_of_its_location():
    """A test or sign-in of the web app, on any controller, holds the lease of an
    Internxt location in the replicated store: the leader starts no job there meanwhile."""
    from opstend.core.jobs import JobState
    from opstend.workloads import locations

    rt = _leader_with([("workload", app())])
    loc = a_location("ix", "internxt")
    rt.store.put(locations.KIND, loc.id, loc)

    async def write(command):
        return rt.store.apply(command)

    assert await locations.take_lane(rt.store, write, "ix", "a-request-elsewhere")
    ran = []

    async def push(params, ctx):
        ran.append(ctx.job.id)
        return {}

    _replace(rt, "workload.offsite_push", push)
    job = await _job(rt, "workload.offsite_push", False, workload="notes", backup="b1",
                     location="ix")  # fmt: skip
    for _ in range(3):
        await rt.dispatch()
        await asyncio.sleep(0.01)
    assert ran == [] and rt.engine.get(job).state != JobState.SUCCEEDED
    await locations.give_back_lane(rt.store, write, "ix", "a-request-elsewhere")
    await _until_done(rt, job)
    assert ran == [job]


async def test_operations_on_an_exclusive_location_take_turns_across_controllers(monkeypatch):
    """Two controllers (two `BackupOps` on the same replicated store) never run an
    operation on one Internxt location at the same time; the lease is given back after."""
    from opstend.workloads import backup_ops, locations

    loc = a_location("ix", "internxt")
    store, _record, ops, _keeper = await storage_lab(loc)
    other = backup_ops.BackupOps(store=store, write=ops.write, vault=ops.vault, pull=None,
                                 side=None, restore_checks=None)  # fmt: skip
    running, most, holders = 0, [], []

    class Slow:
        async def run(self, argv, input_data=None, **kw):
            nonlocal running
            running += 1
            most.append(running)
            holders.append(store.get(locations.LANE, "ix")["holder"])
            await asyncio.sleep(0.02)
            running -= 1
            return Result(argv, 0, json.dumps({"copies": []}) + "\n", "")

    monkeypatch.setattr(backup_ops, "LANE_POLL", 0.005)
    await asyncio.gather(*(o.storage_call(Slow(), loc, "list") for o in (ops, other, ops, other)))
    assert max(most) == 1 and len(set(holders)) == 4
    assert not locations.lane_taken(store, "ix"), "given back"
    # Another kind takes no lease.
    s3 = a_location("s3", "s3")
    store.put(locations.KIND, s3.id, s3)
    await ops.storage_call(Slow(), s3, "list")
    assert store.get(locations.LANE, "s3") is None
    # Waiting has an end: a lease held elsewhere makes the operation say so.
    assert await locations.take_lane(store, ops.write, "ix", "elsewhere")
    ops.lane_patience = 0.0
    with pytest.raises(locations.Busy, match="Another operation"):
        await ops.storage_call(Slow(), loc, "list")
    # A lease that ran out (its holder is gone) is taken over.
    later = datetime.now(UTC) + locations.LANE_TTL * 2
    assert await locations.take_lane(store, ops.write, "ix", "next", now=later)


async def test_a_rotated_token_never_goes_back_over_a_newer_sign_in():
    """A push that ends after a sign-in brings back the token it rotated from the older
    sign-in: the newer sign-in stays sealed."""
    from opstend.workloads import locations

    loc = a_location("ix", "internxt")
    _store, _record, ops, _keeper = await storage_lab(loc)
    sid = locations.secret_id("ix", "remote")
    signed_in = "[opstend]\ntype = internxt\ntoken = SIGNED-IN-MEANWHILE\n"

    class SignInMeanwhile:
        async def run(self, argv, input_data=None, **kw):
            # A sign-in on another controller seals its remote while this call runs.
            doc = ops.vault.seal(sid, signed_in, label="test", owner="offsite")
            await ops.write({"op": "put", "kind": "secret", "id": sid, "data": doc})
            said = {"copies": [], "remote": "[opstend]\ntype = internxt\ntoken = OLDER\n"}
            return Result(argv, 0, json.dumps(said) + "\n", "")

    await ops.storage_call(SignInMeanwhile(), loc, "list")
    assert ops.vault.reveal(sid) == signed_in
    # Without anything in between, the rotated one is kept as before.
    await ops.storage_call(
        Reaching([], {"list": [(0, {"copies": [], "remote": NEW_REMOTE})]}), loc, "list"
    )
    assert ops.vault.reveal(sid) == NEW_REMOTE


def test_offsite_answers_as_before_after_migration():
    """An update from a fleet with the single storage: what was copied there before
    counts for the location it became, and `GET /api/offsite` keeps its answer."""
    from opstend.workloads import locations

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.store.replace_kind(locations.KIND, {})  # the demo's own locations are not the fleet tested
    rt.store.set_meta(locations.RULES, "")
    target = {"kind": "s3", "endpoint": "https://198.51.100.7", "bucket": "copies"}
    old = {"target": target, "secrets": {}, "keep": {"daily": 2}, "set_at": "2026-12-01"}
    rt.store.set_meta("offsite", json.dumps(old))
    for op in locations.migration(rt.store):
        rt.store.apply(op)
    [(loc, _keep)] = locations.targets(rt.store)
    for name, copied in (
        ("notes", {"state": "copied", "to": locations.describe(loc), "at": "2026-12-01"}),
        ("wiki", {loc.id: {"state": "copied", "at": "2026-12-12"}}),
        ("chat", {loc.id: {"state": "failed", "at": "2026-12-12", "error": "no route"}}),
    ):
        w = app(id=name, name=name.title())
        rt.store.put("workload", w.id, w)
        record = new_record(w).model_copy(update={"id": f"{name:0<12}", "state": "complete"})
        record.outside = copied
        rt.store.put("backup", record.id, record)
    with TestClient(build_app(rt)) as client:
        client.get("/api/session")
        answer = client.get("/api/offsite").json()
    assert answer["configured"]["where"] == "https://198.51.100.7/copies"
    rows = {r["workload"]: r for r in answer["applications"]}
    assert [rows[n]["outside"] for n in ("notes", "wiki", "chat")] == ["copied", "copied", "failed"]
    assert rows["chat"]["error"] == "no route"


async def test_a_remote_in_a_failed_answer_never_reaches_an_error():
    from opstend.workloads import outside

    class Quiet:
        def __init__(self, kind):
            self.kind = kind

        async def run(self, argv, **kw):
            said = {"refused": self.kind, "remote": "[opstend]\ntype = s3\ntoken = T\n"}
            return Result(argv, 1, json.dumps(said) + "\n", "")

    for kind in ("", "signin"):
        with pytest.raises(outside.Failed) as failed:
            await outside.call(Quiet(kind), b"{}\n")
        assert failed.value.remote.endswith("token = T\n"), "kept for sealing"
        assert "token" not in str(failed.value) and "opstend" not in str(failed.value)


async def test_a_pushed_copy_is_not_proposed_again():
    """Regression (review): the planner read only the shape from before locations, so a
    copy made per location looked missing and was uploaded again every round."""
    from opstend.workloads import locations

    loc = a_location("l1")
    store, _record, ops, keeper = await storage_lab(loc)
    await ops.push_outside(BID, "l1")
    w = store.get("workload", "notes")
    first = locations.chosen(store, None)
    legacy = (first.id, locations.describe(first))

    def copies(now):
        found = planner.propose(
            [w], store.list("backup"), now, "UTC", str, [(first.id, first.name, {"node-b"})], legacy
        )
        return [p for p in found if p.key.startswith("offsite:")]

    now = datetime.now(UTC)
    assert copies(now) == [], "copied: nothing to do"
    keeper.answers["push"] = [(1, {"refused": "missing"})]
    with pytest.raises(RuntimeError):
        await ops.push_outside(BID, "l1")
    waiting = copies(now)
    assert [p.steps for p in waiting] == [[]], "failed a moment ago: not tried again yet"
    [again] = copies(now + planner.RETRY + timedelta(minutes=1))
    assert again.steps[0].action == "workload.offsite_push"


async def test_a_failed_automatic_sign_in_keeps_the_rotated_remote():
    from opstend.workloads import locations

    rotated = NEW_REMOTE.replace("NEW-TOKEN", "ROTATED")
    store, _record, ops, _keeper = await storage_lab(
        a_location("ix", "internxt"), push=[(1, {"refused": "signin"})],
        **{"sign-in": [(1, {"refused": "code", "remote": rotated})]},
    )  # fmt: skip
    with pytest.raises(RuntimeError, match="signs in to Internxt again"):
        await ops.push_outside(BID, "ix")
    assert ops.vault.reveal(locations.secret_id("ix", "remote")) == rotated
    assert [d["id"] for d in store.list(locations.SIGN_IN)] == ["ix"]


@pytest.mark.parametrize("kind", ["signin", "code"])
async def test_signed_in_but_still_refused_asks_a_person(kind):
    from opstend.workloads import locations

    store, _record, ops, keeper = await storage_lab(
        a_location("ix", "internxt"), push=[(1, {"refused": "signin"}), (1, {"refused": kind})],
        **{"sign-in": [(0, {"remote": NEW_REMOTE})]},
    )  # fmt: skip
    with pytest.raises(RuntimeError, match="signs in to Internxt again"):
        await ops.push_outside(BID, "ix")
    assert [s["op"] for s in keeper.sent] == ["push", "sign-in", "push"], "signed in once"
    assert [d["id"] for d in store.list(locations.SIGN_IN)] == ["ix"]


def test_a_location_that_is_not_text_never_breaks_dispatch():
    from opstend.workloads import locations

    store = Store()
    loc = a_location("ix", "internxt")
    store.put(locations.KIND, loc.id, loc)
    store.set_meta(locations.RULES, json.dumps({"backup": {"targets": [{"location": "ix"}]}}))
    assert locations.lane(store, "storage.check", {"location": "ix"}) == "storage:ix"
    for odd in (5, ["ix"], {"id": "ix"}, None, ""):
        assert locations.lane(store, "storage.check", {"location": odd}) is None
        assert locations.lane(store, "workload.offsite_push", {"location": odd}) == "storage:ix"
    assert locations.lane(store, "workload.backup", {"workload": "notes"}) is None


# --- one proposal per application and storage location --------------------------------------


def copy_planning(places, records, now=NIGHT, **changes):
    """Proposals for copies only; `places` are (id, nodes that may copy and reach it)."""
    found = planner.propose(
        [app(**changes).model_dump(mode="json")],
        [r.model_dump(mode="json") for r in records],
        now,
        "UTC",
        str,
        [(lid, f"Place {lid}", nodes) for lid, nodes in places],
    )
    return [p for p in found if p.key.startswith(("copy:", "offsite:"))]


def stored(**outside):
    record = made("scheduled", 0)
    record.created_at = NIGHT - timedelta(hours=1)
    record.restore_test = RestoreTest(ok=True, at=record.created_at)
    record.outside = outside
    return record


def test_one_proposal_per_target():
    found = copy_planning([("l1", {"node-b"}), ("l2", {"node-b"})], [stored()])
    assert [p.key for p in found] == ["copy:notes:l1", "copy:notes:l2"]
    assert [p.steps[0].params["location"] for p in found] == ["l1", "l2"]
    assert all(p.steps[0].params["workload"] == "notes" for p in found)
    assert len({p.budget for p in found}) == 2, "each has its own budget"


def test_failed_target_retries_alone():
    hour_ago = (NIGHT - timedelta(hours=1)).isoformat()
    record = stored(l1={"state": "failed", "at": hour_ago, "error": "NAS is off"})
    found = copy_planning([("l1", {"node-b"}), ("l2", {"node-b"})], [record])
    [waiting, going] = found
    assert (waiting.key, waiting.steps) == ("copy:notes:l1", [])
    assert waiting.reason == "Copying it outside the fleet failed. Details: NAS is off"
    assert (going.key, going.steps[0].params["location"]) == ("copy:notes:l2", "l2")
    later = copy_planning([("l1", {"node-b"}), ("l2", {"node-b"})], [record], NIGHT + planner.RETRY)
    assert [p.steps[0].params["location"] for p in later] == ["l1", "l2"]


def test_policy_none_and_subset():
    places = [("l1", {"node-b"}), ("l2", {"node-b"}), ("l3", {"node-b"})]
    records = [stored()]
    none = BackupPolicy(outside="none").model_dump()
    assert copy_planning(places, records, backup=none) == []
    some = BackupPolicy(outside=["l3", "l1"]).model_dump()
    found = copy_planning(places, records, backup=some)
    assert [p.steps[0].params["location"] for p in found] == ["l1", "l3"]
    assert BackupPolicy().outside == "all"
    assert BackupPolicy.model_validate({"enabled": True}).outside == "all", "old workloads"
    for bad in (["../x"], [""], [5], "some", ["a b"], ["x" * 65]):
        with pytest.raises(ValueError):
            BackupPolicy(outside=bad)


def test_migrated_copy_is_not_proposed_again():
    from opstend.workloads import locations

    loc = a_location("l1")
    old = {"state": "copied", "to": locations.describe(loc), "at": NIGHT.isoformat()}
    record = stored()
    record.outside = old
    found = planner.propose(
        [app().model_dump(mode="json")], [record.model_dump(mode="json")], NIGHT, "UTC", str,
        [("l1", "Place l1", {"node-b"}), ("l2", "Place l2", {"node-b"})],
        (loc.id, locations.describe(loc)),
    )  # fmt: skip
    assert [p.key for p in found if p.key.startswith("copy:")] == ["copy:notes:l2"]


def test_the_migrated_location_keeps_its_key_across_the_update():
    from opstend.workloads import locations

    loc = a_location("l1")
    record = stored()
    hour_ago = (NIGHT - timedelta(hours=1)).isoformat()
    legacy = (loc.id, locations.describe(loc))

    def keys(outside):
        record.outside = outside
        found = planner.propose(
            [app().model_dump(mode="json")], [record.model_dump(mode="json")], NIGHT, "UTC", str,
            [("l1", "Place l1", {"node-b"}), ("l2", "Place l2", {"node-b"})], legacy,
        )  # fmt: skip
        return [p.key for p in found if p.key.startswith(("copy:", "offsite:"))]

    pending = keys({})
    assert pending[0].startswith(f"offsite:{record.id}:") and pending[1] == "copy:notes:l2"
    failed = keys({"l1": {"state": "failed", "at": hour_ago, "error": "x"}})
    assert failed == ["offsite:notes", "copy:notes:l2"]


def test_placement_prefers_node_reaching_all_targets():
    from opstend.workloads import locations

    store = cluster(("a", "home", NodeState.HEALTHY, False), ("b", "home", NodeState.HEALTHY, False),
                    ("c", "home", NodeState.HEALTHY, False), ("d", "home", NodeState.HEALTHY, False))  # fmt: skip
    w = app()
    store.put("workload", w.id, w)
    for lid, seen in (("l1", ["node-b", "node-c"]), ("l2", ["node-c"])):
        place = a_location(lid, checked={"reachable_from": seen})
        store.put(locations.KIND, lid, place)
    store.set_meta(
        locations.RULES,
        json.dumps({"backup": {"targets": [{"location": "l1"}, {"location": "l2"}]}}),
    )
    assert storage_node(store, w).name == "c", "only c reaches both"
    only_l1 = app(backup=BackupPolicy(outside=["l1"]).model_dump())
    assert storage_node(store, only_l1).name == "b", "the rule decides which must be reached"
    none = app(backup=BackupPolicy(outside="none").model_dump())
    assert storage_node(store, none).name == "b", "nothing to reach: the usual order"


def test_unreached_means_unknown_until_a_check_says_so():
    from opstend.workloads import locations

    assert locations.reaches(a_location("l1"), "node-x"), "not checked yet: every node counts"
    assert not locations.reaches(a_location("l1", checked={"reachable_from": []}), "node-x")


def test_unreachable_target_is_reported():
    found = copy_planning([("l1", {"node-b"}), ("l2", set())], [stored()])
    by_key = {p.key: p for p in found}
    assert by_key["copy:notes:l1"].steps
    insight = by_key["copy:notes:l2"]
    assert insight.steps == [] and "Place l2" in insight.title + insight.reason
    assert (
        copy_planning([("l2", set())], [stored()], backup=BackupPolicy(outside="none").model_dump())
        == []
    )
    assert copy_planning([("l2", set())], [stored(l2={"state": "copied", "at": "x"})]) == []


@pytest.mark.parametrize("scenario", ["unreachable"])
def test_unreachable_text_is_told_in_every_language(scenario):
    from opstend import i18n

    [p] = copy_planning([("l2", set())], [stored()])
    for field in (p.title, p.reason):
        meta = i18n.capture({"x": field})
        english = i18n.render(meta["x"], "en")
        for lang in ("de", "es", "fr", "it"):
            assert i18n.render(meta["x"], lang) != english, (lang, english)


async def _lane_lab(monkeypatch, write_hook):
    """An Internxt location and `BackupOps` whose writes pass `write_hook(command,
    apply)`; the lease is renewed every 10 ms."""
    from opstend.workloads import backup_ops, locations

    loc = a_location("ix", "internxt")
    store, _record, ops, _keeper = await storage_lab(loc)
    monkeypatch.setattr(locations, "LANE_TTL", timedelta(seconds=0.03))

    async def write(command):
        return await write_hook(command, store.apply)

    lab = backup_ops.BackupOps(store=store, write=write, vault=ops.vault, pull=None,
                               side=None, restore_checks=None)  # fmt: skip
    return store, loc, lab


def _renewal(command, holder=None):
    from opstend.workloads import locations

    data = command.get("data") or {}
    return (
        command.get("kind") == locations.LANE
        and bool(data.get("holder"))
        and (holder is None or data["holder"] == holder)
    )


async def test_a_lost_answer_does_not_end_the_renewal_of_the_lease(monkeypatch):
    """N2: a renewal whose write went through but whose answer was lost (a retried
    write refused by its own version) goes on renewing while the store names this
    holder."""
    from opstend.workloads import locations

    renewals = []

    async def hook(command, apply):
        result = apply(command)
        if _renewal(command):
            renewals.append((command["data"]["holder"], result))
            if len(renewals) == 2:  # the second write (the first renewal): answer lost
                return 0
        return result

    store, loc, lab = await _lane_lab(monkeypatch, hook)
    async with lab.one_at_a_time(loc):
        for _ in range(500):
            if len(renewals) >= 4:
                break
            await asyncio.sleep(0.01)
        assert locations.lane_taken(store, "ix")
    assert len(renewals) >= 4, "still renewed after the lost answer"
    assert store.get(locations.LANE, "ix")["holder"] == ""


async def test_an_operation_says_so_when_another_took_its_lease(monkeypatch, caplog):
    """N2: when another holder has the lease, the renewal stops and the operation logs,
    when it ends, that it ran on without it; the other's lease stays."""
    from opstend.workloads import locations

    async def hook(command, apply):
        return apply(command)

    store, loc, lab = await _lane_lab(monkeypatch, hook)
    async with lab.one_at_a_time(loc):
        doc = store.get(locations.LANE, "ix")
        store.put(locations.LANE, "ix", {**doc, "holder": "someone-else"})
        for _ in range(500):
            if "took the lease of ix" in caplog.text:
                break
            await asyncio.sleep(0.01)
    assert "took the lease of ix" in caplog.text and "ran on after another" in caplog.text
    assert store.get(locations.LANE, "ix")["holder"] == "someone-else"


async def test_a_late_renewal_does_not_keep_the_lease(monkeypatch):
    """N3: a renewal already in the cluster's log when the operation ends is applied
    after the give-back read the version, so the give-back's first write is refused;
    the renewal is awaited and the give-back tried again, and the lease is free."""
    from opstend.workloads import locations

    log_order = asyncio.Lock()  # entries are applied in the order they were proposed
    renewing = asyncio.Event()
    renewals = 0

    async def hook(command, apply):
        nonlocal renewals
        slow = _renewal(command) and renewals >= 1  # not the take, a renewal
        if _renewal(command):
            renewals += 1

        async def commit():
            async with log_order:
                if slow:
                    renewing.set()
                    await asyncio.sleep(0.02)
                return apply(command)

        # The log applies the entry even when the one who proposed it stops waiting.
        return await asyncio.shield(asyncio.ensure_future(commit()))

    store, loc, lab = await _lane_lab(monkeypatch, hook)
    async with lab.one_at_a_time(loc):
        await renewing.wait()
    await asyncio.sleep(0.03)
    assert store.get(locations.LANE, "ix")["holder"] == "", "given back"


async def test_a_renewal_after_the_location_was_removed_leaves_no_lease(monkeypatch):
    """N4: a location removed while an operation on it runs: neither the renewal nor
    the give-back writes its lease again."""
    from opstend.workloads import locations

    async def hook(command, apply):
        return apply(command)

    store, loc, lab = await _lane_lab(monkeypatch, hook)
    tries, take = [], locations.take_lane

    async def counted(*a, **k):
        tries.append(k.get("renew"))
        return await take(*a, **k)

    monkeypatch.setattr(locations, "take_lane", counted)
    async with lab.one_at_a_time(loc):
        store.delete(locations.LANE, "ix")  # `api.storage.forget`
        store.delete(locations.KIND, "ix")
        tries.clear()
        for _ in range(500):
            if tries.count(True) >= 2:
                break
            await asyncio.sleep(0.01)
    assert tries.count(True) >= 1, "a renewal was tried after the removal"
    assert store.get(locations.LANE, "ix") is None


def test_a_public_entry_is_backed_up_at_once_after_it_got_a_certificate():
    """A replacement host can only use the certificates (and the account at the authority)
    that a backup holds; waiting for the night would lose a day of them."""
    docs = [app().model_dump(mode="json")]
    changed = NOON - timedelta(minutes=5)

    def due(records, changes=None):
        found = planner.propose(
            docs,
            [r.model_dump(mode="json") for r in records],
            NOON,
            "Europe/Berlin",
            str,
            data_changed=changes if changes is not None else {"notes": changed},
        )
        return [
            p.steps[0].action for p in found if p.steps and p.steps[0].action == "workload.backup"
        ]

    assert due([]) == ["workload.backup"], "none yet: now, not at night"
    older = made("scheduled", 0)
    older.created_at = NOON - timedelta(hours=2)
    assert due([older]) == ["workload.backup"]
    newer = made("scheduled", 0)
    newer.created_at = NOON - timedelta(minutes=1)
    assert due([newer]) == [], "the backup holds the certificate already"
    assert due([], {"other": changed}) == [], "other applications keep waiting for the night"


async def test_stop_order_kept(monkeypatch):
    """Entry points first, one at a time through the backend, the proxy last."""
    from opstend.workloads.backends.podman import PodmanBackend

    stopped = []
    original = PodmanBackend.stop

    async def stop(self, runner, names, **kw):
        stopped.append((list(names), kw.get("grace")))
        await original(self, runner, names, **kw)

    monkeypatch.setattr(PodmanBackend, "stop", stop)
    log: list[str] = []
    machine = Machine(log, "a")
    await backups._stop(machine, app(), ["x-egress", "x-db", "x-web"])
    assert stopped == [(["x-web"], 30), (["x-db"], 30), (["x-egress"], 30)]
    assert [x for x in log if "podman stop" in x] == [
        "a: podman stop --time 30 x-web",
        "a: podman stop --time 30 x-db",
        "a: podman stop --time 0 x-egress",  # it never ends by itself and keeps no data
    ]


async def test_an_unknown_state_is_not_stopped():
    """When Podman cannot say (the agent's timeout, 124), the application is not taken
    for stopped: a backup would copy volumes that are still being written."""

    class Busy(Machine):
        async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
            if argv[:2] == ["podman", "inspect"]:
                self.log.append(f"{self.name}: inspect timeout={timeout}")
                return Result(argv, 124, "", "timed out")
            return await super().run(argv, check=check, input_data=input_data, timeout=timeout)

    log: list[str] = []
    with pytest.raises(RuntimeError):
        await backups._stop(Busy(log, "a"), app(), ["x-egress", "x-web"])
    assert "a: inspect timeout=120" in log, "as long as before the runtime interface"


# --- a backup that stayed on the application's own host (#856) ------------------------------

AWAY = "because no other host can take it right now"
ALONE = "because there is no second host"


@pytest.mark.parametrize(
    "others, said",
    [
        ([("b", "home", NodeState.DOWN, False)], AWAY),
        ([], ALONE),
        ([("b", "home", NodeState.HEALTHY, False)], ""),
    ],
    ids=["away", "none", "kept elsewhere"],
)
async def test_the_job_says_that_the_backup_stayed_on_the_same_machine(monkeypatch, others, said):
    """ "Back up now" runs as `workload.backup`; a restore makes a backup first."""
    from opstend.actions import LiveBackend
    from opstend.core.jobs import NOTE
    from opstend.workloads.backup_ops import other_host_away

    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store = cluster(("a", "home", NodeState.HEALTHY, False), *others)
    store.put("workload", "notes", app())
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))
    backend = LiveBackend(store, {}, {}, {})
    monkeypatch.setattr(backend, "backup_ops", lambda *_: ops)
    done = await backend._call("workload.backup", {"workload": "notes", "kind": "manual"})
    restored = await ops.restore(done["backup"])
    for result in (done, restored):
        assert (said in str(result[NOTE])) if said else (NOTE not in result)
    assert other_host_away(store, app()) is (said == AWAY)


# --- the copy outside that follows (#904) ------------------------------------------------


def _outside_place(store, ident="l1", **checked):
    doc = {"id": ident, "name": f"Place {ident}", "kind": "sftp", "checked": checked}
    store.put(locations.KIND, ident, doc)
    rules = {"backup": {"targets": [{"location": ident}]}}
    store.set_meta(locations.RULES, json.dumps(rules))


def _policy(store, **change):
    store.set_meta("policy", Policy(**change).model_dump_json())


@pytest.mark.parametrize(
    ("case", "follows"),
    [
        ("a place", True),
        ("no place", False),
        ("not asked for", False),
        ("not tested yet", False),
        ("the last copy failed", "again"),
        ("a later copy arrived", True),
        ("no machine reaches it", False),
        ("copies wait for approval", False),
        ("the kill switch is on", False),
    ],
)
async def test_the_note_promises_a_copy_outside_only_when_one_comes(monkeypatch, case, follows):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log: list[str] = []
    store = cluster(("a", "home", NodeState.HEALTHY, False))
    changes = {}
    if case == "not asked for":
        changes["backup"] = {"outside": "none"}
    store.put("workload", "notes", app(**changes))
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))
    record = await ops.backup("notes")
    if case != "no place":
        checked = {"not tested yet": {"pending": True}, "no machine reaches it": {
            "reachable_from": []}}.get(case, {})  # fmt: skip
        _outside_place(store, **checked)
    copies = {
        "the last copy failed": [("failed", "2026-01-02T00:00:00+00:00")],
        "a later copy arrived": [
            ("failed", "2026-01-02T00:00:00+00:00"),
            ("copied", "2026-01-03T00:00:00+00:00"),
        ],
    }.get(case, [])
    for n, (state, at) in enumerate(copies):
        old = record.model_copy(
            update={"id": f"old{n}", "outside": {"l1": {"state": state, "at": at}}}
        )
        store.put("backup", old.id, old.model_dump(mode="json"))
    if case == "copies wait for approval":
        _policy(store, autonomy={Category.BACKUP: Autonomy.PROPOSE})
    if case == "the kill switch is on":
        _policy(store, kill_switch=True)

    note = str(ops.kept_here(record)[NOTE])
    assert ("Place l1" in note) is bool(follows)
    assert ("follows by itself" in note) is (follows is True)
    assert ("tries again" in note) is (follows == "again")
    assert ("does not survive" in note) is (follows is not True)


def test_a_copy_of_half_written_data_pushes_no_good_one_out():
    """#953: the copy a restore takes of data a cut-off job left half written."""
    records = [made("before-restore", 5), made("before-restore", 2), made("before-restore", 1)]
    records[1].partial = records[2].partial = True
    records += [made("scheduled", 8), made("scheduled", 3)]
    records[-1].partial = True
    assert {int(b.id) for b in expired(records, keep_scheduled=1)} == {2, 3}


def half_and_good():
    half, good = made("scheduled", 0), made("scheduled", 3)
    half.partial, half.node_id, good.node_id = True, "node-b", "node-b"
    return half, good


def test_only_a_good_copy_goes_outside_and_counts_as_the_last_backup():
    half, good = half_and_good()
    docs = [r.model_dump(mode="json") for r in (half, good)]
    now = good.created_at + timedelta(days=4)
    found = planner.propose(
        [app().model_dump(mode="json")],
        docs,
        now,
        "Europe/Berlin",
        str,
        [("l1", "NAS", {"node-b"})],
    )
    steps = [s for p in found for s in p.steps]
    assert [s.params["backup"] for s in steps if "backup" in s.params] == [good.id] * sum(
        "backup" in s.params for s in steps
    )
    assert "workload.offsite_push" in [s.action for s in steps]
    # Half written data is no backup: the next one is not put off because of it.
    assert "workload.backup" in [s.action for s in steps]


def test_no_backup_is_planned_of_a_failed_application_so_none_piles_up():
    half, _good = half_and_good()
    later = half.created_at + timedelta(days=9)
    assert plans([half], later, state=WorkloadState.FAILED) == []


def test_a_copy_of_half_written_data_is_no_safety_backup_for_a_change():
    half, _good = half_and_good()
    w = app()
    half.created_at, half.host_id = datetime.now(UTC), w.host_id
    half.volumes = [VolumeCopy(volume=n, name=n) for n in data_volumes(w)]
    half.workload = {"created_at": "x"}
    store = Store(":memory:")
    store.put("workload", w.id, w.model_dump(mode="json") | {"created_at": "x"})
    store.put("backup", half.id, half.model_dump(mode="json"))
    rt = SimpleNamespace(store=store, policy=SimpleNamespace(require_backup_before_disruptive=True))
    ops = ApplicationOperations.__new__(ApplicationOperations)
    ops.rt = rt
    ops.application = lambda _id: w
    assert not ops.safety_backup({"workload": w.id, "operation": "restart"})
    store.put("backup", half.id, half.model_dump(mode="json") | {"partial": False})
    assert ops.safety_backup({"workload": w.id, "operation": "restart"})


def test_the_list_marks_the_copy_to_restore_only_while_the_mark_asks_for_it():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        w = app(id="station", host_id=rt.fleet().hosts()[0].id)
        rt.store.put("workload", w.id, w)
        record = made("before-restore", 1)
        record.workload_id = w.id
        rt.store.put("backup", record.id, record.model_dump(mode="json"))

        def marked():
            listed = client.get("/api/workloads/station/backups").json()
            return listed["backups"][0]["before_cut"]

        client.get("/api/session")
        assert not marked()
        mark = comeback.Mark(
            id=w.id, host_id=w.host_id, before={}, after={}, was_running=True,
            phase=comeback.Phase.WRITING, backup=record.id, asks=True,
        )  # fmt: skip
        rt.store.put(comeback.KIND, w.id, mark.model_dump(mode="json"))
        assert marked()
        rt.store.delete(comeback.KIND, w.id)
        assert not marked()


class Containers:
    """Stands for the Proxmox container runtime: what it was asked to do."""

    name = "proxmox-lxc"

    def __init__(self, log, running=True):
        self.log, self.up = log, running
        real = load(self.name)
        self.why_not, self.volume_ref = real.why_not, real.volume_ref

    def units(self, w):
        return [w.container(s.name) for s in w.services]

    async def id_map(self, runner, name):
        return ["0:500000:65536"]

    async def stop(self, runner, names, **_kw):
        self.log.append(f"stop {names[0]}")
        self.up = False

    async def states(self, runner, names, **_kw):
        return {n: SimpleNamespace(running=self.up, restarts=0, started="") for n in names}

    async def start_all(self, runner, names, network="", check=True):
        self.log.append("start")
        self.up = True


def containers(monkeypatch, log):
    fake = Containers(log)
    monkeypatch.setattr(backups, "backend_for", lambda w=None, *a: fake if w else None)
    return fake


async def test_a_container_of_proxmox_is_copied_only_while_it_is_stopped(monkeypatch):
    """Its volumes are not on the server while it runs; the backup keeps the same names as
    with Podman, so that it fits either runtime."""
    log, asked = [], []
    fake = containers(monkeypatch, log)
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))

    async def pull(target, volume, source, out, into):
        log.append(f"copy {volume} into {into['into']}")
        assert not fake.up
        asked.append(out)
        return {"manifest": {"files": {".": [0o40755, 1, 0, 0, 0, 0]}}, "bytes": 1}

    source, storage = sides(log)
    w = app(runtime="proxmox-lxc")
    record = await backups.create(w, new_record(w), source, storage, pull)
    assert record.state == "complete" and fake.up
    assert [v.volume for v in record.volumes] == ["opstend-notes-db"]
    copies = [x for x in log if x.startswith("copy")]
    assert copies == [f"copy lxc:notes-db/db into backup:notes/{BID}/opstend-notes-db"]
    assert asked[0]["sent_as"] == "opstend-notes-db" and asked[0]["idmap"] == ["0:500000:65536"]


async def test_a_container_is_started_again_when_its_copy_breaks_off(monkeypatch):
    log = []
    fake = containers(monkeypatch, log)

    async def pull(*_a):
        raise RuntimeError("the connection broke")

    source, storage = sides(log)
    w = app(runtime="proxmox-lxc")
    with pytest.raises(RuntimeError, match="connection broke"):
        await backups.create(w, new_record(w), source, storage, pull)
    assert fake.up and "start" in log


@pytest.mark.parametrize(
    ("answered", "asked", "copied"),
    [
        ("all", False, True),  # the call that stopped them says they are off
        ("not all", False, False),  # what is not known to be off counts as running
        (None, True, True),  # an older node does not say: it is looked at as before
    ],
)
async def test_containers_stopped_in_one_call_are_copied_only_when_known_to_be_off(
    monkeypatch, answered, asked, copied
):
    log = []
    fake = containers(monkeypatch, log)
    states = fake.states

    async def stop_together(runner, names, *, grace, timeout):
        log.append(f"stop {' '.join(names)}")
        fake.up = False
        return {"all": set(names), "not all": set(names[1:]), None: None}[answered]

    async def looked(runner, names, **kw):
        log.append("state")
        return await states(runner, names, **kw)

    fake.stop_together, fake.states = stop_together, looked
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    source, storage = sides(log)
    w = app(runtime="proxmox-lxc")
    if copied:
        await backups.create(w, new_record(w), source, storage, puller(log))
    else:
        with pytest.raises(RuntimeError, match="did not stop"):
            await backups.create(w, new_record(w), source, storage, puller(log))
    assert fake.up and "start" in log
    stops = [x for x in log if x.startswith("stop ")]
    assert stops == [f"stop {' '.join(reversed(fake.units(w)))}"]
    before_copy = log[: log.index("start")]
    assert ("state" in before_copy) is asked


async def test_an_application_of_a_kind_without_a_sandbox_is_never_tried(monkeypatch):
    """Where there is no sealed sandbox, nothing may count as tried or tested."""
    log = []
    containers(monkeypatch, log)
    source, _storage = sides(log)
    w = app(runtime="jails")
    assert "not possible" in backups.no_sandbox(w)
    assert backups.no_sandbox(app()) == backups.no_sandbox(app(runtime="proxmox-lxc")) == ""
    with pytest.raises(RuntimeError, match="not possible"):
        await backups.try_out(w, source, None, puller(log))
    assert not log


def test_a_restore_test_is_proposed_for_a_proxmox_container_that_needs_no_internet():
    """Its sealed sandbox has no way out: a test of an application that needs one would
    fail every time."""
    for egress, proposed in (("none", 1), ("internet", 0)):
        w = app(runtime="proxmox-lxc", backup={"enabled": True}, network={"egress": egress})
        record = new_record(w)
        record.state = "complete"
        assert len(planner._tests(w, [record], datetime.now(UTC), str)) == proposed


async def test_a_server_of_an_earlier_release_is_updated_before_its_containers_are_copied(
    monkeypatch,
):
    log = []
    containers(monkeypatch, log)
    monkeypatch.setattr(backup_ops, "backend_for", backups.backend_for)
    source, storage = sides(log)
    w = app(runtime="proxmox-lxc")
    store = cluster(
        ("a", "home", NodeState.HEALTHY, False), ("b", "home", NodeState.HEALTHY, False)
    )
    store.put("workload", w.id, w)
    ops = operations(log, store, source, storage, puller(log))
    with pytest.raises(RuntimeError, match="on this node first: a"):
        await ops.backup(w.id)
    assert not any(x.startswith(("copy", "stop")) for x in log)


def test_the_preview_says_how_long_a_container_stands_for_its_copy():
    store = Store(":memory:")
    store.put("workload", "notes", app(runtime="proxmox-lxc"))
    p = {"workload": "notes"}
    assert "half a minute for each gigabyte" in str(actions._pause(store, p, "Back up Notes"))
    store.put("backup", BID, {**new_record(app()).model_dump(mode="json"), "state": "complete",
                              "volumes": [{"volume": "v", "name": "v", "bytes": 24_000_000_000}]})  # fmt: skip
    said = str(actions._pause(store, p, "Back up Notes"))
    assert "about 10 minutes, going by the last backup (" in said
    assert "up to" not in said
    store.put("workload", "notes", app())
    assert str(actions._pause(store, p, "Back up Notes")) == "Back up Notes"


def test_the_first_backup_of_a_container_waits_for_the_night():
    """It stops the application for the whole copy."""
    w = app(runtime="proxmox-lxc", backup={"enabled": True, "every_hours": 6})
    day = datetime(2026, 12, 1, 13, tzinfo=UTC)
    night = datetime(2026, 12, 1, 2, tzinfo=UTC)
    assert planner._due(w, [], day, "UTC", str) == []
    assert planner._due(w, [], night, "UTC", str)
    assert planner._due(app(backup={"enabled": True, "every_hours": 6}), [], day, "UTC", str)


async def test_a_container_of_proxmox_is_watched_by_its_own_runtime(monkeypatch):
    """After a restore, a move or an update: Podman does not know the guest, so asking
    it said "stopped" of a running application, and every restore went back."""
    from opstend.builder import trial

    class Guests(Containers):
        async def states(self, runner, names, **_kw):
            return {n: UnitState(True, "running", 0) for n in names}

        async def log_tail(self, runner, name, lines=60):
            return f"log of {name}"

    class OnlyTheForwarders:
        async def run(self, argv, **_kw):
            name = argv[-1]
            found = "running|0|0|false" if "-in-" in name else ""
            return SimpleNamespace(code=0 if found else 125, stdout=found, stderr="")

    async def passed(*_a, **_kw):
        return [{"ok": True}]

    fake = Guests([])
    monkeypatch.setattr(trial, "backend_for", lambda _w: fake)
    monkeypatch.setattr(trial.manager, "smoke_tests", passed)
    w = app(runtime="proxmox-lxc")
    outcome = await trial.observe(w, OnlyTheForwarders(), [], 0)
    assert outcome.ok, outcome.error
    assert {c["status"] for c in outcome.containers} == {"running"}
    assert len(outcome.containers) > len(fake.units(w)), "the forwarder is watched as well"
    failed = await trial.failed(w, OnlyTheForwarders(), [], "")
    assert failed.logs["db"] == "log of notes-db"


async def test_a_virtual_machine_keeps_saying_when_its_memory_ran_out(monkeypatch):
    """Its containers are Podman's, on the machine: asked as before."""
    from opstend.builder import trial

    class Machine:
        async def run(self, argv, **_kw):
            return SimpleNamespace(code=0, stdout="exited|137|0|true", stderr="")

    failed = await trial.failed(app(runtime="proxmox-vm"), Machine(), [], "")
    assert all(c["oom"] and c["exit"] == 137 for c in failed.containers)


async def test_a_restored_container_of_proxmox_gets_its_forwarders_before_it_is_watched(
    monkeypatch,
):
    """Removing the old one took them along."""
    log = []
    containers(monkeypatch, log)
    source, storage = sides(log)
    w = app(runtime="proxmox-lxc")

    async def forward(found, runner, bind):
        log.append(f"forward {found.id}")

    async def observe(*_a):
        log.append("observe")
        return backups.trial.Outcome(ok=True)

    async def filled(*_a, **_kw):
        log.append("fill")

    monkeypatch.setattr(backups.manager, "forward_ports", forward)
    monkeypatch.setattr(backups.trial, "observe", observe)
    monkeypatch.setattr(backups, "_fill", filled)
    await backups.restore(new_record(w), w, source, storage, puller(log))
    assert log.index("start") < log.index("forward notes") < log.index("observe")
    log.clear()
    await backups.restore(new_record(app()), app(), source, storage, puller(log))
    assert "forward notes" not in log, "Podman publishes the ports itself"


async def test_a_changed_container_of_proxmox_gets_its_forwarders_before_it_is_watched(
    monkeypatch,
):
    """Seen live: every update and settings change of an application reachable in the LAN
    failed, because removing the old guest took the forwarders along."""
    from opstend.builder import trial
    from opstend.workloads import update_ops

    there = []

    class Guests(Containers):
        async def states(self, runner, names, **_kw):
            return {n: UnitState(True, "running", 0) for n in names}

        async def log_tail(self, runner, name, lines=60):
            return ""

        async def remove(self, w, runner, purge):
            there.clear()

        async def execute(self, *_a, **_kw):
            return None

    class Forwarders:
        async def run(self, argv, **_kw):
            found = "running|0|0|false" if there and "-in-" in argv[-1] else ""
            return SimpleNamespace(code=0 if found else 125, stdout=found, stderr="")

    async def passed(*_a, **_kw):
        return [{"ok": True}]

    async def forward(*_a):
        there.append(True)

    async def nothing(*_a, **_kw):
        return []

    fake = Guests([])
    side = SimpleNamespace(runner=Forwarders(), address="10.0.0.1")
    w = app(runtime="proxmox-lxc")
    monkeypatch.setattr(trial, "backend_for", lambda _w: fake)
    monkeypatch.setattr(trial, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(trial.asyncio, "sleep", nothing)
    monkeypatch.setattr(trial.manager, "smoke_tests", passed)
    monkeypatch.setattr(trial.manager, "forward_ports", forward)
    monkeypatch.setattr(trial.manager, "verify_ingress", nothing)
    monkeypatch.setattr(update_ops.apply_settings, "apply_all", nothing)

    async def prepared(*_a, **_kw):
        return fake, [], side

    ops = SimpleNamespace(
        _prepared=prepared,
        side=lambda _h: (None, SimpleNamespace(address="10.0.0.1")),
        _hidden=nothing,
        _pass_on=nothing,
        vault=None,
    )
    await update_ops.UpdateOps._switch(ops, w, w, back=True)
    assert there, "the forwarders are there when it is watched"


def test_a_restore_keeps_the_application_in_the_runtime_it_is_in_now():
    """Seen live: a backup made in a Proxmox container, restored after the move to Podman,
    took the application back there and over the old copy that was kept."""
    then = app(runtime="proxmox-lxc")
    record = new_record(then)
    now = app()
    assert backup_ops.restored(now, record).runtime == ""
    guest = {"server": "node-a", "address": "10.0.0.9"}
    moved = app(runtime="proxmox-vm", guest=guest)
    found = backup_ops.restored(moved, new_record(app()))
    assert (found.runtime, found.guest) == ("proxmox-vm", guest)


def test_a_restore_keeps_where_and_how_the_application_is_reached_today():
    """The data and the version come from the backup. The runtime, the ports on the host
    and the addresses it listens on belong to the place it runs in now."""
    from opstend.workloads.backup_ops import restored

    then = app(listen_all=False)
    record = new_record(then)
    now = app(runtime="libvirt-vm", guest={"forwarded": {"host": "linux:b"}}, listen_all=True,
              host_ports={"80/tcp": 20000})  # fmt: skip

    back = restored(now, record)

    assert (back.runtime, back.guest) == (now.runtime, now.guest)
    assert back.listen_all is True and back.host_ports == {"80/tcp": 20000}


@pytest.mark.parametrize("comes_back", [False, True])
async def test_a_failed_backup_says_first_that_the_application_does_not_run(
    monkeypatch, comes_back
):
    log = []
    fake = containers(monkeypatch, log)
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))

    async def start_all(runner, names, network="", check=True):
        fake.up = comes_back

    fake.start_all = start_all
    source, storage = sides(log)
    w = app(runtime="proxmox-lxc")
    with pytest.raises(RuntimeError) as told:
        await backups.create(w, new_record(w), source, storage, puller(log, fail_on=1))
    said = str(told.value)
    assert "the connection broke" in said
    assert said.startswith("The backup failed and Notes is not running now") != comes_back
    if not comes_back:
        assert "notes-db" in said and said.index("notes-db") < said.index("the connection broke")


@pytest.mark.parametrize("failing", [False, True])
async def test_a_restore_leaves_a_stopped_application_stopped(monkeypatch, failing):
    """A person stopped it. It runs only to be checked, whether the restore works or not."""
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store, record = lab()
    store.put("workload", "notes", app(state="stopped", keep_stopped=True))
    source, storage = sides(log)
    pull = puller(log)

    async def breaking(to_node, to_volume, from_node, params_from, params_to):
        if failing and from_node == "node-b" and f"/{BID}/" in to_volume:
            raise RuntimeError("the copy broke off")
        return await pull(to_node, to_volume, from_node, params_from, params_to)

    ops = operations(log, store, source, storage, breaking)
    if failing:
        with pytest.raises(RuntimeError, match="runs as before"):
            await ops.restore(record.id)
    else:
        await ops.restore(record.id)

    doc = store.get("workload", "notes")
    assert doc["state"] == "stopped" and doc["keep_stopped"] is True
    last = max(i for i, line in enumerate(log) if "podman start" in line)
    assert [line for line in log[last:] if "podman stop" in line], log[last:]
    assert [line for line in log[last:] if "--restart=no" in line], log[last:]


@pytest.mark.parametrize(
    ("downtime", "said"),
    [
        (0, ""),  # it was not stopped for the backup
        (0.4, "It stood for 1 second for the backup."),
        (3.5, "It stood for 4 seconds for the backup."),
    ],
)
def test_a_person_reads_how_long_the_application_stood(downtime, said):
    record = new_record(app())
    record.downtime_s = downtime
    assert str(backups.stood_said(record)) == said


# --- room on the keeping host (#1101) ------------------------------------------------


class Sized(Machine):
    """A host that can also say how large a volume is and how much room backups have."""

    def __init__(self, log, name, size=0, free=None, mirror=0, fs="ext4"):
        super().__init__(log, name)
        self.size, self.free, self.mirror, self.fs = size, free, mirror, fs

    async def run(self, argv, **kw):
        if argv[-1] == "volume-room":
            found = {"bytes": self.size, "files": 1, "free": 0, "keep": 0}
            return Result(argv, 0, json.dumps(found), "")
        if argv[-1] == "backup-store":
            request = json.loads(kw["input_data"])
            if request["op"] == "space":
                if self.free is None:  # an earlier version does not know the question
                    return Result(argv, 1, "", "unknown operation")
                said = {"free": self.free, "mirror": self.mirror, "fs": self.fs}
                return Result(argv, 0, json.dumps(said), "")
        return await super().run(argv, **kw)


def sized(log, **keeper):
    store, _ = lab()
    store.delete("backup", BID)
    source = Side("linux:a", "node-a", "10.0.0.1", Sized(log, "a", size=10 * 10**9))
    storage = Side("linux:b", "node-b", "10.0.0.2", Sized(log, "b", **keeper))
    return store, operations(log, store, source, storage, puller(log))


async def test_a_backup_that_cannot_fit_stops_nothing_and_says_what_is_missing(monkeypatch):
    log = []
    store, ops = sized(log, free=4 * 10**9)
    with pytest.raises(Untouched, match="at least 6 GB") as refused:
        await ops.backup("notes")
    assert "b has 4 GB free" in str(refused.value)
    said = i18n.render(refused.value.args[0].meta(), "de")
    assert "4 GB frei" in said and "{" not in said
    assert not [line for line in log if "stop" in line or line.startswith("copy")]
    [record] = store.list("backup")
    assert record["state"] == "failed" and record["no_room"] is True
    assert store.get("workload", "notes")["state"] == "running"


@pytest.mark.parametrize(
    "keeper",
    [{"free": None}, {"free": 100 * 10**9}, {"free": 6 * 10**9, "mirror": 9 * 10**9}],
)
async def test_a_backup_runs_when_the_room_is_enough_or_unknown(keeper, monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    _store, ops = sized([], **keeper)
    record = await ops.backup("notes")
    assert record.state == "complete" and not record.room_note


async def test_room_that_is_only_estimated_to_be_short_warns_and_goes_on(monkeypatch):
    """Twice the data for the copy and its repository is an estimate, not a proof."""
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    _store, ops = sized([], free=12 * 10**9)
    record = await ops.backup("notes")
    assert record.state == "complete" and "12 GB" in record.room_note


async def test_a_nightly_backup_without_room_is_told_once(monkeypatch):
    store, ops = sized([], free=4 * 10**9)
    with pytest.raises(RuntimeError):
        await ops.backup("notes", BackupKind.SCHEDULED)
    assert await ops.still_no_room("notes")
    assert len(store.list("backup")) == 1
    ops.side("linux:b")[0].runner.free = 100 * 10**9
    assert not await ops.still_no_room("notes")


async def test_the_preview_of_a_backup_says_that_it_will_not_fit():
    _store, ops = sized([], free=4 * 10**9)
    ahead = await ops.room_preview("notes")
    assert ahead.startswith("As things are now") and "at least 6 GB" in ahead
    assert "was not" not in ahead, "nothing has happened yet"
    german = i18n.render(ahead.meta(), "de")
    assert "{" not in german and "6 GB" in german
    _store, roomy = sized([], free=100 * 10**9)
    assert await roomy.room_preview("notes") == ""


class Uploading(Reaching):
    """A push that stays running until the location was asked about it often enough."""

    def __init__(self, log, reached):
        super().__init__(log)
        self.reached, self.enough = list(reached), asyncio.Event()

    async def run(self, argv, **kwargs):
        op = json.loads(kwargs["input_data"])["op"] if argv[1:] == ["offsite"] else ""
        if op == "push":
            await self.enough.wait()
        if op != "reach":
            return await super().run(argv, **kwargs)
        self.sent.append(json.loads(kwargs["input_data"]))
        answer = self.reached.pop(0)
        if not self.reached:
            self.enough.set()
        if answer == "old":  # a node that does not know the question yet
            return Result(argv, 1, "", "unknown operation")
        return Result(argv, 0, json.dumps({"reached": answer}) + "\n", "")


async def _watched_push(reached):
    _store, _record, ops, keeper = await storage_lab(a_location("l1"))
    uploading = Uploading(keeper.log, reached)
    ops.storage(ops.record(BID)).runner = uploading
    ops.reach_every = ops.reach_every_ssh = 0.01
    said = []

    async def say(text):
        said.append(str(text))

    await asyncio.wait_for(ops.push_outside(BID, "l1", said=say), 5)
    return said, uploading


async def test_a_copy_says_that_its_location_does_not_answer():
    said, keeper = await _watched_push([True, False, False, True, True])
    assert len(said) >= 2
    assert "Place l1" in said[0] and "for about 1 minute" in said[0]
    assert "answers again" in said[-1]
    asked = [r for r in keeper.sent if r["op"] == "reach"]
    assert all(r["secrets"] == {} for r in asked), "no sign-in is attempted to ask"


@pytest.mark.parametrize("answer", [True, None, "old"])
async def test_a_copy_says_nothing_about_a_location_it_cannot_call_silent(answer):
    said, _keeper = await _watched_push([answer, answer, answer])
    assert said == []


def test_a_file_system_that_tells_no_size_is_unknown_not_full(monkeypatch, tmp_path):
    """Some file systems answer the question for free space with zeros only."""
    from types import SimpleNamespace

    from opstend.workloads import backup_store, transfer

    silent = SimpleNamespace(f_bavail=0, f_blocks=0, f_frsize=4096)
    monkeypatch.setattr(os, "fstatvfs", lambda _fd: silent)
    monkeypatch.setattr(os, "statvfs", lambda _path: silent)
    (tmp_path / "source").mkdir()
    with pytest.raises(ValueError, match="not told"):
        transfer.room(str(tmp_path / "source"), str(tmp_path))
    monkeypatch.setattr(transfer, "BACKUP_ROOT", str(tmp_path))
    monkeypatch.setattr(transfer, "workload_directory", lambda _w: str(tmp_path))
    monkeypatch.setattr(transfer, "mirror_state", lambda _w: {})
    assert backup_store.space("w1")["free"] is None


@pytest.mark.parametrize(
    "fs, refused", [("ext4", True), ("xfs", True), ("zfs", False), ("btrfs", False), ("", False)]
)
async def test_only_where_a_size_on_disk_is_the_size_is_a_backup_refused(monkeypatch, fs, refused):
    """A compressing file system often needs far less than the files are large."""
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    _store, ops = sized([], free=4 * 10**9, fs=fs)
    ahead = await ops.room_preview("notes")
    if refused:
        with pytest.raises(Untouched):
            await ops.backup("notes")
        return
    assert "may be too short" in ahead
    record = await ops.backup("notes")
    assert record.state == "complete" and "4 GB" in record.room_note


def test_the_file_system_of_a_folder_is_read_from_the_mounts(tmp_path):
    from opstend.workloads import backup_store

    mounts = tmp_path / "mountinfo"
    mounts.write_text(
        "1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"
        "2 1 0:40 / /srv/b45/kept rw shared:1 - zfs tank/backups rw\n"
        "3 1 0:41 / /mnt/with\\040space rw - btrfs /dev/sdb rw\n"
    )

    def kind(path):
        return backup_store.fs_type(path, str(mounts))

    assert kind("/srv/b45/kept/apps") == "zfs"
    assert kind("/srv/b45/kept-old") == "ext4"
    assert kind("/mnt/with space/x") == "btrfs"
    assert backup_store.fs_type("/", str(tmp_path / "gone")) == ""


def test_an_application_left_without_a_backup_for_room_stays_an_open_point():
    old, refused = made("scheduled", 3), made("scheduled", 0, state="failed")
    refused.no_room, refused.error = True, "no room there"
    now = datetime(2026, 11, 30, 11, 0, tzinfo=UTC)
    for records in ([refused], [refused, old]):
        docs = [r.model_dump(mode="json") for r in records]
        found = planner.propose([app().model_dump(mode="json")], docs, now, "Europe/Berlin", str)
        [point] = [p for p in found if not p.steps]
        assert "no current backup" in point.title and "no room there" in point.reason
        assert point.key == "backup-room:notes"
    fresh = made("manual", 0)
    fresh.created_at = now - timedelta(hours=1)
    refused.created_at = now
    assert plans([refused, fresh], now).count("needs a person") == 0
    assert plans([old], now).count("needs a person") == 0


@pytest.mark.parametrize("kind, quiet", [("sftp", 300), ("s3", 60)])
async def test_an_answering_ssh_server_is_not_asked_every_minute(monkeypatch, kind, quiet):
    """Connections closed before a sign-in look like an attack to fail2ban and the like."""
    _store, _record, ops, keeper = await storage_lab(a_location("l1", kind))
    ops.storage(ops.record(BID)).runner = Uploading(keeper.log, [True, False, False, True, True])
    waited, sleep = [], asyncio.sleep

    async def clock(seconds):
        if seconds >= 1:
            waited.append(seconds)
        await sleep(0)

    monkeypatch.setattr(asyncio, "sleep", clock)

    async def say(_text):
        pass

    await asyncio.wait_for(ops.push_outside(BID, "l1", said=say), 5)
    assert waited[:5] == [quiet, quiet, 60, 60, quiet]
