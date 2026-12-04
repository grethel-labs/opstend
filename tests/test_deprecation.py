"""A deprecated operation says so in every answer (RFC 9745, RFC 8594) and in the API description."""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from opstend.api import deprecation
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime


def test_only_the_list_of_network_modules_is_deprecated() -> None:
    """Nothing was deprecated in 1.0; network modules became network sources since."""
    assert set(deprecation.DEPRECATED) == {("GET", "/api/network/modules")}
    assert deprecation.DEPRECATED[("GET", "/api/network/modules")].sunset is None


def test_the_list_of_network_modules_says_it_is_deprecated() -> None:
    app = build_app(Runtime(Config(), demo=True))
    client = TestClient(app)
    client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
    old = client.get("/api/network/modules")
    assert old.status_code == 200 and old.headers["Deprecation"].startswith("@")
    assert "Sunset" not in old.headers
    assert old.json() == client.get("/api/network/sources").json()
    assert app.openapi()["paths"]["/api/network/modules"]["get"]["deprecated"] is True


def test_a_deprecated_operation_is_announced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        deprecation.DEPRECATED,
        ("GET", "/api/cluster/ca"),
        deprecation.Deprecated(since=date(2027, 1, 1), sunset=date(2027, 7, 1)),
    )
    app = build_app(Runtime(Config(), demo=True))
    r = TestClient(app).get("/api/cluster/ca")
    assert r.headers["Deprecation"] == "@1798761600"
    assert r.headers["Sunset"] == "Thu, 01 Jul 2027 00:00:00 GMT"
    assert 'rel="deprecation"' in r.headers["Link"]
    assert app.openapi()["paths"]["/api/cluster/ca"]["get"]["deprecated"] is True
    # Others are not marked.
    assert "Deprecation" not in TestClient(app).get("/api/session").headers
