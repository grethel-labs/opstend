"""A job that never ends keeps OpsTend from updating; a person may end it for the update
(#839). Uses the leading node of test_rollout_waits."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from opstend import actions
from opstend.api.app import build_app
from opstend.core.jobs import (
    ActionRegistry,
    Context,
    FunctionAction,
    Job,
    JobState,
    NeedsAPerson,
    Step,
)
from opstend.core.store import Store
from test_rollout_waits import SLOW, UPDATE, lead

__all__ = ["lead"]


def failed_update(rt, *titles, at="1"):
    step = Step(action=UPDATE, params={"node": rt.config.node.id, "version": "9.9.9"})
    step.output = {"in_the_way": list(titles), "node": rt.config.node.id, "version": "9.9.9"}
    job = Job(id=f"failed{at}", title="Update", category="upgrade", target="fleet", steps=[step])
    job.state = JobState.FAILED
    rt.store.put("job", job.id, job)
    return job


async def test_the_second_update_a_job_holds_up_is_said(lead):
    held = await lead.add("Copy a lot", Step(action=SLOW))
    await lead.rounds()
    failed_update(lead.rt, "Copy a lot", at="1")
    assert lead.rt._held_up_incidents() == []
    failed_update(lead.rt, "Copy a lot", at="2")
    [incident] = lead.rt._held_up_incidents()
    assert incident.job_id == held.id and incident.state == "needs_operator"
    assert "Copy a lot" in str(incident.title) and "2 times" in str(incident.title)
    lead.release.set()
    await lead.rounds()
    assert lead.rt._held_up_incidents() == [], "gone with the job"


async def test_the_update_ends_the_named_jobs_first_and_no_others(lead, monkeypatch):
    hang = await lead.add("Hangs", Step(action=SLOW))
    other = await lead.add("Other", Step(action=SLOW), target="workload/b")
    await lead.rounds()
    update = Job(title="u", category="upgrade", target="node/x", requested_by="anna")
    update.approved_by = "ben"
    await lead.rt._end_for_update(update, [hang.id])
    ended = lead.get(hang)
    assert ended.state == JobState.FAILED and ended.ended_by == "ben"
    assert lead.get(other).state == JobState.RUNNING
    lead.release.set()
    await lead.rounds()


async def test_a_job_that_will_not_end_does_not_hold_the_restart(lead, monkeypatch):
    monkeypatch.setattr(actions, "END_WAIT", 0)
    command = asyncio.Event()

    async def stubborn(params, ctx):
        while True:
            try:
                await command.wait()
                return {}
            except asyncio.CancelledError:
                if command.is_set():
                    raise

    lead.rt.registry._actions[SLOW] = FunctionAction(
        SLOW, "deploy", describe=lambda p: "x", execute=stubborn
    )
    hang = await lead.add("Hangs", Step(action=SLOW))
    await lead.rounds()
    assert [j["title"] for j in lead.rt._cut_off_by_restart()] == ["Hangs"]
    update = Job(title="u", category="upgrade", target="node/x", requested_by="anna")
    await lead.rt._end_for_update(update, [hang.id])
    assert lead.rt._cut_off_by_restart() == []
    command.set()
    await lead.rounds()


def test_only_a_person_can_approve_the_update_that_interrupts(lead):
    """The new job names the jobs, and neither the policy nor a token approves it."""
    rt = lead.rt

    async def go():
        held = await lead.add("Hangs", Step(action=SLOW))
        await lead.rounds()
        return held

    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        held = client.portal.call(go)
        rt.store.put("job", "failed1", failed_update(rt, "Hangs"))
        made = client.post("/api/jobs/failed1/update-anyway")
        assert made.status_code == 200, made.text
        job = made.json()
        assert job["state"] == "awaiting_approval"
        [step] = job["steps"]
        assert step["params"]["interrupt"] == [held.id]
        assert step["params"]["approved_by_a_person"] is True
        assert client.post("/api/jobs/nope/update-anyway").status_code == 404
        client.portal.call(lead.release.set)


def test_the_preview_names_them_and_says_what_happens(lead):
    said = actions._names_jobs_in_the_way(lead.rt.backend, lambda p: "Update")(
        {"node": "n", "interrupt": ["1"], "interrupt_titles": ["Copy a lot"]}
    )
    assert "Copy a lot" in said and "10 minutes" in said and "stopped with its node" in said


INTERRUPT = {"node": "n", "version": "9.9.9", "interrupt": ["1"]}  # without `PERSON`


async def test_the_engine_itself_keeps_an_interrupting_update_for_a_person(lead):
    """Whoever makes such a job and however: neither the policy nor a token approves it."""
    engine = lead.rt.engine
    job = await engine.preview(
        Job(title="u", category="upgrade", target="node/n",
            steps=[Step(action=UPDATE, params=INTERRUPT)]),
        auto_approve=True,
    )  # fmt: skip
    assert job.state == JobState.AWAITING_APPROVAL and job.approved_by is None
    for actor in ("policy", "anna"):
        with pytest.raises(NeedsAPerson):
            await engine.approve(job.id, actor, job.fingerprint)
    # Even a job that got approved some other way does not run for the policy.
    job.state, job.approved_by = JobState.SCHEDULED, "policy"
    lead.rt.store.put("job", job.id, job)
    ran = await engine.run(job.id)
    assert ran.state == JobState.FAILED and "person" in str(ran.steps[0].error)


def test_nobody_puts_such_a_job_together_over_the_api(lead):
    with TestClient(build_app(lead.rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        step = {"action": UPDATE, "params": INTERRUPT}
        body = {"title": "t", "target": "node/n", "steps": [step]}
        for url, sent in (("/api/jobs", body), ("/api/zorec/prepare", {"job": body})):
            r = client.post(url, json=sent)
            assert r.status_code == 422 and "own page" in r.text, r.text


async def test_no_other_action_ends_jobs_whatever_its_parameters_say():
    """Only the update of OpsTend has that rule for who approves, so only it may end jobs."""
    ended: list[str] = []
    store = Store()
    backend = actions.DemoBackend(store, delay=0)

    async def call(action, params):
        return {}

    async def interrupt(job, ids):
        ended.append(job.title)

    backend.call, backend.interrupt = call, interrupt
    registry = ActionRegistry()
    actions.register(registry, store, backend)
    for name in registry.names():
        if name == UPDATE:
            continue
        job = Job(title=name, category="x", target="y", steps=[Step(action=name)])
        ctx = Context(job=job, store=store, log=lambda m: None)
        await registry.get(name).run({"interrupt": ["1"]}, ctx)
    assert ended == []
    ctx = Context(job=job, store=store, log=lambda m: None)
    await registry.get(UPDATE).run({"interrupt": ["1"]}, ctx)
    assert len(ended) == 1


async def test_a_long_title_still_matches_what_the_update_said(lead):
    title = "Copy " + "a lot " * 50
    held = await lead.add(title, Step(action=SLOW))
    await lead.rounds()
    failed_update(lead.rt, title[:200], at="1")
    failed_update(lead.rt, title[:200], at="2")
    [incident] = lead.rt._held_up_incidents()
    assert incident.job_id == held.id
    with TestClient(build_app(lead.rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        made = client.post("/api/jobs/failed1/update-anyway")
        assert made.status_code == 200, made.text
        assert made.json()["steps"][0]["params"]["interrupt"] == [held.id]
        client.portal.call(lead.release.set)


def test_copies_in_the_way_are_not_said_to_be_gone(lead):
    with TestClient(build_app(lead.rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        lead.rt.store.put("job", "failed1", failed_update(lead.rt, "copying the data of shop"))
        refused = client.post("/api/jobs/failed1/update-anyway")
        assert refused.status_code == 409
        assert "copy of data" in refused.json()["detail"], refused.text
