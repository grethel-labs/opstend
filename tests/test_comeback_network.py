"""Applying network rules, closing and reopening are one step: what is cut off or fails
leaves the application as it was (#953)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from opstend import actions
from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import TookBack, Untouched
from opstend.runtime import Runtime
from opstend.workloads import apply_settings, backends, comeback, manager
from opstend.workloads.backends.podman import PodmanBackend
from opstend.workloads.models import Workload
from test_app_updates import Updating, setup
from test_backups import app

NAME = "notes-web"
RULES = {"egress": "none", "lan": False}


class Fails(Updating):
    """The next `times` creations of the web container fail with `error`."""

    times = 0
    error: type[BaseException] | None = None
    removed = False  # what was removed is gone, until it is made again

    async def run(self, argv, **kw):
        if argv[:2] == ["podman", "rm"]:
            self.removed = True
        if argv[:2] == ["podman", "inspect"] and self.removed and "State" in argv[3]:
            await super().run(argv, **kw)
            return Result(argv, 0, "", "")
        if argv[:2] in (["podman", "run"], ["podman", "start"]):
            self.removed = False
        if argv[:2] == ["podman", "create"] and NAME in argv and self.times:
            self.times -= 1
            if self.error:
                raise self.error
            return Result(argv, 125, "", "no address left")
        return await super().run(argv, **kw)


def backend_with(monkeypatch, state="running", **machine):
    log, store, ops = setup(monkeypatch)
    runner = Fails(log, "a")
    for name, value in machine.items():
        setattr(runner, name, value)
    shown = type("Linux", (), {"runner": runner})
    backend = actions.LiveBackend(store, {}, {}, {"linux:a": shown()})

    async def write(command):
        store.apply(command)

    backend.write, backend.vault, backend.pull = write, ops.vault, ops.pull
    store.put("workload", "notes", store.get("workload", "notes") | {"state": state})
    return log, store, backend


def params(store):
    doc = store.get("workload", "notes")
    return {
        "workload": "notes",
        "network": {**doc.get("network", {}), **RULES},
        "connections": [],
    }


def rules(store):
    network = store.get("workload", "notes")["network"]
    return {k: network[k] for k in RULES}


async def test_the_new_rules_are_stored_and_the_application_runs_under_them(monkeypatch):
    log, store, backend = backend_with(monkeypatch)
    await backend.call("workload.network", params(store))
    assert rules(store) == RULES
    assert store.get("workload", "notes")["state"] == "running"
    assert [x for x in log if "podman create" in x and NAME in x]
    assert store.list(comeback.KIND) == []


async def test_rules_that_do_not_work_leave_the_old_ones(monkeypatch):
    _log, store, backend = backend_with(monkeypatch, times=1)
    before = store.get("workload", "notes")["network"]
    with pytest.raises(RuntimeError):
        await backend.call("workload.network", params(store))
    assert store.get("workload", "notes")["network"] == before
    assert store.get("workload", "notes")["state"] == "running"
    assert store.list(comeback.KIND) == []


async def test_a_cut_off_change_is_brought_back_with_the_old_rules(monkeypatch):
    log, store, backend = backend_with(monkeypatch, times=1, error=asyncio.CancelledError)
    before = store.get("workload", "notes")["network"]
    with pytest.raises(asyncio.CancelledError):
        await backend.call("workload.network", params(store))
    [left] = store.list(comeback.KIND)
    assert left["was_running"] and left["before"]["network"] == before

    async def quiet(mark):
        return True

    async def tell(mark, why):
        raise AssertionError(why)

    del log[:]
    ops = backend.backup_ops()
    await comeback.settle(store, backend.write, set, set(), quiet, ops.come_back, tell)
    assert store.get("workload", "notes")["network"] == before
    assert store.get("workload", "notes")["state"] == "running"
    assert store.list(comeback.KIND) == []


async def test_a_stopped_application_stays_stopped(monkeypatch):
    log, store, backend = backend_with(monkeypatch, state="stopped")
    await backend.call("workload.network", params(store))
    assert rules(store) == RULES
    assert store.get("workload", "notes")["state"] == "stopped"
    assert not [x for x in log if "podman start" in x]


async def test_closing_off_that_is_cut_off_ends_up_closed(monkeypatch):
    _log, store, backend = backend_with(monkeypatch, times=1, error=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await backend.call("workload.close", {"workload": "notes"})
    [left] = store.list(comeback.KIND)
    ports = [p for s in left["before"]["services"] for p in s["ports"]]
    assert ports and all(p["exposure"] == "internal" for p in ports)


def test_the_rules_are_not_stored_before_the_job_runs():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        w = app(id="station", host_id=rt.fleet().hosts()[0].id)
        rt.store.put("workload", w.id, w)
        before = rt.store.get("workload", w.id)["network"]
        r = client.put(
            "/api/workloads/station/network",
            json={"network": {**before, **RULES}, "connections": []},
        )
        assert r.status_code == 200, r.text
        job = r.json()
        assert [s["action"] for s in job["steps"]] == ["workload.network"]
        assert rt.store.get("workload", "station")["network"] == before


def test_a_failed_application_can_be_deployed_again_unless_its_data_is_half_written():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        w = app(id="station", host_id=rt.fleet().hosts()[0].id, state="running")
        rt.store.put("workload", w.id, w)

        def ask():
            return client.post("/api/workloads/station/actions", json={"action": "deploy"})

        assert ask().status_code == 409
        rt.store.put("workload", w.id, w.model_dump(mode="json") | {"state": "failed"})
        mark = comeback.Mark(
            id=w.id, host_id=w.host_id, before={}, after={}, was_running=True,
            phase=comeback.Phase.WRITING, asks=True,
        )  # fmt: skip
        rt.store.put(comeback.KIND, w.id, mark.model_dump(mode="json"))
        assert ask().status_code == 409
        rt.store.delete(comeback.KIND, w.id)
        r = ask()
        assert r.status_code == 200, r.text
        assert [s["action"] for s in r.json()["steps"]] == ["workload.deploy"]


class Sticks(Updating):
    """Containers cannot be removed."""

    async def run(self, argv, **kw):
        if argv[:2] == ["podman", "rm"] and NAME in argv:
            return Result(argv, 125, "", "device busy")
        return await super().run(argv, **kw)


async def test_a_closing_that_fails_to_stop_it_says_that_it_is_still_open(monkeypatch):
    _log, store, backend = backend_with(monkeypatch)
    side = backend.linux["linux:a"]
    side.runner = Sticks(side.runner.log, "a")
    with pytest.raises(RuntimeError):
        await backend.call("workload.close", {"workload": "notes"})
    doc = store.get("workload", "notes")
    assert not doc.get("closed_off")
    assert doc["state"] == "failed" and "still" in doc["message"]
    assert store.list(comeback.KIND) == []


async def test_a_closing_that_only_fails_to_start_it_again_stays_closed(monkeypatch):
    _log, store, backend = backend_with(monkeypatch)
    side = backend.linux["linux:a"]
    side.runner = Fails(side.runner.log, "a")
    side.runner.times = 1
    with pytest.raises(RuntimeError):
        await backend.call("workload.close", {"workload": "notes"})
    doc = store.get("workload", "notes")
    assert doc["closed_off"]
    assert doc["state"] == "failed" and "closed off" in doc["message"]


def client_with(**fields):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    client = TestClient(build_app(rt))
    w = app(id="station", host_id=rt.fleet().hosts()[0].id, **fields)
    rt.store.put("workload", w.id, w)
    return rt, client, w


def signed_in(client):
    client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]


def test_network_rules_of_an_application_that_is_nowhere_are_refused():
    rt, client, _w = client_with(state="draft")
    with client:
        signed_in(client)
        before = rt.store.get("workload", "station")["network"]
        r = client.put(
            "/api/workloads/station/network",
            json={"network": {**before, **RULES}, "connections": []},
        )
        assert r.status_code == 409, r.text
        assert rt.store.get("workload", "station")["network"] == before


def test_deploying_a_failed_first_install_again_installs_it(monkeypatch):
    from opstend.workloads import host_ufw

    async def needed(*_args):
        return host_ufw.Opens(ports=["8081"])

    monkeypatch.setattr(host_ufw, "needed", needed)
    _rt, client, _w = client_with(state="failed", never_held_data=True)
    with client:
        signed_in(client)
        r = client.post("/api/workloads/station/actions", json={"action": "deploy"})
        assert r.status_code == 200, r.text
        params = r.json()["steps"][0]["params"]
        assert params["fresh"] is True and params["opens"]


def test_a_move_that_asks_a_person_does_not_offer_to_deploy_again():
    rt, client, w = client_with(state="failed")
    with client:
        signed_in(client)
        assert client.get("/api/workloads/station").json()["deploy_blocked"] is False
        mark = comeback.Mark(
            id=w.id, host_id=w.host_id, other="linux:elsewhere", before={}, after={},
            was_running=True, asks=True,
        )  # fmt: skip
        rt.store.put(comeback.KIND, w.id, mark.model_dump(mode="json"))
        assert client.get("/api/workloads/station").json()["deploy_blocked"] is True


async def test_the_mark_of_a_move_is_there_before_the_application_says_it_moves(monkeypatch):
    _log, store, backend = backend_with(monkeypatch)
    there = type("Linux", (), {"runner": Fails([], "b")})
    backend.linux["linux:b"] = there()
    seen = []
    write = backend.write

    async def watched(command):
        if command.get("kind") == "workload" and command["data"]["state"] == "moving":
            seen.append(bool(store.list(comeback.KIND)))
        await write(command)

    async def pull(*_args):
        return {"manifest": {"started": 1, "files": {}}, "bytes": 1}

    backend.write, backend.pull = watched, pull
    await backend.call("workload.move", {"workload": "notes", "host": "linux:b"})
    assert seen == [True]


class Older(Fails):
    """A Podman that cannot change the restart policy in place (before 5.1)."""

    async def run(self, argv, **kw):
        if argv[:2] == ["podman", "update"]:
            await super().run(argv, **kw)
            return Result(argv, 125, "", "unrecognized command")
        return await super().run(argv, **kw)


async def test_an_older_podman_makes_the_moved_containers_on_the_new_host(monkeypatch):
    log, _store, backend = backend_with(monkeypatch)
    side = backend.linux["linux:a"]
    side.runner = Older(log, "a")
    backend.linux["linux:b"] = type("Linux", (), {"runner": Older(log, "b")})()

    async def pull(*_args):
        return {"manifest": {"started": 1, "files": {}}, "bytes": 1}

    backend.pull = pull
    del log[:]
    await backend.call("workload.move", {"workload": "notes", "host": "linux:b"})
    made = [x for x in log if x.startswith(("a: podman run", "a: podman create")) and NAME in x]
    assert made and all("--restart=no" in x for x in made), "the old host only stops"
    there = [x for x in log if x.startswith(("b: podman run", "b: podman create")) and NAME in x]
    assert len(there) > 1 and "--restart=always" in there[-1], "made again to change it"


async def test_a_restart_brings_the_fixed_address_back(monkeypatch):
    log, store, backend = backend_with(monkeypatch)
    doc = store.get("workload", "notes") | {"address": "10.0.0.60/24"}
    store.put("workload", "notes", doc)
    del log[:]
    await backend.call("workload.power", {"workload": "notes", "action": "restart"})
    taken = next(i for i, x in enumerate(log) if "service-address" in x)
    assert taken < next(i for i, x in enumerate(log) if "podman restart" in x)


@pytest.mark.parametrize("action", ["start", "restart"])
async def test_half_written_data_is_not_started_by_hand(monkeypatch, action):
    log, store, backend = backend_with(monkeypatch, state="failed")
    doc = store.get("workload", "notes")
    mark = comeback.Mark(
        id="notes", host_id=doc["host_id"], before=doc, after=doc, was_running=True,
        phase=comeback.Phase.WRITING, asks=True,
    )  # fmt: skip
    store.put(comeback.KIND, "notes", mark.model_dump(mode="json"))
    del log[:]
    with pytest.raises(RuntimeError, match="Restore a backup"):
        await backend.call("workload.power", {"workload": "notes", "action": action})
    assert not [x for x in log if "podman start" in x or "podman restart" in x]


async def test_a_task_that_another_leader_overtook_is_cancelled():
    """A node that led before may still wait in such a task (a copy that never ends);
    while it does, nothing is brought back once that node leads again."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.engine.taken_over = lambda job_id: job_id == "old"
    for job_id in ("old", "mine"):
        task = asyncio.create_task(asyncio.Event().wait())
        rt._active[job_id] = ("x", frozenset(), task)
    rt._drop_overtaken()
    await asyncio.sleep(0)
    assert rt._active["old"][2].cancelled() and not rt._active["mine"][2].done()
    rt._active["mine"][2].cancel()


class Gone(Fails):
    """A target that answers until `away`, and nothing after."""

    away = False

    async def run(self, argv, **kw):
        if self.away:
            raise ConnectionError("All connection attempts failed")
        return await super().run(argv, **kw)


async def test_a_target_that_dies_during_the_copy_is_cleaned_when_it_is_back(monkeypatch):
    """The mark stays, so what was made there goes once that host answers again."""
    log, store, backend = backend_with(monkeypatch)
    runner = Gone(log, "b")
    backend.linux["linux:b"] = type("Linux", (), {"runner": runner})()

    async def pull(*_args):
        runner.away = True
        raise RuntimeError("the copy broke off")

    backend.pull = pull
    with pytest.raises(RuntimeError, match="broke off"):
        await backend.call("workload.move", {"workload": "notes", "host": "linux:b"})
    [left] = store.list(comeback.KIND)
    assert left["cleanup"] and left["other"] == "linux:b"
    doc = store.get("workload", "notes")
    assert doc["state"] == "running" and doc["host_id"] == "linux:a"
    assert "broke off" in doc["message"] and "as soon as" in doc["message"]


class DiesAtStart(Gone):
    """A target that stops answering as its copy is started."""

    async def run(self, argv, **kw):
        if argv[:2] == ["podman", "start"]:
            self.away = True
        return await super().run(argv, **kw)


async def test_the_mark_says_that_the_copy_may_have_run(monkeypatch):
    log, store, backend = backend_with(monkeypatch)
    runner = DiesAtStart(log, "b")
    backend.linux["linux:b"] = type("Linux", (), {"runner": runner})()

    async def pull(*_args):
        return {"manifest": {}, "bytes": 0}

    backend.pull = pull
    with pytest.raises(RuntimeError):
        await backend.call("workload.move", {"workload": "notes", "host": "linux:b"})
    [left] = store.list(comeback.KIND)
    assert left["ran"] and left["phase"] == "down"


@pytest.mark.parametrize("ran", [False, True])
async def test_a_copy_that_may_have_run_keeps_its_data_when_it_goes_later(monkeypatch, ran):
    """What was written there while it ran alone is not thrown away."""
    log, store, ops = setup(monkeypatch)
    side, host = ops.side("linux:a")
    there = SimpleNamespace(runner=Fails(log, "b"))
    ops.side = lambda host_id: (there if host_id == "linux:b" else side, host)
    doc = store.get("workload", "notes")
    mark = comeback.Mark(
        id="notes",
        host_id="linux:a",
        other="linux:b",
        ran=ran,
        before=doc,
        after=doc | {"host_id": "linux:b"},
        was_running=True,
    )
    await ops.come_back(comeback.Action.MOVE_BACK, mark)
    assert any(line.startswith("b: podman rm") for line in log), log
    assert any(line.startswith("b: podman volume rm") for line in log) != ran, log
    assert ("was kept" in store.get("workload", "notes")["message"]) == ran


@pytest.mark.parametrize("state", ["running", "stopped"])
async def test_nothing_is_taken_away_when_the_data_is_not_there(monkeypatch, state):
    """Asked before the old containers go: the application stays as it is."""
    log, store, backend = backend_with(monkeypatch, state=state)
    store.put("workload", "notes", store.get("workload", "notes") | {"has_data": True})
    before = store.get("workload", "notes")["network"]
    run = backend.linux["linux:a"].runner.run

    async def without_volumes(argv, **kw):
        if argv[:3] == ["podman", "volume", "exists"]:
            return Result(argv, 1, "", "")
        return await run(argv, **kw)

    monkeypatch.setattr(backend.linux["linux:a"].runner, "run", without_volumes)
    with pytest.raises(RuntimeError, match="not on its host any more"):
        await backend.call("workload.network", params(store))
    assert not [x for x in log if "podman rm" in x or "podman create" in x]
    assert store.get("workload", "notes")["network"] == before
    assert store.get("workload", "notes")["state"] == state


async def test_a_change_that_fails_says_first_that_the_application_is_as_before(monkeypatch):
    _log, store, backend = backend_with(monkeypatch, times=1)
    with pytest.raises(RuntimeError) as told:
        await backend.call("workload.network", params(store))
    said = str(told.value)
    assert said.startswith("The change failed, and Notes is as before:")
    assert "no address left" in said
    assert isinstance(told.value, TookBack), "the job says that nothing is left to do"


@pytest.mark.parametrize("state", ["running", "failed"])
@pytest.mark.parametrize("key", ["none", "the same", "another"])
async def test_a_deployment_that_was_put_back_leaves_the_record_of_what_runs(
    monkeypatch, state, key
):
    """A record that says failed is not watched any more, although the application runs. But
    with another key for a service it uses, it does not run as before: the container that
    was started again has read that one."""
    _log, store, backend = backend_with(monkeypatch, state=state)
    asked = []

    async def uses(what, p):
        asked.append(what)
        return {"fields": {"secrets": {"LDAP_KEY": "k1" if key == "the same" else "k2"}}}

    if key != "none":
        wired = {"uses": [{"slot": "directory"}], "secrets": {"LDAP_KEY": "k1"}}
        store.put("workload", "notes", store.get("workload", "notes") | wired)
        backend.uses = uses
    before = store.get("workload", "notes")

    async def put_back(self, *a, **kw):
        raise manager.PutBack("Create the container: no address left")

    monkeypatch.setattr(PodmanBackend, "execute", put_back)
    with pytest.raises(RuntimeError, match="no address left") as told:
        await backend.call("workload.deploy", {"workload": "notes", "host": "linux:a"})
    now = store.get("workload", "notes")
    as_before = state == "running" and key != "another"
    assert isinstance(told.value, TookBack) is as_before
    assert ("Notes is as before" in str(told.value)) is as_before
    assert (now == before) is as_before and now["state"] == ("running" if as_before else "failed")
    # The key it may have read is not withdrawn, and the next try finds it in the record.
    assert asked == ([] if key == "none" else ["wire"])
    if key == "another":
        assert now["secrets"] == {"LDAP_KEY": "k2"}


async def test_a_change_that_cannot_be_taken_back_says_first_what_does_not_run(monkeypatch):
    _log, store, backend = backend_with(monkeypatch, times=2)
    before = store.get("workload", "notes")["network"]
    with pytest.raises(RuntimeError) as told:
        await backend.call("workload.network", params(store))
    said = str(told.value)
    assert said.startswith("Notes is not running now") and "no address left" in said
    assert not isinstance(told.value, TookBack | Untouched)
    doc = store.get("workload", "notes")
    assert doc["state"] == "failed" and doc["message"] == said and doc["network"] == before


@pytest.mark.parametrize("owner", ["notes", "another"])
async def test_installing_over_kept_data_that_fails_counts_it_as_data(monkeypatch, owner):
    """Kept data is not an installation that never held any: a later try must find it,
    and nothing may treat it as something that can go with the failed attempt. A volume
    of the same name that is another application's is not this one's data."""
    _log, store, backend = backend_with(monkeypatch, times=1)
    runner = backend.linux["linux:a"].runner
    run = runner.run

    async def labelled(argv, **kw):
        if argv[:3] == ["podman", "volume", "inspect"]:
            return Result(argv, 0, owner, "")
        return await run(argv, **kw)

    runner.run = labelled
    doc = store.get("workload", "notes")
    store.put("workload", "notes", doc | {"has_data": False, "state": "draft"})
    with pytest.raises(RuntimeError):
        await backend.call(
            "workload.deploy", {"workload": "notes", "host": "linux:a", "fresh": True}
        )
    doc = store.get("workload", "notes")
    assert doc["has_data"] is (owner == "notes")
    assert doc["never_held_data"] is (owner != "notes")


async def test_kept_data_of_only_some_volumes_is_still_data(monkeypatch):
    """A newer version with one volume more: what was kept counts and is guarded, the new
    volume never held anything and does not stand for lost data."""
    _log, store, backend = backend_with(monkeypatch, times=2)
    runner = backend.linux["linux:a"].runner
    run = runner.run
    present = {"opstend-notes-db"}

    async def volumes(argv, **kw):
        if argv[:3] == ["podman", "volume", "exists"]:
            return Result(argv, 0 if argv[3] in present else 1, "", "")
        if argv[:3] == ["podman", "volume", "inspect"]:
            return Result(argv, 0, "notes", "")
        return await run(argv, **kw)

    runner.run = volumes
    doc = store.get("workload", "notes")
    held = doc["services"][0]["volumes"][0]
    assert held["name"] == "db"
    doc["services"][0]["volumes"].append({**held, "name": "extra", "path": "/extra"})
    store.put("workload", "notes", doc | {"has_data": False, "state": "draft"})
    deploy = {"workload": "notes", "host": "linux:a"}

    with pytest.raises(RuntimeError):
        await backend.call("workload.deploy", deploy | {"fresh": True})
    doc = store.get("workload", "notes")
    assert doc["has_data"] is True and doc["never_held_data"] is False
    assert doc["kept_volumes"] == ["opstend-notes-db"]

    # Tried again: the new volume is no reason to refuse.
    with pytest.raises(RuntimeError) as again:
        await backend.call("workload.deploy", deploy)
    assert "not on its host" not in str(again.value)

    present.clear()
    with pytest.raises(RuntimeError) as gone:
        await backend.call("workload.deploy", deploy)
    assert "not on its host" in str(gone.value)


async def test_a_started_container_of_proxmox_gets_its_forwarders_before_it_is_checked(
    monkeypatch,
):
    """A change made while it was stopped replaced the guest, and that took them along."""
    _log, store, backend = backend_with(monkeypatch)
    said = []

    class Guest:
        def units(self, w):
            return [w.id]

        async def restart(self, runner, units, network="", check=True):
            said.append("start")
            return Result(units, 0, "", "")

    async def forward(*_a):
        said.append("forward")

    async def checks(*_a, **_kw):
        said.append("check")
        return []

    async def nothing(*_a, **_kw):
        return None

    monkeypatch.setattr(actions, "backend_for", lambda *_a: Guest())
    monkeypatch.setattr(backends, "publishes_on_host", lambda _w: False)
    monkeypatch.setattr(manager, "forward_ports", forward)
    monkeypatch.setattr(manager, "smoke_tests", checks)
    monkeypatch.setattr(apply_settings, "apply_all", nothing)
    wl = Workload.model_validate(store.get("workload", "notes"))
    await backend._start_app(wl)
    assert said == ["start", "forward", "check"]
