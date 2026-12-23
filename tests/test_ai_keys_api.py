"""The page "My API keys" through the API: own keys, an administrator sees all."""

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.workloads import emergency
from test_ai_keys import world  # noqa: F401 - fixture
from test_directory_groups import fleet  # noqa: F401 - fixture
from test_freeipa import trust  # noqa: F401 - fixture

PW = "a long enough password"


@pytest.fixture
async def app(world):  # noqa: F811
    rt, _ipa, gw = world
    people = {
        "ada": {"role": "ai", "source": "oidc", "directory_name": "ada"},
        "nested": {"role": "ai", "source": "oidc", "directory_name": "nested"},
        "local": {"role": "admin"},
    }
    for uid, more in people.items():
        await rt.write({"op": "put", "kind": "user", "id": uid, "data": {
            "id": uid, "name": uid, "password": hash_password(PW), **more}})  # fmt: skip
    return build_app(rt), rt, gw


def signed_in(app, name, n):
    client = TestClient(app, client=(f"10.1.0.{n}", 4000))
    r = client.post("/api/session", json={"username": name, "password": PW})
    assert r.status_code == 200, r.text
    client.headers["x-csrf-token"] = r.json()["csrf"]
    return client


async def test_a_person_makes_sees_and_revokes_their_own_key(app):
    app, _rt, gw = app
    ada = signed_in(app, "ada", 1)
    made = ada.post("/api/ai-keys", json={"name": "Laptop"})
    assert made.status_code == 200, made.text
    assert made.json()["key"].startswith("gwp_")
    page = ada.get("/api/ai-keys").json()
    assert page["person"] == "ada" and not page["admin"]
    assert [k["name"] for k in page["keys"]] == ["Laptop"]
    assert "key" not in page["keys"][0]
    assert ada.get("/api/ai-keys?all=true").status_code == 403
    assert ada.get("/api/ai-keys/publication").status_code == 403
    assert ada.delete(f"/api/ai-keys/{made.json()['id']}").status_code == 200
    assert gw.keys == {}


async def test_nobody_revokes_another_persons_key_but_an_administrator(app):
    app, _rt, gw = app
    ada, nested = signed_in(app, "ada", 1), signed_in(app, "nested", 2)
    key_id = ada.post("/api/ai-keys", json={"name": "x"}).json()["id"]
    assert nested.delete(f"/api/ai-keys/{key_id}").status_code == 404
    assert nested.get("/api/ai-keys").json()["keys"] == []
    boss = signed_in(app, "local", 3)
    every = boss.get("/api/ai-keys?all=true").json()
    assert every["admin"] and [k["person"] for k in every["keys"]] == ["ada"]
    assert boss.delete(f"/api/ai-keys/{key_id}").status_code == 200
    assert gw.keys == {}


async def test_a_local_account_has_no_keys_and_is_told_why(app):
    app, _rt, _gw = app
    boss = signed_in(app, "local", 3)
    page = boss.get("/api/ai-keys").json()
    assert page["person"] is None and page["keys"] == []
    refused = boss.post("/api/ai-keys", json={"name": "x"})
    assert refused.status_code == 409 and "Directory" in refused.json()["detail"]
    assert boss.get("/api/ai-keys/publication").status_code == 200


async def test_who_left_the_group_cannot_make_a_key(app, world):  # noqa: F811
    app, _rt, gw = app
    _, ipa, _ = world
    ipa.users["nested"] = (["ipausers"], [], False)
    nested = signed_in(app, "nested", 2)
    refused = nested.post("/api/ai-keys", json={"name": "x"})
    assert refused.status_code == 409 and gw.keys == {}


async def test_why_the_keys_cannot_be_listed_is_told_without_the_gateways_inner_error(
    app, monkeypatch, caplog
):
    app, _rt, _gw = app
    ada = signed_in(app, "ada", 1)
    assert ada.put("/api/session/lang", json={"lang": "en"}).status_code == 200

    def answers(status, message):
        answer = httpx.Response(status, json={"error": {"message": message}})
        monkeypatch.setattr(emergency, "transport", httpx.MockTransport(lambda _request: answer))
        return ada.get("/api/ai-keys")

    # A refusal is written for who asked.
    said = answers(403, "person keys are switched off")
    assert said.json()["problem"] == "AI gateway refused: person keys are switched off"
    # Its own failure is not.
    said = answers(500, "cannot open /data/keys.db at 192.0.2.7")
    assert said.status_code == 200 and said.json()["problem"] == "AI gateway refused: 500"
    assert "keys.db" not in said.text and "keys.db" in caplog.text
