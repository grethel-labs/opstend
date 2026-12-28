"""Restarts that change nothing become rarer, and never stop."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from opstend import i18n
from opstend.core.jobs import Job, JobState, Step
from opstend.core.models import Health, Service
from opstend.i18n import tr
from opstend.selfmanage import restarts

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
STEP = timedelta(minutes=10)


def service(**kw):
    return Service(id="wl-notes", name="Notes", workload_id="notes", **kw)


def job(ago, key="restart:wl-notes", state=JobState.SUCCEEDED, action="service.restart"):
    return Job(
        id=f"j{ago.total_seconds()}{key}{action}",
        title="x",
        category="restart",
        target="service/wl-notes",
        requested_by="opstend",
        state=state,
        idempotency_key=key,
        steps=[Step(action=action, params={"workload": "notes"}, title="x")],
        created_at=NOW - ago,
        updated_at=NOW - ago,
    )


def follow(svc, jobs, health=Health.CRITICAL, now=NOW, came_back=()):
    svc = svc.model_copy(update={"health": health})
    previous = svc.model_dump(mode="json")
    return restarts.follow(svc, previous, jobs, list(came_back), now)


def test_the_first_three_are_quick_and_then_each_waits_longer():
    waits = [restarts.wait_for(n) for n in range(8)]
    assert waits == [timedelta(0)] * 3 + [HOUR, 3 * HOUR, 6 * HOUR, 12 * HOUR, 12 * HOUR]
    svc = follow(service(), [job(n * timedelta(minutes=15)) for n in (3, 2, 1)])
    assert svc.restarts == 3 and svc.restarting_since == NOW - timedelta(minutes=45)
    assert restarts.held(svc, NOW) and restarts.next_try(svc) == NOW + timedelta(minutes=45)
    assert not restarts.held(svc, NOW + HOUR)


def test_what_did_not_run_is_not_counted():
    svc = follow(service(), [job(HOUR, state=JobState.REJECTED), job(HOUR * 2, key="other")])
    assert svc.restarts == 0 and not restarts.held(svc, NOW)


def test_jobs_that_were_cleared_away_do_not_lower_the_step():
    svc = follow(service(), [job(n * STEP) for n in (5, 4, 3, 2, 1)])
    assert follow(svc, [job(STEP)]).restarts == 5 == follow(svc, []).restarts


def test_healthy_for_long_enough_starts_over_and_since_when_is_written_once():
    jobs = [job(n * STEP) for n in (3, 2, 1)]
    svc = follow(follow(service(), jobs), jobs, Health.OK)
    assert svc.healthy_since == NOW and svc.restarts == 3
    later = follow(svc, jobs, Health.OK, NOW + timedelta(minutes=29))
    assert later.healthy_since == NOW and later.restarts == 3
    done = follow(later, jobs, Health.OK, NOW + timedelta(minutes=30))
    assert done.restarts == 0 and done.restarting_since is None
    assert follow(done, jobs, now=NOW + HOUR).restarts == 0, "what was before stays before"
    assert follow(later, jobs).healthy_since is None


def test_a_change_to_the_application_starts_over_and_a_backup_does_not():
    jobs = [job(n * STEP) for n in (4, 3, 2)]
    svc = follow(service(), jobs)
    backup = job(timedelta(minutes=5), key="backup:notes", action="workload.backup")
    assert follow(svc, [*jobs, backup]).restarts == 3
    changed = job(timedelta(minutes=5), key="", action="workload.configure")
    assert follow(svc, [*jobs, changed]).restarts == 0


def test_a_used_service_that_came_back_gets_one_try_at_once_and_at_most_one_an_hour():
    jobs = [job(n * STEP) for n in (3, 2, 1)]
    held = follow(service(), jobs, now=NOW - timedelta(minutes=50))
    back = NOW - timedelta(minutes=5)
    freed = follow(held, jobs, came_back=[back])
    assert freed.restarts == 3 and not restarts.held(freed, NOW)
    minute = timedelta(minutes=1)
    after = [*jobs, job(-minute)]  # that try ended a minute later, to no effect
    again = follow(freed, after, now=NOW + 2 * minute, came_back=[NOW + 1.5 * minute])
    assert restarts.held(again, NOW + 2 * minute), "it flaps: not again this hour"
    later = follow(again, after, now=NOW + 1.1 * HOUR, came_back=[NOW + HOUR])
    assert not restarts.held(later, NOW + 1.1 * HOUR)


def test_a_held_application_gets_no_restart_and_a_system_service_keeps_its_own_rules():
    from opstend.config import Config
    from opstend.runtime import Runtime
    from opstend.selfmanage.health import ProbeResult
    from opstend.selfmanage.reconciler import Observations

    reconciler = Runtime(Config(), demo=True, demo_delay=0.0).reconciler
    bad = [ProbeResult.UNHEALTHY] * 3
    held = service(health=Health.CRITICAL, restarts=4, restarted_at=datetime.now(UTC))
    system = held.model_copy(update={"id": "system-x", "workload_id": None})
    obs = Observations(services=[held, system], probes={held.id: bad, system.id: bad})
    targets = [p.target for p in reconciler.propose(obs) if p.key.startswith("restart:")]
    assert targets == ["service/system-x"]


def test_restarts_of_long_ago_are_not_counted_when_counting_begins():
    """Seen live: the first round after an update counted a day of restarts that had
    helped, and an application that just failed waited twelve hours."""
    old = [job(n * HOUR) for n in (20, 10, 5, 2)]
    assert follow(service(), old).restarts == 0
    assert follow(service(), [*old, job(timedelta(minutes=20))]).restarts == 1


def test_the_message_says_its_cause_in_the_readers_language():
    """Seen live: a German message with "Not running: ..." in the middle of it."""
    cause = tr("Not running: {names}", names="notes-db")
    svc = service(restarts=3, restarting_since=NOW, restarted_at=NOW, detail=cause)
    svc.detail = restarts.told(Service.model_validate(svc.model_dump(mode="json")))
    svc.remember_texts("detail")
    said = i18n.render(svc.i18n["detail"], "de")
    assert i18n.render(cause.meta(), "de") in said and str(cause) not in said


def test_a_change_counts_as_one_also_where_counting_begins():
    """Stopped and started again, the entry is new: what was before the change stays
    before it."""
    jobs = [job(n * STEP) for n in (5, 4, 3)]
    stopped = job(2 * STEP, key="", action="workload.power")
    assert follow(service(), [*jobs, stopped, job(STEP)]).restarts == 1
