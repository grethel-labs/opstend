"""The role `ai`: below viewer. Such a person sees their API keys and their account, and
nothing of the fleet: not in the API, the live stream, MCP or with an API token."""

import re

import httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from opstend.api.app import AI_PATHS, build_app
from opstend.api.auth import RANK, Role, hash_password, new_api_token
from opstend.config import Config
from opstend.identity import oidc
from opstend.runtime import Runtime
from test_oidc import ISSUER, Provider, sign_in

PW = "a long enough password"


@pytest.fixture
def app_and_runtime(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    app = build_app(rt)
    with TestClient(app):
        for uid, role in (("ada", "ai"), ("boss", "admin")):
            rt.store.put(
                "user",
                uid,
                {"id": uid, "name": uid, "role": role, "password": hash_password(PW)},
            )
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        yield app, rt
        rt.demo = True


def signed_in(app, name, address="10.1.0.9"):
    client = TestClient(app, client=(address, 4000))
    r = client.post("/api/session", json={"username": name, "password": PW})
    assert r.status_code == 200, r.text
    client.headers["x-csrf-token"] = r.json()["csrf"]
    return client


def test_the_role_ai_is_below_viewer():
    assert RANK[Role.AI] < RANK[Role.VIEWER]
    settings = oidc.Settings(admins=["admins"], viewers=["family"], ai=["ai"])
    assert settings.role_for(["ai"]) == Role.AI
    assert settings.role_for(["ai", "family"]) == Role.VIEWER
    assert settings.role_for(["ai", "admins"]) == Role.ADMIN
    assert settings.role_for(["other"]) is None


def allowed_for_ai(path: str) -> bool:
    return any(re.fullmatch(p, path) for p in AI_PATHS)


def test_a_person_with_role_ai_reaches_only_keys_and_account(app_and_runtime):
    app, _ = app_and_runtime
    ada = signed_in(app, "ada")
    me = ada.get("/api/session").json()
    assert me["role"] == "ai"
    leaked = []
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/"):
            continue
        url = re.sub(r"\{[^}]+\}", "x", route.path)
        if allowed_for_ai(url):
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            response = ada.request(method, url, json={})
            if response.status_code != 403:
                leaked.append((method, route.path, response.status_code))
    assert not leaked, leaked
    assert ada.get("/api/stream").status_code == 403
    assert ada.get("/metrics").status_code == 403
    # Language and account are theirs.
    assert ada.put("/api/session/lang", json={"lang": "en"}).status_code == 200
    assert ada.get("/api/account/security").status_code == 200
    assert ada.delete("/api/session").status_code == 200


def test_tokens_of_a_person_with_role_ai_open_nothing(app_and_runtime):
    app, rt = app_and_runtime
    for kind in ("api", "ai"):
        token, token_id, public = new_api_token()
        rt.store.put(
            "api_token",
            token_id,
            {"id": token_id, "name": f"t-{kind}", "role": "viewer", "public": public,
             "created_by": "ada", "kind": kind},
        )  # fmt: skip
        client = TestClient(app, headers={"authorization": f"Bearer {token}"})
        if kind == "api":
            assert client.get("/api/hosts").status_code == 401
            assert client.get("/api/ai-keys").status_code in (401, 403)
        else:
            r = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"accept": "application/json, text/event-stream"},
            )
            assert r.status_code in (401, 403), r.text


def test_signing_in_through_the_directory_keeps_the_directory_name(monkeypatch):
    provider = Provider()
    provider.claims = {"sub": "u-7", "preferred_username": "Ada.L", "groups": ["ai"]}
    monkeypatch.setattr(oidc, "TRANSPORT", httpx.MockTransport(provider.handle))
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    app = build_app(rt)
    with TestClient(app):
        rt.store.set_meta(
            oidc.META,
            oidc.Settings(
                enabled=True, issuer=ISSUER, client_id="opstend", admins=["ops"], ai=["ai"]
            ).model_dump_json(),
        )
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        client = TestClient(app, base_url="https://opstend.example")
        _, back = sign_in(client, provider)
        assert back.status_code == 303
        me = client.get("/api/session").json()
        assert me["role"] == "ai"
        assert rt.store.get("user", me["user"])["directory_name"] == "Ada.L"
        assert client.get("/api/hosts").status_code == 403
        rt.demo = True
