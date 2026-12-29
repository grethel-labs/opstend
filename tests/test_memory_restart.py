"""Starting again what stands because its machine ran out of memory: offered, never done."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import PERSON, Job, JobState, Step, Untouched
from opstend.core.models import Guest, GuestKind, Host, Nic, Observed, Platform
from opstend.core.store import Store
from opstend.memory_guard import events, restart
from opstend.runtime import Runtime
from opstend.state import Fleet

NOW = 1_800_000_000


def facts(free_mb: int, **configured: Any) -> Any:
    said = {"memory": {"available_mb": free_mb}, "configured": configured}

    async def run(*_: object, **__: object) -> SimpleNamespace:
        return SimpleNamespace(code=0, stdout=json.dumps(said))

    return SimpleNamespace(run=run)


def guest(ident: str, vmid: int, state: str = "stopped", **more: Any) -> dict[str, Any]:
    return Guest(
        id=ident, host_id="linux:a", kind=GuestKind.VM, native_id=str(vmid), name=ident,
        state=state, observed=Observed(source="x", observed_at=datetime.fromtimestamp(NOW, UTC)),
        **more,
    ).model_dump(mode="json")  # fmt: skip


def end(vmid: int, ago: int = 600, kind: str = "vm", **of: Any) -> dict[str, Any]:
    return {"at": NOW - ago, "pid": vmid, "limit": False,
            "of": {"kind": kind, "id": str(vmid), "name": "x", **of}}  # fmt: skip


def world(*ended: dict[str, Any], free: int = 16000, **configured: Any) -> Any:
    store = Store()
    for ident, name in (("linux:a", "nuc"), ("linux:web", "web")):
        host = Host(id=ident, name=name, platform=Platform.LINUX, address="192.0.2.1",
                    macs=["aa:bb"] if ident == "linux:web" else [])  # fmt: skip
        store.put("host", ident, host.model_dump(mode="json"))
    store.put("guest", "directory", guest("directory", 100, tags=["opstend-directory"]))
    store.put("guest", "web", guest("web", 104, nics=[Nic(name="net0", mac="AA:BB")]))
    store.put(events.KIND, "linux:a", {"id": "linux:a", "events": list(ended)})
    configured = configured or {"vm/100": {"mb": 4096, "balloon": False}}
    return SimpleNamespace(
        store=store, demo=False, fleet=lambda: Fleet(store),
        host_runner=lambda _: facts(free, **configured),
    )  # fmt: skip


def offered(rt: Any, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    monkeypatch.setattr(restart.time, "time", lambda: NOW)
    return asyncio.run(restart.wanted(rt))


def app(rt: Any, ident: str, host: str, state: str = "stopped", **more: Any) -> None:
    rt.store.put("workload", ident, {"id": ident, "name": ident, "host_id": host,
                                     "state": state, "resources": {"memory_mb": 512}, **more})  # fmt: skip


def test_each_thing_that_stands_is_offered_to_a_person(monkeypatch: pytest.MonkeyPatch) -> None:
    rt = world(end(100), end(104))
    app(rt, "shop", "linux:web", "running")
    found = offered(rt, monkeypatch)
    assert [f["target"] for f in found] == ["guest/directory", "guest/web"]
    assert all(f["ask"] for f in found)
    assert all(f["category"] == "power" and "started by itself" in str(f["rule"]) for f in found)
    (step,) = found[0]["steps"]
    assert (step.action, step.params) == (
        "guest.power", {"action": "start", "fits": 4096, PERSON: True, "guest": "directory"},
    )  # fmt: skip
    assert "On nuc memory ran out" in str(found[0]["reason"])
    assert "There is memory for it" in str(found[0]["reason"])
    assert "it carries shop" in str(found[1]["reason"])


def test_too_little_memory_is_said_and_ballooning_is_not_guessed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rt = world(end(100), free=3000)
    assert "3.1 GB were missing" in str(offered(rt, monkeypatch)[0]["reason"])
    rt = world(end(100), free=9000, **{"vm/100": {"mb": 4096, "balloon": True}})
    assert "How much it takes is not known" in str(offered(rt, monkeypatch)[0]["reason"])


def test_it_goes_once_it_runs_or_a_person_stopped_it(monkeypatch: pytest.MonkeyPatch) -> None:
    rt = world(end(100))
    rt.store.put("guest", "directory", guest("directory", 100, "running"))
    assert offered(rt, monkeypatch) == []
    rt = world(end(100))
    rt.store.put("job", "1", {
        "id": "1", "state": "succeeded",
        "created_at": datetime.fromtimestamp(NOW - 60, UTC).isoformat(),
        "steps": [{"action": "guest.power", "params": {"guest": "directory", "action": "stop"}}],
    })  # fmt: skip
    assert offered(rt, monkeypatch) == []
    assert offered(world(end(100, ago=30 * 86400)), monkeypatch) == []


def test_what_came_down_with_its_guest_follows_once_the_guest_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rt = world(end(104))
    app(rt, "shop", "linux:web")
    app(rt, "off", "linux:web", keep_stopped=True)
    assert [f["target"] for f in offered(rt, monkeypatch)] == ["guest/web"]  # the guest first
    rt.store.put("guest", "web", guest("web", 104, "running", nics=[Nic(name="net0", mac="aa:bb")]))
    (found,) = offered(rt, monkeypatch)
    assert found["target"] == "workload/shop" and found["steps"][0].action == "workload.power"


def test_an_application_ended_on_its_machine_and_again_soon_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    container = {"kind": "container", "app": "shop"}
    rt = world(end(1, 3000, **container), end(2, 600, **container))
    app(rt, "shop", "linux:a", "failed")
    (found,) = offered(rt, monkeypatch)
    assert found["target"] == "workload/shop"
    assert "ended again within an hour" in str(found["reason"])


def test_what_else_needs_a_person_names_the_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    rt = world(end(100))
    monkeypatch.setattr(restart.time, "time", lambda: NOW)
    other = SimpleNamespace(id="directory-unreachable", target="system/directory", detail="Gone.")
    restart.explain(rt, [other])
    assert str(other.detail).startswith("Gone. Cause: directory: On nuc memory ran out")


@pytest.mark.parametrize(
    ("free", "native", "fits", "starts"),
    [(8000, "vm/100", 4096, True), (5000, "vm/100", 4096, False), (8000, "", 7000, False),
     (3000, "", 0, True), (1000, "", 0, False)],
)  # fmt: skip
def test_the_offered_start_looks_again(free: int, native: str, fits: int, starts: bool) -> None:
    runner = facts(free, **{"vm/100": {"mb": 4096, "balloon": False}})
    try:
        asyncio.run(restart.check(runner, {"fits": fits}, 2048, native))
    except Untouched as exc:
        said = "missing" if native or fits else "how much it takes is not known"
        assert not starts and said in str(exc)
    else:
        assert starts


def test_without_a_measure_the_offered_start_does_not_start() -> None:
    with pytest.raises(Untouched):
        asyncio.run(restart.check(None, {"fits": 0}, 2048, ""))


@pytest.mark.parametrize(
    ("native", "fits", "configured"),
    [("vm/100", 0, {}), ("vm/100", 0, {"vm/100": {"mb": 4096, "balloon": True}}), ("", 0, {})],
)
def test_a_need_nobody_knows_is_not_called_zero(
    native: str, fits: int, configured: dict[str, Any]
) -> None:
    with pytest.raises(Untouched) as refused:
        asyncio.run(restart.check(facts(1000, **configured), {"fits": fits}, 2048, native))
    assert "not known" in str(refused.value)
    assert "takes 0" not in str(refused.value)


@pytest.mark.parametrize("older", ["refused", "failed"])
def test_the_measure_asks_for_little_and_falls_back_for_an_older_version(older: str) -> None:
    asked: list[list[str]] = []
    said = {"memory": {"available_mb": 5000}, "configured": {}}

    async def run(argv: list[str], **_: object) -> SimpleNamespace:
        asked.append(argv[1:])
        if "--quick" not in argv:
            return SimpleNamespace(code=0, stdout=json.dumps(said))
        if older == "refused":
            raise PermissionError("opstend is not allowed through the agent")
        return SimpleNamespace(code=2, stdout="")

    assert asyncio.run(restart.measure(SimpleNamespace(run=run))) == (5000, {})
    assert asked == [["memory-facts", "--quick"], ["memory-facts"]]


def test_a_host_that_does_not_answer_in_time_is_not_asked_twice() -> None:
    asked: list[list[str]] = []

    async def run(argv: list[str], **_: object) -> SimpleNamespace:
        asked.append(argv[1:])
        raise RuntimeError("timed out")

    assert asyncio.run(restart.measure(SimpleNamespace(run=run))) == (None, {})
    assert asked == [["memory-facts", "--quick"]]


def test_start_all_the_same_is_a_job_of_its_own_for_that_one_start() -> None:
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        vm = next(g for g in rt.store.list("guest") if g["state"] == "stopped")
        step = Step(action="guest.power",
                    params={"guest": vm["id"], "action": "start", "fits": 4096})  # fmt: skip
        held = Job(id="held", title="Start it again", category="power",
                   target=f"guest/{vm['id']}", steps=[step])  # fmt: skip
        rt.store.put("job", "held", held.model_dump(mode="json"))
        assert client.post("/api/jobs/held/start-anyway").status_code == 409  # not failed
        held.state = JobState.FAILED
        rt.store.put("job", "held", held.model_dump(mode="json"))
        made = client.post("/api/jobs/held/start-anyway")
        assert made.status_code == 200, made.text
        (again,) = made.json()["steps"]
        assert made.json()["state"] == "awaiting_approval"
        assert again["params"] == {"guest": vm["id"], "action": "start", PERSON: True}
