"""A restore is what somebody reaches for when the application is broken: it must work then."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import backups
from opstend.workloads.move import Side
from test_backups import BID, Machine, app, at, lab, new_record, operations, puller, sides


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))


class Crashing(Machine):
    """Containers that end as soon as they are started, until the backup's data is written."""

    healed = False

    async def run(self, argv, **kwargs):
        result = await super().run(argv, **kwargs)
        if self.healed:
            return result
        self.up = False
        if argv[:2] != ["podman", "inspect"]:
            return result
        if "ExitCode" in argv[3]:
            return Result(argv, 0, "exited|1|0|false", "")
        self.log.pop()
        return await super().run(argv, **kwargs)


def crashing(log, heals: bool = True, fail_on: int = 0):
    """Two hosts; the application's one crashes on the data it has now."""
    source, storage = sides(log)
    machine = Crashing(log, "a")
    source = Side(source.host_id, source.node_id, source.address, machine)
    plain = puller(log, fail_on)

    async def pull(target, volume, origin, out, into):
        done = await plain(target, volume, origin, out, into)
        if str(volume).startswith("backup:") and BID in str(volume) and heals:
            machine.healed = True
        return done

    return source, storage, pull


def safety_of(store):
    return next(d for d in store.list("backup") if d["kind"] == "before-restore")


async def test_an_application_that_crashes_on_its_data_can_be_restored():
    log = []
    store, record = lab()
    source, storage, pull = crashing(log)
    ops = operations(log, store, source, storage, pull)

    result = await ops.restore(record.id)

    assert result["safety_backup"] == safety_of(store)["id"]
    assert safety_of(store)["state"] == "complete"
    assert store.get("workload", "notes")["state"] == "running"


async def test_the_old_data_is_not_started_between_saving_it_and_replacing_it():
    log = []
    store, record = lab()
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))

    await ops.restore(record.id)

    saved = at(log, "second pass")
    taken_down = next(i for i, line in enumerate(log) if i > saved and "podman rm" in line)
    assert not [x for x in log[saved:taken_down] if "podman start" in x]


async def test_a_failed_restore_of_a_crashing_application_puts_its_data_back_without_asking_it_to_run():
    log = []
    store, record = lab()
    # Copies 1 and 2 save what is there, the third is the restore itself.
    source, storage, pull = crashing(log, heals=False, fail_on=3)
    ops = operations(log, store, source, storage, pull)

    with pytest.raises(RuntimeError, match="from before are back"):
        await ops.restore(record.id)

    safety = safety_of(store)["id"]
    assert at(log, f"copy backup:notes/{safety}/opstend-notes-db node-b->node-a") > 0
    assert store.get("workload", "notes")["state"] == "running", "the state it had"
    assert store.get("comeback", "notes") is None, "nothing is left to a person"


async def test_a_safety_backup_that_fails_changes_nothing_and_says_what_can_be_done():
    log = []
    store, record = lab()
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log, fail_on=1))

    with pytest.raises(RuntimeError, match="without saving first"):
        await ops.restore(record.id)

    assert not [x for x in log if "podman rm" in x or "volume rm" in x]
    assert store.get("workload", "notes")["state"] == "running"
    assert store.get("comeback", "notes") is None


async def test_a_person_can_restore_without_saving_first():
    log = []
    store, record = lab()
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))

    assert await ops.restore(record.id, unsaved=True) == {"safety_backup": ""}

    assert [d["id"] for d in store.list("backup")] == [record.id]
    assert store.get("workload", "notes")["state"] == "running"


async def test_without_saving_first_a_failed_restore_never_removes_the_volumes():
    log = []
    store, record = lab()
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log, fail_on=1))

    with pytest.raises(RuntimeError, match="Restoring failed"):
        await ops.restore(record.id, unsaved=True)

    assert not [x for x in log if "volume rm" in x]
    assert store.get("workload", "notes")["state"] == "failed"


async def test_a_backup_that_cannot_be_read_starts_the_application_again(monkeypatch):
    log = []
    store, record = lab()
    record.format = backups.Format.RESTIC
    store.put("backup", record.id, record)
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))

    async def keeper(_runner, op, _key, **fields):
        if op == "open" and fields.get("backup") == record.id:
            raise RuntimeError("this backup is not on this machine")
        return {"snapshot": "f" * 64}

    monkeypatch.setattr(backups, "store_call", keeper)
    with pytest.raises(RuntimeError, match="not on this machine"):
        await ops.restore(record.id)

    assert store.get("workload", "notes")["state"] == "running"
    assert not [x for x in log if "podman rm" in x or "volume rm" in x]
    stopped = at(log, "podman stop")
    assert any("podman start" in x for x in log[stopped:])
    assert store.get("comeback", "notes") is None


def test_restoring_without_saving_first_waits_for_a_person():
    from opstend.core.jobs import Job, Step, needs_a_person

    def job(**params):
        step = Step(action="workload.restore", params={"workload": "notes", **params})
        return Job(title="Restore", category="deploy", target="workload/notes", steps=[step])

    assert needs_a_person(job(unsaved=True))
    assert not needs_a_person(job())


def test_the_api_makes_that_a_job_only_a_person_can_approve():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        w = app(id="station", host_id=rt.fleet().hosts()[0].id)
        rt.store.put("workload", w.id, w)
        record = new_record(w)
        record.state = "complete"
        rt.store.put("backup", record.id, record)

        body = {"action": "restore", "backup": record.id, "unsaved": True}
        job = client.post("/api/workloads/station/actions", json=body).json()

    assert job["steps"][0]["params"]["approved_by_a_person"] is True
    assert "NOT saved first and is lost" in str(job)
