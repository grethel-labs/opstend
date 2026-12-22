"""The reconciler withdraws only the offers it makes itself. A follow-up job of a
subscription made by the quarter-hourly sync (`requested_by` system, key
`subscriptions:<workload>`) is not one of them and waits for its approval."""

from datetime import UTC, datetime

from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, Job, JobState, Step
from opstend.core.policy import Governor, Policy
from opstend.core.store import Store
from opstend.selfmanage.reconciler import Reconciler
from opstend.workloads.subscribed import followed_key

NOW = datetime(2026, 12, 22, 11, 28, tzinfo=UTC)


def _reconciler() -> Reconciler:
    reg = ActionRegistry()

    async def ok(params, ctx):
        return {}

    for name in ("workload.configure", "workload.update"):
        reg.register(FunctionAction(name, "x", describe=lambda p, n=name: n, execute=ok))
    return Reconciler(Governor(Policy()), Engine(Store(), AuditLog(), reg))


async def _system_job(r: Reconciler, action: str, key: str) -> str:
    job = Job(title=action, category="deploy", target="workload/probe",
              steps=[Step(action=action, params={"workload": "probe"})],
              requested_by="system", idempotency_key=key)  # fmt: skip
    job = await r.engine.preview(job)
    assert job.state == JobState.AWAITING_APPROVAL
    return job.id


async def test_a_follow_up_of_the_sync_is_not_withdrawn_as_no_longer_needed():
    r = _reconciler()
    follow = await _system_job(r, "workload.configure", followed_key("probe"))
    await r.act([], NOW)
    assert r.engine.get(follow).state == JobState.AWAITING_APPROVAL


async def test_an_offer_of_the_reconciler_whose_reason_is_gone_is_still_withdrawn():
    r = _reconciler()
    offer = await _system_job(r, "workload.update", "app-update:probe")
    await r.act([], NOW)
    job = r.engine.get(offer)
    assert job.state == JobState.CANCELLED
    assert job.message == "No longer needed."
