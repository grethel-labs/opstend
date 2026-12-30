"""Why something failed: what OpsTend finds out by itself (see `opstend.diagnosis`)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request

from opstend import diagnosis as diagnose
from opstend import i18n
from opstend.api.asking import in_person
from opstend.api.auth import RANK, Role, Session
from opstend.core.host_names import name_of
from opstend.core.jobs import Job, JobError, JobState
from opstend.entry import service as entry_service
from opstend.i18n import tr
from opstend.memory_guard import events as memory_events
from opstend.workloads import uses
from opstend.workloads.backends import backend_for
from opstend.workloads.models import Workload
from opstend.zorec.commands import redact

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.diagnose")

LOOK_SECONDS = 30  # how long one look at a machine may take
LINES = 60  # of one container's log


def routes(app: FastAPI, rt: Runtime, viewer: Callable[..., Any]) -> None:
    def events(host_id: str) -> list[dict[str, Any]]:
        return (rt.store.get(memory_events.KIND, host_id) or {}).get("events") or []

    def incidents() -> list[dict[str, Any]]:
        return [
            {**x, "title": i18n.stored(x["title"], x.get("i18n", {}).get("title"))}
            for x in rt.incidents
        ]

    def host_of(job: Job) -> str:
        if job.target.startswith("workload/"):
            doc = rt.store.get("workload", job.target.removeprefix("workload/")) or {}
            host_id = str(doc.get("host_id") or "")
        else:
            host_id = job.target.removeprefix("host/")
        if rt.store.get("host", host_id):
            return host_id
        # Some jobs name no machine in their target: their steps do.
        return next((str(x.params["host"]) for x in job.steps if x.params.get("host")), "")

    def host_doc(host_id: str) -> dict[str, Any] | None:
        """The machine with the name people know it by."""
        host = rt.store.get("host", host_id) if host_id else None
        return {**host, "shown_name": name_of(rt.store, host_id)} if host else None

    def of_job(job: Job) -> dict[str, Any]:
        host_id = host_of(job)
        host = host_doc(host_id)
        app = rt.store.get("workload", job.target.removeprefix("workload/")) or {}
        return diagnose.job(
            job,
            subject=str(app.get("name") or ""),
            others=rt.engine.list(target=job.target),
            host=host,
            memory=events(host_id) if host else [],
            incidents=incidents(),
        )

    def failed_of(target: str) -> list[dict[str, Any]]:
        jobs = [j for j in rt.engine.list(target=target) if j.state == JobState.FAILED]
        return [of_job(j) for j in jobs[:3]]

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
        return i18n.localize(of_job(job))

    async def look(w: Workload) -> tuple[dict[str, Any] | None, dict[str, str], str]:
        """What the containers are and last printed. It only reads; nothing is started."""
        machine = rt.machines.get(w.host_id or "") if w.host_id else None
        runner = rt.demo_runner if rt.demo else machine.runner if machine else None
        if runner is None:
            return None, {}, tr("Its machine could not be asked now.")
        try:
            async with asyncio.timeout(LOOK_SECONDS):
                backend = backend_for(w)
                states = await backend.states(runner, backend.units(w), strict=True)
                units = {
                    name: {
                        "running": u.running,
                        "status": u.status,
                        "restarts": u.restarts,
                        "started": u.started,
                        "exit_code": u.exit_code,
                        "out_of_memory": u.out_of_memory,
                    }
                    for name, u in states.items()
                }
                logs = {
                    name: await backend.log_tail(runner, name, LINES)
                    for name, u in states.items()
                    if not u.running or u.restarts
                }
        except Exception as exc:  # a machine that fails to answer is not a diagnosis
            log.warning("could not look at %s: %s", w.id, exc)
            return None, {}, tr("Its machine could not be asked now.")
        return units, logs, ""

    async def known(w: Workload) -> tuple[list[str], bool]:
        """The application's secrets, and whether every one of them could be read."""
        found = await asyncio.gather(
            *(asyncio.to_thread(rt.vault.reveal, sid) for sid in w.secrets.values()),
            return_exceptions=True,
        )
        read = [str(v) for v in found if not isinstance(v, BaseException)]
        return read, len(read) == len(found)

    def by_name(asked: str) -> str:
        """The id of what is meant: a small model asks with the name the person used.
        Only a name that one thing alone has counts."""
        kinds = ("workload", "host", "service")
        if any(rt.store.get(kind, asked) for kind in kinds):
            return asked
        found = [
            str(doc["id"])
            for kind in kinds
            for doc in rt.store.list(kind)
            # An application's own service bears its name: the application is meant.
            if not (kind == "service" and doc.get("workload_id"))
            and asked.casefold()
            == str(name_of(rt.store, doc["id"]) if kind == "host" else doc.get("name")).casefold()
        ]
        return found[0] if len(found) == 1 else asked

    @app.get("/api/diagnose/objects/{object_id}", tags=["Diagnosis"])
    async def diagnose_object(
        object_id: str,
        request: Request,
        live: bool = True,
        lines: bool = False,
        s: Session = Depends(viewer),
    ) -> dict[str, Any]:
        """What is wrong with an application, a machine or a service, found without a
        language model, in the same shape as the diagnosis of a job. From the role
        operator the containers of an application are looked at, and their logs read for
        causes without repeating a line; `live=false` answers from what is stored, without
        asking the machine. With `lines=true` an administrator who is signed in to the web
        app gets the lines themselves (`log_lines`); tokens and AI programs never do. It
        only reads."""
        object_id = by_name(object_id)
        doc = rt.store.get("workload", object_id)
        if doc is not None:
            w = Workload.model_validate(doc)
            units: dict[str, Any] | None = None
            logs: dict[str, str] = {}
            no_look = ""
            if RANK[s.role] >= RANK[Role.OPERATOR]:
                if live:
                    units, logs, no_look = await look(w)
                elif (host_doc(w.host_id or "") or {}).get("health") == "unknown":
                    no_look = tr("Its machine could not be asked now.")
                else:
                    no_look = tr(
                        "This answer is from what was stored; the containers were not asked for it."
                    )
            services = [x for x in rt.store.list("service") if x.get("workload_id") == w.id]
            elsewhere = w.recovery_failed or {}
            may_read = s.role == Role.ADMIN and in_person(request, s)
            found = diagnose.application(
                {
                    **doc,
                    "recovery_failed": {name_of(rt.store, h): why for h, why in elsewhere.items()},
                },
                services=services,
                host=host_doc(w.host_id or ""),
                failed=failed_of(f"workload/{w.id}"),
                dependencies=uses.status(rt, w),
                publications=[
                    (p.hostname, str(p.state)) for p in entry_service.of_workload(rt.store, w.id)
                ],
                incidents=incidents(),
                memory=events(w.host_id) if w.host_id else [],
                units=units,
                logs=logs,
                no_look=no_look,
                with_lines=may_read,
            )
            if may_read and logs:
                found["lines_available"] = True
            if may_read and logs and lines:
                secrets, complete = await known(w)
                found["log_lines"] = {n: redact(text, secrets) for n, text in logs.items()}
                if not complete:
                    found["log_lines_note"] = tr(
                        "A secret of this application could not be read and so could not be "
                        "hidden. It may be in these lines."
                    )
            return i18n.localize(found)
        if host := host_doc(object_id):
            return i18n.localize(
                diagnose.machine(
                    host,
                    failed=failed_of(object_id) + failed_of(f"host/{object_id}"),
                    incidents=incidents(),
                    memory=events(object_id),
                )
            )
        if service := rt.store.get("service", object_id):
            return i18n.localize(diagnose.plain_service(service, incidents=incidents()))
        raise HTTPException(404, tr("There is no application, machine or service with this id."))
