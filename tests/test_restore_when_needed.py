"""A restore is what somebody reaches for when the application is broken: it must work then."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.builder import trial as trials
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import backup_ops, backup_store, backups, locations, transfer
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


# --- where the backup is gone from its machine ---------------------------------------------


def test_the_keeping_host_says_whether_it_still_has_a_backup(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "BACKUP_ROOT", str(tmp_path / "backups"))
    ask = {"op": "has", "workload": "notes", "backup": BID, "password": "secret"}

    assert backup_store.handle(ask) == {"held": False}
    assert not (tmp_path / "backups").exists(), "asking creates nothing"
    Path(transfer.backup_directory("notes", BID)).mkdir(parents=True)
    assert backup_store.handle(ask) == {"held": True}


def outside_lab(monkeypatch, *, held=(), listed=("s1", "s2"), verified=("second",)):
    """A backup with a copy in each of two locations; `held`: ids still on their machine."""
    store, record = lab()
    record.outside = {}
    for ident, snapshot, day in (("first", "s1", 2), ("second", "s2", 1)):
        place = locations.Location(id=ident, name=ident.title(), kind="s3")
        store.put(locations.KIND, ident, place)
        copy = {"state": "copied", "at": f"2026-12-0{day}T00:00:00+00:00", "snapshot": snapshot}
        if ident in verified:
            copy["verified"] = {"at": "2026-12-03T00:00:00+00:00", "snapshot": snapshot}
        record.outside[ident] = copy
    store.put("backup", record.id, record)
    log = []
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))

    async def keeper(_runner, op, _key, **fields):
        return {"held": fields["backup"] in held} if op == "has" else {}

    async def listing(_runner, loc, _op, **_more):
        snapshot = {"first": "s1", "second": "s2"}[loc.id]
        if snapshot not in listed:
            raise RuntimeError("out of reach")
        return {"copies": [{"snapshot": snapshot}]}

    monkeypatch.setattr(backups, "store_call", keeper)
    monkeypatch.setattr(ops, "storage_call", listing)
    return store, record, ops


async def test_a_backup_that_is_still_there_is_restored_from_where_it_is(monkeypatch):
    _store, record, ops = outside_lab(monkeypatch, held=(BID,))
    assert await ops.way_back(record) is None


async def test_a_lost_backup_is_brought_back_from_the_copy_that_was_checked(monkeypatch):
    _store, record, ops = outside_lab(monkeypatch)
    found = await ops.way_back(record)
    assert found["location"] == "second" and found["snapshot"] == "s2"
    assert found["node"] == "node-a", "to the machine the application runs on"


async def test_without_a_checked_copy_the_newest_one_counts_and_the_place_can_be_chosen(
    monkeypatch,
):
    _store, record, ops = outside_lab(monkeypatch, verified=())
    assert (await ops.way_back(record))["location"] == "first"
    assert (await ops.way_back(record, "second"))["location"] == "second"


async def test_a_place_that_cannot_be_reached_is_passed_over(monkeypatch):
    _store, record, ops = outside_lab(monkeypatch, listed=("s1",))
    assert (await ops.way_back(record))["location"] == "first"


async def test_a_lost_backup_without_a_reachable_copy_says_what_to_do(monkeypatch):
    _store, record, ops = outside_lab(monkeypatch, listed=())
    with pytest.raises(RuntimeError, match="Choose another backup"):
        await ops.way_back(record)


def damaged(store, record, **said):
    """What the checks of the storages said of the copies, by location."""
    for place, damage in said.items():
        record.outside[place]["damage"] = damage
    store.put("backup", record.id, record)


@pytest.mark.parametrize("damage", ["affected", "unknown"])
async def test_a_whole_copy_comes_before_one_the_damage_may_touch(monkeypatch, damage):
    store, record, ops = outside_lab(monkeypatch)
    damaged(store, record, second=damage, first="untouched")

    found = await ops.way_back(record)

    assert found["location"] == "first" and "unsure" not in found


async def test_a_copy_that_may_be_damaged_is_taken_only_for_want_of_a_better_one(monkeypatch):
    store, record, ops = outside_lab(monkeypatch)
    damaged(store, record, first="affected", second="unknown")

    found = await ops.way_back(record)

    assert found["location"] == "second" and found["unsure"] is True


async def test_an_affected_copy_is_never_taken(monkeypatch):
    store, record, ops = outside_lab(monkeypatch)
    damaged(store, record, first="affected", second="affected")

    with pytest.raises(RuntimeError, match="affected by damage"):
        await ops.way_back(record)


async def test_a_person_who_chooses_an_affected_copy_is_told_why_not(monkeypatch):
    store, record, ops = outside_lab(monkeypatch)
    damaged(store, record, second="affected")

    with pytest.raises(RuntimeError, match="in Second lacks data"):
        await ops.way_back(record, "second")


async def test_a_copy_already_brought_back_is_used_again(monkeypatch):
    store, record, ops = outside_lab(monkeypatch, held=("feedfeedfeed",))
    fetched = record.model_copy(update={"id": "feedfeedfeed", "fetched_from": record.id})
    store.put("backup", fetched.id, fetched)

    assert await ops.way_back(record) == {"fetched": True}
    assert ops.fetched_of(record.id) == "feedfeedfeed"


def test_one_press_on_restore_brings_a_lost_backup_back_first(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)

    async def way_back(_record, location=""):
        place = location or "nas"
        node = rt.fleet().nodes()[0].id
        return {"snapshot": "s1", "location": place, "node": node, "unsure": True}

    async def data_gone(_workload):
        return True

    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        rt.store.put(
            locations.KIND, "nas", locations.Location(id="nas", name="Cellar NAS", kind="sftp")
        )
        monkeypatch.setattr(
            rt.backend,
            "backup_ops",
            lambda: SimpleNamespace(way_back=way_back, data_gone=data_gone),
            raising=False,
        )
        w = app(id="station", host_id=rt.fleet().hosts()[0].id)
        rt.store.put("workload", w.id, w)
        record = new_record(w)
        record.state = "complete"
        rt.store.put("backup", record.id, record)
        body = {"action": "restore", "backup": record.id}
        job = client.post("/api/workloads/station/actions", json=body).json()

    assert [s["action"] for s in job["steps"]] == ["workload.offsite_fetch", "workload.restore"]
    assert "cannot be told whether this copy is whole" in str(job)
    assert job["steps"][1]["params"] == {
        "workload": "station", "backup": record.id, "fetched": True, "no_data": True,
    }  # fmt: skip
    # Whoever approves reads in the title that it restores, and from where.
    assert job["title"].startswith(f"Restore {w.name} from Cellar NAS (state of ")
    assert "Cellar NAS" in job["steps"][0]["effect"]
    assert "no data left" in job["steps"][1]["effect"]
    assert "backed up first" not in job["steps"][1]["effect"]


async def test_the_job_says_what_it_waits_for():
    log = []
    store, record = lab()
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log))
    said = []

    async def tell(text):
        said.append((str(text), len(log)))

    await ops.restore(record.id, said=tell)

    words = [text for text, _ in said]
    assert "Looking whether it runs now" in words[0]
    assert "waiting up to 11 minutes for it to answer" in words[-1]
    # Said once the data is back, right before it is started and watched.
    assert said[-1][1] > at(log, f"copy backup:notes/{BID}/opstend-notes-db node-b->node-a")


async def test_the_way_back_says_so(monkeypatch):
    log = []
    store, record = lab()
    source, storage = sides(log)
    ops = operations(log, store, source, storage, puller(log, fail_on=3))
    said = []

    async def tell(text):
        said.append(str(text))

    with pytest.raises(RuntimeError, match="runs as before"):
        await ops.restore(record.id, said=tell)

    assert any("Putting back what was there before" in text for text in said)


async def test_an_application_that_does_not_answer_is_not_waited_for_before_the_restore(
    monkeypatch,
):
    """The look taken before anything is changed is short; in doubt it was not well."""
    monkeypatch.setattr(backup_ops, "LOOK_SECONDS", 0.01)
    asked = []

    async def never_answers(*args, **kwargs):
        asked.append(kwargs)
        await asyncio.Event().wait()

    monkeypatch.setattr(trials, "observe", never_answers)
    log = []
    store, record = lab()
    source, storage = sides(log)
    # The third copy is the restore itself: what follows is the way back.
    ops = operations(log, store, source, storage, puller(log, fail_on=3))

    with pytest.raises(RuntimeError, match="from before are back"):
        await asyncio.wait_for(ops.restore(record.id), 5)

    assert len(asked) == 1, "the way back does not ask it to run"
    assert store.get("comeback", "notes") is None
