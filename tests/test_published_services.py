"""Services projects publish for OpsTend: found in the sources a person chose, read as
untrusted data, pinned and signature-checked, and taken into the catalog only as drafts.

GitHub, the release download hosts and the registry are recorded API shapes
(httpx.MockTransport). The live path against GitHub, ghcr.io and Docker Hub is described in
the pull request that added this; Sigstore's own verification is replaced by `verify` here.
"""

import hashlib
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.builder import published
from opstend.builder.published import CatalogSource, Finder, Sources
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads.catalog import Adapter
from opstend.workloads.registry import Registry
from settings_jobs import settled

COMMIT = "a" * 40
OTHER_COMMIT = "b" * 40
SIGNER = "https://github.com/acme/notes/.github/workflows/release.yml@refs/tags/v2.0.0"
TOKEN = "ghp_" + "x" * 36

ADAPTER = """\
# yaml-language-server: $schema=./adapter.schema.json
id: notes
name: Notes
version: "2.0.0"
description: Keeps notes.
category: office
homepage: https://github.com/acme/notes
services:
  - name: web
    image: ghcr.io/acme/notes:2.0.0
    ports: [{container: 8080, exposure: lan}]
    health: {kind: http, path: /, port: 8080}
    cpus: 6
    memory_mb: 12000
settings:
  - {name: names, label: Address clients use, type: string, required: true, env: NAMES}
resources: {cpus: 6, memory_mb: 12000, storage_gb: 5}
tests:
  - {name: Web answers, service: web, port: 8080, path: /}
"""


def digest_of(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class World:
    """GitHub, its release downloads and a registry, as far as looking uses them."""

    def __init__(self, adapter: str = ADAPTER) -> None:
        self.adapter = adapter.encode()
        self.asset_digest = digest_of(self.adapter)
        self.assets = True
        # Releases besides v2.0.0 (with the adapter): what GitHub lists, newest first.
        self.others: list[dict] = [
            {"tag_name": "v9.0.0", "draft": True},
            {"tag_name": "v2.1.0-rc.1", "prerelease": True},
        ]
        self.older: list[dict] = [{"tag_name": "v1.0.0"}, {"tag_name": "nightly"}]
        self.attestations: int = 200
        self.redirect_to = "https://release-assets.githubusercontent.com/asset/1"
        self.labels = {
            "org.opencontainers.image.source": "https://github.com/acme/notes",
            "org.opencontainers.image.revision": OTHER_COMMIT,
            "opstend.adapter": "deploy/opstend.yaml",
        }
        self.config = b""
        self.manifest = b""
        self.calls: list[httpx.Request] = []
        self._build_image()

    def _build_image(self) -> None:
        self.config = json.dumps({"config": {"Labels": self.labels}}).encode()
        self.manifest = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "config": {"digest": digest_of(self.config)},
                "layers": [],
            }
        ).encode()

    @property
    def image_digest(self) -> str:
        return digest_of(self.manifest)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        host, path = request.url.host, request.url.path
        if host == "api.github.com":
            return self.github(request, path)
        if (
            host == "github.com"
            and path == "/acme/notes/releases/download/v2.0.0/opstend-adapter.yaml"
        ):
            return httpx.Response(302, headers={"location": self.redirect_to})
        if host == "release-assets.githubusercontent.com":
            return httpx.Response(200, content=self.adapter)
        if host == "raw.githubusercontent.com":
            if path in (
                f"/acme/notes/{COMMIT}/integration/opstend/adapter.yaml",
                f"/acme/notes/{OTHER_COMMIT}/deploy/opstend.yaml",
            ):
                return httpx.Response(200, content=self.adapter)
            return httpx.Response(404)
        if host == "ghcr.io":
            return self.registry(request, path)
        return httpx.Response(599)

    def github(self, request: httpx.Request, path: str) -> httpx.Response:
        if path == "/search/repositories":
            assert request.url.params["q"] == "topic:opstend-service user:acme archived:false"
            items = [
                {"full_name": "acme/notes"},
                {"full_name": "acme/empty"},
                {"full_name": "stranger/notes"},
                {"full_name": "acme/../evil"},
                {"full_name": "acme/secret", "private": True},
            ]
            return httpx.Response(200, json={"items": items})
        if path == "/repos/acme/notes/releases":
            assert int(request.url.params["per_page"]) <= 30
            # The shared release action of grethel-labs marks 0.x and other releases as
            # pre-releases; only the version string counts.
            ours = {"tag_name": "v2.0.0", "prerelease": True, "assets": self.assets_listed()}
            return httpx.Response(200, json=[*self.others, ours, *self.older])
        if path == "/repos/acme/empty/releases":
            return httpx.Response(200, json=[])
        return self.other_paths(request, path)

    def assets_listed(self) -> list[dict]:
        if not self.assets:
            return []
        return [
            {
                "name": "opstend-adapter.yaml",
                "size": len(self.adapter),
                "digest": self.asset_digest,
                "browser_download_url": "https://github.com/acme/notes/releases/download/v2.0.0/opstend-adapter.yaml",
            },
            {"name": "notes.cdx.json", "size": 10, "browser_download_url": "x"},
        ]

    def other_paths(self, request: httpx.Request, path: str) -> httpx.Response:
        if path == "/repos/acme/notes/commits/v2.0.0":
            return httpx.Response(200, json={"sha": COMMIT})
        if path == "/repos/acme/notes/contents/integration/opstend":
            assert request.url.params["ref"] == COMMIT, "the release's commit, never a branch"
            return httpx.Response(
                200,
                json=[
                    {"type": "file", "path": "integration/opstend/adapter.yaml", "size": 900},
                    {"type": "file", "path": "integration/opstend/README.md", "size": 90},
                    {"type": "dir", "path": "integration/opstend/more"},
                ],
            )
        if path == f"/repos/acme/notes/attestations/{self.image_digest}":
            if self.attestations != 200:
                return httpx.Response(self.attestations)
            return httpx.Response(200, json={"attestations": [{"bundle": {"fake": True}}]})
        return httpx.Response(404)

    def registry(self, request: httpx.Request, path: str) -> httpx.Response:
        assert (
            "authorization" not in request.headers or "ghp_" not in request.headers["authorization"]
        )
        if path == "/v2/acme/notes/tags/list":
            return httpx.Response(200, json={"tags": ["1.0.0", "2.0.0", "latest", "sha256-x.sig"]})
        if path in (
            "/v2/acme/notes/manifests/2.0.0",
            f"/v2/acme/notes/manifests/{self.image_digest}",
        ):
            headers = {"docker-content-digest": self.image_digest}
            if request.method == "HEAD":
                return httpx.Response(200, headers=headers)
            return httpx.Response(200, headers=headers, content=self.manifest)
        if path == f"/v2/acme/notes/blobs/{digest_of(self.config)}":
            return httpx.Response(200, content=self.config)
        return httpx.Response(404)


async def anywhere(_host: str) -> bool:
    return True


def finder(world: World, verify=None) -> Finder:
    transport = httpx.MockTransport(world)
    return Finder(
        transport,
        Registry(transport, allowed=anywhere),
        verify
        or (
            lambda _bundle, _repo: (
                SIGNER,
                {"subject": [{"digest": {"sha256": world.image_digest[7:]}}]},
            )
        ),
    )


ACME = Sources(sources=[CatalogSource(id="acme", kind="github", owner="acme")])


async def test_a_github_release_is_found_pinned_and_its_signature_verified():
    world = World()
    report = await finder(world).look(ACME, {"acme": TOKEN}, {})
    (item,) = report.found
    assert (item.adapter, item.version, item.release, item.commit) == (
        "notes",
        "2.0.0",
        "v2.0.0",
        COMMIT,
    )
    assert item.file == "opstend-adapter.yaml" and item.sha256 == world.asset_digest[7:]
    assert item.problems == [], [p.text for p in item.problems]
    (image,) = item.images
    assert image.pinned == f"ghcr.io/acme/notes:2.0.0@{world.image_digest}"
    assert image.signature == "verified" and image.signer == SIGNER
    assert [(g.subject, g.text) for g in report.gaps] == [("acme/empty", "It has no release yet.")]
    # Only the organisation's own public repositories, and the token only to GitHub's API.
    assert not any("stranger" in str(c.url) or "evil" in str(c.url) for c in world.calls)
    for call in world.calls:
        sent = call.headers.get("authorization", "")
        assert (TOKEN in sent) == (call.url.host == "api.github.com"), call.url


async def test_only_pre_releases_by_their_version_string_count_as_none():
    """`v2.1.0-rc.1` is a pre-release by its name, `v9.0.0` a draft: neither is read. A
    release GitHub marks as pre-release but whose version has no suffix counts."""
    world = World()
    world.others = [{"tag_name": "v2.1.0-rc.1"}, {"tag_name": "v3.0.0-beta", "prerelease": False}]
    world.older = []
    report = await finder(world).look(ACME, {}, {})
    assert [i.release for i in report.found] == ["v2.0.0"]
    world.others, world.assets = [], True
    world.older = [{"tag_name": "v2.0.1-rc.1"}]
    report = await finder(world).look(ACME, {}, {})
    assert [i.release for i in report.found] == ["v2.0.0"]


async def test_a_repository_with_only_pre_releases_has_no_release():
    world = World()
    world.others = []
    world.older = []
    world.assets = False

    def only_candidates(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/acme/notes/releases":
            return httpx.Response(200, json=[{"tag_name": "v2.0.0-rc.1"}])
        return world(request)

    transport = httpx.MockTransport(only_candidates)
    report = await Finder(transport, Registry(transport, allowed=anywhere)).look(ACME, {}, {})
    assert report.found == []
    assert ("acme/notes", "It has no release yet.") in [(g.subject, g.text) for g in report.gaps]


async def test_without_release_files_the_adapter_is_read_at_the_release_commit():
    world = World()
    world.assets = False
    report = await finder(world).look(ACME, {}, {})
    (item,) = report.found
    assert item.file == "integration/opstend/adapter.yaml" and item.commit == COMMIT
    assert item.file_url.startswith(f"https://github.com/acme/notes/blob/{COMMIT}/")
    assert not any(c.url.host == "github.com" for c in world.calls)


async def test_a_release_file_that_does_not_match_its_checksum_is_not_offered():
    world = World()
    world.asset_digest = "sha256:" + "0" * 64
    report = await finder(world).look(ACME, {}, {})
    assert report.found == []
    assert any("checksum" in g.text for g in report.gaps)


async def test_a_download_redirected_elsewhere_is_refused():
    world = World()
    world.redirect_to = "https://192.168.1.10/adapter.yaml"
    report = await finder(world).look(ACME, {}, {})
    assert report.found == []
    assert any("192.168.1.10" in g.text for g in report.gaps)
    assert not any(c.url.host == "192.168.1.10" for c in world.calls)


async def test_an_oversized_file_is_not_read():
    world = World(ADAPTER + "#" * (published.MAX_FILE + 10))
    report = await finder(world).look(ACME, {}, {})
    assert report.found == [] and any("too large" in g.text for g in report.gaps)


async def test_a_later_version_than_the_built_in_one_is_marked_newer():
    shipped = {
        "notes": Adapter(id="notes", name="Notes", version="1.4.0", description="x", services=[])
    }
    (item,) = (await finder(World()).look(ACME, {}, shipped)).found
    assert item.builtin_version == "1.4.0" and item.newer
    same = {"notes": shipped["notes"].model_copy(update={"version": "2.0.0"})}
    (item,) = (await finder(World()).look(ACME, {}, same)).found
    assert not item.newer


@pytest.mark.parametrize(
    "change, word",
    [
        (("exposure: lan", "exposure: public"), "internet"),
        (("tests:", "network: {egress: internet}\ntests:"), "internet"),
        (("ghcr.io/acme/notes:2.0.0", "192.168.1.5/notes:2.0.0"), "public registry"),
        (("    image: ghcr.io/acme/notes:2.0.0\n", "    build_context: .\n"), "image"),
        (("id: notes\n", "id: Notes!\n"), "adapter id"),
    ],
)
async def test_unsafe_adapters_are_found_with_their_problems_and_never_pinned(change, word):
    world = World(ADAPTER.replace(*change))
    report = await finder(world).look(ACME, {}, {})
    (item,) = report.found
    assert item.problems and word in " ".join(p.text for p in item.problems).lower()
    assert item.images == []
    assert not any(c.url.host == "ghcr.io" for c in world.calls)


async def test_signatures_that_are_missing_or_do_not_verify_are_said_so():
    world = World()
    world.attestations = 404
    (item,) = (await finder(world).look(ACME, {}, {})).found
    assert item.images[0].signature == "unsigned" and item.images[0].pinned

    def refuse(_bundle, _repo):
        raise ValueError("certificate does not match")

    (item,) = (await finder(World(), refuse).look(ACME, {}, {})).found
    assert item.images[0].signature == "failed" and "certificate" in item.images[0].detail

    def elsewhere(_bundle, _repo):
        return SIGNER, {"subject": [{"digest": {"sha256": "f" * 64}}]}

    (item,) = (await finder(World(), elsewhere).look(ACME, {}, {})).found
    assert item.images[0].signature == "failed", "a record about another image proves nothing"

    def missing(_bundle, _repo):
        raise ImportError("sigstore")

    (item,) = (await finder(World(), missing).look(ACME, {}, {})).found
    assert item.images[0].signature == "not_checked" and "sigstore" in item.images[0].detail


async def test_an_image_points_at_its_adapter_with_labels():
    world = World()
    sources = Sources(
        sources=[CatalogSource(id="images", kind="registry", images=["ghcr.io/acme/notes"])]
    )
    (item,) = (await finder(world).look(sources, {}, {})).found
    assert item.file == "deploy/opstend.yaml" and item.commit == OTHER_COMMIT
    assert item.release == "2.0.0", "the newest version tag, not latest"
    assert any("Found through the image ghcr.io/acme/notes:2.0.0" in n.text for n in item.notes)
    world.labels = {"org.opencontainers.image.source": "https://github.com/acme/notes"}
    world._build_image()
    report = await finder(world).look(sources, {}, {})
    assert report.found == [] and "commit" in report.gaps[0].text


def test_sources_are_checked_before_they_are_kept():
    for bad in (
        {"id": "x", "kind": "github", "owner": "-acme"},
        {"id": "x", "kind": "github", "owner": "acme", "topic": "Not A Topic"},
        {"id": "x", "kind": "registry", "images": ["ghcr.io/acme/notes:1.0"]},
        {"id": "x", "kind": "registry", "images": ["10.0.0.5/acme/notes"]},
        {"id": "x", "kind": "registry", "images": []},
        {"id": "x", "kind": "docker-hub", "owner": "Acme"},
        {"id": "X", "kind": "github", "owner": "acme"},
    ):
        with pytest.raises(ValueError):
            CatalogSource.model_validate(bad)
    with pytest.raises(ValueError):
        Sources.model_validate({"sources": [{"id": "a", "kind": "github", "owner": "a"}] * 2})
    hub = CatalogSource(id="hub", kind="docker-hub", owner="acme", images=["ghcr.io/a/b"])
    assert hub.images == [] and hub.secret_id is None
    assert published.default_sources().sources[0].owner == "grethel-labs"


# -- API ---------------------------------------------------------------------------------


@pytest.fixture
def web():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get(
            "/api/session", headers={"accept-language": "en"}
        ).json()["csrf"]
        client.rt = rt
        yield client


def look(web, world: World) -> dict:
    web.rt.published = finder(world)
    assert web.post("/api/catalog/published/look").json() == {"looking": True}
    for _ in range(200):
        found = web.get("/api/catalog/published").json()
        if not found["looking"]:
            return found
        time.sleep(0.02)
    raise AssertionError("looking did not end")


def acme(web, token: str | None = None) -> None:
    body = {"sources": [{"id": "acme", "kind": "github", "owner": "acme"}]}
    if token:
        body["tokens"] = {"acme": token}
    answer = settled(web, web.put("/api/catalog/sources", json=body))
    assert answer.status_code == 200, answer.text


def test_sources_start_with_grethel_labs_and_never_show_a_token(web):
    shown = web.get("/api/catalog/sources").json()
    assert [s["owner"] for s in shown["sources"]] == ["grethel-labs"]
    assert shown["hosts"] == list(published.HOSTS)
    assert shown["hosts"][0] == "api.github.com"
    bad = web.put("/api/catalog/sources", json={"sources": [{"id": "a", "kind": "registry"}]})
    assert bad.status_code == 422
    assert (
        web.put("/api/catalog/sources", json={"sources": [], "tokens": {"x": TOKEN}}).status_code
        == 422
    )
    not_a_token = {
        "sources": [{"id": "acme", "kind": "github", "owner": "acme"}],
        "tokens": {"acme": "pw"},
    }
    assert web.put("/api/catalog/sources", json=not_a_token).status_code == 422
    acme(web, TOKEN)
    shown = web.get("/api/catalog/sources").json()
    assert shown["sources"][0]["has_token"] is True and TOKEN not in json.dumps(shown)
    assert "secret_id" not in shown["sources"][0]
    acme(web)
    assert web.get("/api/catalog/sources").json()["sources"][0]["has_token"], "kept until cleared"
    entries = web.rt.audit.entries()
    assert any(e["action"] == "catalog.sources" for e in entries)
    assert TOKEN not in json.dumps(entries, default=str)
    cleared = {
        "sources": [{"id": "acme", "kind": "github", "owner": "acme"}],
        "clear_tokens": ["acme"],
    }
    assert settled(web, web.put("/api/catalog/sources", json=cleared)).status_code == 200
    assert web.get("/api/catalog/sources").json()["sources"][0]["has_token"] is False
    assert web.rt.store.get("secret", "catalog-source-acme") is None


def test_a_found_service_becomes_a_sandbox_only_draft_with_pinned_images(web):
    acme(web)
    world = World()
    found = look(web, world)
    (item,) = found["found"]
    assert item["in_catalog"] is None and item["images"][0]["signature"] == "verified"
    taken = web.post("/api/catalog/published/take", json={"key": item["key"]})
    assert taken.status_code == 200, taken.text
    assert taken.json() == {"saved": "notes", "pending": None}
    stored = web.rt.store.get("adapter", "notes")
    assert stored["status"] == "draft" and stored["origin"] == "https://github.com/acme/notes"
    assert stored["services"][0]["image"] == f"ghcr.io/acme/notes:2.0.0@{world.image_digest}"
    assert any("Signed build record verified" in n for n in stored["notes"])
    production = {"adapter": "notes", "id": "notes", "name": "Notes", "environment": "production"}
    assert web.post("/api/workloads", json=production).status_code == 409
    assert web.post("/api/catalog/notes/approve", json={}).status_code == 409
    again = web.get("/api/catalog/published").json()["found"][0]
    assert again["in_catalog"] == {"id": "notes", "status": "draft", "pending": False}
    approved = {**stored, "status": "approved"}
    web.rt.store.put("adapter", "notes", approved)
    assert web.post("/api/catalog/published/take", json={"key": item["key"]}).status_code == 409
    # A newer release of the approved service waits beside it, as a new version does.
    older = {**approved, "version": "1.0.0"}
    web.rt.store.put("adapter", "notes", older)
    newer = web.post("/api/catalog/published/take", json={"key": item["key"]})
    assert newer.json() == {"saved": "notes", "pending": "2.0.0"}, newer.text
    assert web.rt.store.get("adapter", "notes") == older
    again = web.get("/api/catalog/published").json()["found"][0]
    assert again["in_catalog"] == {"id": "notes", "status": "draft", "pending": True}


def test_a_built_in_adapter_stays_and_the_found_one_gets_its_version_in_its_id(web):
    acme(web)
    world = World(ADAPTER.replace("id: notes", "id: whoami"))
    (item,) = look(web, world)["found"]
    assert item["builtin_version"] == web.rt.catalog["whoami"].version
    taken = web.post("/api/catalog/published/take", json={"key": item["key"]}).json()
    assert taken == {"saved": "whoami-2-0-0", "pending": None}
    assert web.rt.adapters()["whoami"].status == "curated"


def test_nothing_unsafe_or_unknown_can_be_taken(web):
    acme(web)
    (item,) = look(web, World(ADAPTER.replace("exposure: lan", "exposure: public")))["found"]
    refused = web.post("/api/catalog/published/take", json={"key": item["key"]})
    assert refused.status_code == 409 and web.rt.store.get("adapter", "notes") is None
    unknown = web.post("/api/catalog/published/take", json={"key": "acme/none@0"})
    assert unknown.status_code == 409


# -- a source that cannot be asked (#1093) ----------------------------------------

RESET = 1_900_000_000


class Limited(World):
    """GitHub with its limit for requests used up, for `limit`: "search" or "releases"."""

    limit = ""
    withdrawn = False

    def github(self, request: httpx.Request, path: str) -> httpx.Response:
        if self.withdrawn and path.endswith("/releases"):
            return httpx.Response(200, json=[])
        hit = {"search": path == "/search/repositories", "releases": path.endswith("/releases")}
        if self.limit and hit[self.limit]:
            headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(RESET)}
            return httpx.Response(403, headers=headers)
        return super().github(request, path)


@pytest.mark.parametrize("limit", ["search", "releases"])
async def test_what_could_not_be_asked_stays_as_it_was_found(limit):
    world = Limited()
    look_at = finder(world)
    before = await look_at.look(ACME, {}, {})
    look_at.carry(before, None, ACME)
    (first,) = before.found
    world.limit = limit
    report = await look_at.look(ACME, {}, {})
    look_at.carry(report, before, ACME)
    (item,) = report.found
    assert (item.key, item.seen_at) == (first.key, before.checked_at)
    assert look_at.text(item.key) == ADAPTER, "it can still be taken"
    gap = next(g for g in report.gaps if g.kept_since)
    assert gap.kept_since == before.checked_at
    assert gap.until and gap.until.timestamp() == RESET
    # A second limited look keeps the time it was really seen.
    again = await look_at.look(ACME, {}, {})
    look_at.carry(again, report, ACME)
    assert [x.seen_at for x in again.found] == [before.checked_at]


async def test_an_answer_that_offers_nothing_any_more_removes_it():
    world = Limited()
    look_at = finder(world)
    before = await look_at.look(ACME, {}, {})
    world.withdrawn = True
    report = await look_at.look(ACME, {}, {})
    look_at.carry(report, before, ACME)
    assert report.found == []


async def test_a_source_that_is_switched_off_keeps_nothing():
    world = Limited()
    look_at = finder(world)
    before = await look_at.look(ACME, {}, {})
    off = Sources(sources=[CatalogSource(id="acme", kind="github", owner="acme", enabled=False)])
    report = await look_at.look(off, {}, {})
    look_at.carry(report, before, off)
    assert report.found == []


def test_a_limited_look_keeps_the_list_and_says_why_a_lost_file_cannot_be_taken(web):
    acme(web)
    world = Limited()
    (first,) = look(web, world)["found"]
    world.limit = "search"
    web.rt.published = finder(world)  # as after a restart: no file is kept in memory
    assert web.post("/api/catalog/published/look").json() == {"looking": True}
    for _ in range(200):
        found = web.get("/api/catalog/published").json()
        if not found["looking"]:
            break
        time.sleep(0.02)
    assert [x["key"] for x in found["found"]] == [first["key"]]
    assert found["gaps"][0]["until"] and found["gaps"][0]["kept_since"]
    assert found["found"][0]["follow"] == first["follow"]
    refused = web.post("/api/catalog/published/take", json={"key": first["key"]})
    assert refused.status_code == 409 and "limit" in refused.json()["detail"], refused.text
