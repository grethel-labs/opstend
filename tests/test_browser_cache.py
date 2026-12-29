"""The browser's own HTTP cache is on disk and does not end with the session, so it holds no
answer of the API, and what an earlier version left there is cleared."""

import pytest
from fastapi.testclient import TestClient

from opstend.api import browser_cache
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime

CLEAR = '"cache"'


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        c.rt = rt  # type: ignore[attr-defined]
        c.headers["sec-fetch-mode"] = "cors"  # as a browser says it
        yield c


def signed_in(client) -> TestClient:
    client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
    return client


@pytest.mark.parametrize(
    "path", ["/api/session", "/api/users", "/api/events", "/api/openapi.json", "/api/nothing"]
)
def test_what_is_not_read_offline_is_not_stored_anywhere(client, path):
    assert signed_in(client).get(path).headers["cache-control"] == "no-store"


def test_the_offline_pages_may_be_stored_by_the_worker_but_not_when_opened_as_a_page(client):
    signed_in(client)
    for path in ("/api/overview", "/api/security", "/api/jobs?open=true"):
        assert "no-store" not in client.get(path).headers.get("cache-control", ""), path
        opened = client.get(path, headers={"sec-fetch-mode": "navigate"})
        assert opened.headers["cache-control"] == "no-store", path
    assert client.get("/api/i18n/de").headers["cache-control"].startswith("public")


def test_the_cache_is_cleared_when_a_session_begins_and_ends(client):
    first = client.get("/api/session")  # the demo signs in by itself
    assert first.headers["clear-site-data"] == CLEAR
    client.headers["x-csrf-token"] = first.json()["csrf"]
    assert "clear-site-data" not in client.get("/api/session").headers
    assert client.delete("/api/session").headers["clear-site-data"] == CLEAR


def test_a_browser_from_before_the_update_is_cleared_once(client):
    signed_in(client)
    del client.cookies[browser_cache.MARKER]
    assert client.get("/api/session").headers["clear-site-data"] == CLEAR
    assert "clear-site-data" not in client.get("/api/session").headers


def test_a_session_that_ran_out_is_cleared(client, monkeypatch):
    signed_in(client)
    monkeypatch.setattr(client.rt, "demo", False)
    client.cookies.clear()
    client.cookies.set("opstend_session", "gone")
    client.cookies.set(browser_cache.MARKER, "1")
    answer = client.get("/api/session")
    assert answer.json()["user"] is None
    assert answer.headers["clear-site-data"] == CLEAR


def test_another_program_keeps_its_one_cookie(client):
    del client.headers["sec-fetch-mode"]
    signed_in(client)
    assert "set-cookie" not in client.get("/api/session").headers
