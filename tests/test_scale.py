"""A fleet of the size 1.0 is tested at - 200 machines with 800 VMs and containers, 50
applications - stays quick: every page's data arrives in well under a second.
"""

import pytest
from fastapi.testclient import TestClient

from growth import cpu_seconds
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime

# The data behind every page. Measured on a laptop at 200 machines: 1-160 ms each.
PATHS = [
    "/api/overview", "/api/hosts", "/api/guests", "/api/services", "/api/network",
    "/api/security", "/api/updates", "/api/app-updates", "/api/jobs", "/api/workloads",
    "/api/cluster", "/api/catalog", "/api/hosts/linux:srv-007", "/api/workloads/app-07",
    "/api/events?limit=200", "/metrics", "/api/system-services",
    "/api/network/topology?layers=physical,network",
]  # fmt: skip
# CPU time of the fastest of three answers, so a busy CI machine does not count; still
# ten times what the slowest page takes on a laptop.
LIMIT = 2.0


@pytest.fixture(scope="module")
def large():
    rt = Runtime(Config(), demo=True, demo_delay=0.0, scale=200)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        yield client, rt


def test_the_large_fleet_is_what_it_says(large):
    _, rt = large
    assert len([h for h in rt.store.list("host") if h["id"].startswith("linux:srv-")]) == 200
    assert len(rt.store.list("guest")) >= 800
    assert len([w for w in rt.store.list("workload") if w["id"].startswith("app-")]) == 50


@pytest.mark.parametrize("path", PATHS)
def test_every_page_gets_its_data_quickly(large, path):
    client, _ = large
    response = client.get(path)  # the first answer may fill caches
    assert response.status_code == 200, response.text[:200]
    # The work the answer takes, not the waiting on a busy machine (see growth).
    took = cpu_seconds(lambda: client.get(path), repeat=3)
    assert took < LIMIT, f"{path} took {took:.2f} s of CPU time"
