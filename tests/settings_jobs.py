"""What the tests of settings share: a demo with an administrator signed in, and carrying
out the job a change of settings prepared."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime

SECRET = "s3cret-value-nobody-may-see"


@pytest.fixture
def client() -> Iterator[TestClient]:
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.headers["accept-language"] = "en"
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def index(client: TestClient, **params: str) -> dict[str, dict[str, Any]]:
    r = client.get("/api/settings/index", params=params)
    assert r.status_code == 200, r.text
    return {x["id"]: x for x in r.json()}


def waits(client: TestClient, answer: Any) -> dict[str, Any]:
    """The job an answer of an earlier `PUT` names; it waits for a person."""
    assert answer.status_code == 202, answer.text
    place = answer.headers["location"]
    job = client.get(place).json()["job"]
    assert place == f"/api/jobs/{job['id']}"
    assert job["state"] == "awaiting_approval", job
    if isinstance(answer.json(), dict):
        assert answer.json()["job"]["id"] == job["id"]
    return dict(job)


def approve(client: TestClient, job: dict[str, Any]) -> dict[str, Any]:
    r = client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert r.status_code == 200, r.text
    done: dict[str, Any] = {}
    for _ in range(500):
        done = client.get(f"/api/jobs/{job['id']}").json()["job"]
        if done["state"] in ("succeeded", "failed", "rolled_back"):
            break
        time.sleep(0.02)  # a job of the demo may hold the same target for a moment
    return done


def saved(client: TestClient, answer: Any) -> dict[str, Any]:
    """Carry out the job of an earlier `PUT`: from here on, what it asked for holds."""
    done = approve(client, waits(client, answer))
    assert done["state"] == "succeeded", done
    return done


def settled(client: TestClient, answer: Any, by: TestClient | None = None) -> Any:
    """The answer of an earlier `PUT` of settings once its job, if it made one, was approved
    (`by` someone else, where the one who asked may not) and has run: what the path answers
    now, or the job where it cannot be read."""
    if answer.status_code != 202:
        return answer
    saved(by or client, answer)
    place = answer.headers.get("content-location") or answer.headers["location"]
    return (by or client).get(place)
