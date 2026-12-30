"""“Put back” for the data kept from before a restore (#1265)."""

import json

import pytest
from fastapi.testclient import TestClient

from opstend import actions
from opstend.api.app import build_app
from opstend.builder import trial
from opstend.config import Config
from opstend.core.jobs import NOTE, PERSON_WITH, Untouched
from opstend.runtime import Runtime
from opstend.workloads import aside, comeback
from opstend.workloads.models import WorkloadState
from test_restore_aside import GB, aged, kept_copy, step

VOLUME = "opstend-notes-db"


def volumes(*names):
    return [{"copy": aside.PREFIX + i, "volume": f"opstend-notes-{n}"} for n, i in names]


def second(store, **changes):
    """The restore overwrote a second volume: its copy belongs to the same one."""
    [first] = aside.entries(store)
    other = first | {"id": "abcabcabcabc", "name": "files"} | changes
    store.apply({"op": "meta", "key": aside.META, "value": json.dumps([first, other])})


async def copy_there(
    monkeypatch, state=WorkloadState.RUNNING, check="", fails="", starts=True, **machine
):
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
            log.append("a: aside check" if said["check"] else "a: aside back")
            broke = fails[0] if isinstance(fails, list) and fails else fails or ""
            failed = check if said["check"] else broke
            result = type(await run(["true"]))
            if failed:
                return result(argv, 1, "", failed)
            return result(argv, 0, json.dumps({"why": ""}), "")
        return await run(argv, input_data=input_data, **kw)

    monkeypatch.setattr(host, "run", answer)

    async def observed(*_a, **_k):
        return type("Outcome", (), {"ok": starts, "error": "it does not answer"})()

    monkeypatch.setattr(trial, "observe", observed)
    kept = aside.entries(store)[0]
    return log, store, ops, kept, asked


def state_of(store):
    return store.get("workload", "notes")["state"]


async def test_it_stops_keeps_what_is_there_puts_the_copy_back_and_starts(monkeypatch):
    log, store, ops, kept, asked = await copy_there(monkeypatch)
    out = await ops.put_back("notes", kept["id"], keep_old=True)
    looked, stopped = step(log, "aside check"), step(log, "podman stop")
    saved = step(log, f"aside copy {VOLUME}")
    assert looked < stopped < saved < step(log, "aside back") < step(log, "podman start")
    assert asked[-1] == {
        "op": "back",
        "application": "notes",
        "pairs": volumes(("db", kept["id"])),
        "keep": False,
        "check": False,
    }
    assert len(aside.entries(store)) == 2, "what was there is kept, the copy stays"
    assert state_of(store) == WorkloadState.RUNNING
    assert store.get(comeback.KIND, "notes") is None
    new = next(e for e in aside.entries(store) if e["id"] != kept["id"])
    assert str(out[NOTE]).startswith("The data from before the restore is back in “db”.")
    assert aside.PREFIX + new["id"] in str(out[NOTE])


async def test_all_volumes_of_one_restore_go_back_together(monkeypatch):
    log, store, ops, kept, asked = await copy_there(monkeypatch)
    second(store)
    await ops.put_back("notes", "abcabcabcabc", keep_old=True)
    both = volumes(("db", kept["id"]), ("files", "abcabcabcabc"))
    assert asked[-1]["pairs"] == both
    assert step(log, "aside copy opstend-notes-db") < step(log, "aside back")
    assert step(log, "aside copy opstend-notes-files") < step(log, "aside back")
    new = [e for e in aside.entries(store) if e["id"] not in (kept["id"], "abcabcabcabc")]
    assert len(new) == 2 and aside.set_of(new[0]) == aside.set_of(new[1])


async def test_entries_from_before_belong_together_by_their_week(monkeypatch):
    _log, store, ops, kept, asked = await copy_there(monkeypatch)
    [only] = aside.entries(store)
    old = {k: v for k, v in only.items() if k not in ("set", "names")}
    store.apply({"op": "meta", "key": aside.META, "value": json.dumps([old])})
    second(store)
    await ops.put_back("notes", kept["id"], keep_old=False)
    assert len(asked[-1]["pairs"]) == 2


async def test_a_set_with_a_copy_gone_is_refused_and_names_it(monkeypatch):
    log, store, ops, kept, _ = await copy_there(monkeypatch)
    aged(store, names=["db", "files"])
    with pytest.raises(RuntimeError, match=r"files.*by hand"):
        await ops.put_back("notes", kept["id"], keep_old=True)
    assert not any("podman stop" in x for x in log)


async def test_a_stopped_application_is_not_called_running(monkeypatch):
    _log, _store, ops, kept, _ = await copy_there(
        monkeypatch, state=WorkloadState.STOPPED, check="unknown operation"
    )
    with pytest.raises(Untouched) as failed:
        await ops.put_back("notes", kept["id"], keep_old=True)
    assert str(failed.value).startswith("Nothing was changed: ")


@pytest.mark.parametrize(
    ("said", "heard"),
    [("unknown operation", "older"), ('{"reason": "full", "free": 1, "keep": 2}', "free")],
)
async def test_what_the_host_will_not_do_is_heard_before_anything_stops(monkeypatch, said, heard):
    log, store, ops, kept, _ = await copy_there(monkeypatch, check=said)
    with pytest.raises(Untouched, match=rf"Nothing was changed and Notes is running:.*{heard}"):
        await ops.put_back("notes", kept["id"], keep_old=True)
    assert "a: aside check" in log and not any("podman stop" in x for x in log)
    assert state_of(store) == WorkloadState.RUNNING
    assert store.get(comeback.KIND, "notes") is None


async def test_nothing_touched_on_the_host_starts_the_application_again(monkeypatch):
    said = '{"reason": "untouched", "error": "no container uses it"}'
    log, store, ops, kept, _ = await copy_there(monkeypatch, fails=said)
    with pytest.raises(Untouched, match=r"Nothing was changed and Notes is running.*no container"):
        await ops.put_back("notes", kept["id"], keep_old=True)
    assert step(log, "aside back") < step(log, "podman start")
    assert state_of(store) == WorkloadState.RUNNING
    assert store.get(comeback.KIND, "notes") is None


async def test_a_stopped_application_stays_stopped(monkeypatch):
    log, store, ops, kept, _ = await copy_there(monkeypatch, state=WorkloadState.STOPPED)
    await ops.put_back("notes", kept["id"], keep_old=True)
    assert not any("podman start" in line for line in log)
    assert state_of(store) == WorkloadState.STOPPED


async def test_without_room_for_what_is_there_nothing_is_kept_of_it(monkeypatch):
    log, store, ops, kept, _ = await copy_there(monkeypatch)
    out = await ops.put_back("notes", kept["id"], keep_old=False)
    assert "is back in “db”" in str(out[NOTE])
    assert not any("aside copy" in line for line in log) and len(aside.entries(store)) == 1


async def test_a_promised_copy_that_cannot_be_made_changes_nothing(monkeypatch):
    log, store, ops, kept, asked = await copy_there(monkeypatch, broken=True)
    with pytest.raises(Untouched, match="nothing was changed"):
        await ops.put_back("notes", kept["id"], keep_old=True)
    assert [a["check"] for a in asked] == [True] and step(log, "podman start")
    assert state_of(store) == WorkloadState.RUNNING
    assert store.get(comeback.KIND, "notes") is None


async def test_a_copy_half_put_back_is_not_started_and_stays(monkeypatch):
    log, store, ops, kept, _ = await copy_there(monkeypatch, fails="No space left on device")
    with pytest.raises(RuntimeError, match="stays stopped"):
        await ops.put_back("notes", kept["id"], keep_old=True)
    assert not any("podman start" in line for line in log)
    assert state_of(store) == WorkloadState.FAILED
    assert comeback.half_written(store, "notes") is not None
    assert kept["id"] in [e["id"] for e in aside.entries(store)]


async def test_an_application_that_does_not_start_hears_of_both(monkeypatch):
    _log, store, ops, kept, _ = await copy_there(monkeypatch, starts=False)
    with pytest.raises(RuntimeError) as failed:
        await ops.put_back("notes", kept["id"], keep_old=True)
    said = str(failed.value)
    assert all(aside.PREFIX + e["id"] in said for e in aside.entries(store))
    assert state_of(store) == WorkloadState.FAILED


async def test_deleting_takes_the_whole_set(monkeypatch):
    log, store, ops, kept, _ = await copy_there(monkeypatch)
    second(store)
    say = {name: s for name, (_c, s) in actions.descriptions(store).items()}
    gone = str(say["workload.delete_aside"]({"workload": "notes", "aside": kept["id"]}))
    assert "db, files" in gone
    await ops.delete_aside("notes", kept["id"])
    assert aside.entries(store) == [] and log.count("a: aside remove") == 2


@pytest.mark.parametrize(
    "change",
    [{"complete": False}, {"until": "2020-01-01T00:00:00+00:00"}, {"host": "linux:other"}],
)
async def test_only_a_whole_copy_of_this_server_within_its_week(monkeypatch, change):
    log, store, ops, kept, _ = await copy_there(monkeypatch)
    aged(store, **change)
    with pytest.raises(RuntimeError):
        await ops.put_back("notes", kept["id"], keep_old=True)
    assert not any("podman stop" in x for x in log)


async def test_it_always_waits_for_a_person_and_says_what_it_does(monkeypatch):
    _log, store, _ops, kept, _ = await copy_there(monkeypatch)
    second(store)
    assert PERSON_WITH["workload.put_back_aside"] == "aside"
    say = {name: s for name, (_c, s) in actions.descriptions(store).items()}
    params = {"workload": "notes", "aside": kept["id"]}
    kept_first = str(say["workload.put_back_aside"](params | {"keep_old": True}))
    assert "stopped" in kept_first and "kept for 7 days" in kept_first and "db, files" in kept_first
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


async def test_a_cut_off_put_back_names_both_states_in_the_reader_s_words(monkeypatch):
    _log, store, ops, kept, _ = await copy_there(monkeypatch, fails='{"reason": "copy"}')
    with pytest.raises(RuntimeError) as failed:
        await ops.put_back("notes", kept["id"], keep_old=True)
    said = str(failed.value)
    assert "(The copy could not be made)." in said
    assert all(aside.PREFIX + e["id"] in said for e in aside.entries(store) if e != kept)
    assert len(aside.entries(store)) == 2


async def test_putting_back_again_keeps_no_half_state_and_starts_what_ran(monkeypatch):
    broken = ['{"reason": "copy"}']
    log, store, ops, kept, _ = await copy_there(monkeypatch, fails=broken)
    with pytest.raises(RuntimeError):
        await ops.put_back("notes", kept["id"], keep_old=True)
    assert await ops.keeps_before_put_back("notes", kept["id"]) == {"why": "half"}
    with pytest.raises(Untouched, match="half written"):
        await ops.put_back("notes", kept["id"], keep_old=True)
    broken.clear()  # the disk works again
    del log[:]
    await ops.put_back("notes", kept["id"], keep_old=False)
    assert not any("aside copy" in line for line in log)
    assert step(log, "aside back") < step(log, "podman start")
    assert state_of(store) == WorkloadState.RUNNING
    assert store.get(comeback.KIND, "notes") is None
    say = {name: s for name, (_c, s) in actions.descriptions(store).items()}
    params = {"workload": "notes", "aside": kept["id"], "keep_old": False}
    half = str(say["workload.put_back_aside"](params | {"keep_why": {"why": "half"}}))
    assert "half written and is not kept" in half
