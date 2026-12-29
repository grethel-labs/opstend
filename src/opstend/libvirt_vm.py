"""A service's own VM with libvirt/KVM on a plain Linux host (run as root: `opstend libvirt-vm`).

The VM backend of applications on a host that is not a Proxmox VE server
(`workloads.backends.libvirt_vm`). A host without KVM (or without libvirt, `qemu-img` or a
tool that makes the cloud-init disk) cannot run these and offers containers only
(`unavailable`). Input is JSON on stdin, `action`:

- `create`: download the pinned Debian image into the pool (checked against its checksum
  first), make the system disk, the data disk and the cloud-init disk, define the domain
  `opstend-<name>` and start it. Prints `{"name": …, "mac": …}`.
- `address`: the guest's IPv4 address, from its guest agent or the network's lease.
- `finish`: after the first boot, eject the cloud-init disk and delete it (it holds a
  private key).
- `backup` / `restore`: copy both disks of a stopped guest into a backup folder and back.
- `remove`: destroy a guest this command made (marked in its description) and its disks.
- `remove_unfinished`: the same, only for a guest whose first start never finished, so that
  it never held data, and that carries this application's and this fleet's mark.

Everything lives under one pool directory, `/var/lib/libvirt/images/opstend`.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Literal
from xml.sax.saxutils import escape

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from opstend.proxmox import directory_vm as shared
from opstend.workloads.backends import vm

POOL = Path("/var/lib/libvirt/images/opstend")
MARK = "made by OpsTend for a service"
PREFIX = "opstend-"
SPARE_MB = 1024
NETWORK = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.-]{0,30}$")
# Written first into a guest's folder: who made it, and for what. A folder with it and no
# finished first start is one that was only begun.
BEGUN = "begun.json"
ISO_TOOLS = ("genisoimage", "xorriso", "mkisofs")
SETUP = ("first-boot", "install", "drop-login")
Run = shared.Run


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "create",
        "address",
        "finish",
        "backup",
        "restore",
        "remove",
        "remove_unfinished",
        "look",
        "autostart",
        # The first setup of a machine that only this server reaches (#926).
        "first-boot",
        "install",
        "drop-login",
    ]
    name: str = ""  # the guest's host name; its domain is opstend-<name>
    network: str = "default"
    memory_mb: int = Field(default=vm.Size.memory_mb, ge=512, le=65536)
    cores: int = Field(default=vm.Size.cores, ge=1, le=32)
    disk_gb: int = Field(default=vm.Size.disk_gb, ge=4, le=1024)
    data_gb: int = Field(default=vm.Size.data_gb, ge=1, le=8192)
    backup: str = ""  # restore: the folder name `backup` made
    host_key: SecretStr = SecretStr("")
    host_key_public: str = ""
    setup_key: str = ""
    mac: str = ""  # remove: the network card of the guest that is meant
    address: str = ""  # first-boot, install, drop-login: the machine's, on a network here
    setup_private: SecretStr = SecretStr("")  # the one-off key that reaches it
    join: SecretStr = SecretStr("")  # install: the one-time join token
    labels: list[str] = []  # install
    app: str = Field(default="", pattern=r"^[a-z0-9-]{0,40}$")
    fleet: str = Field(default="", pattern=r"^[A-Fa-f0-9:]{0,100}$")
    job: str = Field(default="", pattern=r"^[A-Za-z0-9_-]{0,64}$")  # create: who began it
    start: bool = True  # autostart: whether the guest starts with its server

    @field_validator("labels")
    @classmethod
    def _labels(cls, value: list[str]) -> list[str]:
        if not all(re.fullmatch(r"[a-z-]{1,32}=[a-z-]{1,32}", one) for one in value):
            raise ValueError("not a node label")
        return value

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if v and not vm.NAME.fullmatch(v):
            raise ValueError("not a host name")
        return v

    @field_validator("network")
    @classmethod
    def _network(cls, v: str) -> str:
        if not NETWORK.fullmatch(v):
            raise ValueError("not a network name")
        return v

    @field_validator("backup")
    @classmethod
    def _backup(cls, v: str) -> str:
        if v and not re.fullmatch(r"[a-z0-9-]{1,40}-\d{8}T\d{6}", v):
            raise ValueError("not a backup name")
        return v

    @field_validator("host_key_public", "setup_key")
    @classmethod
    def _public(cls, v: str) -> str:
        v = " ".join(v.split()[:2])
        if v and not shared.ED25519_PUBLIC.fullmatch(v):
            raise ValueError("not a public ed25519 key")
        return v

    def checked(self) -> Request:
        if not self.name:
            raise ValueError(f"{self.action} needs name")
        if self.action == "create":
            missing = [n for n in ("host_key_public", "setup_key") if not getattr(self, n)]
            if missing or not self.host_key.get_secret_value():
                raise ValueError("create needs " + ", ".join(missing or ["host_key"]))
        if self.action == "remove_unfinished":
            missing = [n for n in ("app", "fleet", "mac") if not getattr(self, n)]
            if missing:
                raise ValueError("remove_unfinished needs " + ", ".join(missing))
        if self.action == "restore" and not self.backup:
            raise ValueError("restore needs backup")
        if self.action in SETUP:
            missing = [n for n in ("address", "host_key_public") if not getattr(self, n)]
            if not self.setup_private.get_secret_value():
                missing.append("setup_private")
            if self.action == "install" and not self.join.get_secret_value():
                missing.append("join")
            if missing:
                raise ValueError(f"{self.action} needs " + ", ".join(missing))
        return self

    @property
    def domain(self) -> str:
        return PREFIX + self.name


def unavailable(run: Run, kvm: Callable[[], bool] = lambda: Path("/dev/kvm").exists()) -> str:
    """Why this host cannot run a service as a VM, in plain words; "" when it can."""
    if not kvm():
        return "this machine has no KVM (hardware virtualisation)"
    for tool in ("virsh", "qemu-img"):
        if not shutil.which(tool):
            return f"{tool} is not installed"
    if not any(shutil.which(t) for t in ISO_TOOLS):
        return "no tool to make the cloud-init disk (genisoimage or xorriso) is installed"
    try:
        run(["virsh", "--version"])
    except (OSError, subprocess.CalledProcessError):
        return "libvirt does not answer"
    return ""


def description(req: Request) -> str:
    """The mark, and which application of which fleet the machine was made for."""
    more = [f"application {req.app}"] if req.app else []
    return "; ".join([MARK, *more, *([f"fleet {req.fleet}"] if req.fleet else [])])


def marks(text: str) -> tuple[str, str]:
    """The application and the fleet a description names; "" where it names none."""
    said = dict(part.strip().split(" ", 1) for part in text.split(";")[1:] if " " in part.strip())
    return said.get("application", ""), said.get("fleet", "")


def user_data(req: Request) -> str:
    return vm.user_data(
        req.name,
        req.host_key.get_secret_value(),
        req.host_key_public,
        req.setup_key,
        vm.LIBVIRT_DATA_DEVICE,
    )


def domain_xml(req: Request, mac: str, root: Path, data: Path, seed: Path) -> str:
    """The domain: q35, KVM, virtio disks (the data disk has a fixed serial), the network
    by name, a graphics card (without one Debian's boot loader restarts for ever), a serial
    console and the guest agent channel."""
    q = escape
    return f"""<domain type='kvm'>
  <name>{q(req.domain)}</name>
  <description>{q(description(req))}</description>
  <memory unit='MiB'>{req.memory_mb}</memory>
  <vcpu>{req.cores}</vcpu>
  <os><type arch='x86_64' machine='q35'>hvm</type><boot dev='hd'/></os>
  <features><acpi/><apic/></features>
  <cpu mode='host-passthrough'/>
  <on_reboot>restart</on_reboot>
  <devices>
    <disk type='file' device='disk'>
      <driver name='qemu' type='qcow2'/><source file='{q(str(root))}'/>
      <target dev='vda' bus='virtio'/>
    </disk>
    <disk type='file' device='disk'>
      <driver name='qemu' type='qcow2'/><source file='{q(str(data))}'/>
      <target dev='vdb' bus='virtio'/><serial>{vm.LIBVIRT_DATA_SERIAL}</serial>
    </disk>
    <disk type='file' device='cdrom'>
      <driver name='qemu' type='raw'/><source file='{q(str(seed))}'/>
      <target dev='sda' bus='sata'/><readonly/>
    </disk>
    <interface type='network'>
      <mac address='{mac}'/><source network='{q(req.network)}'/><model type='virtio'/>
    </interface>
    <video><model type='virtio'/></video>
    <serial type='pty'/><console type='pty'/>
    <channel type='unix'>
      <target type='virtio' name='org.qemu.guest_agent.0'/>
    </channel>
    <rng model='virtio'><backend model='random'>/dev/urandom</backend></rng>
  </devices>
</domain>
"""


def new_mac() -> str:
    """A locally administered MAC address (52:54:00 is libvirt's own prefix)."""
    return "52:54:00:" + ":".join(f"{b:02x}" for b in os.urandom(3))


def _folder(req: Request) -> Path:
    return POOL / req.name


def is_ours(run: Run, domain: str) -> bool:
    try:
        return MARK in run(["virsh", "desc", domain])
    except subprocess.CalledProcessError:
        return False


def _seed(req: Request, folder: Path, run: Run) -> Path:
    """The cloud-init disk. It holds a private key: mode 0600, made in a private folder."""
    tool = next(t for t in ISO_TOOLS if shutil.which(t))
    with tempfile.TemporaryDirectory(prefix="opstend-seed-", dir=folder) as work:
        shared._write_secret(Path(work) / "user-data", user_data(req))
        shared._write_secret(
            Path(work) / "meta-data", f"instance-id: {req.domain}\nlocal-hostname: {req.name}\n"
        )
        seed = folder / "seed.iso"
        argv = ["xorriso", "-as", "mkisofs"] if tool == "xorriso" else [tool]
        run([*argv, "-output", str(seed), "-volid", "cidata", "-joliet", "-rock", work])
    seed.chmod(0o600)
    return seed


@contextlib.contextmanager
def _one_of(name: str) -> Iterator[None]:
    """Held while a guest of this name is made or cleared away, so that the second waits
    and then sees what the first one left."""
    POOL.mkdir(parents=True, exist_ok=True)
    fd = os.open(POOL / f".{name}.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def create(req: Request, run: Run, read_meminfo: Callable[[], str]) -> dict[str, Any]:
    if reason := unavailable(run):
        raise RuntimeError(reason)
    if is_ours(run, req.domain) or _folder(req).exists():
        raise RuntimeError(f"a guest named {req.name} exists already")
    if shared.available_mb(read_meminfo) < req.memory_mb + SPARE_MB:
        raise RuntimeError(f"this machine has less than {req.memory_mb + SPARE_MB} MB memory free")
    image = vm.DEBIAN_13
    shared.ensure_image(
        run, POOL, url=image.url, digest=image.digest, file=image.file, algo=image.algo
    )
    folder = _folder(req)
    folder.mkdir(parents=True, mode=0o700)
    # QEMU runs as a user of its own and has to get through to the disks (#910). It may
    # pass, not list: whatever the umask of the service, and also in a pool made before.
    for passed in (POOL, folder):
        passed.chmod(0o711)
    root, data = folder / "root.qcow2", folder / "data.qcow2"
    mac = new_mac()
    try:
        shared._write_secret(folder / BEGUN, json.dumps({
            "app": req.app, "fleet": req.fleet, "job": req.job, "mac": mac,
            "at": time.time(), "disk_gb": req.disk_gb, "data_gb": req.data_gb,
        }))  # fmt: skip
        run(["qemu-img", "convert", "-O", "qcow2", str(POOL / "import" / image.file), str(root)])
        run(["qemu-img", "resize", str(root), f"{req.disk_gb}G"])
        run(["qemu-img", "create", "-f", "qcow2", str(data), f"{req.data_gb}G"])
        seed = _seed(req, folder, run)
        xml = folder / "domain.xml"
        xml.write_text(domain_xml(req, mac, root, data, seed))
        run(["virsh", "define", str(xml)])
        run(["virsh", "autostart", req.domain])
        # Without its network the guest does not start after the host did.
        with contextlib.suppress(subprocess.CalledProcessError):
            run(["virsh", "net-autostart", req.network])
        with contextlib.suppress(subprocess.CalledProcessError):  # it may run already
            run(["virsh", "net-start", req.network])
        run(["virsh", "start", req.domain])
    except BaseException:
        _destroy(run, req)
        raise
    return {"name": req.name, "domain": req.domain, "mac": mac}


def _destroy(run: Run, req: Request) -> None:
    with contextlib.suppress(Exception):
        if is_ours(run, req.domain):
            with contextlib.suppress(subprocess.CalledProcessError):
                run(["virsh", "destroy", req.domain])
            run(["virsh", "undefine", "--nvram", req.domain])
    shutil.rmtree(_folder(req), ignore_errors=True)


def parse_domifaddr(text: str) -> str:
    """The first IPv4 address of `virsh domifaddr` (without its prefix)."""
    for line in text.splitlines():
        found = re.search(r"\bipv4\s+(\d+\.\d+\.\d+\.\d+)/\d+", line)
        if found and not found.group(1).startswith(("127.", "169.254.")):
            return found.group(1)
    return ""


def address(req: Request, run: Run) -> dict[str, Any]:
    if not is_ours(run, req.domain):
        raise RuntimeError(f"{req.domain} was not made by OpsTend for a service")
    for source in ("agent", "lease"):
        try:
            found = parse_domifaddr(run(["virsh", "domifaddr", req.domain, "--source", source]))
        except subprocess.CalledProcessError:
            continue
        if found:
            return {"name": req.name, "address": found}
    return {"name": req.name, "address": ""}


def finish(req: Request, run: Run) -> dict[str, Any]:
    if not is_ours(run, req.domain):
        raise RuntimeError(f"{req.domain} was not made by OpsTend for a service")
    seed = _folder(req) / "seed.iso"
    _note_finished(req)  # before the start disk goes: from here on it may hold data
    with contextlib.suppress(subprocess.CalledProcessError):
        run(["virsh", "change-media", req.domain, "sda", "--eject", "--force", "--config"])
    seed.unlink(missing_ok=True)
    _reserve(req, run)
    return {"name": req.name}


def _reserved(req: Request, run: Run, mac: str) -> str | None:
    """The address the network's DHCP keeps for this card; "" none yet, None where the
    network gives out no addresses."""
    text = run(["virsh", "net-dumpxml", req.network])
    if "<dhcp>" not in text:
        return None
    for entry in re.findall(r"<host\b[^>]*>", text):
        if mac in entry.lower() and (found := re.search(r"ip=['\"]([0-9.]+)['\"]", entry)):
            return found.group(1)
    return ""


def _net_update(req: Request, run: Run, verb: str, mac: str, ip: str) -> None:
    host = f"<host mac='{mac}' ip='{ip}'/>"
    run(["virsh", "net-update", req.network, verb, "ip-dhcp-host", host, "--live", "--config"])


def _reserve(req: Request, run: Run) -> None:
    """Keep the guest's address for its network card: what passes its ports on, and the
    fleet, stay right after a restart. Best effort; a network that cannot do it still
    runs the guest."""
    with contextlib.suppress(subprocess.CalledProcessError):
        mac = _card(req, run)
        ip = address(req, run)["address"]
        if mac and ip and _reserved(req, run, mac) == "":
            _net_update(req, run, "add-last", mac, ip)


def _release(req: Request, run: Run, mac: str) -> None:
    """Give back the reservation of the guest that is removed, no other one."""
    with contextlib.suppress(subprocess.CalledProcessError):
        if mac and (ip := _reserved(req, run, mac)):
            _net_update(req, run, "delete", mac, ip)


def _stopped(run: Run, req: Request) -> None:
    if not is_ours(run, req.domain):
        raise RuntimeError(f"{req.domain} was not made by OpsTend for a service")
    if run(["virsh", "domstate", req.domain]).strip() != "shut off":
        raise RuntimeError("the guest must be stopped first")


def backup(req: Request, run: Run) -> dict[str, Any]:
    """Both disks, copied (and compressed) while the guest is off, into the guest's folder."""
    _stopped(run, req)
    name = f"{req.name}-{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}"
    target = _folder(req) / "backups" / name
    target.mkdir(parents=True, mode=0o700)
    for disk in ("root", "data"):
        run(["qemu-img", "convert", "-O", "qcow2", "-c", str(_folder(req) / f"{disk}.qcow2"),
             str(target / f"{disk}.qcow2")])  # fmt: skip
    return {"name": req.name, "backup": name}


def restore(req: Request, run: Run) -> dict[str, Any]:
    _stopped(run, req)
    source = _folder(req) / "backups" / req.backup
    if not (source / "data.qcow2").is_file():
        raise RuntimeError("there is no such backup")
    for disk in ("root", "data"):
        run(["qemu-img", "convert", "-O", "qcow2", str(source / f"{disk}.qcow2"),
             str(_folder(req) / f"{disk}.qcow2")])  # fmt: skip
    return {"name": req.name}


def _listed(req: Request, run: Run) -> bool:
    """`virsh list` fails where libvirt does not answer, which therefore never reads as
    "gone"."""
    return req.domain in run(["virsh", "list", "--all", "--name"]).split()


def _card(req: Request, run: Run) -> str:
    text = run(["virsh", "domiflist", req.domain]).lower()
    found = re.search(r"([0-9a-f]{2}(?::[0-9a-f]{2}){5})", text)
    return found.group(1) if found else ""


def _begun(req: Request) -> dict[str, Any]:
    """The note of the creation of this guest; empty for one made before there was any."""
    try:
        said = json.loads((_folder(req) / BEGUN).read_text())
    except (OSError, ValueError):
        return {}
    return said if isinstance(said, dict) else {}


def _synced(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _note_finished(req: Request) -> None:
    """Keep in the note of its creation that the first start of the guest is over. It is on
    the disk before this returns, so whatever goes missing later, the guest is never taken
    for one that was only begun. A guest without a note never is."""
    if not (note := _begun(req)):
        return
    folder = _folder(req)
    new = folder / f"{BEGUN}.new"
    shared._write_secret(new, json.dumps({**note, "finished": time.time()}))
    _synced(new)
    new.replace(folder / BEGUN)
    _synced(folder)  # and its new name


def _unfinished(req: Request, listed: bool) -> bool:
    """Whether the guest certainly never held data. `finish` notes that the first start is
    over before the machine joins the fleet and gets an application. Without that note it
    still has its start disk, or it never got as far as being defined. Anything else does
    not say, and such a guest is only named."""
    folder = _folder(req)
    if _begun(req).get("finished"):
        return False
    return (folder / "seed.iso").exists() or not (listed or (folder / "domain.xml").exists())


def look(req: Request, run: Run) -> dict[str, Any]:
    """What has this name: asked before a guest is removed for good, and after its
    creation was cut off."""
    listed, begun = _listed(req, run), _begun(req)
    if not listed and not begun:
        return {"exists": False}
    said = run(["virsh", "desc", req.domain]).strip() if listed else ""
    ours = is_ours(run, req.domain) if listed else True
    named = dict(zip(("app", "fleet"), marks(said), strict=True))
    more: dict[str, Any] = {}
    if begun and ours:
        named = {k: named.get(k) or str(begun.get(k) or "") for k in ("app", "fleet")}
        more = {k: begun[k] for k in ("job", "at", "disk_gb", "data_gb") if begun.get(k)}
        more["unfinished"] = _unfinished(req, listed)
    return {
        "exists": True,
        "ours": ours,
        "name": req.name,
        "mac": _card(req, run) if listed else str(begun.get("mac") or ""),
        # Only a machine that names them: an older one says nothing about either.
        **{k: v for k, v in named.items() if v},
        **more,
    }


def remove_unfinished(req: Request, run: Run) -> dict[str, Any]:
    """Remove a guest that was only begun. Everything that says so is looked at again
    here, under the lock its creation holds."""
    with _one_of(req.name):
        there = look(req, run)
        if not there["exists"] and not _folder(req).exists():
            return {"name": req.name, "removed": True}
        if not (
            there.get("unfinished")
            and there.get("app") == req.app
            and there.get("fleet") == req.fleet
            and str(there.get("mac") or "").lower() == req.mac.lower()
            and not (_folder(req) / "backups").exists()
        ):
            raise RuntimeError(f"{req.domain} is not an unfinished VM of {req.app}: not removed")
        _release(req, run, req.mac.lower())
        _destroy(run, req)
        if _listed(req, run) or _folder(req).exists():
            raise RuntimeError(f"{req.domain} is still there after removing it")
    return {"name": req.name, "removed": True}


def autostart(req: Request, run: Run) -> dict[str, Any]:
    """A machine that is kept switched off does not start with its server again."""
    if not is_ours(run, req.domain):
        raise RuntimeError(f"{req.domain} was not made by OpsTend for a service")
    run(["virsh", "autostart", *([] if req.start else ["--disable"]), req.domain])
    return {"name": req.name, "autostart": req.start}


def remove(req: Request, run: Run) -> dict[str, Any]:
    """Destroy the guest of this name, unless its network card says it is another one; it
    is a success only when it is gone (`_destroy` also serves the clean-up of a half-made
    guest, where nothing may fail)."""
    if req.mac and _listed(req, run) and _card(req, run) != req.mac.lower():
        return {"name": req.name, "removed": True}
    if is_ours(run, req.domain):
        _release(req, run, _card(req, run))
    elif req.mac:
        _release(req, run, req.mac.lower())
    _destroy(run, req)
    if _listed(req, run) and is_ours(run, req.domain):
        raise RuntimeError(f"{req.domain} is still there after removing it")
    return {"name": req.name, "removed": True}


async def _connect(address: str, host_key: str, user: str, *, private_key: str) -> Any:
    from opstend.onboarding.ssh import Session

    return await Session.connect(address, host_key, user, private_key=private_key)


def _package() -> tuple[str, bytes, bytes]:
    from opstend.onboarding.linux import own_package

    return own_package()


async def _install(req: Request) -> None:
    """Copy this server's own version of OpsTend into the machine and join it. The token
    travels on standard input from here to there."""
    from opstend.onboarding import linux

    session = await _connect(
        req.address, req.host_key_public, vm.SETUP_USER,
        private_key=req.setup_private.get_secret_value(),
    )  # fmt: skip
    work = ""
    try:
        work, wheel = await linux._upload_package(session, _package)
        labels = [part for label in req.labels for part in ("--label", label)]
        await linux._install(
            session, work, wheel, "--name", req.name, "--address", req.address, *labels,
            join=req.join.get_secret_value(),
        )  # fmt: skip
    finally:
        if work:
            with contextlib.suppress(Exception):
                await session.run(f"rm -rf {shlex.quote(work)}", root=True, check=False)
        await session.close()


def _set_up(req: Request, run: Run) -> dict[str, Any]:
    from opstend import directory_vm
    from opstend.workloads.host_forward import _on_libvirt

    _on_libvirt(run, req.address)  # the key and the token go nowhere else
    if req.action == "install":
        asyncio.run(_install(req))
    else:
        first = req.action == "first-boot"
        step = directory_vm.first_boot if first else directory_vm.drop_setup_login
        key = req.setup_private.get_secret_value()
        asyncio.run(step(req.address, req.host_key_public, key))
    return {"name": req.name}


def handle(
    req: Request,
    run: Run = shared._run,
    read_meminfo: Callable[[], str] = shared._meminfo,
) -> dict[str, Any]:
    req = req.checked()
    if req.action == "create":
        with _one_of(req.name):
            return create(req, run, read_meminfo)
    if req.action == "remove_unfinished":
        return remove_unfinished(req, run)
    if req.action in SETUP:
        return _set_up(req, run)
    handler = {
        "address": address, "finish": finish, "backup": backup, "restore": restore,
        "remove": remove, "look": look, "autostart": autostart,
    }[req.action]  # fmt: skip
    return handler(req, run)


def cli() -> int:
    try:
        req = Request.model_validate_json(sys.stdin.read())
    except ValidationError as exc:
        fields = sorted({".".join(map(str, e["loc"])) for e in exc.errors()})
        print("invalid request: " + ", ".join(fields), file=sys.stderr)
        return 2
    started = time.monotonic()
    try:
        out = handle(req)
    except subprocess.CalledProcessError as exc:
        print(str(exc.stderr or exc).strip()[-300:], file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(str(exc).strip()[-300:], file=sys.stderr)
        return 1
    out["seconds"] = round(time.monotonic() - started)
    print(json.dumps(out))
    return 0
