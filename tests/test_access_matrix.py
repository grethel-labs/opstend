"""Every route of the API against everyone who can call it.

The roles are declared on each route (its `required_role`); these tests check that the
declaration holds for every route: nobody signed out gets past it, a role below it is
refused, an API token never does what only a person in the web app may, and a model's
session never acts as an administrator and never decides.
"""

import re
import time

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
    # The server that carries OpsTend's guest, on this machine only, with a key that only
    # root and OpsTend can read (tests/test_carrier.py).
    ("POST", "/api/local/carrier"),
    ("GET", "/api/local/carrier"),
    # Signing in with an identity provider: the provider proves who it is.
    ("GET", "/api/auth/oidc/login"),
    ("GET", "/api/auth/oidc/callback"),
}

# What a model may never do, whatever access it was given: decide.
DECISIONS = {
    ("POST", "/api/jobs/{job_id}/approve"),
    ("POST", "/api/jobs/{job_id}/reject"),
    ("POST", "/api/jobs/{job_id}/end"),
    ("POST", "/api/jobs/{job_id}/start"),
    ("POST", "/api/jobs/start"),
}

RANK = {"viewer": 0, "operator": 1, "admin": 2}


@pytest.fixture(autouse=True)
def no_job_runs(monkeypatch):
    """No job starts beside the checks of this file: what runs keeps a record that goes
    when it ends, and they compare what is stored before and after their requests. Other
    files take `accounts` from here and do run jobs.
    """

    async def dispatch(self):
        return None

    monkeypatch.setattr(Runtime, "dispatch", dispatch)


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


def test_no_job_runs_beside_these_checks(accounts):
    # A running job keeps a record of its own (`job_commands`) that goes when it ends:
    # what the tests below compare would depend on when they look.
    _app, rt = accounts
    time.sleep(3)  # the app is up and dispatches every second or so
    assert not rt._active
    assert not [e for e in rt.audit.entries(limit=1000) if e["action"] == "job.start"]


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


# -- which actions a free-form job may hold -------------------------------------------


@pytest.mark.parametrize("demo", [True, False])
def test_every_action_is_classified_exactly_once(tmp_path, demo):
    """A new action must be placed on purpose: prepared on its own page, added by
    OpsTend itself, or free for `POST /api/jobs`. Nothing slips through by default."""
    from itertools import combinations

    from opstend import actions

    rt = Runtime(Config(data_dir=str(tmp_path)), demo=demo, demo_delay=0.0)
    names = set(rt.registry.names())
    groups = {
        "own endpoint": actions.OWN_ENDPOINT,
        "internal": actions.INTERNAL,
        "free-form": actions.FREEFORM,
    }
    classified = set().union(*groups.values())
    assert names - classified == set(), "classify these actions in opstend.actions"
    assert classified - names == set(), "these classified actions are not registered"
    for (a, first), (b, second) in combinations(groups.items(), 2):
        assert not first & second, f"{a} and {b} share {sorted(first & second)}"
    assert names >= actions.ADMIN_ONLY


def test_the_secrets_store_is_changed_only_on_its_own_pages_and_by_administrators():
    from opstend import actions

    for action in ("secrets.initialize", "secrets.move"):
        assert action in actions.OWN_ENDPOINT and action in actions.ADMIN_ONLY
    assert "secrets.follow" in actions.INTERNAL


@pytest.mark.parametrize("role", ["operator", "admin"])
def test_the_generic_job_endpoint_refuses_what_it_must_not_prepare(accounts, role):
    from opstend import actions

    app, rt = accounts
    boss = signed_in(app, "boss", ADMIN_PW)
    if role == "admin":
        person = boss
    else:
        add(boss, "someone", role)
        person = signed_in(app, "someone", PW, "10.1.0.4")
    before = len(rt.engine.list())
    passed = []
    for action in sorted(actions.OWN_ENDPOINT | actions.INTERNAL):
        step = {"action": action, "params": {}}
        r = person.post("/api/jobs", json={"title": "x", "target": "x", "steps": [step]})
        if r.status_code != 422:
            passed.append((action, r.status_code))
    assert not passed, passed
    assert len(rt.engine.list()) == before


def test_the_generic_job_endpoint_refuses_an_action_nobody_classified(accounts):
    from opstend.core.jobs import FunctionAction

    app, rt = accounts
    boss = signed_in(app, "boss", ADMIN_PW)

    async def done(params, ctx):
        return {}

    rt.registry.register(FunctionAction("x.new", "x", describe=lambda p: "x", execute=done))
    step = {"action": "x.new", "params": {}}
    r = boss.post("/api/jobs", json={"title": "x", "target": "x", "steps": [step]})
    assert r.status_code == 422, r.text


# -- changes of trust, secrets and automation ------------------------------------------

# Only a person signed in to the web app makes these: they change who belongs to the
# cluster, where secrets are kept, which tokens exist, or what runs without a person.
WEB_APP_ONLY = {
    ("POST", "/api/cluster/tokens"),
    ("PUT", "/api/policy"),
    ("POST", "/api/policy/preset"),
    ("POST", "/api/secrets/move"),
    ("POST", "/api/secrets/openbao"),
    ("PUT", "/api/secrets/external"),
    ("POST", "/api/tokens"),
    ("DELETE", "/api/tokens/{token_id}"),
    ("PUT", "/api/tokens/settings"),
}
# Of these, an administrator may allow API tokens to make connection codes and change the
# automation (Settings, API): scripts that add nodes or switch automation keep working.
TOKENS_MAY_BE_ALLOWED = {
    ("POST", "/api/cluster/tokens"),
    ("PUT", "/api/policy"),
    ("POST", "/api/policy/preset"),
}


def test_changes_of_trust_secrets_and_automation_are_web_app_only(accounts):
    app, _ = accounts
    declared = {(m, p): roles for m, p, roles in routes(app)}
    assert declared.keys() >= WEB_APP_ONLY
    assert not [k for k in WEB_APP_ONLY if not web_app_only(declared[k])]
    secrets = [
        (m, p)
        for (m, p), roles in declared.items()
        if p.startswith("/api/secrets") and m != "GET" and not web_app_only(roles)
    ]
    assert not secrets, secrets


def test_an_administrator_may_allow_tokens_connection_codes_and_automation(accounts):
    app, _ = accounts
    boss = signed_in(app, "boss", ADMIN_PW)
    made = boss.post("/api/tokens", json={"name": "script", "role": "admin", "days": 1})
    script = TestClient(app, client=("10.1.0.5", 4000))
    script.headers["authorization"] = f"Bearer {made.json()['token']}"
    policy = boss.get("/api/policy").json()

    def calls() -> dict[tuple[str, str], int]:
        return {
            ("POST", "/api/cluster/tokens"): script.post("/api/cluster/tokens").status_code,
            ("PUT", "/api/policy"): script.put("/api/policy", json=policy).status_code,
            ("POST", "/api/policy/preset"): script.post(
                "/api/policy/preset", json={"preset": "careful"}
            ).status_code,
        }

    assert set(calls().values()) == {403}
    assert boss.get("/api/tokens/settings").json() == {"connection_codes_and_automation": False}
    allow = {"connection_codes_and_automation": True}
    assert script.put("/api/tokens/settings", json=allow).status_code == 403
    assert boss.put("/api/tokens/settings", json=allow).status_code == 200
    answers = calls()
    assert answers.keys() == TOKENS_MAY_BE_ALLOWED
    assert 403 not in answers.values(), answers
    assert script.post("/api/secrets/move", json={"to": "openbao"}).status_code == 403
    viewer = boss.post("/api/tokens", json={"name": "look", "role": "viewer", "days": 1})
    looking = TestClient(app, client=("10.1.0.7", 4000))
    looking.headers["authorization"] = f"Bearer {viewer.json()['token']}"
    assert looking.put("/api/policy", json=policy).status_code == 403
    off = {"connection_codes_and_automation": False}
    assert boss.put("/api/tokens/settings", json=off).status_code == 200
    assert set(calls().values()) == {403}
