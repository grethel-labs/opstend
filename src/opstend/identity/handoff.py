"""Read non-secret application settings from the Grethel Labs identity plan."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from opstend.i18n import tr
from opstend.identity.oidc import Settings


class Handoff(BaseModel):
    plan_json: str = Field(min_length=2, max_length=128_000)


class Application(BaseModel):
    slug: str = Field(min_length=1, max_length=100)
    issuer: str = Field(min_length=1, max_length=300)
    audience: str = Field(min_length=1, max_length=200)
    callback: str = Field(min_length=1, max_length=600)
    scopes: list[str] = Field(min_length=1, max_length=16)
    optional_scopes: list[str] = Field(default_factory=list, max_length=16)


def settings(body: Handoff, callbacks: list[str]) -> Settings:
    try:
        report = json.loads(body.plan_json)
        applications = report.get("plan", {}).get("applications")
        if (
            report.get("operation") != "plan"
            or report.get("service") != "identity"
            or report.get("result") != "planned"
            or not isinstance(applications, list)
            or len(applications) > 200
        ):
            raise ValueError
    except (AttributeError, ValueError) as exc:
        raise ValueError(tr("Paste the JSON plan produced by the identity service.")) from exc
    matching = [
        app
        for app in applications
        if isinstance(app, dict)
        and app.get("mode") == "oidc"
        and app.get("enabled") is True
        and app.get("callback") in callbacks
    ]
    if len(matching) != 1:
        raise ValueError(
            tr("The identity plan must have one enabled OIDC application for an OpsTend callback.")
        )
    try:
        found = Application.model_validate(matching[0])
        issuer = urlsplit(found.issuer)
        if issuer.fragment or issuer.username is not None or issuer.password is not None:
            raise ValueError
        scopes = list(dict.fromkeys(found.scopes))
        if "groups" in found.optional_scopes and "groups" not in scopes:
            scopes.append("groups")
        return Settings(issuer=found.issuer, client_id=found.audience, scopes=scopes)
    except ValueError as exc:
        raise ValueError(
            tr("The OIDC application in the identity plan has invalid settings.")
        ) from exc
