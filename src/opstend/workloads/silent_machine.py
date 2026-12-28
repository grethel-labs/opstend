"""A move into a virtual machine that the leading node does not reach is not waited for as
long as its slowest command may take: the server that made the machine can switch it off,
and after that nothing runs there.

Only the machine this very move made is switched off, and only for an application without
data. With data, the machine may hold the newer of the two copies: a person is asked.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend.i18n import tr
from opstend.logtext import one_line
from opstend.workloads import comeback, guests, made_machine
from opstend.workloads.backends import VM_RUNTIMES, proxmox_vm, runtime_of
from opstend.workloads.models import Workload
from opstend.workloads.plan import volume_owners

if TYPE_CHECKING:
    from opstend.core.jobs import Job
    from opstend.runtime import Runtime

log = logging.getLogger(__name__)

WAIT_S = 300  # how long the machine may stay silent


def _move(rt: Runtime, job_id: str) -> comeback.Mark | None:
    """The move into a Proxmox machine that this job was making."""
    for found in rt.store.list(comeback.RUNTIME):
        mark = comeback.Mark.model_validate(found)
        if mark.job != job_id or mark.back or not mark.after.get("guest"):
            continue
        before, after = Workload.model_validate(mark.before), Workload.model_validate(mark.after)
        if runtime_of(after) == "proxmox-vm" and runtime_of(before) not in VM_RUNTIMES:
            return mark
    return None


async def tend(rt: Runtime, job: Job) -> str | None:
    """For a job of an earlier run that may be held. Returns what to say while the machine
    is waited for; None where nothing is (any more)."""
    mark = _move(rt, job.id)
    if mark is None:
        return None
    node = str(mark.after["guest"].get("node") or "")
    if not node or await rt.engine.answers(job.id, node):
        rt.silent_since.pop(job.id, None)
        return None
    now = datetime.now(UTC)
    due = rt.silent_since.setdefault(job.id, now) + timedelta(seconds=WAIT_S)
    after = Workload.model_validate(mark.after)
    data = bool(volume_owners(after))
    if now < due:
        if data:
            return tr(
                "The virtual machine of {name} does not answer the leading node. At "
                "{time} UTC OpsTend asks you where {name} is to run.",
                name=after.name, time=f"{due:%H:%M}",
            )  # fmt: skip
        return tr(
            "The virtual machine of {name} does not answer the leading node. At {time} UTC "
            "OpsTend switches it off and takes {name} back to its old place.",
            name=after.name, time=f"{due:%H:%M}",
        )  # fmt: skip
    if not data:
        off = await _switch_off(rt, job.id, mark)
        if off is None:  # it answers again
            rt.silent_since.pop(job.id, None)
            return None
        if not off:
            return tr(
                "The virtual machine of {name} does not answer the leading node, and "
                "OpsTend could not switch it off and see that it is off. It is waited for.",
                name=after.name,
            )
        await comeback.put(rt.write, mark.model_copy(update={"off": True}))
    await rt.engine.forget_machine(job.id, node)
    rt.silent_since.pop(job.id, None)
    return None


def _is_the_one(config: dict[str, Any], guest: proxmox_vm.Guest, mark: comeback.Mark) -> bool:
    """Name, tag and notes say it: the machine this move made for this application."""
    notes = str(config.get("description") or "").strip().splitlines()
    tags = str(config.get("tags") or "").split(";")
    return (
        config.get("name") == guest.name
        and made_machine.TAG in tags
        and bool(notes)
        and f"application {mark.id}" in notes[0].split("; ")
        and made_machine.mark(mark.job or "") in notes[1:]
    )


async def _switch_off(rt: Runtime, job_id: str, mark: comeback.Mark) -> bool | None:
    """Off, not to start with its server, and read back as stopped. None: it answers
    again, asked as the last thing before."""
    w = Workload.model_validate(mark.after)
    try:
        guest = proxmox_vm.Guest.from_doc(w.guest or {})
        if guests.also_on(rt, w, w.guest or {}):
            return False
        adapter = guests._any_adapter(rt, w.guest or {})
        config = await adapter.get(f"/nodes/{guest.pve_node}/qemu/{guest.vmid}/config")
        if not _is_the_one(dict(config or {}), guest, mark):
            return False
        pve = proxmox_vm.ProxmoxVmBackend(adapter, None, rt=rt)
        if await rt.engine.answers(job_id, guest.node):
            return None
        if not await pve.autostart(guest, False):
            return False
        await pve.shutdown(guest)
        return await pve.state(guest) == "stopped"
    except Exception as exc:
        log.warning("the machine of %s was not switched off: %s", one_line(w.id), one_line(exc))
        return False
