"""Zorec reads OpsTend's own guide: `search_docs` over the documentation of this version."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opstend import docs_search
from opstend.ai_tools import catalog
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime

START = {
    "en": "first-fleet.md",
    "de": "de/erste-flotte.md",
    "fr": "fr/premiere-flotte.md",
    "it": "it/prima-flotta.md",
    "es": "es/primera-flota.md",
}


QUESTIONS = {
    name: value
    for name, value in json.loads(
        (Path(__file__).parent / "data" / "docs_questions.json").read_text()
    ).items()
    if not name.startswith("_")
}


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        yield c


def pages(found):
    return [r["page"] for r in found["results"]]


def test_the_docs_are_there_to_search():
    assert docs_search.folder() is not None
    assert {s.page for s in docs_search.index()} >= set(START.values())


@pytest.mark.parametrize(
    ("question", "lang"),
    [(asked, lang) for value in QUESTIONS.values() for lang, asked in value.items()],
)
def test_adding_a_host_finds_the_start_guide_in_the_language(question, lang):
    found = docs_search.search(question, lang)
    assert found["results"], question
    assert found["results"][0]["page"] == START[lang], pages(found)
    assert found["results"][0]["language"] == lang


def test_results_carry_an_address_on_the_site_and_an_excerpt():
    first = docs_search.search("off-site backup restore test", "en")["results"][0]
    assert first["url"].startswith(docs_search.SITE) and ".html" in first["url"]
    assert first["excerpt"] and first["title"]


def test_anchors_are_those_of_the_site():
    sections = docs_search.sections_of(
        "x.md", "# Page\n\n## Add a host\n\nText.\n\n## Add a host\n"
    )
    assert [s.anchor for s in sections] == ["page", "add-a-host", "add-a-host_1"]


def test_nothing_matches_nonsense():
    assert docs_search.search("qwxzzv", "en")["results"] == []


def test_the_api_searches_in_the_language_of_the_session(client):
    english = client.get("/api/docs/search", params={"q": "add a host"}).json()
    assert english["results"][0]["page"] == START["en"]
    assert client.put("/api/session/lang", json={"lang": "de"}).status_code == 200
    asked = QUESTIONS["add_an_ubuntu_server"]["de"]
    german = client.get("/api/docs/search", params={"q": asked}).json()
    assert german["results"][0]["page"] == START["de"]


def test_search_docs_is_a_read_only_tool_for_zorec():
    tool = catalog.BY_NAME["search_docs"]
    assert tool.method == "GET" and not tool.changes and tool.path == "/api/docs/search"
    assert tool in catalog.FOR_ZOREC
    assert tool.input_schema()["required"] == ["q"]


def test_the_generated_website_guide_is_not_searched(tmp_path, monkeypatch):
    # docs/guide/ is built for the website only and is not installed, so a source tree
    # that happens to have it must answer like an installation.
    (tmp_path / "index.md").write_text("# OpsTend\n")
    (tmp_path / "hosts.md").write_text("# Hosts\n\n## Add a host\n\nAdd a host here.\n")
    (tmp_path / "guide" / "en").mkdir(parents=True)
    (tmp_path / "guide" / "en" / "start.md").write_text("# Start\n\n## Add a host\n\nAdd a host.\n")
    monkeypatch.setattr(docs_search, "folder", lambda: tmp_path)
    for cached in (docs_search.index, docs_search._frequency, docs_search._matches):
        cached.cache_clear()
    try:
        assert {r["page"] for r in docs_search.search("add a host")["results"]} == {"hosts.md"}
    finally:
        for cached in (docs_search.index, docs_search._frequency, docs_search._matches):
            cached.cache_clear()


def test_another_form_of_a_word_matches(tmp_path, monkeypatch):
    # Questions use other forms of a verb than the headings: "configure" and "configuring".
    (tmp_path / "index.md").write_text("# OpsTend\n")
    (tmp_path / "hosts.md").write_text("# Hosts\n\n## Configuring a host\n\nIts settings.\n")
    monkeypatch.setattr(docs_search, "folder", lambda: tmp_path)
    for cached in (docs_search.index, docs_search._frequency, docs_search._matches):
        cached.cache_clear()
    try:
        assert dict(docs_search._matches("configure")).get("configuring") == 0.7
        assert (
            docs_search.search("configure a host")["results"][0]["section"] == "Configuring a host"
        )
    finally:
        for cached in (docs_search.index, docs_search._frequency, docs_search._matches):
            cached.cache_clear()
