"""The virtual machine an installation was making when another controller took its job over
(#966). The new leader looks on the Proxmox VE server for the VM that carries this job's
mark and says what became of it. Only what is certain is said: a server that does not
answer leaves the job failed, with a sentence.

The job counts as finished only where the application is recorded with exactly that VM,
runs, and its checks pass now."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from opstend.i18n import tr
from opstend.logtext import one_line
from opstend.workloads import guests, manager
from opstend.workloads.backends import vm
from opstend.workloads.models import Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.core.jobs import Job
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.made_machine")

TAG = "opstend-vm"  # `proxmox.guest_vm.TAG`
TRIES = 5  # a new leader may not have its connections yet
PAUSE = 20.0
_tasks: set[asyncio.Task[None]] = set()


def mark(job_id: str) -> str:
    """The line in a VM's notes that says which job made it (`proxmox.guest_vm`)."""
    return f"Job: {job_id}"


class Unreachable(Exception):
    pass


def look(rt: Runtime, job: Job) -> None:
    """Look in the background: checking an application takes longer than a takeover may."""
    task = asyncio.create_task(_look(rt, job))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _look(rt: Runtime, job: Job) -> None:
    try:
        await after_takeover(rt, job)
    except Exception:
        log.exception("looking for the machine of job %s failed", one_line(job.id))


def _installation(job: Job) -> str:
    """The application the job was installing into a new Proxmox VM, else ""."""
    for step in job.steps:
        if step.action == "workload.deploy" and not step.params.get("from_sandbox"):
            return str(step.params.get("workload") or "")
    return ""


async def after_takeover(rt: Runtime, job: Job) -> None:
    workload_id = _installation(job)
    doc = rt.store.get("workload", workload_id) if workload_id else None
    if job.ended_by or doc is None or doc.get("runtime") != "proxmox-vm":
        return
    name = vm.guest_name(Workload.model_validate(doc))
    for attempt in range(TRIES):
        try:
            await _judge(rt, job, workload_id, name)
            return
        except Unreachable as exc:
            log.info("job %s: the server did not answer: %s", one_line(job.id), one_line(exc))
            if attempt + 1 < TRIES:
                await asyncio.sleep(PAUSE)
    await rt.engine.explain(
        job.id,
        tr(
            "Another controller took this job over, and whether it had finished could not be "
            "checked: the Proxmox VE server did not answer. Look there for a virtual machine "
            "named {name} before you install again.",
            name=name,
        ),
    )


async def _marked(rt: Runtime, job: Job, doc: dict[str, Any], name: str) -> tuple[int, bool] | None:
    """The number of the VM this job made, and whether it was never finished."""
    guest = doc.get("guest") or {}
    host = guests.server_host(rt, guest) if guest else str(doc.get("host_id") or "")
    adapter = rt.proxmox_adapter_for(host)
    if adapter is None:
        raise Unreachable(f"no Proxmox API for {host}")
    try:
        for r in await adapter.get("/cluster/resources?type=vm"):
            if r.get("name") != name or TAG not in str(r.get("tags") or "").split(";"):
                continue
            where = f"/nodes/{r.get('node')}/qemu/{int(r['vmid'])}/config"
            config = await adapter.get(where) or {}
            if mark(job.id) in str(config.get("description") or "").splitlines():
                return int(r["vmid"]), bool(config.get("cicustom"))
    except Exception as exc:
        raise Unreachable(str(exc)) from exc
    return None


async def _judge(rt: Runtime, job: Job, workload_id: str, name: str) -> None:
    doc = rt.store.get("workload", workload_id)
    if doc is None:
        return
    found = await _marked(rt, job, doc, name)
    if found is None:
        return  # it got no further than asking for one, or an older server made it
    vmid, unfinished = found
    if unfinished:
        await rt.engine.explain(
            job.id,
            tr(
                "Another controller took this job over. The virtual machine {name} (number "
                "{vmid}) was begun and never finished. Discard the application to delete it, "
                "or install again.",
                name=name,
                vmid=vmid,
            ),
        )
        return
    guest = doc.get("guest") or {}
    if str(guest.get("vmid")) != str(vmid):
        await rt.engine.explain(
            job.id,
            tr(
                "Another controller took this job over. The virtual machine {name} (number "
                "{vmid}) was made, but the application is not recorded with it. It may hold "
                "data: look at it on the server before you remove it.",
                name=name,
                vmid=vmid,
            ),
        )
        return
    if doc.get("state") != WorkloadState.RUNNING:
        return  # made and recorded, not started: deploying again goes on with it
    w = Workload.model_validate(doc)
    machine = rt.machines.get(str(w.host_id or ""))
    if machine is None:
        raise Unreachable(f"no connection to {w.host_id}")
    tests = await manager.smoke_tests(w, machine.runner, vault=rt.vault)
    if tests and all(t.get("ok") for t in tests):
        if await rt.engine.finished(
            job.id,
            tr(
                "The controller that ran this job was replaced. The new one found it finished: "
                "{name} runs in the virtual machine this job made (number {vmid}), and its "
                "checks pass.",
                name=w.name,
                vmid=vmid,
            ),
        ):
            return
    await rt.engine.explain(
        job.id,
        tr(
            "Another controller took this job over. {name} runs in the virtual machine this job "
            "made (number {vmid}), but the job did not finish. Check the application.",
            name=w.name,
            vmid=vmid,
        ),
    )
