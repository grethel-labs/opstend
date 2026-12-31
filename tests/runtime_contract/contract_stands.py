"""Where the contract tests run: a stand gives a backend, a runner for the application's
host and a look from outside. These are stand-ins; `contract_real` has the real ones.

Behind the Proxmox containers and both kinds of VM runs the real root command of the server
(`lxc-guest`, `guest-vm`, `libvirt-vm`); only the programs it calls (`pct`, `pvesh`, `qm`,
`virsh` ...) are stand-ins.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import contract_application as app
import pytest
from contract_podman import PodmanHost

from opstend import libvirt_vm
from opstend.adapters.runner import Result, Runner
from opstend.console import command_for
from opstend.proxmox import guest_vm, lxc_guest
from opstend.workloads import backends
from opstend.workloads.backends import vm
from opstend.workloads.backends.libvirt_vm import LibvirtVmBackend
from opstend.workloads.backends.proxmox_lxc import ProxmoxLxcBackend
from opstend.workloads.backends.proxmox_vm import ProxmoxVmBackend
from opstend.workloads.models import Workload
from test_backend_proxmox_lxc import Pve as Firewall
from test_guest_vm import MEMINFO, Api, Fleet, Pve, Virsh, no_sleep
from test_guest_vm import Runner as VirshRunner
from test_lxc_guest import Host as LxcHost


class Stand:
    """What every stand offers. `machine` is the guest of a VM runtime."""

    runtime: str
    bind = "192.0.2.2"  # the address published ports listen on

    def __init__(self) -> None:
        self.backend: Any = backends.load(self.runtime, {})
        self.runner: Runner
        self.vault = app.Vault()
        self.machine: Any = None

    async def set_up(self) -> None:
        """Before the first case: for a VM runtime, make the machine."""

    async def take_down(self) -> None:
        """After the last case."""

    async def outside(self, w: Workload, path: str = "/") -> str | None:
        """What the application answers at its published port, None where nothing does."""
        raise NotImplementedError

    async def machine_backup(self) -> str:
        return str(await self.backend.backup(self.machine))

    async def back_again(self) -> None:
        """Wait until the machine answers after it was started."""

    async def console(self, unit: str) -> list[str]:
        """What the root agent runs for a person who opens a console in the unit."""
        found: list[str] = self.backend.console_argv(unit, None)
        return found

    def called(self, unit: str) -> str:
        """What that command calls the unit."""
        return unit


class PodmanStand(Stand):
    runtime = "podman"

    def __init__(self, tmp: Path) -> None:
        super().__init__()
        self.host = PodmanHost()
        self.runner = self.host

    async def outside(self, w: Workload, path: str = "/") -> str | None:
        return self.host.outside(path)


# --- Proxmox containers --------------------------------------------------------------------


def lxc_words(line: str) -> list[str]:
    """`lxc.init.cmd` as LXC takes it apart: a quoted word ends at the next quote of its
    kind, whatever follows, and nothing escapes one."""
    return [m[1] or m[2] or m[3] or "" for m in re.finditer(r""""([^"]*)"|'([^']*)'|(\S+)""", line)]


class ContractLxcHost(LxcHost):
    """The Proxmox VE server of the tests of `lxc-guest`, with the application in it."""

    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        self.ctx.log_dir.mkdir()
        self.starts: dict[str, int] = {}  # the disk of a volume -> starts written to it
        self.ctx.connect = lambda address, port, _t: port == app.PORT and self._at(address)
        self.ctx.http = lambda address, _port, path, _t: (
            (200, self.page(self._vmid(address), path)) if self._at(address) else (0, "")
        )

    def _vmid(self, address: str) -> int:
        found = [v for v in self.members if f"ip={address}/" in self.conf(v)]
        return next((v for v in found if v in self.running), 0)

    def _at(self, address: str) -> bool:
        return bool(self._vmid(address))

    def disk(self, vmid: int) -> str:
        lines = self.conf(vmid).splitlines()
        line = next((x for x in lines if "mp=/data" in x), "")
        return line.partition(": ")[2].partition(",")[0]

    def page(self, vmid: int, path: str) -> str:
        if path == "/secret":
            folder = self.ctx.secrets_dir
            return "".join(p.read_text() for p in folder.rglob("[!.]*") if p.is_file())
        return "start\n" * self.starts[self.disk(vmid)]

    def run(self, argv: list[str], **kw: Any) -> lxc_guest.Out:  # type: ignore[override]
        if argv[0] == "journalctl":  # every guest ended, and the kernel ended none of them
            if not any(a.startswith("UNIT=pve-container-debug@") for a in argv):
                return lxc_guest.Out(1)
            return lxc_guest.Out(0, "1000.5 x" if "Started" in argv[-1] else "1001.5 x")
        return super().run(argv, **kw)

    def _pct(self, a: list[str]) -> lxc_guest.Out:
        vmid = int(a[1]) if len(a) > 1 and a[1].isdigit() else 0
        starting = a[0] == "start" and vmid not in self.running
        if a[0] == "destroy":
            self.starts.pop(self.disk(vmid), None)
        out = super()._pct(a)
        if starting:
            self.starts[self.disk(vmid)] = self.starts.get(self.disk(vmid), 0) + 1
            config = self.ctx.lxc_dir / str(vmid) / "config"  # Proxmox writes it at every start
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text("")
            with self.ctx.log(vmid).open("a") as log:
                line = next(x for x in self.conf(vmid).splitlines() if x.startswith("entrypoint: "))
                words = lxc_words(line.partition(": ")[2])
                if words[-1] == "--args":  # the starter reads them from its file
                    (held,) = self.ctx.secrets_dir.rglob("env/.args")
                    words = held.read_text().split("\0")[:-1]
                second = words[words.index("-c") + 4]  # after the script: $0, $1, $2
                log.write(f"{app.STARTED}\nargument: {second}\n")
        return out


class ServerRunner(Runner):
    """The root agent of a Proxmox VE server, for its one command. Forwarders of the ports
    would be Podman's there; a removal looks for them, and there are none."""

    def __init__(self, host: LxcHost) -> None:
        super().__init__()
        self.host, self.podman = host, PodmanHost()
        self.old_rules = False  # the host's rules still name a network that is gone

    async def run(  # type: ignore[override]
        self, argv: list[str], *, input_data: bytes | None = None, **_: Any
    ) -> Result:
        if argv[0] == "podman":
            self.old_rules |= argv[1:3] == ["network", "rm"]
            return await self.podman.run(argv, check=False)
        if argv[1:] == ["isolate"]:
            assert self.old_rules, "the rules are rebuilt after the network went, not before"
            self.old_rules = False
            return Result(argv, 0, "", "")
        assert argv[1:] == ["lxc-guest"], argv
        try:
            request = lxc_guest.Request.model_validate_json(input_data or b"")
            out = lxc_guest.handle(request, self.host.ctx)
        except lxc_guest.Refused as exc:
            return Result(argv, 3, "", str(exc))
        except (lxc_guest.Failed, ValueError, OSError, KeyError) as exc:
            return Result(argv, 1, "", str(exc))
        return Result(argv, 0, json.dumps(out), "")


class LxcFirewall(Firewall):
    def __init__(self, host: LxcHost) -> None:
        super().__init__()
        self.host = host

    async def get(self, path: str, **kw: Any) -> Any:
        if path == "/cluster/resources":
            return [{"type": "lxc", "vmid": v, "node": "pve1"} for v in self.host.members]
        return await super().get(path, **kw)


class ProxmoxLxcStand(Stand):
    runtime = "proxmox-lxc"

    def __init__(self, tmp: Path) -> None:
        super().__init__()
        self.host = ContractLxcHost(tmp)
        self.backend = ProxmoxLxcBackend(lambda: [LxcFirewall(self.host)])  # type: ignore[list-item]
        self.runner = ServerRunner(self.host)

    async def console(self, unit: str) -> list[str]:
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(lxc_guest, "real_ctx", lambda: self.host.ctx)
            # The way the agent takes: it does not know what runs the unit.
            found = command_for(f"container:{unit}")
            assert found == await super().console(unit)
            return found

    def called(self, unit: str) -> str:
        return str(lxc_guest.guest_of(self.host.ctx, unit)["vmid"])

    async def outside(self, w: Workload, path: str = "/") -> str | None:
        state = (await self.backend.states(self.runner, [app.UNIT])).get(app.UNIT)
        if state is None or not state.running:
            return None
        address = state.addresses["lxc"]
        return self.host.page(self.host._vmid(address), path)


# --- virtual machines ----------------------------------------------------------------------


class MachineFleet(Fleet):
    """The fleet of the VM tests, with the real root command on the server. The guest's
    joining stays a stand-in."""

    def __init__(self, root: Any) -> None:
        super().__init__()
        self.root = root

    async def on_server(self, server: str, request: dict[str, Any], timeout: float) -> Any:
        return self.root(request)


class ProxmoxVmStand(Stand):
    runtime = "proxmox-vm"

    def __init__(self, tmp: Path) -> None:
        super().__init__()
        self.inside = PodmanHost()
        self.runner = self.inside
        self.api = Api()
        pve = Pve(tmp)

        def root(request: dict[str, Any]) -> dict[str, Any]:
            return guest_vm.handle(guest_vm.Request.model_validate(request), pve, lambda: MEMINFO)

        self.pve, self.fleet = pve, MachineFleet(root)
        self.backend = ProxmoxVmBackend(self.api, self.fleet, sleep=no_sleep)
        power, post = self.inside.switched, self.api.post

        async def posting(path: str, **data: Any) -> Any:
            before = self.api.status
            out = await post(path, **data)
            if self.api.status != before:
                power(self.api.status == "running")
            return out

        self.api.post = posting  # type: ignore[method-assign]

    async def set_up(self) -> None:
        self.machine = await self.backend.provision(
            app.application(self.runtime), server="n1", pve_node="pve1", bridge="vmbr0"
        )

    async def take_down(self) -> None:
        await self.backend.deprovision(self.machine, purge=True)
        assert self.machine.vmid not in self.pve.used, "the machine is still there"

    async def outside(self, w: Workload, path: str = "/") -> str | None:
        return self.inside.outside(path)

    async def machine_backup(self) -> str:
        return str(await self.backend.backup(self.machine, "backup"))


class SwitchedVirsh(Virsh):
    """libvirt's answers, with a machine that goes on and off."""

    def __init__(self, folder: Path, inside: PodmanHost) -> None:
        super().__init__(folder)
        self.inside = inside

    def __call__(self, argv: list[str]) -> str:
        out = super().__call__(argv)
        if argv[:2] in (["virsh", "start"], ["virsh", "shutdown"]):
            on = argv[1] == "start"
            if (self.state == "running") != on:
                self.inside.switched(on)
            self.state = "running" if on else "shut off"
        return out


class LibvirtVmStand(Stand):
    runtime = "libvirt-vm"

    def __init__(self, tmp: Path) -> None:
        super().__init__()
        self.inside = PodmanHost()
        self.runner = self.inside
        virsh = SwitchedVirsh(tmp, self.inside)

        class OnServer(VirshRunner):
            async def run(self, argv: list[str], check: bool = True, **kw: Any) -> Result:
                return Result(argv, 0, virsh(argv), "")

        def root(request: dict[str, Any]) -> dict[str, Any]:
            return libvirt_vm.handle(
                libvirt_vm.Request.model_validate(request), virsh, lambda: MEMINFO
            )

        self.virsh, self.fleet = virsh, MachineFleet(root)
        self.backend = LibvirtVmBackend(self.fleet, lambda _s: OnServer(), sleep=no_sleep)

    async def set_up(self) -> None:
        self.machine = await self.backend.provision(app.application(self.runtime), server="n1")

    async def take_down(self) -> None:
        await self.backend.deprovision(self.machine, purge=True)
        assert not self.virsh.defined, "the machine is still there"

    async def outside(self, w: Workload, path: str = "/") -> str | None:
        return self.inside.outside(path)

    async def machine_backup(self) -> str:
        await self.backend.shutdown(self.machine)  # it copies the disks of a stopped machine
        name = str(await self.backend.backup(self.machine))
        await self.backend.boot(self.machine)
        return name


STANDS: dict[str, type[Stand]] = {
    s.runtime: s for s in (PodmanStand, ProxmoxLxcStand, ProxmoxVmStand, LibvirtVmStand)
}


@contextlib.contextmanager
def replaced(tmp: Path) -> Iterator[None]:
    """What the root commands of the VMs take from the machine they are on."""
    with pytest.MonkeyPatch.context() as patch:
        sha = hashlib.sha512(b"image").hexdigest()
        patch.setattr(vm, "DEBIAN_13", vm.Image("https://example.invalid/i.qcow2", sha,
                                                "sha512", "i.qcow2"))  # fmt: skip
        patch.setattr(guest_vm, "LOCKS", tmp / "locks")
        patch.setattr(libvirt_vm, "POOL", tmp)
        patch.setattr(libvirt_vm, "unavailable", lambda run, kvm=None: "")
        patch.setattr("shutil.which", lambda program, **_: "/usr/bin/" + program)
        yield


__all__ = ["STANDS", "Stand", "replaced"]
