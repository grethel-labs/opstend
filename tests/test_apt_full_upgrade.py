"""Debian, Ubuntu and Proxmox VE: updates that need a new package (held back by a plain
`apt-get upgrade`) are listed and installed, a package an update would remove needs a
person's approval, and a new kernel asks for a reboot."""

import asyncio

import pytest

from opstend.adapters import linux
from opstend.adapters.linux import Linux
from opstend.adapters.runner import Result
from opstend.core.jobs import PERSON
from opstend.core.models import Host, Update
from opstend.core.policy import Governor, Policy
from opstend.selfmanage.reconciler import Observations, Reconciler
from opstend.updates import host_way_back

# RECORDED from a Proxmox VE 9 machine whose pve-manager, kernel and firewall a plain
# `apt-get upgrade` held back ("5 not upgraded"): `apt-get -s -q full-upgrade`.
PROXMOX = """\
Calculating upgrade...
The following NEW packages will be installed:
  libnvme1t64 nvme-cli proxmox-firewall-data
  proxmox-kernel-7.0.14-33-pve-signed
The following packages will be upgraded:
  libpve-storage-perl proxmox-kernel-7.0 proxmox-mail-forward pve-firewall
  pve-manager
5 upgraded, 4 newly installed, 0 to remove and 0 not upgraded.
Inst libnvme1t64 (1.13-2 Debian:13.8/stable [amd64])
Inst pve-manager [9.2.31] (9.3.1 Proxmox Debian Repository:stable [all]) []
Inst libpve-storage-perl [9.1.21] (9.1.26 Proxmox Debian Repository:stable [all])
Inst proxmox-mail-forward [1.1.0] (1.2.1 Proxmox Debian Repository:stable [amd64])
Inst proxmox-firewall-data (0.1 Proxmox Debian Repository:stable [all])
Inst pve-firewall [6.0.5] (6.0.9 Proxmox Debian Repository:stable [amd64])
Inst nvme-cli (2.13-2 Debian:13.8/stable [amd64])
Inst proxmox-kernel-7.0.14-33-pve-signed (7.0.14-33 Proxmox Debian Repository:stable [amd64])
Inst proxmox-kernel-7.0 [7.0.14-32] (7.0.14-33 Proxmox Debian Repository:stable [amd64])
Conf libnvme1t64 (1.13-2 Debian:13.8/stable [amd64])
Conf pve-manager (9.3.1 Proxmox Debian Repository:stable [all])
"""

# Debian: a security update whose new version conflicts with another installed package.
REMOVING = """\
Remv legacy-tool [1.0-1] [libssl3t64:amd64 ]
Inst libssl3t64 [3.5.1-1] (3.5.4-1~deb13u1 Debian-Security:13/stable-security [amd64])
Inst htop [3.4.0-1] (3.4.1-1 Debian:13.8/stable [amd64])
Remv old-plugin [2.0]
"""


def test_held_back_updates_and_new_packages_are_listed():
    found = {u["name"]: u for u in linux.parse_apt_simulate(PROXMOX)}
    assert set(found) == {
        "libnvme1t64", "pve-manager", "libpve-storage-perl", "proxmox-mail-forward",
        "proxmox-firewall-data", "pve-firewall", "nvme-cli",
        "proxmox-kernel-7.0.14-33-pve-signed", "proxmox-kernel-7.0",
    }  # fmt: skip
    assert found["pve-manager"]["current"] == "9.2.31"
    assert found["pve-manager"]["available"] == "9.3.1"
    assert found["proxmox-kernel-7.0.14-33-pve-signed"]["current"] == ""  # new
    reboot = sorted(n for n, u in found.items() if u["reboot"])
    assert reboot == ["proxmox-kernel-7.0", "proxmox-kernel-7.0.14-33-pve-signed"]
    assert linux.parse_apt_removals(PROXMOX) == []


def test_packages_an_update_would_remove_are_found():
    assert linux.parse_apt_removals(REMOVING) == ["legacy-tool", "old-plugin"]
    assert [u["name"] for u in linux.parse_apt_simulate(REMOVING)] == ["libssl3t64", "htop"]


@pytest.mark.parametrize(
    ("name", "kernel"),
    [("linux-image-amd64", True), ("linux-image-6.12.57+deb13-amd64", True),
     ("linux-image-6.8.0-45-generic", True), ("linux-image-6.12.57+deb13-amd64-dbg", False),
     ("pve-kernel-6.8", True), ("proxmox-kernel-helper", False),
     ("pve-kernel-helper", False), ("linux-headers-amd64", False), ("linux-base", False)],
)  # fmt: skip
def test_kernel_packages_are_told_apart(name, kernel):
    assert bool(linux.KERNEL_PACKAGE.fullmatch(name)) is kernel


KERNELS = (
    "linux-image-6.12.48+deb13-amd64\tii \t1700000000\n"
    "linux-image-6.12.57+deb13-amd64\tii \t1800000000\n"
    "linux-image-amd64\tii \t1800000000\n"
    "linux-image-6.12.41+deb13-amd64\trc \t\n"
    "proxmox-kernel-7.0\tun \t\n"
)


def test_a_kernel_installed_since_the_start_waits_for_a_reboot():
    assert linux.kernel_installed_since(KERNELS, boot=1750000000)
    assert not linux.kernel_installed_since(KERNELS, boot=1850000000)
    # Only the package that pulls a kernel in changed: no kernel of its own.
    assert not linux.kernel_installed_since("linux-image-amd64\tii \t1800000000\n", 1750000000)
    # Removed long ago, its configuration left: not installed.
    assert not linux.kernel_installed_since(
        "proxmox-kernel-7.0.14-33-pve-signed\trc \t1800000000\n", 1750000000
    )
    assert linux.kernel_installed_since(
        "proxmox-kernel-7.0.14-33-pve-signed\tii \t1800000000\n", 1750000000
    )
    assert linux.parse_boot_time("cpu  1 2 3\nbtime 1797028656\nprocesses 9\n") == 1797028656
    assert linux.parse_boot_time("") is None


class Machine:
    """A Debian machine: answers apt and dpkg-query as recorded."""

    ssh = None

    def __init__(self, simulate: str, install: str = "", kernels: str = "", **files: str):
        self.simulate, self.install, self.kernels, self.files = simulate, install, kernels, files
        self.ran: list[list[str]] = []

    async def run(self, argv, check=True, **_):
        self.ran.append(argv)
        out, code = "", 0
        if argv == linux.APT_SIMULATE:
            out = self.simulate
        elif argv[:3] == ["apt-get", "-s", "-q"] and "install" in argv:
            out = self.install
        elif argv == linux.KERNEL_QUERY:
            out = self.kernels
        elif argv[0] == "cat":
            code = 0 if argv[1] in self.files else 1
            out = self.files.get(argv[1], "")
        return Result(argv, code, out, "")


def apt(machine: Machine) -> Linux:
    adapter = Linux("linux:a", "127.0.0.1", machine)
    adapter.facts.manager = "apt"
    return adapter


def installed(machine: Machine) -> list[list[str]]:
    return [a for a in machine.ran if "-y" in a]


def test_the_list_comes_from_a_full_upgrade_and_says_what_it_would_remove():
    machine = Machine(REMOVING, install="Inst libssl3t64 [3.5.1-1] (3.5.4-1~deb13u1 x)\n")
    adapter = apt(machine)
    found = asyncio.run(adapter._list_updates())
    assert machine.ran[0] == ["apt-get", "-s", "-q", "full-upgrade"]
    assert [u["name"] for u in found] == ["libssl3t64", "htop"]
    assert adapter.update_removes() == ["legacy-tool", "old-plugin"]
    # Only the security update: asked apart, and it removes nothing.
    assert machine.ran[1] == ["apt-get", "-s", "-q", "install", "--only-upgrade", "libssl3t64"]
    assert adapter.update_removes(security_only=True) == []


def test_without_removals_the_security_updates_are_not_asked_apart():
    machine = Machine(PROXMOX)
    adapter = apt(machine)
    asyncio.run(adapter._list_updates())
    assert machine.ran == [linux.APT_SIMULATE]
    assert adapter.update_removes() == adapter.update_removes(security_only=True) == []


def test_an_update_without_removals_installs_everything_and_may_remove_nothing():
    machine = Machine(PROXMOX)
    asyncio.run(apt(machine).upgrade())
    assert installed(machine) == [
        ["apt-get", "-o", "APT::Get::Remove=false", "-y", "-q", "-o",
         "Dpkg::Options::=--force-confold", "full-upgrade"],
    ]  # fmt: skip
    assert machine.ran[0] == ["apt-get", "update", "-q"]


def test_an_unapproved_removal_stops_the_update_before_it_changes_anything():
    machine = Machine(REMOVING)
    with pytest.raises(RuntimeError, match="legacy-tool, old-plugin"):
        asyncio.run(apt(machine).upgrade())
    with pytest.raises(RuntimeError, match="old-plugin"):
        asyncio.run(apt(machine).upgrade(removes=["legacy-tool"]))
    assert installed(machine) == []


def test_approved_removals_go_ahead():
    machine = Machine(REMOVING)
    asyncio.run(apt(machine).upgrade(removes=["legacy-tool", "old-plugin"]))
    assert installed(machine) == [
        ["apt-get", "-y", "-q", "-o", "Dpkg::Options::=--force-confold", "full-upgrade"]
    ]


def test_security_only_checks_what_its_own_install_would_remove():
    machine = Machine(REMOVING, install="Remv legacy-tool [1.0-1]\nInst libssl3t64 [3] (4 x)\n")
    with pytest.raises(RuntimeError, match="legacy-tool"):
        asyncio.run(apt(machine).upgrade(security_only=True))
    assert installed(machine) == []
    asyncio.run(apt(machine).upgrade(security_only=True, removes=["legacy-tool"]))
    assert installed(machine)[-1][-3:] == ["install", "--only-upgrade", "libssl3t64"]
    assert "APT::Get::Remove=false" not in installed(machine)[-1]


def test_security_only_leaves_new_packages_to_the_ones_that_need_them():
    text = (
        "Inst linux-image-6.12.57+deb13-amd64 (6.12.57-1 Debian-Security:13/stable-security [amd64])\n"
        "Inst linux-image-amd64 [6.12.48-1] (6.12.57-1 Debian-Security:13/stable-security [amd64])\n"
    )
    machine = Machine(text, install=text)
    asyncio.run(apt(machine).upgrade(security_only=True))
    assert installed(machine)[-1][-3:] == ["install", "--only-upgrade", "linux-image-amd64"]


def test_debian_needs_a_reboot_after_a_new_kernel():
    stat = "btime 1750000000\n"
    machine = Machine("", kernels=KERNELS, **{"/proc/stat": stat})
    assert asyncio.run(apt(machine).reboot_required())
    machine = Machine("", kernels=KERNELS, **{"/proc/stat": "btime 1850000000\n"})
    assert not asyncio.run(apt(machine).reboot_required())
    # Proxmox VE and Ubuntu say so themselves.
    machine = Machine("", **{"/var/run/reboot-required": "*** System restart required ***"})
    assert asyncio.run(apt(machine).reboot_required())
    assert linux.KERNEL_QUERY not in machine.ran
    # A container runs the kernel underneath.
    machine = Machine("", kernels=KERNELS, **{"/proc/stat": stat, "/run/systemd/container": "lxc"})
    assert not asyncio.run(apt(machine).reboot_required())


def test_the_steps_carry_the_approved_removals_and_need_a_person():
    patch = host_way_back.steps("linux:a", False, host_way_back.Way(), ["b", "a"])[0]
    assert patch.params["removes"] == ["a", "b"] and patch.params[PERSON] is True
    plain = host_way_back.steps("linux:a", False, host_way_back.Way())[0]
    assert "removes" not in plain.params and PERSON not in plain.params


def test_an_update_that_removes_packages_waits_for_a_person():
    engine = type("E", (), {"list": lambda *a, **k: []})()
    host = Host(id="linux:a", name="a", platform="linux", address="10.0.0.1",
                update_removes=["legacy-tool"], security_update_removes=[])  # fmt: skip
    plain = Host(id="linux:b", name="b", platform="linux", address="10.0.0.2")
    ups = [
        Update(id=f"{h}:x", target=h, kind="package", current="1", available="2", security=True)
        for h in ("linux:a", "linux:b")
    ]
    obs = Observations(hosts=[host, plain], updates=ups,
                       update_modes={"linux:a": "all", "linux:b": "all"})  # fmt: skip
    found = {p.target: p for p in Reconciler(Governor(Policy()), engine).propose(obs)
             if p.key.startswith("patch:")}  # fmt: skip
    assert found["linux:a"].ask and "legacy-tool" in str(found["linux:a"].reason)
    assert found["linux:a"].steps[0].params["removes"] == ["legacy-tool"]
    assert not found["linux:b"].ask and "removes" not in found["linux:b"].steps[0].params
    # Only the security updates remove nothing: they install by themselves.
    obs.update_modes = {"linux:a": "security"}
    found = {p.target: p for p in Reconciler(Governor(Policy()), engine).propose(obs)
             if p.key.startswith("patch:")}  # fmt: skip
    assert not found["linux:a"].ask
