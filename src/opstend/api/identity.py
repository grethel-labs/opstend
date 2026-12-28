"""Routes for signing in with an identity provider (OpenID Connect)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, ValidationError

from opstend import i18n, person_binding
from opstend.api.auth import Role, Session, Sessions
from opstend.api.confirm import confirm
from opstend.i18n import tr
from opstend.identity import handoff, oidc
from opstend.refusals import plain
from opstend.runtime import Runtime

COOKIE = "opstend_oidc"


def invalid(exc: ValidationError) -> str:
    """What is wrong with the settings: each field and the check it failed."""
    found = []
    for error in exc.errors():
        field = ".".join(str(part) for part in error["loc"])
        message = plain(error["msg"])
        found.append(f"{field}: {message}" if field else message)
    return "; ".join(found)


class Change(BaseModel):
    settings: dict[str, Any]
    client_secret: str | None = Field(default=None, max_length=2000)  # write only; "" removes
    your_password: str = Field(default="", max_length=256)


def routes(
    app: FastAPI,
    rt: Runtime,
    sessions: Sessions,
    admin: Callable[..., Any],
    interactive: Callable[..., Any],
    set_cookie: Callable[..., None],
) -> None:
    clients: dict[str, oidc.Client] = {}

    def client() -> oidc.Client:
        settings = oidc.load(rt.store)
        if not settings.enabled or not settings.issuer or not settings.client_id:
            raise oidc.OidcError(tr("Signing in with an identity provider is not set up."))
        key = settings.model_dump_json()
        if key not in clients:
            clients.clear()  # settings changed: forget the cached discovery and keys
            clients[key] = oidc.Client(settings)
        return clients[key]

    def secret() -> str | None:
        return rt.vault.reveal(oidc.SECRET) if rt.store.get("secret", oidc.SECRET) else None

    def callback_url(request: Request) -> str:
        host = request.headers.get("host", "")
        return f"https://{host}{oidc.CALLBACK}"

    def addresses(request: Request) -> list[str]:
        """The callback addresses to register at the provider: one per controller."""
        found = [callback_url(request)]
        for base in rt.controller_urls():
            parts = urlsplit(base)
            found.append(f"https://{parts.netloc}{oidc.CALLBACK}")
        return list(dict.fromkeys(found))

    def failed(text: str) -> RedirectResponse:
        return RedirectResponse(f"/?signin_error={quote(text)}#/", status_code=303)

    @app.get("/api/identity/oidc", tags=["Accounts"])
    async def get_settings(request: Request, _: Session = Depends(admin)) -> dict[str, Any]:
        """How signing in with an identity provider is set up, without the client secret,
        and the callback addresses to register there.
        """
        found = oidc.as_json(oidc.load(rt.store), bool(rt.store.get("secret", oidc.SECRET)))
        return {**found, "callbacks": addresses(request)}

    @app.post("/api/identity/oidc/handoff", tags=["Accounts"])
    async def preview_handoff(
        request: Request, body: handoff.Handoff, _: Session = Depends(admin)
    ) -> dict[str, Any]:
        """Prepare sign-in form values from an identity service JSON plan for a registered
        OpsTend callback. This does not save settings or contact the identity provider.
        Configure group roles and any secret in the protected settings form.
        """
        try:
            data = handoff.settings(body, addresses(request))
        except ValueError as exc:
            raise HTTPException(422, exc.args[0]) from exc
        return {key: getattr(data, key) for key in ("issuer", "client_id", "scopes")}

    @app.put("/api/identity/oidc", tags=["Accounts"])
    async def put_settings(body: Change, s: Session = Depends(interactive)) -> dict[str, Any]:
        """Change how people sign in with an identity provider. Needs your password."""
        confirm(rt, sessions, s, body.your_password)
        try:
            settings = oidc.Settings.model_validate(
                {k: v for k, v in body.settings.items() if k not in ("has_secret", "callbacks")}
            )
        except ValidationError as exc:
            raise HTTPException(422, invalid(exc)) from exc
        if settings.enabled and not (settings.issuer and settings.client_id):
            raise HTTPException(422, tr("Give the provider's address and the client id."))
        if settings.enabled and not (
            settings.admins or settings.operators or settings.viewers or settings.ai
        ):
            raise HTTPException(422, tr("Name at least one group that gets a role."))
        old = oidc.load(rt.store)
        if (
            (settings.issuer, settings.client_id) != (old.issuer, old.client_id)
            and body.client_secret is None
            and rt.store.get("secret", oidc.SECRET)
        ):
            raise HTTPException(
                409,
                tr(
                    "Replace or clear the previous client secret when changing the provider or client ID."
                ),
            )
        if body.client_secret:
            doc = rt.vault.seal(
                oidc.SECRET, body.client_secret, label="Sign-in: client secret", owner="identity"
            )
            await rt.write({"op": "put", "kind": "secret", "id": oidc.SECRET, "data": doc})
        elif body.client_secret == "" and rt.store.get("secret", oidc.SECRET):
            await rt.write({"op": "delete", "kind": "secret", "id": oidc.SECRET})
        await rt.write({"op": "meta", "key": oidc.META, "value": settings.model_dump_json()})
        rt.audit.record(
            s.user,
            "identity.oidc",
            "identity",
            detail={"enabled": settings.enabled, "issuer": settings.issuer},
        )
        return oidc.as_json(settings, bool(rt.store.get("secret", oidc.SECRET)))

    @app.post("/api/identity/oidc/test", tags=["Accounts"])
    async def test(body: dict[str, Any], _: Session = Depends(admin)) -> dict[str, Any]:
        """Read the provider's discovery document and keys with these settings."""
        try:
            settings = oidc.Settings.model_validate({**body, "enabled": True})
        except ValidationError as exc:
            return {"ok": False, "error": invalid(exc)}
        try:
            probe = oidc.Client(settings)
            found = await probe.discovery()
            keys = await probe.keys()
        except oidc.OidcError as exc:
            return {"ok": False, "error": exc.reason}
        return {
            "ok": True,
            "issuer": found["issuer"],
            "keys": len(keys.get("keys", [])),
            "pkce": "S256" in found.get("code_challenge_methods_supported", ["S256"]),
            "algorithms": found.get("id_token_signing_alg_values_supported", []),
        }

    @app.get("/api/auth/oidc/login", include_in_schema=False)
    async def login(request: Request, again: bool = False) -> RedirectResponse:
        if rt.restricted:
            raise HTTPException(403, tr("Sign in on a controller."))
        try:
            where, browser = await client().start(callback_url(request))
        except oidc.OidcError as exc:
            return failed(exc.reason)
        if again:  # to confirm something: the provider must ask once more
            where += "&prompt=login&max_age=0"
        response = RedirectResponse(where, status_code=303)
        response.set_cookie(COOKIE, browser, max_age=oidc.PENDING_SECONDS, httponly=True,
                            secure=True, samesite="lax", path="/api/auth/oidc")  # fmt: skip
        return response

    @app.get("/api/auth/oidc/callback", include_in_schema=False)
    async def callback(
        request: Request,
        state: str = "",
        code: str = "",
        error: str = "",
        error_description: str = "",
    ) -> RedirectResponse:
        if error:
            return failed(
                tr(
                    "The identity provider refused the sign-in: {reason}",
                    reason=(error_description or error)[:200],
                )
            )
        address = request.client.host if request.client else "?"
        if not sessions.allow_login(f"oidc:{address}", limit=30):
            return failed(tr("Too many attempts. Wait five minutes."))
        try:
            provider = client()
            claims = await provider.finish(state, code, request.cookies.get(COOKIE, ""), secret())
        except oidc.OidcError as exc:
            rt.audit.record(
                address,
                "session.login.oidc",
                "user",
                "refused",
                detail={"reason": exc.reason[:200]},
            )
            return failed(exc.reason)
        settings = provider.settings
        groups = oidc.groups_of(claims, settings.groups_claim)
        role = settings.role_for(groups)
        name = oidc.display_name(claims)
        if role is None:
            rt.audit.record(
                f"oidc:{name}",
                "session.login.oidc",
                "user",
                "refused",
                detail={"groups": groups[:20]},
            )
            return failed(
                tr("{name} signed in, but none of their groups has a role in OpsTend.", name=name)
            )
        uid = oidc.user_id(settings.issuer, str(claims["sub"]))
        user = rt.store.get("user", uid) or {
            "id": uid,
            "lang": i18n.pick(request.headers.get("accept-language")),
            "epoch": 0,
        }
        if rt.island.cut_off and user.get("role") != role:
            # Cut off, an account can be used as it is, but not created or changed: a new
            # role must end older sessions everywhere.
            return failed(
                tr(
                    "This machine is cut off from the cluster. Sign in with an account it already knows, as it is."
                )
            )
        if user.get("role") not in (None, role):
            user["epoch"] = int(user.get("epoch", 0)) + 1  # old sessions keep no old rights
        user.update(name=name, role=role, source="oidc", issuer=settings.issuer, subject=str(claims["sub"]),
                    email=str(claims.get("email", ""))[:200], groups=groups[:50],
                    directory_name=oidc.directory_name(claims))  # fmt: skip
        if not rt.island.cut_off:
            await rt.write({"op": "put", "kind": "user", "id": uid, "data": user})
            await person_binding.note(rt, user)
        s = sessions.create(
            uid,
            name,
            Role(role),
            i18n.pick(request.headers.get("accept-language"), user.get("lang")),
            int(user["epoch"]),
            source="oidc",
        )
        rt.audit.record(
            uid,
            "session.login",
            "user",
            detail={
                "via": "oidc",
                "role": role,
                "from": request.client.host if request.client else "",
            },
        )
        response = RedirectResponse("/#/", status_code=303)
        set_cookie(response, s, request)
        response.delete_cookie(COOKIE, path="/api/auth/oidc")
        return response

    def public() -> dict[str, Any] | None:
        settings = oidc.load(rt.store)
        if not settings.enabled or not settings.issuer:
            return None
        return {"label": settings.button()}

    app.state.oidc_public = public
