"""Bounded automatic attempts at setting a system service up (selfmanage.attempts)."""

from datetime import UTC, datetime, timedelta

from opstend.core.jobs import Job, JobState, Step
from opstend.selfmanage import attempts

T0 = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)


def job(n: int, state: JobState, *, host: str = "linux:a", approved_by: str = "policy") -> Job:
    """The n-th try, made n minutes after T0, which failed in its second step."""
    at = T0 + timedelta(minutes=n)
    failed = state in (JobState.FAILED, JobState.ROLLED_BACK)
    return Job(
        id=f"j{n}",
        title="Set up the service",
        category="system",
        target="system/x",
        state=state,
        approved_by=approved_by,
        created_at=at,
        updated_at=at + timedelta(seconds=30),
        steps=[
            Step(action="x.deploy", params={"host": host}, title="Deploy x", state="done"),
            Step(
                action="x.initialize",
                params={},
                title="Initialise x",
                state="failed" if failed else "done",
                error="x cannot be reached (ConnectError)" if failed else None,
            ),
        ],
    )


def test_nothing_failed_means_the_first_attempt_runs_now():
    tries = attempts.series([job(1, JobState.SUCCEEDED)])
    assert tries.count == 0 and not tries.exhausted and tries.wait(T0) == 0


def test_after_one_failure_the_next_attempt_waits_ten_minutes_then_thirty():
    tries = attempts.series([job(1, JobState.FAILED)])
    assert tries.count == 1 and not tries.exhausted
    failed_at = T0 + timedelta(minutes=1, seconds=30)
    assert tries.wait(failed_at) == attempts.BACKOFF_S[0]
    assert tries.wait(failed_at + timedelta(seconds=attempts.BACKOFF_S[0])) == 0
    two = attempts.series([job(1, JobState.FAILED), job(2, JobState.FAILED)])
    assert two.wait(T0 + timedelta(minutes=2, seconds=30)) == attempts.BACKOFF_S[1]


def test_the_system_service_stops_after_three_failed_attempts():
    tries = attempts.series([job(n, JobState.FAILED) for n in (1, 2, 3)])
    assert tries.count == attempts.LIMIT == 3
    assert tries.exhausted
    assert tries.wait(T0 + timedelta(days=1)) == 0  # no more automatic attempts: a person
    assert tries.last is not None and tries.last.id == "j3"
    step, error = attempts.failure(tries.last)
    assert step == "Initialise x" and error == "x cannot be reached (ConnectError)"


def test_a_success_ends_the_run_of_attempts():
    jobs = [job(1, JobState.FAILED), job(2, JobState.FAILED), job(3, JobState.SUCCEEDED)]
    jobs += [job(4, JobState.FAILED)]
    tries = attempts.series(jobs)
    assert [j.id for j in tries.failed] == ["j4"]


def test_a_persons_retry_starts_a_new_run_of_attempts():
    jobs = [job(n, JobState.FAILED) for n in (1, 2, 3)]
    # After the third, OpsTend offered one job; a person approved it, and it failed too.
    jobs.append(job(4, JobState.FAILED, approved_by="ada"))
    tries = attempts.series(jobs, retried={"j4"})
    assert tries.count == 1 and not tries.exhausted
    jobs += [job(5, JobState.FAILED), job(6, JobState.FAILED)]
    assert attempts.series(jobs, retried={"j4"}).exhausted


def test_changed_input_starts_a_new_run_of_attempts():
    jobs = [job(n, JobState.FAILED) for n in (1, 2, 3)]
    assert attempts.series(jobs, planned=attempts.inputs(jobs[-1].steps)).exhausted
    elsewhere = job(9, JobState.FAILED, host="linux:b").steps
    tries = attempts.series(jobs, planned=attempts.inputs(elsewhere))
    assert tries.count == 0 and tries.wait(T0) == 0


def test_jobs_a_person_declined_or_that_were_withdrawn_neither_count_nor_end_the_run():
    jobs = [job(1, JobState.FAILED), job(2, JobState.CANCELLED), job(3, JobState.FAILED)]
    jobs += [job(4, JobState.REJECTED), job(5, JobState.ROLLED_BACK)]
    assert attempts.series(jobs).count == 3


def test_the_summary_names_the_step_the_last_error_and_the_count():
    tries = attempts.series([job(n, JobState.FAILED) for n in (1, 2, 3)])
    text = attempts.summary("OpenBao", tries)
    assert "3" in text and "Initialise x" in text and "ConnectError" in text
    assert "OpenBao" in text


async def test_a_spent_retry_budget_still_lets_a_proposal_wait_for_a_person():
    """Cooldown and budget bound what runs by itself; asking a person spends nothing."""
    from opstend.core.audit import AuditLog
    from opstend.core.jobs import ActionRegistry, Engine, FunctionAction
    from opstend.core.policy import Category, Governor, Policy
    from opstend.core.store import Store
    from opstend.selfmanage.proposal import Proposal
    from opstend.selfmanage.reconciler import Reconciler

    async def ok(params, ctx):
        return {}

    reg = ActionRegistry()
    reg.register(FunctionAction("x.deploy", "x", describe=lambda p: "deploy", execute=ok))
    engine = Engine(Store(), AuditLog(), reg)
    policy = Policy()
    policy.autonomy[Category.SYSTEM.value] = "auto"
    governor = Governor(policy)
    rec = Reconciler(governor, engine)
    for minutes in (50, 30, 5):  # three automatic tries within the hour, one just now
        governor.spend(Category.SYSTEM, "system/x", T0 - timedelta(minutes=minutes))
    assert governor.decide(Category.SYSTEM, "system/x", now=T0).verdict == "blocked"

    asked = Proposal(
        Category.SYSTEM, "system/x", "Set up x", "It failed 3 times",
        [Step(action="x.deploy", params={})], key="system:x", ask=True,
    )  # fmt: skip
    incident = await rec._act_on(asked, T0)
    assert incident.state == "waiting" and incident.job_id
    assert engine.get(incident.job_id).state == JobState.AWAITING_APPROVAL
    assert "needs you" not in str(incident.detail)
    # Without `ask` the same verdict stays a note for a person, and no job is made.
    alone = await rec._act_on(Proposal(
        Category.SYSTEM, "system/y", "Set up y", "Broken",
        [Step(action="x.deploy", params={})], key="system:y", budget="system/x",
    ), T0)  # fmt: skip
    assert alone.state == "needs_operator" and alone.job_id is None
