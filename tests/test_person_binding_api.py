"""The routes for names that moved to another sign-in (see person_binding)."""

import pytest
from fastapi.testclient import TestClient

from appbao import real_runtime
from opstend import ai_keys, person_binding
from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.disaster import archive, copies
from opstend.subscriptions import store

PW = "a long enough password"
OLD, NEW = "oidc-old", "oidc-new"


@pytest.fixture
def rt(tmp_path, monkeypatch):
    runtime = real_runtime(tmp_path)
    monkeypatch.setattr(runtime, "fresh", lambda: False)
    for kind in (store.ENTRY, ai_keys.KIND):
        for doc in runtime.store.list(kind):
            runtime.store.delete(kind, doc["id"])
    people = {
        "boss": {"role": "admin"},
        OLD: {"role": "viewer", "source": "oidc", "directory_name": "anna"},
        NEW: {"role": "viewer", "source": "oidc", "directory_name": "anna"},
    }
    for uid, more in people.items():
        runtime.store.put(
            "user", uid, {"id": uid, "name": uid, "password": hash_password(PW), **more}
        )
    ident = "person:anna:spotify"
    runtime.store.put(
        store.ENTRY,
        ident,
        {"id": ident, "holder": "person:anna", "service": "spotify", "by": OLD, "fields": []},
    )
    return runtime


def signed_in(rt, name, n):
    client = TestClient(build_app(rt), client=(f"10.2.0.{n}", 4000))
    r = client.post("/api/session", json={"username": name, "password": PW})
    assert r.status_code == 200, r.text
    client.headers["x-csrf-token"] = r.json()["csrf"]
    return client


def ask(client, **more):
    body = {"accounts": [{"name": "anna", "uid": NEW}], "fresh": False, "your_password": PW, **more}
    return client.post("/api/people/sign-ins/release", json=body)


def test_the_other_sign_in_is_told_and_the_entries_stay_closed(rt):
    new = signed_in(rt, NEW, 1)
    assert new.get("/api/people/mine").json()["blocked"] == "other"
    assert new.get("/api/subscriptions/mine").json()["person"] is None
    assert new.put("/api/subscriptions/mine/spotify",
                   json={"fields": {"password": "made-up"}}).status_code == 409  # fmt: skip
    old = signed_in(rt, OLD, 2)
    assert old.get("/api/subscriptions/mine").json()["person"] == "anna"


def test_an_administrator_releases_with_the_code_or_after_the_delay(rt):
    boss = signed_in(rt, "boss", 3)
    listed = boss.get("/api/people/sign-ins").json()
    assert listed["waiting"] == [{"name": "anna", "uid": NEW, "reason": "other", "due_at": None,
                                  "email": "", "issuer": ""}]  # fmt: skip

    assert listed["recovery_code"] is False and listed["delay_hours"] == 72
    code, public = archive.new_kit()
    rt.store.set_meta(copies.KIT, f'{{"public": "{public}"}}')
    assert ask(boss, recovery_code=archive.new_kit()[0]).status_code == 403
    assert ask(boss).json() == {"released": False}
    old = signed_in(rt, OLD, 2)
    assert old.get("/api/people/mine").json()["asked_away"]
    assert signed_in(rt, NEW, 1).post("/api/people/mine/decline").status_code == 404
    assert old.post("/api/people/mine/decline").json() == {"declined": True}
    assert ask(boss, recovery_code=code).json() == {"released": True}
    assert signed_in(rt, NEW, 4).get("/api/subscriptions/mine").json()["person"] == "anna"
    assert code not in str(rt.audit.entries())


def test_only_a_person_in_the_web_app_and_only_what_is_listed(rt):
    assert signed_in(rt, NEW, 1).get("/api/people/sign-ins").status_code == 403
    boss = signed_in(rt, "boss", 3)
    body = {"accounts": [{"name": "anna", "uid": OLD}], "fresh": False, "your_password": PW}
    assert boss.post("/api/people/sign-ins/release", json=body).status_code == 409
    assert person_binding.owner(rt, "anna")[0] == OLD
