"""API of the model service OpsTend runs for Zorec (see opstend.model_service)."""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Callable
from enum import Enum
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from opstend import i18n, model_release
from opstend import model_service as ms
from opstend.core.host_names import name_of
from opstend.core.jobs import PERSON, Job, Step
from opstend.i18n import tr, trn
from opstend.workloads import manager
from opstend.workloads.models import Environment, Workload

if TYPE_CHECKING:
    from opstend.engine_control import ControlError
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.model_service")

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


def routes(app: FastAPI, rt: Runtime, admin: Callable[..., Any], operator: Callable[..., Any],
           viewer: Callable[..., Any]) -> None:  # fmt: skip
    table_routes(app, rt, admin, operator, viewer)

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
                   host=name_of(rt.store, body.host), reasons="; ".join(chosen["reasons"])),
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
                   host=name_of(rt.store, body.host), reasons="; ".join(reasons)),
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
            host = rt.store.get("host", Workload.model_validate(doc).reached_on() or "") or {}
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


# -- the live model table and replacing a model (opstend.model_table, model_replace) ----


class TableAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repository: str = Field(max_length=200, description="OWNER/NAME of a Hugging Face repository")
    file: str = Field(max_length=250, description="The GGUF file of the model in it")
    revision: str = Field(
        default="", max_length=64, description="A commit id or branch; empty: its newest commit"
    )
    draft: str = Field(
        default="",
        max_length=250,
        description="An MTP draft head of the same repository (for the profile fast), "
        "best of the same quantization",
    )
    template: str = Field(
        default="",
        max_length=40,
        description="A reviewed chat template (see the table's entries); empty: the one of "
        "`like`. The template in the file is never used",
    )
    id: str = Field(
        default="", max_length=64, description="The model id; empty: from the file name"
    )
    name: str = Field(default="", max_length=120, description="A readable name")
    like: str = Field(
        default="",
        max_length=64,
        description="A model of the table of the same architecture (a finetune of it): its "
        "options, context and memory profile are taken",
    )
    engine: str = Field(
        default="", max_length=60, description="The engine that downloads and checks it; empty: "
        "the one Zorec uses",
    )  # fmt: skip
    discovered: bool = Field(
        default=False,
        description="The files are a discovered candidate of this engine: refused unless it "
        "verified every file the entry pins, for this repository and revision",
    )


class Refresh(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str = Field(max_length=60, description="The engine's application id")


class Admit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str = Field(max_length=60, description="The engine's application id")
    repository: str = Field(max_length=200, description="A candidate's OWNER/NAME")
    revision: str = Field(max_length=64, description="Its full commit id (40 hex digits)")
    files: list[str] = Field(description="1 to 16 of its GGUF files")


class Replace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    to: str = Field(max_length=64, description="A model of the live table; the same model as now "
                    "switches only the profile")  # fmt: skip
    profile: str = Field(
        default="fast",
        pattern="^(fast|long)$",
        description="fast: the MTP draft head, 262,144 tokens; long: no draft, up to the "
        "model's most (1,048,576 for Qwen4)",
    )
    engine: str = Field(
        default="", max_length=60, description="The engine; empty: the one Zorec uses"
    )


def _engine(rt: Runtime, wanted: str) -> dict[str, Any]:
    """The engine meant: the one asked for, else the one Zorec's gateway uses, else the
    only one."""
    from opstend.workloads import engines

    every = engines.every(rt)
    if wanted:
        found = next((w for w in every if w.id == wanted), None)
    else:
        gateway = ms.gateway_app(rt) or {}
        wired = [
            x.get("provider")
            for x in gateway.get("wiring") or []
            if x.get("slot") == ms.ENGINE_SLOT
        ]
        managed = ms.load(rt)
        found = next((w for w in every if managed and w.id == managed.workload), None)
        found = found or next((w for w in every if w.id in wired), None)
        found = found or (every[0] if len(every) == 1 else None)
    if found is None:
        raise HTTPException(404, tr("There is no such engine. Name one of the Inference page."))
    return found.model_dump(mode="json")


def _named_engine(rt: Runtime, wanted: str) -> Any:
    """The engine a request names; never a default."""
    from opstend.workloads import engines

    found = next((w for w in engines.every(rt) if w.id == wanted), None)
    if found is None:
        raise HTTPException(404, tr("There is no such engine. Name one of the Inference page."))
    return found


def _refused(exc: ControlError) -> HTTPException:
    """The API's status for an engine's answer: 400 is a bad request, 409 and 404 (a
    release without the route) a state that does not allow it, anything else its failure."""
    status = {400: 422, 404: 409, 409: 409}.get(exc.status, 502)
    return HTTPException(status, str(exc))


def _approved(w: Any) -> list[str]:
    said = str((w.settings or {}).get("hub_catalog") or "")
    return [part.strip() for part in said.split(",") if part.strip()]


def _fits(rt: Runtime, engine: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """Memory each profile needs on the engine's host, as if its model were unloaded."""
    from opstend import model_replace
    from opstend import model_table as mt

    host = rt.store.get("host", engine.get("host_id") or "") or {}
    running, _ = model_replace.active(rt, engine["id"])
    now = mt.get(running, rt.store) or {}
    using = ms.sizing.need_mb(now, int(now.get("context") or 4096), "gpu") if now else 0
    hw = ms.hardware(rt, host, but=engine["id"], using_mb=using)
    budget = ms.sizing.budget_mb(hw, "gpu") or 0
    out = {}
    for name, value in mt.profiles(entry).items():
        need = ms.sizing.need_mb(entry, value["context"], "gpu", draft=value["draft"])
        out[name] = {**value, "need_mb": need, "budget_mb": budget, "fits": need <= budget}
    return out


def table_routes(app: FastAPI, rt: Runtime, admin: Callable[..., Any], operator: Callable[..., Any],
                 viewer: Callable[..., Any]) -> None:  # fmt: skip
    from opstend import engine_control, model_candidates, model_replace
    from opstend import model_table as mt
    from opstend.api.app import dump

    async def job(title: str, target: str, steps: list[Step], user: str) -> Any:
        created = await rt.engine.preview(
            Job(title=title, category="deploy", target=target, steps=steps, requested_by=user)
        )
        return dump(created)

    @app.get("/api/model-table", tags=TAG)
    async def table(_: Any = Depends(viewer)) -> dict[str, Any]:
        """The live model table: every model engines can load, suggested by a release or
        added, with size, profiles and origin; per engine which are downloaded, which is
        active with which profile, what fits, and in `discovery` the candidates it found in
        its approved repositories with the state of their verification (asked of each
        engine; an engine that does not answer is listed with `error`)."""
        from opstend.workloads import engines

        out_engines = []
        for w in engines.every(rt):
            row: dict[str, Any] = {
                "id": w.id,
                "name": ms.shown_name(w.name, w.adapter),
                "host": w.host_id,
            }
            model, profile = model_replace.active(rt, w.id)
            row["active"] = {"id": model, "profile": profile}
            try:
                listed = await engine_control.control_for(rt, w.id).models()
                said = engine_control.active_of(listed)
                if said[0]:
                    row["active"] = {"id": said[0], "profile": said[1]}
                row["models"] = {
                    m["id"]: {"downloaded": bool(m.get("downloaded")), "fits": m.get("fits"),
                              "download": m.get("download")}
                    for m in listed.get("models") or [] if m.get("id")
                }  # fmt: skip
                row["discovery"] = model_candidates.discovery(listed, _approved(w))
                running = mt.get(said[0], rt.store) if said[0] else None
                row["options_changed"] = (
                    running is not None
                    and not model_release.ahead(rt.store, (x.image or "" for x in w.services))
                    and engine_control.runs_other_entry(listed, model_replace.engine_entry(running))
                )
            except engine_control.ControlError as exc:  # said, not hidden; details in the log
                log.warning("engine %s: %s", w.id, exc)
                row["error"] = (
                    tr("its control API did not answer")
                    if exc.status == 0
                    else tr("its control API answered {status}", status=exc.status)
                )
            except Exception:
                log.warning("engine %s could not be asked", w.id, exc_info=True)
                row["error"] = tr("OpsTend could not ask it")
            out_engines.append(row)
        battery = json.loads(rt.store.meta(model_replace.BATTERY) or "null")
        if battery:
            battery["checks"] = [
                {**c, "name": str(i18n.translate(c["name"]))} for c in battery["checks"]
            ]
        return {
            "models": [
                {k: m.get(k) for k in ("id", "name", "purpose", "repository", "revision", "file",
                                        "quantization", "template", "license", "context",
                                        "context_max", "origin", "profiles", "checks")}
                | {"size": ms.sizing.files_bytes(m), "draft": bool(m.get("draft"))}
                for m in mt.entries(rt.store)
            ],
            "engines": out_engines,
            "battery": battery,
        }  # fmt: skip

    @app.get("/api/model-table/inspect", tags=TAG)
    async def inspect(
        repository: str = Query(max_length=200),
        revision: str = Query(default="", max_length=64),
        engine: str = Query(default="", max_length=60),
        like: str = Query(default="", max_length=64),
        _: Any = Depends(operator),
    ) -> dict[str, Any]:
        """What a Hugging Face repository holds: the commit, the license, each GGUF file
        with size, SHA-256 and quantization, which are MTP draft heads, and for each model
        file the memory every profile would need on the engine's host (with the draft head
        of the same quantization for fast). Reads metadata only; downloads nothing."""
        try:
            found = await mt.inspect(repository, revision)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            target = _engine(rt, engine)
        except HTTPException:
            return found
        base = mt.get(like, rt.store) if like else None
        heads = {f["quantization"]: f["file"] for f in found["files"] if f["kind"] == "draft"}
        for f in found["files"]:
            if f["kind"] != "model" or not f["sha256"]:
                continue
            head = heads.get(f["quantization"], "")
            try:
                sized = mt.entry_from(found, f["file"], head, template=(base or {}).get("template") or "qwen4",
                                      like=base)  # fmt: skip
            except ValueError:
                continue
            f["draft"] = head
            f["profiles"] = _fits(rt, target, sized)
        return found

    async def admitted(engine_id: str, revision: str, entry: dict[str, Any]) -> dict[str, Any]:
        """The proof that the engine verified what `entry` pins, or a refusal."""
        if not mt.REVISION.fullmatch(revision):
            raise HTTPException(
                422, tr("A discovered model is added by its full commit id (40 hex digits).")
            )
        try:
            listed = await engine_control.control_for(rt, engine_id).models()
        except engine_control.ControlError as exc:
            raise _refused(exc) from exc
        found = model_candidates.admission(engine_id, listed, entry)
        if found is None:
            raise HTTPException(
                409,
                tr("The engine has not verified these files. Verify them again, then add them."),
            )
        return found

    @app.post("/api/model-table/refresh", status_code=202, tags=TAG)
    async def refresh(body: Refresh, _: Any = Depends(admin)) -> dict[str, Any]:
        """Have an engine read its approved repositories again. Downloads no files."""
        engine = _named_engine(rt, body.engine)
        try:
            await engine_control.control_for(rt, engine.id).refresh_discovery()
        except engine_control.ControlError as exc:
            raise _refused(exc) from exc
        return {"engine": engine.id, "state": "refreshing"}

    @app.post("/api/model-table/admit", status_code=202, tags=TAG)
    async def admit(body: Admit, s: Any = Depends(admin)) -> dict[str, Any]:
        """Have an engine verify files of a discovered candidate: it downloads them into
        its admission quarantine and scans them whole with YARA-X. Adds nothing."""
        engine = _named_engine(rt, body.engine)
        if not mt.REPOSITORY.fullmatch(body.repository) or ".." in body.repository:
            raise HTTPException(422, tr("The repository must be OWNER/NAME of Hugging Face."))
        if not mt.REVISION.fullmatch(body.revision):
            raise HTTPException(
                422, tr("A discovered model is added by its full commit id (40 hex digits).")
            )
        if not 1 <= len(body.files) <= 16 or not all(
            mt.FILE.fullmatch(f) and ".." not in f and f.endswith((".gguf", ".gguf_file"))
            for f in body.files
        ):
            raise HTTPException(422, tr("Name 1 to 16 GGUF files of the repository."))
        asked = {"repository": body.repository, "revision": body.revision, "files": body.files}
        try:
            control = engine_control.control_for(rt, engine.id)
            await control.admit(body.repository, body.revision, body.files)
        except engine_control.ControlError as exc:
            raise _refused(exc) from exc
        rt.audit.record(s.user, "model_table.admit", f"workload/{engine.id}", detail=asked)
        return {"engine": engine.id, "state": "checking", **asked}

    @app.post("/api/model-table", tags=TAG)
    async def add(body: TableAdd, s: Any = Depends(operator)) -> Any:
        """Add a model of Hugging Face to the live table: one job a person approves. The
        files are pinned (commit, size, SHA-256 from the Hub), the engine downloads them into
        quarantine and checks them (structure, reviewed template, size, memory) while the
        model it runs keeps answering; only then is the entry kept."""
        try:
            found = await mt.inspect(body.repository, body.revision)
            like = mt.get(body.like, rt.store) if body.like else None
            if body.like and like is None:
                raise ValueError(tr("The model table has no model {model}.", model=body.like))
            entry = mt.entry_from(
                found, body.file, body.draft, body.template, body.id, body.name, like
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if rt.store.get(mt.KIND, entry["id"]) is not None:
            raise HTTPException(409, tr("The model table has {model} already.", model=entry["id"]))
        engine = _engine(rt, body.engine)
        params = {"workload": engine["id"], "entry": entry, "by": s.user,
                  "size": ms.gigabytes(ms.model_bytes(entry))}  # fmt: skip
        if body.discovered:
            params["admission"] = await admitted(engine["id"], body.revision, entry)
        step = Step(action="model_service.add", params=params)
        return await job(tr("Add {model} to the model table", model=entry["id"]),
                         f"workload/{engine['id']}", [step], s.user)  # fmt: skip

    @app.delete("/api/model-table/{model_id}", tags=TAG)
    async def remove(model_id: str, s: Any = Depends(admin)) -> dict[str, Any]:
        """Take a model out of the live table. Refused while an engine runs it or still
        keeps its files (replace it, or delete its files through a replacement, first)."""
        if rt.store.get(mt.KIND, model_id) is None:
            raise HTTPException(
                404, tr("The model table has no model {model}.", model=model_id[:64])
            )
        listed = await table()
        for e in listed["engines"]:
            if e["active"]["id"] == model_id or (e.get("models") or {}).get(model_id, {}).get(
                "downloaded"
            ):
                raise HTTPException(
                    409, tr("{engine} still has {model}.", engine=e["name"], model=model_id)
                )
            if e.get("error"):
                raise HTTPException(
                    409, tr("{engine} did not say which models it has.", engine=e["name"])
                )
        await rt.write({"op": "delete", "kind": mt.KIND, "id": model_id})
        return {"deleted": model_id}

    @app.post("/api/model-service/replace", tags=TAG)
    async def replace(body: Replace, s: Any = Depends(operator)) -> Any:
        """Replace the model an engine runs, or switch only its profile: one job a person
        approves, without AI. Prepare (download and check; the old model keeps answering),
        switch (the old one is unloaded, then the new one loaded: a pause of one to two
        minutes), the standard battery, then Zorec uses the new model and the old files
        are deleted. If the battery fails, the old model is loaded again with its previous
        profile and the new files stay. Never two models in memory at once."""
        engine = _engine(rt, body.engine)
        entry = mt.get(body.to, rt.store)
        if entry is None:
            raise HTTPException(
                404, tr("The model table has no model {model}.", model=body.to[:64])
            )
        old, previous = model_replace.active(rt, engine["id"])
        try:
            listed = await engine_control.control_for(rt, engine["id"]).models()
            said = engine_control.active_of(listed)
            old, previous = said[0] or old, said[1] or previous
        except engine_control.ControlError as exc:
            raise HTTPException(409, str(exc)) from exc
        previous = previous or (
            "long" if not (mt.get(old, rt.store) or {}).get("draft") else "fast"
        )
        if not old:
            raise HTTPException(
                409, tr("OpsTend does not know which model {engine} runs.", engine=engine["id"])
            )
        # The same model and profile again: only to apply the options the table has now.
        images = (str(x.get("image") or "") for x in engine.get("services") or [])
        refresh = (
            old == body.to
            and not model_release.ahead(rt.store, images)
            and engine_control.runs_other_entry(listed, model_replace.engine_entry(entry))
        )
        if old == body.to and previous == body.profile and not refresh:
            raise HTTPException(409, tr("{engine} runs {model} with the profile {profile} already.",
                                        engine=engine["id"], model=old, profile=previous))  # fmt: skip
        # The engine's own estimate decides where it gives one; OpsTend's is the fallback.
        estimate = ((engine_control.model_of(listed, body.to) or {}).get("profiles") or {}).get(
            body.profile
        )
        fits = (
            estimate
            if isinstance(estimate, dict) and "fits" in estimate
            else _fits(rt, engine, entry).get(body.profile) or {}
        )
        fits = {**fits, "need_mb": fits.get("need_mb") or fits.get("memory_mb")}
        if not fits.get("fits"):
            raise HTTPException(409, tr(
                "{model} needs {need} MB with the profile {profile}; {budget} MB are free for it.",
                model=body.to, need=fits.get("need_mb"), profile=body.profile, budget=fits.get("budget_mb")))  # fmt: skip
        common = {"workload": engine["id"], "from": old, "to": body.to, "profile": body.profile}
        steps = []
        # A profile switch downloads nothing, unless the engine no longer has every file of
        # the model (seen live: an engine that had pruned the MTP head while on long).
        missing = not (engine_control.model_of(listed, body.to) or {}).get("downloaded")
        if old != body.to or missing or refresh:
            prepare = {**common, "size": ms.gigabytes(ms.model_bytes(entry))}
            if refresh:
                prepare["refresh"] = True
            steps.append(Step(action="model_service.prepare", params=prepare))
        steps += [
            Step(
                action="model_service.switch",
                params={**common, "previous_profile": previous, PERSON: True},
            ),
            Step(action="model_service.prove", params=common),
            Step(action="model_service.keep", params=common),
        ]
        if old != body.to:
            title = tr("Replace {old} by {new}", old=old, new=body.to)
        elif refresh and previous == body.profile:
            title = tr("Apply the new options of {model}", model=old)
        else:
            title = tr("Switch {model} to the profile {profile}", model=old, profile=body.profile)
        return await job(title, f"workload/{engine['id']}", steps, s.user)
