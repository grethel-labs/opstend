"""Several accounts: who may do what, and that changes count at once."""

import re
import time

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from opstend import second_factor
from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.config import Config
from opstend.runtime import Runtime

ADMIN_PW = "admin password long"
PW = "a long enough password"


@pytest.fixture
def app_and_runtime(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    app = build_app(rt)
    with TestClient(app):
        rt.store.put(
            "user",
            "boss",
            {"id": "boss", "name": "Boss", "role": "admin", "password": hash_password(ADMIN_PW)},
        )
        # Accounts are checked like on a real system.
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        yield app, rt
        rt.demo = True


def signed_in(app, name, password, address="10.1.0.1"):
    client = TestClient(app, client=(address, 4000))
    r = client.post("/api/session", json={"username": name, "password": password})
    assert r.status_code == 200, r.text
    client.headers["x-csrf-token"] = r.json()["csrf"]
    return client


def add(boss, name, role):
    r = boss.post(
        "/api/users",
        json={"username": name, "password": PW, "role": role, "your_password": ADMIN_PW},
    )
    assert r.status_code == 200, r.text


# Writes a viewer may send: signing in and out, one's own language and password, and
# two that only compute an answer.
VIEWER_MAY = {
    ("POST", "/api/session"),
    ("DELETE", "/api/session"),
    ("PUT", "/api/session/lang"),
    ("POST", "/api/network/explain"),
    ("POST", "/api/zorec"),
    # A look-only AI access asks Zorec there; a viewer prepares nothing (test_zorec_agents.py).
    ("POST", "/api/zorec/agent"),
    ("PUT", "/api/account/password"),
    ("POST", "/api/account/second-factor"),
    ("POST", "/api/account/second-factor/confirm"),
    ("POST", "/api/account/second-factor/off"),
    ("POST", "/api/account/second-factor/recovery-codes"),
    # One's own API keys for the AI models (only for people from the Directory).
    ("POST", "/api/ai-keys"),
    ("DELETE", "/api/ai-keys/{key_id}"),
    # One's own subscription credentials (only for people from the Directory).
    ("PUT", "/api/subscriptions/mine/{service}"),
    ("DELETE", "/api/subscriptions/mine/{service}"),
    ("POST", "/api/subscriptions/mine/{service}/reveal"),
    # Taking back one's own yes (only the person asked, else 404 or 409:
    # test_subscription_agreements.py).
    ("POST", "/api/subscriptions/agreements/{ident}/withdraw"),
    ("POST", "/api/subscriptions/agreements/{ident}/remove-value"),
    # Saying no to handing one's own user name to another account (only the account that
    # has the name, else 404: test_person_binding_api.py).
    ("POST", "/api/people/mine/decline"),
    # That one saw how a firewall enabling ended: hides it for this account only.
    ("POST", "/api/proxmox/firewall/{cluster_id}/jobs/{job_id}/seen"),
    # Notifications in one's own browser.
    ("POST", "/api/push/subscriptions"),
    ("POST", "/api/push/unsubscribe"),
    ("POST", "/api/push/test"),
    # Proven by a one-time code or the setup code, not by a session.
    ("POST", "/api/cluster/join"),
    ("POST", "/api/setup"),
    ("POST", "/api/setup/join"),
    ("POST", "/api/setup/outside/copies"),
    ("POST", "/api/setup/outside"),
}


def writes(app):
    for route in app.routes:
        if isinstance(route, APIRoute):
            for method in sorted(route.methods - {"GET", "HEAD", "OPTIONS"}):
                yield method, route.path


def test_a_viewer_can_change_nothing(app_and_runtime):
    """Roles existed before there was a second account; this checks every write."""
    app, rt = app_and_runtime
    add(signed_in(app, "boss", ADMIN_PW), "vera", "viewer")
    vera = signed_in(app, "vera", PW, "10.1.0.2")
    before = rt.store.dump()["docs"]
    allowed = []
    for method, path in writes(app):
        if (method, path) in VIEWER_MAY:
            continue
        url = re.sub(r"\{[^}]+\}", "x", path)
        response = vera.request(method, url, json={})
        if response.status_code != 403:
            allowed.append((method, path, response.status_code))
    # A body that does not fit is refused before the role is looked at; send none that does.
    refused_late = [a for a in allowed if a[2] == 422]
    assert not [a for a in allowed if a[2] != 422], allowed
    for method, path, _ in refused_late:
        assert needs_more_than_viewing(app, method, path), (method, path)
    assert rt.store.dump()["docs"].keys() == before.keys()


def roles_required(dependant):
    for sub in dependant.dependencies:
        yield getattr(sub.call, "required_role", None)
        yield from roles_required(sub)


def needs_more_than_viewing(app, method, path):
    return any(
        role and not role.startswith("viewer")
        for route in app.routes
        if isinstance(route, APIRoute) and route.path == path and method in route.methods
        for role in roles_required(route.dependant)
    )


def test_an_operator_approves_changes_but_not_what_needs_an_administrator(app_and_runtime):
    app, rt = app_and_runtime
    boss = signed_in(app, "boss", ADMIN_PW)
    add(boss, "otto", "operator")
    otto = signed_in(app, "otto", PW, "10.1.0.3")
    assert otto.get("/api/users").status_code == 403
    assert otto.post("/api/cluster/nodes/x/remove", json={}).status_code == 403
    assert otto.get("/api/notifications").status_code == 403
    free = next(
        n["id"]
        for n in boss.get("/api/cluster").json()["nodes"]
        if not boss.get(f"/api/cluster/nodes/{n['id']}/removal").json()["blockers"]
    )
    job = boss.post(f"/api/cluster/nodes/{free}/remove", json={}).json()
    refused = otto.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert refused.status_code == 403 and rt.store.get("node", free)


def test_changing_and_removing_accounts_counts_at_once(app_and_runtime):
    app, rt = app_and_runtime
    boss = signed_in(app, "boss", ADMIN_PW)
    add(boss, "Otto", "operator")
    otto = signed_in(app, "otto", PW, "10.1.0.3")
    token = rt.store.get("user", "otto")
    assert token["name"] == "Otto" and PW not in str(token)
    confirm = {"your_password": ADMIN_PW}
    assert boss.put("/api/users/otto", json={**confirm, "role": "viewer"}).status_code == 200
    # The old session ends; signing in again gives the new role.
    assert otto.get("/api/overview").status_code == 401
    otto = signed_in(app, "otto", PW, "10.1.0.3")
    assert otto.get("/api/session").json()["role"] == "viewer"
    assert boss.post("/api/users/otto/remove", json=confirm).status_code == 200
    assert otto.get("/api/overview").status_code == 401
    gone = TestClient(app).post("/api/session", json={"username": "otto", "password": PW})
    assert gone.status_code == 401


def test_a_change_made_on_another_node_ends_the_session_here_too(app_and_runtime):
    app, rt = app_and_runtime
    add(signed_in(app, "boss", ADMIN_PW), "otto", "admin")
    otto = signed_in(app, "otto", PW, "10.1.0.3")
    # As it arrives from the replicated store: only the document changes.
    rt.store.put("user", "otto", rt.store.get("user", "otto") | {"role": "viewer"})
    assert otto.get("/api/users").status_code == 403
    rt.store.delete("user", "otto")
    assert otto.get("/api/overview").status_code == 401


def test_accounts_are_protected(app_and_runtime):
    app, _ = app_and_runtime
    boss = signed_in(app, "boss", ADMIN_PW)
    new = {"username": "eve", "password": PW, "role": "admin"}
    assert boss.post("/api/users", json={**new, "your_password": "wrong"}).status_code == 403
    confirm = {"your_password": ADMIN_PW}
    for body, status in (
        ({**new, "username": "../x"}, 422),
        ({**new, "password": "short"}, 422),
        ({**new, "username": "BOSS"}, 409),
        ({**new, "username": "demo"}, 409),
    ):
        assert boss.post("/api/users", json={**body, **confirm}).status_code == status, body
    assert boss.put("/api/users/boss", json={**confirm, "role": "viewer"}).status_code == 409
    assert boss.post("/api/users/boss/remove", json=confirm).status_code == 409
    listed = boss.get("/api/users").text
    assert "scrypt" not in listed and "password" not in listed
    token = boss.post("/api/tokens", json={"name": "ci", "role": "admin", "days": 1}).json()
    scripted = TestClient(app)
    headers = {"authorization": f"Bearer {token['token']}"}
    assert scripted.get("/api/users", headers=headers).status_code == 403
    assert scripted.put("/api/account/password", headers=headers, json={}).status_code in (403, 422)


def test_everyone_changes_their_own_password_and_other_sessions_end(app_and_runtime):
    app, _ = app_and_runtime
    add(signed_in(app, "boss", ADMIN_PW), "vera", "viewer")
    first = signed_in(app, "vera", PW, "10.1.0.2")
    second = signed_in(app, "vera", PW, "10.1.0.4")
    new = "an even longer password"
    wrong = first.put("/api/account/password", json={"current": "nope", "new": new})
    assert wrong.status_code == 403
    assert first.put("/api/account/password", json={"current": PW, "new": new}).status_code == 200
    assert first.get("/api/overview").status_code == 200
    assert second.get("/api/overview").status_code == 401
    assert first.get("/api/account/security").json()["second_factor"] is False
    signed_in(app, "vera", new, "10.1.0.5")


def test_turning_on_a_second_factor_ends_sessions_on_every_node(app_and_runtime):
    app, rt = app_and_runtime
    here = signed_in(app, "boss", ADMIN_PW)
    elsewhere = signed_in(app, "boss", ADMIN_PW, "10.1.0.9")
    key = here.post("/api/account/second-factor", json={"password": ADMIN_PW}).json()["key"]
    code = second_factor.code_at(key, int(time.time() // 30))
    assert here.post("/api/account/second-factor/confirm", json={"code": code}).status_code == 200
    # The epoch in the replicated account is what another node sees.
    assert rt.store.get("user", "boss")["epoch"] == 1
    assert here.get("/api/overview").status_code == 200
    assert elsewhere.get("/api/overview").status_code == 401


def test_the_demo_still_signs_in_after_its_account_changed():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        rt.store.put(
            "user",
            "demo",
            {"id": "demo", "name": "Demo", "role": "admin", "password": "", "epoch": 2},
        )
        assert client.get("/api/session").json()["user"] == "demo"
        assert client.get("/api/overview").status_code == 200


def test_the_chosen_language_stays_with_the_account(app_and_runtime):
    app, rt = app_and_runtime
    client = signed_in(app, "boss", ADMIN_PW)
    r = client.put("/api/session/lang", json={"lang": "en"})
    assert r.status_code == 200 and r.json()["lang"] == "en"
    assert rt.store.get("user", "boss")["lang"] == "en"
    again = signed_in(app, "boss", ADMIN_PW, address="10.1.0.2")
    assert again.get("/api/session").json()["lang"] == "en"


@pytest.mark.parametrize(
    ("kept", "browser", "spoken"),
    [
        ({}, "de-DE,de;q=0.9", "de"),
        ({}, None, "en"),
        ({}, "nl-NL", "en"),
        ({"lang": "de"}, "en-GB", "de"),
    ],
)
def test_an_account_without_a_language_is_signed_in_in_the_browsers(
    app_and_runtime, kept, browser, spoken
):
    app, rt = app_and_runtime
    account = {"id": "old", "name": "Old", "role": "viewer", "password": hash_password(PW), **kept}
    rt.store.put("user", "old", account)
    client = TestClient(app, client=("10.1.0.7", 4000))
    client.headers.pop("accept-language", None)
    headers = {"accept-language": browser} if browser else {}
    r = client.post("/api/session", json={"username": "old", "password": PW}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["lang"] == spoken
    assert rt.store.get("user", "old") == account, "nothing is written into the account"
