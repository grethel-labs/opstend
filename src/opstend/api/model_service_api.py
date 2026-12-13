"""API of the model service OpsTend runs for Zorec (see opstend.model_service)."""

from __future__ import annotations

import math
from collections.abc import Callable
from enum import Enum
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from opstend import model_catalog
from opstend import model_service as ms
from opstend.core.jobs import Job, Step
from opstend.i18n import tr, trn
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
        max_length=60,
        description="An adapter that provides an AI model and meets the contract (see "
        "`choices`): `inference` (on the CPU), `inference-vulkan` (on a GPU through Vulkan) "
        "or one of your own",
    )
    model: str = Field(
        default="",
        max_length=200,
        description="For an adapter with a model table or a list of models: one of them; "
        "otherwise what its setting `model` takes (empty: its default). For an AI gateway "
        "with an engine: the local model the engine loads (its setting `local_model`)",
    )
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
    url: str = Field(
        default="",
        max_length=300,
        description="Only for an adapter without the action `connection`: the address of its "
        "OpenAI-compatible API, http:// or https://, at the host's address and the API port "
        "(empty: http://<host>:<port>/v1)",
    )
    use: bool = Field(
        default=True,
        description="Zorec uses the model from then on (and AI is turned on); a model it "
        "uses now stays as the fallback. False: it is only added to Zorec's model sources",
    )


class Setup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(max_length=200, description="The host the engine runs on")
    model: str = Field(max_length=200, description="A model of the engines' model table")
    adapter: str = Field(
        default="",
        max_length=60,
        description="`inference-engine` (CPU) or `inference-engine-vulkan` (GPU); empty: the "
        "one the model is offered with first on this host (see `choices`, `engines`)",
    )
    names: str = Field(
        default="",
        max_length=600,
        description="The address or name the gateway and the engine are reached by; it goes "
        "into their certificates. Empty: the host's address",
    )
    use: bool = Field(
        default=True,
        description="Zorec uses the model from then on (AI is turned on; a model it uses now "
        "stays as the fallback). False: the gateway only offers it",
    )


class Connect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workload: str = Field(
        default="", max_length=60, description="The application; empty: the one installed"
    )
    url: str = Field(
        default="",
        max_length=300,
        description="Only for an adapter without the action `connection`: the address of its "
        "API; empty: the one used before, else http://<host>:<port>/v1",
    )
    use: bool = True


class Admit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str = Field(max_length=100, description="The AI engine that verifies the files")
    repository: str = Field(max_length=200, description="OWNER/NAME of an approved repository")
    revision: str = Field(max_length=40, description="The immutable commit of the candidate")
    files: list[str] = Field(
        min_length=1,
        max_length=16,
        description="Every file the model needs: weights, shards, tables",
    )


class Install(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str = Field(max_length=100)
    repository: str = Field(max_length=200)
    revision: str = Field(max_length=40, description="The commit that passed admission")
    file: str = Field(max_length=255, description="The main file of the model")
    template: str = Field(max_length=60, description="One of the engine's reviewed chat templates")
    id: str | None = Field(default=None, max_length=64)
    artifacts: list[dict[str, Any]] = Field(default_factory=list, max_length=16)
    embedding_table: dict[str, Any] | None = None
    context: int | None = Field(default=None, ge=1024, le=1_048_576)
    context_max: int | None = Field(default=None, ge=1024, le=4_194_304)


class Refresh(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str = Field(max_length=100)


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
        """For one host: every adapter that provides an AI model, whether it meets the
        contract for a model service OpsTend runs (`missing`: what it lacks, in plain words),
        and the models of each one that does: whether each fits (memory the model needs, or
        the adapter reserves, against the memory free there; a GPU render node for a GPU
        image), why not, how long its first start may take, and which is chosen first.
        `gpu` says what the host reports: `yes` (AMD or Intel render node), `unknown`
        (another render node: a GPU image works only if its driver does) or `no`.
        Downloads nothing.
        """
        doc = rt.store.get("host", host)
        if doc is None:
            raise HTTPException(404, tr("Host not found"))
        return {
            "host": host,
            "gpu": ms.gpu_of(doc),
            "names": doc.get("address") or "",
            **ms.choices(rt, doc),
            "engines": ms.engine_choices(rt, doc),
            "gateway": ms.gateway_overview(rt, ms.gateway_app(rt)),
        }

    @app.get("/api/model-service/catalog", tags=TAG)
    async def catalog(_: Any = Depends(admin)) -> dict[str, Any]:
        """The model catalog: the models shipped with this release (always), the candidates
        each AI engine discovered in the registries it watches, with origin, publisher,
        license, when it was last checked and how far admission is (`pending`, `checking`,
        `verified`, `blocked`; findings, scanner errors and incomplete coverage are
        separate states of each file), and the models the AI gateway lists for
        subscriptions and cloud connections (source, last refresh, access confirmed or
        not). `fallback` is true while a registry or an engine does not answer: the
        shipped models stay offered. Downloads nothing; changes nothing.
        """
        return await model_catalog.build(rt)

    @app.post("/api/model-service/catalog/refresh", tags=TAG)
    async def catalog_refresh(body: Refresh, s: Any = Depends(admin)) -> dict[str, Any]:
        """Ask an engine to read its registries now (an engine of an older release says
        `unsupported`; it reads them every quarter of an hour anyway). Hosted models are
        refreshed by the AI gateway itself, after sign-in and periodically."""
        try:
            return await model_catalog.refresh(rt, body.engine)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.post("/api/model-service/catalog/admit", status_code=202, tags=TAG)
    async def catalog_admit(body: Admit, s: Any = Depends(admin)) -> dict[str, Any]:
        """Have the engine verify the files of one immutable revision in quarantine
        (pins, GGUF layout, malware scan of the whole file). Nothing becomes installable
        before every file passed."""
        try:
            done = await model_catalog.admit(
                rt, body.engine, body.repository, body.revision, body.files
            )
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        rt.audit.record(
            s.user, "model_catalog.admit", f"workload/{body.engine}",
            detail={"repository": body.repository, "revision": body.revision, "files": body.files},
        )  # fmt: skip
        return done

    @app.post("/api/model-service/catalog/install", status_code=202, tags=TAG)
    async def catalog_install(body: Install, s: Any = Depends(admin)) -> dict[str, Any]:
        """Add a discovered model to an engine; refused unless the engine verified every
        file of it for this revision. The engine pins and checks again as it downloads
        what it does not have; it never replaces a running model."""
        try:
            done = await model_catalog.install(rt, body.engine, body.model_dump(exclude_none=True))
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(409, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(502, str(exc)) from exc
        rt.audit.record(
            s.user, "model_catalog.install", f"workload/{body.engine}",
            detail={"repository": body.repository, "revision": body.revision, "file": body.file},
        )  # fmt: skip
        return done

    @app.post("/api/model-service/setup", tags=TAG)
    async def setup(body: Setup, request: Request, s: Any = Depends(admin)) -> Any:
        """From a model to a working Zorec in one job with a preview: installs an engine
        for the model on the host (sized to it: never more than 85 % of the free memory
        where it runs, with the longest context that fits), waits for its download and its
        checks, installs the AI gateway beside it if there is none (or connects the one
        there is to the new engine), and lets Zorec use the model after one real answer.
        """
        host = rt.store.get("host", body.host)
        if host is None or not host.get("address"):
            raise HTTPException(404, tr("Host not found"))
        offered = ms.engine_choices(rt, host)
        mine = [c for c in offered if c["model"] == body.model
                and (c["adapter"] == body.adapter or not body.adapter)]  # fmt: skip
        if not mine:
            raise HTTPException(422, tr("{model} is not a model of this service.",
                                        model=body.model[:80]))  # fmt: skip
        chosen = next((c for c in mine if c["fits"]), mine[0])
        known = ms.entry(chosen["model"], chosen["adapter"]) or {}
        if not chosen["fits"]:
            raise HTTPException(
                409,
                tr("{model} does not fit on {host}: {reasons}.", model=known.get("name") or body.model,
                   host=host.get("name", body.host), reasons="; ".join(chosen["reasons"])),
            )  # fmt: skip
        found = rt.adapters().get(chosen["adapter"])
        if found is None:
            raise HTTPException(404, tr("Adapter not found"))
        try:
            names = ",".join(ms.valid_names(body.names or str(host["address"])))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        hw = ms.setup_hardware(rt, host)
        sized = ms.sizing.size(known, hw, "gpu" if chosen["gpu"] else "cpu")
        engine_id = ms.free_id(rt, found.id)
        engine = manager.InstallRequest(
            adapter=found.id,
            id=engine_id,
            name=found.name,
            host=body.host,
            environment=Environment.PRODUCTION,
            settings=ms.engine_settings(found, chosen["model"], names, sized, hw),
            resources=ms.engine_resources(found, known, sized, hw.cpus),
        )
        allowed = ms.patience(known)
        started = [Step(action="model_service.start", params={
            "workload": engine_id, "model": chosen["model"], "name": known.get("name"),
            "minutes": math.ceil(allowed / 60), "patience": allowed, "port": 9444,
            "size": ms.gigabytes(ms.model_bytes(known)),
        })]  # fmt: skip
        parts = [(engine, {"later": True}, started)]
        gateway = ms.gateway_app(rt)
        then: list[Step] = []
        if gateway is None:
            gid = ms.free_id(rt, ms.GATEWAY_REMOTE)
            remote = rt.adapters().get(ms.GATEWAY_REMOTE)
            if remote is None:
                raise HTTPException(404, tr("Adapter not found"))
            # What the engine leaves of the host's CPUs: CPU time is shared, memory not.
            free_cpu, _ = ms.room(rt, host)
            left = max(
                1.0, math.floor(free_cpu - engine.resources.cpus) if engine.resources else 1.0
            )
            gw = manager.InstallRequest(
                adapter=remote.id, id=gid, name=remote.name, host=body.host,
                environment=Environment.PRODUCTION, settings={ms.NAMES_SETTING: names},
                resources=remote.resources.model_copy(
                    update={"cpus": min(remote.resources.cpus, left)}
                ),
            )  # fmt: skip
            port = ms.contract(remote).port
            wait = [Step(action="model_service.start", params={
                "workload": gid, "model": "", "name": remote.name, "minutes": 30,
                "patience": 1800.0, "port": port,
            })]  # fmt: skip
            parts.append((gw, {"later": True}, wait))
        else:
            gid = gateway["id"]
            then.append(Step(action="workload.rewire", params={"workload": gid}))
        if body.use:
            then.append(Step(action="model_service.connect", params={
                "workload": gid, "model": f"local:{chosen['model']}", "use": True,
            }))  # fmt: skip
        return await request.app.state.install_many(
            parts, s, then, title=tr("Run {model} for Zorec", model=known.get("name") or body.model)
        )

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
        if found is None:
            raise HTTPException(404, tr("Adapter not found"))
        fit = ms.contract(found)
        if not fit.ok:
            raise HTTPException(
                409,
                tr("{adapter} cannot run as Zorec's model: {missing}", adapter=found.name,
                   missing=" ".join(fit.missing)),
            )  # fmt: skip
        host = rt.store.get("host", body.host)
        if host is None or not host.get("address"):
            raise HTTPException(404, tr("Host not found"))
        try:
            model_value, model = ms.valid_model(fit, body.model)
            names = ms.valid_names(body.names or str(host["address"])) if fit.names else []
            url = (
                ""
                if fit.connection
                else ms.valid_url(
                    body.url or ms.api_url(fit, host), fit, [str(host["address"]), *names]
                )
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        limit = int((model or {}).get("context_max") or 0)
        if body.context and limit and body.context > limit:
            raise HTTPException(
                422,
                trn(
                    "{model} takes at most {limit} token.",
                    "{model} takes at most {limit} tokens.",
                    model=(model or {})["name"],
                    limit=limit,
                    by="limit",
                ),
            )
        wid = ms.free_id(rt, found.id)
        w, reasons = ms.candidate(rt, host, fit, model_value, model, wid)
        shown = (model or {}).get("name") or model_value or found.name
        if reasons:
            raise HTTPException(
                409,
                tr("{model} does not fit on {host}: {reasons}.", model=shown,
                   host=host.get("name", body.host), reasons="; ".join(reasons)),
            )  # fmt: skip
        settings = ms.settings_for(fit, model_value, ",".join(names), body.context)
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
        start: dict[str, Any] = {
            "workload": wid,
            "model": model_value,
            "name": shown,
            "minutes": math.ceil(allowed / 60),
            "patience": allowed,
            "port": fit.port,
        }
        if model and found.id in ms.LOG_FORMAT:
            start["size"] = ms.gigabytes(int(model["size"]))
        # A gateway offers its engine's model under a name of its own: Zorec takes the
        # one it marks as its default (the model the engine loaded).
        joined: dict[str, Any] = {
            "workload": wid,
            "model": "" if fit.local else model_value,
            "use": body.use,
        }
        if url:
            joined["url"] = url
        then = [Step(action="model_service.start", params=start)]
        # A gateway without a local engine needs an engine or provider before it can answer.
        if found.id != "inference-gateway-remote":
            then.append(Step(action="model_service.connect", params=joined))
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
        if doc is None or doc.get("state") == "removed" or not ms.is_model_service(rt, doc):
            raise HTTPException(404, tr("OpsTend does not run the model service."))
        if doc.get("state") != "running":
            raise HTTPException(
                409, tr("The model service does not run. Start it on its page first.")
            )
        model = (doc.get("settings") or {}).get(ms.MODEL_SETTING) or ""
        params: dict[str, Any] = {"workload": wid, "model": model, "use": body.use}
        found = rt.adapters().get(doc.get("adapter") or "")
        fit = ms.contract(found) if found else None
        if fit is not None and fit.connection is None:
            host = rt.store.get("host", doc.get("host_id") or "") or {}
            managed = ms.load(rt)
            before = managed.address if managed and managed.workload == wid else ""
            names = str((doc.get("settings") or {}).get(ms.NAMES_SETTING) or "").split(",")
            allowed = [str(host.get("address") or ""), *(n.strip() for n in names if n.strip())]
            try:
                params["url"] = ms.valid_url(
                    body.url or before or ms.api_url(fit, host), fit, allowed
                )
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        step = Step(action="model_service.connect", params=params)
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
