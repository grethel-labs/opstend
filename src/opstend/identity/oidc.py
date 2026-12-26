"""Signing in with an identity provider, by OpenID Connect.

Authorization Code flow with PKCE (S256), state and nonce. The ID token is checked
against the provider's published keys: issuer, audience, expiry, nonce and an
asymmetric signature. Groups from the token (or the userinfo endpoint) give the role.
Nobody without a group that maps to a role gets in, and local accounts keep working,
so the emergency account stays.

Works with any OpenID Connect provider: authentik, Keycloak, Zitadel, Microsoft Entra
ID, Google, Authelia and others.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import secrets
import ssl
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx
import jwt
from pydantic import Field, field_validator

from opstend.api.auth import RANK, Role
from opstend.core.models import Model
from opstend.i18n import said, tr

META = "identity.oidc"
SECRET = "identity-oidc-client"  # noqa: S105 - the vault id of the client secret
CALLBACK = "/api/auth/oidc/callback"
ALGORITHMS = (
    "RS256",
    "RS384",
    "RS512",
    "PS256",
    "PS384",
    "PS512",
    "ES256",
    "ES384",
    "ES512",
    "EdDSA",
)
PENDING_SECONDS = 600
CACHE_SECONDS = 3600
TRANSPORT: httpx.AsyncBaseTransport | None = None  # tests put a fake provider here


class OidcError(Exception):
    """Why signing in did not work, in a sentence for people."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason  # safe to show: a text written here, in the reader's language


class Settings(Model):
    enabled: bool = False
    issuer: str = Field(default="", max_length=300)
    client_id: str = Field(default="", max_length=200)
    scopes: list[str] = Field(default_factory=lambda: ["openid", "profile", "email", "groups"])
    groups_claim: str = Field(default="groups", max_length=100)
    admins: list[str] = Field(default_factory=list)  # group names
    operators: list[str] = Field(default_factory=list)
    viewers: list[str] = Field(default_factory=list)
    # Groups whose people only make their own API keys for the fleet's AI models.
    ai: list[str] = Field(default_factory=list)
    label: str = Field(default="", max_length=60)  # on the button; the provider's host if empty
    ca_pem: str | None = Field(default=None, max_length=20000)  # a private CA of the provider

    @field_validator("issuer")
    @classmethod
    def _issuer(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value:
            parts = urlsplit(value)
            if parts.scheme != "https" or not parts.hostname or parts.username or parts.query:
                raise ValueError(
                    tr("The address of the provider (issuer) is an https address without a query.")
                )
        return value

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, value: list[str]) -> list[str]:
        if "openid" not in value or not all(s.isascii() and s and " " not in s for s in value):
            raise ValueError(tr("The scopes include openid and contain no spaces."))
        return value

    def button(self) -> str:
        return self.label or (urlsplit(self.issuer).hostname or "")

    def role_for(self, groups: list[str]) -> Role | None:
        mine = set(groups)
        found = [
            role
            for role, wanted in (
                (Role.ADMIN, self.admins),
                (Role.OPERATOR, self.operators),
                (Role.VIEWER, self.viewers),
                (Role.AI, self.ai),
            )
            if mine & set(wanted)
        ]
        return max(found, key=RANK.__getitem__) if found else None


def load(store: Any) -> Settings:
    return Settings.model_validate_json(store.meta(META) or "{}")


@dataclass
class Pending:
    verifier: str
    nonce: str
    redirect_uri: str
    browser: str  # a value in the browser's cookie: the callback must come from there
    created: float = field(default_factory=time.monotonic)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class Client:
    """One provider. Discovery and keys are cached for an hour."""

    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.settings = settings
        self.transport = transport or TRANSPORT
        self._discovery: tuple[float, dict[str, Any]] | None = None
        self._keys: tuple[float, dict[str, Any]] | None = None
        self.pending: dict[str, Pending] = {}

    def _http(self) -> httpx.AsyncClient:
        verify: ssl.SSLContext | bool = True
        if self.settings.ca_pem:
            verify = ssl.create_default_context(cadata=self.settings.ca_pem)
        return httpx.AsyncClient(timeout=15, verify=verify, transport=self.transport)

    async def _get(self, url: str, **headers: str) -> dict[str, Any]:
        try:
            async with self._http() as client:
                response = await client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise OidcError(
                tr("The identity provider cannot be reached ({reason}).", reason=type(exc).__name__)
            ) from exc
        if response.status_code != 200:
            raise OidcError(
                tr("The identity provider answered {status}.", status=response.status_code)
            )
        try:
            found = response.json()
        except ValueError as exc:
            raise OidcError(tr("The identity provider did not answer with JSON.")) from exc
        if not isinstance(found, dict):
            raise OidcError(tr("The identity provider did not answer with JSON."))
        return found

    async def discovery(self) -> dict[str, Any]:
        if self._discovery and time.monotonic() - self._discovery[0] < CACHE_SECONDS:
            return self._discovery[1]
        found = await self._get(f"{self.settings.issuer}/.well-known/openid-configuration")
        if found.get("issuer", "").rstrip("/") != self.settings.issuer:
            raise OidcError(
                tr(
                    "The provider calls itself {other}, not {issuer}.",
                    other=found.get("issuer"),
                    issuer=self.settings.issuer,
                )
            )
        for needed in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not str(found.get(needed, "")).startswith("https://"):
                raise OidcError(tr("The provider names no https address for {what}.", what=needed))
        self._discovery = (time.monotonic(), found)
        return found

    async def keys(self, refresh: bool = False) -> dict[str, Any]:
        if not refresh and self._keys and time.monotonic() - self._keys[0] < CACHE_SECONDS:
            return self._keys[1]
        found = await self._get((await self.discovery())["jwks_uri"])
        self._keys = (time.monotonic(), found)
        return found

    async def start(self, redirect_uri: str) -> tuple[str, str]:
        """Where to send the browser, and the value for its cookie."""
        now = time.monotonic()
        self.pending = {k: p for k, p in self.pending.items() if now - p.created < PENDING_SECONDS}
        if len(self.pending) > 1000:
            raise OidcError(tr("Too many sign-ins at once. Try again in a few minutes."))
        found = await self.discovery()
        state, nonce, verifier, browser = (secrets.token_urlsafe(32) for _ in range(4))
        self.pending[state] = Pending(verifier, nonce, redirect_uri, browser)
        query = {
            "response_type": "code",
            "client_id": self.settings.client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(self.settings.scopes),
            "state": state,
            "nonce": nonce,
            "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
            "code_challenge_method": "S256",
        }
        return f"{found['authorization_endpoint']}?{urlencode(query)}", browser

    async def finish(
        self, state: str, code: str, browser: str, secret: str | None
    ) -> dict[str, Any]:
        """The checked claims of the person who signed in, with their groups."""
        pending = self.pending.pop(state, None)
        if pending is None or time.monotonic() - pending.created > PENDING_SECONDS:
            raise OidcError(tr("This sign-in has expired. Start again."))
        if not secrets.compare_digest(pending.browser, browser):
            raise OidcError(tr("This sign-in was started in another browser. Start again."))
        found = await self.discovery()
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending.redirect_uri,
            "code_verifier": pending.verifier,
        }
        headers = {"accept": "application/json"}
        if secret:
            # client_secret_basic, both parts form-encoded first (RFC 6749, 2.3.1).
            pair = f"{quote(self.settings.client_id, safe='')}:{quote(secret, safe='')}"
            headers["authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        else:
            form["client_id"] = self.settings.client_id  # a public client, with PKCE only
        try:
            async with self._http() as client:
                response = await client.post(found["token_endpoint"], data=form, headers=headers)
        except httpx.HTTPError as exc:
            raise OidcError(
                tr("The identity provider cannot be reached ({reason}).", reason=type(exc).__name__)
            ) from exc
        if response.status_code != 200:
            reason = ""
            with contextlib.suppress(ValueError):
                answer = response.json()
                reason = str(answer.get("error_description") or answer.get("error") or "")
            raise OidcError(
                tr(
                    "The identity provider refused the sign-in: {reason}",
                    reason=reason[:200] or response.status_code,
                )
            )
        tokens = response.json()
        claims = await self.verify(str(tokens.get("id_token", "")), pending.nonce)
        if (
            self.settings.groups_claim not in claims
            and found.get("userinfo_endpoint")
            and tokens.get("access_token")
        ):
            info = await self._get(
                found["userinfo_endpoint"], authorization=f"Bearer {tokens['access_token']}"
            )
            if info.get("sub") == claims["sub"]:
                claims = {**info, **claims}
        return claims

    async def verify(self, token: str, nonce: str) -> dict[str, Any]:
        if not token:
            raise OidcError(tr("The identity provider sent no ID token."))
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise OidcError(tr("The ID token cannot be read.")) from exc
        alg = header.get("alg")
        allowed = set(ALGORITHMS) & set(
            (await self.discovery()).get("id_token_signing_alg_values_supported", ["RS256"])
        )
        if alg not in allowed:
            raise OidcError(
                tr("The ID token is signed with {alg}, which is not accepted.", alg=alg)
            )
        key = await self._key(header.get("kid"), alg)
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key=key,
                algorithms=[alg],
                audience=self.settings.client_id,
                issuer=(await self.discovery())["issuer"],
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
                leeway=60,
            )
        except jwt.PyJWTError as exc:
            raise OidcError(
                tr("The ID token is not valid: {reason}", reason=said(exc, 200))
            ) from exc
        if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise OidcError(tr("The ID token belongs to another sign-in."))
        aud = claims["aud"]
        if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != self.settings.client_id:
            raise OidcError(tr("The ID token was issued to another application."))
        return claims

    async def _key(self, kid: str | None, alg: str) -> Any:
        for refresh in (False, True):  # a new key is fetched once, when it is not known
            for entry in (await self.keys(refresh)).get("keys", []):
                if kid is None or entry.get("kid") == kid:
                    try:
                        return jwt.PyJWK(entry, algorithm=alg).key
                    except jwt.PyJWTError:
                        continue
        raise OidcError(tr("The provider does not publish the key of this ID token."))


def groups_of(claims: dict[str, Any], claim: str) -> list[str]:
    value: Any = claims
    for part in claim.split("."):  # e.g. realm_access.roles in Keycloak
        value = value.get(part) if isinstance(value, dict) else None
    if isinstance(value, str):
        return [value]
    return [str(g) for g in value] if isinstance(value, list) else []


def user_id(issuer: str, subject: str) -> str:
    return "oidc-" + hashlib.sha256(f"{issuer}\n{subject}".encode()).hexdigest()[:16]


def directory_name(claims: dict[str, Any]) -> str:
    """The person's user name at the provider (the Directory's for authentik reading
    FreeIPA), or empty when the provider sends none."""
    return str(claims.get("preferred_username") or "")[:255]


def display_name(claims: dict[str, Any]) -> str:
    for key in ("preferred_username", "name", "email", "sub"):
        if claims.get(key):
            return str(claims[key])[:64]
    return "?"


def as_json(settings: Settings, has_secret: bool) -> dict[str, Any]:
    return {**json.loads(settings.model_dump_json()), "has_secret": has_secret}
