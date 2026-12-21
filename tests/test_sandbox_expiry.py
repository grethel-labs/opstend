"""A sandbox that expires before anybody approved its start, and the jobs of an application
that is gone (seen in the live test on 1.92.0: the expired draft was removed, its job kept
waiting for an approval that would have started it again for a moment)."""

from datetime import UTC, datetime, timedelta

import pytest

from opstend import notify
from opstend.config import Config
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, Job, JobState, Step
from opstend.core.policy import Governor, Policy
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.selfmanage.reconciler import Observations, Reconciler
from opstend.workloads.models import Workload, sandbox_from

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
ACTIONS = ("workload.deploy", "workload.update", "workload.remove", "workload.restore",
           "workload.recover", "workload.backup")  # fmt: skip


def _engine():
    reg = ActionRegistry()

    async def ok(params, ctx):
        return {}

    for name in ACTIONS:
        reg.register(FunctionAction(name, "x", describe=lambda p, n=name: n, execute=ok))
    return Reconciler(Governor(Policy()), Engine(Store(), AuditLog(), reg))


async def _waiting(reconciler, target, *actions, by="anna"):
    steps = [Step(action=a, params={"workload": target}) for a in actions]
    job = Job(title=f"{actions[0]} {target}", category="deploy", target=f"workload/{target}",
              steps=steps, requested_by=by)  # fmt: skip
    job = await reconciler.engine.preview(job)
    assert job.state == JobState.AWAITING_APPROVAL
    return job.id


def _obs(*workloads):
    return Observations(workloads=list(workloads))


def _sandbox(state, expires=NOW - timedelta(minutes=5)):
    return {"id": "whoami-sbx", "name": "Whoami (Sandbox)", "environment": "sandbox",
            "state": state, "expires_at": expires.isoformat()}  # fmt: skip


async def test_an_expired_draft_takes_its_start_with_it():
    r = _engine()
    jid = await _waiting(r, "whoami-sbx", "workload.deploy")
    obs = _obs(_sandbox("removed"))
    await r.act([], NOW, gone=r.gone(obs, NOW))
    job = r.engine.get(jid)
    assert job.state == JobState.CANCELLED
    assert job.message == "The sandbox expired before it was approved."


async def test_an_application_removed_by_hand_takes_its_waiting_update_with_it():
    r = _engine()
    jid = await _waiting(r, "wiki", "workload.update")
    obs = _obs({"id": "wiki", "name": "Wiki", "environment": "production", "state": "removed"})
    await r.act([], NOW, gone=r.gone(obs, NOW))
    job = r.engine.get(jid)
    assert job.state == JobState.CANCELLED and job.message == "The application was removed."


async def test_the_removal_and_the_ways_back_stay():
    # "expired" comes before the removal: the job that removes it must not remove itself,
    # and a restore or recovery from a backup is a way back for what is gone.
    r = _engine()
    removal = await _waiting(r, "whoami-sbx", "workload.remove", by="system")
    restore = await _waiting(r, "wiki", "workload.restore")
    recover = await _waiting(r, "wiki", "workload.recover")
    obs = _obs(_sandbox("expired"),
               {"id": "wiki", "name": "Wiki", "environment": "production", "state": "removed"})  # fmt: skip
    await r.act([], NOW, gone=r.gone(obs, NOW))
    for jid in (removal, restore, recover):
        assert r.engine.get(jid).state == JobState.AWAITING_APPROVAL


async def test_a_job_that_would_make_it_again_goes_even_beside_a_removal():
    # Changing the network removes and deploys again: on an application that is gone it
    # would bring it back.
    r = _engine()
    jid = await _waiting(r, "wiki", "workload.remove", "workload.deploy")
    obs = _obs({"id": "wiki", "name": "Wiki", "environment": "production", "state": "removed"})
    await r.act([], NOW, gone=r.gone(obs, NOW))
    assert r.engine.get(jid).state == JobState.CANCELLED


async def test_what_runs_or_is_busy_keeps_its_jobs():
    r = _engine()
    running = await _waiting(r, "wiki", "workload.update")
    busy = await _waiting(r, "kuma", "workload.backup")
    obs = _obs({"id": "wiki", "name": "Wiki", "environment": "production", "state": "running"},
               {"id": "kuma", "name": "Kuma", "environment": "production", "state": "backing-up"})  # fmt: skip
    await r.act([], NOW, busy=r.busy(obs), gone=r.gone(obs, NOW))
    assert r.engine.get(running).state == JobState.AWAITING_APPROVAL  # a person asked for it
    assert r.engine.get(busy).state == JobState.AWAITING_APPROVAL


def test_gone_names_only_what_was_removed_or_expired():
    obs = _obs(_sandbox("expired"),
               {"id": "a", "environment": "production", "state": "running"},
               {"id": "b", "environment": "production", "state": "removed"},
               {"id": "c", "environment": "sandbox", "state": "removed",
                "expires_at": (NOW + timedelta(hours=1)).isoformat()})  # fmt: skip
    gone = Reconciler.gone(obs, NOW)
    assert set(gone) == {"workload/whoami-sbx", "workload/b", "workload/c"}
    assert str(gone["workload/whoami-sbx"]) == "The sandbox expired before it was approved."
    # Removed by hand before its time: not an expiry.
    assert str(gone["workload/c"]) == "The application was removed."


def test_a_sandbox_that_ran_ends_with_its_time_not_with_an_approval():
    ran = {**_sandbox("removed"), "started_at": (NOW - timedelta(hours=2)).isoformat()}
    gone = Reconciler.gone(_obs(ran), NOW)
    assert str(gone["workload/whoami-sbx"]) == "The time of the sandbox is over."


def test_a_sandbox_that_expired_unapproved_is_told_once_to_who_asked():
    from opstend.i18n import tr

    job = Job(title="Test Whoami (Sandbox) in a sandbox", category="deploy",
              target="workload/whoami-sbx", requested_by="anna", state=JobState.CANCELLED,
              message=tr("The sandbox expired before it was approved."),
              updated_at=NOW - timedelta(minutes=10))  # fmt: skip
    job.remember_texts("message")
    old = job.model_copy(update={"id": "old", "updated_at": NOW - timedelta(days=10)})
    other = job.model_copy(update={"id": "other", "message": "No longer needed.", "i18n": {}})
    [item] = notify.sandbox_items([job, old, other], "en", NOW)
    assert item.id == f"sandbox-expired:{job.id}" and item.person == "anna"
    assert "expired before it was approved" in item.title
    assert "Whoami" in item.detail and item.path == f"/jobs/{job.id}"


@pytest.fixture
async def rt():
    runtime = Runtime(Config(), demo=True, demo_delay=0.0)
    await runtime.start()
    try:
        yield runtime
    finally:
        await runtime.stop()


def _draft(rt, hours=1, made=None):
    source = Workload.model_validate(rt.store.get("workload", "kuma"))
    sbx = sandbox_from(source, hours=hours)
    if made is not None:
        sbx.created_at, sbx.expires_at = made, made + timedelta(hours=hours)
    rt.store.put("workload", sbx.id, sbx.model_dump(mode="json"))
    return sbx


async def test_a_sandbox_counts_its_time_from_its_start(rt):
    # Approved three hours after it was asked for: it still gets its whole hour.
    sbx = _draft(rt, hours=1, made=datetime.now(UTC) - timedelta(minutes=50))
    await rt.backend._workload("workload.deploy", {"workload": sbx.id, "host": sbx.host_id})
    doc = rt.store.get("workload", sbx.id)
    left = datetime.fromisoformat(doc["expires_at"]) - datetime.now(UTC)
    assert doc["state"] == "testing" and timedelta(minutes=58) < left <= timedelta(hours=1)
    assert doc["started_at"] is not None  # it ran: its end is not an unapproved draft's


async def test_a_sandbox_started_again_keeps_its_end(rt):
    sbx = _draft(rt, hours=1)
    await rt.backend._workload("workload.deploy", {"workload": sbx.id, "host": sbx.host_id})
    end = rt.store.get("workload", sbx.id)["expires_at"]
    await rt.backend._workload("workload.deploy", {"workload": sbx.id, "host": sbx.host_id})
    assert rt.store.get("workload", sbx.id)["expires_at"] == end


async def test_a_sandbox_whose_time_is_over_is_not_started_again(rt):
    sbx = _draft(rt, hours=1, made=datetime.now(UTC) - timedelta(hours=2))
    doc = {**rt.store.get("workload", sbx.id), "state": "removed"}
    rt.store.put("workload", sbx.id, doc)
    with pytest.raises(RuntimeError, match="install it again"):
        await rt.backend._workload("workload.deploy", {"workload": sbx.id, "host": sbx.host_id})
    assert rt.store.get("workload", sbx.id)["state"] == "removed"


async def _ran(reconciler, target, action, key=None):
    job = Job(title=f"{action} {target}", category="deploy", target=f"workload/{target}",
              steps=[Step(action=action, params={"workload": target})], idempotency_key=key)  # fmt: skip
    job = await reconciler.engine.preview(job, auto_approve=True)
    assert (await reconciler.engine.run(job.id)).state == JobState.SUCCEEDED


async def test_a_sandbox_forgotten_after_its_expiry_still_takes_its_start_with_it():
    # Seen live on 1.92.2: removed with its data, the expired draft is forgotten soon
    # after (no entry left), so its state cannot say that it is gone.
    r = _engine()
    jid = await _waiting(r, "whoami-sbx", "workload.deploy")
    await _ran(r, "whoami-sbx", "workload.remove", key="sandbox:whoami-sbx")
    await r.act([], NOW, gone=r.gone(_obs(), NOW), known=set())
    job = r.engine.get(jid)
    assert job.state == JobState.CANCELLED
    assert job.message == "The sandbox expired before it was approved."


async def test_a_forgotten_sandbox_that_ran_ends_with_its_time():
    r = _engine()
    jid = await _waiting(r, "whoami-sbx", "workload.update")
    await _ran(r, "whoami-sbx", "workload.deploy")
    await _ran(r, "whoami-sbx", "workload.remove", key="sandbox:whoami-sbx")
    await r.act([], NOW, gone=r.gone(_obs(), NOW), known=set())
    assert r.engine.get(jid).message == "The time of the sandbox is over."


async def test_a_forgotten_application_takes_its_waiting_jobs_with_it():
    r = _engine()
    update = await _waiting(r, "wiki", "workload.update")
    restore = await _waiting(r, "wiki", "workload.restore")
    there = await _waiting(r, "kuma", "workload.update")
    await r.act([], NOW, gone={}, known={"kuma"})
    assert r.engine.get(update).message == "The application was removed."
    assert r.engine.get(restore).state == JobState.AWAITING_APPROVAL  # a way back
    assert r.engine.get(there).state == JobState.AWAITING_APPROVAL


async def test_without_knowing_the_applications_nothing_is_taken_for_forgotten():
    r = _engine()
    jid = await _waiting(r, "wiki", "workload.update")
    await r.act([], NOW, gone={})
    assert r.engine.get(jid).state == JobState.AWAITING_APPROVAL
