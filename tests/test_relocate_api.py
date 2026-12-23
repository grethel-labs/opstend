"""The API for moving applications between runtimes and for taking guests in (demo system)."""

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from settings_jobs import settled


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def test_the_overview_has_the_hold_time_and_no_old_copies(client):
    found = client.get("/api/relocation").json()
    assert found["hold_days"] == 14 and found["kept"] == []
    assert isinstance(found["offers"], list)


def test_the_hold_time_is_set_and_bounded(client):
    settled(client, client.put("/api/relocation/settings", json={"hold_days": 0}))
    assert client.get("/api/relocation").json()["hold_days"] == 0
    assert client.put("/api/relocation/settings", json={"hold_days": 366}).status_code == 422
    assert client.put("/api/relocation/settings", json={"hold_days": -1}).status_code == 422


def test_a_declined_proposal_is_remembered(client):
    w = client.rt.store.list("workload")[0]["id"]
    assert client.post(f"/api/workloads/{w}/relocate/decline", json={}).json()["declined"]
    assert w in client.get("/api/relocation").json()["declined"]
    client.post(f"/api/workloads/{w}/relocate/decline", json={"declined": False})
    assert w not in client.get("/api/relocation").json()["declined"]


def test_nothing_is_moved_without_a_preview_that_a_person_approves(client):
    w = client.rt.store.list("workload")[0]["id"]
    options = client.get(f"/api/workloads/{w}/relocate").json()
    assert {r["runtime"] for r in options["runtimes"]} >= {"podman", "proxmox-lxc"}
    here = next(r for r in options["runtimes"] if r["current"])
    assert here["reason"], "it runs this way already"
    refused = client.post(f"/api/workloads/{w}/relocate", json={"runtime": "podman"})
    assert refused.status_code == 409
    assert client.post(f"/api/workloads/{w}/relocate", json={"runtime": "nope"}).status_code == 409


def test_there_is_no_way_back_without_an_old_copy(client):
    w = client.rt.store.list("workload")[0]["id"]
    assert client.post(f"/api/workloads/{w}/relocate/back").status_code == 409
    assert client.post(f"/api/workloads/{w}/relocate/clean").status_code == 409


def test_guests_that_can_be_taken_in_are_listed(client):
    found = client.get("/api/adoptable-guests").json()["guests"]
    assert all({"guest", "ways", "fits"} <= set(g) for g in found)
