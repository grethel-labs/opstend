from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from opstend.builder import catalog_trials, trial
from opstend.core.jobs import Context, Job, JobError
from opstend.core.models import Host, Platform, Resources
from opstend.core.store import Store
from opstend.deploy.spec import Exposure
from opstend.workloads.catalog import AdapterStatus, load_builtin
from opstend.workloads.models import Egress, Environment


@pytest.fixture
def catalog(tmp_path):
    store = Store(tmp_path / "state.db")
    host = Host(
        id="linux:lab",
        name="Lab",
        platform=Platform.LINUX,
        address="10.0.0.4",
        capacity=Resources(cpu_cores=12, memory_mb=16384, disk_gb=250),
        tags=["arch=amd64"],
    )
    runner = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(code=1)))

    async def write(command):
        if command["op"] == "put":
            store.put(command["kind"], command["id"], command["data"])
        else:
            store.delete(command["kind"], command["id"])

    return catalog_trials.CatalogTrials(
        store, load_builtin, lambda: [host], lambda _: runner, write
    )


async def test_trial_pins_images_records_cleanup_and_reports_checks(catalog, monkeypatch):
    async def run(w, secrets, _):
        assert catalog.store.get(catalog_trials.KIND, w.id)
        assert w.environment == Environment.SANDBOX
        assert w.network.egress == Egress.NONE and not w.network.lan
        assert not any([w.devices, w.connections, w.address])
        assert all(p.exposure == Exposure.INTERNAL for service in w.services for p in service.ports)
        assert all(
            value not in str(catalog.store.list(catalog_trials.KIND)) for value in secrets.values()
        )
        return trial.Outcome(
            ok=True,
            checks=[{"name": check["name"], "ok": True} for check in w.tests],
            logs={"web": "application log that must not be in the job"},
        )

    image_digest = "sha256:" + "a" * 64
    monkeypatch.setattr(catalog.registry, "digest", AsyncMock(return_value=image_digest))
    monkeypatch.setattr(trial, "run", run)
    job = Job(title="Trial", category="deploy", target="adapter/whoami")
    params = catalog.step("whoami", "linux:lab").params
    assert "Lab" in catalog.describe(params)
    result = await catalog.run(params, Context(job, catalog.store, lambda _: None))
    assert result["passed"] and result["architecture"] == "amd64"
    assert result["images"]["web"].endswith(f"@{image_digest}")
    assert "application log" not in result["output"]
    assert not catalog.store.list(catalog_trials.KIND)


async def test_preview_refuses_unapproved_catalog_adapters(catalog):
    wanted = load_builtin()["whoami"].model_copy(update={"status": AdapterStatus.DRAFT})
    catalog.adapters = lambda: {wanted.id: wanted}
    with pytest.raises(JobError, match="curated or approved"):
        catalog.describe(catalog.step(wanted.id, "linux:lab").params)
