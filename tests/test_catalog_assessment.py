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
