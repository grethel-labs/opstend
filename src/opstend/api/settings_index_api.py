"""The list of all settings and the one way to change them (docs/design-element-system.md,
section 9), and what the earlier `PUT`s share: they answer with the job they prepared.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from opstend import first_steps, i18n, settings_change
from opstend.ai_tools import bridge
from opstend.api.asking import in_person
from opstend.api.auth import RANK, Role
from opstend.core.jobs import Job, JobError
from opstend.i18n import tr
from opstend.settings_change import Change
from opstend.settings_index import GROUPS, Doc, Refused, entries, of_adapter

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class Changes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The id of a setting (`GET /api/settings/index`) -> its new value.
    changes: dict[str, Any] = Field(default_factory=dict, max_length=100)
    # A secret -> its value, "" to remove it. Only from a person signed in to the web app.
    secrets: dict[str, str] = Field(default_factory=dict, max_length=20)


def _shown(job: Job) -> Any:
    return i18n.localize(job.model_dump(mode="json"))


def _permitted(rt: Runtime, s: Any, changes: list[Change], *, person: bool) -> None:
    for c in changes:
        c.person = c.group.permit(rt, s, c.old, c.new, in_person=person)


def may_read(job: Job, request: Request, s: Any) -> bool:
    """Whether this session reads the values of a job of settings in full."""
    ai = s.ai or bridge.SESSION in request.scope
    return not ai and RANK[Role(s.role)] >= settings_change.readers(job)


async def prepared(rt: Runtime, changes: list[Change], user: str, **how: Any) -> Job:
    try:
        return await settings_change.prepare(rt, changes, user, **how)
    except Refused as exc:
        raise HTTPException(exc.status, str(exc)) from exc


async def answer(
    rt: Runtime,
    request: Request,
    s: Any,
    changes: list[Change],
    shown: Callable[[], Any],
    *,
    reviewed: tuple[str, ...] = (),
    read_at: str = "",
    proven: Collection[str] = (),
) -> Any:
    """What an earlier `PUT` of settings answers. `202` in its old form with the values that
    still hold, `job` (the job that waits for approval) and its address in `Location`; in
    `Content-Location` where to read the values later, if the path can be read (`read_at`:
    where instead). `200` when
    nothing waits: everything was so already, or held at once (`Setting.at_once`).
    """
    person = in_person(request, s)
    changes = [c for c in changes if c.values or c.secrets]
    _permitted(rt, s, changes, person=person)
    if person:
        await settings_change.at_once(rt, changes, s.user)
    if not changes:
        if reviewed:
            await first_steps.mark_reviewed(rt, *reviewed)
        return shown()
    job = await prepared(rt, changes, s.user, in_person=person, reviewed=reviewed, proven=proven)
    body, headers = i18n.localize(shown()), {"Location": f"/api/jobs/{job.id}"}
    if isinstance(body, dict):
        body = {**body, "job": _shown(job)}
    if read_at or _can_be_read(request):
        headers["Content-Location"] = read_at or request.url.path
    return JSONResponse(body, status_code=202, headers=headers)


def _can_be_read(request: Request) -> bool:
    here = request.scope["route"].path
    return any(
        getattr(r, "path", "") == here and "GET" in (getattr(r, "methods", None) or ())
        for r in request.app.routes
    )


async def replace(
    rt: Runtime,
    request: Request,
    s: Any,
    group: str,
    doc: Doc,
    shown: Callable[[], Any],
    *,
    subject: str = "",
    secrets: dict[str, str] | None = None,
    reviewed: tuple[str, ...] = (),
    read_at: str = "",
    proven: Collection[str] = (),
) -> Any:
    """An earlier `PUT` that gives all settings of a group: the ones that differ change."""
    try:
        change = settings_change.compared(rt, GROUPS[group], subject, doc, secrets)
    except Refused as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return await answer(
        rt, request, s, [change], shown, reviewed=reviewed, read_at=read_at, proven=proven
    )


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    admin: Callable[..., Any],
    automation: Callable[..., Any],
) -> None:
    gates = {"operator": operator, "admin": admin, "automation": automation, "proof": admin}

    @app.get("/api/settings/index", tags=["Settings"])
    async def settings_index(
        app_id: str = Query("", alias="app"), s: Any = Depends(viewer)
    ) -> list[dict[str, Any]]:
        """Every setting of OpsTend and its machines, or with `app` those of one application:
        `id`, `name`, `help`, `type` (`text`, `number`, `yes-no`, `choice`, `list`, `secret`)
        with its `limits`, the `value` that holds and its `source`, the `role` that may
        change it, and `page`, where it is in the web app. `hidden`: your role does not see
        the value. A secret has no value here, only `set`. `by` is `person` for what only a
        person changes on that page, not a program; `at_once` names the values that hold at
        once when a person sets them there. Everything else changes with
        `POST /api/settings/changes`."""
        if app_id and rt.store.get("workload", app_id) is None:
            raise HTTPException(404, tr("Application not found"))
        # Zorec with an administrator's rights: their values are not for the model.
        reader = Role.OPERATOR if s.zorec_admin else Role(s.role)
        found = entries(rt, reader, app_id)
        if app_id:
            config = await app.state.app_config(app_id, s)
            found += of_adapter(app_id, config["blocks"])
        return list(i18n.localize(found))

    def of_an_app(keys: list[str]) -> dict[str, tuple[str, str]]:
        """The settings an application's adapter defines: (application, name)."""
        parts = {k: k.split("/", 3) for k in keys}
        return {
            k: (p[1], p[3]) for k, p in parts.items()
            if len(p) == 4 and p[0] == "apps" and p[2] == "config"
        }  # fmt: skip

    def wanted(body: Changes) -> list[Change]:
        if not body.changes and not body.secrets:
            raise HTTPException(422, tr("Name at least one setting."))
        if both := body.changes.keys() & body.secrets.keys():
            raise HTTPException(422, tr("{id} is there twice.", id=min(both)))
        try:
            return settings_change.asked(rt, body.changes, body.secrets)
        except Refused as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @app.post("/api/settings/changes", tags=["Settings"])
    async def change_settings(body: Changes, request: Request, s: Any = Depends(operator)) -> Any:
        """Prepare one job that changes the named settings; its preview shows every value
        before and after, and a person approves it. `changes` maps the id of a setting to
        its new value, `secrets` that of a secret to its value (kept sealed until the job
        ends; only from a person signed in to the web app, `403` otherwise). What the adapter
        of an application defines (`apps/<id>/config/<name>`) is tried on a copy of its data
        and goes in a request of its own. Values in `at_once` hold immediately for a person
        in the web app and are named in `applied`; `job` is then what is left, if anything.
        `404`: no such setting, `409`: nothing would change, `422`: not a possible value."""
        person = in_person(request, s)
        if body.secrets and not person:
            raise HTTPException(403, tr("Only a person types a secret, on its page."))
        adapters = of_an_app([*body.changes, *body.secrets])
        if adapters:
            if len({a for a, _ in adapters.values()}) > 1 or len(adapters) < len(
                body.changes
            ) + len(body.secrets):
                raise HTTPException(
                    422, tr("Change the settings of one application by themselves.")
                )
            return await in_the_app(adapters, body, s)
        changes = wanted(body)
        for c in changes:
            gates[c.group.gate](request)
            if person and c.group.asks(rt, c) == "key":  # typed here, not at the approval
                raise HTTPException(422, tr("Enter the key of the service."))
        if not changes:
            raise HTTPException(409, tr("Nothing would change."))
        _permitted(rt, s, changes, person=person)
        applied = await settings_change.at_once(rt, changes, s.user) if person else []
        if not changes:
            return {"applied": applied, "job": None}
        job = await prepared(rt, changes, s.user, in_person=person)
        return {"applied": applied, "job": _shown(job)} if applied else _shown(job)

    @app.get("/api/settings/changes/{job_id}", tags=["Settings"])
    async def read_change(
        job_id: str, request: Request, s: Any = Depends(viewer)
    ) -> dict[str, list[str]]:
        """What a waiting job of settings changes, for whoever decides about it: `effects`
        has one text for each step with every value in full, where the job itself, which
        everybody reads, shows only the beginning of an address or a topic. Never a secret.
        `403` where your role does not see the values on their page, and for an AI; `404`
        for other jobs and once the job has ended."""
        try:
            job = rt.engine.get(job_id)
        except JobError as exc:
            raise HTTPException(404, str(exc)) from exc
        found = settings_change.whole(rt, job)
        if found is None:
            raise HTTPException(404, tr("No change of settings waits under this number."))
        if not may_read(job, request, s):
            raise HTTPException(403, tr("Only administrators see these values."))
        return {"effects": list(i18n.localize(found))}

    async def of_that_app(names: dict[str, tuple[str, str]], body: Changes, s: Any) -> str:
        """The application these settings belong to, once each of them may be changed so."""
        subject = next(iter(names.values()))[0]
        blocks = (await app.state.app_config(subject, s))["blocks"]
        known = {x["id"]: x for x in of_adapter(subject, blocks)}
        for key in names:
            if key not in known:
                raise HTTPException(404, tr("There is no setting {id}.", id=key[:120]))
            if key in body.changes and known[key]["type"] == "secret":
                raise HTTPException(403, tr("Only a person types a secret, on its page."))
        return subject

    async def in_the_app(names: dict[str, tuple[str, str]], body: Changes, s: Any) -> Any:
        from opstend.api.workloads import NewSettings

        subject = await of_that_app(names, body, s)
        return await app.state.change_app_settings(
            subject,
            NewSettings(
                settings={names[k][1]: v for k, v in body.changes.items()},
                secrets={names[k][1]: v for k, v in body.secrets.items()},
            ),
            s,
        )

    @app.post("/api/settings/changes/check", tags=["Settings"])
    async def check_settings(body: Changes, s: Any = Depends(operator)) -> dict[str, str]:
        """Whether `POST /api/settings/changes` would take these `changes`, without preparing
        anything: `effect` is what the preview would say, empty where your role does not see
        the values (an administrator has to ask). Refuses as that call does."""
        if adapters := of_an_app(list(body.changes)):
            subject = await of_that_app(adapters, body, s)
            values = {adapters[k][1]: v for k, v in body.changes.items() if k in adapters}
            app.state.check_app_settings(subject, values)
            return {"effect": ""}
        changes = wanted(Changes(changes=body.changes))
        if not changes:
            raise HTTPException(409, tr("Nothing would change."))
        seen = [c for c in changes if RANK[Role(s.role)] >= RANK[c.group.reads]]
        said = [x for c in seen for x in settings_change.lines(rt, c)]
        return {"effect": str(i18n.localize(i18n.joined(said, "; "))) if seen == changes else ""}
