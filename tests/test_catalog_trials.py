import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from opstend.builder import catalog_trials, trial
from opstend.core.jobs import Context, Job, JobError
from opstend.core.models import Host, Platform, Resources, utcnow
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
    async def run(w, secrets, _, dns=()):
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


async def test_a_trial_on_a_host_behind_the_directory_names_its_dns_servers(catalog, monkeypatch):
    from opstend import directory, directory_resolver

    catalog.store.put("node", "node-lab", {"id": "node-lab", "host_id": "linux:lab"})
    catalog.store.put(
        directory.KIND,
        directory_resolver.APPLIED,
        {directory_resolver.CONTAINERS: {"node-lab": ["192.0.2.53"]}},
    )
    seen = {}

    async def run(w, secrets, _runner, dns=()):
        seen["dns"] = list(dns)
        return trial.Outcome(ok=True, checks=[{"name": c["name"], "ok": True} for c in w.tests])

    monkeypatch.setattr(catalog.registry, "digest", AsyncMock(return_value="sha256:" + "a" * 64))
    monkeypatch.setattr(trial, "run", run)
    job = Job(title="Trial", category="deploy", target="adapter/whoami")
    params = catalog.step("whoami", "linux:lab").params
    await catalog.run(params, Context(job, catalog.store, lambda _: None))
    assert seen["dns"] == ["192.0.2.53"]


async def test_the_trial_s_networks_carry_the_dns_servers(monkeypatch):
    plans = []

    async def execute(plan, runner, vault):
        plans.append(plan)
        raise RuntimeError("stop after the plan")

    monkeypatch.setattr(trial.manager, "execute", execute)
    monkeypatch.setattr(trial, "discard", AsyncMock())
    monkeypatch.setattr(trial, "failed", AsyncMock(return_value=trial.Outcome(ok=False)))
    adapter = load_builtin()["whoami"]
    w, secrets = trial.trial_workload(adapter, "trial-x")
    await trial.run(w, secrets, SimpleNamespace(), dns=["192.0.2.53"])
    created = [c.argv for c in plans[0] if c.argv[:3] == ["podman", "network", "create"]]
    assert created and all("--dns" in argv for argv in created)


async def test_an_ended_trial_is_cleaned_up_at_once(catalog, monkeypatch):
    """Ending a job starts no new command of it, so the trial leaves its removal to the
    next round, which must not wait half an hour (#881)."""

    async def run(w, secrets, _, dns=()):
        raise asyncio.CancelledError

    monkeypatch.setattr(trial, "run", run)
    monkeypatch.setattr(catalog.registry, "digest", AsyncMock(return_value="sha256:" + "a" * 64))
    job = Job(title="Trial", category="deploy", target="adapter/whoami")
    params = catalog.step("whoami", "linux:lab").params
    with pytest.raises(asyncio.CancelledError):
        await catalog.run(params, Context(job, catalog.store, lambda _: None))
    [doc] = catalog.store.list(catalog_trials.KIND)
    record = catalog_trials.Cleanup.model_validate(doc)
    assert record.after <= utcnow()
