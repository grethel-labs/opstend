import asyncio
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from opstend import setup
from opstend.api.app import build_app
from opstend.client import Client
from opstend.cluster.discovery import classify_opstend
from opstend.config import Config
from opstend.declare import apply as engine
from opstend.declare.schema import File
from opstend.demo.onboarding import FINGERPRINT
from opstend.runtime import Runtime


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.01)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt
        yield c


def bearer(client, token):
    """A client that only has the token: no cookie, no CSRF header."""
    other = TestClient(client.app)
    other.headers["authorization"] = f"Bearer {token}"
    return other


def make(client, **kw):
    return client.post("/api/tokens", json={"name": "ci", **kw}).json()


def test_api_tokens_work_without_cookie_and_are_limited_by_role(client):
    made = make(client, role="viewer")
    assert made["token"].startswith("ot_")
    stored = client.rt.store.get("api_token", made["id"])
    assert made["token"].split("_", 2)[2] not in str(stored), "the secret is not stored"
    listed = client.get("/api/tokens").json()
    assert listed[0]["name"] == "ci" and "public" not in listed[0]
    viewer = bearer(client, made["token"])
    assert viewer.get("/api/hosts").status_code == 200
    assert viewer.post("/api/network/explain", json={"src": "a", "dst": "b"}).status_code != 401
    assert viewer.post("/api/onboarding/scan", json={}).status_code == 403
    assert client.delete(f"/api/tokens/{made['id']}").json() == {"revoked": True}
    assert viewer.get("/api/hosts").status_code == 401


def test_an_admin_token_cannot_manage_tokens_and_expires(client):
    made = make(client, role="admin", days=1)
    admin = bearer(client, made["token"])
    assert admin.post("/api/onboarding/scan", json={}).status_code == 202
    assert admin.post("/api/tokens", json={"name": "child"}).status_code == 403
    assert admin.delete(f"/api/tokens/{made['id']}").status_code == 403
    record = client.rt.store.get("api_token", made["id"])
    client.rt.store.put("api_token", made["id"], {**record, "expires": time.time() - 1})
    assert admin.get("/api/hosts").status_code == 401
    assert bearer(client, "ot_nope_nope").get("/api/hosts").status_code == 401


def test_a_token_never_has_more_rights_than_its_creator_has_now(client):
    made = make(client, role="admin")
    record = client.rt.store.get("api_token", made["id"])
    client.rt.store.put("user", "bob", {"id": "bob", "name": "Bob", "role": "viewer"})
    client.rt.store.put("api_token", made["id"], {**record, "created_by": "bob"})
    token = bearer(client, made["token"])
    assert token.get("/api/hosts").status_code == 200
    assert token.post("/api/onboarding/scan", json={}).status_code == 403
    client.rt.store.delete("user", "bob")
    # In the demo a missing owner is the demo account; on a real node the token stops.
    client.rt.demo = False
    assert token.get("/api/hosts").status_code == 401


def test_a_forged_request_with_a_cookie_still_needs_the_csrf_header(client):
    client.headers.pop("x-csrf-token")
    assert client.post("/api/tokens", json={"name": "x"}).status_code == 403


def test_setup_code_and_staged_join(tmp_path):
    code = setup.ensure_code(tmp_path)
    assert setup.ensure_code(tmp_path) == code and len(setup.normalize(code)) == 12
    assert setup.matches(tmp_path, code.lower().replace("-", " "))
    assert not setup.matches(tmp_path, "2222-2222-2222")
    assert (tmp_path / "setup-code").stat().st_mode & 0o077 == 0
    # An interrupted join is discarded; a complete one replaces the old identity.
    (tmp_path / "cluster").mkdir()
    (tmp_path / "cluster" / "node.crt").write_text("old")
    (tmp_path / "state.db").write_text("old state")
    (tmp_path / "audit.db").write_text("history")
    (tmp_path / "join-staging" / "cluster").mkdir(parents=True)
    (tmp_path / "join-staging" / "cluster" / "node.crt").write_text("new")
    assert setup.apply_pending_join(tmp_path) is False
    assert (tmp_path / "cluster" / "node.crt").read_text() == "old"
    (tmp_path / "join-staging" / "cluster").mkdir(parents=True)
    (tmp_path / "join-staging" / "cluster" / "node.crt").write_text("new")
    setup.choose_node_name(tmp_path, "pi-2")
    setup.mark_ready(tmp_path)
    assert setup.apply_pending_join(tmp_path) is True
    assert (tmp_path / "cluster" / "node.crt").read_text() == "new"
    assert not (tmp_path / "state.db").exists() and (tmp_path / "audit.db").exists()
    config = Config()
    setup.apply_node_name(tmp_path, config)
    assert config.node.id == "node-pi-2"
    with pytest.raises(ValueError):
        setup.choose_node_name(tmp_path, "../x")


def test_the_scan_recognises_a_waiting_opstend():
    answer = (200, {}, b'{"user": null, "setup": true, "version": "0.6.0"}')
    assert classify_opstend(answer) == {"state": "fresh", "version": "0.6.0"}
    assert classify_opstend((200, {}, b'{"user": null, "setup": false, "version": "1"}')) == {
        "state": "set up",
        "version": "1",
    }
    assert classify_opstend((200, {}, b'{"meta": {}}')) is None


def test_apply_files_refuse_secrets_in_plain_text():
    base = {"opstend": "opstend/v1"}
    host = {"name": "a", "address": "10.0.0.2", "fingerprint": "SHA256:x"}
    for login in ({"password": "hunter2"}, {"password": {"value": "hunter2"}}, {}):
        with pytest.raises(ValidationError):
            File.model_validate({**base, "hosts": [{**host, "login": login}]})
    with pytest.raises(ValidationError, match="exactly one"):
        File.model_validate({**base, "setup": {}})
    with pytest.raises(ValidationError, match="not listed under proxmox"):
        File.model_validate({**base, "proxmox_clusters": [{"name": "h", "nodes": ["a", "b"]}]})
    with pytest.raises(ValidationError, match="more than once"):
        File.model_validate({**base, "apps": [{"id": "x", "app": "whoami"}] * 2})


async def test_apply_creates_what_is_missing_and_then_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("HOST_PASSWORD", "one-time-password")
    monkeypatch.setenv("PVE_PASSWORD", "root-password-1")
    file = File.model_validate(
        {
            "opstend": "opstend/v1",
            "hosts": [
                {
                    "name": "minipc",
                    "address": "10.20.10.44",
                    "fingerprint": FINGERPRINT,
                    "login": {"password": {"env": "HOST_PASSWORD"}},
                }
            ],
            "proxmox": [
                {
                    "name": "pve-new",
                    "address": "10.20.10.31",
                    "fingerprint": "7C:1E:" + ":".join(["A4"] * 30),
                    "password": {"env": "PVE_PASSWORD"},
                }
            ],
            "apps": [
                {"id": "wer-bin-ich", "app": "whoami", "host": "minipc"},
                {"id": "mqtt-broker", "app": "mosquitto", "host": "host-b"},
            ],
        }
    )
    rt = Runtime(Config(), demo=True, demo_delay=0.01)
    app = build_app(rt)
    await rt.start()
    try:
        async with Client("http://test", transport=httpx.ASGITransport(app=app)) as api:
            await api.session()
            first = await engine.plan(api, file, tmp_path)
            assert [(c.name, c.op) for c in first] == [
                ("minipc", "create"),
                ("pve-new", "create"),
                ("wer-bin-ich", "create"),
                ("mqtt-broker", "move"),
            ]
            lines: list[str] = []
            assert await asyncio.wait_for(engine.apply(api, first, lines.append), 60) == 4
            again = await engine.plan(api, file, tmp_path)
            assert [c.op for c in again] == ["unchanged"] * 4, [(c.name, c.detail) for c in again]
        assert "one-time-password" not in str(rt.store.dump())
    finally:
        await rt.stop()


async def test_apply_stops_at_a_wrong_fingerprint_before_any_password_is_sent(tmp_path):
    file = File.model_validate(
        {
            "opstend": "opstend/v1",
            "hosts": [
                {
                    "name": "minipc",
                    "address": "10.20.10.44",
                    "fingerprint": "SHA256:somebody-else",
                    "login": {"password": {"file": "missing"}},
                }
            ],
        }
    )
    rt = Runtime(Config(), demo=True, demo_delay=0.01)
    app = build_app(rt)
    await rt.start()
    try:
        async with Client("http://test", transport=httpx.ASGITransport(app=app)) as api:
            await api.session()
            changes = await engine.plan(api, file, tmp_path)
            with pytest.raises(Exception, match="host key"):
                await engine.apply(api, changes, print)
    finally:
        await rt.stop()


@pytest.mark.parametrize(("header", "lang"), [("en-US,en;q=0.9", "en"), ("de-DE", "de")])
def test_the_first_account_speaks_the_language_of_the_setup_page(monkeypatch, header, lang):
    from fastapi.testclient import TestClient

    from opstend.api.app import build_app
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        monkeypatch.setattr(rt, "fresh", lambda: True)
        r = client.post(
            "/api/setup",
            json={"username": "Admin", "password": "long enough password", "code": ""},
            headers={"accept-language": header},
        )
        assert r.status_code == 200, r.text
        assert r.json()["lang"] == lang
        assert rt.store.get("user", "admin")["lang"] == lang


@pytest.mark.parametrize(("secrets", "provider", "chosen_by"),
                         [("openbao", "managed", "admin"), ("own", "external", "")])  # fmt: skip
def test_the_first_account_chooses_where_secrets_are_kept(
    monkeypatch, secrets, provider, chosen_by
):
    from fastapi.testclient import TestClient

    from opstend import secretstore
    from opstend.api.app import build_app
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        monkeypatch.setattr(rt, "fresh", lambda: True)
        body = {"username": "Admin", "password": "long enough password", "code": "",
                "secrets": secrets}  # fmt: skip
        assert client.post("/api/setup", json=body).status_code == 200
        settings = secretstore.load(rt)
        # The choice of OpsTend running OpenBao approves its setup job (`secretstore.setup`).
        assert (settings.provider, settings.chosen_by) == (provider, chosen_by)
