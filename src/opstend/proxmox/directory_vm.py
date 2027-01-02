"""The Directory's own VM on a Proxmox VE server (run as root: `opstend directory-vm`).

Part 8a of docs/design-directory-vm.md. Input is JSON on stdin, `action` one of:

- `create`: download the pinned Rocky Linux image into the host's `import` storage
  (checked against its SHA-256 first), create a VM from it with `qm`, hand cloud-init a
  snippet with the SSH host key OpsTend made and a one-off setup login, and start it.
  Prints `{"vmid": …}`.
- `finish`: after the first boot, take the snippet away again (it holds a private key).
- `status`: whether the VM exists and runs.
- `alive`: whether a Directory VM that is held to be lost still is there: its number
  among the cluster's VMs, and its address (ARP, else its HTTPS and LDAPS ports).
- `remove`: stop and destroy a VM this command made (tag `opstend-directory`), for the
  job's own undo.

The snippet lives in the `snippets` storage with mode 0600, only until `finish`. The
user-data disables cloud-init at the end of the first boot, so a later change of the
VM's settings never makes it replace the host key.
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

PVE = Path("/etc/pve")
TAG = "opstend-directory"
FIRST_ID, LAST_ID = 9300, 9399
# The image the Directory project pins (config/artifacts.json there: rocky-amd64).
IMAGE_URL = (
    "https://download.rockylinux.org/pub/rocky/9.9/images/x86_64/"
    "Rocky-9-GenericCloud-Base-9.9-20261112.0.x86_64.qcow2"
)
IMAGE_SHA256 = "4f88f4209de50813d8054ab97309e7169a580206a0c4ea04f375d36c4846d50e"
IMAGE_FILE = "opstend-rocky-9.9-20261112.0.x86_64.qcow2"
SETUP_USER = "opstend-setup"
ROLE_FILE = "/etc/opstend/role"
SPARE_MB = 1024  # memory the host keeps for itself beyond the VM's
NAME = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}$")
STORAGE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.-]{0,63}$")
BRIDGE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.-]{0,14}$")
ED25519_PUBLIC = re.compile(r"^ssh-ed25519 [A-Za-z0-9+/]{68}$")

Run = Callable[[list[str]], str]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["create", "finish", "status", "alive", "remove"]
    vmid: int | None = Field(default=None, ge=FIRST_ID, le=LAST_ID)
    fqdn: str = Field(default="", max_length=253)
    bridge: str = Field(default="", max_length=15)
    address: str = ""  # with its prefix: 10.0.0.20/24
    gateway: str = ""
    nameservers: list[str] = Field(default_factory=list, max_length=3)
    storage: str = Field(default="", max_length=64)  # for the disk; "" = chosen here
    memory_mb: int = Field(default=6144, ge=4096, le=65536)
    cores: int = Field(default=2, ge=2, le=32)
    disk_gb: int = Field(default=32, ge=20, le=1024)
    host_key: SecretStr = SecretStr("")  # OpenSSH private ed25519 key
    host_key_public: str = ""
    setup_key: str = ""  # public ed25519 key of the one-off setup login

    @field_validator("fqdn")
    @classmethod
    def _fqdn(cls, v: str) -> str:
        v = v.lower().rstrip(".")
        if v and (not NAME.fullmatch(v) or "." not in v):
            raise ValueError("not a full DNS name")
        return v

    @field_validator("bridge")
    @classmethod
    def _bridge(cls, v: str) -> str:
        if v and not BRIDGE.fullmatch(v):
            raise ValueError("not a bridge name")
        return v

    @field_validator("storage")
    @classmethod
    def _storage(cls, v: str) -> str:
        if v and not STORAGE.fullmatch(v):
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
        if v and not ED25519_PUBLIC.fullmatch(v):
            raise ValueError("not a public ed25519 key")
        return v

    def checked(self) -> Request:
        if self.action == "create":
            missing = [
                name
                for name in (
                    "fqdn",
                    "bridge",
                    "address",
                    "gateway",
                    "host_key_public",
                    "setup_key",
                )
                if not getattr(self, name)
            ]
            if missing or not self.host_key.get_secret_value():
                raise ValueError("create needs " + ", ".join(missing or ["host_key"]))
            gateway = ipaddress.IPv4Address(self.gateway)
            if gateway not in ipaddress.IPv4Interface(self.address).network:
                raise ValueError("the gateway is not in the address's network")
        elif self.vmid is None:
            raise ValueError(f"{self.action} needs vmid")
        elif self.action == "alive" and not self.address:
            raise ValueError("alive needs address")
        return self


def _run(argv: list[str]) -> str:
    return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=1800).stdout


def _json(run: Run, argv: list[str]) -> Any:
    return json.loads(run([*argv, "--output-format", "json"]) or "null")


def user_data(req: Request) -> str:
    """Cloud-init for the first boot: the host name, the host key OpsTend made (and no
    other), the one-off setup login, and cloud-init turned off at the end."""
    short = req.fqdn.split(".", 1)[0]
    data = {
        "hostname": short,
        "fqdn": req.fqdn,
        "prefer_fqdn_over_hostname": True,
        # Not True: cloud-init would put the name on 127.0.0.1 and ::1 too, which
        # ipa-server-install refuses (#1327).
        "manage_etc_hosts": False,
        "ssh_deletekeys": False,
        "ssh_genkeytypes": [],
        "ssh_keys": {
            "ed25519_private": req.host_key.get_secret_value().strip() + "\n",
            "ed25519_public": req.host_key_public,
        },
        "disable_root": True,
        "ssh_pwauth": False,
        "users": [
            {
                "name": SETUP_USER,
                "gecos": "OpsTend setup (removed after the join)",
                "sudo": "ALL=(ALL) NOPASSWD:ALL",
                "lock_passwd": True,
                "ssh_authorized_keys": [req.setup_key],
            }
        ],
        # What this machine is for: OpsTend places no applications on it.
        "write_files": [{"path": ROLE_FILE, "content": "directory\n", "permissions": "0644"}],
        "runcmd": [["touch", "/etc/cloud/cloud-init.disabled"]],
    }
    return "#cloud-config\n" + json.dumps(data, indent=1) + "\n"


def storages(run: Run) -> list[dict[str, Any]]:
    node = run(["hostname"]).strip()
    found = _json(run, ["pvesh", "get", f"/nodes/{node}/storage"]) or []
    return [s for s in found if s.get("active") and s.get("enabled", 1)]


def _content(s: dict[str, Any]) -> set[str]:
    return set(str(s.get("content") or "").split(","))


def files_storage(run: Run) -> tuple[str, Path]:
    """The directory storage for the image and the snippet: `local` when it is one, else
    the first one. `import` and `snippets` are added to its content when missing."""
    found = {s["storage"]: s for s in storages(run) if s.get("type") == "dir"}
    if not found:
        raise RuntimeError("this server has no directory storage for the image")
    name = "local" if "local" in found else sorted(found)[0]
    config = _json(run, ["pvesh", "get", f"/storage/{name}"]) or {}
    have = _content(config) - {""}
    if not {"import", "snippets"} <= have:
        run(["pvesm", "set", name, "--content", ",".join(sorted(have | {"import", "snippets"}))])
    return name, Path(str(config.get("path") or "/var/lib/vz"))


def disk_storage(run: Run, wanted: str, size_gb: int) -> str:
    usable = [s for s in storages(run) if "images" in _content(s)]
    if wanted:
        usable = [s for s in usable if s["storage"] == wanted]
        if not usable:
            raise RuntimeError(f"the storage {wanted} cannot hold disks here")
    room = [s for s in usable if int(s.get("avail") or 0) >= (size_gb + 2) << 30]
    if not room:
        raise RuntimeError(f"no storage here has {size_gb + 2} GB free for the disk")
    room.sort(key=lambda s: (s["storage"] != "local-lvm", -int(s.get("avail") or 0)))
    return str(room[0]["storage"])


# Storages that keep each disk as a file: there Proxmox makes a raw one unless told
# otherwise, and a raw file cannot take a snapshot, the way back of an update (#1242).
AS_FILES = frozenset({"dir", "nfs", "cifs"})


def disk_format(run: Run, storage: str) -> str:
    """What is added to a new disk on `storage`, so that its machine can take snapshots."""
    kind = next((s.get("type") for s in storages(run) if s["storage"] == storage), "")
    return ",format=qcow2" if kind in AS_FILES else ""


def sha256(path: Path, algo: str = "sha256") -> str:
    digest = hashlib.new(algo)
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def ensure_image(
    run: Run,
    folder: Path,
    *,
    url: str = "",
    digest: str = "",
    file: str = "",
    algo: str = "sha256",
) -> None:
    """The pinned image in the `import` storage, downloaded when missing or not matching.
    Without arguments: the Directory's own image."""
    url, digest, file = url or IMAGE_URL, digest or IMAGE_SHA256, file or IMAGE_FILE
    target = folder / "import" / file
    if target.is_file() and sha256(target, algo) == digest:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, part = tempfile.mkstemp(dir=target.parent, prefix=".opstend-image-")
    os.close(fd)
    try:
        run(["curl", "-fsSL", "--retry", "3", "-o", part, url])
        if sha256(Path(part), algo) != digest:
            raise RuntimeError("the downloaded image does not match its pinned checksum")
        os.replace(part, target)
    finally:
        Path(part).unlink(missing_ok=True)


def free_vmid(run: Run, first: int = FIRST_ID, last: int = LAST_ID) -> int:
    used = {int(r["vmid"]) for r in _json(run, ["pvesh", "get", "/cluster/resources",
                                                "--type", "vm"]) or [] if "vmid" in r}  # fmt: skip
    for vmid in range(first, last + 1):
        if vmid not in used:
            return vmid
    raise RuntimeError(f"no free VM id between {first} and {last}")


def available_mb(read: Callable[[], str]) -> int:
    for line in read().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    return 0


def host_resolvers(read: Callable[[], str]) -> list[str]:
    """The name servers this server uses itself, for a VM that was given none."""
    found = []
    for line in read().splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "nameserver":
            with contextlib.suppress(ValueError):
                ip = ipaddress.IPv4Address(parts[1])
                if not ip.is_loopback:
                    found.append(str(ip))
    return found[:3]


def resolv_conf(etc: Path, resolved: Path) -> str:
    """This server's resolv.conf. Where it names no server another machine can use (the
    stub of systemd-resolved), the list systemd-resolved asks itself, if it has one."""
    text = (etc / "resolv.conf").read_text()
    if host_resolvers(lambda: text):
        return text
    try:
        return resolved.read_text()
    except OSError:
        return text


def _resolv_conf() -> str:
    return resolv_conf(Path("/etc"), Path("/run/systemd/resolve/resolv.conf"))


def snippet_path(folder: Path, vmid: int) -> Path:
    return folder / "snippets" / f"opstend-directory-{vmid}.yaml"


def _write_secret(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def create(
    req: Request, run: Run, read_meminfo: Callable[[], str], read_resolv: Callable[[], str]
) -> dict[str, Any]:
    nameservers = req.nameservers or host_resolvers(read_resolv)
    if not nameservers:
        raise RuntimeError("this server has no name server the VM could use; name one")
    if available_mb(read_meminfo) < req.memory_mb + SPARE_MB:
        raise RuntimeError(f"this server has less than {req.memory_mb + SPARE_MB} MB memory free")
    files, folder = files_storage(run)
    disks = disk_storage(run, req.storage, req.disk_gb)
    as_file = disk_format(run, disks)
    ensure_image(run, folder)
    vmid = free_vmid(run)
    snippet = snippet_path(folder, vmid)
    _write_secret(snippet, user_data(req))
    short = req.fqdn.split(".", 1)[0]
    try:
        run([
            "qm", "create", str(vmid), "--name", short, "--tags", TAG,
            "--description", "The Directory (FreeIPA), made and run by OpsTend.",
            "--memory", str(req.memory_mb), "--cores", str(req.cores), "--cpu", "host",
            "--machine", "q35", "--bios", "ovmf",
            "--efidisk0", f"{disks}:1,efitype=4m,pre-enrolled-keys=0{as_file}",
            "--scsihw", "virtio-scsi-pci",
            "--scsi0", f"{disks}:0,import-from={files}:import/{IMAGE_FILE}{as_file}",
            "--boot", "order=scsi0", "--ide2", f"{disks}:cloudinit",
            "--serial0", "socket", "--agent", "1", "--onboot", "1",
            "--net0", f"virtio,bridge={req.bridge}",
            "--ipconfig0", f"ip={req.address},gw={req.gateway}",
            "--nameserver", " ".join(nameservers), "--searchdomain", req.fqdn.split(".", 1)[1],
            "--cicustom", f"user={files}:snippets/{snippet.name}",
        ])  # fmt: skip
        run(["qm", "resize", str(vmid), "scsi0", f"{req.disk_gb}G"])
        run(["qm", "start", str(vmid)])
    except BaseException:
        snippet.unlink(missing_ok=True)
        with contextlib.suppress(Exception):
            if vmid in _ours(run):
                _destroy(run, vmid)
        raise
    return {"vmid": vmid, "storage": disks, "nameservers": nameservers}


def _ours(run: Run) -> set[int]:
    return {
        int(r["vmid"])
        for r in _json(run, ["pvesh", "get", "/cluster/resources", "--type", "vm"]) or []
        if TAG in str(r.get("tags") or "").split(";") and FIRST_ID <= int(r["vmid"]) <= LAST_ID
    }


def _destroy(run: Run, vmid: int) -> None:
    run(["qm", "stop", str(vmid), "--skiplock", "1"])
    run(["qm", "destroy", str(vmid), "--purge", "1", "--destroy-unreferenced-disks", "1"])


def finish(req: Request, run: Run) -> dict[str, Any]:
    vmid = int(req.vmid or 0)
    if vmid not in _ours(run):
        raise RuntimeError(f"VM {vmid} was not made by OpsTend for the Directory")
    config = _json(run, ["pvesh", "get", f"/nodes/{run(['hostname']).strip()}/qemu/{vmid}/config"])
    if (config or {}).get("cicustom"):
        run(["qm", "set", str(vmid), "--delete", "cicustom"])
    _, folder = files_storage(run)
    snippet_path(folder, vmid).unlink(missing_ok=True)
    return {"vmid": vmid}


def status(req: Request, run: Run) -> dict[str, Any]:
    vmid = int(req.vmid or 0)
    if vmid not in _ours(run):
        return {"vmid": vmid, "exists": False}
    node = run(["hostname"]).strip()
    current = _json(run, ["pvesh", "get", f"/nodes/{node}/qemu/{vmid}/status/current"]) or {}
    return {"vmid": vmid, "exists": True, "state": current.get("status")}


Connect = Callable[[str, int], bool]


def _connects(address: str, port: int) -> bool:
    try:
        with socket.create_connection((address, port), timeout=3):
            return True
    except OSError:
        return False


def answers(address: str, run: Run, connect: Connect) -> bool:
    """Whether a machine has this address now: it answers ARP, even when its firewall
    drops the ping, or behind a router one of FreeIPA's ports takes a connection."""
    with contextlib.suppress(subprocess.CalledProcessError):
        run(["ip", "neigh", "flush", "to", address])
    with contextlib.suppress(subprocess.CalledProcessError):
        run(["ping", "-c", "2", "-W", "2", address])
    if "lladdr" in run(["ip", "neigh", "show", "to", address]):
        return True
    return any(connect(address, port) for port in (443, 636))


def alive(req: Request, run: Run, connect: Connect) -> dict[str, Any]:
    vmid = int(req.vmid or 0)
    address = str(ipaddress.IPv4Interface(req.address).ip)
    return {"vmid": vmid, "exists": vmid in _ours(run), "answers": answers(address, run, connect)}


def remove(req: Request, run: Run) -> dict[str, Any]:
    vmid = int(req.vmid or 0)
    if vmid in _ours(run):
        _destroy(run, vmid)
    _, folder = files_storage(run)
    snippet_path(folder, vmid).unlink(missing_ok=True)
    return {"vmid": vmid, "removed": True}


def _meminfo() -> str:
    return Path("/proc/meminfo").read_text()


def handle(
    req: Request,
    run: Run = _run,
    read_meminfo: Callable[[], str] = _meminfo,
    read_resolv: Callable[[], str] = _resolv_conf,
    connect: Connect = _connects,
) -> dict[str, Any]:
    req = req.checked()
    if req.action == "create":
        return create(req, run, read_meminfo, read_resolv)
    if req.action == "finish":
        return finish(req, run)
    if req.action == "status":
        return status(req, run)
    if req.action == "alive":
        return alive(req, run, connect)
    return remove(req, run)


def cli(is_pve: Callable[[], bool] = lambda: PVE.is_dir()) -> int:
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
