"""A job the rules started and that failed waits for its server, and longer each time (#1058)."""

from datetime import UTC, datetime, timedelta

from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, JobState, Step
from opstend.core.policy import PRESETS, Category, Governor, Policy
from opstend.core.store import Store
from opstend.selfmanage.proposal import Proposal
from opstend.selfmanage.reconciler import Reconciler

NOW = datetime(2026, 12, 29, 8, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def _fleet(state: str = "healthy") -> Reconciler:
    reg = ActionRegistry()

    async def ok(params, ctx):
        return {}

    reg.register(FunctionAction("host.patch", "patch", describe=lambda p: "p", execute=ok))
    store = Store()
    store.put("host", "h1", {"id": "h1", "name": "backstein"})
    store.put("node", "n1", {"id": "n1", "name": "backstein", "host_id": "h1", "state": state})
    policy = Policy(autonomy={**PRESETS["full"]})
    return Reconciler(Governor(policy), Engine(store, AuditLog(), reg))


def _proposal(category: Category = Category.PATCH) -> Proposal:
    step = Step(action="host.patch", params={"host": "h1"})
    return Proposal(category, "host/h1", "Patch", "Updates wait", [step], key="patch:h1")


def _server(r: Reconciler, state: str) -> None:
    r.engine.store.put(
        "node", "n1", {"id": "n1", "name": "backstein", "host_id": "h1", "state": state}
    )


def _failed(r: Reconciler, at: datetime, by: str = "policy") -> None:
    """The last job of the proposal ran at `at` and failed."""
    (job,) = [j for j in r.engine.list() if j.state not in (JobState.FAILED, JobState.SUCCEEDED)]
    job.state, job.approved_by = JobState.FAILED, by
    job.created_at = job.updated_at = at
    r.engine.store.put("job", job.id, job.model_dump(mode="json"))


async def test_nothing_is_tried_while_the_server_does_not_answer_and_at_once_when_it_does():
    r = _fleet()
    await r.act([_proposal()], NOW)
    _failed(r, NOW)
    _server(r, "down")
    for hours in (1, 30):
        (incident,) = await r.act([_proposal()], NOW + timedelta(hours=hours))
        assert incident.state == "needs_operator"
        assert "backstein" in incident.detail
    assert len(r.engine.list()) == 1
    _server(r, "healthy")
    await r.act([_proposal()], NOW + timedelta(hours=31))
    assert len(r.engine.list()) == 2


async def test_the_pause_grows_with_each_failure_in_a_row():
    r = _fleet()
    at = NOW
    for _ in range(3):
        await r.act([_proposal()], at)
        _failed(r, at)
        at += timedelta(days=2)
    last = at - timedelta(days=2)
    (incident,) = await r.act([_proposal()], last + 39 * MINUTE)  # 10 min, three times: 40
    assert incident.state == "waiting"
    assert "3 failures" in incident.detail
    assert len(r.engine.list()) == 3
    await r.act([_proposal()], last + 41 * MINUTE)
    assert len(r.engine.list()) == 4


async def test_the_pause_has_a_limit_and_a_shorter_one_for_security():
    for category, limit in ((Category.PATCH, 24), (Category.HARDENING, 6)):
        r = _fleet()
        at = NOW
        for _ in range(12):
            await r.act([_proposal(category)], at)
            _failed(r, at)
            at += timedelta(days=3)
        last = at - timedelta(days=3)
        count = len(r.engine.list())
        await r.act([_proposal(category)], last + timedelta(hours=limit) - MINUTE)
        assert len(r.engine.list()) == count
        await r.act([_proposal(category)], last + timedelta(hours=limit) + MINUTE)
        assert len(r.engine.list()) == count + 1


async def test_a_job_a_person_started_or_one_that_worked_starts_the_count_anew():
    for by, state in (("ann", JobState.FAILED), ("policy", JobState.SUCCEEDED)):
        r = _fleet()
        await r.act([_proposal()], NOW)
        _failed(r, NOW)
        await r.act([_proposal()], NOW + timedelta(hours=1))
        _failed(r, NOW + timedelta(hours=1), by)
        (job,) = [j for j in r.engine.list() if j.updated_at == NOW + timedelta(hours=1)]
        job.state = state
        r.engine.store.put("job", job.id, job.model_dump(mode="json"))
        _server(r, "down" if by == "ann" else "healthy")
        await r.act([_proposal()], NOW + timedelta(hours=1, minutes=11))
        assert len(r.engine.list()) == 3
