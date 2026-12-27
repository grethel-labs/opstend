"""An application removed with its data kept finds that data again (#955). Nothing that
happens to a new installation under its name loses the way back to it."""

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


def ask(demo, **more):
    request = {"adapter": "vaultwarden", "id": "safe", "name": "safe",
               "secrets": {"admin_token": "x"}, "environment": "production", **more}  # fmt: skip
    return demo.post("/api/workloads", json=request)


def put(demo, kind, doc_id, data):
    demo.portal.call(demo.rt.write, {"op": "put", "kind": kind, "id": doc_id, "data": data})


def removed_with_data(demo, **more):
    """`safe` as a removal that keeps its data leaves it."""
    job = ask(demo).json()
    demo.portal.call(demo.rt.engine.withdraw, job["id"], "test")
    doc = demo.rt.store.get("workload", "safe")
    doc.update(state="removed", has_data=True, **more)
    put(demo, "workload", "safe", doc)
    return demo.rt.store.get("workload", "safe")


def secrets_of(demo):
    return {s["id"] for s in demo.rt.store.list("secret") if s.get("owner") == "workload/safe"}


def test_a_rejected_installation_leaves_the_removed_application_and_its_data_findable(demo):
    before = removed_with_data(demo)
    sealed = secrets_of(demo)
    job = ask(demo).json()
    assert demo.post(f"/api/jobs/{job['id']}/reject", json={}).status_code == 200
    assert demo.rt.store.get("workload", "safe") == before
    assert secrets_of(demo) == sealed


def test_a_discarded_installation_leaves_the_removed_application_and_its_data_findable(demo):
    before = removed_with_data(demo)
    sealed = secrets_of(demo)
    job = ask(demo).json()
    demo.portal.call(demo.rt.engine.withdraw, job["id"], "test")
    assert demo.post("/api/workloads/safe/discard").status_code == 200
    assert demo.rt.store.get("workload", "safe") == before
    assert secrets_of(demo) == sealed


def test_a_second_refused_job_under_the_name_changes_nothing_either(demo):
    before = removed_with_data(demo)
    for _ in range(2):
        job = ask(demo).json()
        demo.post(f"/api/jobs/{job['id']}/reject", json={})
    assert demo.rt.store.get("workload", "safe") == before


def test_the_note_carries_no_secret_value(demo):
    removed_with_data(demo)
    ask(demo)
    note = demo.rt.store.get("kept-data", "safe")
    assert note["record"]["secrets"] and "sealed" not in str(note) and "'x'" not in str(note)
