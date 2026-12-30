"""“Put back” for the data kept from before a restore (#1265)."""

import json

import pytest
from fastapi.testclient import TestClient

from opstend import actions
from opstend.api.app import build_app
from opstend.builder import trial
from opstend.config import Config
from opstend.core.jobs import NOTE, PERSON_WITH
from opstend.runtime import Runtime
from opstend.workloads import aside, comeback
from opstend.workloads.models import WorkloadState
from test_restore_aside import GB, aged, kept_copy, step

VOLUME = "opstend-notes-db"


async def copy_there(monkeypatch, state=WorkloadState.RUNNING, fails="", starts=True, **machine):
    log, store, ops = await kept_copy(monkeypatch)
    doc = store.get("workload", "notes") | {"state": state, "keep_stopped": False}
    store.put("workload", "notes", doc)
    host = ops.side("linux:a")[0].runner
    host.__dict__.update(machine)
    run = host.run
    asked = []

    async def answer(argv, *, input_data=None, **kw):
        if argv[-1] == "volume-aside" and (said := json.loads(input_data))["op"] == "back":
            asked.append(said)
            log.append("a: aside back")
            if fails:
                return type(await run(["true"]))(argv, 1, "", fails)
        return await run(argv, input_data=input_data, **kw)

    monkeypatch.setattr(host, "run", answer)

    async def observed(*_a, **_k):
        return type("Outcome", (), {"ok": starts, "error": "it does not answer"})()

    monkeypatch.setattr(trial, "observe", observed)
    [kept] = aside.entries(store)
    return log, store, ops, kept, asked


async def test_it_stops_keeps_what_is_there_puts_the_copy_back_and_starts(monkeypatch):
    log, store, ops, kept, asked = await copy_there(monkeypatch)
    out = await ops.put_back("notes", kept["id"], keep_old=True)
    stopped, saved = step(log, "podman stop"), step(log, f"aside copy {VOLUME}")
    assert stopped < saved < step(log, "aside back") < step(log, "podman start")
    assert asked == [
        {"op": "back", "copy": aside.PREFIX + kept["id"], "volume": VOLUME, "application": "notes"}
    ]
    assert len(aside.entries(store)) == 2, "what was there is kept, the copy stays"
    assert store.get("workload", "notes")["state"] == WorkloadState.RUNNING
    assert store.get(comeback.KIND, "notes") is None
    new = next(e for e in aside.entries(store) if e["id"] != kept["id"])
    assert aside.PREFIX + new["id"] in str(out[NOTE])


async def test_a_stopped_application_stays_stopped(monkeypatch):
    log, store, ops, kept, _ = await copy_there(monkeypatch, state=WorkloadState.STOPPED)
    await ops.put_back("notes", kept["id"], keep_old=True)
    assert not any("podman start" in line for line in log)
    assert store.get("workload", "notes")["state"] == WorkloadState.STOPPED


async def test_without_room_for_what_is_there_nothing_is_kept_of_it(monkeypatch):
    log, store, ops, kept, _ = await copy_there(monkeypatch)
    await ops.put_back("notes", kept["id"], keep_old=False)
    assert not any("aside copy" in line for line in log) and len(aside.entries(store)) == 1


async def test_a_promised_copy_that_cannot_be_made_changes_nothing(monkeypatch):
    log, store, ops, kept, asked = await copy_there(monkeypatch, broken=True)
    with pytest.raises(RuntimeError, match="nothing was changed"):
        await ops.put_back("notes", kept["id"], keep_old=True)
    assert asked == [] and step(log, "podman start")
    assert store.get("workload", "notes")["state"] == WorkloadState.RUNNING
    assert store.get(comeback.KIND, "notes") is None


async def test_a_copy_half_put_back_is_not_started_and_stays(monkeypatch):
    log, store, ops, kept, _ = await copy_there(monkeypatch, fails="No space left on device")
    with pytest.raises(RuntimeError, match="stays stopped"):
        await ops.put_back("notes", kept["id"], keep_old=True)
    assert not any("podman start" in line for line in log)
    assert store.get("workload", "notes")["state"] == WorkloadState.FAILED
    assert comeback.half_written(store, "notes") is not None
    assert kept["id"] in [e["id"] for e in aside.entries(store)]


async def test_an_application_that_does_not_start_hears_of_both(monkeypatch):
    _log, store, ops, kept, _ = await copy_there(monkeypatch, starts=False)
    with pytest.raises(RuntimeError) as failed:
        await ops.put_back("notes", kept["id"], keep_old=True)
    said = str(failed.value)
    assert all(aside.PREFIX + e["id"] in said for e in aside.entries(store))
    assert store.get("workload", "notes")["state"] == WorkloadState.FAILED


@pytest.mark.parametrize(
    "change",
    [{"complete": False}, {"until": "2020-01-01T00:00:00+00:00"}, {"host": "linux:other"}],
)
async def test_only_a_whole_copy_of_this_server_within_its_week(monkeypatch, change):
    log, store, ops, kept, _ = await copy_there(monkeypatch)
    aged(store, **change)
    with pytest.raises(RuntimeError):
        await ops.put_back("notes", kept["id"], keep_old=True)
    assert log == []


async def test_it_always_waits_for_a_person_and_says_what_it_does(monkeypatch):
    _log, store, _ops, kept, _ = await copy_there(monkeypatch)
    assert PERSON_WITH["workload.put_back_aside"] == "aside"
    say = {name: s for name, (_c, s) in actions.descriptions(store).items()}
    params = {"workload": "notes", "aside": kept["id"]}
    kept_first = str(say["workload.put_back_aside"](params | {"keep_old": True}))
    assert "stopped" in kept_first and "kept for 7 days" in kept_first
    why = {"why": "room", "bytes": 3 * GB, "free": GB, "keep": GB, "where": "/v"}
    lost = str(say["workload.put_back_aside"](params | {"keep_old": False, "keep_why": why}))
    assert "is lost" in lost


def test_the_page_asks_for_the_job_and_a_gone_copy_is_said():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        token = client.get("/api/session").json()["csrf"]
        client.headers["x-csrf-token"] = token
        kept = {
            "id": "0123456789ab", "application": "kuma", "name": "data", "host": "linux:nuc-a",
            "bytes": 1024, "made": "2027-01-01T00:00:00+00:00",
            "until": "2999-01-01T00:00:00+00:00", "complete": True,
        }  # fmt: skip
        rt.store.apply({"op": "meta", "key": aside.META, "value": json.dumps([kept])})
        url = "/api/workloads/kuma/actions"
        asked = client.post(url, json={"action": "put_back_aside", "aside": kept["id"]})
        assert asked.status_code == 200, asked.text
        [step_] = asked.json()["steps"]
        assert (
            step_["action"] == "workload.put_back_aside" and step_["params"]["aside"] == kept["id"]
        )
        gone = client.post(url, json={"action": "put_back_aside", "aside": "ffffffffffff"})
        assert gone.status_code == 404
