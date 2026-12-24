"""Devices, volumes of other containers and network modes a container may get through the
root agent. A container can run as root of the host, so a raw disk, memory, a way to
type into the host's consoles, or another container's host folders would be root.
"""

import asyncio
import json
import os
import pwd
import stat
from pathlib import Path

import pytest

from opstend import agent_rules
from opstend.adapters.runner import Result
from opstend.agent import Agent, AgentRunner, check

IMAGE = "docker.io/library/alpine:3"


def run_with(*options: str) -> list[str]:
    """A container with the floor every one has (#581), plus `options`."""
    own = [] if any(o.startswith("--userns") for o in options) else ["--userns=auto"]
    floor = ["--cap-drop=ALL", "--security-opt=no-new-privileges", *own]
    return ["podman", "run", "--rm", *floor, *options, IMAGE, "true"]


class FakeDevices(agent_rules.Devices):
    """A /dev of a typical host: disks, an LVM volume, NVMe, input, a GPU, a stick."""

    nodes = {
        "/dev/sda": ("b", 8, 0),
        "/dev/sdb": ("b", 8, 16),
        "/dev/dm-0": ("b", 253, 0),
        "/dev/nvme0n1": ("b", 259, 0),
        "/dev/ng0n1": ("c", 240, 0),
        "/dev/uinput": ("c", 10, 223),
        "/dev/input/event0": ("c", 13, 64),
        "/dev/hidraw0": ("c", 241, 0),
        "/dev/tty1": ("c", 4, 1),
        "/dev/console": ("c", 5, 1),
        "/dev/mem": ("c", 1, 1),
        "/dev/mapper/control": ("c", 10, 236),
        "/dev/ttyUSB0": ("c", 188, 0),
        "/dev/dri/renderD128": ("c", 226, 128),
        "/dev/dri/card0": ("c", 226, 0),
        "/dev/net/tun": ("c", 10, 200),
        "/dev/kfd": ("c", 235, 0),
        "/dev/things/disk": ("b", 8, 32),
        "/dev/things/stick": ("c", 188, 1),
    }
    links = {
        "/dev/block/8:0": "/dev/sda",
        "/dev/pve/root": "/dev/dm-0",
        "/dev/disk/by-id/ata-x": "/dev/sda",
        "/dev/gpu0": "/dev/sdb",  # an innocent name for a disk
        "/dev/stick": "/dev/ng0n1",
        "/dev/serial/by-id/usb-zigbee": "/dev/ttyUSB0",
        "/dev/dri/by-path/pci-0000:03:00.0-render": "/dev/dri/renderD128",
        "/dev/shm/x": "/dev/ttyUSB0",
        "/dev/fd": "/proc/self/fd",
    }
    folders = {
        "/dev": 0o755,
        "/dev/dri": 0o755,
        "/dev/dri/by-path": 0o755,
        "/dev/serial": 0o755,
        "/dev/serial/by-id": 0o755,
        "/dev/net": 0o755,
        "/dev/things": 0o755,
        "/dev/pve": 0o755,
        "/dev/shm": 0o1777,
        "/dev/input": 0o755,
    }
    drivers = {240: "nvme-generic", 241: "hidraw", 188: "ttyUSB", 226: "drm", 235: "kfd"}

    def realpath(self, path: str) -> str:
        for link, target in self.links.items():
            if path == link or path.startswith(link + "/"):
                return self.realpath(target + path[len(link) :])
        return path

    def lstat(self, path: str) -> os.stat_result:
        if path in self.links:
            return os.stat_result((stat.S_IFLNK | 0o777, 0, 0, 1, 0, 0, 0, 0, 0, 0))
        if path in self.folders:
            return os.stat_result((stat.S_IFDIR | self.folders[path], 0, 0, 1, 0, 0, 0, 0, 0, 0))
        return self.stat(path)

    def stat(self, path: str) -> os.stat_result:
        real = self.realpath(path)
        if real in self.folders:
            return self.lstat(real)
        if real not in self.nodes:
            raise FileNotFoundError(2, "No such file", real)
        kind = self.nodes[real][0]
        mode = (stat.S_IFBLK if kind == "b" else stat.S_IFCHR) | 0o660
        return os.stat_result((mode, 0, 0, 1, 0, 0, 0, 0, 0, 0))

    def rdev(self, path: str) -> tuple[int, int]:
        _, major, minor = self.nodes[self.realpath(path)]
        return major, minor

    def listdir(self, path: str) -> list[str]:
        prefix = path + "/"
        names = {
            p[len(prefix) :].split("/", 1)[0]
            for p in [*self.nodes, *self.links, *self.folders]
            if p.startswith(prefix)
        }
        return sorted(names)

    def char_drivers(self) -> dict[int, str]:
        return {1: "mem", 4: "tty", 5: "/dev/console", 10: "misc", 13: "input", **self.drivers}


@pytest.fixture
def devices(monkeypatch):
    monkeypatch.setattr(agent_rules, "DEVICES", FakeDevices())


REFUSED_DEVICES = [
    "/dev/block/8:0",
    "/dev/pve/root",
    "/dev/disk/by-id/ata-x",
    "/dev/gpu0",
    "/dev/sdb",
    "/dev/dm-0",
    "/dev/mapper/control",
    "/dev/ng0n1",
    "/dev/stick",
    "/dev/uinput",
    "/dev/input/event0",
    "/dev/input",
    "/dev/hidraw0",
    "/dev/tty1",
    "/dev/console",
    "/dev/mem",
    "/dev/shm/x",
    "/dev/fd/0",
    "/dev/things",
    "/dev/block/8:0:/dev/xvda:rwm",
]


@pytest.mark.parametrize("device", REFUSED_DEVICES)
def test_disks_memory_and_input_devices_are_refused_by_what_they_are(devices, device):
    with pytest.raises(PermissionError):
        check(run_with("--device", device))
    with pytest.raises(PermissionError):
        check(run_with(f"--device={device}"))


@pytest.mark.parametrize(
    "device",
    [
        "/dev/ttyUSB0:/dev/ttyUSB0:rwm",
        "/dev/serial/by-id/usb-zigbee:/dev/ttyUSB0",
        "/dev/dri/renderD128",
        "/dev/dri/by-path/pci-0000:03:00.0-render",
        "/dev/dri",
        "/dev/net/tun",
        "/dev/kfd",
        "nvidia.com/gpu=all",
    ],
)
def test_the_devices_applications_use_still_pass(devices, device):
    check(run_with("--device", device))


def test_on_this_machine_every_block_device_is_refused():
    """Not a model of /dev: the real one, as far as this machine has block devices."""
    found = []
    for folder in (Path("/dev"), *Path("/dev/disk").glob("by-*")):
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                if stat.S_ISBLK(entry.stat().st_mode):
                    found.append(str(entry))
            except OSError:
                continue
    if not found:
        pytest.skip("this machine shows no block devices")
    for device in found[:40]:
        with pytest.raises(PermissionError):
            check(run_with("--device", device))


@pytest.mark.parametrize(
    "network",
    [
        "pasta:--pcap,/etc/x",
        "pasta",
        "slirp4netns:outbound_addr=eth0",
        "host",
        "HOST",
        "ns:/proc/1/ns/net",
        "kuma:alias=app,pcap=/etc/x",
        "bridge:interface_name=x,opt=/etc/y",
        "container:/x",
        "none:x",
    ],
)
def test_network_modes_that_pass_options_to_host_programs_are_refused(network):
    with pytest.raises(PermissionError):
        check(run_with("--network", network))
    with pytest.raises(PermissionError):
        check(run_with(f"--net={network}"))


@pytest.mark.parametrize(
    "network",
    [
        "none",
        "bridge",
        "private",
        "opstend-wl-kuma",
        "kuma:alias=app",
        "kuma:ip=10.89.0.5",
        "container:kuma-app",
    ],
)
def test_the_networks_opstend_uses_pass(network):
    check(run_with("--network", network))


@pytest.mark.parametrize("source", ["/etc", "../x", "x:bind", "x:ro,exec", ""])
def test_volumes_from_names_a_container(source):
    with pytest.raises(PermissionError):
        check(run_with("--volumes-from", source))


def test_volumes_from_names_the_containers_it_takes_from():
    argv = run_with(
        "--userns=container:kuma-app", "--volumes-from", "kuma-app:ro", "--volumes-from=db"
    )
    check(argv)
    assert agent_rules.volume_sources(argv) == ["kuma-app", "db"]
    nested = ["podman", "--module", agent_rules.NESTED_MODULE, *argv[1:]]
    assert agent_rules.volume_sources(nested) == ["kuma-app", "db"]
    assert agent_rules.volume_sources(["podman", "ps"]) == []
    # What follows the image belongs to the container.
    assert agent_rules.volume_sources([*run_with(), "--volumes-from", "x"]) == []


@pytest.mark.parametrize(
    ("code", "mounts"),
    [
        (0, [{"Type": "bind", "Source": "/srv/data", "Destination": "/data"}]),
        (0, [{"Type": "volume", "Name": "v"}, {"Type": "bind", "Source": "/"}]),
        (125, []),
        (0, "not json"),
        (0, {"Type": "volume"}),
    ],
)
def test_a_container_with_host_folders_lends_none(code, mounts):
    out = mounts if isinstance(mounts, str) else json.dumps(mounts)
    with pytest.raises(PermissionError):
        agent_rules.check_volume_source("handmade", code, out)


def test_a_container_with_named_volumes_lends_them():
    out = json.dumps([{"Type": "volume", "Name": "opstend-kuma-data"}, {"Type": "tmpfs"}])
    agent_rules.check_volume_source("kuma-app", 0, out)
    agent_rules.check_volume_source("kuma-app", 0, "null\n")


async def test_the_agent_looks_at_the_container_before_lending_its_volumes(tmp_path):
    ran: list[list[str]] = []

    class Host:
        async def run(self, argv, **kw):
            ran.append(argv)
            if argv[1:3] == ["container", "inspect"]:
                mounts = [{"Type": "bind", "Source": "/srv"}] if argv[-1] == "handmade" else []
                return Result(argv, 0, json.dumps(mounts), "")
            return Result(argv, 0, "ok\n", "")

    me = pwd.getpwuid(os.getuid()).pw_name
    path = tmp_path / "agent.sock"
    agent = Agent(user=me, path=path, runner=Host())
    server = await asyncio.start_unix_server(agent.handle, path=str(path))
    async with server:
        runner = AgentRunner(path)
        out = await runner.run(run_with("--volumes-from", "kuma-app"))
        assert out.stdout == "ok\n"
        with pytest.raises(PermissionError):
            await runner.run(run_with("--volumes-from", "handmade"))
    started = [a for a in ran if a[1] == "run"]
    assert len(started) == 1, "the container with host folders never started"


ASIDE = agent_rules.SET_ASIDE


@pytest.mark.parametrize("old, new", [("app", "app" + ASIDE), ("app" + ASIDE, "app")])
def test_a_container_is_set_aside_and_brought_back(old, new):
    check(["podman", "rename", old, new])
    assert agent_rules.renamed(["podman", "rename", old, new]) == old


@pytest.mark.parametrize(
    "args",
    [
        ["app", "other"],
        ["app", "other" + ASIDE],
        ["app" + ASIDE, "other"],
        ["app", "app"],
        ["app", "app" + ASIDE, "x"],
        ["app"],
        ["--latest", "app" + ASIDE],
        ["../app", "../app" + ASIDE],
    ],
)
def test_no_other_name_is_given_through_the_agent(args):
    with pytest.raises(PermissionError):
        check(["podman", "rename", *args])


@pytest.mark.parametrize(
    "code, labels, ok",
    [
        (0, '{"opstend.workload": "kuma"}', True),
        (0, '{"opstend.workload": ""}', False),
        (0, '{"other": "x"}', False),
        (0, "null", False),
        (125, "", False),
    ],
)
def test_only_a_container_of_an_application_is_renamed(code, labels, ok):
    if ok:
        agent_rules.check_renamed("app", code, labels)
    else:
        with pytest.raises(PermissionError):
            agent_rules.check_renamed("app", code, labels)


async def test_the_agent_looks_at_the_container_before_renaming_it(tmp_path):
    ran: list[list[str]] = []

    class Host:
        async def run(self, argv, **kw):
            ran.append(argv)
            if argv[1:3] == ["container", "inspect"]:
                labels = {"opstend.workload": "kuma"} if argv[-1] == "kuma-app" else {}
                return Result(argv, 0, json.dumps(labels), "")
            return Result(argv, 0, "ok\n", "")

    me = pwd.getpwuid(os.getuid()).pw_name
    path = tmp_path / "agent.sock"
    agent = Agent(user=me, path=path, runner=Host())
    server = await asyncio.start_unix_server(agent.handle, path=str(path))
    async with server:
        runner = AgentRunner(path)
        await runner.run(["podman", "rename", "kuma-app", "kuma-app" + ASIDE])
        with pytest.raises(PermissionError):
            await runner.run(["podman", "rename", "handmade", "handmade" + ASIDE])
    assert [a[2] for a in ran if a[1] == "rename"] == ["kuma-app"]
