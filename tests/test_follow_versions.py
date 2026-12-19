"""Approved services follow their new releases (opstend.builder.follow): by themselves
when the images are signed by the service's own repository and nothing reaches further,
otherwise after one click of an administrator. Built-in adapters of a project follow its
releases too, until OpsTend ships a version that is at least as new.

The sources are the recorded API shapes of test_published_services.
"""

import pytest
import yaml
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.builder import follow, published
from opstend.builder.published import CatalogSource, Found, ImageCheck
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import pending, redefine
from opstend.workloads.catalog import Adapter, AdapterStatus
from test_published_services import ADAPTER, World, acme, look

OLD_DIGEST = "sha256:" + "c" * 64


@pytest.fixture
def web():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get(
            "/api/session", headers={"accept-language": "en"}
        ).json()["csrf"]
        client.rt = rt
        yield client


def approved(web, version: str = "1.0.0", text: str = ADAPTER) -> None:
    """notes, taken from acme/notes earlier and approved, at an older version."""
    doc = yaml.safe_load(text)
    doc.update(
        version=version,
        status="approved",
        origin="https://github.com/acme/notes",
    )
    doc["services"][0]["image"] = f"ghcr.io/acme/notes:{version}@{OLD_DIGEST}"
    web.rt.store.put("adapter", "notes", Adapter.model_validate(doc).model_dump(mode="json"))
    web.rt.store.put(
        follow.KIND, "notes", {"id": "notes", "repository": "https://github.com/acme/notes"}
    )


def built_in(web, version: str) -> None:
    doc = yaml.safe_load(ADAPTER)
    doc["version"] = version
    doc["services"][0]["image"] = f"ghcr.io/acme/notes:{version}@{OLD_DIGEST}"
    web.rt.catalog["notes"] = Adapter.model_validate(doc)


def operator(web) -> dict[str, str]:
    made = web.post("/api/tokens", json={"name": "ops", "role": "operator", "days": 1})
    assert made.status_code == 201, made.text
    return {"Authorization": f"Bearer {made.json()['token']}"}


def test_an_approved_service_follows_its_signed_newer_release_by_itself(web):
    acme(web)
    approved(web)
    world = World()
    (item,) = look(web, world)["found"]
    assert item["follow"] == {
        "state": "followed",
        "adapter": "notes",
        "current": "1.0.0",
        "automatic": True,
        "reasons": [],
    }
    assert item["in_catalog"] == {"id": "notes", "status": "approved", "pending": False}
    stored = web.rt.store.get("adapter", "notes")
    assert (stored["version"], stored["status"]) == ("2.0.0", "approved")
    assert stored["services"][0]["image"] == f"ghcr.io/acme/notes:2.0.0@{world.image_digest}"
    assert any("replaced the one in use by itself" in n for n in stored["notes"])
    (entry,) = [e for e in web.rt.audit.entries() if e["action"] == "adapter.follow"]
    assert entry["actor"] == "opstend" and entry["target"] == "adapter/notes"
    assert (entry["detail"]["from"], entry["detail"]["to"]) == ("1.0.0", "2.0.0")
    assert entry["detail"]["signatures"] == {"web": "verified"}
    # Looking again changes nothing: the catalog has this version now.
    (again,) = look(web, world)["found"]
    assert again["follow"]["state"] == "current"
    assert len([e for e in web.rt.audit.entries() if e["action"] == "adapter.follow"]) == 1


def test_a_version_that_reaches_further_waits_for_an_administrator(web):
    acme(web)
    approved(web, text=ADAPTER.replace("exposure: lan", "exposure: internal"))
    (item,) = look(web, World())["found"]
    assert item["follow"]["state"] == "waits" and not item["follow"]["automatic"]
    assert [r["text"] for r in item["follow"]["reasons"]] == [
        "Port 8080 of web becomes reachable in your network"
    ]
    assert web.rt.store.get("adapter", "notes")["version"] == "1.0.0", "the old one stays"
    ops = operator(web)
    refused = web.post("/api/catalog/published/approve", json={"key": item["key"]}, headers=ops)
    assert refused.status_code == 403
    # An operator may still take it to try it in a sandbox: it waits beside the approved
    # one (`workloads.pending`); the version in use stays.
    by_operator = web.post("/api/catalog/published/take", json={"key": item["key"]}, headers=ops)
    assert by_operator.status_code == 200, by_operator.text
    assert by_operator.json() == {"saved": "notes", "pending": "2.0.0"}
    assert web.rt.store.get("adapter", "notes")["version"] == "1.0.0"
    assert web.rt.store.get(pending.KIND, "notes")["version"] == "2.0.0"
    taken = web.post("/api/catalog/published/approve", json={"key": item["key"]})
    assert taken.status_code == 200, taken.text
    assert taken.json() == {"saved": "notes"}
    stored = web.rt.store.get("adapter", "notes")
    assert (stored["version"], stored["status"]) == ("2.0.0", "approved")
    assert any("approved by an administrator" in n for n in stored["notes"])
    assert web.rt.store.get(pending.KIND, "notes") is None, "it waits no more"
    assert not [e for e in web.rt.audit.entries() if e["action"] == "adapter.follow"]
    (entry,) = [e for e in web.rt.audit.entries() if e["action"] == "adapter.follow.approve"]
    assert entry["actor"] != "opstend" and entry["detail"]["reasons"]
    shown = web.get("/api/catalog/published").json()["found"][0]
    assert shown["follow"]["state"] == "followed"
    assert shown["in_catalog"] == {"id": "notes", "status": "approved", "pending": False}
    again = web.post("/api/catalog/published/approve", json={"key": item["key"]})
    assert again.status_code == 409
    taken = web.post("/api/catalog/published/take", json={"key": item["key"]})
    assert taken.status_code == 409, "the catalog has it already"
    unknown = web.post("/api/catalog/published/approve", json={"key": "acme/none@0"})
    assert unknown.status_code == 404


def test_an_image_without_a_verified_build_record_waits(web):
    acme(web)
    approved(web)
    world = World()
    world.attestations = 404
    (item,) = look(web, world)["found"]
    assert item["follow"]["state"] == "waits"
    assert [r["text"] for r in item["follow"]["reasons"]] == [
        "web: the image has no verified signed build record."
    ]
    assert web.rt.store.get("adapter", "notes")["version"] == "1.0.0"


def test_following_can_be_switched_off_for_a_source(web):
    body = {"sources": [{"id": "acme", "kind": "github", "owner": "acme", "follow": False}]}
    assert web.put("/api/catalog/sources", json=body).status_code == 200
    assert web.get("/api/catalog/sources").json()["sources"][0]["follow"] is False
    approved(web)
    (item,) = look(web, World())["found"]
    assert item["follow"]["state"] == "waits"
    assert [r["text"] for r in item["follow"]["reasons"]] == [
        "Following new versions is switched off for the source acme."
    ]
    assert web.post("/api/catalog/published/approve", json={"key": item["key"]}).json() == {
        "saved": "notes"
    }
    assert web.rt.store.get("adapter", "notes")["version"] == "2.0.0"


def test_only_a_newer_version_of_the_same_repository_follows(web):
    acme(web)
    approved(web, version="3.0.0")
    (item,) = look(web, World())["found"]
    assert item["follow"] is None, "never down"
    assert web.rt.store.get("adapter", "notes")["version"] == "3.0.0"
    doc = web.rt.store.get("adapter", "notes")
    web.rt.store.put("adapter", "notes", {**doc, "version": "1.0.0", "origin": "https://x.y/z"})
    (item,) = look(web, World())["found"]
    assert item["follow"] is None, "another repository is another service"
    assert web.rt.store.get("adapter", "notes")["version"] == "1.0.0"
    web.rt.store.put("adapter", "notes", {**doc, "version": "1.0.0", "status": "tested"})
    (item,) = look(web, World())["found"]
    assert item["follow"] is None, "only what a person approved follows"


def test_a_built_in_service_follows_its_repository_until_opstend_ships_a_newer_one(web):
    acme(web)
    built_in(web, "1.0.0")
    (item,) = look(web, World())["found"]
    assert item["follow"]["state"] == "followed" and item["follow"]["current"] == "1.0.0"
    assert item["in_catalog"] == {"id": "notes", "status": "approved", "pending": False}
    in_use = web.rt.adapters()["notes"]
    assert (in_use.version, in_use.status) == ("2.0.0", AdapterStatus.APPROVED)
    # A later OpsTend ships 2.0.0 itself: the built-in one is used again, and the followed
    # copy is removed at the next look.
    built_in(web, "2.0.0")
    assert web.rt.adapters()["notes"].status == AdapterStatus.CURATED
    (item,) = look(web, World())["found"]
    assert item["follow"]["state"] == "current"
    assert web.rt.store.get("adapter", "notes") is None
    assert web.rt.store.get(follow.KIND, "notes") is None
    (gone,) = [e for e in web.rt.audit.entries() if e["action"] == "adapter.superseded"]
    assert gone["actor"] == "opstend"
    assert (gone["detail"]["stored"], gone["detail"]["builtin"]) == ("2.0.0", "2.0.0")
    # A stored adapter with a built-in's id that did not follow it stays in use as before.
    web.rt.store.put("adapter", "notes", {**yaml.safe_load(ADAPTER), "version": "1.0.0"})
    assert web.rt.adapters()["notes"].version == "1.0.0"


def test_a_followed_version_reaches_running_applications_as_an_adapter_update():
    old = Adapter.model_validate(
        {**yaml.safe_load(ADAPTER), "version": "1.0.0", "status": "approved"}
    )
    new = Adapter.model_validate({**yaml.safe_load(ADAPTER), "status": "approved"})
    w = old.instantiate("notes", "Notes", {"names": "notes.lan"}, {})
    offered = redefine.offer(w, new)
    assert offered is not None and offered.version == "2.0.0" and not offered.asks


def test_versions_follow_only_upwards_and_only_between_versions_of_one_kind():
    assert follow.newer("2.0.0", "1.9.9") and follow.newer("1.10.0", "1.9.0")
    assert not follow.newer("1.0.0", "1.0.0") and not follow.newer("0.9.0", "1.0.0")
    assert not follow.newer("2.0.0-alpine", "1.0.0") and not follow.newer("latest", "1.0.0")
    assert not follow.newer("2.0.0-rc.1", "1.0.0") and follow.newer("0.2.0", "0.1.9")


def test_judging_needs_the_same_id_and_repository():
    entry = Adapter.model_validate(
        {**yaml.safe_load(ADAPTER), "version": "1.0.0", "status": "curated"}
    )
    item = Found(
        key="acme/notes@x",
        source="acme",
        kind="github",
        adapter="notes",
        name="Notes",
        version="2.0.0",
        repository="https://github.com/acme/notes",
        file="opstend-adapter.yaml",
        file_url="https://github.com/acme/notes",
        sha256="0" * 64,
        images=[
            ImageCheck(
                service="web",
                image="ghcr.io/acme/notes:2.0.0",
                pinned=f"ghcr.io/acme/notes:2.0.0@{OLD_DIGEST}",
                source="acme/notes",
                signature="verified",
            )
        ],
    )
    state, made = follow.judge(item, ADAPTER, {"notes": entry}, True, {})
    assert state is not None and state.state == "followed" and made is not None
    assert made.services[0].image == f"ghcr.io/acme/notes:2.0.0@{OLD_DIGEST}"
    elsewhere = item.model_copy(update={"repository": "https://github.com/other/notes"})
    assert follow.judge(elsewhere, ADAPTER, {"notes": entry}, True, {}) == (None, None)
    foreign = item.model_copy(
        update={"images": [item.images[0].model_copy(update={"source": "other/notes"})]}
    )
    state, made = follow.judge(foreign, ADAPTER, {"notes": entry}, True, {})
    assert state is not None and state.state == "waits" and made is None
    assert "built by another repository (other/notes)" in state.reasons[0].text
    assert published.CatalogSource(id="x", kind="github", owner="acme").follow is True
    assert CatalogSource(id="x", kind="github", owner="acme", follow=False).follow is False


def test_an_adapter_a_model_drafted_from_the_repository_does_not_follow(web):
    """It names the repository as its origin too, but it is not the project's own adapter."""
    acme(web)
    approved(web)
    web.rt.store.delete(follow.KIND, "notes")
    (item,) = look(web, World())["found"]
    assert item["follow"] is None
    assert web.rt.store.get("adapter", "notes")["version"] == "1.0.0"


def test_one_unsigned_image_of_two_keeps_the_version_waiting():
    entry = Adapter.model_validate(
        {**yaml.safe_load(ADAPTER), "version": "1.0.0", "status": "approved",
         "origin": "https://github.com/acme/notes"}
    )  # fmt: skip
    doc = yaml.safe_load(ADAPTER)
    doc["services"].append({"name": "worker", "image": "ghcr.io/acme/worker:2.0.0"})
    text = yaml.safe_dump(doc)
    signed = ImageCheck(
        service="web",
        image="ghcr.io/acme/notes:2.0.0",
        pinned=f"ghcr.io/acme/notes:2.0.0@{OLD_DIGEST}",
        source="acme/notes",
        signature="verified",
    )
    unsigned = signed.model_copy(
        update={"service": "worker", "image": "ghcr.io/acme/worker:2.0.0",
                "pinned": f"ghcr.io/acme/worker:2.0.0@{OLD_DIGEST}", "signature": "unsigned"}
    )  # fmt: skip
    item = Found(
        key="acme/notes@x", source="acme", kind="github", adapter="notes", name="Notes",
        version="2.0.0", repository="https://github.com/acme/notes", file="opstend-adapter.yaml",
        file_url="https://github.com/acme/notes", sha256="0" * 64, images=[signed, unsigned],
    )  # fmt: skip
    entry.services.append(entry.services[0].model_copy(update={"name": "worker"}))
    state, made = follow.judge(item, text, {"notes": entry}, True, {"notes": "acme/notes"})
    assert made is None and state is not None and state.state == "waits"
    assert [r.text for r in state.reasons] == [
        "worker: the image has no verified signed build record."
    ]
