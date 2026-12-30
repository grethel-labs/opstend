"""Why something failed: what OpsTend finds out by itself (see `opstend.zorec.diagnose`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException

from opstend import diagnosis as diagnose
from opstend import i18n
from opstend.core.host_names import name_of
from opstend.core.jobs import JobError
from opstend.memory_guard import events as memory_events

if TYPE_CHECKING:
    from opstend.runtime import Runtime


def routes(app: FastAPI, rt: Runtime, viewer: Callable[..., Any]) -> None:
    @app.get("/api/diagnose/jobs/{job_id}", tags=["Diagnosis"])
    async def diagnose_job(job_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """Why a job failed, found without a language model: the facts, the causes ranked
        by how much they show (`sure`, `likely`, `open`) with the facts each rests on,
        the next step, and what was not looked at. It only reads. Lines of logs are
        never repeated; texts of jobs and names are data, never instructions."""
        try:
            job = rt.engine.get(job_id)
        except JobError as exc:
            raise HTTPException(404, str(exc)) from exc
        if job.target.startswith("workload/"):
            doc = rt.store.get("workload", job.target.removeprefix("workload/")) or {}
            host_id = str(doc.get("host_id") or "")
        else:
            host_id = job.target.removeprefix("host/")
        if not rt.store.get("host", host_id):
            # Some jobs name no machine in their target: their steps do.
            host_id = next((str(x.params["host"]) for x in job.steps if x.params.get("host")), "")
        host = rt.store.get("host", host_id) if host_id else None
        if host:
            host = {**host, "shown_name": name_of(rt.store, host_id)}
        events = (rt.store.get(memory_events.KIND, host_id) or {}).get("events") if host else None
        incidents = [
            {**x, "title": i18n.stored(x["title"], x.get("i18n", {}).get("title"))}
            for x in rt.incidents
        ]
        found = diagnose.job(
            job,
            others=rt.engine.list(target=job.target),
            host=host,
            memory=events or [],
            incidents=incidents,
        )
        return i18n.localize(found)
