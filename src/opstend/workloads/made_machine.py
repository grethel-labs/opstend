"""The virtual machine an installation was making when another controller took its job over
(#966). The new leader looks on the Proxmox VE server for the VM that carries this job's
mark and says what became of it. Only what is certain is said: a server that does not
answer leaves the job failed, with a sentence.

The job counts as finished only where the application is recorded with exactly that VM,
runs, and its checks pass now."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import TYPE_CHECKING, Any

from opstend.core.jobs import JobState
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
KIND = "made_look"  # store: jobs whose machine is still to be looked for
AGAIN = 30.0  # seconds before a server that did not answer is asked again
GIVE_UP = 3600.0
_running: dict[str, asyncio.Task[None]] = {}


def mark(job_id: str) -> str:
    """The line in a VM's notes that says which job made it (`proxmox.guest_vm`)."""
    return f"Job: {job_id}"


class Unreachable(Exception):
    pass


def _installation(job: Job) -> str:
    """The application the job was installing into a new Proxmox VM, else ""."""
    for step in job.steps:
        if step.action == "workload.deploy" and not step.params.get("from_sandbox"):
            return str(step.params.get("workload") or "")
    return ""


async def look(rt: Runtime, job: Job) -> None:
    """Note that the machine of this job is to be looked for. In the store, so that the
    look is not lost when leadership changes again meanwhile (`resume`)."""
    workload_id = _installation(job)
    doc = rt.store.get("workload", workload_id) if workload_id else None
    if job.ended_by or doc is None or doc.get("runtime") != "proxmox-vm":
        return
    note = {"id": job.id, "since": time.time(), "tried": 0.0, "unanswered": False}
    await rt.write({"op": "put", "kind": KIND, "id": job.id, "data": note})
    resume(rt)


def resume(rt: Runtime) -> None:
    """Look in the background: checking an application takes longer than a takeover may."""
    for note in rt.store.list(KIND):
        job_id = str(note["id"])
        if job_id in _running or time.time() - float(note.get("tried") or 0) < AGAIN:
            continue
        _running[job_id] = asyncio.create_task(_look(rt, dict(note)))


async def _look(rt: Runtime, note: dict[str, Any]) -> None:
    job_id = str(note["id"])
    try:
        job = rt.engine.get(job_id) if rt.store.get("job", job_id) else None
        workload_id = _installation(job) if job is not None else ""
        doc = rt.store.get("workload", workload_id) if workload_id else None
        # A later job of the application (installed again, discarded, changed) overtook
        # this one: nothing is said or set about it any more.
        if job is not None and job.state == JobState.FAILED and doc and not _overtaken(rt, job):
            name = vm.guest_name(Workload.model_validate(doc))
            try:
                said = await _judge(rt, job, workload_id, name)
            except Unreachable as exc:
                log.info("job %s: the server did not answer: %s", one_line(job_id), one_line(exc))
                if _expired(note):
                    await rt.engine.explain(job_id, _gave_up(name))
                else:
                    await rt.engine.explain(job_id, _no_answer(name))
                    note.update(tried=time.time(), unanswered=True)
                    await rt.write({"op": "put", "kind": KIND, "id": job_id, "data": note})
                    return
            else:
                if not said and note.get("unanswered"):
                    await rt.engine.explain(job_id, _nothing_there())
        await rt.write({"op": "delete", "kind": KIND, "id": job_id})
    except Exception:  # this node may have lost the lead: the next leader looks
        log.exception("looking for the machine of job %s failed", one_line(job_id))
        with contextlib.suppress(Exception):  # no note stays for ever
            if _expired(note):
                await rt.write({"op": "delete", "kind": KIND, "id": job_id})
            else:
                note["tried"] = time.time()
                await rt.write({"op": "put", "kind": KIND, "id": job_id, "data": note})
    finally:
        _running.pop(job_id, None)


def _expired(note: dict[str, Any]) -> bool:
    return time.time() - float(note["since"]) >= GIVE_UP


def _overtaken(rt: Runtime, job: Job) -> bool:
    return any(
        j.target == job.target and j.id != job.id and j.created_at > job.created_at
        for j in rt.engine.list()
    )


def _gave_up(name: str) -> str:
    return tr(
        "Another controller took this job over. The Proxmox VE server did not answer for an "
        "hour, so what became of the installation is unknown. Look there for a virtual "
        "machine named {name}.",
        name=name,
    )


def _no_answer(name: str) -> str:
    return tr(
        "Another controller took this job over, and whether it had finished could not be "
        "checked: the Proxmox VE server did not answer. Look there for a virtual machine "
        "named {name} before you install again.",
        name=name,
    )


def _nothing_there() -> str:
    return tr(
        "Another controller took this job over. The check found no finished installation to "
        "take over. Install again."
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


async def _judge(rt: Runtime, job: Job, workload_id: str, name: str) -> bool:
    """Say what became of the job's machine. False: there was nothing to say."""
    doc = rt.store.get("workload", workload_id) or {}
    found = await _marked(rt, job, doc, name)
    if found is None:
        return False  # it got no further than asking, or an older server made it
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
        return True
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
        return True
    if doc.get("state") != WorkloadState.RUNNING:
        return False  # made and recorded, not started: deploying again goes on with it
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
            return True
    await rt.engine.explain(
        job.id,
        tr(
            "Another controller took this job over. {name} runs in the virtual machine this job "
            "made (number {vmid}), but the job did not finish. Check the application.",
            name=w.name,
            vmid=vmid,
        ),
    )
    return True
