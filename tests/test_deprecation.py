"""A deprecated operation says so in every answer (RFC 9745, RFC 8594) and in the API description."""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from opstend.api import deprecation
from opstend.api.app import build_app
from opstend.config import Config
from opstend.network import modules as network_modules
from opstend.runtime import Runtime


def test_what_is_deprecated_since_1_0() -> None:
    """Nothing was deprecated in 1.0. Network modules became network sources since, and
    the option of a fallback went with OpsTend's own vulnerability lookup."""
    assert set(deprecation.DEPRECATED) == {
        ("GET", "/api/network/modules"),
        ("PUT", "/api/vulnerability-data"),
    }
    assert all(entry.sunset is None for entry in deprecation.DEPRECATED.values())


def test_the_list_of_network_modules_says_it_is_deprecated() -> None:
    app = build_app(Runtime(Config(), demo=True))
    client = TestClient(app)
    client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
    old = client.get("/api/network/modules")
    assert old.status_code == 200 and old.headers["Deprecation"].startswith("@")
    assert "Sunset" not in old.headers
    new = client.get("/api/network/sources").json()
    # The same sources, with the ids and capability names of before.
    assert [e["name"] for e in old.json()] == [e["name"] for e in new]
    assert old.json() == network_modules.legacy(new)
    assert app.openapi()["paths"]["/api/network/modules"]["get"]["deprecated"] is True


def test_the_old_list_keeps_its_ids_and_capability_names() -> None:
    """Clients of `GET /api/network/modules` find a Linux router by its machine and a UniFi
    controller of the configuration file as before; new sources keep their ids."""
    entries = [
        {"id": "linux-router:linux:r1", "type": "linux-router", "host_id": "linux:r1",
         "origin": "router", "site": "default", "capabilities": ["firewall_block"]},
        {"id": "conf-hq", "type": "unifi", "origin": "file", "site": "hq",
         "capabilities": ["device_restart"]},
        {"id": "unifi-lab", "type": "unifi", "origin": "app", "site": "lab",
         "capabilities": ["device_restart"]},
        {"id": "snmp-sw", "type": "snmp", "origin": "app", "site": "hq", "capabilities": []},
    ]  # fmt: skip
    old = network_modules.legacy(entries)
    assert [(e["id"], e["capabilities"]) for e in old] == [
        ("linux:r1", ["block_between"]),
        ("unifi:hq", []),
        ("unifi-lab", []),
        ("snmp-sw", []),
    ]
    assert entries[0]["id"] == "linux-router:linux:r1"  # the new list is not changed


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
