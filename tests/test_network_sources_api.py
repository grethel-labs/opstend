"""Adding, listing and removing network sources through the API."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend import webtls
from opstend.api import network_sources_api
from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.config import Config
from opstend.network import modules as network_modules
from opstend.network.sources import registry
from opstend.runtime import Runtime

FIXTURE = Path(__file__).parent / "data" / "network" / "opnsense.json"


def signed_in(rt: Runtime, client: TestClient, role: str = "admin") -> None:
    client.headers["accept-language"] = "en"
    client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
    rt.store.put("user", "ada", {"id": "ada", "name": "Ada", "role": role, "lang": "en",
                                 "password": hash_password("pw" * 8)})  # fmt: skip
    r = client.post("/api/session", json={"username": "ada", "password": "pw" * 8})
    assert r.is_success
    client.headers["x-csrf-token"] = r.json().get("csrf") or client.headers["x-csrf-token"]


def test_the_demo_lists_its_sources_and_every_kind() -> None:
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        sources = client.get("/api/network/sources").json()
        assert {s["type"] for s in sources} == {"unifi", "snmp", "proxmox-firewall"}
        pve = next(s for s in sources if s["type"] == "proxmox-firewall")
        assert pve["origin"] == "proxmox" and pve["capabilities"] == []
        assert pve["counts"]["firewall"] == 4 and pve["about"]["official"] is True
        unifi = next(s for s in sources if s["type"] == "unifi")
        assert (
            unifi["ok"] and unifi["origin"] == "app" and "device_restart" in unifi["capabilities"]
        )
        assert unifi["about"]["official"] is False
        snmp = next(s for s in sources if s["type"] == "snmp")
        assert snmp["capabilities"] == [] and "links" in snmp["about"]["reads"]
        assert all("secret" not in json.dumps(s).lower() for s in sources)
        kinds = {k["type"]: k for k in client.get("/api/network/source-types").json()}
        assert set(kinds) == set(registry.TYPES)
        assert (
            next(f for f in kinds["unifi"]["fields"] if f["key"] == "api_key")["kind"] == "secret"
        )
        assert {f["key"] for f in kinds["opnsense"]["fields"]} == {"url", "api_key", "api_secret"}
        network = client.get("/api/network").json()
        basement = next(d for d in network["devices"] if d["name"] == "sw-basement")
        assert basement["sources"] == ["snmp-basement"]
        assert "forwards" in network


def test_only_an_admin_adds_and_the_fields_are_checked() -> None:
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        signed_in(rt, client, role="operator")
        body = {"type": "snmp", "name": "Hall", "values": {"address": "192.0.2.9",
                "version": "2c"}, "secrets": {"community": "c"}}  # fmt: skip
        assert client.post("/api/network/sources", json=body).status_code == 403
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        signed_in(rt, client)
        empty = client.post("/api/network/sources", json={**body, "secrets": {}})
        assert empty.status_code == 422 and "Community" in empty.json()["detail"]
        odd = client.post("/api/network/sources", json={**body, "values": {"shell": "x"}})
        assert odd.status_code == 422 and "shell" in odd.json()["detail"]
        # A secret may not be sent as a plain value, nor a plain value as a secret.
        leak = client.post("/api/network/sources", json={**body, "secrets": {"address": "x"}})
        assert leak.status_code == 422
        added = client.post("/api/network/sources", json=body)
        assert added.status_code == 201, added.text
        assert added.json()["id"] == "snmp-hall"
        assert client.post("/api/network/sources", json=body).status_code == 409
        doc = rt.store.get(network_modules.STORED, "snmp-hall")
        assert doc is not None and "c" not in doc["values"].values()
        assert json.loads(rt.vault.reveal(doc["secret_id"])) == {"community": "c"}
        listed = {s["id"]: s for s in client.get("/api/network/sources").json()}
        assert listed["snmp-hall"]["address"] == "192.0.2.9"
        gone = client.delete("/api/network/sources/snmp-hall")
        assert gone.status_code == 200
        assert rt.store.get("secret", doc["secret_id"]) is None
        assert "snmp-hall" not in {s["id"] for s in client.get("/api/network/sources").json()}
        assert client.delete("/api/network/sources/snmp-hall").status_code == 404


@pytest.mark.parametrize("private", [False, True])
def test_unifi_key_is_sealed_for_either_api(private: bool) -> None:
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        signed_in(rt, client)
        path = "/api/network/sources"
        values = {"url": "https://192.0.2.1", "unifi_auth": "api_key", "unifi_private": private}
        key = "test-network-api-key"
        body = {"type": "unifi", "name": "Home", "values": values, "secrets": {"api_key": key}}
        plain = {**body, "values": {**values, "api_key": key}}
        assert client.post(path, json=plain).status_code == 422
        insecure = {**body, "values": {**values, "url": "http://192.0.2.1"}}
        assert client.post(path, json=insecure).status_code == 422
        added = client.post(path, json=body)
        assert added.status_code == 201, added.text
        doc = rt.store.get(network_modules.STORED, added.json()["id"])
        assert doc is not None and doc["values"] == values
        assert json.loads(rt.vault.reveal(doc["secret_id"])) == {"api_key": key}
        response = client.get(path)
        assert key not in response.text
        listed = next(s for s in response.json() if s["id"] == doc["id"])
        assert listed["about"]["official"] is not private
        assert ("port_profile" in listed["capabilities"]) is private


@pytest.fixture
def live(monkeypatch: pytest.MonkeyPatch):
    """A real system whose OPNsense answers from the hand-written fixture."""
    fixture = json.loads(FIXTURE.read_text())
    keys = {"right": "secret"}

    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.headers.get("authorization")
            != httpx.BasicAuth("key", keys["right"])._auth_header
        ):
            return httpx.Response(401)
        value = fixture.get(request.url.path, "404")
        if isinstance(value, str):
            return httpx.Response(int(value))
        return httpx.Response(200, json=value)

    real = registry.build

    def build(*args, **kwargs):
        return real(*args, **{**kwargs, "transport": httpx.MockTransport(handler)})

    monkeypatch.setattr(network_sources_api.source_types, "build", build)

    pem = webtls.make(["192.0.2.1"])[0].decode()

    async def fingerprint(host: str, port: int, timeout: float = 10):
        return "AA:BB", pem

    monkeypatch.setattr(network_sources_api.scan, "certificate_fingerprint", fingerprint)
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        signed_in(rt, client)
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        yield rt, client, keys
        rt.demo = True


def test_a_source_is_read_once_before_it_is_kept(live) -> None:
    rt, client, keys = live
    body = {"type": "opnsense", "name": "Edge", "values": {"url": "https://192.0.2.1",
            "api_key": "key"}, "secrets": {"api_secret": "secret"}}  # fmt: skip
    # The certificate the person confirmed, or nothing is sent.
    assert client.post("/api/network/sources/certificate",
                       json={"url": "https://192.0.2.1"}).json() == {"fingerprint": "AA:BB"}  # fmt: skip
    unconfirmed = client.post("/api/network/sources", json=body)
    assert unconfirmed.status_code == 409
    other = client.post("/api/network/sources", json={**body, "fingerprint": "CC:DD"})
    assert other.status_code == 409 and "certificate" in other.json()["detail"]
    # A wrong secret is told as a sign-in problem, and nothing is kept.
    keys["right"] = "other"
    refused = client.post("/api/network/sources", json={**body, "fingerprint": "aa:bb"})
    assert refused.status_code == 422
    assert (
        refused.json()["detail"]
        == "The device refused the sign-in. Check user and password or key."
    )
    assert rt.store.get(network_modules.STORED, "opnsense-edge") is None
    assert not [s for s in rt.store.list("secret") if s["id"].startswith("netsrc-")]
    keys["right"] = "secret"
    added = client.post("/api/network/sources", json={**body, "fingerprint": "aa:bb"})
    assert added.status_code == 201, added.text
    assert added.json()["counts"]["devices"] == 1 and added.json()["counts"]["forwards"] == 1
    doc = rt.store.get(network_modules.STORED, "opnsense-edge")
    assert doc["cert_pem"].startswith("-----BEGIN CERTIFICATE-----")
    assert "secret" not in json.dumps(doc["values"])
    # The leader then reads it with the others.
    assert "opnsense-edge" in {s.id for s in network_modules.sources(rt)}
    assert any(e["action"] == "network.source.add" for e in rt.audit.entries())


def test_an_unreachable_source_gives_a_reason_not_an_exception_text(live, monkeypatch) -> None:
    _rt, client, _ = live

    async def nobody(host: str, port: int, timeout: float = 10):
        raise OSError("connection refused by 192.0.2.1 at /secret/path")

    monkeypatch.setattr(network_sources_api.scan, "certificate_fingerprint", nobody)
    r = client.post("/api/network/sources/certificate", json={"url": "https://192.0.2.1"})
    assert r.status_code == 409
    assert r.json()["detail"] == "The device does not answer at this address."
    for bad in ("ftp://192.0.2.1", "https://user@192.0.2.1", "https://a b"):
        r = client.post("/api/network/sources/certificate", json={"url": bad})
        assert r.status_code == 422
