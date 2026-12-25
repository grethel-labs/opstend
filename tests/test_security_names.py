"""`GET /api/security` names every target as the rest of the app does (#824)."""

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.models import Finding, FindingKind, Severity
from opstend.runtime import Runtime


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        c.get("/api/session", headers={"accept-language": "en"})
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def put(rt, target, key, resolved=False):
    f = Finding(
        id=key,
        target=target,
        kind=FindingKind.HARDENING,
        severity=Severity.LOW,
        title=key,
        resolved_at="2026-01-02T00:00:00Z" if resolved else None,
    )
    rt.store.put("finding", key, f.model_dump(mode="json"))


def test_every_target_is_named_and_a_gone_one_is_not(client):
    rt = client.rt
    workload = rt.store.list("workload")[0]
    host = next(h for h in rt.fleet().hosts() if h.id.startswith("linux:"))
    put(rt, f"workload/{workload['id']}", "n-app")
    put(rt, host.id, "n-host")
    put(rt, "opstend/1.2.3", "n-release")
    put(rt, "system/vulnerability-data", "n-data")
    put(rt, "scanner/trivy", "n-scanner")
    put(rt, "workload/gone", "n-gone")
    put(rt, "linux:gone", "n-gone-host", resolved=True)

    data = client.get("/api/security").json()

    names = data["names"]
    assert names[f"workload/{workload['id']}"] == workload["name"]
    assert names[host.id] == host.name
    assert names["opstend/1.2.3"] == "OpsTend 1.2.3"
    assert names["system/vulnerability-data"] == "Vulnerability data"
    assert names["scanner/trivy"] == "Vulnerability scanner"
    assert "workload/gone" not in names
    assert "linux:gone" not in names
    # Every other target of the demo's findings has a name.
    shown = {f["target"] for f in data["findings"] + data["resolved"]}
    assert shown - set(names) == {"workload/gone", "linux:gone"}
