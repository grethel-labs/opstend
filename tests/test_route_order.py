"""A route with `{name:path}` takes slashes too, so it can hide a longer address registered
after it: `GET /api/hosts/{host_id:path}` answered for `/api/hosts/x/containers`."""

import re

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Match

from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime


@pytest.fixture(scope="module")
def client():
    with TestClient(build_app(Runtime(Config(), demo=True, demo_delay=0.0))) as client:
        client.get("/api/session")
        yield client


def test_no_address_is_answered_by_an_earlier_route_that_takes_slashes(client):
    routes = client.app.routes
    hidden = []
    for at, later in enumerate(routes):
        address = re.sub(r"\{[^}]*\}", "x", getattr(later, "path", ""))
        for method in getattr(later, "methods", None) or ():
            scope = {"type": "http", "method": method, "path": address, "root_path": ""}
            for first in routes[:at]:
                if ":path}" in getattr(first, "path", "") and first.matches(scope)[0] == Match.FULL:
                    hidden.append(f"{method} {later.path} is answered by {first.path}")
                    break
    assert hidden == []


def test_a_host_says_what_it_offers_for_containers(client):
    host = client.get("/api/hosts").json()[0]["id"]
    answer = client.get(f"/api/hosts/{host}/containers")
    assert answer.status_code == 200, answer.text
    assert "proxmox" in answer.json()
    assert client.get(f"/api/hosts/{host}").json()["host"]["id"] == host
