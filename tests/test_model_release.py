"""The model table of the engine release that is coming (#655)."""

import hashlib
import json

import httpx
import pytest

from opstend import model_release, model_table
from opstend.config import Config
from opstend.core.jobs import Step
from opstend.runtime import Runtime
from opstend.selfmanage import app_updates
from opstend.workloads.redefine import AdapterUpdate
from opstend.workloads.reviews.model import new_review

IMAGE = "ghcr.io/grethel-labs/inference:"
NEW = "99.0.0"
SHIPPED = model_table.release()


def table(**change):
    first = {**SHIPPED[0], "name": "Changed by the release", **change}
    return json.dumps({"schema": 1, "models": [first, *SHIPPED[1:]]}).encode()


def release(version=NEW, body=None, named=None):
    body = table() if body is None else body
    digest = hashlib.sha256(body).hexdigest()
    sums = f"{'0' * 64}  inference-{named or version}-cpu-amd64.cdx.json\n{digest}  models-table.json\n"
    return {
        "SHA256SUMS": sums.encode(),
        "SHA256SUMS.sigstore.json": b"{}",
        "models-table.json": body,
    }


@pytest.fixture
def published(monkeypatch):
    """What GitHub holds, by version; `verify` stands for the signature check."""
    found: dict[str, dict[str, bytes]] = {}

    def answer(request):
        _, version, name = request.url.path.rsplit("/", 2)
        files = found.get(version.removeprefix("v"))
        if files is None:
            return httpx.Response(404)
        return httpx.Response(200, content=files[name])

    monkeypatch.setattr(model_release, "transport", httpx.MockTransport(answer))
    monkeypatch.setattr(model_release, "verify", lambda data, bundle: None)
    return found


async def fleet(running="1.0.0"):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)

    async def write(command):
        return rt.store.apply(command)

    rt.write = write
    rt.demo = False
    rt.adapter_updates = lambda: []
    model_table.bind(rt.store)
    rt.store.replace_kind("workload", {})
    rt.store.replace_kind("app_update", {})
    engine_runs(rt, running)
    return rt


def engine_runs(rt, version):
    service = {"name": "engine", "image": IMAGE + version}
    rt.store.put("workload", "e", {"id": "e", "services": [service]})


def offered(rt, version=NEW):
    item = {"service": "engine", "candidate": IMAGE + version}
    rt.store.put("app_update", "e", {"id": "e", "items": [item]})


def test_only_images_of_the_model_service_have_a_release():
    assert model_release.engine_version(f"{IMAGE}1.11.1-vulkan@sha256:{'a' * 64}") == "1.11.1"
    assert model_release.engine_version("ghcr.io/grethel-labs/inference-gateway:1.2.3") == "1.2.3"
    assert model_release.engine_version("docker.io/other/inference:1.2.3") is None
    assert model_release.engine_version(IMAGE + "latest") is None


async def test_the_table_of_an_offered_release_is_kept_and_used_only_once_it_runs(published):
    rt = await fleet()
    published[NEW] = release()
    offered(rt)
    first = SHIPPED[0]["id"]
    assert not model_release.covered(rt.store, NEW)
    await model_table.import_suggested(rt)
    assert model_release.covered(rt.store, NEW)
    assert model_table.get(first, rt.store)["name"] != "Changed by the release"
    engine_runs(rt, NEW)
    await model_table.import_suggested(rt)
    assert model_table.get(first, rt.store)["name"] == "Changed by the release"
    assert model_table.table_version(rt.store) == NEW


async def test_an_engine_that_goes_back_gets_the_table_of_before(published):
    rt = await fleet(NEW)
    published[NEW] = release()
    await model_table.import_suggested(rt)
    engine_runs(rt, "1.0.0")
    await model_table.import_suggested(rt)
    assert model_table.get(SHIPPED[0]["id"], rt.store)["name"] == SHIPPED[0]["name"]
    assert not model_release.ahead(rt.store, [IMAGE + "1.0.0"])


async def test_an_entry_a_person_added_stays(published):
    rt = await fleet(NEW)
    mine = {**SHIPPED[0], "name": "Mine", "origin": {"kind": "added", "by": "anna"}}
    rt.store.put(model_table.KIND, mine["id"], mine)
    published[NEW] = release()
    await model_table.import_suggested(rt)
    assert model_table.get(mine["id"], rt.store)["name"] == "Mine"


@pytest.mark.parametrize(
    ("files", "why"),
    [
        (release(named="1.0.0"), "signature"),  # an older release under a newer number
        (release() | {"models-table.json": table(name="swapped")}, "signature"),
        (release(body=b'{"schema": 2, "models": []}'), "form"),
        (release(body=table(sha256="short")), "form"),
        (release(body=b" " * (model_release.LARGEST + 1)), "form"),
    ],
)
async def test_a_table_that_fails_a_check_is_missing(published, files, why):
    rt = await fleet()
    published["98.0.0"] = release("98.0.0")
    published[NEW] = files
    offered(rt, "98.0.0")
    await model_release.sync(rt)
    good = model_release.kept(rt.store)["98.0.0"]
    engine_runs(rt, "98.0.0")
    offered(rt)
    await model_release.sync(rt)
    assert model_release.kept(rt.store) == {"98.0.0": good}, "the good one stays"
    assert json.loads(rt.store.meta(model_release.FAILED))[NEW]["why"] == why


async def test_a_signature_that_does_not_verify_is_refused(published, monkeypatch):
    def refuse(data, bundle):
        raise ValueError("no")

    rt = await fleet()
    published[NEW] = release()
    monkeypatch.setattr(model_release, "verify", refuse)
    offered(rt)
    await model_release.sync(rt)
    assert not model_release.kept(rt.store)
    assert "not signed" in model_release.waiting([IMAGE + NEW])


async def test_a_failed_fetch_is_tried_again_after_a_pause(published):
    rt = await fleet()
    offered(rt)
    await model_release.sync(rt)  # nothing published yet
    assert "no signed model table" in model_release.waiting([IMAGE + NEW])
    published[NEW] = release()
    await model_release.sync(rt)
    assert not model_release.kept(rt.store), "not at once"
    failed = json.loads(rt.store.meta(model_release.FAILED))
    failed[NEW]["at"] = "2020-01-01T00:00:00+00:00"
    await rt.write({"op": "meta", "key": model_release.FAILED, "value": json.dumps(failed)})
    await model_release.sync(rt)
    assert model_release.covered(rt.store, NEW) and not model_release.waiting([IMAGE + NEW])
    assert json.loads(rt.store.meta(model_release.FAILED)) == {}


def app(updates="automatic"):
    return {
        "id": "e", "name": "Engine", "host_id": "h", "state": "running", "updates": updates,
        "services": [{"name": "engine", "image": IMAGE + "1.0.0"}],
    }  # fmt: skip


def news():
    item = {"service": "engine", "current": IMAGE + "1.0.0", "candidate": IMAGE + NEW,
            "kind": "minor"}  # fmt: skip
    return {"id": "e", "items": [item], "checked_at": "2026-01-01T00:00:00+00:00"}


async def test_the_policy_waits_for_the_table_and_says_why(published):
    rt = await fleet()
    name = {"e": "Engine"}.get
    [waits] = app_updates.propose([app()], [news()], name)
    assert waits.steps == [] and "has not fetched" in waits.reason
    [asked] = app_updates.propose([app("ask")], [news()], name)
    assert asked.steps and "has not fetched" in asked.reason, "a person can still approve it"
    published[NEW] = release()
    offered(rt)
    await model_release.sync(rt)
    [goes] = app_updates.propose([app()], [news()], name)
    assert goes.steps and "model table" not in goes.reason


async def test_the_preview_of_an_update_by_hand_says_it(published):
    await fleet()
    assert "has not fetched" in model_release.noted([IMAGE + NEW], "Update Engine")
    assert model_release.noted(["docker.io/library/nginx:1.2.3"], "Update web") == "Update web"


async def test_an_adapter_update_of_the_engine_waits_too(published):
    await fleet()
    offer = AdapterUpdate(version=NEW, current="1.0.0", images={"engine": IMAGE + NEW})
    step = Step(action="workload.update", params={"workload": "e", "images": offer.images})
    item = {"workload": "e", "offer": offer, "steps": [step], "curated": True}
    [waits] = app_updates.propose([app()], [], {"e": "Engine"}.get, [item])
    assert waits.steps == [] and "has not fetched" in waits.reason


async def test_a_passed_review_of_the_engine_is_not_taken_over_without_the_table(published):
    await fleet()
    review = new_review("e", "minor", "1.0.0", NEW, {"engine": IMAGE + NEW})
    review.state = "passed"
    [waits] = app_updates.propose(
        [app("autonomous")], [news()], {"e": "Engine"}.get,
        reviews=[review.model_dump(mode="json")], reviews_ok=True,
    )  # fmt: skip
    assert waits.steps == [] and "has not fetched" in waits.reason


@pytest.mark.parametrize("second", [False, True])
async def test_opstends_own_newer_table_replaces_a_fetched_one(published, monkeypatch, second):
    """OpsTend is updated and ships a newer table than the one it had fetched (#655)."""
    old, own = "99.0.0", "99.1.0"
    rt = await fleet(old)
    published[old] = release(old)
    await model_table.import_suggested(rt)
    first = SHIPPED[0]["id"]
    assert model_table.get(first, rt.store)["name"] == "Changed by the release"
    monkeypatch.setattr(model_release, "shipped", lambda: own)
    if second:
        service = {"name": "engine", "image": IMAGE + own}
        rt.store.put("workload", "f", {"id": "f", "services": [service]})
    assert model_table.effective(rt.store) == ("", SHIPPED), "before anything is pruned"
    await model_table.import_suggested(rt)
    assert model_table.get(first, rt.store)["name"] == SHIPPED[0]["name"]
    assert model_table.table_version(rt.store) == own
    assert not model_release.ahead(rt.store, [IMAGE + own])
    assert model_release.kept(rt.store) == {}
    assert model_table.published() == SHIPPED
    assert model_table.templates() == {m["template"] for m in SHIPPED}
