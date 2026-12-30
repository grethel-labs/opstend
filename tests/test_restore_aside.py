"""A restore without a safety backup keeps what it overwrites for a week (#1187)."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from opstend import actions, i18n
from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import NOTE
from opstend.runtime import Runtime
from opstend.workloads import aside, removal
from test_backups import Machine, app, lab, new_record, operations, puller, sides

GB = 1_000_000_000


class Keeps(Machine):
    """A host that copies volumes aside."""

    def __init__(self, log, free=50 * GB, broken=False):
        super().__init__(log, "a")
        self.free, self.broken = free, broken

    async def run(self, argv, *, input_data=None, **kw):
        if argv[-1] != "volume-aside":
            return await super().run(argv, input_data=input_data, **kw)
        asked = json.loads(input_data)
        self.log.append(f"a: aside {asked['op']} {asked.get('source', '')}".rstrip())
        if asked["op"] == "room":
            return Result(
                argv, 0, json.dumps({"bytes": GB, "free": self.free, "keep": GB, "where": "/v"}), ""
            )
        # The host's own check of the room (test_volume_aside).
        if asked["op"] == "copy" and (self.broken or self.free - GB < GB):
            return Result(argv, 1, "", "No space left on device")
        return Result(argv, 0, json.dumps({"bytes": GB}), "")


def setup(monkeypatch, **machine):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log: list[str] = []
    store, record = lab()
    source, storage = sides(log)
    source.runner = Keeps(log, **machine)
    return log, store, record, operations(log, store, source, storage, puller(log))


def step(log, text):
    return next(i for i, line in enumerate(log) if text in line)


async def test_the_old_data_is_copied_after_stopping_and_before_anything_is_written(monkeypatch):
    log, store, record, ops = setup(monkeypatch)
    await ops.restore(record.id, unsaved=True, keep_old=True)
    copied = step(log, "aside copy opstend-notes-db")
    assert step(log, "podman stop") < copied < step(log, "podman rm") < step(log, "copy backup:")
    [kept] = aside.entries(store)
    assert (kept["application"], kept["name"], kept["host"]) == ("notes", "db", "linux:a")
    assert kept["bytes"] == GB and kept["complete"] is True
    until = datetime.fromisoformat(kept["until"])
    assert timedelta(days=6, hours=23) < until - datetime.now(UTC) <= timedelta(days=7)
    assert "kept until" in store.get("workload", "notes")["message"]


@pytest.mark.parametrize("machine", [{"broken": True}, {"free": GB}])
async def test_old_data_that_cannot_be_kept_as_promised_stops_the_restore(monkeypatch, machine):
    log, store, record, ops = setup(monkeypatch, **machine)
    with pytest.raises(RuntimeError, match="nothing was changed"):
        await ops.restore(record.id, unsaved=True, keep_old=True)
    assert not any(line.startswith("copy ") or "podman rm" in line for line in log)
    assert step(log, "podman stop") < step(log, "podman start")  # it runs again
    assert aside.entries(store) == [] and store.get("workload", "notes")["state"] == "running"
    assert store.get("comeback", "notes") is None


async def test_without_the_promise_nothing_is_kept(monkeypatch):
    log, store, record, ops = setup(monkeypatch, free=0)
    await ops.restore(record.id, unsaved=True)
    assert not any("aside" in line for line in log) and aside.entries(store) == []


async def kept_copy(monkeypatch):
    log, store, record, ops = setup(monkeypatch)
    await ops.restore(record.id, unsaved=True, keep_old=True)
    del log[:]
    return log, store, ops


def aged(store, **changes):
    [kept] = aside.entries(store)
    store.apply({"op": "meta", "key": aside.META, "value": json.dumps([kept | changes])})


async def test_a_copy_goes_after_a_week_and_not_before(monkeypatch):
    log, store, ops = await kept_copy(monkeypatch)
    await ops.recover(set())
    assert aside.entries(store) and not any("aside" in line for line in log)
    aged(store, until=(datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    await ops.recover(set())
    assert "a: aside remove" in log and aside.entries(store) == []


async def test_half_a_copy_goes_once_no_job_works_on_it(monkeypatch):
    _log, store, ops = await kept_copy(monkeypatch)
    aged(store, complete=False)
    await ops.recover({"workload/notes"})
    assert aside.entries(store)
    await ops.recover(set())
    assert aside.entries(store) == []


async def test_a_copy_goes_with_the_application_s_data(monkeypatch):
    _log, store, ops = await kept_copy(monkeypatch)
    doc = store.get("workload", "notes") | {"state": "removed", "has_data": True}
    store.put("workload", "notes", doc)
    await ops.recover(set())
    assert aside.entries(store)  # removed, its data kept
    store.put("workload", "notes", doc | {"has_data": False})
    await ops.recover(set())
    assert aside.entries(store) == []


async def test_a_copy_on_a_host_out_of_reach_stays_listed(monkeypatch):
    _log, store, ops = await kept_copy(monkeypatch)
    aged(store, host="linux:gone")
    aged(store, until=(datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    await ops.recover(set())
    assert aside.entries(store)


async def test_the_preview_says_whether_the_old_data_is_kept(monkeypatch):
    _log, _store, record, ops = setup(monkeypatch)
    assert await ops.keeps_old(record.id) == {"why": ""}
    _log, _store, record, ops = setup(monkeypatch, free=GB)
    said = {"why": "room", "bytes": GB, "free": GB, "keep": GB, "where": "/v"}
    assert await ops.keeps_old(record.id) == said


async def test_a_host_that_cannot_keep_promises_nothing(monkeypatch):
    _log, _store, record, ops = setup(monkeypatch)

    run = ops.side("linux:a")[0].runner.run

    async def refused(argv, **kw):  # an agent of an earlier version refuses the command
        if argv[-1] == "volume-aside":
            raise PermissionError("not an OpsTend command")
        return await run(argv, **kw)

    monkeypatch.setattr(ops.side("linux:a")[0].runner, "run", refused)
    assert await ops.keeps_old(record.id) == {"why": "server"}


async def test_an_application_in_a_guest_cannot_keep_a_copy(monkeypatch):
    _log, store, record, ops = setup(monkeypatch)
    doc = store.get("workload", "notes") | {"runtime": "proxmox-lxc"}
    store.put("workload", "notes", doc)
    assert await ops.keeps_old(record.id) == {"why": "guest"}


async def test_a_copy_is_deleted_when_a_person_says_so(monkeypatch):
    log, store, ops = await kept_copy(monkeypatch)
    [kept] = aside.entries(store)
    await ops.delete_aside("notes", kept["id"])
    assert "a: aside remove" in log and aside.entries(store) == []
    with pytest.raises(RuntimeError, match="no longer"):
        await ops.delete_aside("notes", kept["id"])


async def test_the_job_says_whether_the_old_data_stays_and_why_not(monkeypatch):
    _log, store, _ops = await kept_copy(monkeypatch)
    say = {name: s for name, (_category, s) in actions.descriptions(store).items()}
    [record] = store.list("backup")
    params = {"workload": "notes", "backup": record["id"], "unsaved": True}
    restore = say["workload.restore"]
    kept = str(restore(params | {"keep_old": True}))
    assert "kept for 7 days" in kept and "is lost" not in kept
    why = {"why": "room", "bytes": 3 * GB, "free": 4 * GB, "keep": 2 * GB, "where": "/v"}
    full = str(restore(params | {"keep_old": False, "keep_why": why}))
    assert "is lost" in full and "stay as they are today. No copy of it is kept" in full
    assert "needs 3.0 GB" in full and "4.0 GB are free" in full and "2.0 GB must stay" in full
    assert "ask again" in full and ";" not in full
    old = str(restore(params | {"keep_old": False, "keep_why": {"why": "server"}}))
    assert "older OpsTend" in old and "room" not in old
    guest = str(restore(params | {"keep_old": False, "keep_why": {"why": "guest"}}))
    assert "virtual machine" in guest and "older" not in guest
    [copy] = aside.entries(store)
    gone = {"workload": "notes", "aside": copy["id"], "host": copy["host"]}
    assert "cannot be brought back" in str(say["workload.delete_aside"](gone))


async def test_the_second_copy_failing_takes_the_first_one_with_it(monkeypatch):
    log, store, _record, ops = setup(monkeypatch)
    runner = ops.side("linux:a")[0].runner
    write = ops.write
    copies = []
    run = runner.run

    async def second_fails(argv, input_data=None, **kw):
        if argv[-1] == "volume-aside" and b'"copy"' in input_data:
            copies.append(argv)
            if len(copies) == 2:
                return Result(argv, 1, "", "No space left on device")
        return await run(argv, input_data=input_data, **kw)

    monkeypatch.setattr(runner, "run", second_fails)
    with pytest.raises(RuntimeError, match="nothing was changed"):
        await aside.keep(
            write, store, runner, "notes", "linux:a",
            {"db": "opstend-notes-db", "files": "opstend-notes-files"},
        )  # fmt: skip
    assert aside.entries(store) == [] and log.count("a: aside remove") == 2


async def test_a_copy_that_cannot_be_deleted_now_is_tried_again(monkeypatch):
    _log, store, ops = await kept_copy(monkeypatch)
    [kept] = aside.entries(store)
    runner = ops.side("linux:a")[0].runner
    run = runner.run
    busy = [True]

    async def in_use(argv, input_data=None, **kw):
        if argv[-1] == "volume-aside" and busy[0]:
            return Result(argv, 1, "", "the copy is in use by a container and stays")
        return await run(argv, input_data=input_data, **kw)

    monkeypatch.setattr(runner, "run", in_use)
    with pytest.raises(RuntimeError, match="tries again"):
        await ops.delete_aside("notes", kept["id"])
    assert aside.entries(store)
    busy[0] = False
    await ops.recover(set())
    assert aside.entries(store) == []


@pytest.mark.parametrize(
    ("why", "said"), [("", "kept for 7 days"), ("server", "No copy of it is kept")]
)
def test_the_api_puts_it_into_the_job(monkeypatch, why, said):
    class Live:  # what the running service asks its backups for the preview
        async def data_gone(self, _workload):
            return False

        async def way_back(self, _record, _location):
            return None

        async def keeps_old(self, _backup):
            return {"why": why}

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    monkeypatch.setattr(rt.backend, "backup_ops", Live, raising=False)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        w = app(id="station", host_id=rt.fleet().hosts()[0].id)
        rt.store.put("workload", w.id, w)
        record = new_record(w)
        record.state = "complete"
        rt.store.put("backup", record.id, record)
        body = {"action": "restore", "backup": record.id, "unsaved": True}
        job = client.post("/api/workloads/station/actions", json=body).json()
    assert job["steps"][0]["params"]["keep_old"] is (not why)
    assert said in job["title"] and said in job["steps"][0]["title"]


async def test_the_finished_job_says_what_is_kept_and_how_to_get_it_back(monkeypatch):
    _log, store, record, ops = setup(monkeypatch)
    result = await ops.restore(record.id, unsaved=True, keep_old=True)
    [kept] = aside.entries(store)
    said = str(result[NOTE])
    assert "1.0 GB" in said and kept["until"][:10] in said and "a" in said
    assert (
        f"sudo opstend volume-aside-back opstend-aside-{kept['id']} opstend-notes-db --replace"
        in said
    )
    assert "Delete now" in said and "Stop the application" in said


async def test_the_host_s_reason_is_said_in_the_reader_s_language(monkeypatch):
    _log, _store, record, ops = setup(monkeypatch)
    runner = ops.side("linux:a")[0].runner
    run = runner.run

    async def full(argv, input_data=None, **kw):
        if argv[-1] == "volume-aside" and b'"copy"' in input_data:
            said = {"reason": "full", "free": GB, "keep": 3 * GB}
            return Result(argv, 1, "", json.dumps(said))
        return await run(argv, input_data=input_data, **kw)

    monkeypatch.setattr(runner, "run", full)
    with pytest.raises(RuntimeError) as refused:
        await ops.restore(record.id, unsaved=True, keep_old=True)
    said = i18n.said(refused.value, 500)
    german = i18n.render({"t": said.template, "p": said.params}, "de")
    assert "frei" in german and "free" not in german and "reason" not in german


async def test_an_application_gets_the_stop_time_it_asks_for_before_its_data_is_copied(monkeypatch):
    log, _store, record, ops = setup(monkeypatch)
    runner = ops.side("linux:a")[0].runner
    run = runner.run

    async def slow_to_end(argv, **kw):
        if argv[:2] == ["podman", "inspect"] and "StopTimeout" in argv[3]:
            return Result(argv, 0, "".join("120\n" for _ in argv[4:]), "")
        return await run(argv, **kw)

    monkeypatch.setattr(runner, "run", slow_to_end)
    await ops.restore(record.id, unsaved=True, keep_old=True)
    stopped = [line for line in log[: step(log, "aside copy")] if "podman stop" in line]
    kept = [line for line in stopped if "-in-" not in line]
    assert kept and all("--time 120" in line for line in kept)
    assert all("--time 5" in line for line in stopped if line not in kept)


async def test_the_preview_of_removing_with_data_says_that_the_kept_copies_go(monkeypatch):
    _log, store, record, ops = setup(monkeypatch)
    app = record.workload_id
    before = removal.goes(store, app, True, False)
    await ops.restore(record.id, unsaved=True, keep_old=True)
    said = [line for line in removal.goes(store, app, True, False) if line not in before]
    assert said == ["1 copy of its data kept from before a restore goes too."]
    assert not any("of its data kept" in line for line in removal.goes(store, app, False, True))
