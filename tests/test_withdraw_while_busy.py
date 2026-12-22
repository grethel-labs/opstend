"""A job that waits for a person is not withdrawn while its application is busy for a
moment (#478, seen in the live test: an approval job was withdrawn and made again at every
backup, review and takeover of its application, with a new message each time)."""

import pytest

from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, Job, JobState, Step
from opstend.core.policy import Governor, Policy
from opstend.core.store import Store
from opstend.selfmanage.reconciler import Observations, Reconciler


async def _waiting():
    reg = ActionRegistry()

    async def ok(params, ctx):
        return {}

    reg.register(FunctionAction("workload.update", "x", describe=lambda p: "update", execute=ok))
    engine = Engine(Store(), AuditLog(), reg)
    step = Step(action="workload.update", params={"workload": "wiki"})
    job = Job(title="Update Wiki to 3.0", category="upgrade", target="workload/wiki",
              steps=[step], idempotency_key="app-update-advisory:wiki:abc")  # fmt: skip
    job = await engine.preview(job)
    assert job.state == JobState.AWAITING_APPROVAL
    return Reconciler(Governor(Policy()), engine), engine, job.id


def _obs(state):
    return Observations(workloads=[{"id": "wiki", "name": "Wiki", "state": state}])


@pytest.mark.parametrize(
    "state", ["backing-up", "updating", "restoring", "moving", "testing", "deploying"]
)
async def test_a_waiting_job_stays_while_its_application_is_busy_for_a_moment(state):
    reconciler, engine, jid = await _waiting()
    obs = _obs(state)
    # Its proposal is missing now only because the application does not run this moment.
    await reconciler.act([], busy=reconciler.busy(obs))
    assert engine.get(jid).state == JobState.AWAITING_APPROVAL


@pytest.mark.parametrize("state", ["running", "stopped", "failed", "removed"])
async def test_a_waiting_job_whose_reason_is_gone_is_withdrawn(state):
    # Running again (or stopped, failed, removed) without the proposal: it is no longer needed.
    reconciler, engine, jid = await _waiting()
    await reconciler.act([], busy=reconciler.busy(_obs(state)))
    assert engine.get(jid).state == JobState.CANCELLED


async def test_busy_names_only_applications_busy_for_a_moment():
    obs = Observations(workloads=[
        {"id": "a", "state": "backing-up"}, {"id": "b", "state": "running"},
        {"id": "c", "state": "updating"}, {"id": "d", "state": "stopped"},
    ])  # fmt: skip
    assert Reconciler.busy(obs) == {"workload/a", "workload/c"}


def _news(current):
    return {
        "id": "wiki",
        "items": [{"service": "app", "current": current, "candidate": "3.0.0", "kind": "major"}],
    }


def _running(image):
    return {"id": "wiki", "name": "Wiki", "state": "running",
            "services": [{"name": "app", "image": image}]}  # fmt: skip


async def test_a_waiting_job_stays_while_the_news_still_names_the_old_image():
    # The takeover is over and the application runs again, but the stored news was made
    # for the version before: no proposal is made until the next look (#478, second path).
    reconciler, engine, jid = await _waiting()
    obs = Observations(workloads=[_running("img/app:2.0.1")], app_updates=[_news("img/app:2.0.0")])
    await reconciler.act([], busy=reconciler.busy(obs))
    assert engine.get(jid).state == JobState.AWAITING_APPROVAL


async def test_a_waiting_job_is_withdrawn_once_the_news_is_current_and_wants_nothing():
    reconciler, engine, jid = await _waiting()
    obs = Observations(workloads=[_running("img/app:2.0.1")], app_updates=[_news("img/app:2.0.1")])
    await reconciler.act([], busy=reconciler.busy(obs))
    assert engine.get(jid).state == JobState.CANCELLED
