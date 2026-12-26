"""A job that stops OpsTend's OpenBao and a job that needs a secret from it do not run
at the same time (#687). Both only wait before they start."""

from __future__ import annotations

from datetime import timedelta

import pytest

from opstend import secrets_wait
from opstend.cluster.consensus import Role
from opstend.core.jobs import Job, JobState, Step
from opstend.core.models import utcnow
from opstend.core.store import Store


def store(**apps):
    found = Store(":memory:")
    for ident, secrets in {"openbao": {}, "advisories": {"KEY": "s1"}, "notes": {}, **apps}.items():
        found.put("workload", ident, {"id": ident, "secrets": secrets})
    return found


def job(*steps, **change):
    made = [Step(action=action, params={"workload": w} if w else {}) for action, w in steps]
    change = {"approved_by": "policy", "state": JobState.SCHEDULED, **change}
    return Job(title=" ".join(a for a, _ in steps), category="x", target="t", steps=made, **change)


BACKUP = ("workload.backup", "openbao")
SETUP = [("vulnerability_data.install", "advisories"), ("workload.deploy", "advisories")]
LATER = timedelta(minutes=1)


def holds(running, waiting, found=None, after=timedelta()):
    round_ = secrets_wait.Round(found or store(), "openbao", list(running), utcnow() + after)
    return round_.holds(waiting)


def test_a_job_that_needs_a_secret_waits_while_openbao_is_stopped():
    said = holds([job(BACKUP)], job(*SETUP))
    assert said and "OpenBao" in said and "workload.backup" in said


def test_and_the_job_that_stops_openbao_waits_for_one_that_runs():
    said = holds([job(*SETUP)], job(BACKUP))
    assert said and "vulnerability_data.install" in said


@pytest.mark.parametrize(
    "other",
    [
        job(("workload.deploy", "notes")),  # no secrets
        job(("workload.backup", "advisories")),  # copies data only
        job(("secrets.settle", "")),  # repairs OpenBao
        job(("workload.restore", "advisories")),
    ],
    ids=["no secrets", "backup", "repair", "restore"],
)
def test_what_does_not_wait(other):
    assert holds([job(BACKUP)], other) is None


def test_a_person_s_job_that_needs_a_secret_waits_like_any_other():
    """Nothing else waits for the secret: reading it while OpenBao is stopped fails."""
    by_hand = job(*SETUP, approved_by="admin")
    said = holds([job(BACKUP)], by_hand)
    assert said and "workload.backup" in said
    by_hand.message = said
    by_hand.remember_texts("message")
    assert holds([job(BACKUP)], by_hand, after=secrets_wait.NEEDS_AT_MOST + LATER) is None


def test_what_a_person_starts_now_stops_openbao_at_once():
    assert holds([job(*SETUP)], job(BACKUP, approved_by="admin")) is None


def test_a_person_s_job_for_later_waits_and_an_application_not_made_yet_counts():
    later = job(("workload.deploy", "new"), approved_by="admin", not_before=utcnow())
    assert holds([job(BACKUP)], later)


def test_a_move_counts_on_both_sides():
    """Seen live: an update of OpenBao started while an application was being moved."""
    move = job(("workload.relocate", "advisories"), approved_by="admin")
    assert holds([move], job(("workload.update", "openbao")))
    assert holds([job(BACKUP)], job(("workload.relocate_back", "advisories")))
    assert holds([job(("workload.relocate", "openbao"))], job(*SETUP))


def test_nothing_waits_without_an_openbao_of_opstend():
    assert secrets_wait.Round(store(), "", [job(BACKUP)], utcnow()).holds(job(*SETUP)) is None


def test_a_job_never_waits_for_itself():
    both = job(("workload.update", "openbao"), *SETUP)
    assert holds([], both) is None
    assert holds([job(*SETUP)], job(("host.update", ""), BACKUP))


def test_a_waiting_stopper_is_not_overtaken_by_newer_jobs():
    round_ = secrets_wait.Round(store(), "openbao", [job(*SETUP)], utcnow())
    assert round_.holds(job(BACKUP))
    newer = round_.holds(job(("workload.deploy", "advisories")))
    assert newer and "workload.backup" in newer


def test_each_direction_waits_at_most_so_long_also_after_a_change_of_leader():
    for running, waiting, limit in [
        (job(BACKUP), job(*SETUP), secrets_wait.NEEDS_AT_MOST),
        (job(*SETUP), job(BACKUP), secrets_wait.STOPS_AT_MOST),
    ]:
        said = holds([running], waiting)
        # As the replicated store keeps it: a new leader reads when the waiting began.
        waiting.message = said
        waiting.remember_texts("message")
        again = Job.model_validate(waiting.model_dump(mode="json"))
        assert holds([running], again, after=limit - LATER)
        assert holds([running], again, after=limit + LATER) is None
    assert timedelta(hours=2) == secrets_wait.STOPS_AT_MOST
    assert timedelta(seconds=900) == secrets_wait.NEEDS_AT_MOST


def test_the_round_knows_its_own_sentences_and_what_it_gave_up_on():
    waiting = job(*SETUP)
    waiting.message = holds([job(BACKUP)], waiting)
    waiting.remember_texts("message")
    assert secrets_wait.says_waiting(waiting) and not secrets_wait.says_waiting(job(BACKUP))
    round_ = secrets_wait.Round(store(), "openbao", [job(BACKUP)], utcnow() + timedelta(hours=1))
    assert round_.holds(waiting) is None and round_.gave_up == {waiting.id}


async def test_the_dispatcher_holds_and_says_why(monkeypatch):
    import asyncio

    from opstend import secretstore
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    monkeypatch.setattr(rt, "joining", lambda: False)
    monkeypatch.setattr(
        secretstore,
        "load",
        lambda _rt: secretstore.Settings(provider="managed", workload="openbao", active=True),
    )
    for ident, secrets in (("openbao", {}), ("advisories", {"KEY": "s1"})):
        rt.store.put("workload", ident, {"id": ident, "secrets": secrets})
    stopper = job(BACKUP, state=JobState.RUNNING)
    rt.store.put("job", stopper.id, stopper.model_dump(mode="json"))
    waiting = job(("workload.deploy", "advisories"))
    rt.store.put("job", waiting.id, waiting.model_dump(mode="json"))
    task = asyncio.create_task(asyncio.sleep(3600))
    monkeypatch.setattr(rt.raft, "role", Role.LEADER)
    rt._active = {stopper.id: ("copy", frozenset({"workload/openbao"}), task)}
    rt.engine.due = lambda: [rt.engine.get(waiting.id)]
    try:
        await rt.dispatch()
        found = rt.engine.get(waiting.id)
        assert found.state == JobState.SCHEDULED and "OpenBao" in found.message
    finally:
        task.cancel()
