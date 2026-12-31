"""What every VM backend shares: the pinned image, the sizes, the first-boot
configuration and how the guest joins the fleet.

An application that runs as a VM gets a guest of its own (a Debian 13 cloud image), with
the application's data on a second disk. The guest joins the fleet as a **managed node
without a vote** (`NODE_LABELS`), and the application's containers then run inside it
through the Podman backend of that node. So a VM backend only makes, runs and removes the
guest; everything about the units themselves is `PodmanBackend`, called with the guest's
runner. Commands run only inside the guest: OpsTend never runs one on the hypervisor on
behalf of an application, except the fixed, validated ones that make and remove the guest.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from opstend.core import inflight
from opstend.core.jobs import JobError
from opstend.i18n import joined, said, tr
from opstend.logtext import one_line
from opstend.workloads.backends import Can, Kind, Traits
from opstend.workloads.backends.podman import PodmanBackend

log = logging.getLogger("opstend.vm")

if TYPE_CHECKING:
    from opstend.core.models import Host
    from opstend.workloads.models import Workload
    from opstend.workloads.plan import Command

SETUP_USER = "opstend-setup"
# After this long without an answer the job says what the common reasons are.
NOTICE_S = 180.0
REACH_CHECK_S = 30.0  # how long a failed first start asks who reaches the machine
# Where Podman keeps images and volumes in the guest: the data disk is mounted here, so a
# snapshot or backup of the guest holds the application's data too.
DATA_MOUNT = "/var/lib/containers"
DATA_LABEL = "opstend-data"
# The second disk of a guest on Proxmox (scsi1) and on libvirt (virtio, serial "opstenddata").
PROXMOX_DATA_DEVICE = "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1"
LIBVIRT_DATA_SERIAL = "opstenddata"
LIBVIRT_DATA_DEVICE = f"/dev/disk/by-id/virtio-{LIBVIRT_DATA_SERIAL}"
# How the guest joins: managed (carries out, never decides), no vote, no applications
# placed there by chance (an application is put there on purpose, by its own backend).
NODE_LABELS = ("voter=no", "trust=managed", "role=guest-vm")
NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}[a-z0-9]$")


@dataclass(frozen=True)
class Image:
    """A guest image, by exactly one file whose checksum is checked before any use."""

    url: str
    digest: str  # hex
    algo: str  # the checksum Debian publishes: sha512
    file: str  # its name in the host's image storage

    def verify(self, got: str) -> bool:
        return got.lower() == self.digest.lower()


# Debian 13 "trixie" generic cloud image, build 20261217-2695, checked against the
# SHA512SUMS that cloud.debian.org publishes for that build.
DEBIAN_13 = Image(
    url=(
        "https://cloud.debian.org/images/cloud/trixie/20261217-2695/"
        "debian-13-genericcloud-amd64-20261217-2695.qcow2"
    ),
    digest=(
        "95353a3ba8480eb3560ccbb6cff82738d9d0fb066cc30fff9ce8d6978468f8cb"
        "82d5b935b8f150d3f481f33dba62be6b2236e7a79111e33569762269867a2e42"
    ),
    algo="sha512",
    file="opstend-debian-13-20261217-2695-amd64.qcow2",
)


@dataclass(frozen=True)
class Size:
    """What a guest gets. Small by default; an application's own resources raise it."""

    memory_mb: int = 1024
    cores: int = 1
    disk_gb: int = 6  # the guest's system
    data_gb: int = 8  # the application's data, its own disk


def size_for(w: Workload) -> Size:
    """The default size, raised to what the application says it needs (plus room for the
    system under it)."""
    base, r = Size(), w.resources
    return Size(
        memory_mb=max(base.memory_mb, r.memory_mb + 512),
        cores=max(base.cores, math.ceil(r.cpus)),
        disk_gb=base.disk_gb,
        data_gb=max(base.data_gb, r.storage_gb),
    )


def guest_name(w: Workload) -> str:
    """The guest's host name, which is its node's name in the fleet."""
    name = re.sub(r"[^a-z0-9-]", "-", f"vm-{w.id}".lower()).strip("-")[:32].strip("-")
    if not NAME.fullmatch(name):
        raise ValueError(tr("{name} cannot be a guest name.", name=w.id))
    return name


def user_data(
    name: str,
    host_key: str,
    host_key_public: str,
    setup_key: str,
    data_device: str,
    data_mount: str = DATA_MOUNT,
) -> str:
    """Cloud-init for the first boot: the host name, the host key OpsTend made (and no
    other), the one-off setup login, the guest agent and Podman, the data disk, and
    cloud-init turned off at the end."""
    data = {
        "hostname": name,
        "manage_etc_hosts": True,
        "ssh_deletekeys": False,
        "ssh_genkeytypes": [],
        "ssh_keys": {
            "ed25519_private": host_key.strip() + "\n",
            "ed25519_public": host_key_public,
        },
        "disable_root": True,
        "ssh_pwauth": False,
        "users": [
            {
                "name": SETUP_USER,
                "gecos": "OpsTend setup (removed after the join)",
                "sudo": "ALL=(ALL) NOPASSWD:ALL",
                "lock_passwd": True,
                "ssh_authorized_keys": [setup_key],
            }
        ],
        "package_update": True,
        # qemu-guest-agent: not in the image; it tells the hypervisor the guest's address.
        "packages": ["qemu-guest-agent", "podman", "curl", "ca-certificates"],
        "fs_setup": [
            {
                "label": DATA_LABEL,
                "filesystem": "ext4",
                "device": data_device,
                "partition": "none",
                "overwrite": False,
            }
        ],
        "mounts": [[f"LABEL={DATA_LABEL}", data_mount, "ext4", "defaults,nofail", "0", "2"]],
        "runcmd": [
            ["systemctl", "enable", "--now", "qemu-guest-agent"],
            # `--restart always` containers come back with the guest.
            ["systemctl", "enable", "podman-restart.service"],
            ["touch", "/etc/cloud/cloud-init.disabled"],
        ],
    }
    return "#cloud-config\n" + json.dumps(data, indent=1) + "\n"


class Fleet(Protocol):
    """What making a guest needs from the running OpsTend node (`RuntimeFleet`)."""

    async def on_server(
        self, server: str, request: dict[str, Any], timeout: float
    ) -> dict[str, Any]: ...

    async def first_boot(self, address: str, host_key: str, private: str) -> None: ...

    async def join(
        self, name: str, address: str, host_key: str, private: str
    ) -> dict[str, Any]: ...

    async def drop_setup_login(self, address: str, host_key: str, private: str) -> None: ...

    async def remove_node(self, node_id: str) -> None: ...

    async def cut_off(self, server: str, address: str, name: str) -> str:
        """Said where the leader has no way to the new machine and `server` has; else ""."""
        ...


@contextlib.asynccontextmanager
async def _told_after(seconds: float, sentence: str) -> AsyncIterator[None]:
    """Say `sentence` on the job's page when what runs inside takes longer than `seconds`."""

    async def later() -> None:
        await asyncio.sleep(seconds)
        await inflight.tell(sentence)

    task = asyncio.create_task(later())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


class Unreachable(Exception):
    """A server did not say what machines it has: not the same as that there are none."""


@dataclass(frozen=True)
class Machine:
    """A virtual machine a server has under the name an application's machine gets."""

    ref: int | str  # what names exactly this one: its number, or its network card
    here: bool = True  # on the server asked, not on another one of its cluster
    ours: bool = False  # made by OpsTend (libvirt: for this application and fleet)
    unfinished: bool = False  # never through its first start, so it never held data
    job: str = ""  # the job that began it, where it says
    since: float = 0.0
    disks_gb: tuple[int, ...] = ()
    mac: str = ""  # its network card: another machine under the number has another one


@dataclass(frozen=True)
class Made:
    """What `GuestBackend.make_guest` made."""

    name: str
    address: str
    node: str  # the guest's node in the fleet
    host: str  # its host in the fleet: where the application's units run
    made: dict[str, Any]  # what the hypervisor's command answered


class GuestBackend(PodmanBackend):
    """Applications as VMs, whatever the hypervisor: the Podman backend of the guest's
    node (every unit operation is inherited), plus making the guest."""

    kind: Kind = Kind.VM
    traits: Traits = Traits(own_machine=True, restarts_crashed=True)

    def why_not(self, what: Can, name: str) -> str:
        if what == Can.SEE_CALLERS:
            return tr(
                "{name} runs in a virtual machine of its own, where it does not see the "
                "address a request comes from. Where it has to see it, install it with Podman.",
                name=name,
            )
        return ""

    def __init__(self, fleet: Fleet | None) -> None:
        self._fleet = fleet

    def host_steps(self, host: Host | None) -> list[Command]:
        return []  # its containers run inside a machine of their own

    @property
    def fleet(self) -> Fleet:
        """What making a guest needs; a backend made without the running node (only to run
        the units of a guest that exists) has none."""
        if self._fleet is None:
            raise JobError(tr("This backend was made without access to the fleet."))
        return self._fleet

    async def make_guest(
        self,
        w: Workload,
        *,
        server: str,
        request: dict[str, Any],
        address: str = "",
        find_address: Callable[[dict[str, Any]], Awaitable[str]],
        log: Callable[[str], Awaitable[None] | None] | None = None,
    ) -> Made:
        """Make the guest with the hypervisor's fixed command (`request` plus the name and
        the keys made here, in memory), wait for its address (`address`, or
        `find_address`), join it to the fleet and drop the one-off setup login. A failure
        takes away what was made: the node first, then the guest."""
        from opstend.directory_vm import keypair

        name = guest_name(w)
        host_private, host_public = keypair()
        setup_private, setup_public = keypair()
        made: dict[str, Any] = {}
        node: dict[str, Any] = {}

        async def say(text: str) -> None:
            if log is not None and (done := log(text)) is not None:
                await done

        try:
            await say(tr("Creating the VM {name}", name=name))
            await inflight.tell(
                tr(
                    "Creating the virtual machine {name}. The first time, its system image "
                    "is downloaded as well.",
                    name=name,
                )
            )
            answer = await self.fleet.on_server(
                server,
                {
                    **request,
                    "action": "create",
                    "name": name,
                    "host_key": host_private,
                    "host_key_public": host_public,
                    "setup_key": setup_public,
                },
                1800,
            )
            del host_private
            if answer.get("refused"):  # nothing was made, and what is there stays
                raise JobError(exists_text(name, answer))
            made = answer
            ip = address.split("/")[0] if address else await find_address(made)
            await say(tr("The VM answers at {address}", address=ip))
            await inflight.tell(
                tr("Waiting for the first start of the VM at {address} to finish.", address=ip)
            )
            slow = tr(
                "The VM does not answer at {address} yet. Common reasons: the address does "
                "not fit this network or is not allowed there, or the first start takes "
                "longer on this server.",
                address=ip,
            )
            try:
                async with _told_after(NOTICE_S, slow):
                    await self.fleet.first_boot(ip, host_public, setup_private)
            except Exception as exc:
                if why := await self._cut_off(server, ip, w.name):
                    raise JobError(why) from exc
                raise
            await inflight.tell(tr("The virtual machine joins your servers."))
            await self.fleet.on_server(server, {"action": "finish", **_ident(made)}, 120)
            node = await self.fleet.join(name, ip, host_public, setup_private)
            await self.fleet.drop_setup_login(ip, host_public, setup_private)
        except BaseException as exc:
            clean = await inflight.to_the_end(self._undo(server, name, made, node.get("node_id")))
            # A refusal by the server took its own work back; a command that did not come
            # back may still have made the guest.
            left = not clean or (not made and not isinstance(exc, JobError))
            error: BaseException = exc
            if isinstance(exc, Exception) and not isinstance(exc, JobError):
                error = JobError(
                    tr(
                        "The VM for {name} could not be made: {reason}",
                        name=name,
                        reason=said(exc, 300),
                    )
                )
            if left and made and isinstance(error, JobError):
                still = tr("The virtual machine {name} is still on its server.", name=name)
                error = JobError(joined([error.args[0], still], " "))
            if left:
                error.left_behind = True  # type: ignore[attr-defined]
                error.left = made  # type: ignore[attr-defined]  # for whoever cleans it up
            if error is exc:
                raise
            raise error from exc
        return Made(name, ip, str(node["node_id"]), str(node["host_id"]), made)

    async def _cut_off(self, server: str, address: str, name: str) -> str:
        """`Fleet.cut_off`, which only explains a failure: it is not waited for long, and
        one that fails itself leaves the first error."""
        try:
            return await asyncio.wait_for(self.fleet.cut_off(server, address, name), REACH_CHECK_S)
        except Exception as exc:
            log.info("asking what %s reaches failed: %s", server, exc)
            return ""

    async def _undo(
        self, server: str, name: str, made: dict[str, Any], node_id: str | None
    ) -> bool:
        """Take away what was made; False when something of it could not be."""
        clean = True
        if node_id:
            try:  # the guest is removed in any case
                await self.fleet.remove_node(node_id)
            except Exception as exc:
                log.warning("removing the node %s failed: %s", node_id, exc)
                clean = False
        if made:
            try:
                request = {"action": "remove", **_ident(made), "name": name,
                           "mac": str(made.get("mac") or "")}  # fmt: skip
                await self.fleet.on_server(server, request, 300)
            except Exception as exc:
                log.warning("removing the guest failed: %s", one_line(exc))
                clean = False
        return clean


def exists_text(name: str, answer: dict[str, Any]) -> str:
    """Why no second VM of a name is made. Only an unfinished one is safe to remove."""
    vmid = answer.get("vmid")
    if answer.get("unfinished"):
        return tr(
            "A virtual machine named {name} already exists on the server (number {vmid}), and "
            "OpsTend does not make a second one. Remove it there, then install again.",
            name=name,
            vmid=vmid,
        )
    return tr(
        "A virtual machine named {name} already exists on the server (number {vmid}), and "
        "OpsTend does not make a second one. It runs and may hold data: find out what it "
        "belongs to before you remove it, or install under another name.",
        name=name,
        vmid=vmid,
    )


def _ident(made: dict[str, Any]) -> dict[str, Any]:
    """What names a guest to the hypervisor's command."""
    return {k: made[k] for k in ("vmid", "name") if k in made}
