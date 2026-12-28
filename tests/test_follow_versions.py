"""Approved services follow their new releases (opstend.builder.follow): by themselves
when the images are signed by the service's own repository and nothing reaches further,
otherwise after one click of an administrator. Built-in adapters of a project follow its
releases too, until OpsTend ships a version that is at least as new.

The sources are the recorded API shapes of test_published_services.
"""

import hashlib
import time

import httpx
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
from opstend.workloads.registry import Registry
from settings_jobs import settled
from test_published_services import ADAPTER, SIGNER, World, acme, anywhere, look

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
    assert settled(web, web.put("/api/catalog/sources", json=body)).status_code == 200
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
    assert item["follow"]["state"] == "waits", "never by itself"
    assert "cannot be recognised" in item["follow"]["reasons"][0]["text"]
    assert web.rt.store.get("adapter", "notes")["version"] == "1.0.0"
    assert web.rt.store.get(follow.KIND, "notes") is None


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


# -- entries taken before OpsTend noted their repository ---------------------------------

OLD_TEXT = ADAPTER.replace('version: "2.0.0"', 'version: "1.0.0"').replace(
    "image: ghcr.io/acme/notes:2.0.0", f"image: ghcr.io/acme/notes:1.0.0@{OLD_DIGEST}"
)


def taken_before(web, text: str = OLD_TEXT) -> None:
    """notes 1.0.0, taken from acme/notes and approved before `adapter_source` existed."""
    from opstend.builder import draft

    checked = draft.check(
        text, text, set(), "notes", "https://github.com/acme/notes", by_person=True,
        published=True,
    )  # fmt: skip
    assert checked.adapter is not None, checked.problems
    doc = checked.adapter.model_dump(mode="json")
    doc.update(status="approved", origin="https://github.com/acme/notes", notes=["Taken from"])
    web.rt.store.put("adapter", "notes", doc)


def with_old_release(world: World, text: str = OLD_TEXT):
    """The world, plus the release v1.0.0 with its own adapter file."""
    old = text.encode()
    url = "https://github.com/acme/notes/releases/download/v1.0.0/opstend-adapter.yaml"

    def serve(request):
        host, path = request.url.host, request.url.path
        if host == "api.github.com" and path == "/repos/acme/notes/releases/tags/v1.0.0":
            assets = [{"name": "opstend-adapter.yaml", "size": len(old),
                       "browser_download_url": url}]  # fmt: skip
            return httpx.Response(200, json={"tag_name": "v1.0.0", "assets": assets})
        if host == "api.github.com" and path == "/repos/acme/notes/commits/v1.0.0":
            return httpx.Response(200, json={"sha": "d" * 40})
        if (
            host == "github.com"
            and path == "/acme/notes/releases/download/v1.0.0/opstend-adapter.yaml"
        ):
            return httpx.Response(
                302, headers={"location": "https://release-assets.githubusercontent.com/asset/old"}
            )
        if host == "release-assets.githubusercontent.com" and path == "/asset/old":
            return httpx.Response(200, content=old)
        return world(request)

    return serve


def look_old(web, world: World, text: str = OLD_TEXT) -> dict:
    serve = with_old_release(world, text)
    transport = httpx.MockTransport(serve)
    web.rt.published = published.Finder(
        transport,
        Registry(transport, allowed=anywhere),
        lambda _b, _r: (SIGNER, {"subject": [{"digest": {"sha256": world.image_digest[7:]}}]}),
    )
    assert web.post("/api/catalog/published/look").json() == {"looking": True}
    for _ in range(200):
        found = web.get("/api/catalog/published").json()
        if not found["looking"]:
            return found
        time.sleep(0.02)
    raise AssertionError("looking did not end")


def test_an_entry_taken_before_is_recognised_by_its_own_release_and_follows(web):
    acme(web)
    taken_before(web)
    world = World()
    (item,) = look_old(web, world)["found"]
    assert item["follow"]["state"] == "followed", item["follow"]
    assert web.rt.store.get(follow.KIND, "notes")["repository"] == "https://github.com/acme/notes"
    (noted,) = [e for e in web.rt.audit.entries() if e["action"] == "adapter.source"]
    assert noted["actor"] == "opstend"
    assert noted["detail"]["release"] == "v1.0.0"
    assert noted["detail"]["sha256"] == hashlib.sha256(OLD_TEXT.encode()).hexdigest()
    assert web.rt.store.get("adapter", "notes")["version"] == "2.0.0"


def test_an_entry_that_differs_from_its_release_is_not_recognised(web):
    acme(web)
    taken_before(web, OLD_TEXT.replace("Keeps notes.", "Keeps other notes."))
    (item,) = look_old(web, World())["found"]
    assert item["follow"]["state"] == "waits"
    (reason,) = item["follow"]["reasons"]
    assert "differs from the file the release publishes" in reason["text"]
    assert "take it again" in reason["text"]
    assert web.rt.store.get(follow.KIND, "notes") is None
    assert web.rt.store.get("adapter", "notes")["version"] == "1.0.0"
    # An administrator may still approve the new version; then it is noted.
    assert web.post("/api/catalog/published/approve", json={"key": item["key"]}).json() == {
        "saved": "notes"
    }
    assert web.rt.store.get(follow.KIND, "notes") is not None


def test_an_entry_with_other_image_digests_is_not_recognised(web):
    acme(web)
    taken_before(web, OLD_TEXT.replace(OLD_DIGEST, "sha256:" + "e" * 64))
    (item,) = look_old(web, World())["found"]
    assert "images are not the ones" in item["follow"]["reasons"][0]["text"]


def test_an_entry_a_model_drafted_is_not_recognised(web):
    acme(web)
    taken_before(web)
    web.rt.store.put("adapter_build", "b1", {"id": "b1", "adapter_id": "notes"})
    (item,) = look_old(web, World())["found"]
    assert item["follow"]["state"] == "waits"
    assert "a model drafted" in item["follow"]["reasons"][0]["text"]
    assert web.rt.store.get(follow.KIND, "notes") is None


def test_an_entry_at_the_found_version_is_recognised_from_the_found_file(web):
    acme(web)
    world = World()
    text = ADAPTER.replace(
        "image: ghcr.io/acme/notes:2.0.0", f"image: ghcr.io/acme/notes:2.0.0@{world.image_digest}"
    )
    world.adapter = text.encode()
    world.asset_digest = "sha256:" + hashlib.sha256(world.adapter).hexdigest()
    taken_before(web, text)
    (item,) = look_old(web, world)["found"]
    assert item["follow"]["state"] == "current"
    assert web.rt.store.get(follow.KIND, "notes") is not None


def test_what_waits_is_read_for_the_applications_page(web):
    acme(web)
    approved(web, text=ADAPTER.replace("exposure: lan", "exposure: internal"))
    look(web, World())
    waits = follow.waiting(web.rt.store, "notes")
    assert waits is not None and (waits["version"], waits["status"]) == ("2.0.0", "waits")
    (item,) = web.get("/api/catalog/published").json()["found"]
    assert waits["key"] == item["key"]
    look(web, World())
    assert follow.waiting(web.rt.store, "notes")["key"] == item["key"], "stable while it waits"
    assert [r.text for r in waits["reasons"]] == [
        "Port 8080 of web becomes reachable in your network"
    ]
    assert follow.waiting(web.rt.store, "other") is None


# -- what the version in use has already -------------------------------------------------

PUBLIC = ADAPTER.replace("exposure: lan", "exposure: public")


def test_a_rule_the_built_in_version_breaks_already_does_not_stop_following(web):
    """inference-gateway publishes a port to the internet, as its built-in version does: a
    rule for found adapters must not keep the most important built-in service back."""
    acme(web)
    doc = yaml.safe_load(PUBLIC)
    doc["version"] = "1.0.0"
    web.rt.catalog["notes"] = Adapter.model_validate(doc)
    world = World(PUBLIC)
    (item,) = look(web, world)["found"]
    assert item["problems"] == []
    assert any("already so in the version in use" in n["text"] for n in item["notes"])
    assert item["follow"]["state"] == "followed", item["follow"]
    assert web.rt.adapters()["notes"].version == "2.0.0"


def test_a_rule_broken_anew_still_keeps_the_version_out(web):
    acme(web)
    built_in(web, "1.0.0")  # its port is reachable in the network only
    (item,) = look(web, World(PUBLIC))["found"]
    assert item["follow"] is None
    assert [p["text"] for p in item["problems"]] == [
        "web: an adapter cannot publish to the internet; use lan or internal"
    ]
    assert web.rt.adapters()["notes"].version == "1.0.0"


def test_a_known_problem_is_forgiven_only_with_verified_signatures(web):
    acme(web)
    doc = yaml.safe_load(PUBLIC)
    doc["version"] = "1.0.0"
    web.rt.catalog["notes"] = Adapter.model_validate(doc)
    world = World(PUBLIC)
    world.attestations = 404
    (item,) = look(web, world)["found"]
    assert item["follow"] is None and item["problems"]
    assert web.rt.adapters()["notes"].version == "1.0.0"


def test_a_new_service_keeps_every_rule():
    """Without an entry it is a version of, nothing is forgiven."""
    assert follow.known_problems(None, "https://github.com/acme/notes") == set()


# -- trying a waiting version of a service that reaches the internet -------------------------


def waiting_public(web, new: str = PUBLIC) -> dict:
    """The built-in version publishes a port to the internet, following is off."""
    acme(web)
    doc = yaml.safe_load(PUBLIC)
    doc["version"] = "1.0.0"
    web.rt.catalog["notes"] = Adapter.model_validate(doc)
    body = {"sources": [{"id": "acme", "kind": "github", "owner": "acme", "follow": False}]}
    assert settled(web, web.put("/api/catalog/sources", json=body)).status_code == 200
    (item,) = look(web, World(new))["found"]
    assert item["follow"]["state"] == "waits", item
    return item


def test_a_waiting_version_with_what_the_one_in_use_has_can_be_tried(web):
    item = waiting_public(web)
    tried = web.post(
        "/api/catalog/published/take", json={"key": item["key"]}, headers=operator(web)
    )
    assert tried.status_code == 200, tried.text
    assert web.rt.adapters()["notes"].version == "1.0.0", "the one in use stays"


def test_a_waiting_version_that_publishes_something_new_is_not_tried(web):
    more = PUBLIC.replace(
        "exposure: public}", "exposure: public}, {container: 9999, exposure: public}", 1
    )
    assert more != PUBLIC
    item = waiting_public(web, more)
    refused = web.post("/api/catalog/published/take", json={"key": item["key"]})
    assert refused.status_code == 409 and "cannot publish" in refused.json()["detail"]
