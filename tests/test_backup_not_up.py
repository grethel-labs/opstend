"""#1189: a backup whose application does not come up again is kept, and the job says
loudly that the application is down."""

import asyncio
from datetime import timedelta

import pytest

from opstend.adapters.runner import Result
from opstend.core.models import NodeState
from opstend.workloads import backups
from opstend.workloads.backends.podman import STATES
from opstend.workloads.move import Side
from test_backups import (
    NIGHT,
    Machine,
    app,
    cluster,
    new_record,
    operations,
    plans,
    puller,
    sides,
)

UP = (True, 0, "t1")
DOWN = (False, 0, "t1")


@pytest.fixture
def waited(monkeypatch):
    """The seconds slept, without sleeping them."""
    sleep, seconds = asyncio.sleep, []

    async def fake(length):
        seconds.append(length)
        await sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake)
    return seconds


class Comes(Machine):
    """After the start, each look at the containers answers the next of `looks`; the
    last one stays."""

    def __init__(self, log, *looks, fail=""):
        super().__init__(log, "a", fail=fail)
        self.looks = list(looks)

    async def run(self, argv, **kw):
        if argv[:2] == ["podman", "inspect"] and argv[3] == STATES:
            self.log.append("a: look")
            running, restarts, started = self.looks.pop(0) if len(self.looks) > 1 else self.looks[0]
            state = "true\trunning" if running else "false\texited"
            lines = "".join(f"{n}\t{state}\t{restarts}\t{{}}\t\t{started}\n" for n in argv[4:])
            return Result(argv, 0, lines, "")
        return await super().run(argv, **kw)


def coming(log, *looks, **machine):
    _source, storage = sides(log)
    return Side("linux:a", "node-a", "10.0.0.1", Comes(log, *looks, **machine)), storage


def looks(log):
    return log.count("a: look")


async def test_the_backup_is_kept_when_the_application_does_not_come_up(waited):
    log = []
    source, storage = coming(log, DOWN)
    w = app()
    record = new_record(w)
    with pytest.raises(backups.NotUp) as told:
        await backups.create(w, record, source, storage, puller(log))
    said = str(told.value)
    assert said.startswith("The backup is complete and can be restored, but Notes")
    assert "notes-db" in said and "notes-web" in said
    assert record.state == "complete" and [v.name for v in record.volumes] == ["db"]
    assert not any("backup-delete" in line for line in log)
    assert sum(waited) == 30


async def test_an_application_that_takes_a_while_to_come_up_is_fine(waited):
    log = []
    source, storage = coming(log, DOWN, DOWN, DOWN, UP)
    w = app()
    record = await backups.create(w, new_record(w), source, storage, puller(log))
    assert record.state == "complete"
    assert looks(log) == 6, "three in a row once it is up"


@pytest.mark.parametrize("again", ["restarts", "started"])
async def test_an_application_that_keeps_restarting_is_not_up(waited, again):
    log = []
    turns = [(True, i, "t1") if again == "restarts" else (True, 0, f"t{i}") for i in range(20)]
    source, storage = coming(log, DOWN, *turns)  # off when the copy looks, then up
    w = app()
    with pytest.raises(backups.NotUp):
        await backups.create(w, new_record(w), source, storage, puller(log))


@pytest.mark.parametrize("how", ["left stopped", "was stopped", "had failed"])
async def test_one_not_asked_to_run_is_not_waited_for(waited, how):
    log = []
    source, storage = coming(log, DOWN)
    w = app(state={"was stopped": "stopped", "had failed": "failed"}.get(how, "running"))
    record = await backups.create(
        w, new_record(w), source, storage, puller(log), how == "left stopped"
    )
    assert record.state == "complete" and 3 not in waited


async def test_a_copy_that_fails_and_leaves_it_down_is_told_as_down(waited):
    log = []
    source, storage = coming(log, DOWN)
    w = app()
    with pytest.raises(backups.NotUp, match="The backup failed and Notes is not running"):
        await backups.create(w, new_record(w), source, storage, puller(log, fail_on=1))


def stored(log, *comes_back, **machine):
    """An application and its node in the store, and the operations on them."""
    store = cluster(
        ("a", "home", NodeState.HEALTHY, False), ("b", "home", NodeState.HEALTHY, False)
    )
    store.put("workload", "notes", app())
    source, storage = coming(log, *comes_back, **machine)
    return store, operations(log, store, source, storage, puller(log))


async def test_the_job_fails_the_record_stays_and_the_health_says_so_at_once(waited):
    log = []
    store, ops = stored(log, DOWN)
    with pytest.raises(backups.NotUp) as told:
        await ops.backup("notes")
    [record] = store.list("backup")
    assert record["state"] == "complete" and not record.get("error")
    assert store.get("workload", "notes")["state"] == "running", "as it should be"
    health = store.get("service", "wl-notes")
    assert health["health"] == "warning" and health["detail"] == str(told.value)
    assert health["workload_id"] == "notes" and health["host_id"] == "linux:a"


async def test_writing_the_health_leaves_what_the_round_counts(waited):
    log = []
    store, ops = stored(log, DOWN)
    store.put(
        "service",
        "wl-notes",
        {
            "id": "wl-notes",
            "name": "Notes",
            "workload_id": "notes",
            "host_id": "linux:a",
            "health": "critical",
            "checks": ["healthy", "unhealthy"],
            "restarts": 4,
            "restarting_since": "2026-12-01T10:00:00Z",
            "restarted_at": "2026-12-01T11:00:00Z",
        },
    )
    with pytest.raises(backups.NotUp) as told:
        await ops.backup("notes")
    health = store.get("service", "wl-notes")
    assert health["health"] == "critical", "it does not get better by being said"
    assert health["detail"] == str(told.value)
    assert health["checks"] == ["healthy", "unhealthy"] and health["restarts"] == 4
    assert health["restarted_at"].startswith("2026-12-01T11:00")


async def test_what_follows_a_complete_backup_still_happens(waited, monkeypatch):
    log = []
    _store, ops = stored(log, DOWN)
    done = []

    async def tidy(*_a):
        done.append("tidy")

    async def prune(*_a):
        done.append("prune")

    monkeypatch.setattr(ops, "tidy", tidy)
    monkeypatch.setattr(ops, "prune", prune)
    with pytest.raises(backups.NotUp):
        await ops.backup("notes")
    assert done == ["tidy", "prune"]


async def test_it_is_not_backed_up_again_for_it(waited):
    """Every try would stop the application once more."""
    log = []
    store, ops = stored(log, DOWN)
    with pytest.raises(backups.NotUp):
        await ops.backup("notes", "scheduled")
    [record] = store.list("backup")
    made = backups.Backup.model_validate(record)
    made.created_at = NIGHT - timedelta(hours=7)  # a failed one would be tried again
    assert "workload.backup" not in plans([made], NIGHT)


async def test_a_snapshot_that_cannot_be_stored_still_says_that_it_is_down(waited, monkeypatch):
    log = []
    source, storage = coming(log, DOWN)

    async def begin(record, *_a):
        record.format = backups.Format.RESTIC
        return ""

    async def refused(runner, operation, *_a, **_kw):
        if operation == "commit":
            raise RuntimeError("no room for the snapshot")
        return {}

    monkeypatch.setattr(backups, "_begin", begin)
    monkeypatch.setattr(backups, "store_call", refused)
    w = app()
    with pytest.raises(backups.NotUp) as told:
        await backups.create(w, new_record(w), source, storage, puller(log), key="k")
    said = str(told.value)
    assert said.startswith("The backup failed and Notes") and "no room" in said


async def test_a_look_that_breaks_off_leaves_the_backup_complete(waited, monkeypatch):
    log = []
    store, ops = stored(log, DOWN)

    async def lost(*_a):
        raise OSError("the node is gone")

    monkeypatch.setattr(backups, "_not_up", lost)
    with pytest.raises(OSError):
        await ops.backup("notes")
    [record] = store.list("backup")
    assert record["state"] == "complete" and not record.get("error")
