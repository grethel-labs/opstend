"""API of panels: the pages an application brings into the web app (panel v1).

What a panel shows comes from the application's read commands, run for viewers directly.
What it changes is a job `panel.action` with a preview and a person's approval, by the
role the adapter names; results marked secret are shown once (`opstend.workloads.panel_run`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException

from opstend import i18n
from opstend.core.models import PublicationState
from opstend.i18n import tr
from opstend.workloads import panel, panel_run

if TYPE_CHECKING:
    from opstend.runtime import Runtime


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
