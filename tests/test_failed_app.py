"""An application whose installation failed can be corrected, without removing it (#1081)."""

from __future__ import annotations

import contextlib
import time

import pytest
from fastapi.testclient import TestClient

from opstend import actions
from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.models import Host, Platform, Resources
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import WorkloadState
from test_stopped_stays_stopped import Podman, app


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def installed(client, **changes):
    """An application with a password, then marked as failed."""
    created = client.post(
        "/api/workloads",
        json={"id": "ix", "name": "ix", "adapter": "internxt-webdav",
              "environment": "production", "settings": {"account": "a@example.invalid"},
              "secrets": {"account_password": "wrong"}},
    )  # fmt: skip
    assert created.status_code == 200, created.text
    finish(client, created.json()["id"])
    doc = {**client.rt.store.get("workload", "ix"), "state": "failed", "has_data": True, **changes}
    client.rt.store.put("workload", "ix", doc)
    return doc


def finish(client, job_id):
    seen = client.get(f"/api/jobs/{job_id}").json()["job"]["fingerprint"]
    done = client.post(f"/api/jobs/{job_id}/approve", json={"fingerprint": seen})
    assert done.status_code == 200, done.text
    for _ in range(200):
        job = client.get(f"/api/jobs/{job_id}").json()["job"]
        if job["state"] in ("succeeded", "failed", "rolled_back"):
            assert job["state"] == "succeeded", [s.get("error") for s in job["steps"]]
            return job
        time.sleep(0.05)
    raise AssertionError("the job did not end")


def steps(response):
    assert response.status_code == 200, response.text
    return [s["action"] for s in response.json()["steps"]]


def change(client):
    return client.post(
        "/api/workloads/ix/settings", json={"secrets": {"account_password": "right"}}
    )


def test_a_failed_first_installation_takes_new_settings_and_is_deployed_again(client) -> None:
    before = installed(client, unproven=True)
    response = change(client)
    assert steps(response) == ["workload.configure", "workload.deploy"]
    assert client.rt.store.get("workload", "ix")["secrets"] == before["secrets"], "not before a yes"
    finish(client, response.json()["id"])
    after = client.rt.store.get("workload", "ix")
    assert after["state"] == "running" and not after["unproven"]
    assert after["secrets"]["INXT_PASSWORD"] != before["secrets"]["INXT_PASSWORD"]


def test_an_application_that_ran_before_is_backed_up_first(client) -> None:
    doc = installed(client)
    doc["services"][0]["volumes"][0]["backup"] = True
    client.rt.store.put("workload", "ix", doc)
    response = change(client)
    assert steps(response) == ["workload.backup", "workload.configure", "workload.deploy"]
    title = response.json()["title"]
    assert title == "Change settings of ix: backed up first, then deployed again", title


def test_a_failed_application_is_not_touched_while_its_data_may_be_half_written(client) -> None:
    installed(client)
    from opstend.workloads import comeback

    client.rt.store.put(comeback.KIND, "ix", {"asks": True, "other": "linux:other"})
    assert change(client).status_code == 409


def test_a_failed_application_is_offered_its_adapter_update(client) -> None:
    installed(client, unproven=True, adapter_version="1.0.0")
    version = load_builtin()["internxt-webdav"].version
    response = client.post(
        "/api/workloads/ix/actions", json={"action": "update", "adapter": version}
    )
    assert steps(response) == ["workload.update", "workload.deploy"]
    finish(client, response.json()["id"])
    assert client.rt.store.get("workload", "ix")["state"] == "running"


# --- the restart behaviour on a real machine ---------------------------------------------------


class Failing(Podman):
    """The containers come up; the check of the port gets no answer."""

    def __init__(self, w) -> None:
        super().__init__(w)
        self.containers = {}
        self.answers = False

    async def run(self, argv, **kw):
        if argv[1:2] == ["run"] and "--rm" in argv and not self.answers:
            return Result(argv, 7, "", "curl: (7) no answer")
        return await super().run(argv, **kw)


async def deployed(w, podman, **params):
    store = Store()
    store.put("workload", w.id, w.model_dump(mode="json"))
    store.put("host", "linux:a", Host(id="linux:a", name="a", platform=Platform.LINUX,
                                      address="10.0.0.2", capacity=Resources()).model_dump())  # fmt: skip
    live = actions.LiveBackend(store, {}, {}, {"linux:a": type("M", (), {"runner": podman})()})

    async def write(entry):
        store.put(entry["kind"], entry["id"], entry["data"])

    live.write = write
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("opstend.workloads.manager.PAUSE", 0)
        with contextlib.suppress(RuntimeError, actions.StepFailed):
            await live.call("workload.deploy", {"workload": w.id, "host": "linux:a", **params})
    return store.get("workload", w.id)


async def test_a_failed_first_installation_does_not_come_back_by_itself_after_a_restart() -> None:
    w = app()
    w.state = WorkloadState.DEPLOYING
    podman = Failing(w)
    doc = await deployed(w, podman, fresh=True)
    assert doc["state"] == "failed" and doc["unproven"]
    assert podman.up(), "they stay up, so their log can be read"
    assert {c.policy for c in podman.containers.values()} == {"no"}


async def test_an_application_that_ran_keeps_starting_by_itself_when_it_fails() -> None:
    w = app()
    w.state = WorkloadState.FAILED
    podman = Failing(w)
    doc = await deployed(w, podman)
    assert doc["state"] == "failed" and not doc["unproven"]
    assert {c.policy for c in podman.containers.values()} == {"always"}
