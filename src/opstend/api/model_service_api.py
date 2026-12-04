"""API of the model service OpsTend runs for Zorec (see opstend.model_service)."""

from __future__ import annotations

import math
from collections.abc import Callable
from enum import Enum
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from opstend import model_service as ms
from opstend.core.jobs import Job, Step
from opstend.i18n import tr
from opstend.workloads import manager
from opstend.workloads.models import Environment

if TYPE_CHECKING:
    from opstend.runtime import Runtime

TAG: list[str | Enum] = ["Model service"]


class Run(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(max_length=200, description="The host that runs the service")
    adapter: str = Field(
        default="inference",
        max_length=40,
        description="`inference` (on the CPU) or `inference-vulkan` (on a GPU through Vulkan)",
    )
    model: str = Field(max_length=80, description="An id of the model table, see `choices`")
    names: str = Field(
        default="",
        max_length=600,
        description="The address or name clients use; it goes into the service's "
        "certificate. Several are separated by commas. Empty: the host's address",
    )
    context: int | None = Field(
        default=None,
        ge=1024,
        le=1_048_576,
        description="Context window in tokens; empty: the model table's value. A larger "
        "window needs more memory",
    )
    use: bool = Field(
        default=True,
        description="Zorec uses the model from then on (and AI is turned on); a model it "
        "uses now stays as the fallback. False: it is only added to Zorec's model sources",
    )


class Connect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workload: str = Field(
        default="", max_length=60, description="The application; empty: the one installed"
    )
    use: bool = True


def routes(app: FastAPI, rt: Runtime, admin: Callable[..., Any]) -> None:
    async def job(title: str, target: str, steps: list[Step], user: str) -> Any:
        from opstend.api.app import dump

        created = await rt.engine.preview(
            Job(title=title, category="deploy", target=target, steps=steps, requested_by=user)
        )
        return dump(created)

    @app.get("/api/model-service", tags=TAG)
    async def model_service(_: Any = Depends(admin)) -> dict[str, Any]:
        """The model service OpsTend runs for Zorec: the application, whether Zorec uses
        it, how far its first start is (`starting`: text and percent while the model
        downloads), the hosts that can run it and, if OpsTend cannot, why. Never the key.
        """
        return ms.overview(rt)

    @app.get("/api/model-service/choices", tags=TAG)
    async def choices(host: str = Query(max_length=200), _: Any = Depends(admin)) -> dict[str, Any]:
        """The models of the table that ships with OpsTend, on the CPU and on a GPU, for
        one host: whether each fits (memory the model needs against the memory free there,
        a GPU render node for the GPU image), why not, how long its first start may take,
        and which one is chosen first. `gpu` says what the host reports: `yes` (AMD or
        Intel render node), `unknown` (another render node: the GPU image works only if its
        driver does) or `no`. Downloads nothing.
        """
        doc = rt.store.get("host", host)
        if doc is None:
            raise HTTPException(404, tr("Host not found"))
        return {
            "host": host,
            "gpu": ms.gpu_of(doc),
            "names": doc.get("address") or "",
            "choices": ms.choices(rt, doc),
        }

    @app.post("/api/model-service", tags=TAG)
    async def run(body: Run, request: Request, s: Any = Depends(admin)) -> Any:
        """Let OpsTend run the model service: one job with a preview. It installs the
        service from its curated adapter with a key OpsTend makes up, waits for the model
        download (the job says how far it is; as long as the size needs at 1 MB/s), runs
        its checks, fetches its address, certificate authority and models, asks it for one
        short answer with that key and authority, and only then adds it as Zorec's model
        source. Until then Zorec stays as it is.
        """
        if reason := ms.not_installable(rt):
            raise HTTPException(409, reason)
        if ms.application(rt) is not None:
            raise HTTPException(
                409,
                tr("OpsTend runs the model service already. Stop it first to run it elsewhere."),
            )
        found = ms.adapter(rt, body.adapter)
        setting = ms.model_setting(found) if found else None
        if found is None or setting is None:
            raise HTTPException(404, tr("Adapter not found"))
        model = ms.entry(body.model)
        if model is None or body.model not in setting.options:
            raise HTTPException(
                422, tr("{model} is not a model of this service.", model=body.model[:80])
            )
        host = rt.store.get("host", body.host)
        if host is None or not host.get("address"):
            raise HTTPException(404, tr("Host not found"))
        try:
            names = ms.valid_names(body.names or str(host["address"]))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        limit = int(model.get("context_max") or 0)
        if body.context and limit and body.context > limit:
            raise HTTPException(
                422, tr("{model} takes at most {limit} tokens.", model=model["name"], limit=limit)
            )
        wid = ms.free_id(rt)
        w, reasons = ms.candidate(rt, host, found, model, wid)
        if reasons:
            raise HTTPException(
                409,
                tr("{model} does not fit on {host}: {reasons}.", model=model["name"],
                   host=host.get("name", body.host), reasons="; ".join(reasons)),
            )  # fmt: skip
        settings: dict[str, Any] = {"model": model["id"], "names": ",".join(names)}
        if body.context:
            settings["context"] = body.context
        install = manager.InstallRequest(
            adapter=found.id,
            id=wid,
            name=found.name,
            host=body.host,
            environment=Environment.PRODUCTION,
            settings=settings,
            resources=w.resources,
        )
        allowed = ms.patience(model)
        then = [
            Step(
                action="model_service.start",
                params={
                    "workload": wid,
                    "model": model["id"],
                    "name": model["name"],
                    "size": ms.gigabytes(int(model["size"])),
                    "minutes": math.ceil(allowed / 60),
                    "patience": allowed,
                },
            ),
            Step(
                action="model_service.connect",
                params={"workload": wid, "model": model["id"], "use": body.use},
            ),
        ]
        return await request.app.state.install_with(
            install,
            s,
            then,
            title=tr("Let OpsTend run the model service"),
            deploy={"later": True},
        )

    @app.post("/api/model-service/connect", tags=TAG)
    async def connect(body: Connect, s: Any = Depends(admin)) -> Any:
        """Connect the model service OpsTend runs to Zorec again, for example after its
        model source was removed in the AI settings: one job that fetches the connection
        data, asks the service a real question and adds it.
        """
        current = ms.application(rt)
        wid = body.workload or (current or {}).get("id") or ""
        doc = rt.store.get("workload", wid) if wid else None
        if doc is None or doc.get("adapter") not in ms.ADAPTERS or doc.get("state") == "removed":
            raise HTTPException(404, tr("OpsTend does not run the model service."))
        if doc.get("state") != "running":
            raise HTTPException(
                409, tr("The model service does not run. Start it on its page first.")
            )
        model = (doc.get("settings") or {}).get("model") or ""
        step = Step(
            action="model_service.connect",
            params={"workload": wid, "model": model, "use": body.use},
        )
        return await job(tr("Connect the model service to Zorec"), f"workload/{wid}",
                         [step], s.user)  # fmt: skip

    @app.delete("/api/model-service", tags=TAG)
    async def stop(s: Any = Depends(admin)) -> Any:
        """Stop running the model service: one job with a preview. Zorec stops using it
        (a fallback model it had takes over, otherwise it answers with rules), OpsTend
        forgets its key, and the application is removed with the models it downloaded.
        """
        managed = ms.load(rt)
        current = ms.application(rt)
        wid = (current or {}).get("id") or (managed.workload if managed else "")
        if not wid:
            raise HTTPException(409, tr("OpsTend does not run the model service."))
        steps = [Step(action="model_service.forget", params={"workload": wid})]
        if current is not None:
            steps.append(Step(action="workload.remove", params={"workload": wid, "purge": True}))
        return await job(tr("Stop running the model service"), f"workload/{wid}", steps,
                         s.user)  # fmt: skip
