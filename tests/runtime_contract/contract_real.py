"""The contract tests' real stands: this very machine as the server, with sudo.

They change it (containers, virtual machines, a user and a token in Proxmox VE), so they
run only on a throwaway machine that asks for them: `scripts/lab/runtime-contract.sh`,
and Podman alone in CI. Every command goes through the rules of the root agent first.

Not shown here: a new virtual machine joining the fleet. The machine is made, waited for
and removed by the backend, but OpsTend is put on it over the setup login without a
service, and its commands go over that login.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import contract_application as app
from contract_stands import Stand

from opstend import directory_vm
from opstend.adapters.proxmox import Proxmox
from opstend.adapters.runner import CommandError, Result, Runner
from opstend.agent import check as allowed_by_the_agent
from opstend.agent_rules import build_environment
from opstend.onboarding import linux
from opstend.onboarding.ssh import Session
from opstend.workloads import plan
from opstend.workloads.backends import libvirt_vm, proxmox_vm, vm
from opstend.workloads.backends.libvirt_vm import LibvirtVmBackend
from opstend.workloads.backends.proxmox_lxc import ProxmoxLxcBackend
from opstend.workloads.backends.proxmox_vm import ProxmoxVmBackend, RuntimeFleet
from opstend.workloads.models import Workload

OPSTEND = str(Path(sys.executable).with_name("opstend"))
INSTALLER = Path(__file__).parents[2] / "packaging" / "install.sh"
SERVER = "here"


def setting(name: str) -> str:
    """What `runtime-contract.sh` says about the machine it prepared."""
    if value := os.environ.get(name):
        return value
    raise AssertionError(f"{name} is not set; scripts/lab/runtime-contract.sh sets it")


class Root(Runner):
    """The root agent of this machine: checks each command against its rules, then runs it."""

    opstend = OPSTEND

    async def there(self, argv: list[str], data: bytes | None, limit: float) -> Result:
        sudo = shutil.which("sudo") or "/usr/bin/sudo"
        done = await asyncio.to_thread(
            subprocess.run, [sudo, "-n", *argv], input=data, capture_output=True, timeout=limit
        )
        return Result(argv, done.returncode, done.stdout.decode(errors="replace"),
                      done.stderr.decode(errors="replace"))  # fmt: skip

    async def run(
        self,
        argv: list[str],
        *,
        input_data: bytes | None = None,
        check: bool = True,
        timeout: float | None = None,
        **_: Any,
    ) -> Result:
        allowed_by_the_agent(list(argv))
        real = [self.opstend, *argv[1:]] if argv[0] == plan.OPSTEND else list(argv)
        if env := build_environment(real):
            real = ["env", *(f"{key}={value}" for key, value in env.items()), *real]
        done = await self.there(real, input_data, timeout or 300)
        if done.code and "--replace" in real and "no secret data" in done.stderr:
            # Podman 4.9 (Ubuntu 24.04) cannot replace a secret that does not exist yet.
            again = [a for a in real if a != "--replace"]
            done = await self.there(again, input_data, timeout or 300)
        if check and done.code:
            raise CommandError(argv, done.code, done.stderr)
        return Result(argv, done.code, done.stdout, done.stderr)


class Inside(Root):
    """The same inside a virtual machine, over its setup login."""

    opstend = plan.OPSTEND

    def __init__(self, address: str, host_key: str, private: str) -> None:
        super().__init__()
        self.login = (address, host_key, private)
        self.session: Session | None = None

    async def connect(self) -> Session:
        """Wait for the machine, which may just be starting, and log in anew."""
        await self.close()
        await directory_vm.first_boot(*self.login)
        address, host_key, private = self.login
        self.session = await Session.connect(address, host_key, vm.SETUP_USER, private_key=private)
        return self.session

    async def close(self) -> None:
        session, self.session = self.session, None
        if session is not None:
            await session.close()

    async def there(self, argv: list[str], data: bytes | None, limit: float) -> Result:
        session = self.session or await self.connect()
        done = await session.run(
            shlex.join(argv), root=True, timeout=limit, check=False,
            stdin=data.decode() if data is not None else None,
        )  # fmt: skip
        return Result(argv, done.code, done.stdout, done.stderr)


def fetch(address: str, path: str) -> str | None:
    try:
        with urllib.request.urlopen(f"http://{address}:{app.PORT}{path}", timeout=5) as answer:
            return str(answer.read().decode())
    except (urllib.error.URLError, OSError):
        return None


class RealStand(Stand):
    def __init__(self) -> None:
        super().__init__()
        self.server = Root()
        self.runner = self.server

    async def outside(self, w: Workload, path: str = "/") -> str | None:
        return await asyncio.to_thread(fetch, self.bind, path)


class PodmanStand(RealStand):
    runtime = "podman"

    async def set_up(self) -> None:
        route = await self.server.there(["ip", "-j", "-4", "route", "get", "192.0.2.1"], None, 30)
        self.bind = str(json.loads(route.stdout)[0]["prefsrc"])
        await self.server.run([plan.OPSTEND, "prepare-containers"], timeout=900)


# --- Proxmox VE ----------------------------------------------------------------------------


async def proxmox_api(server: Root) -> tuple[Proxmox, str]:
    """OpsTend's own role, user and token, as `opstend proxmox-token` makes them, and the
    name of this server."""
    made = await server.there([OPSTEND, "proxmox-token"], None, 120)
    assert made.code == 0, made.stderr
    found = json.loads(made.stdout)
    api = Proxmox(
        "https://127.0.0.1:8006", found["token_id"], found["secret"], cert_pem=found["pem"]
    )
    return api, str(found["node"])


async def drop_token(server: Root, api: Proxmox) -> None:
    await api.close()
    user, _, name = api.token_id.partition("!")
    await server.there(["pveum", "user", "token", "remove", user, name], None, 60)


# As root, like the agent: which container the unit is, and what a console in it runs.
CONSOLE = """
import json, sys
from opstend.console import command_for
from opstend.proxmox import lxc_guest
unit = sys.argv[1]
number = str(lxc_guest.guest_of(lxc_guest.real_ctx(), unit)["vmid"])
print(json.dumps([number, command_for(f"container:{unit}")]))
"""


class ProxmoxLxcStand(RealStand):
    runtime = "proxmox-lxc"
    api: Proxmox | None = None
    number = ""  # of the container a console was last asked for

    async def console(self, unit: str) -> list[str]:
        done = await self.server.there([sys.executable, "-c", CONSOLE, unit], None, 60)
        assert done.code == 0, done.stderr
        self.number, argv = json.loads(done.stdout)
        return list(argv)

    def called(self, unit: str) -> str:
        return self.number

    async def set_up(self) -> None:
        self.api, _node = await proxmox_api(self.server)
        api = self.api
        self.backend = ProxmoxLxcBackend(lambda: [api])
        settings = json.loads(setting("OPSTEND_CONTRACT_LXC"))
        await self.backend.call(self.server, {"action": "configure", "settings": settings})

    async def take_down(self) -> None:
        if self.api is not None:
            await drop_token(self.server, self.api)

    async def outside(self, w: Workload, path: str = "/") -> str | None:
        state = (await self.backend.states(self.runner, [app.UNIT])).get(app.UNIT)
        address = state.addresses.get("lxc", "") if state is not None else ""
        return await asyncio.to_thread(fetch, address, path) if address else None


# --- virtual machines ----------------------------------------------------------------------


class SmallFleet(RuntimeFleet):
    """The part of the fleet that makes a machine, on this one server. `join` puts OpsTend
    into the machine and keeps the setup login instead of making it a node."""

    def __init__(self, server: Root, command: str) -> None:
        super().__init__(SimpleNamespace(runner_for=lambda _server: server), command=command)
        self.inside: Inside | None = None

    async def join(self, name: str, address: str, host_key: str, private: str) -> dict[str, Any]:
        wheel = Path(setting("OPSTEND_CONTRACT_WHEEL"))
        self.inside = Inside(address, host_key, private)
        session = await self.inside.connect()
        package = (wheel.name, wheel.read_bytes(), INSTALLER.read_bytes())
        work, uploaded = await linux._upload_package(session, lambda: package)
        await linux._install(session, work, uploaded, "--no-service")
        if registry := os.environ.get("OPSTEND_CONTRACT_REGISTRY"):
            await session.run(
                "mkdir -p /etc/containers/registries.conf.d"
                " && cat > /etc/containers/registries.conf.d/100-contract.conf",
                root=True,
                stdin=f'[[registry]]\nprefix = "docker.io"\nlocation = "{registry}"\n'
                "insecure = true\n",
            )
        return {"node_id": name, "host_id": f"linux:{name}"}

    async def drop_setup_login(self, address: str, host_key: str, private: str) -> None:
        pass

    async def remove_node(self, node_id: str) -> None:
        if self.inside is not None:
            await self.inside.close()


class MachineStand(RealStand):
    fleet: SmallFleet

    def entered(self) -> None:
        assert self.fleet.inside is not None
        self.runner, self.bind = self.fleet.inside, self.machine.address

    async def take_down(self) -> None:
        if self.machine is not None:
            await self.backend.deprovision(self.machine, purge=True)

    async def back_again(self) -> None:
        assert self.fleet.inside is not None
        await self.fleet.inside.connect()


class ProxmoxVmStand(MachineStand):
    runtime = "proxmox-vm"
    api: Proxmox | None = None

    async def set_up(self) -> None:
        self.api, node = await proxmox_api(self.server)
        self.fleet = SmallFleet(self.server, proxmox_vm.COMMAND)
        self.backend = ProxmoxVmBackend(self.api, self.fleet)
        where = json.loads(setting("OPSTEND_CONTRACT_VM"))  # bridge, storage, address, gateway
        self.machine = await self.backend.provision(
            app.application(self.runtime), server=SERVER, pve_node=node, **where
        )
        self.entered()

    async def take_down(self) -> None:
        try:
            await super().take_down()
            if self.machine is not None and self.api is not None:
                left = await self.api.get("/cluster/resources?type=vm")
                assert self.machine.vmid not in {int(r["vmid"]) for r in left}
        finally:
            if self.api is not None:
                await drop_token(self.server, self.api)

    async def machine_backup(self) -> str:
        return str(await self.backend.backup(self.machine, "local"))


class LibvirtVmStand(MachineStand):
    runtime = "libvirt-vm"

    async def set_up(self) -> None:
        self.fleet = SmallFleet(self.server, libvirt_vm.COMMAND)
        self.backend = LibvirtVmBackend(self.fleet, lambda _server: self.server)
        self.machine = await self.backend.provision(app.application(self.runtime), server=SERVER)
        self.entered()

    async def take_down(self) -> None:
        await super().take_down()
        if self.machine is not None:
            left = await self.server.there(["virsh", "list", "--all", "--name"], None, 60)
            assert self.machine.domain not in left.stdout.split()

    async def machine_backup(self) -> str:
        await self.backend.shutdown(self.machine)  # it copies the disks of a stopped machine
        name = str(await self.backend.backup(self.machine))
        await self.backend.boot(self.machine)
        return name


STANDS: dict[str, type[RealStand]] = {
    s.runtime: s for s in (PodmanStand, ProxmoxLxcStand, ProxmoxVmStand, LibvirtVmStand)
}
