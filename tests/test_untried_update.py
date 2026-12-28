"""The owner's decision on #272. An application whose downloads cannot be copied a second
time cannot be tried on a copy before an update. A person may update it without the
trial, approving that explicitly; the policy, an AI, an API token or a link in a message
never can. A restore test that restored the data but could not start the application
shows as an insight under Operations until a later test starts it again.
"""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.builder import trial as trials
from opstend.config import Config
from opstend.core.audit import AuditLog
from opstend.core.jobs import (
    PERSON,
    ActionRegistry,
    Engine,
    FunctionAction,
    Job,
    JobError,
    JobState,
    Step,
    Untouched,
)
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.selfmanage import backups as plans
from opstend.workloads import backups
from opstend.workloads.backups import Backup, RestoreTest
from test_app_updates import NEW
from test_backups import app
from test_rehearsal import allowlisted, updating
from test_restore_assets import GB, Measured

# --- only a person approves ----------------------------------------------------------------


def engine_with(ran):
    async def go(params, ctx):
        ran.append(params)
        return {}

    async def readback(params, ctx, result):
        return True

    registry = ActionRegistry()
    registry.register(FunctionAction("t.go", "x", describe=lambda p: "x", execute=go,
                                     check=readback))  # fmt: skip
    return Engine(Store(), AuditLog(), registry)


def personal(**params):
    return Job(title="t", category="deploy", target="workload/notes",
               steps=[Step(action="t.go", params={PERSON: True, **params})])  # fmt: skip


async def test_a_step_for_a_person_is_never_approved_by_the_policy():
    ran: list = []
    engine = engine_with(ran)
    job = await engine.preview(personal(), auto_approve=True)
    assert job.state == JobState.AWAITING_APPROVAL and job.approved_by is None
    with pytest.raises(JobError, match="person"):
        await engine.approve(job.id, "ops-bot", job.fingerprint)
    assert engine.get(job.id).state == JobState.AWAITING_APPROVAL
    job = await engine.approve(job.id, "anna", job.fingerprint, in_person=True)
    assert job.approved_by == "anna"
    job = await engine.run(job.id)
    assert job.state == JobState.SUCCEEDED and len(ran) == 1


async def test_a_step_for_a_person_does_not_run_on_an_approval_by_the_policy():
    ran: list = []
    engine = engine_with(ran)
    job = await engine.preview(personal())
    job.state, job.approved_by = JobState.SCHEDULED, "policy"  # as if forged in the store
    await engine._save(job)
    job = await engine.run(job.id)
    assert job.state != JobState.SUCCEEDED and ran == []
    assert "person" in (job.steps[0].error or "")


# --- the update itself ---------------------------------------------------------------------


async def test_without_room_for_a_trial_the_update_says_so_and_changes_nothing(monkeypatch):
    log: list[str] = []
    runner = Measured(log, "a", cache_bytes=36 * GB, free=20 * GB)
    _log, _copied, _said, store, ops = updating(monkeypatch, allowlisted(), runner=runner)
    with pytest.raises(
        RuntimeError, match=r"^No trial on a copy was possible.*A copy needs 36\.0 GB"
    ):
        await ops.update("notes", {"web": NEW})
    assert store.get("workload", "notes")["services"][1]["image"] != NEW
    failure = store.get("app_update", "notes")["failed"][f"web {NEW}"]
    assert failure["no_trial"] is True, "the app offers an update without the trial"


async def test_a_person_may_update_without_the_trial_and_the_way_back_stays(monkeypatch):
    log: list[str] = []
    runner = Measured(log, "a", cache_bytes=36 * GB, free=20 * GB)
    _log, copied, _said, store, ops = updating(monkeypatch, allowlisted(), runner=runner)
    result = await ops.update("notes", {"web": NEW}, untried=True)
    assert store.get("workload", "notes")["services"][1]["image"] == NEW
    # The downloads were never copied and no copy of the application was started.
    assert not [c for c in copied if c[0] == "opstend-notes-cache"]
    assert not any("podman start vfy-" in x for x in log)
    # The backup right before the switch is kept: the way back.
    kept = [b for b in store.list("backup") if b["workload_id"] == "notes"]
    assert [b["id"] for b in kept] == [result["backup"]]
    assert result["tried"] is False
    assert result["not_staged"][0]["volume"] == "cache"
    assert "not tried on a copy" in result["note"] and "A copy needs 36.0 GB" in result["note"]
    assert (
        "failed" not in (store.get("app_update", "notes") or {})
        or not store.get("app_update", "notes")["failed"]
    )


async def test_with_room_the_trial_runs_even_when_a_person_allowed_to_skip_it(monkeypatch):
    log: list[str] = []
    runner = Measured(log, "a", cache_bytes=1 * GB, free=20 * GB)
    _log, copied, _said, _store, ops = updating(monkeypatch, allowlisted(), runner=runner)
    result = await ops.update("notes", {"web": NEW}, untried=True)
    assert [c for c in copied if c[0] == "opstend-notes-cache"]
    assert any("podman start vfy-" in x for x in log)
    assert result["tried"] is True and "note" not in result


# --- through the API ------------------------------------------------------------------------


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def untried_job(client):
    offered = client.get("/api/workloads/kuma/updates").json()["items"][0]
    made = client.post(
        "/api/workloads/kuma/actions",
        json={"action": "update", "images": {offered["service"]: offered["candidate"]},
              "allow_without_trial": True},
    )  # fmt: skip
    assert made.status_code == 200, made.text
    return made.json()


def test_an_update_without_a_trial_says_so_and_waits_for_a_person(client):
    job = untried_job(client)
    step = job["steps"][0]
    assert step["action"] == "workload.update" and step["params"]["untried"] is True
    assert step["params"][PERSON] is True
    assert "without trying it on a copy" in step["effect"]
    assert job["state"] == "awaiting_approval"


def test_an_api_token_cannot_approve_an_update_without_a_trial(client):
    job = untried_job(client)
    made = client.post("/api/tokens", json={"name": "script", "role": "admin", "kind": "api",
                                            "days": 1})  # fmt: skip
    assert made.status_code == 201, made.text
    bare = TestClient(client.app)
    refused = bare.post(
        f"/api/jobs/{job['id']}/approve",
        json={"fingerprint": job["fingerprint"]},
        headers={"authorization": f"Bearer {made.json()['token']}"},
    )
    assert refused.status_code == 403, refused.text
    assert client.get(f"/api/jobs/{job['id']}").json()["job"]["state"] == "awaiting_approval"
    approved = client.post(
        f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]}
    )
    assert approved.status_code == 200, approved.text


# --- the insight under Operations -------------------------------------------------------------


def with_test(at, ok=True, not_staged=()):
    w = app()
    return Backup(
        id=f"b{at:011d}", workload_id="notes", name="Notes", host_id="linux:a",
        stored_on="linux:b", node_id="node-b", state="complete",
        created_at=datetime(2026, 12, 1, tzinfo=UTC) + timedelta(days=at),
        workload=w.model_dump(mode="json"),
        restore_test=RestoreTest(
            ok=ok, not_staged=list(not_staged), detail="The data came back complete: db.",
            at=datetime(2026, 12, 1, tzinfo=UTC) + timedelta(days=at, hours=1),
        ),
    )  # fmt: skip


def test_a_restore_test_that_did_not_start_the_application_is_an_insight_until_one_does():
    workloads = [app().model_dump(mode="json")]
    partial = with_test(1, not_staged=["cache"])
    (found,) = plans.insights(workloads, [partial.model_dump(mode="json")])
    assert found["target"] == "workload/notes" and found["severity"] == "low"
    assert found["title"] == "Restore test of Notes: data restored, not started"
    assert found["detail"] == "The data came back complete: db."
    # A later test that started the application clears it; a failed one is an incident.
    for later in (with_test(2), with_test(2, ok=False)):
        records = [partial.model_dump(mode="json"), later.model_dump(mode="json")]
        assert plans.insights(workloads, records) == []


async def test_a_runtime_without_a_sandbox_is_updated_only_on_a_persons_word(monkeypatch):
    """Proxmox containers cannot be tried on a copy: an update by itself stays where it is,
    a person may approve it, and the backup before the switch is still the way back."""
    monkeypatch.setattr(backups, "no_sandbox", lambda _w: "No copy can be tried here.")
    log, _copied, _said, store, ops = updating(monkeypatch, allowlisted())
    before = store.get("workload", "notes")["services"][1]["image"]
    with pytest.raises(Exception, match="No copy can be tried here"):
        await ops.update("notes", {"web": NEW})
    assert store.get("workload", "notes")["services"][1]["image"] == before
    assert not any("vfy-" in x for x in log) and not any("podman stop" in x for x in log)
    result = await ops.update("notes", {"web": NEW}, untried=True)
    assert store.get("workload", "notes")["services"][1]["image"] == NEW
    assert result["tried"] is False and result["backup"]
    assert not any("vfy-" in x for x in log)


def no_copy_to_try(monkeypatch, **machine):
    """An application of a runtime without a sandbox; also returns the backups made."""
    monkeypatch.setattr(backups, "no_sandbox", lambda _w: "No copy can be tried here.")
    log, _copied, _said, store, ops = updating(monkeypatch, allowlisted(), **machine)
    made: list[bool] = []
    real = ops.backup

    async def backup(workload_id, kind, **how):
        made.append(how.get("leave_stopped", False))
        return await real(workload_id, kind, **how)

    ops.backup = backup
    return log, store, ops, made


async def test_a_review_stops_nothing_where_no_copy_can_be_tried(monkeypatch):
    log, _store, ops, made = no_copy_to_try(monkeypatch)
    result = await ops.update("notes", {"web": NEW}, only_try=True)
    assert result["no_trial"] == "No copy can be tried here."
    assert not made and not any("podman stop" in x for x in log)


async def test_without_a_trial_a_running_application_stands_for_one_backup_only(monkeypatch):
    _log, _store, ops, made = no_copy_to_try(monkeypatch)
    result = await ops.update("notes", {"web": NEW}, untried=True)
    assert made == [True] and result["backup"]


async def test_without_a_trial_a_stopped_application_still_gets_its_way_back(monkeypatch):
    _log, store, ops, made = no_copy_to_try(monkeypatch)
    w = store.get("workload", "notes")
    store.put("workload", "notes", {**w, "state": "stopped"})
    result = await ops.update("notes", {"web": NEW}, untried=True)
    assert made == [False] and result["backup"]


async def test_the_old_application_runs_again_when_the_backup_before_the_switch_fails(
    monkeypatch,
):
    log, store, ops, _made = no_copy_to_try(monkeypatch)
    before = store.get("workload", "notes")["services"][1]["image"]

    real, passes = ops.pull, []

    async def pull(*a):
        passes.append(a)
        if len(passes) == 2:  # the pass for which the application stands
            raise RuntimeError("the connection broke")
        return await real(*a)

    ops.pull = pull
    with pytest.raises(Exception, match="connection broke"):
        await ops.update("notes", {"web": NEW}, untried=True)
    after = store.get("workload", "notes")
    assert after["services"][1]["image"] == before and after["state"] == "running"
    stopped = max(i for i, x in enumerate(log) if "podman stop" in x)
    assert any("podman start" in x for x in log[stopped:])


# -- where a trial is not possible at all, that is known when the job is made (#999) --------------


@pytest.mark.parametrize(
    "action, params",
    [
        ("workload.update", {"images": {"web": "ghcr.io/acme/notes:2.2"}}),
        ("workload.configure", {"settings": {}, "secrets": {}}),
        ("workload.egress", {"network": {"egress_hosts": ["example.org"]}}),
        ("workload.rewire", {}),
    ],
)
def test_a_change_that_cannot_be_tried_needs_a_yes_and_says_so(action, params):
    from opstend.actions import descriptions, with_a_yes

    store = Store()
    store.put("workload", "notes", app(runtime="proxmox-lxc"))
    step = Step(action=action, params={"workload": "notes", **params})

    asked = with_a_yes(store, step)
    said = descriptions(store)[action][1](asked.params)

    assert asked.params["untried"] is True and asked.params[PERSON] is True
    assert "tried on a copy of its data" not in said
    assert "tried on a copy that cannot reach the internet" in said
    assert "Where that is not possible, it is changed without a trial" in said

    store.put("workload", "notes", app())
    assert with_a_yes(store, step) == step


@pytest.mark.parametrize("asked_for_it", [False, True])
async def test_a_failed_sealed_copy_stops_an_update_until_a_person_asks_without_a_trial(
    monkeypatch, asked_for_it
):
    """The copy of a Proxmox container has no way out: what it does not pass stops the
    update, and the offer then has the button to update without a trial."""
    _log, _copied, _said, store, ops = updating(monkeypatch, allowlisted())

    tries: list[str] = []

    async def rehearse(*_a, **_kw):
        tries.append("copy")
        return trials.Outcome(error="1 check failed")

    async def try_without_data(*_a, **_kw):
        tries.append("copy")
        return trials.Outcome(error="1 check failed")

    monkeypatch.setattr(ops, "rehearse", rehearse)
    monkeypatch.setattr(ops, "_try_without_data", try_without_data)
    monkeypatch.setattr(backups, "sealed_copy", lambda _w: True)
    before = store.get("workload", "notes")["services"][1]["image"]
    if asked_for_it:
        result = await ops.update("notes", {"web": NEW}, untried=True, without_trial=True)
        assert result["tried"] is False and result["backup"] and not tries
        assert "asked for without a trial" in result["note"]
        assert store.get("workload", "notes")["services"][1]["image"] == NEW
        return
    with pytest.raises(Untouched, match="1 check failed"):  # the job ends "nothing changed"
        await ops.update("notes", {"web": NEW}, untried=True)
    assert store.get("workload", "notes")["services"][1]["image"] == before
    (offer,) = store.list("app_update")
    assert [f["no_trial"] for f in offer["failed"].values()] == [True]


async def test_the_end_of_an_update_names_the_sealed_trial(monkeypatch):
    """A person reads that the copy had no way to the internet, not only "done"."""
    _log, _copied, _said, _store, ops = updating(monkeypatch, allowlisted())

    async def passed(*_a, **_kw):
        return trials.Outcome(ok=True)

    monkeypatch.setattr(ops, "rehearse", passed)
    monkeypatch.setattr(ops, "_try_without_data", passed)
    monkeypatch.setattr(backups, "sealed_copy", lambda _w: True)
    result = await ops.update("notes", {"web": NEW}, untried=True)
    assert result["tried"] is True
    assert "tried on a copy that cannot reach the internet" in result["note"]


async def test_the_end_of_an_update_after_a_copy_without_the_internet(monkeypatch):
    """A copy did run: the end says so, that it did not pass, and why that proves nothing."""
    _log, _copied, _said, _store, ops = updating(monkeypatch, allowlisted())

    async def failed_offline(*_a, **_kw):
        return trials.Outcome(impossible="It was tried offline.", offline="1 check failed.")

    monkeypatch.setattr(ops, "rehearse", failed_offline)
    monkeypatch.setattr(ops, "_try_without_data", failed_offline)
    monkeypatch.setattr(backups, "sealed_copy", lambda _w: True)
    result = await ops.update("notes", {"web": NEW}, untried=True)
    assert result["tried"] is False
    assert "the copy did not pass (1 check failed). This application needs" in result["note"]
    assert "not tried" not in result["note"]


def test_the_preview_of_an_update_asked_without_a_trial_says_so():
    from opstend.actions import descriptions

    store = Store()
    store.put("workload", "notes", app(runtime="proxmox-lxc"))
    params = {"workload": "notes", "images": {"web": NEW}, "untried": True, PERSON: True}
    said = descriptions(store)["workload.update"][1]
    assert "tried on a copy that cannot reach the internet" in said(params)
    asked = said({**params, "skip_trial": True})
    assert "Without a trial on a copy, as asked" in asked and "cannot reach" not in asked
