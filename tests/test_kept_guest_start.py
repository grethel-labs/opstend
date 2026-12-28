"""A machine that is kept, switched off, does not start with its server again (#955); one
that is started again does."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from opstend import libvirt_vm
from opstend.adapters.runner import Result
from opstend.core.jobs import JobError
from opstend.workloads.backends import libvirt_vm as lv_backend
from opstend.workloads.backends import proxmox_vm


async def test_a_kept_proxmox_machine_loses_its_start_with_the_server():
    said: list = []
    state = {"status": "running"}

    async def get(path, **kw):
        return state

    async def post(path, **kw):
        state["status"] = "stopped" if "shutdown" in path else "running"
        return "upid"

    async def put(path, **kw):
        said.append((path, kw))

    async def wait_task(node, upid):
        return None

    api = SimpleNamespace(get=get, post=post, put=put, wait_task=wait_task)
    backend = proxmox_vm.ProxmoxVmBackend(api, None, rt=None)
    guest = proxmox_vm.Guest.from_doc(
        {
            "server": "n",
            "pve_node": "a",
            "vmid": 9,
            "name": "vm-x",
            "mac": "",
            "address": "",
            "node": "m",
            "host": "h",
            "storage": "",
        }
    )
    await backend.deprovision(guest, purge=False)
    assert said == [("/nodes/a/qemu/9/config", {"onboot": 0})]
    await backend.autostart(guest, True)
    assert said[-1][1] == {"onboot": 1}


async def test_a_kept_libvirt_machine_loses_its_start_with_the_server():
    asked: list = []
    state = ["running"]

    async def on_server(server, request, timeout):
        asked.append(request)
        return {}

    async def run(argv, **kw):
        if argv[1] == "shutdown":
            state[0] = "shut off"
        if argv[1] == "start":
            state[0] = "running"
        return Result(argv, 0, state[0], "")

    backend = lv_backend.LibvirtVmBackend(
        SimpleNamespace(on_server=on_server), lambda server: SimpleNamespace(run=run)
    )
    guest = lv_backend.Guest.from_doc(
        {
            "server": "n",
            "name": "vm-x",
            "domain": "opstend-vm-x",
            "mac": "",
            "address": "",
            "node": "m",
            "host": "h",
        }
    )
    await backend.deprovision(guest, purge=False)
    assert asked == [{"action": "autostart", "name": "vm-x", "start": False}]
    await backend.autostart(guest, True)
    assert asked[-1]["start"] is True


def test_the_server_switches_the_start_of_its_own_machine_only():
    ran: list = []

    def run(argv):
        ran.append(argv)
        return libvirt_vm.MARK if argv[:2] == ["virsh", "desc"] else ""

    req = libvirt_vm.Request(action="autostart", name="vm-x", start=False)
    libvirt_vm.autostart(req, run)
    assert ran[-1] == ["virsh", "autostart", "--disable", "opstend-vm-x"]


async def test_a_machine_that_still_starts_with_its_server_is_reported():
    async def refused(*args, **kw):
        raise RuntimeError("permission check failed")

    async def stopped(path, **kw):
        return {"status": "stopped"}

    api = SimpleNamespace(get=stopped, put=refused)
    guest = proxmox_vm.Guest.from_doc(
        {
            "server": "n",
            "pve_node": "a",
            "vmid": 9,
            "name": "vm-x",
            "mac": "",
            "address": "",
            "node": "m",
            "host": "h",
            "storage": "",
        }
    )
    backend = proxmox_vm.ProxmoxVmBackend(api, None, rt=None)
    assert await backend.deprovision(guest, purge=False) is True


async def test_the_removal_says_that_the_kept_machine_still_starts_with_its_server():
    from test_vm_deploy import live

    backend, _, _ = live(None, state="running", guest={"kind": "proxmox-vm"})

    async def guests_op(op, params):
        return {"starts": True} if op == "unmake" else {}

    backend.guests = guests_op
    out = await backend._workload("workload.remove", {"workload": "adminer"})
    assert "starts with its server" in out["note"]


GONE = "GET /x: 500 Configuration file 'nodes/a/qemu-server/9.conf' does not exist"


@pytest.mark.parametrize("state", ["running", "unknown", None], ids=["runs", "unknown", "empty"])
async def test_a_machine_to_keep_is_only_taken_for_off_when_read_as_stopped(state):
    """Whoever takes an application back to its old place relies on it (#1083)."""

    async def get(path, **kw):
        return {"status": state} if state else {}

    with pytest.raises(JobError, match="not seen to be off"):
        await _keeping(get).deprovision(_guest(), purge=False)


def _gone(elsewhere, message=GONE):
    """A server that says it has no such machine, in a cluster that lists `elsewhere`."""

    async def get(path, **kw):
        if path.startswith("/cluster/resources"):
            if isinstance(elsewhere, Exception):
                raise elsewhere
            return elsewhere
        raise RuntimeError(message)

    return _keeping(get)


async def test_a_machine_that_is_gone_is_in_nobodys_way():
    assert await _gone([{"vmid": 109, "node": "a"}]).deprovision(_guest(), purge=False) is False


@pytest.mark.parametrize(
    ("elsewhere", "message"),
    [
        ([{"vmid": 9, "node": "b"}], GONE),
        (ConnectionError("no answer"), GONE),
        ([], GONE.replace("/9.conf", "/109.conf")),
    ],
    ids=["moved to another server", "the cluster cannot be asked", "another number"],
)
async def test_one_this_server_merely_no_longer_has_is_not_gone(elsewhere, message):
    with pytest.raises((RuntimeError, ConnectionError)):
        await _gone(elsewhere, message).deprovision(_guest(), purge=False)


async def test_a_server_that_does_not_answer_says_nothing_about_the_machine():
    async def get(path, **kw):
        raise ConnectionError("no answer")

    with pytest.raises(ConnectionError):
        await _keeping(get).deprovision(_guest(), purge=False)


def _keeping(get):
    async def nothing(*args, **kw):
        return None

    api = SimpleNamespace(get=get, post=nothing, put=nothing, wait_task=nothing)
    return proxmox_vm.ProxmoxVmBackend(api, None, rt=None)


def _guest():
    return proxmox_vm.Guest.from_doc(
        {"server": "n", "pve_node": "a", "vmid": 9, "name": "vm-x", "mac": "", "address": "",
         "node": "m", "host": "h", "storage": ""}
    )  # fmt: skip
