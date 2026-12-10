"""The emergency path of the AI gateway (`opstend.workloads.emergency`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from opstend.api.auth import Role
from opstend.core.jobs import Job, JobError, Step
from opstend.i18n import tr
from opstend.runtime import Runtime
from opstend.workloads import emergency


class Allow(BaseModel):
    app: str = Field(max_length=64)
    alias: str = Field(max_length=70)
    chain: list[str] = Field(min_length=1, max_length=5)
    secrets: str = Field("refuse", pattern="^(refuse|redact)$")
    ask_first: bool = False


class Of(BaseModel):
    app: str = Field(max_length=64)
    alias: str | None = Field(None, max_length=70)


class Approve(Of):
    since: str = Field("", max_length=40)


class Switch(BaseModel):
    on: bool


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    admin: Callable[..., Any],
    dump: Callable[[Any], Any],
) -> None:
    def known(workload_id: str) -> str:
        if rt.store.get("workload", workload_id) is None:
            raise HTTPException(404, tr("Workload not found"))
        return workload_id

    def person(s: Any) -> None:
        if s.ai:
            raise HTTPException(403, tr("An AI can prepare changes. A person approves them."))

    async def job(action: str, params: dict[str, Any], s: Any, *, confirmed: bool = False) -> Any:
        created = await rt.engine.preview(
            Job(
                title="",
                category="deploy",
                target=f"workload/{params['gateway']}" if "gateway" in params else "emergency",
                steps=[Step(action=action, params=params)],
                requested_by=s.user,
            )
        )
        created.title = created.steps[0].effect
        await rt.engine._save(created)
        if confirmed:
            try:
                created = await rt.engine.approve(created.id, s.user, created.fingerprint)
            except JobError as exc:
                raise HTTPException(409, str(exc)) from exc
            await rt.dispatch()
        return dump(created)

    @app.get("/api/workloads/{workload_id}/emergency")
    async def see(workload_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """For an application that is an AI gateway (`applies`): which applications may use
        its emergency path, the providers a chain can name, and whether it is in use.
        """
        return await emergency.view(rt, known(workload_id))

    @app.post("/api/workloads/{workload_id}/emergency")
    async def allow(workload_id: str, body: Allow, s: Any = Depends(operator)) -> Any:
        """Allow an application the emergency path of this gateway for one local model or
        alias. Returns a job whose preview says what may leave and to whom; an
        administrator approves it. 409 when the application has no key of its own here.
        """
        person(s)  # not something a model prepares
        params = {
            "workload": body.app,
            "gateway": known(workload_id),
            "alias": body.alias,
            "chain": body.chain,
            "secrets": body.secrets,
            "ask_first": body.ask_first,
        }
        try:
            emergency.check(rt.store, params)
        except emergency.Failed as exc:
            raise HTTPException(409, exc.args[0]) from exc
        return await job("emergency.grant", params, s)

    @app.post("/api/workloads/{workload_id}/emergency/remove")
    async def remove(workload_id: str, body: Of, s: Any = Depends(operator)) -> Any:
        """Take an application's emergency path away (one alias, or all). Returns a job."""
        params = {"workload": known(body.app), "gateway": known(workload_id), "alias": body.alias}
        return await job("emergency.revoke", params, s)

    @app.post("/api/workloads/{workload_id}/emergency/approve")
    async def approve(workload_id: str, body: Approve, s: Any = Depends(admin)) -> dict[str, Any]:
        """Open a grant that asks first for the outage identified by `since`.
        Returns the job approved by this administrator's explicit request.
        """
        person(s)
        return await job(
            "emergency.approve",
            {
                "gateway": known(workload_id),
                "workload": known(body.app),
                "alias": body.alias or "",
                "since": body.since,
                "user": s.user,
            },
            s,
            confirmed=True,
        )

    @app.post("/api/emergency/switch")
    async def switch(body: Switch, s: Any = Depends(operator)) -> dict[str, Any]:
        """Switch every emergency path with a job approved by this request. Operators may
        switch off; only an administrator switches on. Gateways that cannot be reached
        are retried when they answer.
        """
        person(s)
        if body.on and s.role != Role.ADMIN:
            raise HTTPException(403, tr("Only administrators can approve this."))
        return await job("emergency.switch", {"on": body.on, "user": s.user}, s, confirmed=True)
