"""A virtual machine on libvirt is behind NAT: its first setup runs from its server, so it
works whichever node leads, and nothing is opened on the network for it (#926)."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from opstend import directory_vm, libvirt_vm
from opstend.cluster.enrollment import ClusterCA
from opstend.core.jobs import JobError
from opstend.workloads import guest_door
from opstend.workloads.backends import libvirt_vm as lv

TOKEN = "opstend1.secret-join-token"
KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nsetup\n"
HOST = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIB3qqvV5s4C0y2bq0m6J0mX0m0m0m0m0m0m0m0m0m0m0"


class Session:
    def __init__(self):
        self.ran, self.uploaded, self.closed = [], [], False

    async def run(self, command, **kw):
        self.ran.append((command, kw.get("stdin")))
        return SimpleNamespace(code=0, stdout="/tmp/opstend-install.x\n", stderr="")

    async def upload(self, data, path, mode):
        self.uploaded.append(path)

    async def close(self):
        self.closed = True


def request(action, **more):
    return libvirt_vm.Request.model_validate(
        {"action": action, "name": "vm-adminer", "address": "192.168.122.50",
         "host_key_public": HOST, "setup_private": KEY, **more}
    )  # fmt: skip


def virsh(argv, stdin=None):
    line = " ".join(argv)
    if line == "virsh net-list --name":
        return "default\n"
    if line == "virsh net-info default":
        return "Bridge: virbr0\n"
    return json.dumps([{"dev": "virbr0" if argv[4].startswith("192.168.122.") else "eth0"}])


def test_the_server_installs_opstend_in_its_machine_with_the_token_on_stdin(monkeypatch):
    session, seen = Session(), []

    async def connect(address, host_key, user, *, private_key):
        seen.append((address, host_key, user, private_key))
        return session

    monkeypatch.setattr(libvirt_vm, "_connect", connect)
    monkeypatch.setattr(libvirt_vm, "_package", lambda: ("opstend.whl", b"w", b"s"))
    libvirt_vm.handle(request("install", join=TOKEN, labels=["role=guest-vm"]), virsh)
    assert seen == [("192.168.122.50", HOST, "opstend-setup", KEY)]
    install, stdin = next((c, s) for c, s in session.ran if "install.sh" in c)
    assert stdin == TOKEN + "\n" and TOKEN not in install
    assert "--name vm-adminer" in install and "--address 192.168.122.50" in install
    assert "--label role=guest-vm" in install
    assert session.ran[-1][0].startswith("rm -rf") and session.closed


@pytest.mark.parametrize("action", ["first-boot", "install", "drop-login"])
def test_only_a_machine_of_this_server_is_reached(monkeypatch, action):
    async def connect(*a, **kw):
        raise AssertionError("connected")

    monkeypatch.setattr(libvirt_vm, "_connect", connect)
    with pytest.raises(RuntimeError, match="not a virtual machine"):
        libvirt_vm.handle(request(action, address="10.0.0.9", join=TOKEN), virsh)


def test_the_secrets_are_not_shown_by_the_request():
    req = request("install", join=TOKEN)
    assert (
        isinstance(req.join, SecretStr) and TOKEN not in repr(req) and "setup\\n" not in repr(req)
    )


class Rt:
    def __init__(self, fail=""):
        self.asked, self.writes, self.fail = [], [], fail
        self.removed, self.reached = [], False
        self.features = [guest_door.FEATURE]
        self.store = SimpleNamespace(
            get=lambda kind, key: {"id": key, "name": "server1", "features": self.features}
        )

    async def join_token(self, *, job=""):
        return TOKEN

    async def write(self, op):
        self.writes.append(op)

    def node_by_name(self, name):
        if not any(r["action"] == "install" for _, _, r in self.asked):
            return None
        # its host is only known once the fleet can reach the machine (its port is open)
        host = "linux:vm" if self.reached else None
        return {"id": "node-vm", "host_id": host, "state": "healthy"}

    async def remove_node(self, node_id):
        self.removed.append(node_id)


def server_fleet(monkeypatch, rt):
    async def on_server(rt_, server, req, timeout, command):
        rt_.asked.append((server, command, req))
        if req["action"] == rt_.fail:
            raise RuntimeError("the server restarted")
        return {}

    opened = []

    async def open_new(rt_, node, server, address):
        opened.append((node, server, address))
        rt_.reached = True

    monkeypatch.setattr(directory_vm, "on_server", on_server)
    monkeypatch.setattr(guest_door, "open_new", open_new)
    return lv.ServerFleet(rt), opened


async def made(fleet):
    await fleet.on_server("n1", {"action": "create"}, 1)
    await fleet.first_boot("192.168.122.50", HOST, KEY)
    node = await fleet.join("vm-adminer", "192.168.122.50", HOST, KEY)
    await fleet.drop_setup_login("192.168.122.50", HOST, KEY)
    return node


def test_the_first_setup_goes_through_the_server_and_the_port_opens_with_the_join(monkeypatch):
    rt = Rt()
    fleet, opened = server_fleet(monkeypatch, rt)
    node = asyncio.run(made(fleet))
    assert node["node_id"] == "node-vm" and node["host_id"] == "linux:vm"
    assert [(s, c, r["action"]) for s, c, r in rt.asked[1:]] == [
        ("n1", "libvirt-vm", "first-boot"),
        ("n1", "libvirt-vm", "install"),
        ("n1", "libvirt-vm", "drop-login"),
    ]
    assert opened == [("node-vm", "n1", "192.168.122.50")]
    assert rt.writes == []  # nothing of the token or the key is stored


def test_a_setup_that_breaks_off_leaves_no_token_that_still_works(monkeypatch):
    rt = Rt(fail="install")
    fleet, _ = server_fleet(monkeypatch, rt)
    monkeypatch.setattr(ClusterCA, "secret_hash", staticmethod(lambda token: "hash"))
    with pytest.raises(RuntimeError, match="restarted"):
        asyncio.run(made(fleet))
    assert rt.writes == [{"op": "delete", "kind": "join_token", "id": "hash"}]
    assert TOKEN not in json.dumps(rt.writes)


def test_a_server_of_an_earlier_version_is_refused_before_anything_is_made(monkeypatch):
    rt = Rt()
    rt.features = []
    fleet, _ = server_fleet(monkeypatch, rt)
    with pytest.raises(JobError, match="Update OpsTend on server1"):
        asyncio.run(fleet.on_server("n1", {"action": "create"}, 1))
    assert rt.asked == []


def test_a_machine_that_joined_and_then_failed_leaves_no_node_behind(monkeypatch):
    rt = Rt()
    fleet, _ = server_fleet(monkeypatch, rt)

    async def broken(*a):
        raise RuntimeError("the port could not be opened")

    monkeypatch.setattr(guest_door, "open_new", broken)
    monkeypatch.setattr(ClusterCA, "secret_hash", staticmethod(lambda token: "hash"))
    with pytest.raises(RuntimeError, match="could not be opened"):
        asyncio.run(made(fleet))
    assert rt.removed == ["node-vm"]


def test_a_node_that_had_the_name_before_is_not_removed(monkeypatch):
    rt = Rt(fail="install")
    rt.node_by_name = lambda name: {"id": "node-old"}
    fleet, _ = server_fleet(monkeypatch, rt)
    monkeypatch.setattr(ClusterCA, "secret_hash", staticmethod(lambda token: "hash"))
    with pytest.raises(RuntimeError, match="restarted"):
        asyncio.run(made(fleet))
    assert rt.removed == []
