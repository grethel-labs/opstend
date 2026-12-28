"""A virtual machine its server says is switched off runs nothing: nobody waits for a
command there (#971). Anything less clear leaves the care as it was."""

from __future__ import annotations

import asyncio
import ssl
from types import SimpleNamespace

import pytest

from opstend.adapters.runner import Result
from opstend.cluster.remote import ClusterRunner
from opstend.workloads import guests, machine_off
from test_jobs_stop_commands import Machine, restarted

PVE = {"server": "node-s", "pve_node": "pve", "vmid": 101, "name": "vm-a", "node": "node-vm-a"}
VIRT = {"server": "node-s", "domain": "opstend-a", "name": "vm-a", "node": "node-vm-a"}


def _rt(guest, *, domstate="", code=0):
    async def run(argv, **_):
        assert argv == ["virsh", "domstate", "--reason", "opstend-a"]
        return Result(argv, code, domstate, "")

    docs = {"workload": [{"id": "a", "guest": guest}]}
    return SimpleNamespace(
        store=SimpleNamespace(list=lambda kind: docs.get(kind, [])),
        runner_for=lambda node: SimpleNamespace(run=run),
    )


@pytest.mark.parametrize(
    "current, off",
    [
        ({"status": "stopped", "name": "vm-a"}, True),
        ({"status": "running", "name": "vm-a"}, False),
        ({"status": "stopped", "name": "vm-a", "lock": "suspended"}, False),  # hibernated
        ({"status": "stopped", "name": "somebody-else"}, False),  # its number, given again
        ({}, False),
    ],
)
async def test_what_proxmox_says(monkeypatch, current, off):
    async def get(path):
        assert path == "/nodes/pve/qemu/101/status/current"
        return current

    monkeypatch.setattr(guests, "_any_adapter", lambda rt, guest: SimpleNamespace(get=get))
    assert await machine_off.switched_off(_rt(PVE), "node-vm-a") is off


async def test_a_server_that_cannot_be_asked_says_nothing(monkeypatch):
    async def get(path):
        raise ConnectionError("away")

    monkeypatch.setattr(guests, "_any_adapter", lambda rt, guest: SimpleNamespace(get=get))
    assert await machine_off.switched_off(_rt(PVE), "node-vm-a") is False


@pytest.mark.parametrize(
    "domstate, code, off",
    [
        ("shut off (destroyed)", 0, True),
        ("shut off (saved)", 0, False),  # goes on with its command once started
        ("paused (user)", 0, False),
        ("running (booted)", 0, False),
        ("shut off (shutdown)", 1, False),
    ],
)
async def test_what_libvirt_says(domstate, code, off):
    rt = _rt(VIRT, domstate=domstate, code=code)
    assert await machine_off.switched_off(rt, "node-vm-a") is off


async def test_a_node_that_is_no_machine_of_ours_is_never_off():
    assert await machine_off.switched_off(_rt(PVE), "node-physical") is False


@pytest.mark.parametrize("off", [True, False])
async def test_the_wait_for_a_command_ends_with_the_machine(off):
    looked = []

    async def says() -> bool:
        looked.append(1)
        return off

    async def boot() -> str | None:
        return "one" if len(looked) > 2 else None

    runner = ClusterRunner(lambda: None, ssl.create_default_context, "node-vm-a", says)
    runner.look, runner._boot = 0, boot
    if off:
        assert await runner._restarted() is True
    else:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(runner._restarted(), 0.05)


@pytest.mark.parametrize("off", [True, False])
async def test_a_machine_that_is_off_holds_no_target(off):
    class Away(Machine):
        async def commands(self, key, stop=False, seal=False):
            raise ConnectionError("no answer")

    made, job, task = await restarted(Away(), stoppable=False)
    assert await made.hold(job.id)

    async def says(node: str) -> bool:
        return off and node == "node-b"

    made.is_off = says
    assert await made.hold(job.id) is not off
    task.cancel()
