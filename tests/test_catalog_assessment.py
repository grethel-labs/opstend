from types import SimpleNamespace
from unittest.mock import AsyncMock

from opstend.security import advisories, catalog, images


async def test_catalog_assessment_distinguishes_inventory_from_coverage(monkeypatch):
    bom = {
        "bomFormat": "CycloneDX",
        "components": [
            {"licenses": [{"license": {"id": "Apache-2.0"}}]},
            {"licenses": [{"license": {"name": "unidentified license"}}]},
        ],
    }
    runner = SimpleNamespace()
    monkeypatch.setattr(images, "image_bom", AsyncMock(return_value=(bom, "")))
    inventory = await catalog.assessment(runner, "image@digest", None)
    assert inventory["state"] == "vulnerability_service_unconfigured"
    assert inventory["licenses"] == ["Apache-2.0"]
    assert inventory["components_with_license"] == 1 and inventory["components"] == 2
    report = advisories.Report(
        findings=[{"id": "CVE-0000-1", "severity": {"level": "critical"}}],
        coverage=[advisories.Coverage("Alpine", "none", None, 2)],
    )
    svc = SimpleNamespace(report_bom=AsyncMock(return_value=report))
    evidence = await catalog.assessment(runner, "image@digest", svc)
    assert evidence["state"] == "partial_coverage"
    assert evidence["blocked"] and evidence["findings_total"] == 1
    assert evidence["findings"][0]["cve"] == "CVE-0000-1"
    svc.report_bom.assert_awaited_once_with(bom)


def test_installation_uses_exact_evidence_for_the_current_adapter_and_host():
    import pytest

    from opstend.core.jobs import JobError
    from opstend.core.models import utcnow
    from opstend.core.store import Store
    from opstend.workloads.catalog import load_builtin

    store = Store()
    adapter = load_builtin()["whoami"]
    host = "linux:lab"
    image = adapter.services[0].image + "@sha256:" + "a" * 64
    assessment = "0123456789ab"
    result = {
        "adapter_revision": catalog.adapter_revision(adapter),
        "artifacts": {"web": {"image": image}},
        "checked_at": utcnow().isoformat(),
        "complete": True,
        "blocked": False,
    }

    def save():
        store.put(
            "job",
            assessment,
            {
                "state": "succeeded",
                "steps": [
                    {
                        "action": catalog.ACTION,
                        "params": {"adapter": adapter.id, "host": host},
                        "output": result,
                    }
                ],
            },
        )

    save()
    assert catalog.approved_images(store, adapter, assessment, None) == (host, {"web": image})
    with pytest.raises(JobError, match="current image assessment"):
        catalog.approved_images(store, adapter, assessment, "linux:elsewhere")
    with pytest.raises(JobError, match="current image assessment"):
        updated = adapter.model_copy(update={"version": "new"})
        catalog.approved_images(store, updated, assessment, host)
    result["complete"] = False
    save()
    with pytest.raises(JobError, match="complete vulnerability assessment"):
        catalog.approved_images(store, adapter, assessment, host)
    result["blocked"] = True
    save()
    with pytest.raises(JobError, match="critical or known exploited vulnerability"):
        catalog.approved_images(store, adapter, assessment, host)
