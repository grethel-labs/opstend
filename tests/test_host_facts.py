"""What a host offers beyond its size: CPU instruction sets, Podman's version, the GPU's
maker, free space for containers and the labels of its node."""

import pytest

from opstend import model_service
from opstend.adapters import linux
from opstend.adapters.runner import Result
from opstend.agent import check
from opstend.config import Config
from opstend.core.models import Host
from opstend.runtime import Runtime
from opstend.workloads.models import DeviceRequest
from opstend.workloads.plan import match_devices, parse_udev
from wired import followed

X86 = """processor\t: 0
vendor_id\t: AuthenticAMD
flags\t\t: fpu vme sse4_2 aes avx f16c fma avx2 avx512f avx512_vnni lm
bugs\t\t: spectre_v1

processor\t: 1
vendor_id\t: AuthenticAMD
flags\t\t: fpu vme sse4_2 aes avx f16c fma avx2 lm
"""
ARM = """processor\t: 0
BogoMIPS\t: 108.00
Features\t: fp asimd evtstrm aes pmull sha1 sha2 crc32 atomics asimddp i8mm
CPU implementer\t: 0x41
"""
UDEV = """P: /devices/pci0000:00/0000:00:08.1/0000:03:00.0
E: DEVPATH=/devices/pci0000:00/0000:00:08.1/0000:03:00.0
E: SUBSYSTEM=pci
E: PCI_ID=1002:73BF

P: /devices/pci0000:00/0000:00:08.1/0000:03:00.0/drm/renderD128
E: DEVNAME=/dev/dri/renderD128
E: DEVPATH=/devices/pci0000:00/0000:00:08.1/0000:03:00.0/drm/renderD128
E: SUBSYSTEM=drm

P: /devices/platform/soc/v3d/drm/renderD129
E: DEVNAME=/dev/dri/renderD129
E: DEVPATH=/devices/platform/soc/v3d/drm/renderD129
E: SUBSYSTEM=drm
"""
DF = """Filesystem 1K-blocks Used Available Use% Mounted on
/dev/sda1 104857600 52428800 52428800 50% /
/dev/sdb1 209715200 10485760 199229440 5% /var/lib/containers
"""


def test_instruction_sets_come_from_a_fixed_vocabulary_and_every_core_has_them():
    # The second core lacks AVX-512: a program may be put on either.
    assert linux.parse_cpuinfo(X86) == ["aes", "avx", "avx2", "f16c", "fma", "sse4_2"]
    assert linux.parse_cpuinfo(ARM) == ["aes", "dotprod", "i8mm", "neon"]


@pytest.mark.parametrize("text", ["", "processor\t: 0\nisa\t\t: rv64imafdc\n"])
def test_a_cpuinfo_without_a_list_says_nothing(text):
    assert linux.parse_cpuinfo(text) is None


@pytest.mark.parametrize(
    ("text", "version"),
    [
        ("podman version 4.9.3\n", "4.9.3"),
        ("podman version 5.4.0-rc1\n", "5.4.0"),
        ("something else", ""),
    ],
)
def test_podman_version(text, version):
    assert linux.parse_podman_version(text) == version


def test_a_gpu_knows_its_maker_from_the_pci_id():
    first, second = parse_udev(UDEV)
    assert (first.vendor, first.product) == ("1002", "73bf")
    assert (second.vendor, second.product) == (None, None)  # not a PCI device
    # The maker makes the host a GPU host, whatever udev calls the card.
    assert model_service.gpu_of({"devices": [first.model_dump()]}) == "yes"
    assert model_service.gpu_of({"devices": [second.model_dump()]}) == "unknown"
    chosen, missing = match_devices(
        [DeviceRequest(kind="gpu", selector="1002:73bf")], [first, second], "w"
    )
    assert chosen == [first] and not missing


# The device files of the two cards of `UDEV`.
NODES = "".join(f"{d.path}\n" for d in parse_udev(UDEV)) + "/dev/null\n"


# What amdgpu says about the memory of the first card, in bytes (sysfs `mem_info_*`).
GPU_MEMORY = {
    "/sys/class/drm/renderD128/device/mem_info_vram_total": str(512 * 2**20),
    "/sys/class/drm/renderD128/device/mem_info_vram_used": str(100 * 2**20),
    "/sys/class/drm/renderD128/device/mem_info_gtt_total": str(64 * 2**30),
    "/sys/class/drm/renderD128/device/mem_info_gtt_used": str(2**30),
}


class Machine:
    def __init__(self, refuse=(), podman="podman version 4.9.3\n", nodes=NODES, gpu=GPU_MEMORY):
        self.refuse, self.podman, self.nodes, self.gpu = refuse, podman, nodes, gpu

    async def run(self, argv, check=True, **kw):
        out, code = "", 0
        if argv == ["cat", "/etc/os-release"]:
            out = 'ID=debian\nPRETTY_NAME="Debian 13"\n'
        elif argv[0] == "uname":
            out = "box 6.12.48-1-amd64 x86_64"
        elif argv == ["nproc"]:
            out = "8"
        elif argv == ["cat", "/proc/meminfo"]:
            out = "MemTotal: 16384000 kB\nMemAvailable: 8192000 kB\n"
        elif argv == ["cat", "/proc/loadavg"]:
            out = "0.1 0.1 0.1 1/1 1"
        elif argv == ["cat", "/proc/cpuinfo"]:
            out = X86
        elif argv == ["podman", "--version"]:
            out, code = self.podman, 0 if self.podman else 127
        elif argv == ["df"]:
            out = DF
        elif argv == ["udevadm", "info", "--export-db"]:
            out = UDEV
        elif argv == linux.DEVICE_NODES:
            out = self.nodes
        elif argv[0] == "cat" and argv[1] in self.gpu:
            out = self.gpu[argv[1]] + "\n"
        elif argv[:2] == ["podman", "ps"]:
            out = "[]"
        else:
            code = 1
        if argv == self.refuse:
            raise PermissionError("cat may only read system facts")
        return Result(argv, code, out, "")


async def host_of(machine: Machine) -> Host:
    found = await linux.Linux("linux:box", "10.0.0.5", machine).inventory()  # type: ignore[arg-type]
    return found.hosts[0]


async def test_the_inventory_says_what_the_host_offers():
    host = await host_of(Machine())
    assert host.facts is not None
    assert "avx2" in (host.facts.cpu_features or [])
    assert host.facts.podman == "4.9.3"
    # The file system Podman keeps its data on, not the root.
    assert host.facts.storage_free_gb == 190
    assert host.facts.labels is None  # labels are the node's, not the machine's
    # The record travels to the other nodes as plain data.
    doc = host.model_dump(mode="json")
    there = followed({"op": "replace", "kind": "host", "docs": {host.id: doc}})
    assert Host.model_validate(there["docs"][host.id]).facts == host.facts


async def test_what_cannot_be_read_stays_unknown_and_the_rest_is_reported():
    # An agent of an earlier version refuses the new file.
    host = await host_of(Machine(refuse=["cat", "/proc/cpuinfo"], podman=""))
    assert host.facts is not None
    assert host.facts.cpu_features is None
    assert host.facts.podman == ""  # read: there is none
    assert host.capacity.cpu_cores == 8


async def test_a_device_without_its_file_is_not_offered():
    """In an LXC container udev lists the devices of the machine underneath; only those
    whose files the container was given are its own."""
    host = await host_of(Machine(nodes="/dev/null\n/dev/zero\n"))
    assert host.devices == []
    host = await host_of(Machine(nodes="/dev/null\n/dev/dri/renderD129\n"))
    assert [d.path for d in host.devices] == ["/dev/dri/renderD129"]
    # An agent of an earlier version does not list them: what udev says is kept.
    host = await host_of(Machine(refuse=linux.DEVICE_NODES))
    assert len(host.devices) == 2


async def test_the_memory_of_a_gpu_is_read_where_the_driver_says_it():
    host = await host_of(Machine())
    amd, other = host.devices
    assert (amd.vram_total_mb, amd.vram_used_mb) == (512, 100)
    assert (amd.gtt_total_mb, amd.gtt_used_mb) == (64 * 1024, 1024)
    # A GPU whose driver does not say (here: not a PCI card) stays unknown, never 0.
    assert other.vram_total_mb is None and other.gtt_total_mb is None
    # An agent of an earlier version refuses the files: unknown as well.
    host = await host_of(Machine(refuse=["cat", next(iter(GPU_MEMORY))]))
    assert host.devices[0].vram_total_mb is None and host.devices[0].gtt_total_mb == 64 * 1024


def test_the_agent_reads_only_the_memory_files_of_a_gpu():
    for path in GPU_MEMORY:
        check(["cat", path])
    for path in (
        "/sys/class/drm/renderD128/device/../../../../etc/shadow",
        "/sys/class/drm/renderD128/device/mem_info_vram_total/../../uevent",
        "/sys/class/drm/card0/device/mem_info_vram_total",
        "/sys/class/drm/renderD128/device/power_dpm_force_performance_level",
        "/sys/class/drm/renderD128x/device/mem_info_gtt_used",
    ):
        with pytest.raises(PermissionError):
            check(["cat", path])


def test_the_agent_lists_device_files_only_in_the_one_form():
    check(linux.DEVICE_NODES)
    for argv in (
        ["find", "/", "-maxdepth", "4", "-type", "c"],
        [*linux.DEVICE_NODES, "-delete"],
        [*linux.DEVICE_NODES, "-exec", "id", ";"],
        ["find", "/dev"],
        ["find", "/etc/shadow"],
    ):
        with pytest.raises(PermissionError):
            check(argv)


def test_a_newer_node_may_know_more_facts():
    doc = {
        "id": "linux:a",
        "name": "a",
        "platform": "linux",
        "address": "10.0.0.1",
        "facts": {"cpu_features": ["avx2"], "gpu_memory_mb": 8192},
    }
    host = Host.model_validate(doc)
    assert host.facts is not None and host.facts.cpu_features == ["avx2"]


def test_the_agent_reads_cpuinfo_and_nothing_near_it():
    check(["cat", "/proc/cpuinfo"])
    for path in (
        "/proc/kcore",
        "/proc/self/environ",
        "/proc/1/environ",
        "/proc/cpuinfo/../kcore",
        "/proc/cpuinfo ",
        "/etc/shadow",
    ):
        with pytest.raises(PermissionError):
            check(["cat", path])
        with pytest.raises(PermissionError):
            check(["cat", "/proc/cpuinfo", path])


async def test_a_nodes_labels_are_facts_of_its_machine(monkeypatch):
    rt = Runtime(Config(), demo=True)
    me = rt.config.node.id
    rt.store.put("node", me, {"id": me, "name": "box", "address": "10.0.0.5",
                              "labels": {"gpu": "yes"}})  # fmt: skip
    host = (await host_of(Machine())).model_dump(mode="json")
    written = []

    async def write(command):
        written.append(followed(command))

    async def collect_own():
        return {"host": {host["id"]: host}}

    async def nothing():
        return None

    monkeypatch.setattr(rt, "write", write)
    monkeypatch.setattr(rt, "own_hosts", lambda: [host["id"]])
    monkeypatch.setattr(rt, "_announce_configured", nothing)
    monkeypatch.setattr(rt, "_collect_configured", nothing)
    monkeypatch.setattr(rt.integrations, "collect_own", collect_own)
    await rt._collect_own()
    assert written[0]["docs"][host["id"]]["facts"]["labels"] == {"gpu": "yes"}


# -- what a virtual machine needs on a libvirt host (#906) --------------------


class Libvirt(Machine):
    def __init__(self, installed, **kw):
        super().__init__(**kw)
        self.installed = installed

    async def run(self, argv, check=True, **kw):
        if argv == ["virsh", "--version"]:
            return Result(argv, 0, "11.0", "")
        if argv[0] in ("qemu-img", *linux.SEED_TOOLS) and argv != self.refuse:
            return Result(argv, 0 if argv[0] in self.installed else 127, "", "")
        return await super().run(argv, check, **kw)


@pytest.mark.parametrize(
    ("installed", "missing"),
    [
        (("qemu-img", "genisoimage"), []),
        (("qemu-img", "xorriso"), []),
        (("qemu-img",), ["seed-tool"]),
        ((), ["qemu-img", "seed-tool"]),
    ],
)
async def test_the_host_says_what_a_virtual_machine_lacks(installed, missing):
    host = await host_of(Libvirt(installed))
    assert host.facts is not None and host.facts.vm_missing == missing


async def test_an_older_agent_leaves_the_missing_tools_unknown():
    host = await host_of(Libvirt((), refuse=["qemu-img", "--version"]))
    assert host.facts is not None and host.facts.vm_missing is None


def test_the_agent_only_asks_whether_the_tools_are_there():
    for tool in ("qemu-img", *linux.SEED_TOOLS):
        check([tool, "-version" if tool == "xorriso" else "--version"])
        with pytest.raises(PermissionError):
            check([tool, "-o", "/etc/passwd"])
