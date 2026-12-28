"""Adapter updates of applications whose images are built from source.

The case from the lab: a service ships its own adapter; a new version names another
build commit. It was approved, but its update stayed blocked: "OpsTend does not know the
exact image of localhost/opstend-built/…". A built image has no registry digest; it is
named by the image ID the build produced, and the update makes sure that exact image is
on the application's host (carried there, or built there from the same commit) before it
is tried on a copy of the data.
"""

import asyncio

import pytest
from fastapi.testclient import TestClient

from opstend import actions
from opstend.api.app import build_app
from opstend.builder import image
from opstend.builder.image import BuiltImage
from opstend.config import Config
from opstend.core.models import NodeState
from opstend.runtime import Runtime
from opstend.workloads import backups, redefine, updates
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import Workload
from opstend.workloads.update_ops import NotAsTried, UpdateOps
from test_app_updates import Updating
from test_backups import cluster, puller, sides

REPO = "https://github.com/acme/panel"
OLD_COMMIT = "5c4894836108" + "a" * 28
NEW_COMMIT = "90095bad2b52" + "b" * 28
OLD_ID = "sha256:" + "1" * 64
NEW_ID = "sha256:" + "2" * 64
OTHER_ID = "sha256:" + "3" * 64
DB_DIGEST = "sha256:" + "4" * 64


def panel(version="0.1.1", commit=NEW_COMMIT, image_id=NEW_ID, built=True, db="16.4"):
    """An adapter whose service `panel` is built from source, beside a registry image."""
    name = image.image_name("panel", "panel", commit, None)
    service = {
        "name": "panel",
        "build_context": ".",
        "dockerfile": "Dockerfile",
        "ports": [{"container": 8080, "exposure": "lan"}],
        "volumes": [{"name": "data", "path": "/data"}],
    }
    if built:
        service |= {"image": name, "image_id": image_id}
    return Adapter.model_validate(
        {
            "id": "panel",
            "name": "Panel",
            "version": version,
            "description": "x",
            "status": "approved",
            "services": [service, {"name": "db", "image": f"docker.io/library/postgres:{db}"}],
            "build": {"repository": REPO, "commit": commit, "egress_hosts": ["pypi.org"]},
            "tests": [{"name": "Answers", "service": "panel", "port": 8080, "path": "/"}],
        }
    )


def running() -> Workload:
    """The application as installed from 0.1.0, running."""
    w = panel("0.1.0", OLD_COMMIT, OLD_ID).instantiate("panel", "Panel", {}, {})
    w.state, w.host_id, w.environment = "running", "linux:a", "production"  # type: ignore[assignment]
    w.pins = {"db": f"docker.io/library/postgres@{DB_DIGEST}"}
    return Workload.model_validate(w.model_dump())


# --- the offer ----------------------------------------------------------------------------


def test_a_built_image_is_offered_by_its_image_id_without_a_registry():
    offered = redefine.offer(running(), panel())
    assert offered is not None and not offered.blocked, offered
    new = image.image_name("panel", "panel", NEW_COMMIT, None)
    assert offered.images == {"panel": f"{new}@{NEW_ID}"}
    assert offered.source == {"repository": REPO, "commit": NEW_COMMIT, "services": ["panel"]}
    assert f"Builds panel from source at commit {NEW_COMMIT[:12]} of {REPO}" in offered.changes
    # Another build than the one approved is another offer.
    other = redefine.offer(running(), panel(image_id=OTHER_ID))
    assert other is not None and other.images != offered.images
    assert redefine.unpinned_images(panel()) == ["docker.io/library/postgres:16.4"]


def test_a_version_never_built_is_built_from_its_commit():
    offered = redefine.offer(running(), panel(built=False))
    assert offered is not None and not offered.blocked, offered
    assert offered.images == {"panel": image.image_name("panel", "panel", NEW_COMMIT, None)}
    assert offered.source["commit"] == NEW_COMMIT


def test_a_registry_image_beside_it_still_needs_its_digest():
    newer_db = panel(db="16.5")
    assert redefine.unpinned_images(newer_db) == ["docker.io/library/postgres:16.5"]
    offered = redefine.offer(running(), newer_db)
    assert offered is not None
    assert offered.blocked.startswith(
        "OpsTend does not know the exact image of docker.io/library/postgres:16.5"
    )
    digests = {"docker.io/library/postgres:16.5": DB_DIGEST}
    offered = redefine.offer(running(), newer_db, digests)
    assert offered is not None and not offered.blocked
    assert offered.images["db"] == f"docker.io/library/postgres:16.5@{DB_DIGEST}"


def test_the_step_says_it_builds_from_source_at_the_commit():
    offered = redefine.offer(running(), panel(built=False))
    assert offered is not None
    params = {"workload": "panel", "adapter": "0.1.1", "images": offered.images,
              "source": offered.source}  # fmt: skip
    text = actions._adapter_update_text(params, "Panel")
    assert f"from source at commit {NEW_COMMIT[:12]} of {REPO}" in text


async def test_a_moved_tag_is_not_asked_of_a_registry_for_a_built_image():
    class Asking:
        async def digest(self, ref):
            raise AssertionError(f"asked the registry about {ref}")

    built = f"{image.image_name('panel', 'panel', NEW_COMMIT, None)}@{NEW_ID}"
    assert await updates.moved({"panel": built}, Asking()) == []  # type: ignore[arg-type]


# --- carrying it out ----------------------------------------------------------------------


class Built:
    """Images built from source, as far as an update uses them."""

    def __init__(self, on_host: set[str]):
        self.on_host = on_host  # image IDs that are, or can be carried, on the host
        self.ensured: list[tuple[str, str]] = []
        self.builds: list[tuple[str, str, str | None]] = []
        self.records: dict[str, BuiltImage] = {}

    def get(self, image_id):
        return self.records.get(image_id)

    async def ensure(self, image_id, host_id):
        if image_id not in self.on_host:
            raise RuntimeError("is on no host that can pass it on")
        self.ensured.append((image_id, host_id))

    async def ensure_workload(self, w, host_id):
        for service in w.services:
            if service.image_id:
                await self.ensure(service.image_id, host_id)

    async def build_adapter(self, adapter, host_id, commit=None, version=None):
        self.builds.append((adapter.id, host_id, adapter.build.commit))
        self.on_host.add(OTHER_ID)
        name = image.image_name(adapter.id, "panel", adapter.build.commit, None)
        record = BuiltImage(id=OTHER_ID[7:], image=name, image_id=OTHER_ID, repository=REPO,
                            commit=adapter.build.commit, hosts=[host_id])  # fmt: skip
        self.records[OTHER_ID] = record
        return {"panel": record}


def setup(monkeypatch, on_host):
    from test_backups import operations

    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log: list[str] = []
    store = cluster(
        ("a", "home", NodeState.HEALTHY, False), ("b", "home", NodeState.HEALTHY, False)
    )
    w = running()
    store.put("workload", w.id, w.model_dump(mode="json"))
    source, storage = sides(log)
    source.runner = Updating(log, "a")
    base = operations(log, store, source, storage, puller(log))
    ops = UpdateOps(
        **{
            k: getattr(base, k)
            for k in ("store", "write", "vault", "pull", "side", "restore_checks")
        }
    )
    ops.built = Built(on_host)
    tried: list[Workload] = []
    rehearsal = backups.rehearsal

    def seen(record, snapshot, host_id, way_out=None):
        tried.append(snapshot)
        return rehearsal(record, snapshot, host_id, way_out)

    monkeypatch.setattr(backups, "rehearsal", seen)
    return store, ops, tried


async def test_the_exact_image_approved_is_carried_to_the_host_and_runs(monkeypatch):
    store, ops, tried = setup(monkeypatch, {OLD_ID, NEW_ID})
    found = panel()
    offered = redefine.offer(running(), found)
    assert offered is not None
    result = await ops.update_adapter("panel", found, "0.1.1", offered.images)
    assert result["adapter"] == "0.1.1"
    assert ops.built.builds == [], "nothing is built when the approved image can be had"
    assert (NEW_ID, "linux:a") in ops.built.ensured
    after = Workload.model_validate(store.get("workload", "panel"))
    assert after.adapter_version == "0.1.1" and after.state == "running"
    service = next(s for s in after.services if s.name == "panel")
    assert service.image_id == NEW_ID
    db = next(s for s in after.services if s.name == "db")
    assert db.image == "docker.io/library/postgres:16.4", "the registry image stays as it ran"
    assert tried and next(s for s in tried[0].services if s.name == "panel").image_id == NEW_ID


async def test_an_image_no_host_has_is_built_on_the_applications_host_first(monkeypatch):
    store, ops, tried = setup(monkeypatch, {OLD_ID})
    found = panel()
    offered = redefine.offer(running(), found)
    assert offered is not None
    result = await ops.update_adapter("panel", found, "0.1.1", offered.images)
    assert ops.built.builds == [("panel", "linux:a", NEW_COMMIT)]
    assert result["built"] == {"panel": OTHER_ID}
    after = Workload.model_validate(store.get("workload", "panel"))
    service = next(s for s in after.services if s.name == "panel")
    assert service.image_id == OTHER_ID and after.adapter_version == "0.1.1"
    kept = next(s for s in after.definition["services"] if s["name"] == "panel")
    assert kept["image_id"] == OTHER_ID
    assert next(s for s in tried[0].services if s.name == "panel").image_id == OTHER_ID


async def test_a_version_never_built_is_built_before_it_is_tried(monkeypatch):
    store, ops, _tried = setup(monkeypatch, {OLD_ID})
    found = panel(built=False)
    offered = redefine.offer(running(), found)
    assert offered is not None
    await ops.update_adapter("panel", found, "0.1.1", offered.images)
    assert ops.built.builds == [("panel", "linux:a", NEW_COMMIT)]
    after = Workload.model_validate(store.get("workload", "panel"))
    assert next(s for s in after.services if s.name == "panel").image_id == OTHER_ID


async def test_another_build_than_the_one_approved_is_refused_before_anything_changes(
    monkeypatch,
):
    store, ops, _tried = setup(monkeypatch, {OLD_ID, NEW_ID, OTHER_ID})
    approved = redefine.offer(running(), panel())
    assert approved is not None
    with pytest.raises(RuntimeError, match="other images than the ones approved"):
        await ops.update_adapter("panel", panel(image_id=OTHER_ID), "0.1.1", approved.images)
    assert store.get("workload", "panel")["adapter_version"] == "0.1.0"
    assert ops.built.builds == [] and ops.built.ensured == []


# --- the takeover of what a review tried (#447) -------------------------------------------


async def _trial(monkeypatch):
    """A version never built, tried on a copy as a review tries it."""
    store, ops, _tried = setup(monkeypatch, {OLD_ID})
    found = panel(built=False)
    offered = redefine.offer(running(), found)
    assert offered is not None
    result = await ops.update_adapter("panel", found, "0.1.1", offered.images, only_try=True)
    assert result["tried"] == {"panel": OTHER_ID} and result["basis"]
    assert store.get("workload", "panel")["adapter_version"] == "0.1.0"

    def take_over(new=found):
        offer = redefine.offer(Workload.model_validate(store.get("workload", "panel")), new)
        assert offer is not None
        return ops.update_adapter(
            "panel", new, "0.1.1", offer.images, tried=result["tried"], basis=result["basis"]
        )

    return store, ops, take_over


async def test_the_takeover_installs_the_very_image_the_trial_ran(monkeypatch):
    store, ops, take_over = await _trial(monkeypatch)
    await take_over()
    assert ops.built.builds == [("panel", "linux:a", NEW_COMMIT)], "the trial's build only"
    after = Workload.model_validate(store.get("workload", "panel"))
    service = next(s for s in after.services if s.name == "panel")
    assert after.adapter_version == "0.1.1" and service.image_id == OTHER_ID
    kept = next(s for s in after.definition["services"] if s["name"] == "panel")
    assert kept["image_id"] == OTHER_ID


async def test_a_tried_image_that_is_gone_is_not_built_again(monkeypatch):
    store, ops, take_over = await _trial(monkeypatch)
    before = store.get("workload", "panel")
    ops.built.on_host.discard(OTHER_ID)
    with pytest.raises(NotAsTried, match="not to be had"):
        await take_over()
    assert ops.built.builds == [("panel", "linux:a", NEW_COMMIT)]
    assert store.get("workload", "panel") == before


@pytest.mark.parametrize("changed", ["commit", "settings", "host"])
async def test_what_changed_since_the_trial_is_not_installed(monkeypatch, changed):
    store, ops, take_over = await _trial(monkeypatch)
    new = panel(built=False, commit="f" * 40 if changed == "commit" else NEW_COMMIT)
    doc = store.get("workload", "panel")
    if changed == "settings":
        store.put("workload", "panel", {**doc, "settings": {**doc["settings"], "extra": "1"}})
    elif changed == "host":
        store.put("workload", "panel", {**doc, "host_id": "linux:b"})
    with pytest.raises((NotAsTried, RuntimeError), match=r"changed since the trial|preview"):
        await take_over(new)
    assert store.get("workload", "panel")["adapter_version"] == "0.1.0"
    assert ops.built.builds == [("panel", "linux:a", NEW_COMMIT)]


# --- through the API ----------------------------------------------------------------------


def test_the_update_is_offered_unblocked_through_the_api():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        host = rt.store.list("host")[0]["id"]
        w = running()
        w.host_id = host
        rt.store.put("workload", w.id, w.model_dump(mode="json"))
        rt.store.put("adapter", "panel", panel().model_dump(mode="json"))
        offered = client.get("/api/workloads/panel/updates").json()["adapter"]
        assert offered["version"] == "0.1.1" and offered["current"] == "0.1.0"
        assert offered["blocked"] == "", offered["blocked"]
        job = client.post(
            "/api/workloads/panel/actions", json={"action": "update", "adapter": "0.1.1"}
        ).json()
        step = job["steps"][0]
        assert step["action"] == "workload.update"
        assert step["params"]["source"]["commit"] == NEW_COMMIT
        assert f"from source at commit {NEW_COMMIT[:12]}" in step["effect"]
