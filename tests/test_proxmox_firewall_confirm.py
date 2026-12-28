"""A person confirms the first enabling of a Proxmox firewall (#713): OpsTend's checks prove
that OpsTend gets in, not that a person does. Nobody confirms: the host's timer turns it off.
Also when OpsTend restarts meanwhile."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from opstend.api import proxmox_api
from opstend.cluster.consensus import Role
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, JobState, Step
from opstend.proxmox import firewall, firewall_confirm, firewall_job
from opstend.proxmox.firewall import Place
from opstend.proxmox.firewall_write import Change, ChangeError
from test_proxmox_firewall_job import CLUSTER, dropped, on_enabling, world

ME = "198.51.100.7"


def turn_on(**more: Any) -> Change:
    return Change(scope="cluster", options={"enable": 1}, **more)


class House:
    """One OpsTend node with its engine; `restart` is the next process with the same store."""

    def __init__(self, tmp_path):
        self.fake, self.agent, self.rt, action = world(tmp_path)
        self.rt.raft = SimpleNamespace(role=Role.LEADER, term=1)
        self.rt.write = self.rt.store.write
        self.rt.audit = AuditLog(tmp_path / "audit.log")
        self.tasks: list[asyncio.Task[Any]] = []
        self.start(action)

    def start(self, action) -> None:
        self.action = action
        action.ask_seconds = 0.01
        registry = ActionRegistry()
        registry.register(action)
        raft = self.rt.raft
        self.rt.engine = Engine(
            self.rt.store, self.rt.audit, registry, writer=self.rt.write,
            term=lambda: raft.term, is_leader=lambda: raft.role == Role.LEADER,
        )  # fmt: skip

    async def approved(self, change: Change, person: str = "anna") -> str:
        job = firewall_job.build(self.rt, CLUSTER, change, "anna", [ME], {}, person)
        job = await self.rt.engine.preview(job)
        self.effect = job.steps[0].effect
        await self.rt.engine.approve(job.id, "anna", job.fingerprint, in_person=True)
        return job.id

    def run(self, job_id: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(self.rt.engine.run(job_id))
        self.tasks.append(task)
        return task

    async def restart(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()
        self.rt.raft = SimpleNamespace(role=Role.LEADER, term=self.rt.raft.term + 1)
        action = firewall_job.FirewallWrite(self.rt)
        action.watch_seconds = action.poll_seconds = 0
        self.start(action)

    async def until_ready(self, job_id: str) -> dict[str, Any]:
        for _ in range(500):
            found = firewall_confirm.waiting(self.rt)
            if found and found[0]["ready"] and "waits for you" in self.job(job_id).message:
                return found[0]
            await asyncio.sleep(0.01)
        raise AssertionError(self.job(job_id))

    def job(self, job_id: str):
        return self.rt.engine.get(job_id)

    def timer_fires(self) -> str:
        armed = next(r["id"] for r in self.agent.requests if r["op"] == "arm")
        # The real one runs `pvesh set`; the fake Proxmox gets the same value.
        state = self.agent.guard.rollback(armed)
        if state == "rolled_back":
            self.fake.level("/cluster/firewall").options.pop("enable", None)
        return state

    async def on(self) -> bool:
        level = await firewall.read_level(self.fake.client(), Place("cluster"))
        return firewall.text(level.options.get("enable", "0")) == "1"


# -- who confirms ---------------------------------------------------------------------------


def built(rt, change: Change, person: str = "") -> dict[str, Any]:
    return firewall_job.build(rt, CLUSTER, change, "anna", [ME], {}, person).steps[0].params


def test_the_person_confirms_what_they_turn_on_in_the_web_app(tmp_path):
    _fake, _agent, rt, _action = world(tmp_path)
    asked = built(rt, turn_on(), "anna")["change"]
    assert asked["confirm"] == "person" and asked["deadline"] == 600
    assert "confirm" not in built(rt, turn_on())["change"]  # a token, or Zorec
    assert "confirm" not in built(rt, turn_on(confirm="opstend"), "anna")["change"]
    assert built(rt, turn_on(confirm="person"))["change"]["confirm"] == "person"
    assert "confirm" not in built(rt, Change(scope="cluster", management=["10.5.0.0/24"]), "anna")


@pytest.mark.parametrize("seconds", [0, 179, 1801])
def test_a_person_gets_a_sensible_time(tmp_path, seconds):
    _fake, _agent, rt, _action = world(tmp_path)
    with pytest.raises(ChangeError, match="between 3 and 30 minutes"):
        built(rt, turn_on(deadline=seconds), "anna")


def test_only_the_firewall_of_the_hosts_waits_for_a_person(tmp_path):
    _fake, _agent, rt, _action = world(tmp_path)
    guest = Change(scope="guest", name="pve:home:9740", options={"enable": 1}, confirm="person")
    with pytest.raises(ChangeError, match="comes on"):
        built(rt, guest, "anna")


def test_while_a_node_is_of_an_earlier_version_opstend_confirms(tmp_path):
    """It would confirm to the host by itself: a promise nobody keeps is not made."""
    _fake, _agent, rt, _action = world(tmp_path)
    rt.fleet().nodes()[0].features = []
    assert "confirm" not in built(rt, turn_on(), "anna")["change"]
    with pytest.raises(ChangeError, match="updated on these nodes: node-a"):
        built(rt, turn_on(confirm="person"), "anna")


def test_every_node_says_that_it_knows_it():
    from opstend import runtime

    assert firewall_confirm.FEATURE in runtime.FEATURES


# -- waiting --------------------------------------------------------------------------------


async def test_it_stays_on_once_the_person_says_that_they_get_in(tmp_path):
    house = House(tmp_path)
    job = await house.approved(turn_on())
    assert "timer (10 minutes)" in house.effect and "press “I can get in”" in house.effect
    task = house.run(job)
    wait = await house.until_ready(job)
    assert wait["nodes"] == [{"name": "cn-1", "address": "192.0.2.2"}]
    assert next(r for r in house.agent.requests if r["op"] == "arm")["seconds"] == 600
    assert "confirm" not in [r["op"] for r in house.agent.requests], "OpsTend waits"
    await firewall_confirm.confirm(house.rt, CLUSTER, job, "anna")
    done = await task
    assert done.state == JobState.SUCCEEDED and await house.on()
    assert done.message.startswith("anna confirmed that they get in. Watched for")
    assert done.steps[0].output["confirmed_by"] == "anna"
    assert firewall_confirm.waiting(house.rt) == []
    assert house.timer_fires() == "confirmed"  # nothing is taken back any more


async def test_without_a_confirmation_the_host_takes_it_back(tmp_path):
    house = House(tmp_path)
    before = await firewall.read_level(house.fake.client(), Place("cluster"))
    job = await house.approved(turn_on())
    task = house.run(job)
    await house.until_ready(job)
    assert house.timer_fires() == "rolled_back"
    done = await task
    assert done.state == JobState.ROLLED_BACK and not await house.on()
    assert "Nobody confirmed in time" in done.steps[0].error
    after = await firewall.read_level(house.fake.client(), Place("cluster"))
    assert (after.options, after.rules, after.ipsets) == (
        before.options, before.rules, before.ipsets,
    )  # fmt: skip


async def test_it_is_taken_back_when_opstend_no_longer_gets_in(tmp_path):
    house = House(tmp_path)
    job = await house.approved(turn_on())
    task = house.run(job)
    await house.until_ready(job)
    real = house.agent.run

    async def run(argv, **kw):
        if argv == ["cat", "/proc/loadavg"]:
            raise OSError("no route to host")
        return await real(argv, **kw)

    house.agent.run = run
    await firewall_confirm.confirm(house.rt, CLUSTER, job, "anna")
    done = await task
    assert done.state == JobState.ROLLED_BACK and not await house.on()
    assert "lost contact with host linux:cn-1" in done.steps[0].error
    assert "may still be there" not in done.steps[0].error  # it was put back
    assert "confirm" not in [r["op"] for r in house.agent.requests]


@pytest.mark.parametrize("restarted", [False, True])
async def test_the_job_says_when_the_rest_could_not_be_put_back(tmp_path, monkeypatch, restarted):
    """Found live: OpsTend no longer reached Proxmox, the host turned the firewall off, and
    the rules OpsTend had written stayed without a word."""
    house = House(tmp_path)
    job = await house.approved(turn_on())
    task = house.run(job)
    await house.until_ready(job)
    if restarted:
        await house.restart()
        await house.rt.engine.adopt(job)
        task = house.run(job)
        await house.until_ready(job)

    async def silent(*_args):
        raise OSError("no route to host")

    monkeypatch.setattr(firewall, "read_level", silent)
    house.timer_fires()
    done = await task
    assert "Nobody confirmed in time" in done.steps[0].error
    assert "Rules and networks it wrote may still be there" in done.steps[0].error


async def test_a_confirmation_the_timer_overtakes_is_not_called_confirmed(tmp_path):
    house = House(tmp_path)
    job = await house.approved(turn_on())
    task = house.run(job)
    await house.until_ready(job)
    real = house.action._probe

    async def slow(*args):  # the timer fires while OpsTend checks once more
        found = await real(*args)
        house.timer_fires()
        return found

    house.action._probe = slow
    await firewall_confirm.confirm(house.rt, CLUSTER, job, "anna")
    done = await task
    assert done.state == JobState.ROLLED_BACK and not await house.on()
    assert "came too late" in done.steps[0].error and "confirmed that" not in done.message


async def test_a_host_that_does_not_answer_ends_the_waiting_too(tmp_path):
    house = House(tmp_path)
    house.action.grace_seconds = -10_000
    job = await house.approved(turn_on())
    task = house.run(job)
    done = await task
    assert done.state == JobState.ROLLED_BACK and "Nobody confirmed" in done.steps[0].error


# -- OpsTend restarts -----------------------------------------------------------------------


async def test_after_a_restart_it_waits_on_and_stays_on_when_confirmed(tmp_path):
    house = House(tmp_path)
    job = await house.approved(turn_on())
    house.run(job)
    before = await house.until_ready(job)
    await house.restart()
    assert await house.on(), "stopping takes nothing back"
    assert (await house.rt.engine.adopt(job)).state == JobState.SCHEDULED
    task = house.run(job)
    assert (await house.until_ready(job))["until"] == before["until"]
    await firewall_confirm.confirm(house.rt, CLUSTER, job, "anna")
    done = await task
    assert done.state == JobState.SUCCEEDED and await house.on()
    assert [r["op"] for r in house.agent.requests].count("arm") == 1


async def test_after_a_restart_without_a_confirmation_it_is_off_and_the_job_says_so(tmp_path):
    house = House(tmp_path)
    job = await house.approved(turn_on())
    house.run(job)
    await house.until_ready(job)
    await house.restart()
    assert house.timer_fires() == "rolled_back"  # while OpsTend was away
    await house.rt.engine.adopt(job)
    done = await house.run(job)
    assert done.state == JobState.ROLLED_BACK and not await house.on()
    assert "Nobody confirmed in time" in done.steps[0].error
    level = await firewall.read_level(house.fake.client(), Place("cluster"))
    assert level.rules == [] and level.ipsets == {}


async def test_stopped_before_it_waited_it_is_taken_back_at_once(tmp_path):
    house = House(tmp_path)
    job = await house.approved(turn_on())
    house.action.watch_seconds = house.action.poll_seconds = 60  # it watches the drops
    house.run(job)
    for _ in range(500):
        if any(r["op"] == "drops" for r in house.agent.requests):
            break
        await asyncio.sleep(0.01)
    assert await house.on()
    await house.restart()
    await house.rt.engine.adopt(job)
    done = await house.run(job)
    assert done.state == JobState.ROLLED_BACK and not await house.on()
    assert "stopped before it had checked" in done.steps[0].error
    assert house.agent.requests[-1]["op"] == "restore"
    node = house.fake.level("/nodes/cn-1/firewall").options
    assert node["log_level_in"] == "nolog", "the log is as before too"
    # And once more, had OpsTend stopped before the job was saved: it does not begin again.
    house.rt.store.docs[("job", job)] |= {"state": "scheduled"}
    house.rt.store.docs[("job", job)]["steps"][0] |= {"state": "pending"}
    assert (await house.run(job)).state == JobState.ROLLED_BACK and not await house.on()


async def test_a_node_that_lost_the_lead_leaves_everything_to_the_new_one(tmp_path):
    house = House(tmp_path)
    job = await house.approved(turn_on())
    task = house.run(job)
    await house.until_ready(job)
    house.rt.raft.role = Role.FOLLOWER
    await task
    assert await house.on() and house.job(job).state == JobState.RUNNING
    assert not {"confirm", "restore"} & {r["op"] for r in house.agent.requests}


def test_only_this_action_says_that_it_carries_on(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    registry = ActionRegistry()
    registry.register(action)
    registry.register(SimpleNamespace(name="guest.power", category="power"))
    params = built(rt, turn_on(), "anna")
    assert registry.carries_on(Step(action="proxmox.firewall", params=params))
    assert not registry.carries_on(Step(action="proxmox.firewall", params=built(rt, turn_on())))
    assert not registry.carries_on(Step(action="guest.power", params=params))
    assert not registry.carries_on(Step(action="unknown", params=params))


def test_what_waits_holds_up_no_more_than_any_firewall_job(tmp_path):
    """The same Proxmox system, and one of the places for jobs of people."""
    from opstend.runtime import Runtime

    _fake, _agent, rt, _action = world(tmp_path)
    waits = firewall_job.build(rt, CLUSTER, turn_on(), "anna", [ME], {}, "anna")
    plain = firewall_job.build(rt, CLUSTER, turn_on(confirm="opstend"), "anna", [ME], {}, "anna")
    node = SimpleNamespace(store=rt.store)
    assert Runtime._touches(node, waits) == Runtime._touches(node, plain) == {"pve:home"}


# -- what the job says after it took the change back (#744) ---------------------------------

NOTHING_LEFT = "A step failed. Its change was taken back; nothing is left to do."


def clean(done: Any) -> bool:
    if done.state == JobState.ROLLED_BACK:
        assert done.message == NOTHING_LEFT
        return True
    assert done.state == JobState.FAILED and "manual follow-up" in done.message
    return False


def log_stays_on(house: House, monkeypatch) -> None:
    """Proxmox refuses to set the node's log level back."""
    real = firewall_job.FirewallWrite._log_back

    async def fails(self, pve, was):
        async def refused(*_args, **_kw):
            raise OSError("refused")

        pve.put = pve.delete = refused
        return await real(self, pve, was)

    monkeypatch.setattr(firewall_job.FirewallWrite, "_log_back", fails)


def host_refuses(house: House, op: str) -> None:
    real = house.agent.run

    async def run(argv, **kw):
        if kw.get("input_data") and json.loads(kw["input_data"]).get("op") == op:
            raise OSError("no route to host")
        return await real(argv, **kw)

    house.agent.run = run


@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("left", [None, "host", "log", "datacenter"])
async def test_nothing_is_left_only_when_that_is_proven(tmp_path, monkeypatch, restarted, left):
    house = House(tmp_path)
    if left == "log":
        log_stays_on(house, monkeypatch)
    job = await house.approved(turn_on())
    task = house.run(job)
    await house.until_ready(job)
    if restarted:
        await house.restart()
        await house.rt.engine.adopt(job)
        task = house.run(job)
        await house.until_ready(job)
    if left == "host":
        host_refuses(house, "restore")
    if left == "datacenter":  # the writes are taken, but the level still holds something

        async def nothing(self, *_args):
            return None

        monkeypatch.setattr(firewall_job, "apply", nothing)
    house.timer_fires()
    done = await task
    assert clean(done) == (left is None)
    assert "Nobody confirmed in time" in done.steps[0].error
    [found] = ended(house.rt)
    assert found["how"] == "back", "the page says the same for rolled back and failed"


async def test_stopped_before_it_waited_and_put_back_nothing_is_left(tmp_path):
    house = House(tmp_path)
    job = await house.approved(turn_on())
    house.action.watch_seconds = house.action.poll_seconds = 60
    house.run(job)
    for _ in range(500):
        if any(r["op"] == "drops" for r in house.agent.requests):
            break
        await asyncio.sleep(0.01)
    await house.restart()
    await house.rt.engine.adopt(job)
    assert clean(await house.run(job))


async def test_a_node_whose_log_level_was_not_noted_may_still_log(tmp_path):
    """Stopped while the logging was being turned on: nobody knows what it was."""
    house = House(tmp_path)
    job = await house.approved(turn_on())
    house.action.watch_seconds = house.action.poll_seconds = 60
    house.run(job)
    for _ in range(500):
        if any(r["op"] == "drops" for r in house.agent.requests):
            break
        await asyncio.sleep(0.01)
    await house.restart()
    house.rt.store.docs[("firewall_wait", job)] |= {"logs": {}, "logged": False}
    await house.rt.engine.adopt(job)
    assert not clean(await house.run(job))


async def test_without_a_person_it_says_the_same(tmp_path, monkeypatch):
    house = House(tmp_path)
    house.action.watch_seconds = house.action.poll_seconds = 0
    job = await house.approved(turn_on(confirm="opstend"), person="")
    on_enabling(monkeypatch, lambda: dropped(house.agent, ME, 8006))  # dropped at once
    assert clean(await house.run(job))


# -- the page -------------------------------------------------------------------------------


def client(house: House, monkeypatch, *, ai: bool = False) -> TestClient:
    monkeypatch.setattr(firewall_job, "cluster_of", lambda _rt, name: name)
    who = SimpleNamespace(user="anna", ai=ai)
    house.rt.fleet = lambda: SimpleNamespace(nodes=lambda: [], guests=lambda: [])
    app = FastAPI()
    proxmox_api.routes(app, house.rt, lambda: who, lambda: who, lambda: who, lambda x: x)
    return TestClient(app, client=(ME, 50000))


def waits(house: House, **more: Any) -> None:
    end = datetime.now(UTC) + timedelta(minutes=5)
    house.rt.store.docs[("job", "j1")] = {"id": "j1", "state": "running"}
    house.rt.store.docs[("firewall_wait", "j1")] = {
        "id": "j1", "cluster": CLUSTER, "state": "waiting", "until": end.isoformat(),
        "nodes": [{"name": "cn-1", "address": "192.0.2.2"}], **more,
    }  # fmt: skip


CALL = f"/api/proxmox/firewall/{CLUSTER}/jobs/j1/confirm"


async def test_a_person_confirms_on_the_page(tmp_path, monkeypatch):
    house = House(tmp_path)
    waits(house)
    web = client(house, monkeypatch)
    shown = web.get("/api/proxmox/firewall-waiting").json()
    assert [(w["job"], w["ready"], w["confirmed_by"]) for w in shown] == [("j1", True, None)]
    assert web.post(CALL).json() == {"job": "j1", "confirmed_by": "anna"}
    assert house.rt.store.get("firewall_confirmed", "j1")["by"] == "anna"
    assert web.get("/api/proxmox/firewall-waiting").json()[0]["confirmed_by"] == "anna"


@pytest.mark.parametrize("ai, headers", [(False, {"authorization": "Bearer ot_x"}), (True, {})])
async def test_a_token_or_an_ai_cannot_confirm(tmp_path, monkeypatch, ai, headers):
    house = House(tmp_path)
    waits(house)
    answer = client(house, monkeypatch, ai=ai).post(CALL, headers=headers)
    assert answer.status_code == 403 and "Only a person" in answer.json()["detail"]
    assert house.rt.store.get("firewall_confirmed", "j1") is None


@pytest.mark.parametrize(
    "more, says",
    [
        ({"until": "2026-01-01T00:00:00+00:00"}, "no longer waits"),
        ({"state": "ended"}, "no longer waits"),
        ({"cluster": "other"}, "no longer waits"),
        ({"state": "making"}, "still checking"),
    ],
)
async def test_what_does_not_wait_cannot_be_confirmed(tmp_path, monkeypatch, more, says):
    house = House(tmp_path)
    waits(house, **more)
    answer = client(house, monkeypatch).post(CALL)
    assert answer.status_code == 409 and says in answer.json()["detail"]


# -- how it ended ---------------------------------------------------------------------------


def ended(rt: Any, person: str = "anna") -> list[dict[str, Any]]:
    return firewall_confirm.outcomes(rt, person)


async def waited(house: House) -> tuple[str, asyncio.Task[Any]]:
    job = await house.approved(turn_on())
    task = house.run(job)
    await house.until_ready(job)
    return job, task


async def confirmed(house: House) -> str:
    job, task = await waited(house)
    await firewall_confirm.confirm(house.rt, CLUSTER, job, "anna")
    await task
    return job


async def not_confirmed(house: House) -> str:
    job, task = await waited(house)
    house.timer_fires()
    await task
    return job


async def test_the_outcome_says_that_it_stays_on(tmp_path):
    house = House(tmp_path)
    job = await confirmed(house)
    [found] = ended(house.rt)
    assert (found["job"], found["cluster"], found["how"]) == (job, CLUSTER, "on")
    assert (found["confirmed_by"], found["reason"], found["node"]) == ("anna", "", "")


async def test_the_outcome_says_that_it_was_taken_back_and_why(tmp_path):
    house = House(tmp_path)
    await not_confirmed(house)
    [found] = ended(house.rt)
    assert found["how"] == "back" and "Nobody confirmed in time" in found["reason"]


async def test_taken_back_although_the_person_confirmed(tmp_path):
    house = House(tmp_path)
    job, task = await waited(house)
    real = house.agent.run

    async def run(argv, **kw):
        if argv == ["cat", "/proc/loadavg"]:
            raise OSError("no route to host")
        return await real(argv, **kw)

    house.agent.run = run
    await firewall_confirm.confirm(house.rt, CLUSTER, job, "anna")
    await task
    [found] = ended(house.rt)
    assert found["how"] == "back" and "lost contact" in found["reason"]


async def test_a_job_that_ended_without_saying_so_is_not_called_either_way(tmp_path):
    """OpsTend gave the job up: nothing noted that the firewall was taken back."""
    house = House(tmp_path)
    waits(house)
    house.rt.store.docs[("job", "j1")] |= {"state": "failed", "message": "Interrupted."}
    [found] = ended(house.rt)
    assert (found["how"], found["reason"]) == ("unknown", "Interrupted.")


async def test_each_person_sees_it_until_they_say_so(tmp_path):
    house = House(tmp_path)
    job = await confirmed(house)
    await firewall_confirm.seen(house.rt, CLUSTER, job, "anna")
    assert ended(house.rt) == []
    assert [o["job"] for o in ended(house.rt, "bo")] == [job]


async def test_what_still_waits_has_no_outcome_and_cannot_be_put_away(tmp_path):
    house = House(tmp_path)
    waits(house)
    assert ended(house.rt) == []
    with pytest.raises(ValueError):
        await firewall_confirm.seen(house.rt, CLUSTER, "j1", "anna")


async def test_a_later_change_of_the_same_level_replaces_it(tmp_path):
    house = House(tmp_path)
    await confirmed(house)
    off = Change(scope="cluster", options={"enable": 0})
    later = await house.approved(off)
    await house.run(later)
    assert house.job(later).state == JobState.SUCCEEDED
    assert ended(house.rt) == []


async def test_the_next_enabling_of_the_same_level_takes_the_old_one_away(tmp_path):
    house = House(tmp_path)
    first = await not_confirmed(house)
    await firewall_confirm.seen(house.rt, CLUSTER, first, "bo")
    second = await confirmed(house)
    assert [o["job"] for o in ended(house.rt)] == [second]
    assert house.rt.store.get("firewall_wait", first) is None
    assert house.rt.store.list("firewall_seen") == []


async def test_another_system_keeps_its_outcome(tmp_path):
    house = House(tmp_path)
    waits(house, cluster="other")
    house.rt.store.docs[("job", "j1")] |= {"state": "failed", "target": "pve:other"}
    await confirmed(house)
    assert {o["cluster"] for o in ended(house.rt)} == {"other", CLUSTER}


async def test_the_page_reads_the_outcome_and_puts_it_away(tmp_path, monkeypatch):
    house = House(tmp_path)
    waits(house)
    house.rt.store.docs[("job", "j1")]["state"] = "succeeded"
    web = client(house, monkeypatch)
    [found] = web.get("/api/proxmox/firewall-outcomes").json()
    assert (found["job"], found["how"]) == ("j1", "on")
    assert web.post(f"/api/proxmox/firewall/{CLUSTER}/jobs/j1/seen").status_code == 200
    assert web.get("/api/proxmox/firewall-outcomes").json() == []


@pytest.mark.parametrize("ai, headers", [(False, {"authorization": "Bearer ot_x"}), (True, {})])
async def test_a_token_or_an_ai_cannot_put_it_away(tmp_path, monkeypatch, ai, headers):
    house = House(tmp_path)
    waits(house)
    house.rt.store.docs[("job", "j1")]["state"] = "succeeded"
    web = client(house, monkeypatch, ai=ai)
    answer = web.post(f"/api/proxmox/firewall/{CLUSTER}/jobs/j1/seen", headers=headers)
    assert answer.status_code == 403
    assert house.rt.store.list("firewall_seen") == []


async def test_what_belongs_to_no_job_is_forgotten(tmp_path):
    house = House(tmp_path)
    waits(house)
    house.rt.store.docs[("job", "j1")]["state"] = "failed"
    assert firewall_confirm.waiting(house.rt) == []
    await firewall_confirm.forget(house.rt)
    assert house.rt.store.get("firewall_wait", "j1"), "until the person saw how it ended"
    await firewall_confirm.seen(house.rt, CLUSTER, "j1", "anna")
    del house.rt.store.docs[("job", "j1")]
    await firewall_confirm.forget(house.rt)
    assert house.rt.store.get("firewall_wait", "j1") is None
    assert house.rt.store.list("firewall_seen") == []
