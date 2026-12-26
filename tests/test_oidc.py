"""Signing in with an identity provider: the whole flow against a fake provider, and
every way a token can be wrong.
"""

import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from opstend import i18n
from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.config import Config
from opstend.identity import oidc
from opstend.runtime import Runtime

ISSUER = "https://idp.example/realms/home"


class Provider:
    """A small OpenID Connect provider, served through httpx's mock transport."""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.codes: dict[str, dict] = {}
        self.claims = {"sub": "u-1", "preferred_username": "ada", "groups": ["ops-admins"]}
        self.tamper = None
        self.token_requests = []

    def jwk(self):
        public = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        return {**public, "kid": "k1", "use": "sig", "alg": "RS256"}

    def issue(self, nonce, **change):
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": "opstend", "iat": now, "exp": now + 300, "nonce": nonce,
                  **self.claims, **change}  # fmt: skip
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "k1"})

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json={
                "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/auth",
                "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/certs",
                "id_token_signing_alg_values_supported": ["RS256"],
                "code_challenge_methods_supported": ["S256"]})  # fmt: skip
        if url.endswith("/certs"):
            return httpx.Response(200, json={"keys": [self.jwk()]})
        if url.endswith("/token"):
            form = parse_qs(request.content.decode())
            self.token_requests.append((form, request.headers.get("authorization")))
            pending = self.codes.pop(form["code"][0], None)
            if pending is None:
                return httpx.Response(400, json={"error": "invalid_grant"})
            verifier = form["code_verifier"][0]
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                .decode()
                .rstrip("=")
            )
            if challenge != pending["code_challenge"]:
                return httpx.Response(
                    400, json={"error": "invalid_grant", "error_description": "PKCE"}
                )
            token = self.tamper(pending["nonce"]) if self.tamper else self.issue(pending["nonce"])
            return httpx.Response(
                200, json={"id_token": token, "access_token": "at", "token_type": "Bearer"}
            )
        return httpx.Response(404)

    def authorize(self, location):
        """What the provider does after the person signed in: back with a code."""
        query = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
        code = f"code-{len(self.codes)}-{time.time_ns()}"
        self.codes[code] = query
        return query, code


@pytest.fixture
def setup(monkeypatch):
    provider = Provider()
    monkeypatch.setattr(oidc, "TRANSPORT", httpx.MockTransport(provider.handle))
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    app = build_app(rt)
    with TestClient(app):
        rt.store.put("user", "boss", {"id": "boss", "name": "boss", "role": "admin",
                                      "password": hash_password("a long password!")})  # fmt: skip
        rt.store.set_meta(oidc.META, oidc.Settings(enabled=True, issuer=ISSUER, client_id="opstend",
                          admins=["ops-admins"], viewers=["family"]).model_dump_json())  # fmt: skip
        # Accounts are checked like on a real system.
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        yield TestClient(app, base_url="https://opstend.example"), provider, rt
        rt.demo = True


def sign_in(client, provider):
    started = client.get("/api/auth/oidc/login", follow_redirects=False)
    assert started.status_code == 303, started.text
    query, code = provider.authorize(started.headers["location"])
    back = client.get(
        f"/api/auth/oidc/callback?state={query['state']}&code={code}", follow_redirects=False
    )
    return query, back


def test_a_person_signs_in_and_their_group_gives_the_role(setup):
    client, provider, rt = setup
    assert client.get("/api/session").json()["oidc"] == {"label": "idp.example"}
    query, back = sign_in(client, provider)
    assert (
        query["code_challenge_method"] == "S256"
        and query["redirect_uri"] == "https://opstend.example/api/auth/oidc/callback"
    )
    assert back.status_code == 303 and back.headers["location"] == "/#/"
    me = client.get("/api/session").json()
    assert me["name"] == "ada" and me["role"] == "admin" and me["source"] == "oidc"
    stored = rt.store.get("user", me["user"])
    assert stored["source"] == "oidc" and "password" not in stored
    form, auth = provider.token_requests[-1]
    assert form["client_id"] == ["opstend"] and auth is None  # a public client, PKCE only


def test_the_role_follows_the_groups_and_none_means_no_entry(setup):
    client, provider, _ = setup
    provider.claims["groups"] = ["family"]
    sign_in(client, provider)
    assert client.get("/api/session").json()["role"] == "viewer"
    client.cookies.clear()
    provider.claims["groups"] = ["guests"]
    _, back = sign_in(client, provider)
    assert "none of their groups" in unquote(back.headers["location"])
    assert client.get("/api/session").json()["user"] is None


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"aud": "someone-else"}, "not valid"),
        ({"iss": "https://evil.example"}, "not valid"),
        ({"exp": int(time.time()) - 3600}, "not valid"),
        ({"nonce": "other"}, "another sign-in"),
    ],
)
def test_a_wrong_id_token_is_refused(setup, change, expected):
    client, provider, _ = setup
    rest = {k: v for k, v in change.items() if k != "nonce"}
    provider.tamper = lambda nonce: provider.issue(change.get("nonce", nonce), **rest)
    _, back = sign_in(client, provider)
    assert expected in unquote(back.headers["location"])
    assert client.get("/api/session").json()["user"] is None


def test_a_token_signed_by_another_key_or_unsigned_is_refused(setup):
    client, provider, _ = setup
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    provider.tamper = lambda nonce: jwt.encode({"iss": ISSUER, "aud": "opstend", "sub": "x", "iat": int(time.time()),
        "exp": int(time.time()) + 60, "nonce": nonce}, stranger, algorithm="RS256", headers={"kid": "k1"})  # fmt: skip
    _, back = sign_in(client, provider)
    assert "signin_error" in back.headers["location"]
    provider.tamper = lambda nonce: jwt.encode({"iss": ISSUER, "aud": "opstend", "sub": "x", "iat": 1, "exp": 2**40,
        "nonce": nonce}, None, algorithm="none")  # fmt: skip
    _, back = sign_in(client, provider)
    assert "not accepted" in unquote(back.headers["location"])
    assert client.get("/api/session").json()["user"] is None


def test_a_code_works_once_and_only_in_the_browser_that_started(setup):
    client, provider, _ = setup
    started = client.get("/api/auth/oidc/login", follow_redirects=False)
    query, code = provider.authorize(started.headers["location"])
    other = TestClient(client.app, base_url="https://opstend.example")
    back = other.get(
        f"/api/auth/oidc/callback?state={query['state']}&code={code}", follow_redirects=False
    )
    assert "another browser" in unquote(back.headers["location"])
    again = client.get(
        f"/api/auth/oidc/callback?state={query['state']}&code={code}", follow_redirects=False
    )
    assert "expired" in again.headers["location"]


def test_a_client_secret_is_sent_as_basic_auth_and_never_shown(setup):
    client, provider, _ = setup
    client.post("/api/session", json={"username": "boss", "password": "a long password!"})
    client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
    settings = client.get("/api/identity/oidc").json()
    assert settings["callbacks"][0] == "https://opstend.example/api/auth/oidc/callback"
    saved = client.put(
        "/api/identity/oidc",
        json={"settings": settings, "client_secret": "s3cr:t", "your_password": "a long password!"},
    )
    assert (
        saved.status_code == 200 and saved.json()["has_secret"] is True and "s3cr" not in saved.text
    )
    assert (
        client.put(
            "/api/identity/oidc", json={"settings": settings, "your_password": "wrong"}
        ).status_code
        == 403
    )
    client.cookies.clear()
    sign_in(client, provider)
    form, auth = provider.token_requests[-1]
    assert "client_id" not in form
    assert base64.b64decode(auth.removeprefix("Basic ")).decode() == "opstend:s3cr%3At"


def test_people_from_the_provider_cannot_lock_out_the_local_administrator(setup):
    client, provider, rt = setup
    sign_in(client, provider)  # ada, an administrator through her group
    client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
    users = {u["name"]: u for u in client.get("/api/users").json()}
    assert users["ada"]["source"] == "oidc"
    # Her sign-in is fresh, so it confirms; but the last local administrator stays.
    removed = client.post("/api/users/boss/remove", json={"your_password": ""})
    assert removed.status_code == 409
    changed = client.put(
        f"/api/users/{users['ada']['id']}", json={"role": "viewer", "your_password": ""}
    )
    assert changed.status_code == 409
    assert rt.store.get("user", users["ada"]["id"])["role"] == "admin"


def test_a_stale_sign_in_must_be_renewed_to_confirm(setup):
    from opstend.api.auth import Role, Session, Sessions
    from opstend.api.confirm import confirm

    _, _, rt = setup
    rt.store.put("user", "oidc-x", {"id": "oidc-x", "name": "x", "role": "admin", "source": "oidc"})
    fresh = Session("t", "oidc-x", "x", Role.ADMIN, "c", 0, signed_in_at=time.time(), source="oidc")
    confirm(rt, Sessions(), fresh, "")
    fresh.signed_in_at -= 3600
    with pytest.raises(Exception, match="403"):
        try:
            confirm(rt, Sessions(), fresh, "")
        except Exception as exc:
            raise Exception(f"{exc.status_code}") from exc


def test_groups_can_come_from_a_nested_claim():
    assert oidc.groups_of({"realm_access": {"roles": ["a", "b"]}}, "realm_access.roles") == [
        "a",
        "b",
    ]
    assert oidc.groups_of({"groups": "one"}, "groups") == ["one"]
    assert oidc.groups_of({}, "groups") == []


def test_settings_refuse_what_cannot_be_safe():
    for bad in (
        {"issuer": "http://idp.example"},
        {"issuer": "https://u:p@idp.example"},
        {"scopes": ["profile"]},
    ):
        with pytest.raises(ValueError):
            oidc.Settings(**bad)
    assert (
        json.loads(oidc.Settings(issuer="https://idp.example/").model_dump_json())["issuer"]
        == "https://idp.example"
    )


def test_trying_settings_names_what_is_wrong_in_the_readers_language(setup):
    client, _, _ = setup
    client.post("/api/session", json={"username": "boss", "password": "a long password!"})
    client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
    client.put("/api/session/lang", json={"lang": "en"})
    good = {"issuer": ISSUER, "client_id": "opstend"}
    tried = client.post("/api/identity/oidc/test", json=good).json()
    assert tried["ok"] is True and tried["keys"] == 1
    bad = client.post("/api/identity/oidc/test", json={**good, "issuer": "http://idp.example"})
    assert bad.json() == {
        "ok": False,
        "error": "issuer: The address of the provider (issuer) is an https address without a query.",
    }
    # Another provider answers: the reason, and nothing of the exception behind it.
    other = client.post(
        "/api/identity/oidc/test", json={**good, "issuer": "https://other.example"}
    ).json()
    assert other == {
        "ok": False,
        "error": f"The provider calls itself {ISSUER}, not https://other.example.",
    }
    client.put("/api/session/lang", json={"lang": "de"})
    german = client.post("/api/identity/oidc/test", json={**good, "scopes": ["profile"]}).json()
    de = i18n.catalog("de")
    assert german["error"] == f"scopes: {de['The scopes include openid and contain no spaces.']}"
    refused = client.put(
        "/api/identity/oidc",
        json={
            "settings": {**good, "issuer": "http://idp.example"},
            "your_password": "a long password!",
        },
    )
    assert refused.status_code == 422
    issuer = "The address of the provider (issuer) is an https address without a query."
    assert refused.json()["detail"] == f"issuer: {de[issuer]}"


def test_identity_handoff_prefills_one_exact_callback_without_changing_sign_in(setup):
    client, provider, _ = setup
    client.post("/api/session", json={"username": "boss", "password": "a long password!"})
    client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
    base = "/api/identity/oidc"
    before = client.get(base).json()
    entry = {
        "slug": "opstend",
        "mode": "oidc",
        "enabled": True,
        "issuer": "https://identity.example/application/o/opstend/",
        "audience": "opstend-new",
        "scopes": ["openid", "profile", "email"],
        "optional_scopes": ["groups"],
        "callback": before["callbacks"][0],
        "group_claim": {"groups": ["app-members"]},
    }

    def fill(entries):
        plan = {
            "operation": "plan",
            "service": "identity",
            "result": "planned",
            "plan": {"applications": entries},
        }
        return client.post(f"{base}/handoff", json={"plan_json": json.dumps(plan)})

    accepted = fill([entry, {**entry, "callback": "https://elsewhere.example/callback"}])
    assert accepted.json() == {
        "issuer": "https://identity.example/application/o/opstend",
        "client_id": "opstend-new",
        "scopes": ["openid", "profile", "email", "groups"],
    }
    assert client.get(base).json() == before and not provider.token_requests
    assert fill([entry, entry]).status_code == 422
    assert fill([{**entry, "callback": "https://elsewhere.example/callback"}]).status_code == 422
    assert (
        fill(
            [{**entry, "issuer": "https://identity.example/application/o/opstend/#fragment"}]
        ).status_code
        == 422
    )


@pytest.mark.parametrize(
    ("kept", "browser", "spoken"),
    [
        (None, "de-DE,de;q=0.9", "de"),
        (None, None, "en"),
        (None, "nl-NL", "en"),
        ("de", "en-GB", "de"),
    ],
)
def test_an_account_without_a_language_is_signed_in_in_the_browsers(setup, kept, browser, spoken):
    client, provider, rt = setup
    sign_in(client, provider)
    uid = client.get("/api/session").json()["user"]
    account = {k: v for k, v in rt.store.get("user", uid).items() if k != "lang"}
    if kept:
        account["lang"] = kept
    rt.store.put("user", uid, account)
    client.cookies.clear()
    if browser:
        client.headers["accept-language"] = browser
    sign_in(client, provider)
    assert client.get("/api/session").json()["lang"] == spoken
    assert rt.store.get("user", uid).get("lang") == kept, "no language is written into it"
