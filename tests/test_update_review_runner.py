"""Running reviews as background work of the leader, resuming them, and following the
takeover job (docs/design-autonomous-updates.md, "The review", "The plan and the takeover")."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from opstend.builder.trial import Outcome
from opstend.config import Config
from opstend.core.jobs import Job
from opstend.runtime import Runtime
from opstend.workloads.reviews import runner as review_runner
from opstend.workloads.reviews import store
from opstend.workloads.reviews.model import ReviewState, StepState
from opstend.workloads.reviews.steps import TrialResult
from test_update_review_steps import Tools

NEW = "ghcr.io/acme/kuma:2.1@sha256:" + "c" * 64


@pytest.fixture
async def rt():
    # Started on the test's own loop, not in a TestClient thread (see the first test).
    runtime = Runtime(Config(), demo=True, demo_delay=0.0)
    await runtime.start()
    try:
        doc = runtime.store.get("workload", "kuma")
        runtime.store.put("workload", "kuma", {**doc, "updates": "autonomous"})
        yield runtime
    finally:
        await runtime.stop()


def params(**more):
    return {"workload": "kuma", "review": "", "kind": "patch", "images": {"app": NEW},
            "adapter": "", "from": "2.0.1", "to": "2.1", **more}  # fmt: skip


def reviews_of(rt, tools):
    return review_runner.Reviews(rt, tools_for=lambda review, w: tools)


async def finished(reviews, rid):
    await asyncio.wait_for(reviews.tasks[rid], 5)
    return store.get(reviews.rt.store, rid)


async def test_the_runtime_runs_on_the_tests_own_loop(rt):
    # One loop, one thread, as in production: the raft heartbeat in a second thread can
    # apply an entry before its writer registered to hear of it, and the write then waits
    # out its whole timeout (a flaky TimeoutError under load).
    loop = asyncio.get_running_loop()
    assert rt._tasks and all(task.get_loop() is loop for task in rt._tasks)


async def test_a_review_job_stores_the_review_and_runs_it(rt):
    reviews = reviews_of(rt, Tools())
    rid = await reviews.begin(params(), "policy")
    r = await finished(reviews, rid)
    assert r.state == ReviewState.PASSED and r.workload == "kuma" and r.images == {"app": NEW}
    assert r.from_version == "2.0.1" and r.to_version == "2.1"
    actions = [e["action"] for e in rt.audit.entries(limit=50)]
    assert "update.review.start" in actions and "update.review.verdict" in actions


async def test_the_same_version_is_not_reviewed_twice(rt):
    reviews = reviews_of(rt, Tools())
    rid = await reviews.begin(params(), "policy")
    await finished(reviews, rid)
    with pytest.raises(review_runner.Busy):
        await reviews.begin(params(), "policy")


async def test_a_review_that_was_under_way_starts_its_step_again(rt):
    tools = Tools()
    reviews = reviews_of(rt, tools)
    rid = await reviews.begin(params(), "policy", run=False)
    r = store.get(rt.store, rid)
    r.step, r.at("found").state, r.at("notes").state = 3, StepState.OK, StepState.OK
    r.at("function").state = StepState.RUNNING
    await store.save(rt, r)
    await reviews.recover()  # a new leader
    r = await finished(reviews, rid)
    assert r.state == ReviewState.PASSED
    assert len(tools.tried) == 1  # the copy was tried once, from step 3


async def test_recover_leaves_a_review_with_its_task_alone(rt):
    tools = Tools()
    reviews = reviews_of(rt, tools)
    rid = await reviews.begin(params(), "policy")
    await reviews.recover()
    await finished(reviews, rid)
    assert len(tools.tried) == 1


async def test_a_crash_in_a_step_fails_the_review_with_the_reason(rt):
    class Broken(Tools):
        async def try_copy(self, specs):
            raise RuntimeError("the host is gone")

    reviews = reviews_of(rt, Broken())
    rid = await reviews.begin(params(), "policy")
    r = await finished(reviews, rid)
    assert r.state == ReviewState.FAILED and "the host is gone" in r.reasons[0].text


def _job(rt, state, key, not_before=None):
    rt.store.put("job", "j1", {"id": "j1", "state": state, "idempotency_key": key,
                               "not_before": not_before, "title": "t", "category": "upgrade",
                               "target": "workload/kuma", "reason": "", "steps": []})  # fmt: skip


async def _passed(rt):
    reviews = reviews_of(rt, Tools())
    rid = await reviews.begin(params(), "policy")
    await finished(reviews, rid)
    return reviews, rid


async def test_the_takeover_job_is_found_and_its_time_kept(rt):
    reviews, rid = await _passed(rt)
    _job(rt, "scheduled", f"app-update-review:{rid}", "2026-12-20T02:00:00+00:00")
    await reviews.follow()
    r = store.get(rt.store, rid)
    assert r.job == "j1" and r.scheduled_for.startswith("2026-12-20T02:00")
    assert any(e["action"] == "update.plan" for e in rt.audit.entries(limit=50))


@pytest.mark.parametrize(
    ("job_state", "review_state"),
    [("succeeded", "taken_over"), ("failed", "taken_back"), ("rolled_back", "taken_back")],
)
async def test_the_outcome_of_the_takeover_is_kept(rt, job_state, review_state):
    reviews, rid = await _passed(rt)
    _job(rt, job_state, f"app-update-review:{rid}")
    await reviews.follow()
    assert store.get(rt.store, rid).state == review_state


async def test_a_takeover_taken_back_keeps_the_reason_of_its_failed_step(rt):
    # The job's own message only says that a step failed; the person needs to know which
    # and why, in the band, on the program page, in the report and in the message.
    reviews, rid = await _passed(rt)
    _job(rt, "failed", f"app-update-review:{rid}")
    why = "Open port 8085 for web: port 8085 on 10.94.0.20 is already used by python3."
    steps = [{"action": "workload.backup", "state": "done"},
             {"action": "workload.update", "state": "failed", "error": why}]  # fmt: skip
    message = "A step failed. Check the target; manual follow-up may be needed."
    rt.store.put("job", "j1", {**rt.store.get("job", "j1"), "steps": steps, "message": message})
    await reviews.follow()
    r = store.get(rt.store, rid)
    assert r.state == ReviewState.TAKEN_BACK and r.reasons[-1].text == why


async def test_a_takeover_taken_back_without_a_step_error_keeps_the_jobs_message(rt):
    reviews, rid = await _passed(rt)
    _job(rt, "rolled_back", f"app-update-review:{rid}")
    rt.store.put("job", "j1", {**rt.store.get("job", "j1"), "message": "The checks failed."})
    await reviews.follow()
    assert store.get(rt.store, rid).reasons[-1].text == "The checks failed."


async def test_a_category_that_only_reports_takes_nothing_over(rt):
    from opstend.core.policy import Autonomy, Category

    reviews, rid = await _passed(rt)
    rt.governor.policy.autonomy[Category.PATCH] = Autonomy.OBSERVE
    await reviews.follow()
    r = store.get(rt.store, rid)
    assert r.state == ReviewState.WAITS and [x.kind for x in r.reasons] == ["observe"]


async def test_switching_the_rule_away_cancels_the_open_review_and_its_job(rt):
    reviews, rid = await _passed(rt)
    _job(rt, "scheduled", f"app-update-review:{rid}", "2026-12-20T02:00:00+00:00")
    await reviews.follow()
    doc = rt.store.get("workload", "kuma")
    rt.store.put("workload", "kuma", {**doc, "updates": "ask"})
    await reviews.follow()
    assert store.get(rt.store, rid).state == ReviewState.CANCELLED
    assert rt.store.get("job", "j1")["state"] == "cancelled"


async def test_switching_the_rule_away_keeps_a_takeover_a_person_moved(rt):
    # Moving makes the time the person's: the policy's job is not withdrawn behind their back.
    reviews, rid = await _passed(rt)
    _job(rt, "scheduled", f"app-update-review:{rid}", "2026-12-20T02:00:00+00:00")
    moved = {"approved_by": "policy", "moved_by": "olga", "moved_at": "2026-12-19T20:00:00+00:00"}
    rt.store.put("job", "j1", {**rt.store.get("job", "j1"), **moved})
    await reviews.follow()
    doc = rt.store.get("workload", "kuma")
    rt.store.put("workload", "kuma", {**doc, "updates": "ask"})
    await reviews.follow()
    assert rt.store.get("job", "j1")["state"] == "scheduled"
    assert store.get(rt.store, rid).state == ReviewState.PASSED


def test_tools_try_result_shape():
    # The real tools give the steps what the fakes give them.
    assert TrialResult(Outcome(ok=True)).copy == []


async def test_a_review_a_person_started_under_ask_is_not_cancelled(rt):
    doc = rt.store.get("workload", "kuma")
    rt.store.put("workload", "kuma", {**doc, "updates": "ask"})
    reviews = reviews_of(rt, Tools())
    rid = await reviews.begin(params(), "olga")
    await finished(reviews, rid)
    await reviews.follow()
    assert store.get(rt.store, rid).state == ReviewState.PASSED


async def test_the_review_job_run_again_goes_on_with_the_same_review(rt):
    reviews = reviews_of(rt, Tools())
    rid = await reviews.begin(params(), "policy", run=False)
    assert await reviews.begin(params(), "opstend", resume=True) == rid
    assert (await finished(reviews, rid)).state == ReviewState.PASSED


class Waiting(Tools):
    """A copy that runs until the test lets it go."""

    def __init__(self, **over):
        super().__init__(**over)
        self.go = asyncio.Event()

    async def try_copy(self, specs):
        await self.go.wait()
        return await super().try_copy(specs)


async def test_a_running_review_counts_as_busy_for_its_application(rt):
    # Found live: a copy that no running job named was removed as left over mid-review.
    tools = Waiting()
    reviews = reviews_of(rt, tools)
    rt.reviews = reviews
    rid = await reviews.begin(params(), "policy")
    await asyncio.sleep(0.05)
    assert reviews.touching() == {"workload/kuma"}
    assert "workload/kuma" in rt._busy()
    tools.go.set()
    await finished(reviews, rid)
    assert reviews.touching() == set()


async def test_the_review_job_lasts_as_long_as_its_review(rt):
    tools = Waiting()
    reviews = reviews_of(rt, tools)
    rid = await reviews.begin(params(), "policy")
    waiting = asyncio.create_task(reviews.finish(rid))
    await asyncio.sleep(0.05)
    assert not waiting.done()
    tools.go.set()
    await asyncio.wait_for(waiting, 5)
    assert store.get(rt.store, rid).state == ReviewState.PASSED


async def test_new_findings_are_those_the_running_images_do_not_have(rt, monkeypatch):
    # Found live: right after an installation nothing of the running version was scanned
    # yet, so every finding of the new images looked new and the review waited.
    from opstend import vulndata
    from opstend.core.models import Finding as Seen
    from opstend.security import images
    from opstend.workloads.models import Workload
    from opstend.workloads.reviews.tools import LiveTools

    def seen(wid, cve, severity="high"):
        return Seen(id=f"workload/{wid}:{cve}", target=f"workload/{wid}", kind="vulnerability",
                    severity=severity, title=cve, cve=cve)  # fmt: skip

    async def scan(runner, workloads, service, where=None):
        out = []
        for w in workloads:
            new = any("2.1" in s["image"] for s in w["services"])
            out += [seen(w["id"], "CVE-OLD")] + ([seen(w["id"], "CVE-NEW")] if new else [])
        return out, []

    monkeypatch.setattr(images, "scan_with_service", scan)
    monkeypatch.setattr(vulndata, "client", lambda rt: object())
    from opstend.workloads.reviews.model import new_review

    r = new_review("kuma", "patch", "2.0.1", "2.1", {"app": NEW})
    w = Workload.model_validate(rt.store.get("workload", "kuma"))
    tools = LiveTools(rt, r, w)
    monkeypatch.setattr(tools, "_runner", lambda: object())
    found = await tools.scan_new()
    assert [f.cve for f in found] == ["CVE-NEW"]


async def test_a_trial_that_cannot_be_made_now_is_made_again_later(rt):
    from opstend.workloads.reviews.steps import NotNow

    class Busy(Tools):
        async def try_copy(self, specs):
            raise NotNow("Miniflux cannot be backed up right now.")

    reviews = reviews_of(rt, Busy())
    rid = await reviews.begin(params(), "policy")
    await asyncio.wait_for(reviews.tasks[rid], 5)
    assert store.get(rt.store, rid) is None  # not failed: the next window reviews it again
    assert any(e["action"] == "update.review.not_now" for e in rt.audit.entries(limit=50))


@pytest.mark.parametrize("kind", ["adapter", "patch"])
async def test_probes_get_the_connection_of_the_version_on_trial(rt, monkeypatch, kind):
    from opstend.builder.trial import Outcome
    from opstend.workloads.models import Workload
    from opstend.workloads.reviews import probes
    from opstend.workloads.reviews.model import new_review
    from opstend.workloads.reviews.tools import LiveTools

    new = rt.adapters()["advisories"]
    given = []

    class Ops:
        async def update_adapter(self, *_a, inspect, **_k):
            return {"outcome": Outcome(ok=True, inspected=await inspect(w, None))}

        async def update(self, *_a, inspect, **_k):
            return {"outcome": Outcome(ok=True, inspected=await inspect(w, None))}

    async def run(specs, copy, runner, *, connection=None):
        given.append(connection)
        return []

    monkeypatch.setattr(probes, "run", run)
    monkeypatch.setattr(rt.backend, "backup_ops", lambda: Ops(), raising=False)
    w = Workload.model_validate(rt.store.get("workload", "kuma"))
    tools = LiveTools(rt, new_review("kuma", kind, "0.2.0", new.version, {"app": NEW}), w)
    monkeypatch.setattr(tools, "_adapter", lambda: new)
    await tools.try_copy([])
    if kind == "adapter":
        assert given[0].command == ["advisories", "connection"]
    else:  # other images of the same definition: no port moves
        assert given == [None]


async def test_live_tools_tell_a_trial_that_could_not_be_made_from_a_failed_one(rt, monkeypatch):
    from opstend.workloads.models import Workload
    from opstend.workloads.reviews.model import new_review
    from opstend.workloads.reviews.steps import NotNow
    from opstend.workloads.reviews.tools import LiveTools

    class Ops:
        async def update(self, *_a, **_k):
            raise RuntimeError("kuma cannot be backed up right now")

    monkeypatch.setattr(rt.backend, "backup_ops", lambda: Ops(), raising=False)
    w = Workload.model_validate(rt.store.get("workload", "kuma"))
    tools = LiveTools(rt, new_review("kuma", "patch", "2.0.1", "2.1", {"app": NEW}), w)
    with pytest.raises(NotNow):
        await tools.try_copy([])


@pytest.mark.parametrize("kind", ["patch", "adapter"])
async def test_a_review_cut_off_by_another_node_is_not_made_without_end(rt, monkeypatch, kind):
    from opstend.workloads.models import Workload
    from opstend.workloads.reviews.model import new_review
    from opstend.workloads.reviews.steps import NotNow
    from opstend.workloads.reviews.tools import LiveTools
    from opstend.workloads.update_ops import NoVerdict

    counted = []

    class Ops:
        async def update(self, *_a, **_k):
            raise NoVerdict("b stayed away.")

        update_adapter = update

        async def interrupted(self, *what):
            counted.append(what)

    monkeypatch.setattr(rt.backend, "backup_ops", lambda: Ops(), raising=False)
    w = Workload.model_validate(rt.store.get("workload", "kuma"))
    tools = LiveTools(rt, new_review("kuma", kind, "2.0.1", "2.1", {"app": NEW}), w)
    monkeypatch.setattr(tools, "_adapter", lambda: SimpleNamespace(version="2.1"))
    with pytest.raises(NotNow):
        await tools.try_copy([])
    # Under the version offered: self-management looks there before the next review.
    assert counted == [("kuma", {"app": NEW}, "b stayed away.", "2.1" if kind == "adapter" else "")]


async def test_a_review_without_memory_for_a_copy_is_not_counted(rt, monkeypatch):
    from opstend.workloads.models import Workload
    from opstend.workloads.reviews.model import new_review
    from opstend.workloads.reviews.steps import NotNow
    from opstend.workloads.reviews.tools import LiveTools
    from opstend.workloads.update_ops import NoMemoryVerdict

    class Ops:
        async def update(self, *_a, **_k):
            raise NoMemoryVerdict("a has 1 MB free.")

        async def interrupted(self, *what):
            raise AssertionError("short memory passes; it must not use up the reviews")

    monkeypatch.setattr(rt.backend, "backup_ops", lambda: Ops(), raising=False)
    w = Workload.model_validate(rt.store.get("workload", "kuma"))
    tools = LiveTools(rt, new_review("kuma", "patch", "2.0.1", "2.1", {"app": NEW}), w)
    with pytest.raises(NotNow, match="1 MB free"):
        await tools.try_copy([])


async def test_a_takeover_that_could_not_be_tried_is_reviewed_again(rt):
    reviews, rid = await _passed(rt)
    _job(rt, "failed", f"app-update-review:{rid}")
    created = datetime.fromisoformat(str(Job.model_validate(rt.store.get("job", "j1")).created_at))

    def lost(at):
        kept = {f"app {NEW}": {"reason": "b stayed away.", "at": at.isoformat()}}
        rt.store.put("app_update", "kuma", {"id": "kuma", "interrupted": kept})

    rt.store.put("job", "j1", {**rt.store.get("job", "j1"), "created_at": created.isoformat()})
    lost(created + timedelta(minutes=5))
    await reviews.follow()
    assert store.get(rt.store, rid) is None

    # An interruption from before this takeover is not why it failed.
    reviews, rid = await _passed(rt)
    lost(created - timedelta(hours=1))
    later = {**rt.store.get("job", "j1"), "created_at": datetime.now(UTC).isoformat()}
    rt.store.put("job", "j1", later)
    await reviews.follow()
    assert store.get(rt.store, rid).state == ReviewState.TAKEN_BACK


async def test_a_cancel_another_node_stored_is_not_overwritten(rt):
    tools = Waiting()
    reviews = reviews_of(rt, tools)
    rid = await reviews.begin(params(), "policy")
    await asyncio.sleep(0.05)
    r = store.get(rt.store, rid)
    r.state = ReviewState.CANCELLED
    await store.save(rt, r)  # served by another controller: this task runs on
    tools.go.set()
    await asyncio.wait_for(reviews.tasks[rid], 5)
    assert store.get(rt.store, rid).state == ReviewState.CANCELLED


async def test_a_review_waits_while_an_old_node_cannot_read_it(rt, monkeypatch):
    from opstend.workloads import reviews as reviews_mod

    tools = Waiting()
    reviews = reviews_of(rt, tools)
    rid = await reviews.begin(params(), "policy")
    await asyncio.sleep(0.05)
    monkeypatch.setattr(reviews_mod, "old_nodes", lambda _rt: ["node-2"])
    tools.go.set()
    await asyncio.wait_for(reviews.tasks[rid], 5)  # ends, no endless failure
    assert store.get(rt.store, rid).state == ReviewState.RUNNING
    await reviews.recover()
    assert not reviews.busy(rid)  # not started again until every node can read it


async def test_an_adapter_update_that_only_fixes_is_followed_by_its_true_category(rt):
    from opstend.core.policy import Autonomy, Category

    reviews = reviews_of(rt, Tools())
    rid = await reviews.begin(params(kind="adapter", adapter="1.1.0", category="patch"), "policy")
    await finished(reviews, rid)
    rt.governor.policy.autonomy[Category.PATCH] = Autonomy.OBSERVE
    rt.governor.policy.autonomy[Category.UPGRADE] = Autonomy.PROPOSE
    await reviews.follow()
    r = store.get(rt.store, rid)
    assert r.category == "patch"
    assert r.state == ReviewState.WAITS and [x.kind for x in r.reasons] == ["observe"]


async def test_an_adapter_update_that_changes_no_image_is_reviewed(rt):
    # Found live: version 1.1.0 of an adapter only changed ports and the way out.
    reviews = reviews_of(rt, Tools())
    p = params(kind="adapter", adapter="1.1.0", images={}, category="upgrade")
    rid = await reviews.begin(p, "policy")
    r = await finished(reviews, rid)
    assert r.state == ReviewState.PASSED and r.images == {}


async def _policy_job(rt, key, steps, category="upgrade"):
    from opstend.core.jobs import Job

    job = Job(title="t", category=category, target="workload/kuma", reason="r", steps=steps,
              idempotency_key=key, requested_by="system")  # fmt: skip
    made = await rt.engine.preview(job, auto_approve=True)
    assert made.state == "scheduled"  # a new job, as the policy makes it
    return made


def _upgrade_proposes(rt, level=None):
    from opstend.core.policy import Autonomy, Category

    for policy in (rt.governor.policy, rt.policy):
        policy.autonomy[Category.UPGRADE] = level or Autonomy.PROPOSE
        policy.autonomy[Category.PATCH] = level or Autonomy.PROPOSE


async def test_the_rules_look_keeps_a_reviewed_job_the_policy_approved(rt):
    # Found live: a review job of a newer version was asked again at once ("the
    # automation rules changed"), since its category only proposes.
    from opstend.core.jobs import JobState, Step
    from opstend.core.policy import Autonomy
    from opstend.workloads.reviews.model import review_id

    _upgrade_proposes(rt)
    rid = review_id("kuma", {"app": NEW}, "")
    reviewed = await _policy_job(
        rt, f"app-update-review-start:{rid}",
        [Step(action="app.update.review", params=params(review=rid))],
    )  # fmt: skip
    assert reviewed.state == JobState.SCHEDULED
    await rt._follow_policy()
    assert rt.engine.get(reviewed.id).state == JobState.SCHEDULED
    _upgrade_proposes(rt, Autonomy.OBSERVE)
    await rt._follow_policy()
    assert rt.engine.get(reviewed.id).state == JobState.AWAITING_APPROVAL


async def test_the_rules_look_keeps_a_takeover_only_of_a_stored_passed_review(rt):
    """Nothing runs by the rule for reviewed jobs without a stored, passed review of
    exactly the job's images."""
    from opstend.core.jobs import JobState, Step

    _, rid = await _passed(rt)
    _upgrade_proposes(rt)

    def update(images, review=rid):
        return [Step(action="workload.update",
                     params={"workload": "kuma", "images": images, "review": review})]  # fmt: skip

    key = f"app-update-review:{rid}"
    other = "ghcr.io/acme/kuma:2.1@sha256:" + "d" * 64
    cases = {
        "exact": (key, update({"app": NEW})),
        "other bytes": (key, update({"app": other})),
        "another review named": (key, update({"app": NEW}, review="kuma:" + "0" * 12)),
        "another action": (key, [Step(action="workload.remove", params={"workload": "kuma"})]),
        "no key": ("app-update:kuma:x", update({"app": NEW})),
        "a look-alike key": (f"app-update-reviewer:{rid}", update({"app": NEW})),
    }
    made = {}
    for name, (k, steps) in cases.items():
        made[name] = await _policy_job(rt, k, steps, category="patch")
        await rt._follow_policy()
        expected = JobState.SCHEDULED if name == "exact" else JobState.AWAITING_APPROVAL
        assert rt.engine.get(made[name].id).state == expected, name
        await rt.engine.withdraw(made[name].id, "next case")
    # The review is cancelled (or was never stored): its takeover asks a person.
    exact = await _policy_job(rt, key, update({"app": NEW}), category="patch")
    r = store.get(rt.store, rid)
    r.state = ReviewState.CANCELLED
    await store.save(rt, r)
    await rt._follow_policy()
    assert rt.engine.get(exact.id).state == JobState.AWAITING_APPROVAL


async def test_the_kill_switch_pauses_a_reviewed_job(rt):
    from opstend.core.jobs import JobState, Step
    from opstend.workloads.reviews.model import review_id

    _upgrade_proposes(rt)
    rid = review_id("kuma", {"app": NEW}, "")
    job = await _policy_job(
        rt, f"app-update-review-start:{rid}",
        [Step(action="app.update.review", params=params(review=rid))],
    )  # fmt: skip
    rt.policy.kill_switch = True
    await rt._follow_policy()
    after = rt.engine.get(job.id)
    assert after.state == JobState.SCHEDULED and "kill switch" in after.message


async def test_the_rules_look_asks_again_when_what_the_pass_rested_on_changed(rt):
    """A takeover the policy scheduled runs by itself only while the application still
    updates autonomously, the review's job is this one, the category is the review's,
    every switch the pass rested on is on, a copy is tried again, and every node can
    read reviews."""
    from opstend.core.jobs import JobState, Step
    from opstend.workloads import reviews as reviews_mod

    _, rid = await _passed(rt)
    _upgrade_proposes(rt)
    key = f"app-update-review:{rid}"
    review = store.get(rt.store, rid)
    category = review.category or ("patch" if review.kind == "patch" else "upgrade")

    def takeover(**more):
        return [Step(action="workload.update",
                     params={"workload": "kuma", "images": {"app": NEW}, "review": rid, **more})]  # fmt: skip

    async def asked(steps=None, cat=category):
        from opstend.core.jobs import Job

        job = Job(title="t", category=cat, target="workload/kuma", reason="r",
                  steps=steps or takeover(), idempotency_key=key, requested_by="system")  # fmt: skip
        made = await rt.engine.preview(job, auto_approve=True)
        assert made.state == JobState.SCHEDULED  # a new job each time, as the policy makes
        await rt._follow_policy()
        state = rt.engine.get(made.id).state
        await rt.engine.withdraw(made.id, "next case")
        return state == JobState.AWAITING_APPROVAL

    from opstend.core.policy import Autonomy, Category

    for policy in (rt.governor.policy, rt.policy):
        policy.autonomy[Category.PATCH] = Autonomy.PROPOSE
    assert not await asked()  # the exact takeover stays
    assert await asked(takeover(untried=True))  # a takeover always tries a copy again
    assert await asked(cat="upgrade" if category == "patch" else "patch")
    # The rule was switched away.
    doc = rt.store.get("workload", "kuma")
    rt.store.put("workload", "kuma", {**doc, "updates": "ask"})
    assert await asked()
    rt.store.put("workload", "kuma", doc)
    # The pass rested on wider rights, and that switch is off now.
    review.relied_on = ["wider_rights"]
    await store.save(rt, review)
    assert await asked()
    review.relied_on = []
    # The pass let a marked line of a fix through, and that switch is off now.
    review.despite_marks = True
    await store.save(rt, review)
    assert await asked()
    options = {**doc.get("update_options", {}), "marked_fixes": True}
    rt.store.put("workload", "kuma", {**doc, "update_options": options})
    assert not await asked()
    rt.store.put("workload", "kuma", doc)
    review.despite_marks = False
    # A person rejected the takeover the review followed: a new job is not it.
    review.job = "j-rejected"
    await store.save(rt, review)
    assert await asked()
    review.job = None
    await store.save(rt, review)
    # A node cannot read reviews yet.
    real = reviews_mod.old_nodes
    reviews_mod.old_nodes = lambda _rt: ["node-2"]
    try:
        assert await asked()
    finally:
        reviews_mod.old_nodes = real
    assert not await asked()


async def test_a_trial_of_an_adapter_the_catalog_moved_on_from_is_not_made(rt, monkeypatch):
    from opstend.workloads.models import Workload
    from opstend.workloads.reviews.model import new_review
    from opstend.workloads.reviews.steps import NotNow
    from opstend.workloads.reviews.tools import LiveTools

    class Found:
        version = "1.2.0"

    w = Workload.model_validate(rt.store.get("workload", "kuma"))
    r = new_review("kuma", "adapter", "1.0.0", "1.1.0", {}, "1.1.0")
    tools = LiveTools(rt, r, w)
    monkeypatch.setattr(tools, "_adapter", lambda: Found())

    class Ops:
        async def update_adapter(self, *_a, **_k):
            return {"outcome": Outcome(ok=True)}  # what 1.2.0 would do

    monkeypatch.setattr(rt.backend, "backup_ops", lambda: Ops(), raising=False)
    with pytest.raises(NotNow):
        await tools.try_copy([])


async def test_a_review_without_new_images_says_nothing_was_scanned(rt):
    reviews = reviews_of(rt, Tools())
    rid = await reviews.begin(params(kind="adapter", adapter="1.1.0", images={}), "policy")
    r = await finished(reviews, rid)
    texts = [f.text for f in r.at("security").findings]
    assert any("nothing new to scan" in t for t in texts)
    assert not any("No new security findings" in t for t in texts)


async def test_the_rules_look_does_not_vouch_for_a_takeover_built_again(rt):
    from opstend.core.jobs import JobState, Step

    _, rid = await _passed(rt)
    _upgrade_proposes(rt)
    steps = [Step(action="workload.update",
                  params={"workload": "kuma", "images": {"app": NEW}, "review": rid,
                          "source": {"repository": "https://example.org/x", "commit": "a" * 40}})]  # fmt: skip
    job = await _policy_job(rt, f"app-update-review:{rid}", steps, category="patch")
    await rt._follow_policy()
    assert rt.engine.get(job.id).state == JobState.AWAITING_APPROVAL


TRIED = {"app": "sha256:" + "d" * 64}
BASIS = "b" * 64
SOURCE = {"repository": "https://example.org/x", "commit": "a" * 40, "services": ["app"]}


@pytest.mark.parametrize(
    ("params_of_the_step", "approved"),
    [
        ({"tried": TRIED, "basis": BASIS, "source": SOURCE}, True),
        ({"source": SOURCE}, False),
        ({"tried": {"app": "sha256:" + "e" * 64}, "basis": BASIS, "source": SOURCE}, False),
        ({"tried": TRIED, "basis": "c" * 64, "source": SOURCE}, False),
        ({"tried": TRIED, "basis": BASIS,
          "source": {**SOURCE, "services": ["app", "other"]}}, False),
    ],
    ids=["as-tried", "built-again", "another-image", "another-basis", "one-service-untried"],
)  # fmt: skip
async def test_the_rule_vouches_only_for_exactly_the_tried_images(rt, params_of_the_step, approved):
    _, rid = await _passed(rt)
    doc = rt.store.get("update_review", rid)
    rt.store.put("update_review", rid, {**doc, "tried": TRIED, "basis": BASIS})
    job = SimpleNamespace(
        id="j", idempotency_key=f"app-update-review:{rid}", category="patch",
        target="workload/kuma",
        steps=[SimpleNamespace(action="workload.update", params={
            "workload": "kuma", "images": {"app": NEW}, "review": rid, **params_of_the_step,
        })],
    )  # fmt: skip
    assert store.vouches(rt.store, job) is approved


async def test_a_takeover_whose_tried_images_are_gone_waits_for_a_person(rt):
    reviews, rid = await _passed(rt)
    doc = rt.store.get("update_review", rid)
    rt.store.put("update_review", rid, {**doc, "tried": TRIED, "basis": BASIS})
    why = "The image the trial ran is not to be had any more."
    rt.store.put("job", "j1", {
        "id": "j1", "state": "failed", "idempotency_key": f"app-update-review:{rid}",
        "title": "t", "category": "upgrade", "target": "workload/kuma", "reason": "",
        "steps": [{"action": "workload.update", "state": "failed", "error": why,
                   "output": {"not_as_tried": True}}],
    })  # fmt: skip
    await reviews.follow()
    after = store.get(rt.store, rid)
    assert after.state == ReviewState.WAITS and not after.tried and not after.basis
    assert [(r.kind, r.text) for r in after.reasons] == [("rebuilt", why)]


class Copy(Waiting):
    """A copy that says when it was discarded, as the real trial does in its cleanup."""

    def __init__(self, **over):
        super().__init__(**over)
        self.discarded = 0
        self.cleanup_error: Exception | None = None

    async def try_copy(self, specs):
        try:
            return await super().try_copy(specs)
        finally:
            self.discarded += 1
            if self.cleanup_error is not None:
                raise self.cleanup_error


async def _under_way(rt, tools):
    """A review of this node, waiting in the trial of its copy; not picked up by the
    runtime's own loops."""
    reviews = reviews_of(rt, tools)
    rt.reviews.recover = lambda: asyncio.sleep(0)
    rid = await reviews.begin(params(), "policy")
    await asyncio.sleep(0.05)
    assert reviews.busy(rid)
    return reviews, rid


async def _ended(task):
    await asyncio.wait({task}, timeout=5)
    assert task.done()


def _depose(rt, monkeypatch):
    from opstend.cluster.consensus import Role

    monkeypatch.setattr(rt.raft, "role", Role.FOLLOWER)


async def test_a_node_that_lost_the_lead_stops_its_reviews_and_discards_their_copies(
    rt, monkeypatch
):
    tools = Copy()
    reviews, rid = await _under_way(rt, tools)
    before = rt.store.get("update_review", rid)
    task = reviews.tasks[rid]
    _depose(rt, monkeypatch)
    await reviews.stop_without_lead()
    await _ended(task)
    assert tools.discarded == 1
    # Nothing saved: the new leader goes on from what the review said.
    assert rt.store.get("update_review", rid) == before
    assert reviews.touching() == set()


@pytest.mark.parametrize("error", ["not now", "crash"])
async def test_a_stopped_review_saves_nothing_when_its_cleanup_fails(rt, monkeypatch, error):
    # Discarding the copy writes too, which fails without the lead. That error replaces
    # the cancellation; a review the new leader works on must not be dropped or failed.
    from opstend.workloads.reviews.steps import NotNow

    tools = Copy()
    tools.cleanup_error = NotNow("no majority") if error == "not now" else RuntimeError("no way")
    reviews, rid = await _under_way(rt, tools)
    before = rt.store.get("update_review", rid)
    task = reviews.tasks[rid]
    _depose(rt, monkeypatch)
    await reviews.stop_without_lead()
    await _ended(task)
    assert rt.store.get("update_review", rid) == before
    assert not any(
        e["action"] in ("update.review.not_now", "update.review.verdict")
        for e in rt.audit.entries(limit=50)
    )


async def test_a_step_that_ends_after_the_lead_is_lost_saves_nothing(rt, monkeypatch):
    # Before the stop is noticed: a write would be forwarded to the new leader and
    # overwrite what that one found.
    tools = Copy()
    reviews, rid = await _under_way(rt, tools)
    before = rt.store.get("update_review", rid)
    _depose(rt, monkeypatch)
    tools.go.set()
    await _ended(reviews.tasks[rid])
    assert rt.store.get("update_review", rid) == before


async def test_a_leader_that_hears_no_majority_stops_and_goes_on_when_it_does(rt, monkeypatch):
    # In a network split the old leader still believes in its role; the others may have
    # elected a new one.
    tools = Copy()
    reviews, rid = await _under_way(rt, tools)
    task = reviews.tasks[rid]
    with monkeypatch.context() as split:
        split.setattr(type(rt.raft), "has_quorum", property(lambda _self: False))
        await reviews.stop_without_lead()
        await _ended(task)
        await reviews.recover()
        assert not reviews.busy(rid)
    tools.go.set()
    await reviews.recover()
    assert (await finished(reviews, rid)).state == ReviewState.PASSED


async def test_a_review_of_an_earlier_term_starts_its_step_again(rt, monkeypatch):
    # The lead went away and came back between two looks: another leader may have worked
    # on the review meanwhile.
    tools = Copy()
    reviews, rid = await _under_way(rt, tools)
    task = reviews.tasks[rid]
    monkeypatch.setattr(rt.raft, "term", rt.raft.term + 1)
    await reviews.stop_without_lead()
    await _ended(task)
    tools.go.set()
    await reviews.recover()
    assert (await finished(reviews, rid)).state == ReviewState.PASSED


async def test_reviews_of_the_leader_run_on(rt):
    tools = Copy()
    reviews, rid = await _under_way(rt, tools)
    await reviews.stop_without_lead()
    await asyncio.sleep(0)
    assert reviews.busy(rid)
    tools.go.set()
    assert (await finished(reviews, rid)).state == ReviewState.PASSED


async def test_the_review_job_outlasts_a_short_split(rt, monkeypatch):
    # Same leader, same term: the job is not adopted by anybody, so it must see the
    # resumed review through instead of staying "running" for ever.
    monkeypatch.setattr(review_runner, "RESUME_LOOK", 0.01)
    tools = Copy()
    reviews, rid = await _under_way(rt, tools)
    job = asyncio.create_task(reviews.finish(rid))
    with monkeypatch.context() as split:
        split.setattr(type(rt.raft), "has_quorum", property(lambda _self: False))
        await reviews.stop_without_lead()
        await asyncio.sleep(0.05)
        assert not job.done()
    tools.go.set()
    await reviews.recover()
    await asyncio.wait_for(job, 5)
    assert store.get(rt.store, rid).state == ReviewState.PASSED


async def test_the_review_job_ends_when_its_stopped_review_is_cancelled(rt, monkeypatch):
    # Nobody starts a cancelled review again: its job must not wait for that.
    monkeypatch.setattr(review_runner, "RESUME_LOOK", 0.01)
    reviews, rid = await _under_way(rt, Copy())
    job = asyncio.create_task(reviews.finish(rid))
    with monkeypatch.context() as split:
        split.setattr(type(rt.raft), "has_quorum", property(lambda _self: False))
        await reviews.stop_without_lead()
        await _ended(reviews.tasks[rid])
    r = store.get(rt.store, rid)
    r.state = ReviewState.CANCELLED
    await store.save(rt, r)
    await asyncio.wait_for(job, 5)


async def test_the_review_job_ends_when_a_person_cancels_the_review(rt):
    # The job used to be cancelled with the review and stayed "running" for ever.
    reviews, rid = await _under_way(rt, Copy())
    job = asyncio.create_task(reviews.finish(rid))
    await asyncio.sleep(0)
    await review_runner.Planning(rt, reviews).cancel(store.get(rt.store, rid), "olga")
    await asyncio.wait_for(job, 5)
    assert store.get(rt.store, rid).state == ReviewState.CANCELLED


async def test_the_review_job_of_a_deposed_leader_ends(rt, monkeypatch):
    monkeypatch.setattr(review_runner, "RESUME_LOOK", 0.01)
    reviews, rid = await _under_way(rt, Copy())
    job = asyncio.create_task(reviews.finish(rid))
    await asyncio.sleep(0)
    _depose(rt, monkeypatch)
    await reviews.stop_without_lead()
    await asyncio.wait_for(job, 5)


async def test_the_runtime_looks_for_a_lost_lead_also_without_a_leader(rt, monkeypatch):
    tools = Copy()
    reviews, rid = await _under_way(rt, tools)
    rt.reviews.tasks, rt.reviews.terms = reviews.tasks, reviews.terms
    monkeypatch.setattr(rt.raft, "leader_id", None)
    _depose(rt, monkeypatch)
    await asyncio.wait({reviews.tasks[rid]}, timeout=5)
    assert reviews.tasks[rid].done()


async def test_without_memory_the_review_job_fails_before_the_model_and_is_held_back(
    rt, monkeypatch
):
    from opstend.core.jobs import JobState, Step
    from opstend.selfmanage.proposal import Proposal
    from opstend.selfmanage.retry import Retries
    from opstend.workloads.reviews.model import review_id
    from opstend.workloads.update_ops import NoMemoryVerdict

    short = "node-a has 100 MB of memory free."
    asked = []

    class Ops:
        async def memory_short(self, _current):
            return short

        async def update(self, *_a, **_k):
            raise NoMemoryVerdict(short)

        update_adapter = update

        async def interrupted(self, *_what):
            raise AssertionError("short memory passes; it is not counted against the version")

    class Silent:
        def __getattr__(self, name):
            asked.append(name)
            raise RuntimeError("the model must not be asked")

    monkeypatch.setattr(rt.backend, "backup_ops", lambda: Ops(), raising=False)
    reviews = review_runner.Reviews(rt, model_for=lambda: Silent())
    monkeypatch.setattr(rt, "reviews", reviews)
    monkeypatch.setattr(rt.backend, "reviews", reviews)
    _upgrade_proposes(rt)
    p = params(review=review_id("kuma", {"app": NEW}, ""))
    key = f"app-update-review-start:{p['review']}"
    steps = [Step(action="app.update.review", params=p)]
    for _ in range(2):
        job = await rt.engine.preview(
            Job(title="t", category="upgrade", target="workload/kuma", reason="r", steps=steps,
                idempotency_key=key, requested_by="system", urgent=True),
            auto_approve=True,
        )  # fmt: skip
        await rt.dispatch()
        for _ in range(200):
            job = rt.engine.get(job.id)
            if job.state not in (JobState.SCHEDULED, JobState.RUNNING, JobState.VERIFYING):
                break
            await asyncio.sleep(0.02)
        assert job.state == JobState.FAILED and short in job.steps[0].error
        assert store.get(rt.store, p["review"]) is None
    assert not asked
    proposal = Proposal(
        category=job.category, target="workload/kuma", title="t", reason="r", steps=steps, key=key
    )
    held = Retries(rt.engine).held(proposal, 60, datetime.now(UTC))
    assert held is not None and held[0] == "waiting"
