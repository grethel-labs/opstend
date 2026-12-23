"""A person chooses when waiting jobs start: now, in the next window, or at a time."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.core import starting
from opstend.core.jobs import Job, JobError, JobState, Step
from opstend.core.policy import Autonomy, Category
from opstend.core.windows import DAYS, Window
from opstend.runtime import Runtime
from test_access_matrix import accounts  # noqa: F401
from test_core import _engine
from test_users import ADMIN_PW, PW, add, signed_in

WINDOW = Window(days=["sun"], timezone="Europe/Berlin")


def test_tonight_is_the_next_open_of_the_window():
    now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)  # a Wednesday
    assert starting.resolve("window", None, WINDOW, now) == WINDOW.next_open(now)[0]
    # an open window: start now
    sunday = datetime(2026, 12, 20, 2, 30, tzinfo=UTC)
    assert starting.resolve("window", None, WINDOW, sunday) is None


def test_a_time_is_read_in_the_windows_zone_and_stored_in_utc():
    now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    got = starting.resolve("at", "2026-12-16T23:30", WINDOW, now)
    assert got == datetime(2026, 12, 16, 22, 30, tzinfo=UTC)  # Berlin is UTC+1 in winter
    assert starting.resolve("at", "2026-12-17T01:00+00:00", WINDOW, now) == datetime(
        2026, 12, 17, 1, 0, tzinfo=UTC
    )


def test_a_time_in_the_past_or_unreadable_is_refused():
    now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    with pytest.raises(starting.BadStart):
        starting.resolve("at", "2026-12-16T11:00+00:00", WINDOW, now)
    with pytest.raises(starting.BadStart):
        starting.resolve("at", "tomorrow", WINDOW, now)


async def _waiting(engine, *, auto=False):
    job = Job(title="t", category="power", target="g1", steps=[Step(action="a")])
    return await engine.preview(job, auto_approve=auto)


async def test_start_now_approves_and_is_due():
    engine, _ = _engine({})
    job = await _waiting(engine)
    done = await engine.start_at(job.id, "alice", None, job.fingerprint)
    assert done.state == JobState.SCHEDULED and done.approved_by == "alice"
    assert [j.id for j in engine.due()] == [job.id]
    entry = engine.audit.entries(job_id=job.id)[0]
    assert entry["actor"] == "alice" and entry["action"] == "job.start_at"
    assert entry["detail"]["start"] == "now" and entry["at"]


async def test_start_at_publishes_only_the_final_schedule(monkeypatch):
    engine, _ = _engine({})
    job = await _waiting(engine)
    later = datetime.now(UTC) + timedelta(days=1)
    published = []
    save = engine._save

    async def record(updated):
        await save(updated)
        published.append((updated.state, updated.not_before))

    monkeypatch.setattr(engine, "_save", record)
    await engine.start_at(job.id, "alice", later, job.fingerprint)
    assert published == [(JobState.SCHEDULED, later)]
    # A runner that selected this job before it was delayed must respect the new start.
    assert (await engine.run(job.id)).state == JobState.SCHEDULED
    assert (await engine.run(job.id, now=later)).state == JobState.SUCCEEDED


async def test_a_job_waiting_for_the_window_is_pulled_forward_and_stays():
    engine, _ = _engine({})
    job = await _waiting(engine, auto=True)
    later = datetime.now(UTC) + timedelta(days=3)
    await engine.retime(job.id, later)
    assert engine.due() == []
    await engine.start_at(job.id, "alice", None)
    assert [j.id for j in engine.due()] == [job.id]
    # what the rules do with policy jobs does not touch it
    await engine.reconsider(job.id, urgent=False, reason="x", not_before=later)
    assert engine.get(job.id).not_before is None
    # Moving does not approve (#442): the policy approved it, alice chose when.
    moved = engine.get(job.id)
    assert moved.approved_by == "policy" and moved.moved_by == "alice" and moved.moved_at
    assert not moved.by_policy  # its time is alice's now
    # and the rules no longer ask for it again either
    await engine.ask_again(job.id, "rules changed")
    assert engine.get(job.id).state == JobState.SCHEDULED


async def test_starting_a_waiting_job_approves_it_and_moves_nothing():
    engine, _ = _engine({})
    job = await _waiting(engine)
    done = await engine.start_at(job.id, "alice", None, job.fingerprint)
    assert done.approved_by == "alice" and done.moved_by is None and not done.by_policy


async def test_start_refuses_the_past_a_stale_preview_and_finished_jobs():
    engine, _ = _engine({})
    job = await _waiting(engine)
    with pytest.raises(JobError):
        await engine.start_at(job.id, "alice", datetime.now(UTC) - timedelta(minutes=5))
    with pytest.raises(JobError):
        await engine.start_at(job.id, "alice", None, "someoneelse")
    assert engine.get(job.id).state == JobState.AWAITING_APPROVAL
    await engine.start_at(job.id, "alice", None)
    await engine.run(job.id)
    with pytest.raises(JobError):
        await engine.start_at(job.id, "alice", None)


# -- API ---------------------------------------------------------------------


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def _prepare(client, *names):
    guests = client.get("/api/guests").json()
    jobs = []
    for name in names:
        g = next(g for g in guests if g["name"] == name)
        r = client.post(
            f"/api/guests/{g['id']}/jobs",
            json={"action": "power", "params": {"action": "shutdown"}},
        )
        jobs.append(r.json())
    return jobs


def test_waiting_lists_what_each_job_does_with_its_fingerprint(client):
    (job,) = _prepare(client, "photos")
    data = client.get("/api/jobs/waiting").json()
    row = next(r for r in data["jobs"] if r["id"] == job["id"])
    assert row["fingerprint"] == job["fingerprint"] and row["effects"] and row["can_start"]
    assert data["next_window"] and data["timezone"]


def test_one_job_at_a_chosen_time_stays_there_after_the_rules_look(client):
    (job,) = _prepare(client, "photos")
    at = (datetime.now(UTC) + timedelta(hours=2)).replace(microsecond=0)
    r = client.post(
        f"/api/jobs/{job['id']}/start",
        json={"when": "at", "at": at.isoformat(), "fingerprint": job["fingerprint"]},
    )
    assert r.status_code == 200 and r.json()["state"] == "scheduled"
    client.portal.call(client.rt._follow_policy)
    after = client.get(f"/api/jobs/{job['id']}").json()
    assert datetime.fromisoformat(after["job"]["not_before"]) == at
    assert after["job"]["state"] == "scheduled"
    start = next(e for e in after["events"] if e["action"] == "job.start_at")
    assert start["actor"] and start["at"]


def test_the_past_is_refused_over_the_api(client):
    (job,) = _prepare(client, "photos")
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    r = client.post(f"/api/jobs/{job['id']}/start", json={"when": "at", "at": past})
    assert r.status_code == 422
    assert client.get(f"/api/jobs/{job['id']}").json()["job"]["state"] == "awaiting_approval"


def test_start_all_skips_a_changed_job_and_reports_it(client):
    a, b = _prepare(client, "photos", "sensors")
    r = client.post(
        "/api/jobs/start",
        json={
            "when": "window",
            "jobs": [
                {"id": a["id"], "fingerprint": a["fingerprint"]},
                {"id": b["id"], "fingerprint": "stale"},
                {"id": "nosuchjob", "fingerprint": "x"},
            ],
        },
    ).json()
    assert r["started"] == [a["id"]]
    assert {s["id"] for s in r["skipped"]} == {b["id"], "nosuchjob"}
    assert client.get(f"/api/jobs/{b['id']}").json()["job"]["state"] == "awaiting_approval"


def test_start_all_says_why_and_keeps_an_inner_error_to_the_log(client, monkeypatch, caplog):
    a, b = _prepare(client, "photos", "sensors")
    at_start = client.rt.engine.start_at

    async def start_at(job_id, *args, **kw):
        if job_id == a["id"]:
            raise JobError("ssh root@192.0.2.7 cat /etc/opstend/key failed")
        return await at_start(job_id, *args, **kw)

    monkeypatch.setattr(client.rt.engine, "start_at", start_at)
    jobs = [{"id": a["id"], "fingerprint": a["fingerprint"]}, {"id": b["id"], "fingerprint": "x"}]
    r = client.post("/api/jobs/start", json={"when": "now", "jobs": jobs})
    said = {s["id"]: s["reason"] for s in r.json()["skipped"]}
    assert said[a["id"]] == "This job could not be started. OpsTend's log says why."
    assert "192.0.2.7" not in r.text and "192.0.2.7" in caplog.text
    assert said[b["id"]] == "approval refers to a different preview"


def test_start_all_leaves_jobs_that_were_not_confirmed_alone(client):
    a, b = _prepare(client, "photos", "sensors")
    later = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    r = client.post(
        "/api/jobs/start",
        json={
            "when": "at",
            "at": later,
            "jobs": [{"id": a["id"], "fingerprint": a["fingerprint"]}],
        },
    )
    assert r.json()["started"] == [a["id"]]
    assert client.get(f"/api/jobs/{b['id']}").json()["job"]["state"] == "awaiting_approval"


def test_a_job_that_is_already_finished_or_running_is_never_touched(client):
    (job,) = _prepare(client, "photos")
    client.post(f"/api/jobs/{job['id']}/reject", json={})
    r = client.post(
        "/api/jobs/start",
        json={"when": "now", "jobs": [{"id": job["id"], "fingerprint": job["fingerprint"]}]},
    ).json()
    assert r["started"] == [] and r["skipped"][0]["id"] == job["id"]
    assert client.get(f"/api/jobs/{job['id']}").json()["job"]["state"] == "rejected"


def test_each_job_keeps_its_own_approval_rights(accounts, monkeypatch):  # noqa: F811
    from opstend import actions

    app, _ = accounts
    add(signed_in(app, "boss", ADMIN_PW), "ops", "operator")
    person = signed_in(app, "ops", PW, "10.1.0.4")
    guests = {g["name"]: g for g in signed_in(app, "boss", ADMIN_PW).get("/api/guests").json()}
    jobs = []
    for name in ("photos", "sensors"):
        r = person.post(
            f"/api/guests/{guests[name]['id']}/jobs",
            json={"action": "power", "params": {"action": "shutdown"}},
        )
        jobs.append(r.json())
    only_admin = jobs[0]["id"]
    real = actions.admin_only
    monkeypatch.setattr(
        actions,
        "admin_only",
        lambda steps: any("photos" in st.effect for st in steps) or real(steps),
    )
    rows = {r["id"]: r for r in person.get("/api/jobs/waiting").json()["jobs"]}
    assert rows[only_admin]["can_start"] is False and rows[only_admin]["why_not"]
    assert rows[jobs[1]["id"]]["can_start"] is True
    r = person.post(
        "/api/jobs/start",
        json={
            "when": "now",
            "jobs": [{"id": j["id"], "fingerprint": j["fingerprint"]} for j in jobs],
        },
    ).json()
    assert r["started"] == [jobs[1]["id"]]
    assert r["skipped"][0]["id"] == only_admin and r["skipped"][0]["reason"]
    assert person.post(f"/api/jobs/{only_admin}/start", json={"when": "now"}).status_code == 403


def _policy_may_do_it_alone(rt):
    """What makes a policy approval stand: without it the dispatch loop takes it back
    (a person is asked again), whenever it happens to look. The window is closed, so
    that the loop holds the job for it instead of running it."""
    rt.policy.autonomy[Category.POWER] = Autonomy.AUTO
    rt.policy.window = Window(days=[DAYS[(datetime.now(UTC).weekday() + 3) % 7]], timezone="UTC")


def test_moving_a_job_the_policy_approved_keeps_who_approved_it(client):
    """#442: `POST /api/jobs/{id}/start` on a job the policy approved only moves it."""
    rt = client.rt
    _policy_may_do_it_alone(rt)
    (prepared,) = _prepare(client, "photos")
    job = client.portal.call(rt.engine.approve, prepared["id"], "policy", prepared["fingerprint"])
    later = datetime.now(UTC) + timedelta(days=2)
    client.portal.call(rt.engine.retime, job.id, later)
    client.portal.call(rt._follow_policy)  # what the dispatch loop does every second
    r = client.post(
        f"/api/jobs/{job.id}/start", json={"when": "now", "fingerprint": job.fingerprint}
    )
    assert r.status_code == 200, r.text
    after = client.get(f"/api/jobs/{job.id}").json()
    assert after["job"]["approved_by"] == "policy"
    assert after["job"]["moved_by"] and after["job"]["moved_at"]
    assert any(e["action"] == "job.start_at" for e in after["events"])
    approvals = [e["actor"] for e in after["events"] if e["action"] == "job.approve"]
    assert approvals == ["policy"]  # moving approved nothing


def test_the_kill_switch_holds_a_policy_job_a_person_only_moved(client):
    """Moving chooses the time, not the content: under the kill switch a job the policy
    approved waits, also when a person moved it. A person who approves it expressly
    becomes its approver, and then it runs."""
    rt = client.rt
    _policy_may_do_it_alone(rt)
    (prepared,) = _prepare(client, "photos")
    job = client.portal.call(rt.engine.approve, prepared["id"], "policy", prepared["fingerprint"])
    client.portal.call(rt.engine.retime, job.id, datetime.now(UTC) + timedelta(days=2))
    client.portal.call(rt._follow_policy)  # what the dispatch loop does every second
    rt.policy.kill_switch = True
    moved = client.post(f"/api/jobs/{job.id}/start",
                        json={"when": "now", "fingerprint": job.fingerprint})  # fmt: skip
    assert moved.status_code == 200, moved.text
    client.portal.call(rt.dispatch)
    held = rt.engine.get(job.id)
    assert held.state == JobState.SCHEDULED and held.approved_by == "policy"
    ok = client.post(f"/api/jobs/{job.id}/approve", json={"fingerprint": job.fingerprint})
    assert ok.status_code == 200, ok.text
    assert rt.engine.get(job.id).approved_by not in (None, "policy")
    client.portal.call(rt.dispatch)
    assert rt.engine.get(job.id).state != JobState.SCHEDULED  # it runs
