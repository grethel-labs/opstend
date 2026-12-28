"""A draft that nobody wants any more: the application an installation was going to start,
when a person said no to it before anything started. The draft goes at once and its short
name is free again; the job stays in the log and says what happened.

Only a rejection is final. A job that was withdrawn (cancelled) is often asked again at
once, with the same application (it was busy for a moment), so it never clears a draft;
nor does one that failed or ran out of time: the draft stays for a look, and a person
discards it (`discard`)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from opstend.core.jobs import TERMINAL, JobState
from opstend.logtext import one_line
from opstend.workloads import guests
from opstend.workloads.backends import vm
from opstend.workloads.models import Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.core.jobs import Job
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.declined")


def never_started(doc: dict[str, Any] | None) -> bool:
    """A draft that was never deployed: nothing of it exists outside the store."""
    return doc is not None and doc.get("state") == WorkloadState.DRAFT and not doc.get("started_at")


def waiting_jobs(rt: Runtime, workload_id: str, *, besides: str = "") -> list[Job]:
    """The jobs that could still start the application."""
    return [
        j
        for j in rt.engine.list()
        if j.id != besides and j.state not in TERMINAL and j.target == f"workload/{workload_id}"
    ]


async def discard(rt: Runtime, workload_id: str) -> bool:
    """Clear away a draft that never started, with the secrets sealed for it. False when
    there is none to clear (it started, or is not a draft)."""
    doc = rt.store.get("workload", workload_id)
    if doc is None or not never_started(doc):
        return False
    await _clear(rt, workload_id, doc)
    return True


async def _clear(rt: Runtime, workload_id: str, doc: dict[str, Any]) -> None:
    for secret_id in sorted(set((doc.get("secrets") or {}).values())):
        found = rt.store.get("secret", secret_id)
        if found is not None and found.get("owner") == f"workload/{workload_id}":
            await rt.write({"op": "delete", "kind": "secret", "id": secret_id})
    await rt.write({"op": "delete", "kind": "workload", "id": workload_id})


def failed_machine(rt: Runtime, doc: dict[str, Any] | None) -> bool:
    """A first installation as a Proxmox VM that failed and left nothing in OpsTend: no
    machine, no data, no job that could still start it. `machine_gone` asks the server."""
    if doc is None or doc.get("runtime") != "proxmox-vm":
        return False
    # A failed first installation stays a draft; `never_held_data` says a job has tried.
    unfinished = (WorkloadState.DRAFT, WorkloadState.FAILED)
    if doc.get("state") not in unfinished or not doc.get("never_held_data"):
        return False
    if doc.get("guest") or doc.get("has_data") or waiting_jobs(rt, str(doc["id"])):
        return False
    return not any(n.get("name") == _guest_name(doc) for n in rt.store.list("node"))


def _guest_name(doc: dict[str, Any]) -> str:
    return vm.guest_name(Workload.model_validate(doc))


async def machine_gone(rt: Runtime, doc: dict[str, Any]) -> bool:
    """Whether the server says no machine of this application is there. A server that
    cannot be asked counts as one that may still have it."""
    adapter = rt.proxmox_adapter_for(str(doc.get("host_id") or ""))
    if adapter is None:
        return False
    try:
        found = await adapter.get("/cluster/resources?type=vm")
    except Exception as exc:
        log.info("asking for the machine of %s failed: %s", one_line(doc.get("id")), one_line(exc))
        return False
    name = _guest_name(doc)
    return isinstance(found, list) and not any(r.get("name") == name for r in found)


async def unfinished_machine(rt: Runtime, doc: dict[str, Any], host_id: str) -> int | None:
    """The number of the VM such an installation left unfinished on the server of
    `host_id`, which OpsTend may offer to remove: made by OpsTend, of this name and never
    through its first start, so it never held data. Other VMs of the name stay as they
    are. 0: none, or several, or one on another server. None: the server did not answer."""
    adapter = rt.proxmox_adapter_for(host_id)
    if adapter is None:
        return 0
    node = guests.proxmox_place(rt, host_id)["pve_node"]
    try:
        found = await adapter.get("/cluster/resources?type=vm")
        name = _guest_name(doc)
        half = []
        for r in found:
            if r.get("name") != name or "opstend-vm" not in str(r.get("tags") or "").split(";"):
                continue
            where = f"/nodes/{r.get('node')}/qemu/{int(r['vmid'])}/config"
            if (await adapter.get(where) or {}).get("cicustom"):
                half.append(r)
    except Exception as exc:
        log.info("asking for the machine of %s failed: %s", one_line(doc.get("id")), one_line(exc))
        return None
    if len(half) != 1 or half[0].get("node") != node:
        return 0
    return int(half[0]["vmid"])


async def stopped_machines(rt: Runtime, w: Workload, host_id: str) -> list[int]:
    """The stopped VMs that already carry the name a new one of `w` gets. They may hold
    data (a removal or a move kept them, or a job ended late), so they stay; who
    approves the installation is told."""
    adapter = rt.proxmox_adapter_for(host_id)
    if adapter is None:
        return []
    try:
        found = await adapter.get("/cluster/resources?type=vm")
        name = vm.guest_name(w)
        return sorted(
            int(r["vmid"])
            for r in found
            if r.get("name") == name
            and r.get("status") == "stopped"
            and "opstend-vm" in str(r.get("tags") or "").split(";")
        )
    except Exception as exc:
        log.info("asking for the machines of %s failed: %s", one_line(w.id), one_line(exc))
        return []


async def replace(rt: Runtime, doc: dict[str, Any]) -> None:
    """Make room for installing again under the name of such a failed installation."""
    await _clear(rt, str(doc["id"]), doc)


async def after_rejection(rt: Runtime, job: Job) -> None:
    """A person rejected an installation: its draft goes, unless another job still waits
    to start it."""
    if job.state != JobState.REJECTED:
        return
    for step in job.steps:
        if step.action != "workload.deploy" or not step.params.get("fresh"):
            continue
        workload_id = str(step.params.get("workload", ""))
        if workload_id and not waiting_jobs(rt, workload_id, besides=job.id):
            if await discard(rt, workload_id):
                rt.audit.record(
                    "opstend", "workload.discard", f"workload/{workload_id}", job_id=job.id,
                    detail={"why": "installation rejected"},
                )  # fmt: skip
