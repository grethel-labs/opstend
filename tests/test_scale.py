"""A fleet of the size 1.0 is tested at - 200 machines with 800 VMs and containers, 50
applications - stays quick: every page's data arrives in well under a second.
"""

import json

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
# CPU time of the fastest of three answers, so a busy CI machine does not count; several
# times what the slowest page takes on a usual CI runner.
LIMIT = 2.0
# A runner can also be slow as a whole: then CPU time itself grows. A page over LIMIT is
# judged again against the speed of the machine, told by a fixed piece of work. Usual CI
# runners took 0.040 to 0.054 s for it (there /api/app-updates, the slowest page, took
# 0.95 s); the upper end, so that no usual machine is allowed more than before.
USUAL = 0.06


def fixed_work() -> None:
    rows = [{"id": f"item-{i}", "n": i % 97, "tags": ["a", "b"], "ok": True} for i in range(20000)]
    back = json.loads(json.dumps(rows))
    sorted(back, key=lambda r: (r["n"], r["id"]))
    {r["id"]: dict(r) for r in back}


def allowed(speed: float) -> float:
    """The limit on a machine that took `speed` for the fixed work. Never below LIMIT: a
    fast machine is held to no more than before."""
    return LIMIT * max(1.0, speed / USUAL)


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
    if took < LIMIT:
        return
    speed = cpu_seconds(fixed_work, repeat=5)
    assert took < allowed(speed), (
        f"{path} took {took:.2f} s of CPU time; {allowed(speed):.2f} s are allowed on this "
        f"machine (fixed work: {speed:.3f} s)"
    )


@pytest.mark.parametrize("slower", [1.0, 3.0, 12.0])
def test_a_slow_machine_is_allowed_for_and_a_costly_page_is_not(slower):
    speed = USUAL * slower
    assert 1.5 * slower < allowed(speed)  # an ordinary answer, as slow as the machine
    assert not 3 * LIMIT * slower < allowed(speed)  # one three times too costly stays red
    assert allowed(USUAL / 3) == LIMIT
