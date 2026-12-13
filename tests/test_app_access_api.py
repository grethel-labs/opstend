"""The API of application accesses: who may call it, what it answers once, and that no
role ID, secret ID, root token or value reaches the state, the audit log or a log line.
"""

import asyncio
import json
import logging

import httpx
import pytest

from appbao import OLD_RULES, in_use, install, on_host, real_runtime
from opstend import appaccess
from opstend.api.app import build_app
from opstend.api.auth import hash_password

PASSWORD = "admin password long"


@pytest.fixture
def rt(tmp_path):
    return real_runtime(tmp_path)


@pytest.fixture
def bao(monkeypatch):
    return install(monkeypatch)


@pytest.fixture
async def admin(rt, monkeypatch):
    monkeypatch.setattr(rt, "fresh", lambda: False)
    rt.store.put("user", "boss", {"id": "boss", "name": "Boss", "role": "admin",
                                  "password": hash_password(PASSWORD)})  # fmt: skip
    transport = httpx.ASGITransport(app=build_app(rt), client=("10.1.0.1", 4000))
    async with httpx.AsyncClient(transport=transport, base_url="http://opstend") as client:
        r = await client.post("/api/session", json={"username": "Boss", "password": PASSWORD})
        assert r.status_code == 200, r.text
        client.headers["x-csrf-token"] = r.json()["csrf"]
        yield client


async def test_an_access_and_its_values_through_the_api(rt, bao, admin, caplog):
    caplog.set_level(logging.DEBUG)
    await in_use(rt, bao)
    seen = (await admin.get("/api/secrets/apps")).json()
    assert seen["rights"]["state"] == "ok" and seen["accesses"] == []
    made = await admin.post("/api/secrets/apps", json={"name": "workstation"})
    assert made.status_code == 200, made.text
    assert made.headers["cache-control"] == "no-store"
    ids = made.json()
    assert ids["role_id"] == "rid-workstation" and ids["secret_id"]
    listed = (await admin.get("/api/secrets/apps")).json()["accesses"]
    assert [(a["name"], a["prefixes"], a["present"]) for a in listed] == [
        ("workstation", ["apps/workstation/"], True)
    ]
    gen = await admin.post("/api/secrets/apps/workstation/values",
                           json={"path": "ws-tv/tv", "field": "password", "generate": True})  # fmt: skip
    assert gen.status_code == 200, gen.text
    generated = gen.json()["value"]
    assert len(generated) == 32 and gen.headers["cache-control"] == "no-store"
    typed = await admin.post("/api/secrets/apps/workstation/values",
                             json={"path": "ws-main/anna", "field": "password",
                                   "value": "typed-secret-1"})  # fmt: skip
    assert typed.status_code == 200 and typed.json()["value"] is None
    values = (await admin.get("/api/secrets/apps/workstation/values")).json()
    assert [(v["path"], v["fields"]) for v in values] == [
        ("ws-main/anna", ["password"]),
        ("ws-tv/tv", ["password"]),
    ]
    shown = await admin.post("/api/secrets/apps/workstation/values/reveal",
                             json={"path": "ws-main/anna", "field": "password"})  # fmt: skip
    assert shown.json()["value"] == "typed-secret-1"
    again = (await admin.post("/api/secrets/apps/workstation/secret-id", json={})).json()
    assert again["secret_id"] != ids["secret_id"]
    gone = await admin.post("/api/secrets/apps/workstation/values/remove",
                            json={"path": "ws-tv/tv"})  # fmt: skip
    assert gone.status_code == 200
    assert (await admin.delete("/api/secrets/apps/workstation")).status_code == 200
    assert (await admin.get("/api/secrets/apps")).json()["accesses"] == []
    # Nothing secret in the state, the audit log or a log line.
    secret = [ids["role_id"], ids["secret_id"], again["secret_id"], generated, "typed-secret-1"]
    stored = json.dumps(rt.store.dump())
    audit = json.dumps(rt.audit.entries(limit=200))
    logged = caplog.text
    for value in secret:
        assert value not in stored and value not in audit and value not in logged, value
    actions = [r["action"] for r in rt.audit.entries(limit=200)]
    for action in ("secrets.app_access.create", "secrets.app_access.renew",
                   "secrets.app_access.remove", "secrets.app_value.put",
                   "secrets.app_value.reveal", "secrets.app_value.remove"):  # fmt: skip
        assert action in actions
    created = next(r for r in rt.audit.entries(limit=200)
                   if r["action"] == "secrets.app_access.create")  # fmt: skip
    assert created["target"] == "app_access/workstation" and not created["detail"]


async def test_bad_names_and_prefixes_are_refused_by_the_api(rt, bao, admin):
    await in_use(rt, bao)
    for body in ({"name": "Work"}, {"name": "ws", "prefixes": ["apps/other/"]},
                 {"name": "ws", "prefixes": ["apps/ws/../x/"]}, {"name": "ws", "prefixes": ["*"]},
                 {"name": "ws", "cidrs": ["not a network"]}):  # fmt: skip
        r = await admin.post("/api/secrets/apps", json=body)
        assert r.status_code == 422, (body, r.text)
    assert not bao.app_roles
    r = await admin.post("/api/secrets/apps/ws/values", json={"path": "a", "field": "f",
                                                               "value": "v"})  # fmt: skip
    assert r.status_code == 404


async def test_the_rights_are_upgraded_through_the_api_without_leaving_a_trace(
    rt,
    bao,
    admin,
    caplog,
):
    caplog.set_level(logging.DEBUG)
    await in_use(rt, bao, unseal="manual", shares=3, threshold=2)
    bao.policies["opstend"] = OLD_RULES
    on_host(rt, bao, socket=False)
    seen = (await admin.get("/api/secrets/apps")).json()["rights"]
    assert seen["state"] == "update" and seen["workload"] == "openbao"
    first = await admin.post("/api/secrets/rights", json={"shares": ["share-0", "share-1"]})
    assert first.status_code == 409 and "socket" in first.text.lower()
    on_host(rt, bao)
    assert (await admin.get("/api/secrets/apps")).json()["rights"]["state"] == "missing"
    few = await admin.post("/api/secrets/rights", json={"shares": ["share-0"]})
    assert few.status_code == 422
    started = await admin.post("/api/secrets/rights", json={"shares": ["share-0", "share-1"]})
    assert started.status_code == 200, started.text
    await rt.tasks.wait(started.json()["id"])
    task = (await admin.get(f"/api/onboarding/tasks/{started.json()['id']}")).json()
    assert task["state"] == "done", task
    assert (await admin.get("/api/secrets/apps")).json()["rights"]["state"] == "ok"
    assert bao.ever_root and not bao.root_tokens
    for text in (json.dumps(rt.store.dump()), json.dumps(rt.audit.entries(limit=200)),
                 caplog.text, json.dumps(task)):  # fmt: skip
        assert "share-0" not in text and "s.root" not in text and "o" * 28 not in text
    assert any(r["action"] == "secrets.rights" for r in rt.audit.entries(limit=50))


async def test_the_demo_shows_an_access_and_keeps_values_in_memory():
    from fastapi.testclient import TestClient

    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        seen = client.get("/api/secrets/apps").json()
        assert seen["rights"]["state"] == "ok"
        assert [a["name"] for a in seen["accesses"]] == ["workstation"]
        made = client.post(
            "/api/secrets/apps/workstation/values",
            json={"path": "ws-main/ben", "field": "password", "generate": True},
        )
        shown = client.post("/api/secrets/apps/workstation/values/reveal",
                            json={"path": "ws-main/ben", "field": "password"})  # fmt: skip
        assert shown.json()["value"] == made.json()["value"]
        assert asyncio.iscoroutinefunction(appaccess.create)


def test_an_application_cannot_take_the_name_of_an_access():
    from fastapi.testclient import TestClient

    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        ask = {"adapter": "whoami", "id": "workstation", "name": "Workstation",
               "host": "linux:nuc-c", "settings": {}}  # fmt: skip
        for url in ("/api/workloads/preview", "/api/workloads"):
            answer = client.post(url, json=ask)
            assert answer.status_code == 409, answer.text
            assert "already used" in answer.json()["detail"]
        assert rt.store.get("workload", "workstation") is None
