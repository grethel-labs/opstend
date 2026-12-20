"""Changing through a panel: every change is a job with the service's preview, approved by
the role the adapter names; a result marked secret is shown once and kept nowhere else.
"""

import json
import time

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.config import Config
from opstend.demo import panel as demo
from opstend.runtime import Runtime
from test_users import ADMIN_PW, PW, add, signed_in

PATH = "/api/workloads/push/panel/actions"


@pytest.fixture
def rt():
    return Runtime(Config(), demo=True, demo_delay=0.0)


@pytest.fixture
def client(rt):
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        yield c


@pytest.fixture
def people(rt, monkeypatch):
    """A boss, an operator and a viewer, checked like on a real system."""
    app = build_app(rt)
    with TestClient(app):
        admin = {"id": "boss", "name": "Boss", "role": "admin"}
        rt.store.put("user", "boss", {**admin, "password": hash_password(ADMIN_PW)})
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        boss = signed_in(app, "boss", ADMIN_PW)
        add(boss, "olga", "operator")
        add(boss, "vera", "viewer")
        yield {
            "admin": boss,
            "operator": signed_in(app, "olga", PW, "10.1.0.2"),
            "viewer": signed_in(app, "vera", PW, "10.1.0.3"),
        }
        rt.demo = True


def approve(c, job, expect="succeeded"):
    done = c.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert done.status_code == 200, done.text
    for _ in range(300):
        job = c.get(f"/api/jobs/{job['id']}").json()["job"]
        if job["state"] in ("succeeded", "failed", "rolled_back"):
            break
        time.sleep(0.02)
    assert job["state"] == expect, [(s["effect"], s["state"], s.get("error")) for s in job["steps"]]
    return job


def test_a_changing_action_is_a_job_with_the_services_preview(client):
    made = client.post(f"{PATH}/topic-close", json={"input": {"topic": "garden"}})
    assert made.status_code == 200, made.text
    job = made.json()
    assert job["state"] == "awaiting_approval", "nothing happens before a person agrees"
    [step] = job["steps"]
    assert step["action"] == "panel.action"
    assert "Only clients with a token can read garden afterwards." in step["effect"]
    topics = client.get("/api/workloads/push/panel/data/topics").json()["data"]
    assert not next(t for t in topics if t["topic"] == "garden")["closed"], "not yet"
    done = approve(client, job)
    assert done["steps"][0]["output"]["data"] == {"topic": "garden"}
    topics = client.get("/api/workloads/push/panel/data/topics").json()["data"]
    assert next(t for t in topics if t["topic"] == "garden")["closed"]
    # A read action is no job, and the input is checked before any preview.
    assert client.post(f"{PATH}/topics", json={"input": {}}).status_code == 409
    wrong = client.post(f"{PATH}/topic-add", json={"input": {"topic": "Not A Name"}})
    assert wrong.status_code == 422
    # Prepared only here, where the input is checked: never as a free-form job.
    free = client.post(
        "/api/jobs",
        json={"title": "x", "target": "workload/push", "steps": [
            {"action": "panel.action",
             "params": {"workload": "push", "action": "settings-set", "input": {}, "role": "operator"}},
        ]},
    )  # fmt: skip
    assert free.status_code == 422


def test_a_changed_action_makes_the_preview_stale(client, rt):
    job = client.post(f"{PATH}/topic-close", json={"input": {"topic": "garden"}}).json()
    adapter = rt.store.get("workload", "push")["definition"]
    adapter["actions"][2]["command"] = ["ntfy-panel", "something-else"]
    doc = rt.store.get("workload", "push")
    rt.store.put("workload", "push", {**doc, "definition": adapter})
    stale = client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert stale.status_code == 409


def test_operator_cannot_run_an_admin_action(people):
    viewer, operator, boss = people["viewer"], people["operator"], people["admin"]
    body = {"input": {"attachment_limit_mb": 20}}
    assert (
        viewer.post(f"{PATH}/topic-close", json={"input": {"topic": "garden"}}).status_code == 403
    )
    assert operator.post(f"{PATH}/settings-set", json=body).status_code == 403
    # One prepared by an administrator is not for an operator to approve either.
    job = boss.post(f"{PATH}/settings-set", json=body).json()
    assert job["state"] == "awaiting_approval"
    refused = operator.post(
        f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]}
    )
    assert refused.status_code == 403
    # An operator action is theirs to run and approve.
    mine = operator.post(f"{PATH}/topic-close", json={"input": {"topic": "garden"}})
    assert mine.status_code == 200, mine.text
    approve(operator, mine.json())


def test_secret_result_is_shown_once_and_never_stored(client, rt):
    job = client.post(f"{PATH}/topic-add", json={"input": {"topic": "doors"}}).json()
    assert "Add the topic doors." in job["steps"][0]["effect"]
    done = approve(client, job)
    output = done["steps"][0]["output"]
    assert output["data"] == {"topic": "doors"} and output["secret"] == ["token"]
    first = client.get(f"/api/jobs/{job['id']}/panel-result")
    assert first.status_code == 200, first.text
    token = first.json()["data"]["token"]
    assert token.startswith("tk_")
    assert client.get(f"/api/jobs/{job['id']}/panel-result").status_code == 404
    # Nowhere else: not in the job, not in the audit trail, not in what the store keeps.
    assert token not in json.dumps(client.get(f"/api/jobs/{job['id']}").json())
    assert token not in json.dumps(client.get("/api/events?limit=500").json())
    assert all(
        token not in json.dumps(d) for kind in ("job", "secret") for d in rt.store.list(kind)
    )
    # A job of another kind has no such result.
    assert client.get("/api/jobs/nothing/panel-result").status_code == 404


def test_one_time_values_nobody_fetched_are_gone_after_a_day(client, rt):
    from datetime import UTC, datetime, timedelta

    from opstend.workloads import panel_run

    job = client.post(f"{PATH}/topic-add", json={"input": {"topic": "doors"}}).json()
    approve(client, job)
    sid = panel_run.RESULT.format(job=job["id"])
    assert rt.store.get("secret", sid) is not None
    client.portal.call(lambda: panel_run.forget_unseen(rt))
    assert rt.store.get("secret", sid) is not None, "kept for a day"
    client.portal.call(
        lambda: panel_run.forget_unseen(rt, datetime.now(UTC) + timedelta(days=1, minutes=1))
    )
    assert rt.store.get("secret", sid) is None


def test_a_failed_action_says_what_the_service_said(client, monkeypatch):
    job = client.post(f"{PATH}/topic-close", json={"input": {"topic": "garden"}}).json()
    said = json.dumps({"format": 1, "error": "The topic is locked by its owner."})
    monkeypatch.setattr(demo, "answer", lambda *a: said)
    failed = approve(client, job, expect="failed")
    assert failed["steps"][0]["error"] == "The topic is locked by its owner."
    # A preview the service refuses makes no job and says why.
    refused = client.post(f"{PATH}/topic-close", json={"input": {"topic": "garden"}})
    assert (
        refused.status_code == 409
        and refused.json()["detail"] == "The topic is locked by its owner."
    )


def test_a_panel_action_never_runs_as_a_plain_command(client):
    """The commands list would run it without its input, role and one-time values."""
    for command in ("topic-add", "settings-set", "topics"):
        made = client.post(
            "/api/workloads/push/actions", json={"action": "command", "command": command}
        )
        assert made.status_code in (409, 422), made.text


def test_the_system_services_list_the_pages_of_their_applications(client):
    slots = client.get("/api/system-services").json()
    push = next(a for s in slots for a in s["applications"] if a["id"] == "push")
    assert push["pages"] == [
        {"id": "topics", "title": "Topics"},
        {"id": "settings", "title": "Settings"},
    ]
    others = [a for s in slots for a in s["applications"] if a["id"] != "push"]
    assert others and all(a["pages"] == [] for a in others)
