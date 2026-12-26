"""An application whose update the stop of a node cut off is started again by
self-management (#624), and only such an application."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from opstend.adapters.runner import Result
from opstend.config import Config
from opstend.core.jobs import SKIP, Context, Job, JobState, Step, StepState
from opstend.core.policy import Autonomy, Category
from opstend.deploy.spec import VolumeSpec
from opstend.runtime import Runtime
from opstend.selfmanage import resume
from test_stopped_stays_stopped import Podman, app, backend_with, power


def fleet():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.raft.term = 2  # a new leader after the restart

    async def write(command):  # this node alone, as the leader would store it
        rt.store.put(command["kind"], command["id"], command["data"])

    rt.write = write
    rt.engine._writer = write
    return rt


async def cut_off(rt, **doc):
    """The update of `kuma` is cut off by the stop of its node and adopted."""
    kuma = rt.store.get("workload", "kuma")
    rt.store.put("workload", "kuma", {**kuma, "state": "updating", **doc})
    step = Step(action="workload.update", params={"workload": "kuma"})
    step.state = StepState.RUNNING
    job = Job(title="Update kuma", category="upgrade", target="workload/kuma",
              steps=[step], state=JobState.RUNNING, term=1)  # fmt: skip
    rt.engine.store.put("job", job.id, job)
    await rt._adopt_jobs()
    return rt.store.get("workload", "kuma")


def proposed(rt, later=timedelta()):
    return resume.propose(rt.store.list("workload"), rt.engine.list(), [],
                          datetime.now(UTC) + later, str)  # fmt: skip


def started_and_failed(rt, p, minutes):
    at = datetime.now(UTC) + timedelta(minutes=minutes)
    job = Job(title=p.title, category=p.category, target=p.target, steps=p.steps,
              idempotency_key=p.key, state=JobState.FAILED, approved_by="policy",
              created_at=at, updated_at=at)  # fmt: skip
    rt.engine.store.put("job", job.id, job)


async def carried_out(rt, p):
    step = p.steps[0]
    ctx = Context(job=Job(title="t", category=p.category, target=p.target, steps=p.steps),
                  store=rt.store, log=lambda _m: None)  # fmt: skip
    return await rt.engine.registry.get(step.action).run(step.params, ctx)


def test_it_is_started_again_under_the_rule_for_restarts():
    async def run():
        rt = fleet()
        doc = await cut_off(rt)
        return rt, doc

    rt, doc = asyncio.run(run())
    assert doc["state"] == "failed" and "OpsTend starts it" in doc["message"]
    (p,) = proposed(rt)
    assert p.category == Category.RESTART and not p.ask
    assert p.steps[0].action == "workload.power"
    assert p.steps[0].params == {"workload": "kuma", "action": "start",
                                 "cut_off": doc["cut_off"]["job"]}  # fmt: skip


def test_where_restarts_ask_the_message_says_that_a_job_waits():
    async def run():
        rt = fleet()
        rt.governor.policy.autonomy[Category.RESTART] = Autonomy.PROPOSE
        return await cut_off(rt)

    assert "waits for your approval" in asyncio.run(run())["message"]


@pytest.mark.parametrize("doc", [{"keep_stopped": True}, {"state": "running"}])
def test_a_stopped_or_working_application_is_left_alone(doc):
    async def run():
        rt = fleet()
        await cut_off(rt)
        kuma = rt.store.get("workload", "kuma")
        rt.store.put("workload", "kuma", {**kuma, **doc})
        return rt

    assert proposed(asyncio.run(run())) == []


def test_one_a_person_stopped_before_the_update_is_never_marked():
    async def run():
        return await cut_off(fleet(), keep_stopped=True)

    after = asyncio.run(run())
    assert not after.get("cut_off") and "Start it" in after["message"]


def test_one_that_failed_by_itself_is_not_started():
    rt = fleet()
    kuma = rt.store.get("workload", "kuma")
    rt.store.put("workload", "kuma", {**kuma, "state": "failed"})
    assert proposed(rt) == []


def test_another_job_that_changed_it_ends_the_waiting():
    async def run():
        rt = fleet()
        await cut_off(rt)
        return rt

    rt = asyncio.run(run())
    later = datetime.now(UTC) + timedelta(seconds=5)
    job = Job(title="Change", category="deploy", target="workload/kuma", requested_by="ann",
              state=JobState.FAILED, created_at=later,
              steps=[Step(action="workload.configure", params={"workload": "kuma"})])  # fmt: skip
    rt.engine.store.put("job", job.id, job)
    assert proposed(rt) == []


def test_three_tries_with_pauses_then_a_person_is_asked():
    async def run():
        rt = fleet()
        await cut_off(rt)
        return rt

    rt = asyncio.run(run())
    (p,) = proposed(rt)
    started_and_failed(rt, p, 0)
    assert proposed(rt) == [], "not at once again"
    (p,) = proposed(rt, timedelta(minutes=11))
    started_and_failed(rt, p, 11)
    (p,) = proposed(rt, timedelta(minutes=45))
    started_and_failed(rt, p, 45)
    (p,) = proposed(rt, timedelta(hours=3))
    assert p.ask and "3 times" in str(p.reason)


def test_one_start_at_a_time_also_after_a_change_of_leader():
    async def run():
        rt = fleet()
        await cut_off(rt)
        first = await rt.reconciler.act(proposed(rt))
        rt.raft.term = 3
        second = await rt.reconciler.act(proposed(rt))
        key = proposed(rt)[0].key if proposed(rt) else first[0].id
        return [j for j in rt.engine.list() if j.idempotency_key == key], second

    jobs, _ = asyncio.run(run())
    assert len(jobs) == 1


@pytest.mark.parametrize("meanwhile", [{"keep_stopped": True, "state": "stopped"}, {"cut_off": {}},
                                       {"state": "running"}])  # fmt: skip
def test_the_start_looks_again_right_before_it_starts(meanwhile):
    async def run():
        rt = fleet()
        await cut_off(rt)
        (p,) = proposed(rt)
        kuma = rt.store.get("workload", "kuma")
        rt.store.put("workload", "kuma", {**kuma, **meanwhile})
        before = rt.store.get("workload", "kuma")
        result = await carried_out(rt, p)
        return before, rt.store.get("workload", "kuma"), result

    before, after, result = asyncio.run(run())
    assert result[SKIP] and after == before


def test_a_start_that_works_takes_the_mark_away():
    async def run():
        rt = fleet()
        await cut_off(rt)
        (p,) = proposed(rt)
        await carried_out(rt, p)
        return rt.store.get("workload", "kuma")

    after = asyncio.run(run())
    assert after["state"] == "running" and not after["cut_off"]


class Gone(Podman):
    """Every container is gone, and so is a volume."""

    async def run(self, argv, **kw):
        if argv[:2] == ["podman", "update"]:
            return Result(argv, 125, "", "no such container")
        if argv[:3] == ["podman", "volume", "exists"]:
            return Result(argv, 1, "", "")
        return await super().run(argv, **kw)


async def test_a_start_by_hand_never_makes_containers_again_beside_missing_data():
    w = app()
    w.services[0].volumes = [VolumeSpec(name="data", path="/data")]
    podman = Gone(w)
    backend, _store = backend_with(w, podman)
    with pytest.raises(RuntimeError, match="empty data"):
        await power(backend, "start")
    assert not any(c[:2] == ["podman", "create"] for c in podman.calls)


async def test_given_up_it_no_longer_says_that_it_will_be_started():
    rt = fleet()
    await cut_off(rt)
    (p,) = proposed(rt)
    for minutes in (0, 11, 45):
        started_and_failed(rt, p, minutes)
    await rt._say_given_up()
    assert "3 times" in rt.store.get("workload", "kuma")["message"]


async def test_the_cut_off_job_says_what_happened_not_that_a_trial_lost_its_secrets():
    rt = fleet()
    await cut_off(rt)
    (job,) = [j for j in rt.engine.list() if j.title == "Update kuma"]
    assert "switched over" in job.message and "secrets" not in job.message
