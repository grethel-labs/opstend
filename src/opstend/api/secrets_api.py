"""API of the secrets slot: OpenBao run by OpsTend or your own, unsealing, moving the
secrets of an updated fleet into it, access per node (see opstend.secretstore).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from opstend import appaccess, openbao, secretstore
from opstend.core.jobs import Job, Step
from opstend.i18n import said, tr, trn
from opstend.refusals import Said

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class Managed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str | None = Field(default=None, description="empty: OpsTend picks a host")
    unseal: Literal["auto", "manual"] = "auto"
    shares: int = Field(default=1, ge=1, le=10)
    threshold: int = Field(default=1, ge=1, le=10)


class External(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: str = Field(pattern=r"^https://[A-Za-z0-9.:\[\]-]+(:\d+)?/?$", max_length=300)
    ca_pem: str = Field(default="", max_length=20000)
    role_id: str = Field(min_length=8, max_length=200)
    secret_id: str = Field(min_length=8, max_length=200)


class Move(BaseModel):
    # "builtin" is still taken (1.x keeps what 1.0 took) and refused: OpenBao holds them.
    to: Literal["openbao", "builtin"] = "openbao"


class Share(BaseModel):
    model_config = ConfigDict(extra="forbid")
    share: str = Field(default="", max_length=200)
    reset: bool = False


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node: str = Field(max_length=100)
    area: str = Field(pattern=f"^{secretstore.AREA}$")
    access: Literal["read", "write"] = "read"
    reason: str = Field(default="", max_length=200)

    @field_validator("area", mode="before")
    @classmethod
    def not_closed(cls, area: Any) -> Any:
        # Before the pattern: odd spellings of a closed area get the reason, not a pattern error.
        if isinstance(area, str) and secretstore.closed(area):
            raise Said(secretstore.closed_why())
        if isinstance(area, str) and not re.fullmatch(secretstore.AREA, area):
            raise Said(
                tr(
                    "An area is one to five names separated by slashes, for example "
                    "shared/backup/. Each name starts with a lowercase letter or a digit, has "
                    "at most 41 characters, and uses only lowercase letters, digits, dots, "
                    "hyphens and underscores."
                )
            )
        return area

    # The other fields of this form answer in sentences too (the pattern and the limits
    # above stay in the schema).
    @field_validator("node", mode="before")
    @classmethod
    def node_named(cls, node: Any) -> Any:
        if isinstance(node, str) and len(node) > 100:
            raise Said(tr("Choose a node from the list."))
        return node

    @field_validator("access", mode="before")
    @classmethod
    def access_known(cls, access: Any) -> Any:
        if access not in ("read", "write"):
            raise Said(tr("Choose whether the node may only read, or read and change."))
        return access

    @field_validator("reason", mode="before")
    @classmethod
    def reason_short(cls, reason: Any) -> Any:
        if isinstance(reason, str) and len(reason) > 200:
            raise Said(tr("The reason may have at most 200 characters."))
        return reason


class Revoke(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node: str = Field(max_length=100)
    area: str = Field(max_length=250)


class Mode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unseal: Literal["auto", "manual"]
    # Going to automatic: the shares, which OpsTend then keeps.
    shares: list[str] = Field(default_factory=list, max_length=10)


class Writer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(
        description="true: switch the writer on (or get a new secret ID); false: off"
    )


class Renew(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keep_old: bool = Field(default=False, description="earlier secret IDs stay valid")


class NewValue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(max_length=500, description="below `apps/<name>/`, e.g. `ws-main/anna`")
    field: str = Field(default="password", max_length=64)
    value: str | None = Field(default=None, max_length=4096, description="empty: generate")
    generate: bool = False
    length: int = Field(default=appaccess.LENGTH, ge=16, le=128)


class ValueRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(max_length=500)
    field: str = Field(default="password", max_length=64)


class EntryRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(max_length=500)


class Rights(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Manual mode: the unseal key shares, passed on to OpenBao and kept nowhere.
    shares: list[str] = Field(default_factory=list, max_length=10)
    restart: bool = Field(default=False, description="cancel a root generation under way")


def refused(exc: Exception) -> HTTPException:
    """The answer for what `opstend.appaccess` refused, with its reason."""
    if isinstance(exc, LookupError):
        return HTTPException(404, str(exc))
    if isinstance(exc, (appaccess.Conflict, openbao.Unavailable)):
        return HTTPException(409, str(exc))
    return HTTPException(422, str(exc))


FAILS = (LookupError, ValueError, appaccess.Conflict, openbao.Unavailable)


def routes(
    app: FastAPI, rt: Runtime, admin: Callable[..., Any], interactive: Callable[..., Any]
) -> None:
    async def job(title: Any, steps: list[Step], user: str) -> Any:
        from opstend.api.app import dump

        created = await rt.engine.preview(
            Job(title=str(title), category="deploy", target="secrets/openbao", steps=steps,
                requested_by=user)
        )  # fmt: skip
        if not created.title:
            created.title = created.steps[0].effect
            await rt.engine._save(created)
        return dump(created)

    @app.get("/api/secrets/applications")
    async def applications(_: Any = Depends(admin)) -> dict[str, Any]:
        """Every application with what it holds: counts of settings, secrets and
        subscription credentials, where they lie in OpenBao, and what needs a person;
        those that need one first (docs/design-app-config.md)."""
        from opstend.api.app import dump
        from opstend.workloads import config_view
        from opstend.workloads.models import Workload, WorkloadState

        state = await asyncio.to_thread(config_view.openbao_state, rt)
        jobs = rt.engine.list()
        held = config_view.held_by(rt.store)
        rows = []
        for doc in rt.store.list("workload"):
            if doc.get("state") == WorkloadState.REMOVED:
                continue
            w = Workload.model_validate(doc)
            rows.append(config_view.summary(w, await config_view.compose(rt, w, state, jobs), held))
        rows.sort(key=lambda r: (config_view.ORDER[r["state"]], str(r["name"]).lower()))
        return dump({"applications": rows})

    @app.get("/api/secrets")
    async def secrets_state(_: Any = Depends(admin)) -> dict[str, Any]:
        """Where the secrets of applications live, and how OpenBao is (never a value)."""
        return await asyncio.to_thread(secretstore.overview, rt)

    def may_set_up() -> secretstore.Settings:
        settings = secretstore.load(rt)
        if settings.active:
            raise HTTPException(409, tr("OpenBao is set up already."))
        if secretstore.setting_up(rt) is not None:
            raise HTTPException(409, tr("OpenBao is being set up; see its job."))
        return settings

    @app.post("/api/secrets/openbao")
    async def run_openbao(body: Managed, s: Any = Depends(interactive)) -> Any:
        """Run OpenBao as a system service and move every secret that belongs there into
        it: one job with a preview. Without `host`, OpsTend picks one like for any system
        service. In automatic mode OpsTend keeps the unseal key shares and unseals after a
        restart; in manual mode they are shown once, and a person unseals. A new OpsTend
        does this by itself; this is for an updated fleet and for trying again.
        """
        from opstend.api.app import dump

        if body.threshold > body.shares:
            raise HTTPException(422, tr("More shares are needed than there are."))
        may_set_up()
        if body.host is not None:
            host = rt.store.get("host", body.host)
            if host is None or not host.get("address"):
                raise HTTPException(404, tr("Host not found"))
        try:
            job = await secretstore.setup(rt, s.user, host=body.host, unseal=body.unseal,
                                          shares=body.shares, threshold=body.threshold)  # fmt: skip
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return dump(job)

    @app.put("/api/secrets/external")
    async def use_external(body: External, s: Any = Depends(interactive)) -> dict[str, Any]:
        """Use your own OpenBao or Vault instead of one OpsTend runs; nothing is installed.
        OpsTend needs an AppRole that may create, read and delete under the KV version 2
        mount `opstend/`. It is tried at once. Secrets already stored in the built-in store
        (an updated fleet) move in a job for you to approve.
        """
        may_set_up()
        address = body.address.rstrip("/")
        probe = openbao.Client(address, body.ca_pem, role_id=body.role_id, secret_id=body.secret_id)

        def check() -> None:
            probe.status()
            path = "apps/.opstend-check"
            probe.write(path, "ok")
            if probe.read(path) != "ok":
                raise openbao.Unavailable("what was written could not be read back")
            probe.delete(path)

        try:
            await asyncio.to_thread(check)
        except (openbao.Unavailable, KeyError, OSError) as exc:
            raise HTTPException(
                422, tr("OpenBao did not work with these details: {reason}", reason=said(exc))
            ) from exc
        creds = json.dumps({"role_id": body.role_id, "secret_id": body.secret_id})
        doc = rt.vault.inside(secretstore.CREDENTIALS, creds, label="OpenBao: OpsTend's AppRole",
                              owner="secrets")  # fmt: skip
        await rt.write({"op": "put", "kind": "secret", "id": secretstore.CREDENTIALS, "data": doc})
        waiting = [d for d in secretstore.movable(rt) if d.get("held") != secretstore.HELD_OUTSIDE]
        await secretstore.save(
            rt,
            secretstore.Settings(provider="external", address=address, ca_pem=body.ca_pem,
                                 unseal="external", active=not waiting),
        )  # fmt: skip
        if waiting:
            await job("", [Step(action="secrets.move", params={"to": "openbao"})], s.user)
        rt.audit.record(s.user, "secrets.external", "secrets/openbao", detail={"address": address})
        return await asyncio.to_thread(secretstore.overview, rt)

    def no_way_back() -> HTTPException:
        return HTTPException(
            409,
            tr(
                "OpenBao holds the secrets of applications and services; the built-in store "
                "keeps only OpsTend's own access data. To use your own OpenBao or Vault "
                "instead, enter it under Settings, Secrets before OpenBao is in use."
            ),
        )

    @app.delete("/api/secrets/openbao")
    async def stop_using(_: Any = Depends(interactive)) -> dict[str, Any]:
        """Refused since OpenBao holds the secrets of applications and services: there is
        no built-in store for them to go back to. Kept so that 1.x callers get the reason.
        """
        raise no_way_back()

    @app.post("/api/secrets/move")
    async def move(body: Move, s: Any = Depends(interactive)) -> Any:
        """Move what is still in the built-in store (an updated fleet) into OpenBao, as a
        job with a preview, a check and a way back. `to: builtin` is refused.
        """
        if body.to != "openbao":
            raise no_way_back()
        if old := secretstore.behind(rt):
            raise HTTPException(409, old)
        if not secretstore.load(rt).address:
            raise HTTPException(
                409, tr("OpenBao is not set up. Set it up under Settings, Secrets.")
            )
        return await job("", [Step(action="secrets.move", params={"to": body.to})], s.user)

    @app.post("/api/secrets/unseal")
    async def unseal(body: Share, s: Any = Depends(interactive)) -> dict[str, Any]:
        """Pass one unseal key share on to OpenBao. OpsTend keeps nothing of it."""
        bao = secretstore.client(rt)
        if bao is None:
            raise HTTPException(
                409, tr("OpenBao is not set up. Set it up under Settings, Secrets.")
            )
        try:
            if body.reset:
                await asyncio.to_thread(bao.forget_shares)
                status = await asyncio.to_thread(bao.status)
            else:
                status = await asyncio.to_thread(bao.unseal, body.share.strip())
        except openbao.Unavailable as exc:
            raise HTTPException(422, tr("OpenBao did not take this key: {reason}",
                                        reason=said(exc))) from exc  # fmt: skip
        rt.audit.record(s.user, "secrets.unseal", "secrets/openbao",
                        detail={"sealed": status.sealed})  # fmt: skip
        return status.__dict__

    @app.post("/api/secrets/shares")
    async def shares(s: Any = Depends(interactive)) -> dict[str, list[str]]:
        """The unseal key shares of manual mode, once. Afterwards OpsTend has no copy."""
        try:
            found = await secretstore.show_once(rt)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        rt.audit.record(s.user, "secrets.shares_shown", "secrets/openbao")
        return {"shares": found}

    @app.put("/api/secrets/unseal-mode")
    async def unseal_mode(body: Mode, s: Any = Depends(interactive)) -> dict[str, Any]:
        """Automatic: OpsTend keeps the shares you give and unseals by itself. Manual:
        OpsTend deletes its copy; you get the shares once to keep them.
        """
        settings = secretstore.load(rt)
        if settings.provider != "managed":
            raise HTTPException(409, tr("Only an OpenBao OpsTend runs can be unsealed by it."))
        if body.unseal == settings.unseal:
            return await asyncio.to_thread(secretstore.overview, rt)
        if body.unseal == "auto":
            if len(body.shares) < settings.threshold:
                raise HTTPException(422, trn('Give {count} unseal key share.', "Give {count} unseal key shares.",
                                            count=settings.threshold))  # fmt: skip
            doc = rt.vault.inside(secretstore.SHARES, json.dumps(body.shares),
                                  label="OpenBao: unseal key shares", owner="secrets")  # fmt: skip
            await rt.write({"op": "put", "kind": "secret", "id": secretstore.SHARES, "data": doc})
        else:
            try:
                kept = rt.vault.reveal(secretstore.SHARES)
            except KeyError:
                kept = ""
            if kept:
                doc = rt.vault.inside(secretstore.SHOW_ONCE, kept,
                                      label="OpenBao: unseal key shares", owner="secrets")  # fmt: skip
                await rt.write(
                    {"op": "put", "kind": "secret", "id": secretstore.SHOW_ONCE, "data": doc}
                )
            await rt.write({"op": "delete", "kind": "secret", "id": secretstore.SHARES})
        await secretstore.save(rt, settings.model_copy(update={"unseal": body.unseal}))
        rt.audit.record(s.user, "secrets.unseal_mode", "secrets/openbao",
                        detail={"unseal": body.unseal})  # fmt: skip
        return await asyncio.to_thread(secretstore.overview, rt)

    # -- access per node --------------------------------------------------------------

    @app.get("/api/secrets/access")
    async def node_access(_: Any = Depends(admin)) -> dict[str, Any]:
        """What each node may read in OpenBao by itself (the secrets of the applications
        on its machine), what a person granted it, and whether OpenBao knows the nodes.
        """
        return {
            "nodes": secretstore.access(rt),
            "state": json.loads(rt.store.meta(secretstore.NODES) or "{}"),
        }

    @app.post("/api/secrets/grants")
    async def grant(body: Grant, s: Any = Depends(interactive)) -> dict[str, Any]:
        """Let a node read (or read and change) one area of OpenBao beyond its
        applications: `apps/<id>/`, or an area of your own under `opstend/`.
        """
        node = rt.store.get("node", body.node)
        if node is None:
            raise HTTPException(404, tr("Node not found"))
        area = body.area if body.area.endswith("/") else body.area + "/"
        doc = {
            "id": f"{body.node}:{area}",
            "node": body.node,
            "area": area,
            "access": body.access,
            "reason": body.reason,
            "by": s.user,
            "at": time.time(),
        }
        await rt.write({"op": "put", "kind": secretstore.GRANT, "id": doc["id"], "data": doc})
        rt.audit.record(s.user, "secrets.grant", f"node/{body.node}",
                        detail={"area": area, "access": body.access})  # fmt: skip
        await secretstore.keep_nodes(rt)
        return await node_access(s)

    @app.post("/api/secrets/grants/remove")
    async def revoke(body: Revoke, s: Any = Depends(interactive)) -> dict[str, Any]:
        """Take a grant away: the node can no longer read there. What it read before may
        still be on it - change those secrets if that matters.
        """
        gid = f"{body.node}:{body.area}"
        if rt.store.get(secretstore.GRANT, gid) is None:
            raise HTTPException(404, tr("No such grant."))
        await rt.write({"op": "delete", "kind": secretstore.GRANT, "id": gid})
        rt.audit.record(s.user, "secrets.revoke", f"node/{body.node}", detail={"area": body.area})
        await secretstore.keep_nodes(rt)
        return await node_access(s)

    # -- access for applications outside OpsTend (opstend.appaccess) -------------------

    @app.get("/api/secrets/apps")
    async def app_accesses(_: Any = Depends(admin)) -> dict[str, Any]:
        """Whether OpsTend may manage the access of applications outside it in OpenBao
        (`rights.state`: ok, missing, unknown, none; `lines`: what your own OpenBao's
        policy for OpsTend needs), and every access: name, read prefixes, secret ID
        settings and expiry, whether OpenBao still has it. Never a role ID or secret ID.
        """
        return await appaccess.overview(rt)

    @app.post("/api/secrets/apps")
    async def make_app_access(
        body: appaccess.AccessRequest, response: Response, s: Any = Depends(interactive)
    ) -> dict[str, Any]:
        """Give an application outside OpsTend read access below `apps/<name>/`: policy
        and AppRole `opstend-app-<name>` in OpenBao, tokens for 15 minutes. The answer
        carries the role ID and a secret ID once; OpsTend keeps neither.
        """
        response.headers["Cache-Control"] = "no-store"
        try:
            return await appaccess.create(rt, body, s.user)
        except FAILS as exc:
            raise refused(exc) from exc

    @app.post("/api/secrets/apps/{name}/secret-id")
    async def renew_app_access(
        name: str, body: Renew, response: Response, s: Any = Depends(interactive)
    ) -> dict[str, Any]:
        """A new secret ID for an access, shown once with its role ID. The earlier ones
        stop working unless `keep_old` (to hand over without a gap).
        """
        response.headers["Cache-Control"] = "no-store"
        try:
            return await appaccess.renew(rt, name, body.keep_old, s.user)
        except FAILS as exc:
            raise refused(exc) from exc

    @app.post("/api/secrets/apps/{name}/writer")
    async def set_app_writer(
        name: str, body: Writer, response: Response, s: Any = Depends(interactive)
    ) -> dict[str, Any]:
        """Switch the optional writer of an access on or off (off by default). The writer
        is a second AppRole `opstend-app-<name>.writer` that can only create and update
        below the access's prefixes: it cannot read, list or delete. Switching on again
        issues a new secret ID and ends the old ones; the answer carries the writer's
        role ID and secret ID once.
        """
        response.headers["Cache-Control"] = "no-store"
        try:
            return await appaccess.set_writer(rt, name, body.enabled, s.user)
        except FAILS as exc:
            raise refused(exc) from exc

    @app.delete("/api/secrets/apps/{name}")
    async def remove_app_access(name: str, s: Any = Depends(interactive)) -> dict[str, Any]:
        """End an access: its AppRole and policy go from OpenBao at once. Its values stay
        until they are removed one by one.
        """
        try:
            await appaccess.remove(rt, name, s.user)
        except FAILS as exc:
            raise refused(exc) from exc
        return await appaccess.overview(rt)

    @app.get("/api/secrets/apps/{name}/values")
    async def app_values(name: str, _: Any = Depends(admin)) -> list[dict[str, Any]]:
        """The entries below `apps/<name>/`: path, and the fields OpsTend stored there
        (`known: false` for an entry made elsewhere). Never a value.
        """
        try:
            return await appaccess.values(rt, name)
        except FAILS as exc:
            raise refused(exc) from exc

    @app.post("/api/secrets/apps/{name}/values")
    async def put_app_value(
        name: str, body: NewValue, response: Response, s: Any = Depends(interactive)
    ) -> dict[str, Any]:
        """Store one field of an entry below `apps/<name>/`: the `value` given, or with
        `generate` a random one of `length` letters and digits, which the answer carries
        once. Other fields of the entry stay.
        """
        response.headers["Cache-Control"] = "no-store"
        if body.generate == bool(body.value):
            raise HTTPException(422, tr("Give a value, or let OpsTend make one."))
        try:
            return await appaccess.put_value(rt, name, body.path, body.field,
                                             None if body.generate else body.value,
                                             body.length, s.user)  # fmt: skip
        except FAILS as exc:
            raise refused(exc) from exc

    @app.post("/api/secrets/apps/{name}/values/reveal")
    async def reveal_app_value(
        name: str, body: ValueRef, response: Response, s: Any = Depends(interactive)
    ) -> dict[str, str]:
        """One value, for a person in the web app; each time is recorded with access,
        path and field.
        """
        response.headers["Cache-Control"] = "no-store"
        try:
            value = await appaccess.reveal(rt, name, body.path, body.field, s.user)
        except FAILS as exc:
            raise refused(exc) from exc
        return {"path": body.path, "field": body.field, "value": value}

    @app.post("/api/secrets/apps/{name}/values/remove")
    async def remove_app_value(
        name: str, body: EntryRef, s: Any = Depends(interactive)
    ) -> dict[str, bool]:
        """Delete an entry below `apps/<name>/` with every version of it."""
        try:
            await appaccess.remove_value(rt, name, body.path, s.user)
        except FAILS as exc:
            raise refused(exc) from exc
        return {"ok": True}

    @app.post("/api/secrets/rights")
    async def upgrade_rights(body: Rights, s: Any = Depends(interactive)) -> Any:
        """Once, for an OpenBao OpsTend runs that was set up before application accesses
        existed: the host agent where OpenBao runs makes a one-time root token over
        OpenBao's local socket with generate-root and the unseal key shares (kept ones in
        automatic mode, `shares` in manual mode), writes OpsTend's compiled policy and
        revokes the token at once, also on failure. The token never leaves the agent;
        nothing of the shares or the token is kept. 409 while OpenBao must be updated to
        the adapter with that socket first. Poll the task under
        `/api/onboarding/tasks/{id}`.
        """
        from opstend.api.app import dump

        settings = secretstore.load(rt)
        if settings.provider != "managed":
            raise HTTPException(409, tr("OpsTend gets its rights in your own OpenBao or Vault "
                                        "from you: add the lines shown to its policy."))  # fmt: skip
        shares = [x.strip() for x in body.shares if x.strip()]
        if settings.unseal == "manual" and len(shares) < settings.threshold:
            raise HTTPException(422, trn("Give {count} unseal key share.",
                                         "Give {count} unseal key shares.",
                                         count=settings.threshold))  # fmt: skip
        if rt.demo:
            raise HTTPException(409, tr("The demo has no OpenBao; this works on real systems."))
        if not appaccess.has_socket(rt, settings.workload):
            raise HTTPException(409, tr("Update OpenBao first: the newer version of its "
                                        "adapter has the local socket OpsTend needs for "
                                        "this. OpenBao restarts once."))  # fmt: skip

        async def work(progress: Any) -> dict[str, Any]:
            try:
                result = await appaccess.upgrade(rt, shares, body.restart, progress)
            except Exception:
                rt.audit.record(s.user, "secrets.rights", secretstore.TARGET, outcome="failed")
                raise
            rt.audit.record(s.user, "secrets.rights", secretstore.TARGET)
            return result

        return dump(rt.tasks.start("secrets-rights",
                                   tr("Give OpsTend more rights in OpenBao"), work))  # fmt: skip
