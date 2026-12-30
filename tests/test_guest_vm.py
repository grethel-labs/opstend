"""P4 of #306: applications as VMs, on Proxmox (QEMU) and on plain Linux (libvirt/KVM)."""

import asyncio
import hashlib
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from opstend import agent, directory_vm, libvirt_vm
from opstend.adapters.runner import Result
from opstend.core import inflight
from opstend.core.jobs import JobError
from opstend.directory_vm import keypair
from opstend.proxmox import directory_vm as shared
from opstend.proxmox import guest_vm as hostside
from opstend.workloads import guests
from opstend.workloads.backends import Kind, vm
from opstend.workloads.backends import libvirt_vm as lv
from opstend.workloads.backends import proxmox_vm as pv
from opstend.workloads.backends.podman import PodmanBackend
from opstend.workloads.models import Resources, Workload

HOST_PRIVATE, HOST_PUBLIC = keypair()
_, SETUP_PUBLIC = keypair()
MEMINFO = "MemTotal: 65000000 kB\nMemAvailable: 32000000 kB\n"
CREATE = {
    "action": "create", "name": "vm-adminer", "bridge": "vmbr0", "host_key": HOST_PRIVATE,
    "host_key_public": HOST_PUBLIC, "setup_key": SETUP_PUBLIC,
}  # fmt: skip


def workload(**kw: Any) -> Workload:
    return Workload(id="adminer", name="Adminer", **kw)


# --- the shared parts ------------------------------------------------------------------


def test_the_image_is_pinned_by_a_published_checksum():
    assert vm.DEBIAN_13.algo == "sha512" and len(vm.DEBIAN_13.digest) == 128
    assert "20261217-2695" in vm.DEBIAN_13.url and vm.DEBIAN_13.url.startswith("https://")
    assert vm.DEBIAN_13.verify(vm.DEBIAN_13.digest.upper())
    assert not vm.DEBIAN_13.verify("0" * 128)


def test_sizes_are_small_and_follow_the_application():
    assert vm.size_for(workload()) == vm.Size(memory_mb=1024, cores=1, disk_gb=6, data_gb=8)
    big = workload(resources=Resources(cpus=2.5, memory_mb=4096, storage_gb=50))
    assert vm.size_for(big) == vm.Size(memory_mb=4608, cores=3, disk_gb=6, data_gb=50)


def test_guest_names_are_host_names():
    assert vm.guest_name(workload()) == "vm-adminer"
    assert vm.guest_name(Workload(id="a" * 41, name="x")) == "vm-" + "a" * 29
    assert len(vm.guest_name(Workload(id="a" * 41, name="x"))) <= 32


def test_first_boot_configuration():
    text = vm.user_data(
        "vm-adminer", HOST_PRIVATE, HOST_PUBLIC, SETUP_PUBLIC, vm.PROXMOX_DATA_DEVICE
    )
    data = json.loads(text.split("\n", 1)[1])
    assert data["ssh_keys"]["ed25519_public"] == HOST_PUBLIC and data["ssh_genkeytypes"] == []
    assert data["users"][0]["ssh_authorized_keys"] == [SETUP_PUBLIC]
    assert data["ssh_pwauth"] is False and data["disable_root"] is True
    assert "qemu-guest-agent" in data["packages"] and "podman" in data["packages"]
    assert data["fs_setup"][0]["device"] == vm.PROXMOX_DATA_DEVICE
    assert data["fs_setup"][0]["overwrite"] is False
    assert data["mounts"][0][:2] == [f"LABEL={vm.DATA_LABEL}", vm.DATA_MOUNT]
    assert ["touch", "/etc/cloud/cloud-init.disabled"] in data["runcmd"]
    assert ["systemctl", "enable", "podman-restart.service"] in data["runcmd"]


def test_the_guest_joins_without_a_vote_and_managed():
    from opstend.cluster.placement import may_vote
    from opstend.core.models import Node, Trust, trust_of

    labels = dict(label.split("=") for label in vm.NODE_LABELS)
    assert trust_of(labels) == Trust.MANAGED and labels["voter"] == "no"
    node = Node(id="n", name="vm-adminer", address="10.0.0.9", labels=labels)
    assert not may_vote(node)


def test_a_vm_backend_is_the_podman_backend_of_the_guest():
    backend = pv.ProxmoxVmBackend(None, None)  # type: ignore[arg-type]
    assert isinstance(backend, PodmanBackend) and backend.kind == Kind.VM
    assert backend.name == "proxmox-vm"
    assert backend.units(workload(services=[])) == PodmanBackend().units(workload(services=[]))


def test_the_commands_are_known_to_the_agent():
    assert "guest-vm" in agent.OPSTEND_COMMANDS and "libvirt-vm" in agent.OPSTEND_COMMANDS


# --- the root command on a Proxmox VE server -------------------------------------------


class Pve:
    def __init__(self, folder: Path, used=(100,), ours=(), image=b"image") -> None:
        self.folder, self.calls, self.used, self.ours = folder, [], list(used), set(ours)
        self.image = image
        self.content = "iso,backup"
        self.disks = "lvmthin"  # the type of the storage the disks go to

    def __call__(self, argv: list[str]) -> str:
        self.calls.append(argv)
        if argv == ["hostname"]:
            return "pve1\n"
        if argv[:3] == ["pvesh", "get", "/nodes/pve1/storage"]:
            return json.dumps([
                {"storage": "local", "type": "dir", "active": 1, "content": self.content,
                 "avail": 100 << 30},
                {"storage": "local-lvm", "type": self.disks, "active": 1,
                 "content": "images,rootdir", "avail": 500 << 30},
            ])  # fmt: skip
        if argv[:3] == ["pvesh", "get", "/storage/local"]:
            return json.dumps({"content": self.content, "path": str(self.folder)})
        if argv[:2] == ["pvesm", "set"]:
            self.content = argv[argv.index("--content") + 1]
            return ""
        if argv[:3] == ["pvesh", "get", "/cluster/resources"]:
            return json.dumps([
                {"vmid": v, "tags": "opstend-vm" if v in self.ours else ""} for v in self.used
            ])  # fmt: skip
        if argv[:3] == ["pvesh", "get", "/cluster/nextid"]:
            return "9700\n"
        if argv[0] == "curl":
            Path(argv[argv.index("-o") + 1]).write_bytes(self.image)
            return ""
        if argv[:2] == ["qm", "create"]:
            self.used.append(int(argv[2]))
            self.ours.add(int(argv[2]))
            return ""
        if argv[:2] == ["qm", "destroy"]:
            self.used.remove(int(argv[2]))
            self.ours.discard(int(argv[2]))
            return ""
        if argv[:3] == ["pvesh", "get", "/nodes/pve1/qemu/9700/config"]:
            return json.dumps({"net0": "virtio=BC:24:11:AA:BB:CC,bridge=vmbr0",
                               "cicustom": "user=local:snippets/opstend-vm-9700.yaml"})  # fmt: skip
        return ""


@pytest.fixture
def image(monkeypatch):
    monkeypatch.setattr(
        vm, "DEBIAN_13", vm.Image("https://example.invalid/i.qcow2",
                                  hashlib.sha512(b"image").hexdigest(), "sha512", "i.qcow2")
    )  # fmt: skip


def req(**kw: Any) -> hostside.Request:
    return hostside.Request.model_validate({**CREATE, **kw})


def test_the_server_refuses_what_it_should_not_build():
    for bad in ({"bridge": "vmbr0; rm"}, {"name": "Bad Name"}, {"setup_key": "ssh-rsa AAAA"},
                {"address": "8.8.8.20/24", "gateway": "8.8.8.1"},
                {"address": "10.0.0.20/24"},  # no gateway
                {"address": "10.0.0.20/24", "gateway": "10.9.0.1"},
                {"id_from": 50, "id_to": 60}, {"id_from": 200, "id_to": 100},
                {"memory_mb": 100}):  # fmt: skip
        with pytest.raises(ValueError):
            req(**bad).checked()
    with pytest.raises(ValueError):
        hostside.Request(action="remove").checked()  # which VM?


@pytest.mark.parametrize(
    ("kind", "as_file"),
    [("dir", True), ("nfs", True), ("cifs", True),
     ("lvmthin", False), ("zfspool", False), ("rbd", False), ("btrfs", False), ("lvm", False)],
)  # fmt: skip
def test_every_disk_can_take_a_snapshot_where_disks_are_files(tmp_path, image, kind, as_file):
    pve = Pve(tmp_path)
    pve.disks = kind
    hostside.handle(req(), pve, lambda: MEMINFO)
    made = next(c for c in pve.calls if c[:2] == ["qm", "create"])
    for disk in ("--efidisk0", "--scsi0", "--scsi1"):
        assert made[made.index(disk) + 1].endswith(",format=qcow2") is as_file, disk


def test_create_checks_the_image_and_makes_two_disks(tmp_path, image):
    pve = Pve(tmp_path)
    out = hostside.handle(req(), pve, lambda: MEMINFO)
    assert out == {"vmid": 9700, "mac": "bc:24:11:aa:bb:cc", "storage": "local-lvm"}
    assert (tmp_path / "import" / "i.qcow2").read_bytes() == b"image"
    flat = " ".join(next(c for c in pve.calls if c[:2] == ["qm", "create"]))
    assert "import-from=local:import/i.qcow2" in flat and "--scsi1 local-lvm:8" in flat
    assert "--agent 1" in flat and "--tags opstend-vm" in flat and "ip=dhcp" in flat
    assert "--nameserver" not in flat and HOST_PRIVATE not in flat
    assert ["qm", "resize", "9700", "scsi0", "6G"] in pve.calls and [
        "qm",
        "start",
        "9700",
    ] in pve.calls
    snippet = tmp_path / "snippets" / "opstend-vm-9700.yaml"
    assert snippet.stat().st_mode & 0o777 == 0o600
    assert "qemu-guest-agent" in snippet.read_text()


def test_a_fixed_address_uses_the_name_servers_of_the_server(tmp_path, image):
    pve = Pve(tmp_path)
    hostside.handle(
        req(address="10.0.0.20/24", gateway="10.0.0.1"), pve, lambda: MEMINFO,
        lambda: "nameserver 192.168.1.1\n",
    )  # fmt: skip
    flat = " ".join(next(c for c in pve.calls if c[:2] == ["qm", "create"]))
    assert "ip=10.0.0.20/24,gw=10.0.0.1" in flat and "--nameserver 192.168.1.1" in flat


def test_the_vm_stays_in_the_ids_it_was_given(tmp_path, image):
    pve = Pve(tmp_path, used=(100, 9720))
    out = hostside.handle(req(id_from=9720, id_to=9739), pve, lambda: MEMINFO)
    assert out["vmid"] == 9721
    full = Pve(tmp_path, used=range(9720, 9740))
    with pytest.raises(RuntimeError, match="no free VM id"):
        hostside.handle(req(id_from=9720, id_to=9739), full, lambda: MEMINFO)


def test_a_wrong_image_is_never_used(tmp_path, image):
    pve = Pve(tmp_path, image=b"tampered")
    with pytest.raises(RuntimeError, match="checksum"):
        hostside.handle(req(), pve, lambda: MEMINFO)
    assert not any(c[:2] == ["qm", "create"] for c in pve.calls)
    assert list((tmp_path / "import").iterdir()) == []


def test_not_enough_memory_creates_nothing(tmp_path, image):
    pve = Pve(tmp_path)
    with pytest.raises(RuntimeError, match="free"):
        hostside.handle(req(), pve, lambda: "MemAvailable: 1000000 kB\n")
    assert pve.calls == []


def test_a_failed_start_takes_the_vm_and_its_snippet_away(tmp_path, image):
    pve = Pve(tmp_path)

    def run(argv):
        if argv[:2] == ["qm", "start"]:
            raise RuntimeError("start failed")
        return pve(argv)

    with pytest.raises(RuntimeError):
        hostside.handle(req(), run, lambda: MEMINFO)
    assert 9700 not in pve.used
    assert not (tmp_path / "snippets" / "opstend-vm-9700.yaml").exists()


def test_finish_and_remove_touch_only_vms_made_for_services(tmp_path):
    pve = Pve(tmp_path, used=(9700, 9701), ours=(9700,))
    snippet = tmp_path / "snippets" / "opstend-vm-9700.yaml"
    snippet.parent.mkdir()
    snippet.write_text("secret")
    hostside.handle(hostside.Request(action="finish", vmid=9700), pve)
    assert ["qm", "set", "9700", "--delete", "cicustom"] in pve.calls and not snippet.exists()
    with pytest.raises(RuntimeError):
        hostside.handle(hostside.Request(action="finish", vmid=9701), pve)
    hostside.handle(hostside.Request(action="remove", vmid=9701), pve)
    assert 9701 in pve.used  # not OpsTend's: left alone
    hostside.handle(hostside.Request(action="remove", vmid=9700), pve)
    assert 9700 not in pve.used


def test_the_command_never_echoes_its_input(monkeypatch, capsys):
    import sys
    from io import StringIO

    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({**CREATE, "bridge": "bad bridge"})))
    assert hostside.cli(is_pve=lambda: True) == 2
    err = capsys.readouterr().err
    assert "bridge" in err and "PRIVATE" not in err


# --- the backend on Proxmox ------------------------------------------------------------


class Api:
    def __init__(self, agent_after: int = 0) -> None:
        self.calls: list[tuple] = []
        self.status = "running"
        self.polls = 0
        self.agent_after = agent_after
        self.backups: list[dict] = []

    async def get(self, path: str, **params: Any) -> Any:
        self.calls.append(("GET", path, params))
        if path.endswith("/agent/network-get-interfaces"):
            self.polls += 1
            if self.polls <= self.agent_after:
                raise RuntimeError("QEMU guest agent is not running")
            return {"result": [
                {"name": "lo", "hardware-address": "00:00:00:00:00:00",
                 "ip-addresses": [{"ip-address-type": "ipv4", "ip-address": "127.0.0.1", "prefix": 8}]},
                {"name": "ens18", "hardware-address": "BC:24:11:AA:BB:CC",
                 "ip-addresses": [{"ip-address-type": "ipv6", "ip-address": "fe80::1", "prefix": 64},
                                  {"ip-address-type": "ipv4", "ip-address": "192.0.2.77", "prefix": 24}]},
            ]}  # fmt: skip
        if path.endswith("/status/current"):
            return {"status": self.status}
        if path.endswith("/content"):
            return self.backups
        return {}

    async def post(self, path: str, **data: Any) -> Any:
        self.calls.append(("POST", path, data))
        if path.endswith("/status/start"):
            self.status = "running"
        if path.endswith("/status/shutdown"):
            self.status = "stopped"
        if path.endswith("/vzdump"):
            self.backups = [{"volid": "backup:vzdump-qemu-9700-x.vma.zst", "ctime": 4_000_000_000}]
        return "UPID:1"

    async def delete(self, path: str) -> Any:
        self.calls.append(("DELETE", path, {}))

    async def wait_task(self, node: str, upid: str) -> None:
        self.calls.append(("WAIT", node, upid))


class Fleet:
    def __init__(self, fail_at: str = "") -> None:
        self.calls: list[tuple] = []
        self.fail_at = fail_at

    async def on_server(self, server, request, timeout):
        self.calls.append(("server", server, request["action"], request))
        if self.fail_at == request["action"]:
            raise RuntimeError("boom")
        if request["action"] == "create":
            return {"vmid": 9700, "mac": "bc:24:11:aa:bb:cc", "storage": "local-lvm",
                    "name": request["name"], "domain": "opstend-" + request["name"]}  # fmt: skip
        if request["action"] == "address":
            return {"address": "192.0.2.88"}
        if request["action"] in ("backup",):
            return {"backup": "vm-adminer-20261219T120000"}
        return {}

    async def first_boot(self, address, host_key, private):
        self.calls.append(("first_boot", address))
        if self.fail_at == "first_boot":
            raise RuntimeError("no ssh")

    async def join(self, name, address, host_key, private):
        self.calls.append(("join", name, address))
        if self.fail_at == "join":
            raise RuntimeError("join failed")
        return {"node_id": "node-vm", "host_id": "host-vm"}

    async def drop_setup_login(self, address, host_key, private):
        self.calls.append(("drop", address))

    async def remove_node(self, node_id):
        self.calls.append(("remove_node", node_id))


async def no_sleep(_s: float) -> None:
    return None


def backend(api=None, fleet=None) -> pv.ProxmoxVmBackend:
    return pv.ProxmoxVmBackend(api or Api(), fleet or Fleet(), sleep=no_sleep)


def provision(b: pv.ProxmoxVmBackend, **kw: Any):
    return asyncio.run(b.provision(workload(), server="n1", pve_node="pve1", bridge="vmbr0", **kw))


def test_a_guest_is_made_found_and_joined_in_order():
    api, fleet = Api(agent_after=2), Fleet()
    guest = provision(backend(api, fleet), size=vm.Size(1024, 1, 5, 2), id_range=(9720, 9739))
    assert guest.vmid == 9700 and guest.address == "192.0.2.77" and api.polls == 3
    assert (guest.node, guest.host, guest.name) == ("node-vm", "host-vm", "vm-adminer")
    assert [c[0] if c[0] != "server" else c[2] for c in fleet.calls] == [
        "create", "first_boot", "finish", "join", "drop",
    ]  # fmt: skip
    create = fleet.calls[0][3]
    assert (create["data_gb"], create["disk_gb"], create["id_from"]) == (2, 5, 9720)
    assert HOST_PRIVATE not in json.dumps(guest.doc()) and "host_key" not in guest.doc()
    assert pv.Guest.from_doc(guest.doc()) == guest


def test_a_fixed_address_needs_no_agent():
    api = Api(agent_after=99)
    guest = provision(backend(api), address="192.0.2.50/24", gateway="192.0.2.1")
    assert guest.address == "192.0.2.50" and api.polls == 0


def test_the_address_comes_from_the_card_of_the_guest():
    interfaces = [{"hardware-address": "aa:aa:aa:aa:aa:aa",
                   "ip-addresses": [{"ip-address-type": "ipv4", "ip-address": "10.1.1.1",
                                     "prefix": 24}]}]  # fmt: skip
    assert pv.address_of(interfaces, "BB:BB:BB:BB:BB:BB") == ""
    assert pv.address_of(interfaces, "AA:AA:AA:AA:AA:AA") == "10.1.1.1"
    ll = [{"hardware-address": "aa", "ip-addresses": [
        {"ip-address-type": "ipv4", "ip-address": "169.254.3.3", "prefix": 16}]}]  # fmt: skip
    assert pv.address_of(ll, "aa") == ""


@pytest.mark.parametrize("fail_at", ["first_boot", "join", "finish"])
def test_a_failure_takes_away_the_node_and_the_vm(fail_at):
    fleet = Fleet(fail_at)
    with pytest.raises(JobError):
        provision(backend(fleet=fleet))
    steps = [c[2] if c[0] == "server" else c[0] for c in fleet.calls]
    assert steps[-1] == "remove" and fleet.calls[-1][3]["vmid"] == 9700
    if fail_at == "finish":
        assert "remove_node" not in steps  # not joined yet
    # joined: the node goes first
    if fail_at in ("join",):
        assert "remove_node" not in steps  # the join itself failed: no node to remove


def test_a_node_that_joined_leaves_before_the_vm_goes():
    class Late(Fleet):
        async def drop_setup_login(self, address, host_key, private):
            raise RuntimeError("ssh gone")

    fleet = Late()
    with pytest.raises(JobError):
        provision(backend(fleet=fleet))
    steps = [c[2] if c[0] == "server" else c[0] for c in fleet.calls]
    assert steps[-2:] == ["remove_node", "remove"]


def test_no_address_in_time_fails_and_cleans_up():
    now = [0.0]

    def clock() -> float:
        now[0] += 400
        return now[0]

    fleet = Fleet()
    b = pv.ProxmoxVmBackend(Api(agent_after=99), fleet, sleep=no_sleep, clock=clock)
    with pytest.raises(JobError, match="no address"):
        provision(b)
    assert fleet.calls[-1][2] == "remove"


def test_a_job_ended_while_the_guest_starts_takes_the_guest_away():
    """Waiting for the guest is where a person ends the job: nothing of it stays."""
    commands = inflight.Commands()

    class Ended(Fleet):
        @inflight.counted
        async def on_server(self, server, request, timeout):
            if request["action"] == "address":
                commands.stop = True
                raise asyncio.CancelledError
            return await super().on_server(server, request, timeout)

    fleet = Ended()

    async def making():
        inflight.CURRENT.set(commands)
        b = lv.LibvirtVmBackend(fleet, None, sleep=no_sleep)
        await b.provision(workload(), server="n1")

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(making())
    assert [c[2] for c in fleet.calls if c[0] == "server"] == ["create", "remove"]


def test_power_backup_restore_and_purge():
    api, fleet = Api(), Fleet()
    b = backend(api, fleet)
    guest = provision(b)
    asyncio.run(b.shutdown(guest))
    assert api.status == "stopped"
    asyncio.run(b.boot(guest))
    assert api.status == "running"
    volid = asyncio.run(b.backup(guest, "backup"))
    assert volid == "backup:vzdump-qemu-9700-x.vma.zst"
    assert ("POST", "/nodes/pve1/vzdump", {"vmid": 9700, "storage": "backup", "mode": "snapshot",
                                           "compress": "zstd"}) in api.calls  # fmt: skip
    asyncio.run(b.restore(guest, volid))
    posts = [c for c in api.calls if c[0] == "POST" and c[1] == "/nodes/pve1/qemu"]
    assert posts[0][2] == {"vmid": 9700, "archive": volid, "force": 1}
    assert api.status == "running"
    fleet.calls.clear()
    asyncio.run(b.deprovision(guest, purge=False))
    assert fleet.calls == [] and api.status == "stopped"  # kept, with its data
    asyncio.run(b.deprovision(guest, purge=True))
    assert [c[0] if c[0] != "server" else c[2] for c in fleet.calls] == ["remove_node", "remove"]


def test_why_a_vm_is_not_offered():
    assert pv.not_offered(is_proxmox=False, has_api=False, can_write=False)
    assert "API" in pv.not_offered(is_proxmox=True, has_api=False, can_write=False)
    assert "role" in pv.not_offered(is_proxmox=True, has_api=True, can_write=False)
    assert pv.not_offered(is_proxmox=True, has_api=True, can_write=True) == ""


# --- libvirt ---------------------------------------------------------------------------


def test_a_host_without_kvm_offers_containers_only():
    assert "KVM" in lv.not_offered(libvirt=True, kvm=False)
    assert "libvirt" in lv.not_offered(libvirt=False, kvm=True)
    assert lv.not_offered(libvirt=True, kvm=True) == ""
    assert "KVM" in libvirt_vm.unavailable(lambda a: "", kvm=lambda: False)


def test_unavailable_names_the_missing_tool(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda t: None if t == "qemu-img" else "/usr/bin/" + t)
    assert libvirt_vm.unavailable(lambda a: "", kvm=lambda: True) == "qemu-img is not installed"
    monkeypatch.setattr("shutil.which", lambda t: None if t in libvirt_vm.ISO_TOOLS else "/x")
    assert "cloud-init disk" in libvirt_vm.unavailable(lambda a: "", kvm=lambda: True)


class Virsh:
    def __init__(self, folder: Path, image: bytes = b"image") -> None:
        self.calls: list[list[str]] = []
        self.defined = False
        self.state = "shut off"
        self.image = image

    def __call__(self, argv: list[str]) -> str:
        self.calls.append(argv)
        if argv[:2] == ["virsh", "desc"]:
            if not self.defined:
                raise subprocess.CalledProcessError(1, argv)
            return libvirt_vm.MARK + "\n"
        if argv[:2] == ["virsh", "define"]:
            self.defined = True
        if argv[:2] == ["virsh", "undefine"]:
            self.defined = False
        if argv[0] == "curl":
            Path(argv[argv.index("-o") + 1]).write_bytes(self.image)
        if argv[0] == "qemu-img" and argv[1] == "convert":
            Path(argv[-1]).write_bytes(b"disk")
        if argv[0] == "qemu-img" and argv[1] == "create":
            Path(argv[-2]).write_bytes(b"disk")
        if argv[0] in ("genisoimage", "xorriso", "mkisofs"):
            Path(argv[argv.index("-output") + 1]).write_bytes(b"iso")
        if argv[:2] == ["virsh", "domstate"]:
            return self.state + "\n"
        if argv[:2] == ["virsh", "domifaddr"]:
            if argv[-1] == "agent":
                raise subprocess.CalledProcessError(1, argv)
            return (
                " Name  MAC address  Protocol  Address\n"
                "--------------------------------------\n"
                " vnet0 52:54:00:aa:bb:cc ipv4 192.168.122.55/24\n"
            )
        return ""


@pytest.fixture
def pool(tmp_path, monkeypatch, image):
    monkeypatch.setattr(libvirt_vm, "POOL", tmp_path)
    monkeypatch.setattr(libvirt_vm, "unavailable", lambda run, kvm=None: "")
    monkeypatch.setattr("shutil.which", lambda t: "/usr/bin/" + t)
    return tmp_path


def lreq(**kw: Any) -> libvirt_vm.Request:
    base = {k: v for k, v in CREATE.items() if k not in ("bridge",)}
    return libvirt_vm.Request.model_validate({**base, **kw})


def test_the_qemu_user_can_pass_the_folders_of_a_guest(pool, monkeypatch):
    """The agent runs with umask 0077, and QEMU runs as a user of its own (#910): it must
    get through to the disks, without seeing what else is there."""
    root = pool / "opstend"  # not there yet: made while the image is fetched
    monkeypatch.setattr(libvirt_vm, "POOL", root)
    before = os.umask(0o077)
    try:
        libvirt_vm.handle(lreq(), Virsh(root), lambda: MEMINFO)
    finally:
        os.umask(before)
    for folder in (root, root / "vm-adminer"):
        assert folder.stat().st_mode & 0o777 == 0o711, folder
    assert (root / "vm-adminer" / "seed.iso").stat().st_mode & 0o077 == 0


def test_libvirt_create_makes_disks_a_seed_and_the_domain(pool):
    virsh = Virsh(pool)
    out = libvirt_vm.handle(lreq(), virsh, lambda: MEMINFO)
    assert out["domain"] == "opstend-vm-adminer" and out["mac"].startswith("52:54:00:")
    folder = pool / "vm-adminer"
    assert (folder / "root.qcow2").exists() and (folder / "data.qcow2").exists()
    assert (folder / "seed.iso").stat().st_mode & 0o777 == 0o600
    xml = (folder / "domain.xml").read_text()
    assert "org.qemu.guest_agent.0" in xml and vm.LIBVIRT_DATA_SERIAL in xml
    assert "<description>" + libvirt_vm.MARK in xml and "network='default'" in xml
    # Without a graphics card Debian's boot loader restarts for ever before its kernel.
    assert "<video><model type='virtio'/></video>" in xml
    assert ["virsh", "start", "opstend-vm-adminer"] in virsh.calls
    assert ["qemu-img", "resize", str(folder / "root.qcow2"), "6G"] in virsh.calls
    # An image whose checksum does not match is not used.
    with pytest.raises(RuntimeError, match="exists already"):
        libvirt_vm.handle(lreq(), virsh, lambda: MEMINFO)


def test_libvirt_refuses_a_tampered_image_and_cleans_up(pool):
    virsh = Virsh(pool, image=b"tampered")
    with pytest.raises(RuntimeError, match="checksum"):
        libvirt_vm.handle(lreq(), virsh, lambda: MEMINFO)
    assert not any(c[:2] == ["virsh", "define"] for c in virsh.calls)


def test_libvirt_failed_start_leaves_nothing(pool):
    virsh = Virsh(pool)

    def run(argv):
        if argv[:2] == ["virsh", "start"]:
            raise RuntimeError("no kvm")
        return virsh(argv)

    with pytest.raises(RuntimeError):
        libvirt_vm.handle(lreq(), run, lambda: MEMINFO)
    assert not virsh.defined and not (pool / "vm-adminer").exists()


def test_libvirt_address_finish_backup_restore_remove(pool):
    virsh = Virsh(pool)
    libvirt_vm.handle(lreq(), virsh, lambda: MEMINFO)
    assert libvirt_vm.handle(lreq(action="address"), virsh)["address"] == "192.168.122.55"
    libvirt_vm.handle(lreq(action="finish"), virsh)
    assert not (pool / "vm-adminer" / "seed.iso").exists()
    virsh.state = "running"
    with pytest.raises(RuntimeError, match="stopped"):
        libvirt_vm.handle(lreq(action="backup"), virsh)
    virsh.state = "shut off"
    name = libvirt_vm.handle(lreq(action="backup"), virsh)["backup"]
    assert (pool / "vm-adminer" / "backups" / name / "data.qcow2").exists()
    libvirt_vm.handle(lreq(action="restore", backup=name), virsh)
    with pytest.raises(RuntimeError, match="no such backup"):
        libvirt_vm.handle(lreq(action="restore", backup="vm-adminer-20200101T000000"), virsh)
    libvirt_vm.handle(lreq(action="remove"), virsh)
    assert not virsh.defined and not (pool / "vm-adminer").exists()


def test_libvirt_only_touches_domains_it_made(pool):
    virsh = Virsh(pool)  # nothing defined: the domain is somebody else's or gone
    with pytest.raises(RuntimeError, match="not made by OpsTend"):
        libvirt_vm.handle(lreq(action="finish"), virsh)
    libvirt_vm.handle(lreq(action="remove"), virsh)
    assert not any(c[:2] in (["virsh", "destroy"], ["virsh", "undefine"]) for c in virsh.calls)


def test_libvirt_refuses_what_it_should_not_build():
    for bad in ({"network": "default; rm"}, {"name": "Bad"}, {"backup": "../x"},
                {"setup_key": "ssh-rsa AAAA"}):  # fmt: skip
        with pytest.raises(ValueError):
            lreq(**bad).checked()
    with pytest.raises(ValueError):
        lreq(action="restore").checked()


def test_parse_domifaddr_skips_loopback_and_link_local():
    text = " lo - ipv4 127.0.0.1/8\n x - ipv4 169.254.1.1/16\n e - ipv4 10.0.0.4/24\n"
    assert libvirt_vm.parse_domifaddr(text) == "10.0.0.4"
    assert libvirt_vm.parse_domifaddr("") == ""


class Runner:
    def __init__(self) -> None:
        self.argv: list[list[str]] = []
        self.state = "running"

    async def run(self, argv, check=True, **kw):
        from opstend.adapters.runner import Result

        self.argv.append(argv)
        if argv[:2] == ["virsh", "domstate"]:
            return Result(argv, 0, self.state + "\n", "")
        if argv[:2] == ["virsh", "shutdown"]:
            self.state = "shut off"
        if argv[:2] == ["virsh", "start"]:
            self.state = "running"
        return Result(argv, 0, "", "")


def lbackend(fleet=None, runner=None) -> lv.LibvirtVmBackend:
    runner = runner or Runner()
    return lv.LibvirtVmBackend(fleet or Fleet(), lambda server: runner, sleep=no_sleep)


def test_libvirt_backend_makes_a_guest_and_runs_it():
    fleet, runner = Fleet(), Runner()
    b = lbackend(fleet, runner)
    guest = asyncio.run(b.provision(workload(), server="n1"))
    assert guest.address == "192.0.2.88" and guest.domain == "opstend-vm-adminer"
    assert (guest.node, guest.host) == ("node-vm", "host-vm")
    assert lv.Guest.from_doc(guest.doc()) == guest
    asyncio.run(b.shutdown(guest))
    assert runner.state == "shut off"
    asyncio.run(b.boot(guest))
    assert runner.state == "running"
    name = asyncio.run(b.backup(guest))
    asyncio.run(b.restore(guest, name))
    assert [c[2] for c in fleet.calls if c[0] == "server"][-2:] == ["backup", "restore"]
    fleet.calls.clear()
    asyncio.run(b.deprovision(guest, purge=True))
    assert [c[0] if c[0] != "server" else c[2] for c in fleet.calls] == ["remove_node", "remove"]


def test_libvirt_backend_cleans_up_when_the_join_fails():
    fleet = Fleet("join")
    with pytest.raises(JobError):
        asyncio.run(lbackend(fleet).provision(workload(), server="n1"))
    assert fleet.calls[-1][2] == "remove"


def test_shared_ensure_image_keeps_the_directory_default(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "IMAGE_SHA256", hashlib.sha256(b"image").hexdigest())
    pve = Pve(tmp_path)
    shared.ensure_image(pve, tmp_path)
    assert (tmp_path / "import" / shared.IMAGE_FILE).read_bytes() == b"image"


# --- the runtime registry --------------------------------------------------------------


def test_the_vm_runtimes_are_registered_and_say_why_not():
    from opstend.workloads import backends

    assert {"proxmox-vm", "libvirt-vm"} <= set(backends.RUNTIMES)
    plain = {"id": "h1", "facts": {"podman": "5"}}
    got = backends.offered(workload(), plain, None)  # type: ignore[arg-type]
    assert got["podman"] == ""
    assert "Proxmox" in got["proxmox-vm"]
    assert "KVM" in got["libvirt-vm"]
    kvm = {"id": "h1", "facts": {"libvirt": True, "kvm": True}}
    assert backends.offered(workload(), kvm, None)["libvirt-vm"] == ""  # type: ignore[arg-type]
    nolv = {"id": "h1", "facts": {"libvirt": False, "kvm": True}}
    assert "libvirt" in backends.offered(workload(), nolv, None)["libvirt-vm"]  # type: ignore[arg-type]


def test_a_proxmox_server_needs_the_api_for_a_vm():
    class Rt:
        def __init__(self, adapter):
            self.adapter = adapter

        def proxmox_adapter_for(self, host_id):
            return self.adapter

    host = {"id": "h1", "facts": {"proxmox": "9.3"}}
    b = pv.backend({"rt": Rt(None)})
    assert "API" in b.unavailable(workload(), host, None)
    assert pv.backend({"rt": Rt(object())}).unavailable(workload(), host, None) == ""


def test_a_container_stays_the_default_choice():
    from opstend.api import containers_api

    offered = {"podman": "", "proxmox-lxc": "no", "proxmox-vm": "", "libvirt-vm": ""}
    assert containers_api.chosen_runtime(None, offered) == ""
    assert containers_api.chosen_runtime("proxmox-vm", offered) == "proxmox-vm"
    with pytest.raises(Exception, match="no"):
        containers_api.chosen_runtime("proxmox-lxc", offered)


def test_a_backend_without_the_node_still_runs_the_units_of_a_guest():
    b = lv.backend({})
    assert isinstance(b, PodmanBackend) and b.kind == Kind.VM
    with pytest.raises(JobError):
        asyncio.run(b.provision(workload(), server="n1"))


def test_a_new_guest_is_ready_once_its_machine_is_recorded_too(monkeypatch):
    """Seen live: the node had joined and its agent answered, but the record of the machine
    it runs on was not written yet, and the move failed with "add them as hosts"."""
    records: dict[str, dict[str, str]] = {}
    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)
        records["linux:vm"] = {"id": "linux:vm"}

    monkeypatch.setattr(guests.asyncio, "sleep", sleep)
    store = SimpleNamespace(get=lambda _kind, key: records.get(key))
    rt: Any = SimpleNamespace(machines={"linux:vm": object()}, store=store)
    asyncio.run(guests._machine_ready(rt, "linux:vm"))
    assert waited == [2]


@pytest.mark.parametrize(
    ("manager", "package"),
    [("apt", "genisoimage"), ("dnf", "xorriso"), ("pacman", "libisoburn"), ("", "xorriso")],
)
def test_a_missing_tool_is_named_with_the_package_of_the_host(manager, package):
    host = {
        "facts": {"libvirt": True, "kvm": True, "vm_missing": ["seed-tool"]},
        "tags": [f"pkg={manager}"] if manager else [],
    }
    said = lv.LibvirtVmBackend(None, None).unavailable(None, host, None)
    assert package in said


def test_a_host_that_did_not_say_is_offered_as_before():
    host = {"facts": {"libvirt": True, "kvm": True}, "tags": ["pkg=apt"]}
    assert lv.LibvirtVmBackend(None, None).unavailable(None, host, None) == ""


@pytest.mark.parametrize(
    ("command", "names"), [("libvirt-vm", "libvirt on"), ("guest-vm", "Proxmox VE server")]
)
async def test_a_refusal_names_what_refused(command, names):
    class Refuses:
        async def run(self, argv, **kw):
            return Result(argv, 1, "", "no tool")

    rt = SimpleNamespace(runner_for=lambda server: Refuses())
    with pytest.raises(JobError, match=names):
        await directory_vm.on_server(rt, "node-a", {"action": "create"}, 5, command)


class Network(Virsh):
    """libvirt's `default` network, with DHCP and its reservations."""

    def __init__(self, folder: Path, dhcp: bool = True) -> None:
        super().__init__(folder)
        self.dhcp, self.hosts, self.autostart = dhcp, {"52:54:00:11:22:33": "192.168.122.9"}, False

    def __call__(self, argv: list[str]) -> str:
        if argv[:2] == ["virsh", "domiflist"]:
            return " vnet0 network default virtio 52:54:00:aa:bb:cc\n"
        if argv[:2] == ["virsh", "net-autostart"]:
            self.autostart = True
        if argv[:2] == ["virsh", "net-dumpxml"]:
            entries = "".join(f"<host mac='{m}' ip='{i}'/>" for m, i in self.hosts.items())
            return (
                f"<network><ip><dhcp>{entries}</dhcp></ip></network>" if self.dhcp else "<network/>"
            )
        if argv[:2] == ["virsh", "net-update"]:
            mac = argv[5].split("mac='")[1].split("'")[0]
            if argv[3] == "delete":
                del self.hosts[mac]
            else:
                self.hosts[mac] = argv[5].split("ip='")[1].split("'")[0]
        return super().__call__(argv)


def test_libvirt_keeps_the_address_of_its_guest_and_gives_back_only_its_own(pool):
    virsh = Network(pool)
    libvirt_vm.handle(lreq(), virsh, lambda: MEMINFO)
    assert virsh.autostart
    libvirt_vm.handle(lreq(action="finish"), virsh)
    assert virsh.hosts["52:54:00:aa:bb:cc"] == "192.168.122.55"
    libvirt_vm.handle(lreq(action="remove"), virsh)
    assert virsh.hosts == {"52:54:00:11:22:33": "192.168.122.9"}


def test_libvirt_reserves_nothing_in_a_network_without_addresses_of_its_own(pool):
    virsh = Network(pool, dhcp=False)
    libvirt_vm.handle(lreq(), virsh, lambda: MEMINFO)
    libvirt_vm.handle(lreq(action="finish"), virsh)
    assert not any(c[:2] == ["virsh", "net-update"] for c in virsh.calls)


# --- a creation that was cut off (#966) -----------------------------------------------

FLEET = "AB:CD"


class Listing(Virsh):
    def __call__(self, argv: list[str]) -> str:
        if argv[:2] == ["virsh", "list"]:
            return "opstend-vm-adminer\n" if self.defined else ""
        if argv[:2] == ["virsh", "domiflist"]:
            return f" vnet0 network default virtio {self.mac}\n"
        if argv[:2] == ["virsh", "desc"] and self.defined:
            return f"{libvirt_vm.MARK}; application adminer; fleet {FLEET}\n"
        return super().__call__(argv)


def began(pool) -> tuple[Listing, str]:
    virsh = Listing(pool)
    out = libvirt_vm.handle(lreq(app="adminer", fleet=FLEET, job="j1"), virsh, lambda: MEMINFO)
    virsh.mac = out["mac"]
    return virsh, out["mac"]


def ask(virsh, action: str, **more: Any) -> dict[str, Any]:
    req = {"action": action, "name": "vm-adminer", **more}
    return libvirt_vm.handle(libvirt_vm.Request.model_validate(req), virsh)


def removal(card: str, **other: str) -> dict[str, str]:
    return {"mac": card, "app": "adminer", "fleet": FLEET, **other}


def test_a_guest_says_which_job_began_it_until_its_first_start_is_over(pool):
    virsh, mac = began(pool)
    there = ask(virsh, "look")
    assert (there["job"], there["unfinished"], there["mac"]) == ("j1", True, mac)
    assert (there["app"], there["fleet"], there["disk_gb"], there["data_gb"]) == (
        "adminer", FLEET, 6, 8,
    )  # fmt: skip
    ask(virsh, "finish")
    assert ask(virsh, "look")["unfinished"] is False


def test_a_creation_cut_off_before_the_guest_was_defined_is_seen_and_cleared(pool):
    virsh, mac = began(pool)
    virsh.defined = False
    (pool / "vm-adminer" / "domain.xml").unlink()
    (pool / "vm-adminer" / "seed.iso").unlink()
    there = ask(virsh, "look")
    assert there["exists"] and there["ours"] and there["unfinished"] and there["mac"] == mac
    ask(virsh, "remove_unfinished", **removal(mac))
    assert not (pool / "vm-adminer").exists()


def test_a_guest_only_begun_is_removed_with_its_disks(pool):
    virsh, mac = began(pool)
    ask(virsh, "remove_unfinished", **removal(mac))
    assert not virsh.defined and not (pool / "vm-adminer").exists()
    ask(virsh, "remove_unfinished", **removal(mac))  # gone already: nothing to do


@pytest.mark.parametrize(
    "other",
    [{"app": "another"}, {"fleet": "EE:FF"}, {"mac": "52:54:00:00:00:01"}],
)
def test_a_guest_that_is_not_certainly_this_one_stays(pool, other):
    virsh, mac = began(pool)
    with pytest.raises(RuntimeError, match="is not an unfinished VM"):
        ask(virsh, "remove_unfinished", **removal(mac, **other))
    assert virsh.defined and (pool / "vm-adminer" / "data.qcow2").exists()


def test_a_finished_guest_whose_definition_file_is_gone_stays(pool):
    virsh, mac = began(pool)
    ask(virsh, "finish")
    (pool / "vm-adminer" / "domain.xml").unlink()
    virsh.defined = False  # and libvirt has forgotten it: the note still says it ran
    assert ask(virsh, "look")["unfinished"] is False
    with pytest.raises(RuntimeError, match="is not an unfinished VM"):
        ask(virsh, "remove_unfinished", **removal(mac))
    assert (pool / "vm-adminer" / "data.qcow2").exists()


def test_a_finish_cut_off_before_the_start_disk_is_gone_keeps_the_guest(pool):
    virsh, mac = began(pool)

    def stops(argv):
        if argv[:2] == ["virsh", "change-media"]:
            raise KeyboardInterrupt
        return virsh(argv)

    with pytest.raises(KeyboardInterrupt):
        ask(stops, "finish")
    assert (pool / "vm-adminer" / "seed.iso").exists()
    assert ask(virsh, "look")["unfinished"] is False
    with pytest.raises(RuntimeError, match="is not an unfinished VM"):
        ask(virsh, "remove_unfinished", **removal(mac))


def test_a_guest_libvirt_knows_without_its_files_is_only_named(pool):
    virsh, mac = began(pool)
    (pool / "vm-adminer" / "seed.iso").unlink()
    (pool / "vm-adminer" / "domain.xml").unlink()
    there = ask(virsh, "look")  # no note that it finished, but nothing proves it did not
    assert there["exists"] and there["unfinished"] is False
    with pytest.raises(RuntimeError, match="is not an unfinished VM"):
        ask(virsh, "remove_unfinished", **removal(mac))


@pytest.mark.parametrize("what", ["finished", "backups", "no note", "someone else's"])
def test_a_guest_that_may_hold_data_stays(pool, what):
    virsh, mac = began(pool)
    if what == "finished":
        ask(virsh, "finish")
    elif what == "backups":
        (pool / "vm-adminer" / "backups").mkdir()
    elif what == "no note":
        (pool / "vm-adminer" / libvirt_vm.BEGUN).unlink()
    else:
        plain = virsh

        def virsh(argv):  # a domain of this name that OpsTend did not make
            return "mine\n" if argv[:2] == ["virsh", "desc"] else plain(argv)

    with pytest.raises(RuntimeError, match="is not an unfinished VM"):
        ask(virsh, "remove_unfinished", **removal(mac))
    assert (pool / "vm-adminer" / "data.qcow2").exists()
