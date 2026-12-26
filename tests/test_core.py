from datetime import UTC, datetime, time, timedelta
from typing import Any

import pytest

from opstend.core.audit import AuditLog
from opstend.core.jobs import (
    ActionRegistry,
    Engine,
    FunctionAction,
    Job,
    JobError,
    JobState,
    Step,
    StepState,
)
from opstend.core.policy import Autonomy, Category, Governor, Policy, Verdict
from opstend.core.store import ConflictError, Store
from opstend.core.windows import Window

# -- store ----------------------------------------------------------------


def test_store_versions_and_conflicts():
    s = Store()
    assert s.put("host", "a", {"x": 1}) == 1
    assert s.put("host", "a", {"x": 2}, expect_version=1) == 2
    with pytest.raises(ConflictError):
        s.put("host", "a", {"x": 3}, expect_version=1)
    assert s.get("host", "a") == {"x": 2}


def test_store_replace_kind_removes_missing():
    s = Store()
    s.put("guest", "1", {"n": 1})
    s.put("guest", "2", {"n": 2})
    s.replace_kind("guest", {"2": {"n": 22}, "3": {"n": 3}})
    assert [d["n"] for d in s.list("guest")] == [22, 3]


def test_store_apply_rejects_unknown():
    with pytest.raises(ValueError):
        Store().apply({"op": "drop"})


# -- audit ----------------------------------------------------------------


def test_audit_chain_detects_tampering():
    log = AuditLog()
    log.record("alice", "job.approve", "guest/1")
    log.record("opstend", "guest.start", "guest/1")
    assert log.verify()
    log._db.execute("UPDATE audit SET actor='mallory' WHERE seq=1")
    assert not log.verify()


# -- windows --------------------------------------------------------------


def test_window_follows_local_time_across_dst():
    w = Window(days=["sun"], start=time(2, 0), duration_minutes=120, timezone="Europe/Berlin")
    # Sunday 2026-03-29 is the DST switch in Europe. 01:30 UTC is 03:30 CEST.
    assert w.is_open(datetime(2026, 3, 29, 1, 30, tzinfo=UTC))
    # A winter Sunday: 02:30 CET is 01:30 UTC.
    assert w.is_open(datetime(2026, 1, 4, 1, 30, tzinfo=UTC))
    assert not w.is_open(datetime(2026, 1, 4, 4, 30, tzinfo=UTC))


def test_window_next_open_is_in_future():
    w = Window(days=["wed"], start=time(22, 0), timezone="UTC")
    now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)  # Saturday
    start, end = w.next_open(now)
    assert start.weekday() == 2 and start > now and end > start


def test_window_validation():
    with pytest.raises(ValueError):
        Window(days=["funday"])
    with pytest.raises(ValueError):
        Window(duration_minutes=1)


# -- policy ---------------------------------------------------------------


def test_governor_budget_cooldown_and_window():
    policy = Policy(
        window=Window(days=["mon"], start=time(0, 0), duration_minutes=60, timezone="UTC")
    )
    g = Governor(policy)
    t0 = datetime(2026, 11, 30, 0, 10, tzinfo=UTC)  # Monday, inside window
    assert g.decide(Category.RESTART, "svc", now=t0).verdict == Verdict.RUN
    g.spend(Category.RESTART, "svc", now=t0)
    assert (
        g.decide(Category.RESTART, "svc", now=t0 + timedelta(minutes=1)).verdict == Verdict.BLOCKED
    )
    for i in range(2):
        g.spend(Category.RESTART, "svc", now=t0 + timedelta(minutes=11 * (i + 1)))
    later = t0 + timedelta(minutes=40)
    assert "budget" in g.decide(Category.RESTART, "svc", now=later).reason
    outside = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    assert g.decide(Category.PATCH, "host", now=outside).verdict == Verdict.WAIT_WINDOW
    assert g.decide(Category.PATCH, "host", urgent=True, now=outside).verdict == Verdict.RUN


def test_governor_respects_autonomy_and_kill_switch():
    policy = Policy()
    policy.autonomy[Category.NETWORK] = Autonomy.OBSERVE
    g = Governor(policy)
    assert g.decide(Category.NETWORK, "sw").verdict == Verdict.RECORD_ONLY
    assert g.decide(Category.UPGRADE, "x").verdict == Verdict.WAIT_APPROVAL
    policy.kill_switch = True
    assert g.decide(Category.RESTART, "svc").verdict == Verdict.WAIT_APPROVAL


# -- jobs -----------------------------------------------------------------


def _engine(state: dict, fail: str | None = None, leader=lambda: True, error: Any = "boom"):
    store = Store()
    reg = ActionRegistry()

    def make(name):
        async def execute(params, ctx):
            if name == fail:
                raise RuntimeError(error)
            state[name] = params.get("value", True)
            return {"before": None}

        async def undo(params, ctx, result):
            state.pop(name, None)

        reg.register(
            FunctionAction(
                name,
                "power",
                describe=lambda p: f"set {name}",
                execute=execute,
                undo=undo,
                facts=lambda p, s: s.get("guest", "g1"),
            )
        )

    for n in ("a", "b", "c"):
        make(n)
    return Engine(store, AuditLog(), reg, is_leader=leader), store


async def test_job_runs_with_approval_and_readback():
    state: dict = {}
    engine, _store = _engine(state)
    job = await engine.preview(
        Job(title="t", category="power", target="g1", steps=[Step(action="a"), Step(action="b")])
    )
    assert job.state == JobState.AWAITING_APPROVAL
    assert job.steps[0].effect == "set a"
    await engine.approve(job.id, "alice", job.fingerprint)
    done = await engine.run(job.id)
    assert done.state == JobState.SUCCEEDED
    assert state == {"a": True, "b": True}


async def test_stale_preview_is_refused():
    engine, store = _engine({})
    store.put("guest", "g1", {"state": "stopped"})
    job = await engine.preview(
        Job(title="t", category="power", target="g1", steps=[Step(action="a")])
    )
    store.put("guest", "g1", {"state": "running"})
    with pytest.raises(JobError):
        await engine.approve(job.id, "alice")
    # Nobody declined it: it is withdrawn, so a proposal of the same change comes again.
    assert engine.get(job.id).state == JobState.CANCELLED


async def test_failure_rolls_back_completed_steps():
    state: dict = {}
    engine, _ = _engine(state, fail="c")
    job = await engine.preview(
        Job(
            title="t",
            category="power",
            target="g1",
            steps=[Step(action="a"), Step(action="b"), Step(action="c")],
        ),
        auto_approve=True,
    )
    done = await engine.run(job.id)
    assert done.state == JobState.ROLLED_BACK
    assert state == {}
    assert [s.state for s in done.steps] == [
        StepState.ROLLED_BACK,
        StepState.ROLLED_BACK,
        StepState.FAILED,
    ]


async def test_a_step_whose_readback_fails_is_taken_back_too():
    """Seen live (2026-12-21): the Proxmox firewall step made its change, its readback
    did not confirm it, and the change stayed - half made and cutting people off."""
    state: dict = {}
    engine, _ = _engine(state)

    async def made(params, ctx):
        state["d"] = True
        return {"before": None}

    async def gone(params, ctx, result):
        state.pop("d", None)

    async def unconfirmed(params, ctx, result):
        return False

    action = FunctionAction("d", "power", describe=lambda p: "set d", execute=made,
                            check=unconfirmed, undo=gone)  # fmt: skip
    action.take_back_unconfirmed = True  # type: ignore[attr-defined]
    engine.registry.register(action)
    job = await engine.preview(
        Job(title="t", category="power", target="g1", steps=[Step(action="a"), Step(action="d")]),
        auto_approve=True,
    )
    done = await engine.run(job.id)
    assert state == {}
    assert done.state == JobState.ROLLED_BACK
    assert [s.state for s in done.steps] == [StepState.ROLLED_BACK, StepState.FAILED]
    assert "readback" in (done.steps[1].error or "")
    # An action that does not say so keeps what it made (a withdrawal stays withdrawn).
    state.clear()
    action.take_back_unconfirmed = False  # type: ignore[attr-defined]
    job = await engine.preview(
        Job(title="t", category="power", target="g1", steps=[Step(action="d")]),
        auto_approve=True,
    )
    done = await engine.run(job.id)
    assert state == {"d": True} and done.state == JobState.FAILED


async def test_why_a_step_failed_is_shown_in_the_readers_language():
    """Seen in the lab: a German page said "After the update these services failed"."""
    from opstend import i18n

    said = i18n.tr("These applications did not start again: {apps}.", apps="Wiki")
    engine, store = _engine({}, fail="a", error=said)
    job = await engine.preview(
        Job(title="t", category="power", target="g1", steps=[Step(action="a")]),
        auto_approve=True,
    )
    await engine.run(job.id)
    shown = i18n.localize(store.get("job", job.id), "de")["steps"][0]["error"]
    german = i18n.catalog("de")["These applications did not start again: {apps}."]
    assert shown == german.format(apps="Wiki") != str(said)


async def test_idempotency_key_returns_existing_job():
    engine, _ = _engine({})
    j1 = await engine.preview(
        Job(title="t", category="power", target="g", idempotency_key="k", steps=[Step(action="a")])
    )
    j2 = await engine.preview(
        Job(title="t", category="power", target="g", idempotency_key="k", steps=[Step(action="a")])
    )
    assert j1.id == j2.id


async def test_non_leader_cannot_run():
    engine, _ = _engine({}, leader=lambda: False)
    job = await engine.preview(
        Job(title="t", category="power", target="g", steps=[Step(action="a")]), auto_approve=True
    )
    with pytest.raises(JobError):
        await engine.run(job.id)


def test_secret_files_must_stay_private(tmp_path):
    import os

    import pytest

    from opstend.config import read_secret

    f = tmp_path / "s"
    f.write_text("token\n")
    f.chmod(0o600)
    assert read_secret(str(f)) == "token"
    f.chmod(0o640)  # group is our own group here
    assert read_secret(str(f)) == "token"
    f.chmod(0o644)
    with pytest.raises(PermissionError):
        read_secret(str(f))
    assert os.getgid() == f.stat().st_gid


async def test_a_new_leader_carries_on_only_what_is_safe_to_run_again():
    state: dict = {}
    engine, _ = _engine(state)

    async def update(params, ctx):
        return {}

    engine.registry.register(
        FunctionAction("opstend.self_update", "upgrade", describe=lambda p: "u", execute=update)
    )
    ids = []
    for second in ("opstend.self_update", "c"):
        job = await engine.preview(
            Job(
                title="t",
                category="upgrade",
                target=second,
                steps=[Step(action="a"), Step(action=second)],
            ),
            auto_approve=True,
        )
        # The leader stopped while the second step ran.
        job.state = JobState.RUNNING
        job.steps[0].state, job.steps[1].state = StepState.DONE, StepState.RUNNING
        await engine._save(job)
        ids.append(job.id)
    resumed, abandoned = [await engine.adopt(i) for i in ids]
    assert resumed.state == JobState.SCHEDULED and resumed.not_before is None
    assert [s.state for s in resumed.steps] == [StepState.DONE, StepState.PENDING]
    done = await engine.run(resumed.id)
    assert done.state == JobState.SUCCEEDED and "a" not in state, "done steps stay done"
    assert abandoned.state == JobState.FAILED and "Check the target" in abandoned.message
    assert [s.state for s in abandoned.steps] == [StepState.DONE, StepState.FAILED]
    assert (await engine.adopt(ids[1])).state == JobState.FAILED, "only once"


async def test_what_cannot_be_taken_back_is_not_called_rolled_back():
    """Seen in the lab: five hosts had their packages updated, the sixth step failed,
    and the job said the completed steps were rolled back. Nothing had been.
    """
    state: dict = {}
    engine, _ = _engine(state, fail="c")

    async def install(params, ctx):
        return {}

    engine.registry.register(
        FunctionAction("install", "power", describe=lambda p: "install", execute=install)
    )
    job = await engine.preview(
        Job(
            title="t",
            category="power",
            target="g1",
            steps=[Step(action="install"), Step(action="a"), Step(action="c")],
        ),
        auto_approve=True,
    )
    done = await engine.run(job.id)
    assert done.state == JobState.FAILED
    assert [s.state for s in done.steps] == [
        StepState.DONE,
        StepState.ROLLED_BACK,
        StepState.FAILED,
    ]
    assert "stays in place" in done.message


def test_only_actions_with_a_way_back_claim_one():
    from opstend import actions

    registry = ActionRegistry()
    store = Store()
    actions.register(registry, store, actions.LiveBackend(store, {}, {}, {}))
    # An update goes back only to the snapshot its job took (updates.host_way_back).
    assert registry.get("host.patch").reversible
    assert not registry.get("host.update_check").reversible
    assert registry.get("vpn.access").reversible
    import inspect

    undo = inspect.getsource(actions.LiveBackend.undo)
    assert all(f'"{name}"' in undo for name in actions.LiveBackend.reversible)


async def test_a_leader_that_lost_the_lead_during_a_step_saves_nothing_more_of_the_job():
    """Two nodes never write one job at once: the new leader carries it on."""
    state: dict = {}
    leads = {"now": True}
    engine, _ = _engine(state, leader=lambda: leads["now"])

    async def hand_over(params, ctx):
        leads["now"] = False  # e.g. it gave its vote away (cluster.lent_votes)
        return {}

    engine.registry.register(
        FunctionAction("host.update_vote", "patch", describe=lambda p: "v", execute=hand_over)
    )
    job = await engine.preview(
        Job(title="t", category="patch", target="g1",
            steps=[Step(action="host.update_vote"), Step(action="a")]),
        auto_approve=True,
    )  # fmt: skip
    await engine.run(job.id)
    saved = engine.get(job.id)
    assert saved.state == JobState.RUNNING and saved.steps[0].state == StepState.RUNNING
    assert "a" not in state


async def test_steps_done_under_an_earlier_leader_are_taken_back_too():
    state: dict = {}
    engine, _ = _engine(state, fail="c")
    job = await engine.preview(
        Job(title="t", category="power", target="g1",
            steps=[Step(action="a"), Step(action="c")]),
        auto_approve=True,
    )  # fmt: skip
    job.state = JobState.SCHEDULED
    job.steps[0].state, job.steps[0].output = StepState.DONE, {"before": None}
    state["a"] = True
    await engine._save(job)
    done = await engine.run(job.id)
    assert done.state == JobState.ROLLED_BACK and "a" not in state
    assert [s.state for s in done.steps] == [StepState.ROLLED_BACK, StepState.FAILED]


@pytest.mark.parametrize("fails", [False, True])
async def test_what_a_step_noted_stays_in_its_output(fails):
    from opstend.core import journal

    engine, _store = _engine({})

    async def noted(params, ctx):
        journal.note("attempt 1 failed")
        if fails:
            raise RuntimeError("gave up")
        return {"x": 1}

    engine.registry.register(
        FunctionAction("noted", "power", describe=lambda p: "n", execute=noted)
    )
    job = await engine.preview(
        Job(title="t", category="power", target="h", steps=[Step(action="noted")])
    )
    await engine.approve(job.id, "ada")
    done = await engine.run(job.id)
    assert [x["text"] for x in done.steps[0].output["attempts"]] == ["attempt 1 failed"]


async def test_a_step_that_did_only_part_says_so_in_the_log_and_in_the_job():
    async def execute(params, ctx):
        return {"note": "one is missing", "partly": {"missing": {"beta": "asleep"}}}

    reg = ActionRegistry()
    reg.register(FunctionAction("m", "power", describe=lambda p: "move", execute=execute))
    engine = Engine(Store(), AuditLog(), reg)
    job = await engine.preview(
        Job(title="t", category="power", target="g1", steps=[Step(action="m")])
    )
    await engine.approve(job.id, "alice", job.fingerprint)
    done = await engine.run(job.id)
    assert (done.state, done.message) == (JobState.SUCCEEDED, "one is missing")
    (entry,) = [e for e in engine.audit.entries() if e["action"] == "m"]
    assert entry["outcome"] == "partial" and entry["detail"]["missing"] == {"beta": "asleep"}
