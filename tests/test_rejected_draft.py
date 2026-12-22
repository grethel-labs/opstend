"""A rejected installation leaves nothing behind (seen on the demo server: its draft kept the
short name taken for hours). Other endings keep the draft, a person discards it."""

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime


@pytest.fixture
def demo():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        client.rt = rt  # type: ignore[attr-defined]
        yield client


def ask(demo, environment="sandbox", name="whoami-check", adapter="whoami", **more):
    request = {"adapter": adapter, "id": name, "name": name, "environment": environment, **more}
    return demo.post("/api/workloads", json=request)


def job_state(demo, job_id):
    return demo.rt.engine.get(job_id).state


def workload_ids(demo):
    return {w["id"] for w in demo.get("/api/workloads").json()}


@pytest.mark.parametrize(("environment", "id_"),
                         [("sandbox", "whoami-check-sbx"), ("production", "whoami-check")])  # fmt: skip
def test_a_rejected_installation_frees_its_short_name_at_once(demo, environment, id_):
    first = ask(demo, environment).json()
    assert id_ in workload_ids(demo)
    assert demo.post(f"/api/jobs/{first['id']}/reject", json={"reason": "No"}).status_code == 200
    assert id_ not in workload_ids(demo)
    # The job stays in the log and says what happened.
    assert job_state(demo, first["id"]) == "rejected"
    again = ask(demo, environment)
    assert again.status_code == 200 and again.json()["state"] == "awaiting_approval"


def test_the_secrets_sealed_for_a_rejected_installation_go_with_it(demo):
    job = ask(demo, name="safe", adapter="vaultwarden", secrets={"admin_token": "x"}).json()
    rt = demo.rt
    owned = [s for s in rt.store.list("secret") if s.get("owner") == "workload/safe-sbx"]
    assert owned
    demo.post(f"/api/jobs/{job['id']}/reject", json={})
    assert not [s for s in rt.store.list("secret") if s.get("owner") == "workload/safe-sbx"]


def test_a_withdrawn_job_keeps_the_draft_for_the_application_asked_again(demo):
    """#478: a job withdrawn and made again at once must find its application."""
    job = ask(demo).json()
    demo.portal.call(demo.rt.engine.withdraw, job["id"], "The application was busy")
    assert job_state(demo, job["id"]) == "cancelled"
    assert "whoami-check-sbx" in workload_ids(demo)


def test_a_draft_that_was_not_started_is_discarded_by_a_person(demo):
    job = ask(demo).json()
    # A job still waits to start it: decide that first.
    assert demo.post("/api/workloads/whoami-check-sbx/discard").status_code == 409
    demo.portal.call(demo.rt.engine.withdraw, job["id"], "The application was busy")
    assert demo.post("/api/workloads/whoami-check-sbx/discard").json()["discarded"] is True
    assert "whoami-check-sbx" not in workload_ids(demo)
    assert ask(demo).status_code == 200


def test_an_application_that_runs_is_never_discarded(demo):
    running = next(w["id"] for w in demo.get("/api/workloads").json() if w["state"] == "running")
    assert demo.post(f"/api/workloads/{running}/discard").status_code == 409
    assert running in workload_ids(demo)


def test_a_draft_whose_start_had_begun_is_refused_and_told_where_to_remove_it(demo):
    job = ask(demo).json()
    demo.portal.call(demo.rt.engine.withdraw, job["id"], "The application was busy")
    doc = demo.rt.store.get("workload", "whoami-check-sbx")
    doc["started_at"] = "2026-12-22T01:00:00+00:00"
    demo.portal.call(demo.rt.write, {"op": "put", "kind": "workload", "id": doc["id"], "data": doc})
    refused = demo.post("/api/workloads/whoami-check-sbx/discard")
    assert refused.status_code == 409
    assert "Remove it on its page instead." in refused.json()["detail"]
    assert "whoami-check-sbx" in workload_ids(demo)
