import httpx
import pytest

from opstend.builder.discovery import Discovery, Purpose, catalog
from opstend.workloads.catalog import Adapter


@pytest.mark.asyncio
async def test_public_discovery_uses_only_generic_terms_and_orders_license_evidence():
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "incomplete_results": False,
                "items": [
                    {"full_name": "example/unknown", "description": "Unclassified"},
                    {"full_name": "example/known", "license": {"spdx_id": "MIT"}},
                    {"full_name": "example/../malformed"},
                    {"full_name": "example/private", "private": True},
                ],
            },
        )

    discovery = Discovery(httpx.MockTransport(respond))
    found, complete = await discovery.lookup(Purpose.OFFICE)
    assert complete and [item.name for item in found] == ["example/known", "example/unknown"]
    assert found[0].open_source is True and found[1].open_source is None
    assert all(item.security == "not_checked" for item in found)
    await discovery.lookup(Purpose.OFFICE)
    assert len(calls) == 1
    assert calls[0].url.host == "api.github.com"
    assert calls[0].url.params["q"] == "document management self-hosted fork:false archived:false"


@pytest.mark.asyncio
async def test_public_failure_is_reported_as_incomplete():
    discovery = Discovery(httpx.MockTransport(lambda _request: httpx.Response(429)))
    assert await discovery.lookup(Purpose.OFFICE) == ([], False)
    with pytest.raises(ValueError):
        await discovery.repository("https://github.com/acme/docs?token=bogus")


def test_catalog_comparison_checks_category_and_all_words():
    adapters = [
        Adapter(
            id="docs",
            name="Docs",
            version="1",
            description="Search PDF documents",
            category="office",
            services=[],
        ),
        Adapter(
            id="media",
            name="Media",
            version="1",
            description="Search PDF documents",
            category="media",
            services=[],
        ),
    ]
    assert [item.adapter for item in catalog(adapters, Purpose.OFFICE, "search pdf")] == ["docs"]
    assert catalog(adapters, Purpose.OFFICE, "search unknown") == []


@pytest.mark.asyncio
async def test_exact_repository_uses_a_fixed_resource_and_matches_the_result_identity():
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.github.com"
        assert request.url.path == "/search/repositories"
        assert request.url.params["q"] == "repo:Owner/Docs"
        return httpx.Response(
            200,
            json={
                "items": [
                    {"full_name": "someone/Docs", "license": {"spdx_id": "MIT"}},
                    {"full_name": "owner/docs", "license": {"spdx_id": "GPL-3.0"}},
                ]
            },
        )

    discovery = Discovery(httpx.MockTransport(respond))
    found = await discovery.repository("https://github.com/Owner/Docs.git")
    assert found and found.name == "owner/docs" and found.license == "GPL-3.0"


def test_known_proprietary_editions_are_explicit_and_never_treated_as_open_source():
    from opstend.builder.discovery import Purpose, known_source, vendors

    (plex,) = vendors(Purpose.MEDIA, "plex")
    assert plex.name == "Plex Media Server"
    assert plex.source == "vendor" and plex.open_source is False and plex.license_source
    assert plex.security == "not_checked"
    assert not vendors(Purpose.OFFICE, "plex")
    assert known_source([], "https://www.plex.tv/") == plex
    assert known_source([], "https://www.plex.tv/unrelated") is None
