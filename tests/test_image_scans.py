"""Images of applications are scanned; an application the internet reaches with a flaw
that is known to be exploited is closed off, and can be opened again.
"""

import asyncio
import json

import httpx
from fastapi.testclient import TestClient

from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.models import Finding
from opstend.core.policy import Governor, Policy
from opstend.runtime import Runtime
from opstend.security import advisories, images
from opstend.selfmanage.reconciler import Observations, Reconciler
from opstend.workloads import closeoff
from test_vulnerability_data import BOM, KEY, FakeAdvisories

APP = {
    "id": "blog", "name": "Blog", "state": "running", "host_id": "linux:vps",
    "pins": {"web": "docker.io/library/ghost@sha256:" + "a" * 64},
    "services": [
        {"name": "web", "image": "docker.io/library/ghost:5", "ports": [{"container": 2368, "exposure": "lan"}]},
        {"name": "db", "image": "docker.io/library/mysql:8", "ports": [{"container": 3306, "exposure": "internal"}]},
    ],
}  # fmt: skip


def test_the_image_that_runs_is_scanned_once_and_trivy_is_pinned():
    other = {**APP, "id": "blog2", "pins": {}}
    found = images.images([APP, other, {**APP, "id": "gone", "state": "removed"}])
    assert found["docker.io/library/ghost@sha256:" + "a" * 64] == ["blog"]
    assert found["docker.io/library/mysql:8"] == ["blog", "blog2"]
    assert "@sha256:" in images.TRIVY


def test_findings_land_on_each_application_and_a_failed_scan_says_so():
    class Runner:
        async def run(self, argv, **_):
            missing = "mysql" in argv[-1]
            if argv[:3] == ["podman", "image", "exists"]:
                return Result(argv, 1 if missing else 0, "", "")
            if argv[:2] == ["podman", "pull"] and missing:
                return Result(argv, 1, "", "pull failed")
            if argv[:3] == ["podman", "image", "inspect"]:
                return Result(argv, 0, "a" * 64 + " linux/amd64", "")
            return Result(argv, 0, json.dumps(BOM), "")

    service = advisories.Client(
        "https://advisories.example", KEY, transport=httpx.MockTransport(FakeAdvisories())
    )
    findings, _ = asyncio.run(images.scan_with_service(Runner(), [APP], service))
    targets = {(f.target, f.cve) for f in findings}
    assert ("workload/blog", "CVE-2026-1000") in targets
    assert any(f.target == "workload/blog" and "not scanned" in f.detail for f in findings)


def test_what_the_internet_reaches():
    nodes = [
        {"host_id": "linux:vps", "labels": {"external": "yes"}},
        {"host_id": "linux:home", "labels": {}},
    ]
    at_home = {**APP, "id": "home-app", "host_id": "linux:home"}
    public = {
        **at_home,
        "id": "pub",
        "services": [{"name": "w", "ports": [{"container": 80, "exposure": "public"}]}],
    }
    closed = {
        **APP,
        "id": "shut",
        "services": [{"name": "w", "ports": [{"container": 80, "exposure": "internal"}]}],
    }
    entry = {**at_home, "id": "entry"}
    everything = [APP, at_home, public, closed, entry]
    # A port meant for the public is no fact: without an entry it stays in the local network.
    assert images.reached_from_the_internet(everything, nodes) == {"workload/blog"}
    live = {"workload_id": "pub", "state": "live", "access": []}
    limited = {"workload_id": "home-app", "state": "live", "access": ["192.168.1.0/24"]}
    withdrawn = {"workload_id": "shut", "state": "withdrawn", "access": []}
    reached = images.reached_from_the_internet(
        everything, nodes, [live, limited, withdrawn], {"entry"}
    )
    assert reached == {"workload/blog", "workload/pub", "workload/entry"}
    # A range outside private networks lets the internet in.
    wide = {**limited, "access": ["192.168.1.0/24", "0.0.0.0/1"]}
    assert "workload/home-app" in images.reached_from_the_internet(everything, nodes, [wide])


def test_an_exploited_flaw_that_the_internet_reaches_closes_the_application_off():
    engine = type("E", (), {"list": lambda *a, **k: []})()
    flaw = Finding(id="f1", kind="vulnerability", target="workload/blog", title="t", severity="critical",
                   cve="CVE-2024-1", kev=True, exposed=True)  # fmt: skip
    found = [p for p in Reconciler(Governor(Policy()), engine).propose(Observations(findings=[flaw, flaw]))
             if p.steps[0].action == "workload.close"]  # fmt: skip
    assert len(found) == 1 and found[0].urgent and found[0].category == "quarantine"


def test_closing_off_and_opening_again_restores_every_port():
    # As stored: a workload that was never closed off carries the empty field.
    doc = {**json.loads(json.dumps(APP)), "closed_off": None}
    doc["services"][0]["ports"][0]["hostname"] = "blog.example"
    original = json.loads(json.dumps(doc))
    closeoff.close(doc)
    assert closeoff.is_closed(doc) and doc["closed_off"]
    assert doc["services"][0]["ports"][0]["hostname"] is None
    closeoff.reopen(doc)  # what a person does later, from what was kept
    assert {**doc, "closed_off": None} == original


def test_in_the_app_close_off_is_a_job_that_rolls_back():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        c.headers["x-csrf-token"] = c.get("/api/session").json()["csrf"]
        app = next(w for w in c.get("/api/workloads").json()
                   if w["state"] == "running" and any(p["exposure"] != "internal" for s in w["services"] for p in s["ports"]))  # fmt: skip
        job = c.post(f"/api/workloads/{app['id']}/actions", json={"action": "close"}).json()
        assert job["steps"][0]["action"] == "workload.close" and job["state"] == "awaiting_approval"
        step = rt.registry.get("workload.close")
        assert step.reversible
