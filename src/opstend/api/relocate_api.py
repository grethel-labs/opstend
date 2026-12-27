"""Moving applications into guests of their own, and taking existing guests in (#306 P5)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr

from opstend.api import containers_api, settings_index_api
from opstend.core.host_names import name_of
from opstend.core.jobs import Job, Step
from opstend.i18n import tr
from opstend.onboarding import guests as adoption
from opstend.onboarding import ssh as ssh_module
from opstend.onboarding.ssh import SSHError
from opstend.workloads import backends, relocate, relocate_job, relocate_offers
from opstend.workloads.plan import read_only_stopped
from opstend.workloads.models import Workload

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class MoveRequest(BaseModel):
    runtime: str = Field(max_length=32)
    hold_days: int | None = Field(default=None, ge=0, le=relocate.MAX_HOLD_DAYS)


class Settings(BaseModel):
    hold_days: int = Field(ge=0, le=relocate.MAX_HOLD_DAYS)


class Decline(BaseModel):
    declined: bool = True


class Adopt(BaseModel):
    way: str = Field(pattern="^(login|guest-agent)$")
    host_key: str = Field(min_length=20, max_length=2000)
    user: str = Field(default="root", pattern=r"^[a-z_][a-z0-9_-]{0,31}$")
    password: SecretStr | None = None
    private_key: SecretStr | None = None
    port: int = Field(default=22, ge=1, le=65535)
    name: str = Field(default="", max_length=39, pattern=r"^([A-Za-z0-9][A-Za-z0-9-]*)?$")


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    admin: Callable[..., Any],
    dump: Callable[[Any], Any],
) -> None:
    def get(workload_id: str) -> Workload:
        doc = rt.store.get("workload", workload_id)
        if doc is None:
            raise HTTPException(404, tr("Workload not found"))
        return Workload.model_validate(doc)

    async def job(action: str, params: dict[str, Any], target: str, user: str, why: str) -> Any:
        created = await rt.engine.preview(
            Job(
                title="",
                category=relocate_job.CATEGORY,
                target=target,
                steps=[Step(action=action, params=params)],
                requested_by=user,
                reason=why,
            )
        )
        created.title = created.steps[0].effect
        await rt.engine._save(created)
        return dump(created)

    def offered_for(w: Workload) -> dict[str, str]:
        return containers_api.runtimes_for(rt, w, w.host_id)

    @app.get("/api/workloads/{workload_id}/relocate", tags=["Workloads"])
    async def options(workload_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """Where an application can run (Podman on its host, a Proxmox container), with the
        reason a way is not offered, and what moving there means."""
        w = get(workload_id)
        if w.host_id:
            await containers_api.fresh(rt, w.host_id)
        offered = offered_for(w)
        record = relocate_job.record_of(rt.store, w.id)
        days = relocate_job.hold_days(rt.store)
        runtimes = []
        for name in backends.RUNTIMES:
            why = relocate_job.refusal(w, name, offered, record, rt.store)
            runtimes.append(
                {
                    "runtime": name,
                    "current": backends.runtime_of(w) == name,
                    "reason": why,
                    "preview": relocate.preview(
                        w,
                        name,
                        from_runtime=backends.runtime_of(w),
                        target_host_name=name_of(rt.store, w.host_id or ""),
                        data_bytes=None,
                        stateless=relocate.is_stateless(w),
                        hold_days=days,
                        offered={name: why},
                    )
                    if not why
                    else None,
                }
            )
        return {
            "workload": w.id,
            "runtime": backends.runtime_of(w),
            "runtimes": runtimes,
            "hold_days": days,
            "old_copy": dump(record) if record else None,
        }

    @app.post("/api/workloads/{workload_id}/relocate", tags=["Workloads"])
    async def move(workload_id: str, body: MoveRequest, s: Any = Depends(operator)) -> Any:
        """The preview of moving an application to another runtime; nothing happens before
        a person approves the job."""
        w = get(workload_id)
        if w.host_id:
            await containers_api.fresh(rt, w.host_id)
        if why := relocate_job.refusal(
            w, body.runtime, offered_for(w), relocate_job.record_of(rt.store, w.id), rt.store
        ):
            raise HTTPException(409, why)
        params: dict[str, Any] = {"workload": w.id, "runtime": body.runtime}
        if body.hold_days is not None:
            params["hold_days"] = body.hold_days
        # The preview says whether it stands meanwhile; the reason must not say otherwise.
        reason = tr(
            "The data is copied while the service is stopped: a Proxmox container cannot be "
            "read while it runs. If anything fails, it runs in its old place again."
        )
        if not read_only_stopped(backends.backend_for(w)):
            reason = tr(
                "Data is copied while the service runs; it stops only for the last changes. "
                "If anything fails, it runs in its old place again."
            )
        return await job(
            relocate_job.ACTION,
            params,
            f"workload/{w.id}",
            s.user,
            reason,
        )

    @app.post("/api/workloads/{workload_id}/relocate/back", tags=["Workloads"])
    async def back(workload_id: str, s: Any = Depends(operator)) -> Any:
        """The way back during the hold time (a preview; a person approves it)."""
        w = get(workload_id)
        record = relocate_job.record_of(rt.store, w.id)
        if record is None or record.state != relocate.State.HELD:
            raise HTTPException(409, tr("There is no old copy to go back to."))
        return await job(
            relocate_job.BACK,
            {"workload": w.id},
            f"workload/{w.id}",
            s.user,
            tr("What was written in the new place is copied back first."),
        )

    @app.post("/api/workloads/{workload_id}/relocate/clean", tags=["Workloads"])
    async def clean(workload_id: str, s: Any = Depends(operator)) -> Any:
        """Delete the old copy now, before the hold time is over (a preview)."""
        w = get(workload_id)
        record = relocate_job.record_of(rt.store, w.id)
        if record is None or record.state not in (relocate.State.HELD, relocate.State.LEFT):
            raise HTTPException(409, tr("There is no old copy to clean up."))
        reason = (
            tr("What is left of the last move is removed.")
            if record.state == relocate.State.LEFT
            else tr("The old copy and its data are deleted for good.")
        )
        if relocate.in_old_place(record, w):
            reason = tr(
                "{name} runs in its old place again, so there is no old copy. What the "
                "other way of running it ({new}) may have left behind stays.",
                name=w.name,
                new=record.to_runtime,
            )
        return await job(
            relocate_job.CLEAN,
            {"workload": w.id},
            f"workload/{w.id}",
            s.user,
            reason,
        )

    @app.put("/api/relocation/settings", tags=["Workloads"])
    async def settings(body: Settings, request: Request, s: Any = Depends(admin)) -> Any:
        """How long the old copy of a moved application is kept (0 to 365 days). Prepares a
        job (`202`)."""
        return await settings_index_api.replace(
            rt, request, s, "storage", body.model_dump(mode="json"),
            lambda: {"hold_days": relocate_job.hold_days(rt.store)},
        )  # fmt: skip

    @app.get("/api/relocation", tags=["Workloads"])
    async def overview(_: Any = Depends(viewer)) -> dict[str, Any]:
        """The setting, the old copies that are kept, and the moves OpsTend proposes."""
        workloads = [Workload.model_validate(d) for d in rt.store.list("workload")]
        hosts = {h["id"]: h for h in rt.store.list("host")}
        answers = {a["workload"]: a for a in rt.store.list(relocate_offers.KIND)}
        offered_on: dict[str, dict[str, str]] = {}
        for w in workloads:
            if w.host_id and w.host_id not in offered_on and w.host_id in hosts:
                offered_on[w.host_id] = containers_api.runtimes_for(rt, w, w.host_id)
        return {
            "hold_days": relocate_job.hold_days(rt.store),
            "kept": [
                dump(relocate.Relocation.model_validate(d))
                for d in rt.store.list(relocate.KIND)
                if d.get("state") == relocate.State.HELD
            ],
            "offers": relocate_offers.offers(workloads, hosts, answers, offered_on),
            "declined": sorted(w for w, a in answers.items() if a.get("declined")),
        }

    @app.post("/api/workloads/{workload_id}/relocate/decline", tags=["Workloads"])
    async def decline(
        workload_id: str, body: Decline, s: Any = Depends(operator)
    ) -> dict[str, Any]:
        """Decline the proposal to move an application (not made again), or take it back."""
        w = get(workload_id)
        answer = relocate_offers.Answer(
            workload=w.id, declined=body.declined, at=datetime.now(UTC).isoformat()
        )
        await rt.write(
            {
                "op": "put",
                "kind": relocate_offers.KIND,
                "id": w.id,
                "data": answer.model_dump(mode="json"),
            }
        )
        rt.audit.record(s.user, "relocation.decline", f"workload/{w.id}", detail=body.model_dump())
        return {"workload": w.id, "declined": body.declined}

    # --- guests of Proxmox that OpsTend did not make ---------------------------------

    def guest_doc(guest_id: str) -> dict[str, Any]:
        doc = rt.store.get("guest", guest_id)
        if doc is None:
            raise HTTPException(404, tr("There is no such guest."))
        return doc

    @app.get("/api/adoptable-guests", tags=["Adding hosts"])
    async def adoptable(_: Any = Depends(viewer)) -> dict[str, Any]:
        """Proxmox guests OpsTend did not make, that can be taken in as managed nodes."""
        return {
            "guests": adoption.candidates(
                rt.store.list("guest"), rt.store.list("node"), rt.store.list("host")
            )
        }

    @app.post("/api/guests/{guest_id}/host-key", tags=["Adding hosts"])
    async def host_key(guest_id: str, _: Any = Depends(admin)) -> dict[str, str]:
        """The SSH host key of the guest, to confirm before anything is sent to it."""
        address = adoption.address_of(guest_doc(guest_id))
        if not address:
            raise HTTPException(409, tr("The guest reports no address."))
        try:
            return await ssh_module.host_key(address)
        except SSHError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/guests/{guest_id}/adopt", status_code=202, tags=["Adding hosts"])
    async def adopt(guest_id: str, body: Adopt, s: Any = Depends(admin)) -> Any:
        """Take a guest in as a node without a vote, trust "managed". With the way
        "guest-agent" (VMs) OpsTend needs no login: it puts a one-off one in through the guest
        agent and removes it after the join."""
        guest = guest_doc(guest_id)
        found = {c["guest"]: c for c in adoption.candidates(
            [guest], rt.store.list("node"), rt.store.list("host"))}  # fmt: skip
        if guest_id not in found:
            raise HTTPException(409, tr("This guest cannot be taken in."))
        if not found[guest_id]["fits"]:
            raise HTTPException(409, found[guest_id]["reason"])
        if body.way not in found[guest_id]["ways"]:
            raise HTTPException(409, tr("This way in is not available for this guest."))
        request = adoption.Adoption(
            guest=guest,
            way=body.way,
            host_key=body.host_key,
            user=body.user,
            password=body.password.get_secret_value() if body.password else None,
            private_key=body.private_key.get_secret_value() if body.private_key else None,
            port=body.port,
            name=body.name,
        )

        async def work(progress: Any) -> dict[str, Any]:
            result = await adoption.adopt_on(rt, request, progress)
            rt.audit.record(s.user, "guest.adopt", guest_id, detail={"node": result.get("node_id")})
            return result

        return dump(
            rt.tasks.start("linux", tr("Take in {name}", name=guest.get("name", guest_id)), work)
        )
