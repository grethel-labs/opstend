"""A storage outside that does not answer holds up nothing else (#1208)."""

import json

import pytest
from tests.test_backups import BID, a_location, storage_lab
from tests.test_jobs_after_restart import lead  # noqa: F401

from opstend.adapters.runner import Result
from opstend.core.jobs import FunctionAction, Job, Step
from opstend.workloads import offsite, outside

PUSH, BACKUP, REMOVE = "workload.offsite_push", "workload.backup", "workload.remove"


@pytest.fixture
def jobs(lead):  # noqa: F811
    async def execute(params, ctx):
        lead.ran.append(ctx.job.title)
        await lead.release.wait()
        return {}

    for name in (PUSH, BACKUP, REMOVE, "workload.offsite_verify"):
        lead.rt.registry._actions[name] = FunctionAction(
            name, "x", describe=lambda p: "x", execute=execute
        )
    lead.release.clear()

    async def add(title, action, workload="w", **params):
        step = Step(action=action, params={"workload": workload, **params})
        job = Job(title=title, category="x", target=f"workload/{workload}", steps=[step])
        job = await lead.rt.engine.preview(job)
        await lead.rt.engine.approve(job.id, "admin", job.fingerprint)

    lead.job = add
    return lead


@pytest.mark.parametrize("action", [BACKUP, REMOVE])
async def test_a_state_copy_holds_up_nothing_of_the_application_it_names(jobs, action):
    await jobs.job("state", PUSH, location="l1", state_only=True)
    await jobs.job("local", action)
    await jobs.rounds(5)
    assert sorted(jobs.ran) == ["local", "state"]
    jobs.release.set()


async def test_the_copy_of_an_applications_backup_still_holds_the_application(jobs):
    await jobs.job("copy", PUSH, location="l1")
    await jobs.job("local", BACKUP)
    await jobs.rounds(5)
    assert jobs.ran == ["copy"]
    jobs.release.set()


async def test_copies_outside_always_leave_a_place_for_a_local_backup(jobs):
    await jobs.job("first", PUSH, "a", location="l1")
    await jobs.job("second", "workload.offsite_verify", "b", location="l2")
    await jobs.job("third", PUSH, "c", location="l3")
    await jobs.job("local", BACKUP, "d")
    await jobs.rounds(5)
    assert sorted(jobs.ran) == ["first", "local", "second"]
    jobs.release.set()
    await jobs.rounds()
    assert sorted(jobs.ran) == ["first", "local", "second", "third"]


REST = {"kind": "rest", "url": "http://10.0.0.1:8000/repo"}


def probing(monkeypatch, *answers):
    asked, left = [], list(answers)

    def reach(target):
        asked.append(target)
        return left.pop(0)

    monkeypatch.setattr(offsite, "reach", reach)
    monkeypatch.setattr(offsite, "_sleep", lambda s: None)
    return asked


@pytest.mark.parametrize("op", ["push", "state", "verify", "fetch"])
def test_a_location_that_does_not_answer_is_given_up_before_anything_is_sent(monkeypatch, op):
    asked = probing(monkeypatch, False, False, False)
    ran = []
    with pytest.raises(offsite.OffsiteError) as said:
        offsite.perform(REST, {"password": "x" * 20}, {"op": op}, run=lambda *a, **k: ran.append(a))
    assert said.value.kind == "unreachable"
    assert len(asked) == 3 and not ran


@pytest.mark.parametrize("answers", [(False, False, True), (None,)])
def test_one_answer_or_no_way_to_tell_lets_the_copy_start(monkeypatch, answers):
    probing(monkeypatch, *answers)
    offsite._must_answer(REST)


async def test_the_service_says_which_location_does_not_answer_and_tries_again_soon():
    ops = await refusing()
    with pytest.raises(outside.Refused) as said:
        await ops.push_outside(BID, "l1")
    assert str(said.value) == "Place l1 does not answer."
    copy = ops.record(BID).outside["l1"]
    assert (copy["state"], copy["error"], copy["tries"]) == (
        "failed",
        "Place l1 does not answer.",
        1,
    )


class Refusing:
    """A node that finds the location silent."""

    async def run(self, argv, **more):
        said = json.dumps({"refused": "unreachable"})
        return Result(argv, 1, said + "\n", "the storage does not answer\n")


async def refusing():
    _store, _record, ops, _keeper = await storage_lab(a_location("l1"))
    ops.storage(ops.record(BID)).runner = Refusing()
    return ops
