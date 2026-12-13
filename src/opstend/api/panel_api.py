"""API of panels: the pages an application brings into the web app (panel v1).

What a panel shows comes from the application's read commands, run for viewers directly.
What it changes is a job `panel.action` with a preview and a person's approval, by the
role the adapter names; results marked secret are shown once (`opstend.workloads.panel_run`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from opstend import i18n
from opstend.api.auth import Role
from opstend.core.jobs import Job, JobError, Step
from opstend.core.models import PublicationState
from opstend.i18n import tr
from opstend.workloads import panel, panel_run

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class Run(BaseModel):
    """The input of a changing action of a panel; checked against its schema."""

    model_config = ConfigDict(extra="forbid")
    input: dict[str, Any] = Field(default_factory=dict)


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    admin: Callable[..., Any],
    dump: Callable[[Any], Any],
) -> None:
    def link(workload_id: str, service: str, port: int) -> str | None:
        """The address of the application's own interface: only a publication of this
        application, never an address the service names."""
        for doc in rt.store.list("publication"):
            if (doc.get("workload_id"), doc.get("service"), doc.get("port")) != (
                workload_id,
                service,
                port,
            ):
                continue
            if doc.get("state", PublicationState.LIVE) == PublicationState.LIVE:
                return f"https://{doc['hostname']}/"
        return None

    def failed(exc: panel_run.PanelError) -> HTTPException:
        return HTTPException(exc.status, exc.message)

    @app.get("/api/workloads/{workload_id}/panel", tags=["Applications"])
    async def get_panel(workload_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """The pages the application brings (`pages`, in the reader's language; English
        where the service has no translation) and the actions they use (`actions`: label,
        whether it only reads, the role that may run it, whether it has a preview, its
        input schema). A `link` section carries `url`: the application's own interface
        through one of its publications, or null when it has none. An application without
        a panel has no pages."""
        if rt.store.get("workload", workload_id) is None:
            raise HTTPException(404, tr("Application not found"))
        try:
            adapter = panel_run.adapter_with_panel(rt, workload_id)
        except panel_run.NotFound:
            return {"pages": [], "actions": {}}
        shown = panel.view(adapter, i18n.current.get())
        for page in shown["pages"]:
            for section in page["sections"]:
                if section["type"] == "link":
                    section["url"] = link(workload_id, section["service"], section["port"])
        return shown

    @app.get("/api/workloads/{workload_id}/panel/data/{action}", tags=["Applications"])
    async def panel_data(workload_id: str, action: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """Run a read action of the application's panel and return what it printed as
        `data`. 502 when the service failed (its own words) or did not answer as agreed
        (not the envelope, more than 1 MiB, or not within 60 seconds); a changing action
        is refused here: it runs as a job."""
        try:
            found = panel_run.action_of(rt, workload_id, action)
            if not found.read:
                raise panel_run.PanelError(
                    tr("This action changes something: it runs as a job, with a preview.")
                )
            answer = await panel_run.run(rt, workload_id, found, None)
        except panel_run.PanelError as exc:
            raise failed(exc) from None
        return {"data": answer.data}

    @app.post("/api/workloads/{workload_id}/panel/actions/{action}", tags=["Applications"])
    async def panel_action(
        workload_id: str, action: str, body: Run, s: Any = Depends(operator)
    ) -> Any:
        """Prepare a changing action of the application's panel as a job `panel.action`.
        The input is checked against the action's schema first; with `preview` in the
        adapter the service says in the preview what it will do. An action the adapter
        gives the role `admin` is prepared and approved by administrators only. After the
        job ran, its step output holds the result (`data`); keys listed in `secret` are
        fetched once with `GET /api/jobs/{job}/panel-result`."""
        try:
            found = panel_run.action_of(rt, workload_id, action)
            if found.read:
                raise panel_run.PanelError(tr("This action only reads: its data is on the page."))
            if found.role == "admin" and s.role != Role.ADMIN:
                raise panel_run.Refused(tr("Only administrators can approve this."))
            given = panel_run.check_input(found, body.input)
        except panel_run.PanelError as exc:
            raise failed(exc) from None
        step = Step(
            action=panel_run.ACTION,
            params={"workload": workload_id, "action": action, "input": given, "role": found.role},
        )
        try:
            created = await rt.engine.preview(
                Job(title="", category="deploy", target=f"workload/{workload_id}",
                    steps=[step], requested_by=s.user)
            )  # fmt: skip
        except JobError as exc:
            raise HTTPException(409, str(exc)) from None
        created.title = created.steps[0].effect
        await rt.engine._save(created)
        return dump(created)

    @app.get("/api/jobs/{job_id}/panel-result", tags=["Jobs, updates and policy"])
    async def panel_result(job_id: str, s: Any = Depends(operator)) -> dict[str, Any]:
        """The values of a panel action's result that the adapter marks secret, such as a
        first password: once, for the person who prepared or approved the job (or an
        administrator). Afterwards OpsTend keeps no copy and answers 404."""
        try:
            job = rt.engine.get(job_id)
        except JobError:
            raise HTTPException(404, tr("This job does not exist.")) from None
        steps = [st for st in job.steps if st.action == panel_run.ACTION]
        if not steps:
            raise HTTPException(404, tr("This job does not exist."))
        mine = s.user in (job.requested_by, job.approved_by)
        if any(panel_run.admin_only(st) for st in steps) and s.role != Role.ADMIN:
            raise HTTPException(403, tr("Only administrators can approve this."))
        if not mine and s.role != Role.ADMIN:
            raise HTTPException(403, tr("Only the person who prepared or approved it sees this."))
        try:
            return {"data": await panel_run.show_once(rt, job_id)}
        except panel_run.PanelError as exc:
            raise failed(exc) from None
