"""The endpoints of update reviews (docs/design-autonomous-updates.md, "Endpoints")."""

import time

import pytest
from fastapi.testclient import TestClient

from opstend import i18n
from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import reviews
from opstend.workloads.models import Workload
from opstend.workloads.reviews import store
from opstend.workloads.reviews.model import Reason, ReviewState
from settings_jobs import settled
from test_update_rule import ai_of
from test_users import ADMIN_PW, PW, add, signed_in

APP = "mqtt-broker"


def token_of(client, role):
    made = client.post("/api/tokens", json={"name": "script", "role": role, "days": 1})
    assert made.status_code == 201, made.text
    return TestClient(client.app, headers={"authorization": f"Bearer {made.json()['token']}"})


@pytest.fixture
def demo():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        doc = rt.store.get("workload", APP)
        rt.store.put("workload", APP, {**doc, "updates": "autonomous"})
        yield rt, client


def wait_for(check, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := check():
            return found
        time.sleep(0.05)
    raise AssertionError("not reached")


def started(rt, client):
    r = client.post(f"/api/workloads/{APP}/reviews")
    assert r.status_code == 200, r.text
    return wait_for(lambda: (x := store.open_review(rt.store, APP)) and x.state == "passed" and x)


def test_start_list_and_read_a_review(demo):
    rt, client = demo
    review = started(rt, client)
    listed = client.get(f"/api/workloads/{APP}/reviews").json()
    assert [x["id"] for x in listed] == [review.id]
    assert "probes" not in listed[0]
    whole = client.get(f"/api/workloads/{APP}/reviews/{review.id}").json()
    assert whole["state"] == "passed" and "probes" in whole and len(whole["steps"]) == 6
    assert client.get(f"/api/workloads/{APP}/reviews/{APP}:nope").status_code == 404
    assert client.get(f"/api/workloads/kuma/reviews/{review.id}").status_code == 404


def test_a_review_can_be_started_under_ask_but_not_twice(demo):
    rt, client = demo
    doc = rt.store.get("workload", APP)
    rt.store.put("workload", APP, {**doc, "updates": "ask"})
    r = client.post(f"/api/workloads/{APP}/reviews")
    assert r.status_code == 200, r.text
    wait_for(lambda: store.open_review(rt.store, APP))
    assert client.post(f"/api/workloads/{APP}/reviews").status_code == 409


def test_nothing_offered_is_404(demo):
    _, client = demo
    assert client.post("/api/workloads/openbao/reviews").status_code == 404


def _takeover(rt, client, review):
    job = client.portal.call(rt.reviews.takeover, store.get(rt.store, review.id), "policy")
    client.portal.call(rt.reviews.follow)
    return job


def test_hold_and_resume(demo):
    rt, client = demo
    review = started(rt, client)
    job = _takeover(rt, client, review)
    base = f"/api/workloads/{APP}/reviews/{review.id}"
    r = client.post(f"{base}/plan", json={"action": "hold"})
    assert r.status_code == 200, r.text
    held = store.get(rt.store, review.id)
    assert held.state == "waits" and [x.kind for x in held.reasons] == ["held"]
    assert rt.store.get("job", job.id)["state"] == "cancelled"
    assert client.post(f"{base}/plan", json={"action": "hold"}).status_code == 409
    r = client.post(f"{base}/plan", json={"action": "move", "at": "2099-01-01T03:00:00+00:00"})
    assert r.status_code == 200, r.text
    resumed = store.get(rt.store, review.id)
    assert resumed.state == "passed" and not resumed.reasons
    assert resumed.scheduled_for.startswith("2099-01-01T03:00")


def test_plan_refuses_a_time_in_the_past_and_a_review_that_waits_for_rules(demo):
    rt, client = demo
    review = started(rt, client)
    _takeover(rt, client, review)
    base = f"/api/workloads/{APP}/reviews/{review.id}"
    past = client.post(f"{base}/plan", json={"action": "move", "at": "2000-01-01T00:00:00+00:00"})
    assert past.status_code == 422
    r = store.get(rt.store, review.id)
    r.state, r.reasons = ReviewState.WAITS, [Reason(kind="wider_rights", text="x")]
    client.portal.call(store.save, rt, r)
    assert client.post(f"{base}/plan", json={"action": "now"}).status_code == 409


def test_approve_schedules_a_waiting_review(demo):
    rt, client = demo
    review = started(rt, client)
    r = store.get(rt.store, review.id)
    r.state, r.reasons = ReviewState.WAITS, [Reason(kind="wider_rights", text="x")]
    client.portal.call(store.save, rt, r)
    base = f"/api/workloads/{APP}/reviews/{review.id}"
    ok = client.post(f"{base}/approve")
    assert ok.status_code == 200, ok.text
    after = store.get(rt.store, review.id)
    assert after.state == "passed" and after.job
    assert client.post(f"{base}/approve").status_code == 409


def test_cancel(demo):
    rt, client = demo
    review = started(rt, client)
    base = f"/api/workloads/{APP}/reviews/{review.id}"
    assert client.post(f"{base}/cancel").status_code == 200
    assert store.get(rt.store, review.id).state == "cancelled"
    r = store.get(rt.store, review.id)
    r.state = ReviewState.TAKEN_OVER
    client.portal.call(store.save, rt, r)
    assert client.post(f"{base}/cancel").status_code == 409


@pytest.fixture
def people(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    app = build_app(rt)
    with TestClient(app):
        admin = {"id": "boss", "name": "Boss", "role": "admin"}
        rt.store.put("user", "boss", {**admin, "password": hash_password(ADMIN_PW)})
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        monkeypatch.setattr(reviews, "old_nodes", lambda rt: [])
        boss = signed_in(app, "boss", ADMIN_PW)
        add(boss, "olga", "operator")
        yield rt, boss, signed_in(app, "olga", PW, "10.1.0.4")
        rt.demo = True


def test_only_an_administrator_approves(people):
    rt, _, operator = people
    rt.store.put(
        "update_review", f"{APP}:0123456789ab",
        {"id": f"{APP}:0123456789ab", "workload": APP, "kind": "minor", "state": "waits",
         "created_at": "2026-12-19T10:00:00+00:00"},
    )  # fmt: skip
    r = operator.post(f"/api/workloads/{APP}/reviews/{APP}:0123456789ab/approve")
    assert r.status_code == 403


def test_a_job_from_outside_is_never_approved_as_reviewed(demo):
    _rt, client = demo
    refused = client.post(
        "/api/jobs",
        json={"title": "x", "target": f"workload/{APP}",
              "steps": [{"action": "app.update.review", "params": {"workload": APP}}]},
    )  # fmt: skip
    assert refused.status_code == 422
    made = client.post(
        "/api/jobs",
        json={"title": "x", "target": f"workload/{APP}", "steps": [
            {"action": "workload.update",
             "params": {"workload": APP, "images": {"mosquitto": "x@sha256:" + "1" * 64},
                        "review": f"{APP}:0123456789ab", "reviewed": True}}]},
    )  # fmt: skip
    # Updates are prepared only on their own pages; a field from outside never approves.
    assert made.status_code == 422


def test_a_review_an_ai_asks_for_waits_for_a_person(demo):
    from opstend.workloads.models import Workload
    from opstend.workloads.reviews.runner import Planning

    rt, client = demo
    w = Workload.model_validate(rt.store.get("workload", APP))
    job = client.portal.call(lambda: Planning(rt, rt.reviews).start(w, "ai:x", approve=False))
    assert job.state == "awaiting_approval"
    assert store.open_review(rt.store, APP) is None


def test_an_approval_that_cannot_be_made_leaves_the_review_waiting(demo, monkeypatch):
    from opstend.workloads.reviews import runner

    rt, client = demo
    review = started(rt, client)
    r = store.get(rt.store, review.id)
    r.state, r.reasons = ReviewState.WAITS, [Reason(kind="wider_rights", text="x")]
    client.portal.call(store.save, rt, r)

    async def moved(*_a, **_k):
        raise runner.Refused("The offer changed since the review.")

    monkeypatch.setattr(runner.Planning, "takeover", moved)
    assert client.post(f"/api/workloads/{APP}/reviews/{review.id}/approve").status_code == 409
    after = store.get(rt.store, review.id)
    assert after.state == "waits" and [x.kind for x in after.reasons] == ["wider_rights"]


def test_a_job_that_cannot_be_planned_is_a_conflict_not_an_error(demo, monkeypatch):
    from opstend.core.jobs import JobError

    rt, client = demo
    review = started(rt, client)
    _takeover(rt, client, review)

    async def running(*_a, **_k):
        raise JobError("job is running, not awaiting approval")

    monkeypatch.setattr(rt.engine, "start_at", running)
    r = client.post(f"/api/workloads/{APP}/reviews/{review.id}/plan", json={"action": "now"})
    assert r.status_code == 409


def _cancelled(rt, client):
    """A passed review with its takeover scheduled, then cancelled by a person."""
    review = started(rt, client)
    job = _takeover(rt, client, review)
    assert client.post(f"/api/workloads/{APP}/reviews/{review.id}/cancel").status_code == 200
    return review, job


def _offered(client):
    return client.get(f"/api/workloads/{APP}/updates").json()["cancelled"]


def test_a_cancelled_review_is_named_and_started_again_from_the_page(demo):
    rt, client = demo
    review, _ = _cancelled(rt, client)
    assert _offered(client) == [{"review": review.id, "version": review.to_version}]
    r = client.post(f"/api/workloads/{APP}/reviews", params={"review": review.id})
    assert r.status_code == 200, r.text
    again = wait_for(lambda: (x := store.open_review(rt.store, APP)) and x.state == "passed" and x)
    assert again.id == review.id
    assert _offered(client) == []


def test_the_takeover_cancelled_before_does_not_count_for_the_review_made_again(demo):
    rt, client = demo
    review, old = _cancelled(rt, client)
    client.post(f"/api/workloads/{APP}/reviews", params={"review": review.id})
    wait_for(lambda: (x := store.open_review(rt.store, APP)) and x.state == "passed")
    client.portal.call(rt.reviews.follow)
    after = store.get(rt.store, review.id)
    assert after.state == "passed", after.reasons
    new = _takeover(rt, client, after)
    assert new.id != old.id and store.get(rt.store, review.id).job == new.id


def test_only_an_offered_version_is_started_again(demo):
    rt, client = demo
    review, _ = _cancelled(rt, client)
    r = client.post(f"/api/workloads/{APP}/reviews", params={"review": f"{APP}:0123456789ab"})
    assert r.status_code == 404
    assert store.get(rt.store, review.id).state == "cancelled"


def test_nothing_is_named_while_no_review_is_cancelled(demo):
    rt, client = demo
    assert _offered(client) == []
    started(rt, client)
    assert _offered(client) == []


def _waiting(rt, client, *reasons):
    review = started(rt, client)
    r = store.get(rt.store, review.id)
    r.state, r.reasons = ReviewState.WAITS, list(reasons)
    client.portal.call(store.save, rt, r)
    return r


def _switch(client, headers=None, **options):
    body = {"updates": "autonomous", "options": options}
    r = client.put(f"/api/workloads/{APP}/update-policy", json=body, headers=headers or {})
    assert settled(client, r).status_code == 200, r.text
    return client.get(f"/api/workloads/{APP}/updates").json()


LIFTS = [
    ("marked_fixes", Reason(kind="manual_step", text="by hand", marked=True)),
    ("majors", Reason(kind="major", text="major")),
    ("wider_rights", Reason(kind="wider_rights", text="wider")),
]


@pytest.mark.parametrize(("switch", "reason"), LIFTS)
def test_a_person_switching_on_the_only_reason_decides_it_again(demo, switch, reason):
    rt, client = demo
    review = _waiting(rt, client, reason)
    shown = _switch(client, **{switch: True})
    after = store.get(rt.store, review.id)
    assert after.state == "passed" and not after.reasons
    assert "switched on" in after.note and shown["review_note"] == after.note
    # Decided by what the trial found: no second one.
    assert [s.ended_at for s in after.steps] == [s.ended_at for s in review.steps]
    assert not rt.reviews.busy(review.id)
    assert after.despite_marks == (switch == "marked_fixes")
    said = [e for e in rt.audit.entries(200) if e["action"] == "update.review.decided_again"]
    assert said and said[0]["detail"]["text"] == after.note


@pytest.mark.parametrize(("switch", "reason"), LIFTS)
def test_with_a_second_reason_it_waits_for_that_one(demo, switch, reason):
    rt, client = demo
    other = Reason(kind="finding", text="a new finding")
    review = _waiting(rt, client, reason, other)
    shown = _switch(client, **{switch: True})
    after = store.get(rt.store, review.id)
    assert after.state == "waits" and after.reasons == [other]
    assert "still waits" in after.note and shown["review_note"] == after.note


@pytest.mark.parametrize("who", ["token", "zorec"])
@pytest.mark.parametrize(("switch", "reason"), LIFTS)
def test_a_program_switching_a_rule_on_decides_nothing(demo, who, switch, reason):
    rt, client = demo
    review = _waiting(rt, client, reason)
    robot = ai_of(client.app) if who == "zorec" else token_of(client, "admin")
    body = {"updates": "autonomous", "options": {switch: True}}
    r = robot.put(f"/api/workloads/{APP}/update-policy", json=body)
    # Marked fixes are a person's to switch on; Zorec never widens what runs by itself.
    refused = switch == "marked_fixes" or (who == "zorec" and switch == "wider_rights")
    assert r.status_code == (403 if refused else 202), r.text
    settled(client, r)
    now = Workload.model_validate(rt.store.get("workload", APP)).update_options
    assert getattr(now, switch) is not refused
    after = store.get(rt.store, review.id)
    assert after.state == "waits" and after.reasons == [reason] and not after.note


def test_a_lifted_reason_still_needs_its_switch_for_the_takeover(demo):
    rt, client = demo
    major, wider = LIFTS[1][1], LIFTS[2][1]
    review = _waiting(rt, client, major, wider)
    assert review.relied_on == []  # as if the security step had not noted it
    _switch(client, majors=True)
    assert store.get(rt.store, review.id).state == "waits"
    _switch(client, majors=False)
    _switch(client, wider_rights=True)
    after = store.get(rt.store, review.id)
    assert after.state == "passed" and sorted(after.relied_on) == ["majors", "wider_rights"]
    job = _takeover(rt, client, after)
    assert not store.vouches(rt.store, job)  # major versions are switched off again
    _switch(client, wider_rights=True, majors=True)
    assert store.vouches(rt.store, job)


def test_a_step_the_model_named_still_waits_and_switching_off_takes_nothing_back(demo):
    rt, client = demo
    named = Reason(kind="manual_step", text="named by the model")
    review = _waiting(rt, client, named)
    _switch(client, marked_fixes=True)
    assert store.get(rt.store, review.id).state == "waits"
    _switch(client, marked_fixes=False)
    assert store.get(rt.store, review.id).reasons == [named]


def test_the_sentence_is_said_in_the_readers_language(demo):
    rt, client = demo
    review = _waiting(rt, client, LIFTS[1][1])
    _switch(client, majors=True)
    doc = rt.store.get("update_review", review.id)
    kept, review_note = doc["i18n"]["note"], doc["note"]
    german = i18n.render(kept, "de")
    assert i18n.translate("Also new major versions", "de") in german
    assert german != review_note


# --- #718: asking for a review now while the policy's job waits for the window -----------


def waiting_job(rt, client, **changed):
    """The review job as the policy leaves it: approved, waiting for the window."""
    from opstend.workloads.reviews.runner import Planning

    w = Workload.model_validate(rt.store.get("workload", APP))
    job = client.portal.call(lambda: Planning(rt, rt.reviews).start(w, "policy", approve=False))
    doc = rt.store.get("job", job.id)
    doc.update(
        state="scheduled",
        approved_by="policy",
        not_before="2099-01-04T02:00:00+00:00",
        **changed,
    )
    rt.store.put("job", job.id, doc)
    return job.id


def test_asking_for_a_review_now_starts_the_job_the_policy_put_in_the_window(demo):
    rt, client = demo
    job = waiting_job(rt, client)
    r = client.post(f"/api/workloads/{APP}/reviews")
    assert r.status_code == 200, r.text
    assert r.json() == {"job": job, "waits_until": None}
    wait_for(lambda: store.open_review(rt.store, APP))
    stored = rt.store.get("job", job)
    assert stored["approved_by"] == "policy" and stored["moved_by"] == "demo"
    assert ("demo", "job.start_at") in {
        (e["actor"], e["action"]) for e in rt.audit.entries(job_id=job)
    }


def test_a_review_a_person_put_later_is_not_pulled_forward_and_the_answer_says_when(demo):
    rt, client = demo
    job = waiting_job(rt, client, moved_by="somebody")
    r = client.post(f"/api/workloads/{APP}/reviews")
    assert r.status_code == 200, r.text
    assert r.json()["job"] == job
    assert r.json()["waits_until"].startswith("2099-01-04T02:00")
    assert rt.store.get("job", job)["not_before"].startswith("2099-01-04")


def test_an_ai_does_not_pull_a_waiting_review_forward(demo):
    from opstend.workloads.reviews.runner import Planning

    rt, client = demo
    job = waiting_job(rt, client)
    w = Workload.model_validate(rt.store.get("workload", APP))
    made = client.portal.call(lambda: Planning(rt, rt.reviews).start(w, "ai:x", approve=False))
    assert made.id == job and made.not_before is not None
    assert rt.store.get("job", job)["moved_by"] is None
