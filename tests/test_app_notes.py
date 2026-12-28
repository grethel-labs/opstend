"""Release notes and security advisories of applications (opstend.workloads.upstream)."""

import gzip
import hashlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend import i18n, vulndata
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.models import Finding
from opstend.core.policy import Category
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.security import fleet, scanner
from opstend.selfmanage import app_updates as planner
from opstend.workloads import upstream
from opstend.workloads.registry import Registry, RegistryError
from opstend.workloads.updates import AppUpdates, ImageUpdate, UpdateKind
from opstend.workloads.upstream import (
    Advisory,
    AppNotes,
    Offered,
    Release,
    Source,
    affected,
    between,
    exact_version,
    first_fix,
    fixes,
    github_repository,
    marks,
    plain_text,
    tag_version,
)
from test_vulnerability_data import FakeAdvisories

D = "sha256:" + "2" * 64


# --- matching release tags to image tags ------------------------------------------------


@pytest.mark.parametrize(
    ("tag", "version"),
    [
        ("v1.2.3", (1, 2, 3)),
        ("1.2.3", (1, 2, 3)),
        ("2.0", (2, 0)),
        ("release-1.4.0", (1, 4, 0)),
        ("server-v1.4.0", (1, 4, 0)),
        ("uptime-kuma@2.0.1", (2, 0, 1)),
        ("1.2.3-rc1", None),
        ("2.0.0-beta.1", None),
        ("1.2.3-1", None),
        ("nightly", None),
        ("latest", None),
    ],
)
def test_a_release_tag_names_a_version_or_none(tag, version):
    assert tag_version(tag) == version


def releases(*tags):
    return [Release(tag=t, url=f"https://github.com/o/r/releases/tag/{t}") for t in tags]


@pytest.mark.parametrize(
    ("current", "offered", "tags", "expected"),
    [
        # Exact versions: after the running one, up to the offered one.
        (
            (1, 34, 3),
            (1, 35, 1),
            ["1.36.0", "1.35.1", "1.35.0", "1.34.3", "1.34.2"],
            ["1.35.1", "1.35.0"],
        ),
        # A v prefix on one side only does not matter.
        ((1, 34, 3), (1, 35, 0), ["v1.35.0", "v1.34.3"], ["v1.35.0"]),
        # Floating tags: after `1` comes 2.0.0, up to `2` goes every 2.x.
        ((1,), (2,), ["3.0.0", "2.1.0", "2.0.0", "1.23.16"], ["2.1.0", "2.0.0"]),
        ((2, 2), (2, 3), ["2.3.5", "2.3.0", "2.2.9", "2.4.0"], ["2.3.5", "2.3.0"]),
        # One release per version, the plain tag before one with a prefix.
        ((1, 0, 0), (1, 1, 0), ["cli-v1.1.0", "v1.1.0"], ["v1.1.0"]),
        # Pre-releases and tags that are no versions are never matched.
        ((1, 0, 0), (2, 0, 0), ["2.0.0-rc1", "nightly", "2.0.0"], ["2.0.0"]),
    ],
)
def test_releases_between_the_running_and_the_offered_version(current, offered, tags, expected):
    found, more = between(current, offered, releases(*tags))
    assert [r.tag for r in found] == expected and more == 0


def test_too_many_releases_keep_the_newest_and_the_first_after_the_running_one():
    tags = [f"1.{n}.0" for n in range(20, 0, -1)]
    found, more = between((1, 0, 0), (1, 20, 0), releases(*tags))
    assert len(found) == upstream.MAX_RELEASES
    assert found[0].tag == "1.20.0" and found[-1].tag == "1.1.0"
    assert more == 20 - upstream.MAX_RELEASES


def test_the_exact_version_comes_from_the_label_when_it_agrees_with_the_tag():
    label = {upstream.VERSION: "1.23.16"}
    assert exact_version("1", label) == "1.23.16"
    assert exact_version("1.34.3", {}) == "1.34.3"
    assert exact_version("1", {}) == ""
    # A label of the base image (another version entirely) is not the application's.
    assert exact_version("2", {upstream.VERSION: "24.04"}) == ""


# --- marking lines ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("### Breaking changes", ["breaking"]),
        ("- Node.js 18 is no longer supported", ["breaking"]),
        ("This release is backwards-incompatible with old clients", ["breaking"]),
        ("- The database is migrated at the first start", ["migration"]),
        ("Read the upgrade guide before upgrading", ["migration"]),
        ("- Fix CVE-2025-12345 in the login form", ["security"]),
        ("Fixes an XSS in the editor (GHSA-abcd-efgh-ijkl)", ["security"]),
        ("**Security:** migration of tokens is required", ["migration", "security"]),
        ("- New dark theme", []),
        ("- Faster search", []),
        ("Updated the breakingnews widget", []),
    ],
)
def test_lines_are_marked_by_fixed_keyword_rules(line, expected):
    assert marks(line) == expected


def test_html_of_a_feed_becomes_plain_text():
    text = plain_text(
        "<h2>Breaking</h2><ul><li>Old <b>API</b> removed</li></ul><script>alert(1)</script>"
        '<img src=x onerror="alert(2)"><p>Fixes &lt;b&gt; tags</p>'
    )
    assert text == "Breaking\n\n- Old API removed\n\nFixes <b> tags"
    assert "alert" not in text and "onerror" not in text


# --- where the source is ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "repo"),
    [
        ("https://github.com/dani-garcia/vaultwarden", "dani-garcia/vaultwarden"),
        ("https://github.com/miniflux/v2.git", "miniflux/v2"),
        ("git+https://github.com/a/b/tree/main/docker", "a/b"),
        ("github.com/a/b", "a/b"),
        ("https://gitlab.com/a/b", None),
        ("https://github.com/a", None),
        ("https://github.com.evil.example/a/b", None),
        ("javascript:alert(1)//github.com/a/b", None),
    ],
)
def test_a_github_repository_is_read_from_an_address(url, repo):
    assert github_repository(url) == repo


class Adapter:
    homepage = "https://github.com/acme/notes"
    origin = None


def test_the_adapter_names_the_source_only_of_its_own_software():
    assert upstream.from_adapter("ghcr.io/acme/notes:2", Adapter(), 2) == (
        "github.com",
        "acme/notes",
    )
    assert upstream.from_adapter("docker.io/library/postgres:17", Adapter(), 2) is None
    assert upstream.from_adapter("docker.io/vaultwarden/server:1", Adapter(), 1) == (
        "github.com",
        "acme/notes",
    )


# --- advisories -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "ranges", "expected"),
    [
        ((1, 34, 3), "<= 1.37.3", True),
        ((1, 37, 4), "<=1.37.3", False),
        ((1, 5, 0), ">= 1.0.0, < 1.23.9", True),
        ((0, 9, 0), ">= 1.0.0, < 1.23.9", False),
        ((2, 0, 0), ">= 2.0.0-beta.0, < 2.0.0-beta.2", False),
        ((1, 0, 0), "", None),
        ((1, 0, 0), "~> 1.0", None),
    ],
)
def test_a_version_is_matched_to_an_advisorys_range(version, ranges, expected):
    assert affected(version, ranges) is expected


def test_the_first_fix_after_the_running_version_counts():
    assert first_fix("1.37.4", (1, 34, 3)) == "1.37.4"
    assert first_fix("1.32.7, 1.33.1", (1, 33, 0)) == "1.33.1"
    assert first_fix("", (1, 0, 0)) is None
    assert fixes((1, 37, 5), "1.37.4") and fixes((2,), "2.0.0") and fixes((1, 37), "1.37.4")
    assert not fixes((1, 36, 9), "1.37.4") and not fixes((2,), None)


# --- a fake GitHub, and the vulnerability data service --------------------------------------------------------------

RELEASES = [
    {"tag_name": "2.0.1", "name": "2.0.1", "published_at": "2026-11-20T09:00:00Z",
     "body": "### Fixes\n- Faster dashboard", "draft": False, "prerelease": False},
    {"tag_name": "2.0.0", "name": "Version 2", "published_at": "2026-10-19T09:00:00Z",
     "body": "### Breaking changes\n- Node.js 18 is no longer supported\n"
             "- Data is migrated at the first start\n<script>alert(1)</script>",
     "draft": False, "prerelease": False},
    {"tag_name": "2.0.0-beta.1", "body": "beta", "draft": False, "prerelease": True},
    {"tag_name": "1.23.16", "body": "old", "draft": False, "prerelease": False},
]  # fmt: skip
ADVISORIES = [
    {"ghsa_id": "GHSA-2222-3333-4444", "cve_id": "CVE-2026-11111", "summary": "Monitors leak",
     "severity": "high", "state": "published", "withdrawn_at": None,
     "vulnerabilities": [{"package": {"ecosystem": "npm", "name": "uptime-kuma"},
                          "vulnerable_version_range": "< 2.0.0", "patched_versions": "2.0.0"}]},
    {"ghsa_id": "GHSA-5555-6666-7777", "summary": "Withdrawn", "severity": "low",
     "state": "published", "withdrawn_at": "2026-01-01T00:00:00Z", "vulnerabilities": []},
    {"ghsa_id": "GHSA-8888-9999-cccc", "summary": "Fixed long ago", "severity": "medium",
     "state": "published", "withdrawn_at": None,
     "vulnerabilities": [{"vulnerable_version_range": "< 1.0.0", "patched_versions": "1.0.0"}]},
]  # fmt: skip
ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>tag:github.com,2008:Repository/1/2.0.0</id>
    <updated>2026-10-19T09:00:00Z</updated>
    <link rel="alternate" type="text/html" href="https://github.com/louislam/uptime-kuma/releases/tag/2.0.0"/>
    <title>Version 2</title>
    <content type="html">&lt;h2&gt;Breaking changes&lt;/h2&gt;&lt;ul&gt;&lt;li&gt;Node.js 18 is no longer supported&lt;/li&gt;&lt;/ul&gt;&lt;script&gt;alert(1)&lt;/script&gt;</content>
  </entry>
  <entry>
    <updated>2026-08-01T09:00:00Z</updated>
    <link rel="alternate" type="text/html" href="https://github.com/louislam/uptime-kuma/releases/tag/1.23.16"/>
    <title>1.23.16</title>
    <content type="html">old</content>
  </entry>
</feed>"""


OSV_RECORDS = [
    # The same flaw as GitHub's advisory: one entry, not two.
    {"id": "GHSA-2222-3333-4444", "aliases": ["CVE-2026-11111"]},
    {"id": "OSV-2026-77", "summary": "Crash on import",
     "affected": [{"ranges": [{"type": "SEMVER",
                               "events": [{"introduced": "0"}, {"fixed": "2.0.1"}]}]}]},
]  # fmt: skip
KUMA = "https://github.com/louislam/uptime-kuma"


def advisories_service():
    """The vulnerability data service, which answers about source repositories."""
    service = FakeAdvisories()
    service.key = None  # the demo's key: any
    service.repositories = {"louislam/uptime-kuma": ADVISORIES}
    service.git = {KUMA: OSV_RECORDS}
    return service


class GitHub:
    """GitHub's API and its release feed, as their documentation describes them. Release
    notes are read from GitHub; advisories come from the vulnerability data service."""

    def __init__(self, limited=False, down=False):
        self.limited, self.down = limited, down
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(f"{request.method} {request.url.host}{request.url.path}")
        if self.down:
            raise httpx.ConnectError("no route to host")
        path = request.url.path
        if request.url.host == "api.github.com":
            if self.limited:
                return httpx.Response(
                    403,
                    headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "0"},
                    json={"message": "API rate limit exceeded"},
                )
            if path.endswith("/releases"):
                # Compressed, as GitHub sends it.
                return httpx.Response(
                    200,
                    content=gzip.compress(json.dumps(RELEASES).encode()),
                    headers={"etag": '"r1"', "content-encoding": "gzip"},
                )
        if request.url.host == "github.com" and path.endswith("/releases.atom"):
            return httpx.Response(200, text=ATOM)
        return httpx.Response(404)


class Labels:
    def __init__(self, labels=None, broken=False):
        self.known, self.broken = labels or {}, broken

    async def labels(self, image):
        if self.broken:
            raise RegistryError("the registry did not answer")
        return self.known


@pytest.fixture
def demo(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        yield rt, client


def kuma_news(rt):
    return AppUpdates.model_validate(rt.store.get("app_update", "kuma"))


async def read(rt, monkeypatch, github, labels=None, service=None):
    monkeypatch.setattr(upstream, "transport", httpx.MockTransport(github))
    service = service or advisories_service()
    monkeypatch.setattr(vulndata, "transport", httpx.MockTransport(service))
    monkeypatch.setattr("opstend.runtime.Registry", lambda: labels or Labels())
    from opstend.workloads.models import Workload

    w = Workload.model_validate(rt.store.get("workload", "kuma"))
    await rt._read_notes(w, kuma_news(rt), rt.adapters().get(w.adapter or ""))


def test_the_versions_card_shows_the_release_notes_from_github(demo, monkeypatch):
    rt, client = demo
    github, service = GitHub(), advisories_service()
    client.portal.call(
        lambda: read(rt, monkeypatch, github, Labels({upstream.VERSION: "1.23.16"}), service)
    )
    found = client.get("/api/workloads/kuma/updates").json()
    notes = found["items"][0]["notes"]
    # Uptime Kuma's image has no source label: the adapter's homepage names it.
    assert notes["source"] == "https://github.com/louislam/uptime-kuma" and notes["via"] == "api"
    assert [r["tag"] for r in notes["releases"]] == ["2.0.1", "2.0.0"]
    lines = notes["releases"][1]["lines"]
    assert {"text": "- Node.js 18 is no longer supported", "marks": ["breaking"]} in lines
    assert {"text": "- Data is migrated at the first start", "marks": ["migration"]} in lines
    assert notes["marks"] == ["breaking", "migration"]
    # Plain text only: a tag in the notes is text the browser shows, never runs.
    assert any(line["text"] == "<script>alert(1)</script>" for line in lines)
    assert notes["releases"][0]["url"] == (
        "https://github.com/louislam/uptime-kuma/releases/tag/2.0.1"
    )
    advisories = {a["id"]: a for a in found["advisories"]}
    assert set(advisories) == {"GHSA-2222-3333-4444", "OSV-2026-77"}
    assert advisories["GHSA-2222-3333-4444"]["fixed"] == "2.0.0"
    assert advisories["GHSA-2222-3333-4444"]["fixed_by"] == found["items"][0]["candidate"]
    assert advisories["OSV-2026-77"]["fixed"] == "2.0.1"
    assert notes["fixes"] == ["GHSA-2222-3333-4444", "OSV-2026-77"]
    # The advisories came from the vulnerability data service, never from GitHub or OSV.
    assert service.queries == [{"package": {"ecosystem": "GIT", "name": KUMA},
                                "version": "1.23.16"}]  # fmt: skip
    assert not [a for a in github.asked if "security-advisories" in a or "osv" in a]
    # Asked once; the next look within six hours uses what was kept.
    asked = len(github.asked)
    client.portal.call(
        lambda: read(rt, monkeypatch, github, Labels({upstream.VERSION: "1.23.16"}), service)
    )
    assert len(github.asked) == asked


def test_when_the_api_limit_is_used_up_the_release_feed_is_read(demo, monkeypatch):
    rt, client = demo
    client.portal.call(lambda: read(rt, monkeypatch, GitHub(limited=True)))
    found = client.get("/api/workloads/kuma/updates").json()
    notes = found["items"][0]["notes"]
    assert notes["via"] == "atom"
    assert [r["tag"] for r in notes["releases"]] == ["2.0.0"]
    texts = [line["text"] for line in notes["releases"][0]["lines"]]
    assert texts == ["Breaking changes", "", "- Node.js 18 is no longer supported"]
    # The floating tag `1` is not an exact version: no advisory is matched to it.
    assert found["advisories"] == []
    assert found["advisory_problems"] == [
        {
            "service": "app",
            "text": "The running version 1 is not exact, so security advisories cannot be "
            "matched to it.",
        }
    ]


@pytest.mark.parametrize(("tags", "version"), [
    (["1.23.16"], "1.23.16"),
    (["1.23.16", "1.23.17"], None),
    (["2.0.0"], None),
])  # fmt: skip
def test_advisories_with_a_pinned_revision(demo, monkeypatch, tags, version):
    rt, client = demo
    revision = "a" * 40
    manifest = json.dumps({
        "annotations": {upstream.SOURCE: KUMA, upstream.REVISION: revision},
        "manifests": [],
    }).encode()  # fmt: skip
    digest = f"sha256:{hashlib.sha256(manifest).hexdigest()}"
    app = rt.store.get("workload", "kuma")
    app["pins"] = {"app": f"docker.io/louislam/uptime-kuma@{digest}"}
    rt.store.put("workload", "kuma", app)

    def registry_response(request):
        assert request.url.path.endswith(f"/manifests/{digest}")
        return httpx.Response(200, content=manifest)

    github = GitHub()

    def releases_and_tags(request):
        if request.url.path.endswith("/tags"):
            return httpx.Response(
                200, json=[{"name": tag, "commit": {"sha": revision}} for tag in tags]
            )
        return github(request)

    service = advisories_service()
    client.portal.call(lambda: read(rt, monkeypatch, releases_and_tags,
               Registry(httpx.MockTransport(registry_response), allow), service))  # fmt: skip
    result = client.get("/api/workloads/kuma/updates").json()
    if version:
        assert {a["version"] for a in result["advisories"]} == {version}
        assert service.queries == [
            {"package": {"ecosystem": "GIT", "name": KUMA}, "version": version}
        ]
    else:
        assert result["advisories"] == [] and service.queries == []
        assert "not exact" in result["advisory_problems"][0]["text"]


def test_without_internet_the_card_says_why_there_are_no_notes(demo, monkeypatch):
    rt, client = demo
    service = advisories_service()
    service.down = True
    client.portal.call(
        lambda: read(
            rt, monkeypatch, GitHub(down=True), Labels({upstream.VERSION: "1.23.16"}), service
        )
    )
    found = client.get("/api/workloads/kuma/updates").json()
    notes = found["items"][0]["notes"]
    assert notes["releases"] == []
    assert notes["problem"] == "The release notes could not be fetched: no route to host."
    assert found["advisory_problems"][0]["text"].startswith(
        "Security advisories could not be fetched: the vulnerability data service: no connection"
    )
    # In every language: the reason is stored, the sentence is made for each reader.
    token = i18n.current.set("de")
    try:
        problem = upstream.AppNotes.model_validate(rt.store.get(upstream.KIND, "kuma"))
        german = i18n.catalog("de")["The release notes could not be fetched: {reason}."]
        assert upstream.explain(problem.sources[0].notes) == german.format(
            reason="no route to host"
        )
    finally:
        i18n.current.reset(token)
    # Looking for new versions itself is not hurt.
    assert found["items"][0]["kind"] == "major"


def test_an_image_from_an_unsupported_source_says_so(demo, monkeypatch):
    rt, client = demo
    labels = Labels({upstream.SOURCE: "https://forge.example/acme/kuma"})
    client.portal.call(lambda: read(rt, monkeypatch, GitHub(), labels))
    notes = client.get("/api/workloads/kuma/updates").json()["items"][0]["notes"]
    assert notes["problem"] == (
        "The release notes source https://forge.example/acme/kuma is not supported."
    )


@pytest.mark.parametrize(("host", "path", "endpoint", "link", "field"), [
    ("gitlab.com", "acme/tools/kuma", b"/api/v4/projects/acme%2Ftools%2Fkuma/releases",
     "https://gitlab.com/acme/tools/kuma/-/releases/v2.0.0", "description"),
    ("codeberg.org", "acme/kuma", b"/api/v1/repos/acme/kuma/releases",
     "https://codeberg.org/acme/kuma/releases/tag/v2.0.0", "body"),
])  # fmt: skip
def test_public_forge_release_notes(demo, monkeypatch, host, path, endpoint, link, field):
    rt, client = demo

    def upstream_response(request):
        assert request.url.host == host
        assert request.url.raw_path.split(b"?")[0] == endpoint
        return httpx.Response(
            200,
            json=[
                {
                    "tag_name": "v2.0.0",
                    field: "Database migration",
                    "html_url": "https://elsewhere.test",
                },
                {"tag_name": "v3.0.0", field: "Future release"},
            ],
        )

    client.portal.call(
        lambda: read(
            rt, monkeypatch, upstream_response, Labels({upstream.SOURCE: f"https://{host}/{path}"})
        )
    )
    notes = client.get("/api/workloads/kuma/updates").json()["items"][0]["notes"]
    assert notes["source"] == f"https://{host}/{path}"
    assert [r["url"] for r in notes["releases"]] == [link]
    assert notes["marks"] == ["migration"]


def test_changelog_fills_in_when_releases_have_no_notes(demo, monkeypatch):
    rt, client = demo

    def upstream_response(request):
        if request.url.path.endswith("/releases"):
            return httpx.Response(200, json=[{"tag_name": "v2.0.0"}])
        assert request.url.path.endswith("/contents/CHANGELOG.md")
        return httpx.Response(
            200,
            text=(
                "# Changelog\n\n## [Unreleased]\n\nUnreleased change\n"
                "## [2.0.0] - 2026-01-01\n\n### Security\nCritical security fix\n"
                "## [1.23.0]\n\nOld change\n"
            ),
        )

    client.portal.call(lambda: read(rt, monkeypatch, upstream_response))
    notes = client.get("/api/workloads/kuma/updates").json()["items"][0]["notes"]
    assert [r["tag"] for r in notes["releases"]] == ["2.0.0"]
    assert notes["releases"][0]["url"].endswith("/blob/HEAD/CHANGELOG.md")
    assert notes["marks"] == ["security"]


# --- the registry's labels --------------------------------------------------------------


def config_blob(labels):
    return json.dumps({"config": {"Labels": labels}}).encode()


async def allow(_host):
    return True


async def test_labels_come_from_the_index_and_the_configuration_behind_a_redirect():
    blob = config_blob({upstream.SOURCE: "https://github.com/acme/notes", "other": "x"})
    config = "sha256:" + hashlib.sha256(blob).hexdigest()
    image = "sha256:" + "7" * 64

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == "cdn.example.com":
            assert "authorization" not in request.headers  # the token stays with the registry
            return httpx.Response(200, content=blob)
        if path.endswith("/manifests/2.1"):
            return httpx.Response(200, json={
                "manifests": [
                    {"digest": "sha256:" + "9" * 64, "platform": {"os": "unknown"}},
                    {"digest": image, "platform": {"os": "linux", "architecture": "amd64"}},
                ],
                "annotations": {upstream.VERSION: "2.1.4"},
            })  # fmt: skip
        if path.endswith(f"/manifests/{image}"):
            return httpx.Response(200, json={"config": {"digest": config}})
        if path.endswith(f"/blobs/{config}"):
            return httpx.Response(307, headers={"location": "https://cdn.example.com/b"})
        return httpx.Response(404)

    found = await Registry(httpx.MockTransport(answer), allow).labels("ghcr.io/acme/notes:2.1")
    assert found == {
        upstream.VERSION: "2.1.4",
        upstream.SOURCE: "https://github.com/acme/notes",
    }


async def test_a_configuration_that_does_not_match_its_digest_is_refused():
    config = "sha256:" + "4" * 64

    def answer(request: httpx.Request) -> httpx.Response:
        if "/manifests/" in request.url.path:
            return httpx.Response(200, json={"config": {"digest": config}})
        return httpx.Response(200, content=config_blob({upstream.SOURCE: "x"}))

    with pytest.raises(RegistryError, match="does not match"):
        await Registry(httpx.MockTransport(answer), allow).labels("ghcr.io/acme/notes:2.1")


async def test_source_revision_requires_the_exact_manifest_bytes():
    response = httpx.Response(200, json={
        "annotations": {upstream.SOURCE: KUMA, upstream.REVISION: "a" * 40}
    })  # fmt: skip
    registry = Registry(httpx.MockTransport(lambda _: response), allow)
    assert await registry.source_revision(f"ghcr.io/acme/notes@{D}") is None


async def test_a_redirect_into_the_local_network_is_not_followed():
    config = "sha256:" + "4" * 64

    async def public(host):
        return host != "nas.example.com"

    def answer(request: httpx.Request) -> httpx.Response:
        if "/manifests/" in request.url.path:
            return httpx.Response(200, json={"config": {"digest": config}})
        return httpx.Response(302, headers={"location": "https://nas.example.com/x"})

    with pytest.raises(RegistryError, match="not a public registry"):
        await Registry(httpx.MockTransport(answer), public).labels("ghcr.io/acme/notes:2.1")


# --- advisories become findings and stronger proposals ----------------------------------


def stored_notes(fixes=("GHSA-2222-3333-4444",), problem=None):
    advisory = Advisory(id="GHSA-2222-3333-4444", cve="CVE-2026-11111", severity="medium",
                        summary="Monitors leak", fixed="2.0.0")  # fmt: skip
    return AppNotes(
        id="notes",
        sources=[
            Source(
                service="web",
                repository="acme/notes",
                version="1.9.0",
                advisories=[] if problem else [advisory],
                advisories_checked=problem is None,
                advisory_problem=problem,
            )
        ],
        offered=[
            Offered(service="web", candidate=f"ghcr.io/acme/notes:3.0@{D}", fixes=list(fixes))
        ],
    )


def test_an_advisory_is_a_finding_ranked_like_the_scans(tmp_path):
    from test_backups import app

    store = Store(tmp_path / "s.db")
    store.put("workload", "notes", app().model_dump(mode="json"))
    store.put(upstream.KIND, "notes", stored_notes().model_dump(mode="json"))
    found = fleet.advisory_findings(store, store.list("workload"))
    assert [(f.target, f.cve, f.package, f.installed, f.fixed) for f in found] == [
        ("workload/notes", "CVE-2026-11111", "acme/notes", "1.9.0", "2.0.0")
    ]
    assert found[0].kind == "vulnerability" and found[0].id.startswith("adv-")
    # Known to be exploited and reachable from the internet: the same ranking as any.
    found[0].kev = True  # as the vulnerability data service says (fleet.threatened)
    ranked = scanner.prioritize(found, scanner.Exposure({"workload/notes"}, set()))
    assert ranked[0].severity == "critical" and ranked[0].kev
    store.put("finding", found[0].id, ranked[0].model_dump(mode="json"))
    # When the advisories could not be read, what was known stays.
    gone = upstream.Problem(code="advisories_unreachable", detail="no route to host")
    store.put(upstream.KIND, "notes", stored_notes(problem=gone).model_dump(mode="json"))
    assert [f.id for f in fleet.advisory_findings(store, store.list("workload"))] == [found[0].id]
    # When they were read and none applies any more, it is gone (and resolved by the scan).
    clean = stored_notes(problem=None)
    clean.sources[0].advisories = []
    store.put(upstream.KIND, "notes", clean.model_dump(mode="json"))
    assert fleet.advisory_findings(store, store.list("workload")) == []


def proposals(kind, kev=False, policy="automatic", setting=None, **finding):
    from opstend.core.policy import SecurityUpdates
    from opstend.selfmanage import security_timing
    from test_backups import app

    item = ImageUpdate(service="web", current="ghcr.io/acme/notes:2.1",
                       candidate=f"ghcr.io/acme/notes:3.0@{D}", kind=kind)  # fmt: skip
    news = AppUpdates(id="notes", items=[item]).model_dump(mode="json")
    notes = stored_notes()
    notes.sources[0].version = "2.1"
    w = app(updates=policy).model_dump(mode="json")
    finding = Finding(
        id=upstream.finding_id("workload/notes", notes.sources[0].advisories[0], "acme/notes"),
        target="workload/notes", kind="vulnerability", title="x", kev=kev,
        **{"severity": "high", **finding},
    )  # fmt: skip
    found = planner.propose([w], [news], str, [], [notes.model_dump(mode="json")], [finding])
    # As the reconciler does: the setting for security updates decides what is urgent.
    security_timing.apply(found, setting or SecurityUpdates())
    return found


def test_an_update_that_fixes_an_advisory_says_so_and_a_known_exploited_one_is_urgent():
    [p] = proposals(UpdateKind.PATCH)
    assert p.category == Category.PATCH and not p.ask and not p.urgent
    assert "Fixes the security advisories GHSA-2222-3333-4444" in p.reason
    [p] = proposals(UpdateKind.PATCH, kev=True)
    assert p.urgent and not p.ask


def test_a_major_version_that_fixes_an_advisory_is_proposed_but_always_asks():
    [p] = proposals(UpdateKind.MAJOR)
    assert (p.category, p.ask, p.urgent) == (Category.UPGRADE, True, False)
    assert p.title == "Update notes to 3.0: it fixes security advisories"
    assert p.steps[0].params["images"] == {"web": f"ghcr.io/acme/notes:3.0@{D}"}
    [p] = proposals(UpdateKind.MAJOR, kev=True)
    assert p.ask and p.urgent  # urgent, still never installed by itself
    assert proposals(UpdateKind.MAJOR, policy="off") == []


def test_the_kept_answers_are_bounded_and_a_broken_file_is_ignored(tmp_path, monkeypatch):
    path = tmp_path / "cache" / "upstream.json"
    monkeypatch.setattr(upstream.Cache, "MAX_ENTRIES", 3)
    cache = upstream.Cache(path)
    for n in range(5):
        cache.put(f"releases:o/r{n}", [n])
        cache.data["entries"][f"releases:o/r{n}"]["used"] += n  # the most recently used stay
    cache.save()
    kept = upstream.Cache(path)
    assert len(kept.data["entries"]) == 3
    assert kept.get("releases:o/r4") is not None and kept.fresh(kept.get("releases:o/r4"))
    path.write_text('{"version": 1, "entries": [], "limited_until": "soon"}')
    assert upstream.Cache(path).data["entries"] == {}


# --- every offered version has release notes or says why not ---------------------------

PG_LABELS = {
    "17-alpine": "https://github.com/docker-library/postgres.git#ac9627dc:17/alpine3.24",
    "18-alpine": "https://github.com/docker-library/postgres.git#ac9627dc:18/alpine3.24",
}


class ByImage:
    """The labels of the images in the lab: Docker's official images name docker-library."""

    def __init__(self, broken=False):
        self.broken = broken

    async def labels(self, image):
        if self.broken:
            raise RuntimeError("the registry answered something unexpected")
        for tag, source in PG_LABELS.items():
            if f"postgres:{tag}" in image:
                return {upstream.SOURCE: source, upstream.VERSION: f"{tag[:2]}.7-alpine3.24"}
        if "acme/notes" in image:
            return {upstream.SOURCE: "https://github.com/acme/notes"}
        return {}


def releases_of(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/repos/acme/notes/releases":
        return httpx.Response(200, json=[])  # tags only, no releases
    if request.url.path.endswith("/releases"):
        return httpx.Response(200, json=RELEASES)
    return httpx.Response(404)


def postgres_app(wid, current):
    from test_backups import app

    w = app()
    w.id, w.name = wid, wid
    w.services[0].image = f"docker.io/library/postgres:{current}"
    return w


def offer(rt, w, *items):
    news = AppUpdates(
        id=w.id,
        items=[
            ImageUpdate(service=s, current=next(x.image for x in w.services if x.name == s),
                        candidate=c, kind=k)
            for s, c, k in items
        ],
    )  # fmt: skip
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    rt.store.put("app_update", w.id, news.model_dump(mode="json"))
    return news


def shown(client, wid):
    return client.get(f"/api/workloads/{wid}/updates").json()["items"]


def assert_every_version_says_something(items):
    for i in items:
        if i["kind"] == "rebuild":
            continue
        assert i["notes"] is not None, i
        assert i["notes"]["releases"] or i["notes"]["problem"], i


PG19 = f"docker.io/library/postgres:19-alpine@{D}"


def test_every_offered_version_has_release_notes_or_a_reason(demo, monkeypatch):
    rt, client = demo
    monkeypatch.setattr(upstream, "transport", httpx.MockTransport(releases_of))
    monkeypatch.setattr("opstend.runtime.Registry", ByImage)
    # "reader": postgres 17 to 19; its label names the packaging repository.
    reader = postgres_app("reader", "17-alpine")
    news = offer(rt, reader, ("db", PG19, "major"), ("web", f"ghcr.io/acme/notes:2.2@{D}", "minor"))
    client.portal.call(lambda: rt._read_notes(reader, news, None))
    items = {i["service"]: i for i in shown(client, "reader")}
    assert items["db"]["notes"]["problem"] == (
        "The image's source label names its packaging repository docker-library/postgres, "
        "not the source of postgres."
    )
    # A repository without releases says so.
    assert items["web"]["notes"]["problem"] == "acme/notes has no releases for these versions."
    # "tools": postgres 18 to 19, the same answer.
    tools = postgres_app("tools", "18-alpine")
    news = offer(rt, tools, ("db", PG19, "major"))
    assert shown(client, "tools")[0]["notes"]["problem"] == (
        "The release notes of this version are read the next time OpsTend looks for new versions."
    )  # before anything was read
    client.portal.call(lambda: rt._read_notes(tools, news, None))
    assert shown(client, "tools")[0]["notes"]["problem"] == items["db"]["notes"]["problem"]
    assert_every_version_says_something([*items.values(), *shown(client, "tools")])
    # The tag moved to another digest: the notes of the version still apply.
    moved = f"docker.io/library/postgres:19-alpine@sha256:{'8' * 64}"
    offer(rt, tools, ("db", moved, "major"))
    assert "packaging repository" in shown(client, "tools")[0]["notes"]["problem"]
    # Another version: the reason that holds for the image holds for it too.
    offer(rt, tools, ("db", f"docker.io/library/postgres:20-alpine@{D}", "major"))
    assert "packaging repository" in shown(client, "tools")[0]["notes"]["problem"]
    # A version the notes were not read for says when they are.
    offer(rt, reader, ("web", f"ghcr.io/acme/notes:2.3@{D}", "minor"))
    assert "read the next time" in shown(client, "reader")[0]["notes"]["problem"]
    # A look that failed says why, where nothing read before answers it.
    monkeypatch.setattr("opstend.runtime.Registry", lambda: ByImage(broken=True))
    client.portal.call(lambda: rt._read_notes(reader, AppUpdates.model_validate(rt.store.get("app_update", "reader")),
                         None))  # fmt: skip
    assert shown(client, "reader")[0]["notes"]["problem"] == (
        "The release notes could not be fetched: the registry answered something unexpected."
    )
    assert "packaging repository" in shown(client, "tools")[0]["notes"]["problem"]
    assert_every_version_says_something([*shown(client, "reader"), *shown(client, "tools")])


def test_a_packaging_label_gives_way_to_the_adapters_repository(demo, monkeypatch):
    rt, client = demo
    monkeypatch.setattr(upstream, "transport", httpx.MockTransport(releases_of))
    monkeypatch.setattr("opstend.runtime.Registry", ByImage)
    w = postgres_app("pg", "17-alpine")
    w.services = [w.services[0]]
    news = offer(rt, w, ("db", PG19, "major"))

    class Postgres:
        homepage = "https://github.com/postgres/postgres"
        origin = None

    client.portal.call(lambda: rt._read_notes(w, news, Postgres()))
    notes = shown(client, "pg")[0]["notes"]
    assert notes["source"] == "https://github.com/postgres/postgres"
    assert notes["releases"] or notes["problem"]
    assert upstream.packaging("docker.io/library/nginx:1", "nginx/docker-nginx")
    assert upstream.packaging("ghcr.io/linuxserver/sonarr:4", "linuxserver/docker-sonarr")
    assert not upstream.packaging("docker.io/vaultwarden/server:1", "dani-garcia/vaultwarden")


def test_long_notes_are_kept_up_to_twenty_thousand_characters():
    line = "- Fixed something\n"
    [whole] = upstream.parse_api("a/b", [{"tag_name": "v1", "body": line * 1000}])
    assert len(whole.body) > 17_000 and not whole.cut
    [cut] = upstream.parse_api("a/b", [{"tag_name": "v1", "body": line * 2000}])
    assert len(cut.body) <= 20_000 and cut.cut


def test_a_full_list_that_does_not_reach_back_to_the_running_version_has_a_gap():
    # The feed lists the newest ten: what lies between may be missing without a trace.
    ten = releases(*(f"2.{n}.0" for n in range(1, 11)))
    assert upstream.reaches_not((1, 0, 0), ten)
    assert not upstream.reaches_not((2, 1, 0), ten)  # the running version is in it
    assert not upstream.reaches_not((1, 0, 0), releases(*["nightly"] * 12))  # no versions
    assert not upstream.reaches_not((1, 0, 0), ten[:3])  # a short list is the whole list


def test_a_gap_is_stored_with_the_offered_version(demo, monkeypatch):
    rt, client = demo
    entry = ATOM[ATOM.index("<entry") : ATOM.index("</entry>") + len("</entry>")]
    many = "<feed>" + "".join(entry.replace("2.0.0", f"2.{n}.0") for n in range(10)) + "</feed>"

    class Feed(GitHub):
        def __call__(self, request):
            if request.url.path.endswith("/releases.atom"):
                return httpx.Response(200, text=many)
            return super().__call__(request)

    client.portal.call(lambda: read(rt, monkeypatch, Feed(limited=True)))
    kept = upstream.AppNotes.model_validate(rt.store.get(upstream.KIND, "kuma"))
    assert all(o.gap for o in kept.offered)


def test_a_look_that_finds_nothing_new_writes_no_notes_again(demo, monkeypatch):
    """Every write of the notes is an entry of the replicated log (issue #672)."""
    rt, client = demo
    write, written = rt.write, []

    async def counted(command):
        if command.get("kind") == upstream.KIND:
            written.append(command["data"])
        await write(command)

    monkeypatch.setattr(rt, "write", counted)

    def look(version="1.23.16"):
        client.portal.call(
            lambda: read(rt, monkeypatch, GitHub(), Labels({upstream.VERSION: version}))
        )

    look()
    assert len(written) == 1
    look()
    assert len(written) == 1  # only the time of the look differs
    assert rt.store.get(upstream.KIND, "kuma")["checked_at"] == written[0]["checked_at"]
    look(version="1.23.15")  # another running version: something changed
    assert len(written) == 2


def test_releases_of_versions_below_one_count_whatever_githubs_flag_says():
    """Release workflows flag every 0.x release as a pre-release."""
    found = upstream.parse_api(
        "acme/guard",
        [
            {"tag_name": "v0.2.1", "prerelease": True},
            {"tag_name": "v0.3.0-rc.1", "prerelease": True},
            {"tag_name": "v2.0.0", "prerelease": True},
        ],
    )
    assert [r.tag for r in found] == ["v0.2.1"]


async def test_a_kept_list_without_the_offered_version_is_asked_again():
    asked = []

    def github(request: httpx.Request) -> httpx.Response:
        asked.append(request.headers.get("if-none-match"))
        tags = ["v1.0.0", "v1.1.0"][: len(asked)]
        return httpx.Response(200, json=[{"tag_name": t} for t in tags], headers={"etag": '"a"'})

    cache = upstream.Cache()
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        await upstream.releases(client, cache, "acme/app", [(1, 0, 0)])
        for entry in cache.data["entries"].values():
            entry["at"] -= upstream.SETTLED + 1
        await upstream.releases(client, cache, "acme/app", [(1, 0, 0)])
        assert len(asked) == 1, "what it has is enough"
        found, _ = await upstream.releases(client, cache, "acme/app", [(1, 1, 0)])
        assert [r.tag for r in found] == ["v1.0.0", "v1.1.0"] and asked == [None, '"a"']
        await upstream.releases(client, cache, "acme/app", [(9, 0, 0)])
        assert len(asked) == 2, "just asked: not again at once"
