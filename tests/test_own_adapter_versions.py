"""A new version of an adapter a person wrote and an administrator approved.

The case from the lab: a service ships its own adapter (its build commit moves with
every fix). Once approved, the adapter could not take a fix at all. A new version goes
the way the first one went, beside the approved one: checked, tried in a sandbox,
approved; then the running applications are offered the update.
"""

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.api.workloads import TEMPLATE
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import pending
from test_vulnerability_data import finish

BASE = TEMPLATE.read_text()


def version(number, description="A tiny web page, as an example of an adapter."):
    """The template at another version, with another description if given."""
    return BASE.replace('version: "1.0.0"', f'version: "{number}"').replace(
        "description: A tiny web page, as an example of an adapter.",
        f"description: {description}",
    )


@pytest.fixture
def web():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get(
            "/api/session", headers={"accept-language": "en"}
        ).json()["csrf"]
        client.rt = rt
        yield client


def imported(web, text):
    return web.post("/api/catalog/import", json={"adapter_yaml": text})


def sandbox(web, name, **extra):
    request = {"adapter": "my-notes", "id": name, "name": name, "environment": "sandbox"}
    return web.post("/api/workloads", json={**request, **extra})


def approved(web):
    """my-notes 1.0.0 tried in a sandbox and approved, the way a person does it."""
    assert imported(web, BASE).json()["saved"] == "my-notes"
    assert finish(web, sandbox(web, "first").json())["state"] == "succeeded"
    assert web.post("/api/catalog/my-notes/approve", json={}).status_code == 200
    assert web.rt.store.get("adapter", "my-notes")["status"] == "approved"


def entry(web):
    return next(a for a in web.get("/api/catalog").json() if a["id"] == "my-notes")


def running(web, name="notes"):
    """An application in operation from the approved adapter."""
    job = web.post(
        "/api/workloads",
        json={"adapter": "my-notes", "id": name, "name": name, "environment": "production"},
    ).json()
    assert finish(web, job)["state"] == "succeeded"
    return web.rt.store.get("workload", name)


def test_a_higher_version_waits_beside_the_approved_one(web):
    approved(web)
    before = web.rt.store.get("adapter", "my-notes")
    answer = imported(web, version("1.1.0", "Now with a fix."))
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"saved": "my-notes", "problems": [], "pending": "1.1.0"}
    assert web.rt.store.get("adapter", "my-notes") == before, "nothing changes unnoticed"
    shown = entry(web)
    assert shown["version"] == "1.0.0" and shown["status"] == "approved"
    assert shown["pending"] == {"version": "1.1.0", "status": "draft"}
    detail = web.get("/api/catalog/my-notes").json()
    assert detail["pending"]["version"] == "1.1.0"
    assert detail["pending"]["description"] == "Now with a fix."
    # The approved version stays in use: it installs for operation as before.
    assert running(web)["adapter_version"] == "1.0.0"
    # The waiting one is not approved without its sandbox.
    assert web.post("/api/catalog/my-notes/approve", json={}).status_code == 409
    assert web.rt.store.get("adapter", "my-notes") == before


@pytest.mark.parametrize("number", ["1.0.0", "0.9.0", "1.0", "latest"])
def test_a_version_that_is_not_higher_is_refused(web, number):
    approved(web)
    refused = imported(web, version(number, "Changed without a new version."))
    assert refused.status_code == 409, refused.text
    assert "1.0.0" in refused.json()["detail"] and "higher" in refused.json()["detail"]
    assert web.rt.store.get(pending.KIND, "my-notes") is None
    assert entry(web)["pending"] is None


def test_the_sandbox_of_the_waiting_version_marks_it_tested(web):
    approved(web)
    imported(web, version("1.1.0", "Now with a fix."))
    refused = sandbox(web, "next", pending=True, environment="production")
    assert refused.status_code == 409, "the waiting version runs in sandboxes only"
    job = sandbox(web, "next", pending=True).json()
    assert finish(web, job)["state"] == "succeeded"
    tried = web.rt.store.get("workload", "next-sbx")
    assert tried["adapter_version"] == "1.1.0"
    assert tried["definition"]["description"] == "Now with a fix."
    assert entry(web)["pending"] == {"version": "1.1.0", "status": "tested"}
    assert web.rt.store.get("adapter", "my-notes")["version"] == "1.0.0"


def test_without_a_waiting_version_there_is_nothing_to_try(web):
    approved(web)
    assert sandbox(web, "next", pending=True).status_code == 404


def test_approving_switches_the_catalog_and_offers_the_update(web):
    approved(web)
    before = running(web)
    imported(web, version("1.1.0", "Now with a fix."))
    assert finish(web, sandbox(web, "next", pending=True).json())["state"] == "succeeded"
    answer = web.post("/api/catalog/my-notes/approve", json={})
    assert answer.status_code == 200, answer.text
    shown = entry(web)
    assert shown["version"] == "1.1.0" and shown["status"] == "approved"
    assert shown["pending"] is None
    assert web.rt.store.get(pending.KIND, "my-notes") is None
    # The application keeps running the version it was installed with, until updated.
    now = web.rt.store.get("workload", "notes")
    assert now["adapter_version"] == "1.0.0" and now["definition"] == before["definition"]
    offered = web.get("/api/workloads/notes/updates").json()["adapter"]
    assert offered["version"] == "1.1.0" and offered["current"] == "1.0.0"
    assert "notes" in {a["workload"] for a in web.get("/api/app-updates").json()}
    job = web.post(
        "/api/workloads/notes/actions", json={"action": "update", "adapter": "1.1.0"}
    ).json()
    assert finish(web, job)["state"] == "succeeded"
    after = web.rt.store.get("workload", "notes")
    assert after["adapter_version"] == "1.1.0"
    assert after["definition"]["description"] == "Now with a fix."


def test_a_waiting_version_can_be_replaced_and_an_old_sandbox_does_not_count_for_it(web):
    approved(web)
    imported(web, version("1.1.0", "First try."))
    job = sandbox(web, "next", pending=True).json()
    # Replaced before the sandbox of the first try ran: its pass says nothing about this one.
    again = imported(web, version("1.1.0", "Second try."))
    assert again.json()["pending"] == "1.1.0"
    assert finish(web, job)["state"] == "succeeded"
    assert entry(web)["pending"] == {"version": "1.1.0", "status": "draft"}
    assert web.post("/api/catalog/my-notes/approve", json={}).status_code == 409
    # A tested version loses its pass when it is replaced.
    assert finish(web, sandbox(web, "again", pending=True).json())["state"] == "succeeded"
    assert entry(web)["pending"]["status"] == "tested"
    imported(web, version("1.2.0", "Third try."))
    assert entry(web)["pending"] == {"version": "1.2.0", "status": "draft"}


def test_an_adapter_that_is_not_approved_yet_is_still_rewritten_in_place(web):
    assert imported(web, BASE).json() == {"saved": "my-notes", "problems": [], "pending": None}
    assert imported(web, version("0.5.0")).json()["pending"] is None
    assert web.rt.store.get("adapter", "my-notes")["version"] == "0.5.0"
    assert web.rt.store.get(pending.KIND, "my-notes") is None


def test_versions_compare_by_their_numbers():
    assert pending.higher("1.1.0", "1.0.0")
    assert pending.higher("1.0.10", "1.0.9")
    assert pending.higher("2", "1.9.9")
    assert pending.higher("v1.0.1", "1.0.0")
    assert pending.higher("1.0.0", "unnamed"), "no number to compare: any numbered one"
    assert not pending.higher("1.0.0", "1.0.0")
    assert not pending.higher("1.0", "1.0.0")
    assert not pending.higher("0.9.9", "1.0.0")
    assert not pending.higher("latest", "1.0.0")
    assert not pending.higher("1.0.0-rc1", "1.0.0")
