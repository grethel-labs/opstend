"""A service's own VM on a Proxmox VE server (run as root: `opstend guest-vm`).

The VM backend of applications (`workloads.backends.proxmox_vm`). Everything that only
root can do is here, validated, and nothing else: downloading the pinned Debian image into
the `import` storage (checked against its checksum first), writing the cloud-init snippet
and creating the VM from it with `qm`. Starting, stopping, backing up and the address are
done through the Proxmox API (`adapters.proxmox`). Input is JSON on stdin, `action`:

- `create`: make and start a VM with a system disk and a second disk for the data.
  Prints `{"vmid": …, "mac": …, "storage": …}`, or `{"refused": "exists", "vmid": …,
  "unfinished": …}` when a VM of the name is left unfinished or runs on this server (#966).
- `remove_unfinished`: destroy such a left-over VM before installing again; never one that
  finished its first start, so never one that held an application's data.
- `finish`: after the first boot, take the snippet away (it holds a private key).
- `remove`: stop and destroy a VM this command made (tag `opstend-vm`), with the snippet.

The snippet lives in the `snippets` storage with mode 0600, only until `finish`.
"""

from __future__ import annotations

import contextlib
import fcntl
import ipaddress
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from opstend.proxmox import directory_vm as shared
from opstend.workloads.backends import vm

TAG = "opstend-vm"
Run = shared.Run
# A VM id range an operator may keep these VMs in (the lab does).
MIN_ID = 100
LOCKS = Path("/run/opstend-guest-vm")  # one VM of a name at a time


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["create", "finish", "remove", "remove_unfinished", "look", "check_address"]
    vmid: int | None = Field(default=None, ge=MIN_ID)
    name: str = ""
    bridge: str = Field(default="", max_length=15)
    address: str = ""  # with its prefix; empty: the network's DHCP gives one
    gateway: str = ""
    nameservers: list[str] = Field(default_factory=list, max_length=3)
    storage: str = Field(default="", max_length=64)  # "" = chosen here
    memory_mb: int = Field(default=vm.Size.memory_mb, ge=512, le=65536)
    cores: int = Field(default=vm.Size.cores, ge=1, le=32)
    disk_gb: int = Field(default=vm.Size.disk_gb, ge=4, le=1024)
    data_gb: int = Field(default=vm.Size.data_gb, ge=1, le=8192)
    id_from: int = Field(default=0, ge=0)  # keep the VM in this id range (0: any free id)
    id_to: int = Field(default=0, ge=0)
    host_key: SecretStr = SecretStr("")
    host_key_public: str = ""
    setup_key: str = ""
    mac: str = ""  # remove: the network card of the VM that is meant
    # create: which application of which fleet the VM is made for, kept in its description;
    # remove_unfinished: whose it has to be.
    app: str = Field(default="", pattern=r"^[a-z0-9-]{0,40}$")
    fleet: str = Field(default="", pattern=r"^[A-Fa-f0-9:]{0,100}$")
    # create: the job that asks, noted on the VM so that a later leader knows its own (#966)
    job: str = Field(default="", pattern=r"^[A-Za-z0-9._:-]{0,64}$")
    # Where the data disk is mounted: Podman's folder for an application, or the data folder
    # of OpsTend's own core.
    data_mount: Literal["/var/lib/containers", "/var/lib/opstend"] = "/var/lib/containers"

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if v and not vm.NAME.fullmatch(v):
            raise ValueError("not a host name")
        return v

    @field_validator("bridge")
    @classmethod
    def _bridge(cls, v: str) -> str:
        if v and not shared.BRIDGE.fullmatch(v):
            raise ValueError("not a bridge name")
        return v

    @field_validator("storage")
    @classmethod
    def _storage(cls, v: str) -> str:
        if v and not shared.STORAGE.fullmatch(v):
            raise ValueError("not a storage name")
        return v

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        if v:
            iface = ipaddress.IPv4Interface(v)
            if not iface.ip.is_private or iface.network.prefixlen > 30:
                raise ValueError("not a private address with its prefix")
            v = str(iface)
        return v

    @field_validator("gateway")
    @classmethod
    def _gateway(cls, v: str) -> str:
        return str(ipaddress.IPv4Address(v)) if v else v

    @field_validator("nameservers")
    @classmethod
    def _nameservers(cls, v: list[str]) -> list[str]:
        return [str(ipaddress.IPv4Address(s)) for s in v]

    @field_validator("host_key_public", "setup_key")
    @classmethod
    def _public(cls, v: str) -> str:
        v = " ".join(v.split()[:2])
        if v and not shared.ED25519_PUBLIC.fullmatch(v):
            raise ValueError("not a public ed25519 key")
        return v

    def checked(self) -> Request:
        if self.action == "create":
            missing = [n for n in ("name", "bridge", "host_key_public", "setup_key")
                       if not getattr(self, n)]  # fmt: skip
            if missing or not self.host_key.get_secret_value():
                raise ValueError("create needs " + ", ".join(missing or ["host_key"]))
            if bool(self.address) != bool(self.gateway):
                raise ValueError("an address and a gateway go together")
            if self.address and (
                ipaddress.IPv4Address(self.gateway)
                not in ipaddress.IPv4Interface(self.address).network
            ):
                raise ValueError("the gateway is not in the address's network")
            if self.id_to < self.id_from:
                raise ValueError("the id range is empty")
            if self.id_from and self.id_from < MIN_ID:
                raise ValueError("the id range starts too low")
        elif self.action == "check_address":
            if not (self.address and self.bridge):
                raise ValueError("check_address needs an address and a bridge")
        elif self.action == "remove_unfinished" and not self.name:
            raise ValueError("remove_unfinished needs name")
        elif self.vmid is None:
            raise ValueError(f"{self.action} needs vmid")
        return self


def user_data(req: Request) -> str:
    return vm.user_data(
        req.name,
        req.host_key.get_secret_value(),
        req.host_key_public,
        req.setup_key,
        vm.PROXMOX_DATA_DEVICE,
        req.data_mount,
    )


def snippet_path(folder: Path, vmid: int) -> Path:
    return folder / "snippets" / f"opstend-vm-{vmid}.yaml"


def _tagged(run: Run) -> list[dict[str, Any]]:
    """The VMs OpsTend made, anywhere in the Proxmox cluster."""
    found = shared._json(run, ["pvesh", "get", "/cluster/resources", "--type", "vm"]) or []
    return [r for r in found if TAG in str(r.get("tags") or "").split(";")]


def ours(run: Run) -> set[int]:
    return {int(r["vmid"]) for r in _tagged(run)}


def next_id(req: Request, run: Run) -> int:
    if req.id_from:
        return shared.free_vmid(run, req.id_from, req.id_to)
    return int(str(run(["pvesh", "get", "/cluster/nextid"])).strip().strip('"'))


def _config(run: Run, vmid: int, node: str = "") -> dict[str, Any]:
    node = node or run(["hostname"]).strip()
    return dict(shared._json(run, ["pvesh", "get", f"/nodes/{node}/qemu/{vmid}/config"]) or {})


def _mac(config: dict[str, Any]) -> str:
    found = re.search(r"([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})", str(config.get("net0") or ""))
    return found.group(1).lower() if found else ""


def mac_of(run: Run, vmid: int, node: str = "") -> str:
    return _mac(_config(run, vmid, node))


DESCRIPTION = "A service's own VM, made and run by OpsTend."


def description(req: Request) -> str:
    more = [f"application {req.app}"] if req.app else []
    said = "; ".join([DESCRIPTION, *more, *([f"fleet {req.fleet}"] if req.fleet else [])])
    return f"{said}\nJob: {req.job}" if req.job else said


def create(req: Request, run: Run, read_meminfo: Callable[[], str],
           read_resolv: Callable[[], str],
           refuse: Callable[[], dict[str, Any] | None] = lambda: None) -> dict[str, Any]:  # fmt: skip
    nameservers = req.nameservers or (shared.host_resolvers(read_resolv) if req.address else [])
    if req.address and not nameservers:
        raise RuntimeError("this server has no name server the VM could use; name one")
    if shared.available_mb(read_meminfo) < req.memory_mb + shared.SPARE_MB:
        raise RuntimeError(f"this server has less than {req.memory_mb + shared.SPARE_MB} MB free")
    if refused := refuse():
        return refused
    files, folder = shared.files_storage(run)
    disks = shared.disk_storage(run, req.storage, req.disk_gb + req.data_gb)
    as_file = shared.disk_format(run, disks)
    image = vm.DEBIAN_13
    shared.ensure_image(
        run, folder, url=image.url, digest=image.digest, file=image.file, algo=image.algo
    )
    vmid = next_id(req, run)
    snippet = snippet_path(folder, vmid)
    shared._write_secret(snippet, user_data(req))
    network = f"ip={req.address},gw={req.gateway}" if req.address else "ip=dhcp"
    try:
        run([
            "qm", "create", str(vmid), "--name", req.name, "--tags", TAG,
            "--description", description(req),
            "--memory", str(req.memory_mb), "--cores", str(req.cores), "--cpu", "host",
            "--machine", "q35", "--bios", "ovmf",
            "--efidisk0", f"{disks}:1,efitype=4m,pre-enrolled-keys=0{as_file}",
            "--scsihw", "virtio-scsi-pci",
            "--scsi0", f"{disks}:0,import-from={files}:import/{image.file}{as_file}",
            "--scsi1", f"{disks}:{req.data_gb}{as_file}",
            "--boot", "order=scsi0", "--ide2", f"{disks}:cloudinit",
            "--serial0", "socket", "--agent", "1", "--onboot", "1",
            "--net0", f"virtio,bridge={req.bridge}",
            "--ipconfig0", network,
            *(["--nameserver", " ".join(nameservers)] if nameservers else []),
            "--cicustom", f"user={files}:snippets/{snippet.name}",
        ])  # fmt: skip
        run(["qm", "resize", str(vmid), "scsi0", f"{req.disk_gb}G"])
        run(["qm", "start", str(vmid)])
    except BaseException:
        snippet.unlink(missing_ok=True)
        with contextlib.suppress(Exception):
            if vmid in ours(run):
                shared._destroy(run, vmid)
        raise
    return {"vmid": vmid, "mac": mac_of(run, vmid), "storage": disks}


def finish(req: Request, run: Run) -> dict[str, Any]:
    vmid = int(req.vmid or 0)
    if vmid not in ours(run):
        raise RuntimeError(f"VM {vmid} was not made by OpsTend for a service")
    node = run(["hostname"]).strip()
    config = shared._json(run, ["pvesh", "get", f"/nodes/{node}/qemu/{vmid}/config"]) or {}
    if config.get("cicustom"):
        run(["qm", "set", str(vmid), "--delete", "cicustom"])
    _, folder = shared.files_storage(run)
    snippet_path(folder, vmid).unlink(missing_ok=True)
    return {"vmid": vmid}


def _marks(config: dict[str, Any]) -> dict[str, str]:
    """Which application of which fleet the VM's description names (an older VM: neither)."""
    first = unquote(str(config.get("description") or "")).split("\n")[0]
    said = dict(part.strip().split(" ", 1) for part in first.split(";")[1:] if " " in part.strip())
    named = (("application", "app"), ("fleet", "fleet"))
    return {key: said[word] for word, key in named if word in said}


def _holder(run: Run, vmid: int) -> dict[str, Any] | None:
    """The VM or container that has this number now."""
    found = shared._json(run, ["pvesh", "get", "/cluster/resources", "--type", "vm"]) or []
    return next((r for r in found if int(r["vmid"]) == vmid), None)


def look(req: Request, run: Run) -> dict[str, Any]:
    """What has this number: asked before a VM is removed for good. Also where it is and
    whether it is protected: either would stop `qm destroy` after the data is gone."""
    vmid = int(req.vmid or 0)
    by_name = not vmid and bool(req.name)
    if by_name:  # asked by name: one of the machines OpsTend made
        made = ours(run)
        found = shared._json(run, ["pvesh", "get", "/cluster/resources", "--type", "vm"]) or []
        vmid = next(
            (int(r["vmid"]) for r in found if r.get("name") == req.name and int(r["vmid"]) in made),
            0,
        )
    held = _holder(run, vmid) if vmid else None
    if held is None:
        return {"exists": False}
    node = str(held.get("node") or "")
    config = _config(run, vmid, node) if held.get("type") != "lxc" else {}
    return {
        "exists": True,
        **({"vmid": vmid, "pve_node": node} if by_name else {}),
        **_marks(config),
        "ours": TAG in str(held.get("tags") or "").split(";"),
        "name": str(held.get("name") or ""),
        "mac": _mac(config),
        "node": node,
        "here": run(["hostname"]).strip(),
        "protected": bool(int(config.get("protection") or 0)),
    }


def _is_the_guest(req: Request, run: Run) -> bool:
    """Whether the number still holds the VM `req` means: one OpsTend made, known by its
    network card, and by its name where no card is recorded."""
    vmid = int(req.vmid or 0)
    if vmid not in ours(run):
        return False
    if req.mac:
        held = _holder(run, vmid) or {}
        return mac_of(run, vmid, str(held.get("node") or "")) == req.mac.lower()
    return not req.name or (_holder(run, vmid) or {}).get("name") == req.name


def remove(req: Request, run: Run) -> dict[str, Any]:
    vmid = int(req.vmid or 0)
    if _is_the_guest(req, run):
        shared._destroy(run, vmid)
        if _is_the_guest(req, run):
            raise RuntimeError(f"VM {vmid} is still there after removing it")
    if _holder(run, vmid) is None:  # the start file of another VM under the number stays
        _, folder = shared.files_storage(run)
        snippet_path(folder, vmid).unlink(missing_ok=True)
    return {"vmid": vmid, "removed": True}


@contextlib.contextmanager
def _one_of(name: str) -> Iterator[None]:
    """Held while a VM of this name is made or cleared away, so that a second job waits
    and then sees what the first one left."""
    LOCKS.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(LOCKS / f"{name}.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _same_name(name: str, run: Run) -> list[dict[str, Any]]:
    """The VMs OpsTend made that carry this name, anywhere in the Proxmox cluster."""
    return [r for r in _tagged(run) if r.get("name") == name]


def _unfinished(run: Run, held: dict[str, Any]) -> bool:
    """`finish` takes the start file away before the machine joins the fleet and gets an
    application, so one that still has it never held any data."""
    return bool(_config(run, int(held["vmid"]), str(held.get("node") or "")).get("cicustom"))


def create_one(req: Request, run: Run, read_meminfo: Callable[[], str],
               read_resolv: Callable[[], str]) -> dict[str, Any]:  # fmt: skip
    """`create`, unless that would be a second VM of an application (#966). One that was
    kept stopped, or runs on another server while the application moves here, stays."""

    def second() -> dict[str, Any] | None:
        if held := _same_name(req.name, run):
            here = run(["hostname"]).strip()
            found = [(int(r["vmid"]), _unfinished(run, r), r) for r in held]
            # A finished one is named first: it may hold data, and the advice differs.
            for vmid, unfinished, r in sorted(found, key=lambda x: x[1]):
                if unfinished or (r.get("node") == here and r.get("status") == "running"):
                    return {"refused": "exists", "vmid": vmid, "unfinished": unfinished}
        return None

    with _one_of(req.name):
        return create(req, run, read_meminfo, read_resolv, second)


def _is_whose(req: Request, marks: dict[str, str]) -> bool:
    """Not another application's or another fleet's. An older VM names neither, and an older
    leader asks for neither."""
    return all(
        not wanted or marks.get(key, wanted) == wanted
        for key, wanted in (("app", req.app), ("fleet", req.fleet))
    )


def remove_unfinished(req: Request, run: Run) -> dict[str, Any]:
    vmid = int(req.vmid or 0)
    with _one_of(req.name):
        if _holder(run, vmid) is None:
            return {"vmid": vmid, "removed": True}
        held = next((r for r in _same_name(req.name, run) if int(r["vmid"]) == vmid), None)
        if (
            held is None
            or held.get("node") != run(["hostname"]).strip()
            or not _unfinished(run, held)
            or not _is_whose(req, _marks(_config(run, vmid)))
        ):
            raise RuntimeError(f"VM {vmid} is not an unfinished VM of {req.name}: not removed")
        return remove(req.model_copy(update={"mac": ""}), run)


class _Server:
    """This server, as `core_guest`'s checks of an address look at it."""

    def __init__(self, run: Run) -> None:
        self._run, self.pve = run, shared.PVE

    def run(self, argv: list[str], check: bool = True) -> str:
        try:
            return self._run(argv)
        except subprocess.CalledProcessError as exc:  # a ping nobody answers
            if check:
                raise
            return str(exc.stdout or "")


def check_address(req: Request, run: Run) -> dict[str, Any]:
    """Whether a fixed address somebody typed can work here, checked as the installer
    checks its own: two machines with one address would break both. Answers with the
    gateway that goes with it (this server's own when none was named), or with `refused`,
    which the application's job says in its reader's language."""
    from opstend.proxmox import core_guest  # which makes its VM with this module

    server: Any = _Server(run)
    net = core_guest.host_network(server, req.bridge)
    net["gateway"] = req.gateway or net["gateway"]
    said = {"gateway": net["gateway"], "own": f"{net['host']}/{net['prefix']}"}
    if not net["gateway"]:
        return {**said, "refused": "no_gateway"}
    face = ipaddress.IPv4Interface(req.address)
    if ipaddress.IPv4Address(net["gateway"]) not in face.network:
        return {**said, "refused": "gateway"}
    try:
        core_guest.check_free(server, net, req.address)
    except core_guest.Refused:  # the address itself is a machine's (the API saw to its form)
        return {**said, "refused": "in_use"}
    return said


def handle(
    req: Request,
    run: Run = shared._run,
    read_meminfo: Callable[[], str] = shared._meminfo,
    read_resolv: Callable[[], str] = shared._resolv_conf,
) -> dict[str, Any]:
    req = req.checked()
    if req.action == "create":
        return create_one(req, run, read_meminfo, read_resolv)
    if req.action == "remove_unfinished":
        return remove_unfinished(req, run)
    if req.action == "check_address":
        return check_address(req, run)
    if req.action == "finish":
        return finish(req, run)
    if req.action == "look":
        return look(req, run)
    if not req.name and not req.mac:
        # An older leader takes back what it has just made and names only the number: that
        # is enough while the VM was never through its first start.
        held = next((r for r in _tagged(run) if int(r["vmid"]) == req.vmid), None)
        if held is not None and not _unfinished(run, held):
            raise RuntimeError(f"which VM is meant by number {req.vmid} was not said: not removed")
    return remove(req, run)


def cli(is_pve: Callable[[], bool] = lambda: shared.PVE.is_dir()) -> int:
    if not is_pve():
        print("this machine is not a Proxmox VE server (no /etc/pve)", file=sys.stderr)
        return 2
    try:
        req = Request.model_validate_json(sys.stdin.read())
    except ValidationError as exc:
        # Field names only: the input holds a private key.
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
