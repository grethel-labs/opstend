"""Every route of the API against everyone who can call it.

The roles are declared on each route (its `required_role`); these tests check that the
declaration holds for every route: nobody signed out gets past it, a role below it is
refused, an API token never does what only a person in the web app may, and a model's
session never acts as an administrator and never decides.
"""

import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from opstend.ai_tools.bridge import _As
from opstend.api.app import build_app
from opstend.api.auth import Role, Session, hash_password
from opstend.config import Config
from opstend.runtime import Runtime
from test_users import ADMIN_PW, PW, add, signed_in

# Routes anyone may call: the web app itself, its texts, signing in and out, and the
# steps that are proven by a one-time code instead of a session.
PUBLIC = {
    ("GET", "/{path:path}"),
    ("GET", "/api/i18n"),
    ("GET", "/api/i18n/{lang}"),
    ("GET", "/api/session"),
    ("POST", "/api/session"),
    ("DELETE", "/api/session"),
    ("POST", "/api/setup"),
    ("POST", "/api/setup/join"),
    ("POST", "/api/setup/outside"),
    ("POST", "/api/setup/outside/copies"),
    ("POST", "/api/cluster/join"),
    ("GET", "/api/cluster/ca"),
    ("GET", "/api/cluster/web-proof"),
    # The server asks a moved controller for its proof: the answer is an HMAC of the nonce.
    ("GET", "/api/core/move/proof"),
    # Signing in with an identity provider: the provider proves who it is.
    ("GET", "/api/auth/oidc/login"),
    ("GET", "/api/auth/oidc/callback"),
}

# What a model may never do, whatever access it was given: decide.
DECISIONS = {
    ("POST", "/api/jobs/{job_id}/approve"),
    ("POST", "/api/jobs/{job_id}/reject"),
}

RANK = {"viewer": 0, "operator": 1, "admin": 2}


@pytest.fixture
def accounts(monkeypatch):
    """A cluster whose accounts are checked like on a real system, with one
    administrator, "boss".
    """
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    app = build_app(rt)
    with TestClient(app):
        admin = {"id": "boss", "name": "Boss", "role": "admin"}
        rt.store.put("user", "boss", {**admin, "password": hash_password(ADMIN_PW)})
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        yield app, rt
        rt.demo = True


def required(route: APIRoute) -> set[str]:
    def walk(dependant):
        for sub in dependant.dependencies:
            if role := getattr(sub.call, "required_role", None):
                yield role
            yield from walk(sub)

    return set(walk(route.dependant))


def routes(app):
    for route in app.routes:
        if isinstance(route, APIRoute):
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                yield method, route.path, required(route)


def minimum(roles: set[str]) -> int:
    return max(RANK.get(r.split()[0], 0) for r in roles)


def web_app_only(roles: set[str]) -> bool:
    return any("web app only" in r for r in roles)


def call(client, method, path):
    url = re.sub(r"\{[^}]+\}", "x", path)
    return client.request(method, url, json={})


def refused(response, *codes):
    # A body that does not fit can be refused before the role is looked at; such a
    # request changes nothing either.
    return response.status_code in (*codes, 422)


def test_every_route_declares_who_may_call_it_or_is_public(accounts):
    app, _ = accounts
    undeclared = [(m, p) for m, p, roles in routes(app) if not roles and (m, p) not in PUBLIC]
    assert not undeclared, "declare a role (viewer, operator, admin) on " + repr(undeclared)


def test_nobody_signed_out_gets_past_any_route(accounts):
    app, rt = accounts
    stranger = TestClient(app, client=("10.1.0.9", 4000))
    before = rt.store.dump()["docs"].keys()
    open_ = [
        (m, p, r.status_code)
        for m, p, roles in routes(app)
        if roles and not refused(r := call(stranger, m, p), 401, 403)
    ]
    assert not open_, open_
    assert rt.store.dump()["docs"].keys() == before


@pytest.mark.parametrize("role", ["viewer", "operator"])
def test_a_role_below_what_a_route_declares_is_refused(accounts, role):
    app, rt = accounts
    add(signed_in(app, "boss", ADMIN_PW), "someone", role)
    person = signed_in(app, "someone", PW, "10.1.0.4")
    before = rt.store.dump()["docs"].keys()
    passed = [
        (m, p, r.status_code)
        for m, p, roles in routes(app)
        if roles and minimum(roles) > RANK[role] and not refused(r := call(person, m, p), 403)
    ]
    assert not passed, passed
    assert rt.store.dump()["docs"].keys() == before


def test_an_api_token_never_does_what_only_a_person_in_the_web_app_may(accounts):
    app, rt = accounts
    boss = signed_in(app, "boss", ADMIN_PW)
    made = boss.post("/api/tokens", json={"name": "script", "role": "admin", "days": 1})
    assert made.status_code == 201, made.text
    script = TestClient(app, client=("10.1.0.5", 4000))
    script.headers["authorization"] = f"Bearer {made.json()['token']}"
    before = rt.store.dump()["docs"].keys()
    passed = [
        (m, p, r.status_code)
        for m, p, roles in routes(app)
        if web_app_only(roles) and not refused(r := call(script, m, p), 403)
    ]
    assert not passed, passed
    assert rt.store.dump()["docs"].keys() == before


def test_a_model_never_acts_as_an_administrator_and_never_decides(accounts):
    """Defence in depth: even a request outside the tool list, in a model's session
    that claims to be an administrator's, is refused.
    """
    app, rt = accounts
    session = Session("t", "boss", "Boss", Role.ADMIN, "c", float("inf"), ai=True)
    model = TestClient(_As(app, session), client=("10.1.0.6", 4000))
    before = rt.store.dump()["docs"].keys()
    passed = [
        (m, p, r.status_code)
        for m, p, roles in routes(app)
        if roles
        and (minimum(roles) > RANK["operator"] or web_app_only(roles) or (m, p) in DECISIONS)
        and not refused(r := call(model, m, p), 403)
    ]
    assert not passed, passed
    assert rt.store.dump()["docs"].keys() == before
