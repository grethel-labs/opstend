"""OpsTend's own container on a Proxmox VE server (run as root: `opstend core-guest`).

P6 of issue #306. The controller (web app, data, keys) lives in a guest of its own, and
the Proxmox host keeps only the agent. Input is JSON on stdin, `action` one of the fixed
ones below; nothing else is read. Everything that only root can do for this is here, from
validated fields: making the container, moving the controller into it, the way back, the
forward of the old address, and removing what is left.

- `probe`: what this server offers (storage, bridge, template, a free address) and where
  the controller runs now.
- `create`: make the container (unprivileged, its data on Proxmox storage as a mount
  point) and install the same OpsTend version in it. `mode: new` starts it as a new
  OpsTend; `mode: move` leaves it staged for `cutover`.
- `cutover`: move the running controller into the container, with a way back that the
  host holds (below). Returns at once; the work runs on the host, not in the controller
  that is being moved.
- `join-server` (a new installation: this server joins as a managed node), `repair` (bring
  an earlier new installation up to that), `status`, `back` (go back to the old controller), `remove`, `cleanup` (delete the old
  copy once the hold time has passed, or now), `forward` (apply the forward again; after a
  new installation there is none, and one left there is removed).

The way back works like "commit confirmed" on a router. Before the controller is
stopped, a timer is set on the host. The host itself asks the new controller, every few
seconds, whether it is healthy and wants to stay: the answer is a proof only the new
controller can make (an HMAC of a fresh number under a key that the host put into its
data). With the proof the move is final (the host becomes a managed node, the old copy
is kept for the hold time). Without it by the deadline, or when anything fails on the
way, the host stops the container and starts the old controller again, whatever the
controller or the container are doing. A timer that survives a reboot (`sweep`) does the
same when the host restarted in between.

The old controller's data are copied, not moved: it stays untouched until `cleanup`.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
import platform
import re
import secrets
import shlex
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from opstend import i18n, start_pause
from opstend.proxmox import directory_vm as shared
from opstend.proxmox import guest_vm, pct
from opstend.workloads.backends import vm as vm_backend

PVE = Path("/etc/pve")
STATE = Path("/var/lib/opstend-core-guest")
OWN = "/opt/opstend/current/bin/opstend"
POOL = "opstend"
TAG = "opstend"
DATA_MOUNT = "/var/lib/opstend"
SETUP_USER = vm_backend.SETUP_USER
# The ports of the controller that the old address keeps answering: protocol, port.
PORTS = (("tcp", 8443), ("tcp", 47471), ("udp", 51820))
WEB_PORT = 8443
CLUSTER_PORT = 47471
NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}[a-z0-9]$")
STORAGE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.-]{0,63}$")
BRIDGE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.-]{0,14}$")
ID = re.compile(r"^[0-9a-f]{12}$")
FORWARD_UNIT = "opstend-core-forward"
SWEEP_UNIT = "opstend-core-sweep"
MARKER = "core-move.json"  # in the controller's data folder: what the move tells it
PROOF_PATH = "/api/core/move/proof"
BASE_ID = 100000  # where the user ids of an unprivileged container start on the host
MAX_REQUEST = 65536
CONFIG_FILES = ("opstend.yaml", "directory-ca.pem", "vpn.key")  # of /etc/opstend; secrets/ goes too
TEMPLATE = re.compile(r"^debian-13-standard_[0-9.]+-[0-9]+_(amd64|arm64)\.tar\.zst$")
# What Proxmox calls the processor's architecture, by what the system calls it.
ARCH = {"x86_64": "amd64", "aarch64": "arm64"}

Run = Callable[..., str]


class Refused(RuntimeError):
    """The request is valid but cannot be done now; the text says why (plain words)."""


# -- what the controller to move looks like (a test points it elsewhere) ------------------


@dataclass(frozen=True)
class Layout:
    """Where the controller to move lives. On a real host this is the host itself; the
    live test points it into a container, so that no other controller is touched."""

    root: Path = Path("/")
    exec: tuple[str, ...] = ()  # prefix of a command run on that machine
    service: str = "opstend.service"
    # protocol, port the host listens on, port in the guest
    ports: tuple[tuple[str, int, int], ...] = tuple((p, n, n) for p, n in PORTS)
    host_address: str = ""  # the address that keeps answering; empty: from the node's config
    wheel_dir: Path | None = None
    own: str = OWN
    uid_base: int = 0  # the first user id of that machine as the host sees it (a container: 100000)

    @property
    def etc(self) -> Path:
        return self.root / "etc/opstend"

    @property
    def data(self) -> Path:
        return self.root / "var/lib/opstend"


# -- the request ----------------------------------------------------------------------------


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "probe",
        "create",
        "cutover",
        "status",
        "back",
        "remove",
        "cleanup",
        "forward",
        "join-server",
        "repair",
    ]
    id: str = ""
    mode: Literal["move", "new"] = "move"
    kind: Literal["container", "vm"] = "container"
    name: str = "opstend-core"
    vmid: int | None = Field(default=None, ge=100)
    id_from: int = Field(default=0, ge=0)
    id_to: int = Field(default=0, ge=0)
    bridge: str = ""
    address: str = "auto"  # `auto`, or an address with its prefix
    gateway: str = ""
    nameservers: list[str] = Field(default_factory=list, max_length=3)
    storage: str = ""
    template_storage: str = ""
    memory_mb: int = Field(default=1536, ge=512, le=65536)
    cores: int = Field(default=2, ge=1, le=32)
    disk_gb: int = Field(default=8, ge=4, le=512)
    data_gb: int = Field(default=0, ge=0, le=8192)  # 0: from what the controller holds
    seconds: int = Field(default=600, ge=60, le=3600)  # the deadline to confirm
    hold_days: float = Field(default=14, ge=0, le=365)
    confirm: Literal["auto", "person"] = "auto"
    host_token: SecretStr = SecretStr("")  # the join code the host uses to join as managed
    host_node: str = Field(default="", max_length=80)  # its node id and name afterwards
    host_name: str = Field(default="", max_length=64)
    site: str = Field(default="default", max_length=64)
    purge: bool = False

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if v and not ID.fullmatch(v):
            raise ValueError("not an id")
        return v

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME.fullmatch(v):
            raise ValueError("not a host name")
        return v

    @field_validator("bridge")
    @classmethod
    def _bridge(cls, v: str) -> str:
        if v and not BRIDGE.fullmatch(v):
            raise ValueError("not a bridge name")
        return v

    @field_validator("storage", "template_storage")
    @classmethod
    def _storage(cls, v: str) -> str:
        if v and not STORAGE.fullmatch(v):
            raise ValueError("not a storage name")
        return v

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        if v == "auto":
            return v
        iface = ipaddress.IPv4Interface(v)
        if not iface.ip.is_private or iface.network.prefixlen > 30:
            raise ValueError("not a private address with its prefix")
        return str(iface)

    @field_validator("gateway")
    @classmethod
    def _gateway(cls, v: str) -> str:
        return str(ipaddress.IPv4Address(v)) if v else v

    @field_validator("nameservers")
    @classmethod
    def _nameservers(cls, v: list[str]) -> list[str]:
        return [str(ipaddress.IPv4Address(s)) for s in v]

    @field_validator("host_node")
    @classmethod
    def _host_node(cls, v: str) -> str:
        if v and not re.fullmatch(r"node-[A-Za-z0-9][A-Za-z0-9._-]{0,70}", v):
            raise ValueError("not a node id")
        return v

    @field_validator("host_name", "site")
    @classmethod
    def _label(cls, v: str) -> str:
        if v and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", v):
            raise ValueError("not a name")
        return v

    @field_validator("host_token")
    @classmethod
    def _token(cls, v: SecretStr) -> SecretStr:
        if v.get_secret_value() and not re.fullmatch(
            r"opstend1\.[A-Za-z0-9_.-]{20,400}", v.get_secret_value()
        ):
            raise ValueError("not a join code")
        return v

    def checked(self) -> Request:
        if (
            self.action in ("cutover", "status", "back", "remove", "cleanup", "forward")
            and not self.id
        ):
            raise ValueError(f"{self.action} needs an id")
        if self.action == "cutover" and not (self.host_node and self.host_name):
            raise ValueError("cutover needs the node id and the name the host takes")
        if self.action == "cutover" and not self.host_token.get_secret_value():
            raise ValueError("cutover needs the join code of the host")
        if self.address != "auto" and not self.gateway:
            raise ValueError("an address needs its gateway")
        if self.id_to < self.id_from:
            raise ValueError("the id range is empty")
        return self


# -- the machine --------------------------------------------------------------------------


class CommandFailed(subprocess.CalledProcessError):
    """A command failed; the message says what it printed, not only its exit status."""

    def __str__(self) -> str:
        said = str(self.stderr or self.stdout or "").strip()
        program = " ".join(str(a) for a in self.cmd[:3])
        return f"{program}: {said[-300:] or f'exit status {self.returncode}'}"


def _run(
    argv: list[str],
    *,
    input: bytes | str | None = None,
    check: bool = True,
    timeout: float = 120,
) -> str:
    done = subprocess.run(
        argv, input=input, capture_output=True, text=isinstance(input, str) or input is None,
        check=False, timeout=timeout,
    )  # fmt: skip
    out = done.stdout if isinstance(done.stdout, str) else done.stdout.decode(errors="replace")
    if check and done.returncode != 0:
        err = done.stderr if isinstance(done.stderr, str) else done.stderr.decode(errors="replace")
        raise CommandFailed(done.returncode, argv, out, err)
    return out


def _ask(url: str, nonce: str) -> dict[str, Any] | None:
    """The new controller's answer to `GET PROOF_PATH`. Its certificate is the one it made
    for itself; the proof, not the certificate, tells the host it is the right one."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    parts = urllib.parse.urlsplit(url)
    try:
        conn = http.client.HTTPSConnection(
            parts.hostname or "", parts.port or 443, context=context, timeout=5
        )
        try:
            conn.request("GET", f"{PROOF_PATH}?nonce={nonce}")
            found = json.loads(conn.getresponse().read(65536))
        finally:
            conn.close()
    except (OSError, ValueError, http.client.HTTPException):
        return None
    return found if isinstance(found, dict) else None


@dataclass
class Ctx:
    """What the work needs from the machine; a test replaces all of it."""

    layout: Layout = field(default_factory=Layout)
    state: Path = STATE
    run: Run = _run
    now: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    # (url, nonce) -> the answer of the new controller (or None)
    ask: Callable[[str, str], dict[str, Any] | None] = _ask
    pve: Path = PVE
    lxc_dir: Path = Path("/var/lib/lxc")
    command: str = ""  # what a timer starts; empty: this program


def is_vm(st: dict[str, Any]) -> bool:
    return st.get("kind") == "vm"


def _ssh(ctx: Ctx, st: dict[str, Any]) -> list[str]:
    """How the host logs in to a VM it made: the one-off key and the host key it wrote."""
    return [
        "ssh", "-i", str(ctx.state / f"{st['id']}.ssh"), "-o", "IdentitiesOnly=yes",
        "-o", f"UserKnownHostsFile={ctx.state / (st['id'] + '.known')}",
        "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
        f"{SETUP_USER}@{st['address']}",
    ]  # fmt: skip


def gexec(ctx: Ctx, st: dict[str, Any], argv: list[str], **kw: Any) -> str:
    """A command in the guest, as root: `pct exec` for a container, ssh for a VM."""
    if is_vm(st):
        return ctx.run([*_ssh(ctx, st), "sudo -n " + shlex.join(argv)], **kw)
    return ctx.run(["pct", "exec", str(st["vmid"]), "--", *argv], **kw)


def forget_login(ctx: Ctx, id_: str) -> None:
    for suffix in ("ssh", "known"):
        (ctx.state / f"{id_}.{suffix}").unlink(missing_ok=True)


def stream(ctx: Ctx, st: dict[str, Any], source: list[str], target: list[str]) -> None:
    """`source` on the host, its output into `target` in the guest (a tar of a folder)."""
    with subprocess.Popen(source, stdout=subprocess.PIPE) as first:
        done = subprocess.run(
            [*_ssh(ctx, st), "sudo -n " + shlex.join(target)],
            stdin=first.stdout, capture_output=True, check=False, timeout=3600,
        )  # fmt: skip
        if first.stdout:
            first.stdout.close()
        first.wait()
    if first.returncode != 0 or done.returncode != 0:
        raise CommandFailed(
            done.returncode or first.returncode, target, "", done.stderr.decode(errors="replace")
        )


def old_run(ctx: Ctx, argv: list[str], **kw: Any) -> str:
    """A command on the machine of the old controller."""
    return ctx.run([*ctx.layout.exec, *argv], **kw)


# -- state --------------------------------------------------------------------------------


def _write(path: Path, text: str | bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(f".{path.name}.part")
    temp.unlink(missing_ok=True)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "wb") as handle:
        handle.write(text if isinstance(text, bytes) else text.encode())
    temp.replace(path)


def _file(ctx: Ctx, id_: str) -> Path:
    return ctx.state / f"{id_}.json"


def load(ctx: Ctx, id_: str) -> dict[str, Any]:
    try:
        found = json.loads(_file(ctx, id_).read_text())
    except (OSError, ValueError) as exc:
        raise Refused(f"there is no move {id_}") from exc
    if not isinstance(found, dict):
        raise Refused(f"there is no move {id_}")
    return found


def save(ctx: Ctx, st: dict[str, Any]) -> None:
    _write(_file(ctx, st["id"]), json.dumps(st, indent=1))


def all_moves(ctx: Ctx) -> list[dict[str, Any]]:
    out = []
    for path in sorted(ctx.state.glob("*.json")) if ctx.state.is_dir() else []:
        with contextlib.suppress(OSError, ValueError):
            found = json.loads(path.read_text())
            if isinstance(found, dict) and ID.fullmatch(str(found.get("id", ""))):
                out.append(found)
    return out


@contextlib.contextmanager
def locked(ctx: Ctx, id_: str) -> Iterator[None]:
    """One thing at a time per move: the poller, the deadline and a person may all come."""
    ctx.state.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(ctx.state / f".{id_}.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def note(st: dict[str, Any], text: str, now: float) -> None:
    st.setdefault("log", []).append(
        f"{time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(now))} {text}"
    )
    st["log"] = st["log"][-60:]


# -- the Proxmox server -------------------------------------------------------------------


def _json(ctx: Ctx, argv: list[str]) -> Any:
    return json.loads(ctx.run([*argv, "--output-format", "json"]) or "null")


def storages(ctx: Ctx) -> list[dict[str, Any]]:
    found = _json(ctx, ["pvesh", "get", "/storage"]) or []
    status = {
        s["storage"]: s for s in _json(ctx, ["pvesh", "get", f"/nodes/{node(ctx)}/storage"]) or []
    }
    return [{**s, **status.get(s["storage"], {})} for s in found]


def node(ctx: Ctx) -> str:
    return ctx.run(["hostname"]).strip()


def _content(s: dict[str, Any]) -> set[str]:
    return {c.strip() for c in str(s.get("content") or "").split(",") if c.strip()}


def rootdir_storage(ctx: Ctx, wanted: str, need_gb: int) -> str:
    """A storage that takes container disks and has room."""
    usable = [
        s
        for s in storages(ctx)
        if "rootdir" in _content(s)
        and s.get("active", 1)
        and not s.get("disable")
        and int(s.get("avail") or 0) >= need_gb * 1024**3
    ]
    if wanted:
        if not any(s["storage"] == wanted for s in usable):
            raise Refused(f"the storage {wanted} cannot hold container disks of {need_gb} GB here")
        return wanted
    if not usable:
        raise Refused(f"no storage here takes container disks and has {need_gb} GB free")
    usable.sort(
        key=lambda s: (s.get("type") not in ("lvmthin", "zfspool"), -int(s.get("avail") or 0))
    )
    return str(usable[0]["storage"])


def _fits(name: str) -> bool:
    """A Debian 13 template for this server's processor."""
    found = TEMPLATE.fullmatch(name)
    return found is not None and found[1] == ARCH.get(platform.machine(), "amd64")


def template_name(ctx: Ctx, wanted: str) -> tuple[str, str]:
    """(storage, volume id) of the Debian 13 template; it is downloaded when missing."""
    stores = [
        s["storage"]
        for s in storages(ctx)
        if "vztmpl" in _content(s) and (not wanted or s["storage"] == wanted)
    ]
    if not stores:
        raise Refused("no storage here keeps container templates")
    for store in stores:
        listed = _json(
            ctx,
            ["pvesh", "get", f"/nodes/{node(ctx)}/storage/{store}/content", "--content", "vztmpl"],
        )
        for item in listed or []:
            name = str(item.get("volid", "")).split("/")[-1]
            if _fits(name):
                return store, str(item["volid"])
    store = stores[0]
    ctx.run(["pveam", "update"], timeout=300)
    # As JSON: the columns of `pveam available` differ between Proxmox versions.
    offered = _json(ctx, ["pvesh", "get", f"/nodes/{node(ctx)}/aplinfo"]) or []
    available = [name for item in offered if _fits(name := str(item.get("template", "")))]
    if not available:
        raise Refused("no Debian 13 template is on offer; check this server's internet access")
    pick = sorted(available)[-1]
    ctx.run(["pveam", "download", store, pick], timeout=900)
    return store, f"{store}:vztmpl/{pick}"


def host_network(ctx: Ctx, bridge: str) -> dict[str, Any]:
    """The bridge, the host's address on it, and the gateway, from the default route."""
    routes = json.loads(ctx.run(["ip", "-j", "-4", "route", "show", "default"]) or "[]")
    via: dict[str, Any] = next((r for r in routes if r.get("gateway")), {})
    dev = bridge or str(via.get("dev") or "")
    if not dev:
        raise Refused("this server has no default route to take a network from")
    addrs = json.loads(ctx.run(["ip", "-j", "-4", "addr", "show", "dev", dev]) or "[]")
    found = [
        ipaddress.IPv4Interface(f"{a['local']}/{a['prefixlen']}")
        for link in addrs
        for a in link.get("addr_info", [])
        if a.get("family") == "inet" and a.get("scope") == "global"
    ]
    if not found:
        raise Refused(f"{dev} holds no address")
    links = json.loads(ctx.run(["ip", "-j", "-d", "link", "show", "dev", dev]) or "[]")
    if links and links[0].get("linkinfo", {}).get("info_kind") not in ("bridge", "openvswitch"):
        raise Refused(
            f"{dev} holds this server's address but is not a bridge, so no container or VM "
            "can be put on it; give the address to a bridge (vmbr0) under Network in the "
            "Proxmox web interface"
        )
    # An address that has a /32 next to the network address is not the bridge's own.
    own = sorted(found, key=lambda i: i.network.prefixlen)[0]
    return {
        "bridge": dev,
        "host": str(own.ip),
        "prefix": own.network.prefixlen,
        "gateway": str(via.get("gateway") or ""),
    }


def used_ids(ctx: Ctx) -> set[int]:
    found = _json(ctx, ["pvesh", "get", "/cluster/resources", "--type", "vm"]) or []
    return {int(r["vmid"]) for r in found if "vmid" in r}


def pick_vmid(ctx: Ctx, req: Request) -> int:
    used = used_ids(ctx)
    if req.vmid:
        if req.vmid in used:
            raise Refused(f"the number {req.vmid} is taken")
        return req.vmid
    if req.id_from:
        free = next(
            (i for i in range(req.id_from, (req.id_to or req.id_from) + 1) if i not in used), None
        )
        if free is None:
            raise Refused("every number in the range is taken")
        return free
    return int(str(ctx.run(["pvesh", "get", "/cluster/nextid"])).strip().strip('"'))


def guest_addresses(ctx: Ctx) -> set[str]:
    found: set[str] = set()
    folders = ("lxc", "qemu-server") if ctx.pve.is_dir() else ()
    for conf in sorted(p for f in folders for p in (Path("/etc/pve") / f).glob("*.conf")):
        with contextlib.suppress(OSError):
            found.update(re.findall(r"\bip=([0-9.]+)", conf.read_text()))
    return found


def _answers(ctx: Ctx, ip: str, net: dict[str, Any]) -> bool:
    """Whether a machine has this address now. One behind a firewall answers no ping but
    still answers ARP (#1018): what is remembered is dropped, the ping asks again, and the
    neighbour table of the bridge says who answered."""
    bridge = str(net.get("bridge") or "")
    if bridge:
        ctx.run(["ip", "neigh", "flush", "to", ip, "dev", bridge], check=False)
    if "1 received" in ctx.run(["ping", "-c", "1", "-W", "1", ip], check=False):
        return True
    if not bridge:
        return False
    mac = _neighbour(ctx, ip, bridge)
    # A router that answers ARP for others (proxy ARP) is nobody who has the address.
    return bool(mac) and mac != _neighbour(ctx, str(net.get("gateway") or ""), bridge)


def _neighbour(ctx: Ctx, ip: str, bridge: str) -> str:
    """The hardware address that answered for `ip`; "" for none."""
    if not ip:
        return ""
    said = ctx.run(["ip", "-j", "neigh", "show", "to", ip, "dev", bridge], check=False)
    try:
        entries = json.loads(said or "[]")
    except ValueError:
        return ""
    return next(
        (
            str(e["lladdr"])
            for e in entries
            if e.get("lladdr") and not {"FAILED", "INCOMPLETE"} & set(e.get("state") or [])
        ),
        "",
    )


def check_free(ctx: Ctx, net: dict[str, Any], address: str) -> None:
    """An address somebody typed: two machines with one address would break both."""
    face = ipaddress.IPv4Interface(address)
    ip, own = str(face.ip), f"{net['host']}/{net['prefix']}"
    if net["gateway"] and ipaddress.IPv4Address(net["gateway"]) not in face.network:
        raise Refused(
            f"{address} cannot work: your gateway {net['gateway']} is not in its network. "
            f"This server has {own}; take a free address like it"
        )
    if face.ip in (face.network.network_address, face.network.broadcast_address):
        raise Refused(
            f"{address} is the address of the whole network, not of one machine. "
            f"This server has {own}; take a free address like it"
        )
    if ip in guest_addresses(ctx) | {net["host"], net["gateway"]} or _answers(ctx, ip, net):
        raise Refused(f"the address {ip} is already in use; choose another one")


def free_address(ctx: Ctx, net: dict[str, Any]) -> str:
    """The first address after the host's own that nobody uses: not in a guest's settings
    and not answering a ping or ARP."""
    iface = ipaddress.IPv4Interface(f"{net['host']}/{net['prefix']}")
    taken = guest_addresses(ctx) | {net["host"], net["gateway"]}
    tried = 0
    for ip in iface.network.hosts():
        if ip <= iface.ip or str(ip) in taken:
            continue
        tried += 1
        if tried > 60:
            break
        if _answers(ctx, str(ip), net):
            continue
        return f"{ip}/{net['prefix']}"
    raise Refused("no free address was found next to this server's own; name one")


# -- the installed package ---------------------------------------------------------------


def own_wheel(ctx: Ctx) -> Path:
    folder = ctx.layout.wheel_dir or Path(sys.prefix) / "wheel"
    wheels = sorted(folder.glob("opstend-*.whl"))
    if not wheels:
        raise Refused("this server has no copy of OpsTend's installation package; install again")
    return wheels[-1]


def installer() -> bytes:
    packaged = files("opstend") / "service/install.sh"
    if packaged.is_file():
        return packaged.read_bytes()
    return (Path(__file__).resolve().parents[3] / "packaging/install.sh").read_bytes()


def own_version(ctx: Ctx) -> str:
    found = re.match(r"opstend-([^-]+)-", own_wheel(ctx).name)
    return found.group(1) if found else ""


# -- the facts ------------------------------------------------------------------------------


def read_config(lay: Layout) -> dict[str, Any]:
    import yaml

    try:
        found = yaml.safe_load((lay.etc / "opstend.yaml").read_text())
    except (OSError, yaml.YAMLError):
        return {}
    return found if isinstance(found, dict) else {}


def tree_bytes(path: Path) -> int:
    total = 0
    for item in path.rglob("*") if path.is_dir() else []:
        with contextlib.suppress(OSError):
            if item.is_file() and not item.is_symlink():
                total += item.stat().st_size
    return total


def old_facts(ctx: Ctx) -> dict[str, Any]:
    lay = ctx.layout
    cfg = read_config(lay)
    node_cfg = cfg.get("node") or {}
    active = old_run(ctx, ["systemctl", "is-active", lay.service], check=False).strip() == "active"
    return {
        "node": str(node_cfg.get("id") or ""),
        "name": str(node_cfg.get("name") or ""),
        "address": str(node_cfg.get("address") or ""),
        "site": str(node_cfg.get("site") or "default"),
        "data_bytes": tree_bytes(lay.data),
        # systemd calls it active while it only waits to try its failed start again.
        "running": active and not start_pause.pausing(lay.data),
        "vpn": (lay.etc / "vpn.json").is_file(),
    }


def data_size_gb(facts: dict[str, Any]) -> int:
    return max(8, math.ceil(int(facts.get("data_bytes") or 0) * 3 / 1024**3))


def probe(ctx: Ctx, req: Request) -> dict[str, Any]:
    net = host_network(ctx, req.bridge)
    facts = old_facts(ctx)
    data_gb = req.data_gb or data_size_gb(facts)
    store: str | None = None
    problem = ""
    try:
        if req.kind == "vm":
            try:
                store = shared.disk_storage(ctx.run, req.storage, req.disk_gb + data_gb)
            except RuntimeError as exc:
                raise Refused(i18n.said(exc)) from exc
        else:
            store = rootdir_storage(ctx, req.storage, req.disk_gb + data_gb)
    except Refused as exc:
        problem = i18n.said(exc)
    proposed = ""
    if req.mode == "new":  # the installer says it, and asks, before anything is made
        try:
            proposed = free_address(ctx, net)
        except Refused as exc:
            problem = problem or i18n.said(exc)
    wrong = ""
    if req.mode == "new" and req.address != "auto":  # what the person typed, before making it
        try:
            check_free(ctx, {**net, "gateway": req.gateway}, req.address)
        except Refused as exc:
            wrong = i18n.said(exc)
    return {
        "address_problem": wrong,
        "proposed_address": proposed,
        "proposed_gateway": str(net.get("gateway") or ""),
        "pve": ctx.pve.is_dir(),
        "node": node(ctx),
        "network": net,
        "storage": store,
        "storage_problem": problem,
        "storages": [
            {"name": s["storage"], "type": s.get("type"), "avail": int(s.get("avail") or 0)}
            for s in storages(ctx)
            if ("images" if req.kind == "vm" else "rootdir") in _content(s)
        ],
        "data_gb": data_gb,
        "version": own_version(ctx),
        "kvm": Path("/dev/kvm").exists(),
        "old": facts,
        "moves": [
            {k: m.get(k) for k in ("id", "state", "vmid", "name", "address")}
            for m in all_moves(ctx)
        ],
    }


# -- making the container -----------------------------------------------------------------


def ensure_pool(ctx: Ctx) -> None:
    pools = {p.get("poolid") for p in _json(ctx, ["pvesh", "get", "/pools"]) or []}
    if POOL not in pools:
        ctx.run(["pveum", "pool", "add", POOL, "--comment", "Guests made by OpsTend"])


def _wait(ctx: Ctx, check: Callable[[], bool], seconds: float, what: str) -> None:
    end = ctx.now() + seconds
    while not check():
        if ctx.now() > end:
            raise Refused(f"{what} did not happen within {int(seconds)} seconds")
        ctx.sleep(2)


def _up(ctx: Ctx, st: dict[str, Any]) -> bool:
    if is_vm(st):
        try:
            gexec(ctx, st, ["true"], timeout=20)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
            return False
        return True
    # The server itself counts too: some gateways answer no ping.
    return any(
        "1 received" in gexec(ctx, st, ["ping", "-c", "1", "-W", "1", str(target)], check=False)
        for target in (st["gateway"], st["host_address"])
    )


def _resolvers() -> list[str]:
    found: list[str] = []
    with contextlib.suppress(OSError):
        for line in Path("/etc/resolv.conf").read_text().splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == "nameserver":
                with contextlib.suppress(ValueError):
                    address = ipaddress.IPv4Address(parts[1])
                    if not address.is_loopback:  # a guest has no resolver of its own there
                        found.append(str(address))
    return found[:3]


def _name_servers(ctx: Ctx, st: dict[str, Any], wanted: list[str], gateway: str) -> None:
    """Keep the name servers the container can reach. The server's own may be on a network
    the container has no way to (the Directory's, say); then the gateway answers instead."""
    reachable = [
        ns
        for ns in wanted
        if "1 received" in gexec(ctx, st, ["ping", "-c", "1", "-W", "2", ns], check=False)
    ]
    if reachable and reachable == wanted:
        return
    chosen = reachable or [gateway]
    ctx.run(["pct", "set", str(st["vmid"]), "--nameserver", " ".join(chosen)])
    text = "".join(f"nameserver {ns}\n" for ns in chosen)
    gexec(ctx, st, ["sh", "-c", f"printf '{text}' > /etc/resolv.conf"])


def push(ctx: Ctx, st: dict[str, Any], source: Path, target: str) -> None:
    if is_vm(st):
        gexec(ctx, st, ["tee", target], input=source.read_bytes(), timeout=300)
        gexec(ctx, st, ["chmod", "0600", target])
        return
    ctx.run(["pct", "push", str(st["vmid"]), str(source), target, "--perms", "0600"])


def destroy(ctx: Ctx, st: dict[str, Any]) -> None:
    vmid = int(st["vmid"])
    forget_login(ctx, str(st["id"]))
    if vmid not in used_ids(ctx):
        return
    if is_vm(st):
        guest_vm.remove(guest_vm.Request(action="remove", vmid=vmid), ctx.run)
        return
    ctx.run(["pct", "stop", str(vmid)], check=False, timeout=120)
    ctx.run(["pct", "set", str(vmid), "--protection", "0"], check=False)
    ctx.run(
        ["pct", "destroy", str(vmid), "--purge", "1", "--destroy-unreferenced-disks", "1"],
        timeout=300,
    )


def _make_vm(
    ctx: Ctx, st: dict[str, Any], req: Request, address: str, gateway: str, nameservers: list[str]
) -> None:
    """The VM, made by the same fixed command as every service's VM (`guest-vm`); its data
    disk is mounted where the controller keeps its data. The host logs in once, with a key
    made here, and only until the move is final."""
    from opstend.directory_vm import keypair

    host_private, host_public = keypair()
    setup_private, setup_public = keypair()
    _write(ctx.state / f"{st['id']}.ssh", setup_private, 0o600)
    _write(ctx.state / f"{st['id']}.known", f"{st['address']} {host_public}\n", 0o600)
    vmid = int(st["vmid"])
    made = guest_vm.create(
        guest_vm.Request(
            action="create", name=req.name, bridge=st["bridge"], address=address, gateway=gateway,
            nameservers=nameservers, storage=st["storage"], memory_mb=req.memory_mb,
            cores=req.cores, disk_gb=req.disk_gb, data_gb=int(st["data_gb"]),
            id_from=vmid, id_to=vmid, host_key=SecretStr(host_private),
            host_key_public=host_public, setup_key=setup_public, data_mount="/var/lib/opstend",
        ).checked(),
        ctx.run, shared._meminfo, shared._resolv_conf,
    )  # fmt: skip
    st["storage"] = made.get("storage", st["storage"])
    save(ctx, st)
    ctx.run(["qm", "set", str(vmid), "--startup", "order=1"], check=False)
    _wait(ctx, lambda: _up(ctx, st), 600, "the VM's network")
    gexec(ctx, st, ["cloud-init", "status", "--wait"], check=False, timeout=1500)
    gexec(ctx, st, ["mountpoint", "-q", DATA_MOUNT])
    guest_vm.finish(guest_vm.Request(action="finish", vmid=vmid), ctx.run)


def _install_in_guest(ctx: Ctx, st: dict[str, Any], wheel: Path, args: list[str]) -> None:
    folder = "/root/opstend-install"
    gexec(ctx, st, ["mkdir", "-p", folder])
    push(ctx, st, wheel, f"{folder}/{wheel.name}")
    with tempfile.TemporaryDirectory(prefix="opstend-core-") as tmp:
        script = Path(tmp) / "install.sh"
        script.write_bytes(installer())
        push(ctx, st, script, f"{folder}/install.sh")
    argv = ["sh", f"{folder}/install.sh", "--wheel", f"{folder}/{wheel.name}", *args]
    gexec(ctx, st, argv, timeout=1800)
    gexec(ctx, st, ["rm", "-rf", folder], check=False)


def create(ctx: Ctx, req: Request) -> dict[str, Any]:
    if not ctx.pve.is_dir():
        raise Refused("this machine is not a Proxmox VE server")
    net = host_network(ctx, req.bridge)
    facts = old_facts(ctx) if req.mode == "move" else {}
    data_gb = req.data_gb or data_size_gb(facts)
    vm = req.kind == "vm"
    if vm:
        try:
            store = shared.disk_storage(ctx.run, req.storage, req.disk_gb + data_gb)
        except RuntimeError as exc:
            raise Refused(i18n.said(exc)) from exc
        template = ""
    else:
        store = rootdir_storage(ctx, req.storage, req.disk_gb + data_gb)
        template = template_name(ctx, req.template_storage)[1]
    vmid = pick_vmid(ctx, req)
    gateway = req.gateway or net["gateway"]
    if not gateway:
        raise Refused("no gateway is known; name one")
    if req.address == "auto":
        address = free_address(ctx, net)
    else:
        address = req.address
        check_free(ctx, {**net, "gateway": gateway}, address)
    nameservers = req.nameservers or _resolvers()
    ip, prefix = address.split("/")
    wheel = own_wheel(ctx)
    ensure_pool(ctx)
    st: dict[str, Any] = {
        "id": secrets.token_hex(6),
        "state": "creating",
        "mode": req.mode,
        "kind": req.kind,
        "vmid": vmid,
        "name": req.name,
        "address": ip,
        "prefix": int(prefix),
        "gateway": gateway,
        "bridge": net["bridge"],
        "storage": store,
        "data_gb": data_gb,
        "host_address": ctx.layout.host_address or net["host"],
        "version": own_version(ctx),
        "created": ctx.now(),
    }
    save(ctx, st)
    try:
        if vm:
            _make_vm(ctx, st, req, f"{ip}/{prefix}", gateway, nameservers)
        else:
            with pct.open_to_guest(ctx.lxc_dir, vmid):
                ctx.run(
                    [
                        "pct", "create", str(vmid), template,
                        "--hostname", req.name, "--unprivileged", "1", "--features", "nesting=1",
                        "--cores", str(req.cores), "--memory", str(req.memory_mb), "--swap", "0",
                        "--rootfs", f"{store}:{req.disk_gb}",
                        "--mp0", f"{store}:{data_gb},mp={DATA_MOUNT},backup=0",
                        "--net0", f"name=eth0,bridge={net['bridge']},ip={address},gw={gateway},type=veth",
                        *(["--nameserver", " ".join(nameservers)] if nameservers else []),
                        "--tags", TAG, "--pool", POOL, "--onboot", "1", "--startup", "order=1",
                        "--description", "OpsTend's own container. Made and run by OpsTend.",
                    ],
                    timeout=600,
                )  # fmt: skip
            ctx.run(["pct", "start", str(vmid)], timeout=120)
            _wait(ctx, lambda: _up(ctx, st), 90, "the container's network")
            _name_servers(ctx, st, nameservers, gateway)
        args = ["--name", req.name, "--address", ip, "--site", req.site]
        args += ["--stage"] if req.mode == "move" else []
        args += ["--lose-newer-settings"]  # a guest of our own: nothing of it is to lose
        _install_in_guest(ctx, st, wheel, args)
    except BaseException as exc:
        note(st, f"making the container failed: {str(exc)[-200:]}", ctx.now())
        st["state"] = "failed"
        save(ctx, st)
        with contextlib.suppress(Exception):
            destroy(ctx, st)
        raise
    st["state"] = "staged" if req.mode == "move" else "running"
    note(st, f"{req.kind} {vmid} made at {ip}", ctx.now())
    save(ctx, st)
    ensure_sweeper(ctx)
    out: dict[str, Any] = {
        k: st[k]
        for k in ("id", "vmid", "name", "address", "state", "version", "storage", "data_gb")
    }
    if req.mode == "new":
        # no forward of this server's address: nobody knows OpsTend under it, and the
        # server itself could not join any more, as its address would lead to the guest
        code = gexec(ctx, st, [OWN, "setup-code"], check=False).strip()
        out["setup_code"] = code
        out["url"] = f"https://{ip}:{WEB_PORT}/#/setup?code={code}"
        # what the browser's warning is compared with
        said = gexec(
            ctx, st,
            ["openssl", "x509", "-in", "/etc/opstend/tls.crt", "-noout", "-fingerprint",
             "-sha256"],
            check=False,
        )  # fmt: skip
        out["certificate_sha256"] = said.strip().partition("=")[2]
    return out


# -- the server of a new installation -----------------------------------------------------


def carried(ctx: Ctx, id_: str = "") -> dict[str, Any]:
    """The guest a new installation on this server made (`mode: new`)."""
    found = [
        m
        for m in all_moves(ctx)
        if m.get("mode") == "new" and m.get("state") == "running" and m["id"] == (id_ or m["id"])
    ]
    if not found:
        raise Refused("this server has no container or VM of a new OpsTend")
    return max(found, key=lambda m: float(m.get("created") or 0))


def _release(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", text)[:3])


def repair(ctx: Ctx, req: Request) -> dict[str, Any]:
    """An installation made earlier, brought to where a new one starts: the old address is
    no longer forwarded (with it the server could not join, and OpsTend saved nothing
    any more), and the guest has at least this server's release. Harmless to repeat."""
    st = carried(ctx, req.id)
    drop_forward(ctx)
    wheel = own_wheel(ctx)
    there = _release(gexec(ctx, st, [OWN, "--version"], check=False))
    if not there:
        # not "older": it may well be newer, and putting ours over it would lose what it holds
        raise Refused(
            "the OpsTend in the guest does not say its version (is the guest running?); "
            "nothing was changed in it"
        )
    updated = there < _release(own_version(ctx))
    if updated:
        _install_in_guest(ctx, st, wheel, [])  # never over what a newer release kept
        st["version"] = own_version(ctx)
        note(st, f"updated to {st['version']} from the server", ctx.now())
        save(ctx, st)
    return {"id": st["id"], "address": st["address"], "updated": updated}


def _has_joined(ctx: Ctx, st: dict[str, Any]) -> bool:
    return gexec(ctx, st, [OWN, "carrier", "--joined"], check=False).strip() == "yes"


def join_server(ctx: Ctx, req: Request) -> dict[str, Any]:
    """This server joins the OpsTend in its guest as a managed node (`opstend.carrier`):
    its agent is there already, now its service starts with a code only the guest gives
    root. When it does not get there, the server is left as before, to be tried again."""
    st = carried(ctx, req.id)
    lay = ctx.layout
    member = lay.data / "cluster" / "node.crt"
    if member.exists():
        # it may have got that far in a run that was given up: its service runs from now on
        old_run(ctx, ["systemctl", "enable", "--now", lay.service], timeout=120)
        # it needs a moment to be heard; a member that is not this carrier never says yes
        with contextlib.suppress(Refused):
            _wait(ctx, lambda: _has_joined(ctx, st), 120, "the server joining OpsTend")
        return {"joined": _has_joined(ctx, st), "already": True}
    node = read_config(lay).get("node") or {}
    code = gexec(
        ctx, st,
        [OWN, "carrier", "--node", str(node["id"]), "--address", str(node["address"]),
         "--vmid", str(st["vmid"]), "--guest", str(st["name"])],
        timeout=120,
    ).strip()  # fmt: skip
    token = lay.etc / "secrets" / "join-token"
    _write(token, code + "\n")
    try:
        old_run(ctx, ["chown", "opstend:opstend", str(token)])
        old_run(ctx, ["systemctl", "enable", lay.service])
        old_run(ctx, ["systemctl", "restart", lay.service], timeout=120)
        _wait(ctx, lambda: _has_joined(ctx, st), 120, "the server joining OpsTend")
    except BaseException:
        if not member.exists():  # once it is a member it stays one: keep it running
            old_run(ctx, ["systemctl", "disable", "--now", lay.service], check=False)
        token.unlink(missing_ok=True)
        raise
    note(st, "the server joined as a managed node", ctx.now())
    save(ctx, st)
    return {"joined": True, "already": False}


# -- the forward of the old address -------------------------------------------------------


def forward_rules(host: str, guest: str, ports: tuple[tuple[str, int, int], ...]) -> str:
    """nftables text: what reaches `host` on the controller's ports goes to `guest`. Its own
    table, so nothing else is touched. The source is rewritten to the host, so that the
    answers return through it."""
    pre = "\n".join(f"    ip daddr {host} {p} dport {n} dnat to {guest}:{g}" for p, n, g in ports)
    post = "\n".join(f"    ip daddr {guest} {p} dport {g} masquerade" for p, _n, g in ports)
    return (
        "table ip opstend_core {\n"
        "  chain prerouting {\n    type nat hook prerouting priority dstnat; policy accept;\n"
        f"{pre}\n  }}\n"
        "  chain output {\n    type nat hook output priority -100; policy accept;\n"
        f"{pre}\n  }}\n"
        "  chain postrouting {\n    type nat hook postrouting priority srcnat; policy accept;\n"
        f"{post}\n  }}\n}}\n"
    )


def apply_forward(ctx: Ctx, st: dict[str, Any], lay: Layout) -> None:
    text = forward_rules(str(st["host_address"]), str(st["address"]), lay.ports)
    path = ctx.state / "forward.nft"
    _write(path, text)
    ctx.run(["nft", "delete", "table", "ip", "opstend_core"], check=False)
    ctx.run(["nft", "-f", str(path)])
    unit = (
        "[Unit]\nDescription=OpsTend: the old address keeps reaching OpsTend\n"
        "After=network-online.target\nWants=network-online.target\n\n[Service]\nType=oneshot\n"
        f"RemainAfterExit=yes\nExecStart=/usr/sbin/nft -f {path}\n"
        "ExecStop=-/usr/sbin/nft delete table ip opstend_core\n\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )
    _write(Path(f"/etc/systemd/system/{FORWARD_UNIT}.service"), unit, 0o600)
    ctx.run(["systemctl", "daemon-reload"])
    ctx.run(["systemctl", "enable", f"{FORWARD_UNIT}.service"])


def drop_forward(ctx: Ctx) -> None:
    ctx.run(["nft", "delete", "table", "ip", "opstend_core"], check=False)
    ctx.run(["systemctl", "disable", f"{FORWARD_UNIT}.service"], check=False)
    Path(f"/etc/systemd/system/{FORWARD_UNIT}.service").unlink(missing_ok=True)
    (ctx.state / "forward.nft").unlink(missing_ok=True)
    ctx.run(["systemctl", "daemon-reload"], check=False)


def ensure_sweeper(ctx: Ctx) -> None:
    """A timer that outlives a reboot: it settles a move the host restarted in."""
    command = own_command(ctx)
    service = (
        "[Unit]\nDescription=OpsTend: settle a move of the controller into its container\n\n"
        f"[Service]\nType=oneshot\nExecStart={command} core-guest --run sweep\n"
    )
    timer = (
        "[Unit]\nDescription=OpsTend: settle a move of the controller\n\n"
        "[Timer]\nOnBootSec=2min\nOnUnitActiveSec=1min\nAccuracySec=10s\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    _write(Path(f"/etc/systemd/system/{SWEEP_UNIT}.service"), service, 0o600)
    _write(Path(f"/etc/systemd/system/{SWEEP_UNIT}.timer"), timer, 0o600)
    ctx.run(["systemctl", "daemon-reload"])
    ctx.run(["systemctl", "enable", "--now", f"{SWEEP_UNIT}.timer"])


def drop_sweeper(ctx: Ctx) -> None:
    ctx.run(["systemctl", "disable", "--now", f"{SWEEP_UNIT}.timer"], check=False)
    for suffix in ("service", "timer"):
        Path(f"/etc/systemd/system/{SWEEP_UNIT}.{suffix}").unlink(missing_ok=True)
    ctx.run(["systemctl", "daemon-reload"], check=False)


# -- copying the controller ---------------------------------------------------------------


def _id_of(text: str, name: str) -> int | None:
    for line in text.splitlines():
        parts = line.split(":")
        if len(parts) > 2 and parts[0] == name:
            return int(parts[2])
    return None


def copy_owned(
    source: Path, target: Path, owner: Callable[[int, int], tuple[int, int]] | None = None
) -> None:
    """`source` as `target`: files, folders and links, with their modes and times, and the
    owner `owner` makes of the old one (as it is; sockets and the like are left out)."""
    stat = source.lstat()
    if source.is_symlink():
        target.unlink(missing_ok=True)
        os.symlink(os.readlink(source), target)
    elif source.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        for child in sorted(source.iterdir()):
            copy_owned(child, target / child.name, owner)
        shutil.copystat(source, target)
    elif source.is_file():
        shutil.copyfile(source, target)
        shutil.copystat(source, target)
    else:
        return
    uid, gid = owner(stat.st_uid, stat.st_gid) if owner else (stat.st_uid, stat.st_gid)
    os.lchown(target, uid, gid)


def into_container(
    src_base: int, old: tuple[int, int], new: tuple[int, int], dst_base: int
) -> Callable[[int, int], tuple[int, int]]:
    """How the owner of a file of the old machine becomes the owner inside the container:
    the numbers on disk are the old machine's (`src_base` and its ids); the controller's
    user and group become the container's own, every other id (root) stays itself."""

    def one(value: int, was: int, now: int) -> int:
        logical = max(value - src_base, 0)
        return dst_base + (now if logical == was else logical)

    return lambda uid, gid: (one(uid, old[0], new[0]), one(gid, old[1], new[1]))


def clear(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        for child in path.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()


def new_config(old: dict[str, Any], st: dict[str, Any]) -> str:
    """The controller's settings in the container: its own name and address and the usual
    ports (the old address forwards them); the rest as it was (cluster, integrations,
    Directory)."""
    import yaml

    cfg = json.loads(json.dumps(old))
    cfg.setdefault("node", {})
    cfg["node"]["name"] = st["name"]
    cfg["node"]["address"] = st["address"]
    cfg["listen"] = {**(cfg.get("listen") or {}), "web": f"0.0.0.0:{WEB_PORT}"}
    cfg["listen"]["cluster"] = f"0.0.0.0:{CLUSTER_PORT}"
    cfg["data_dir"] = DATA_MOUNT
    return str(yaml.safe_dump(cfg, sort_keys=False))


def _port(listen: dict[str, Any], key: str, default: int) -> int:
    found = str(listen.get(key) or "").rpartition(":")[2]
    return int(found) if found.isdigit() else default


def managed_config(old: dict[str, Any], st: dict[str, Any], token_file: Path) -> str:
    """The host's settings once it is a managed node under the controller in the container.
    The old ports now belong to the forward, so the node listens on its own: the web app
    on this machine only, the cluster port one higher."""
    import yaml

    node_cfg = dict(old.get("node") or {})
    node_cfg.update(id=st["host_node"], name=st["host_name"])
    listen = dict(old.get("listen") or {})
    cfg: dict[str, Any] = {
        "node": {
            k: node_cfg[k]
            for k in ("id", "name", "address", "site", "manage_self")
            if k in node_cfg
        },
        "listen": {
            "web": f"127.0.0.1:{_port(listen, 'web', WEB_PORT)}",
            "cluster": f"0.0.0.0:{_port(listen, 'cluster', CLUSTER_PORT) + 1}",
        },
        "cluster": {"join_token_file": str(token_file)},
        "data_dir": old.get("data_dir") or DATA_MOUNT,
    }
    return str(yaml.safe_dump(cfg, sort_keys=False))


def digest(key: str, nonce: str) -> str:
    return hmac.new(bytes.fromhex(key), nonce.encode(), hashlib.sha256).hexdigest()


# -- the move -----------------------------------------------------------------------------


def own_command(ctx: Ctx) -> str:
    if ctx.command:
        return ctx.command
    found = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else OWN
    return found if os.path.basename(found) == "opstend" and os.path.isfile(found) else OWN


def guest_state(ctx: Ctx, st: dict[str, Any]) -> str:
    out = ctx.run(["qm" if is_vm(st) else "pct", "status", str(st["vmid"])], check=False)
    return out.split(":")[-1].strip() if ":" in out else ""


def cutover(ctx: Ctx, req: Request) -> dict[str, Any]:
    """Arm the way back and start the work on the host; return at once."""
    with locked(ctx, req.id):
        st = load(ctx, req.id)
        if st.get("state") != "staged":
            raise Refused(f"the move is {st.get('state')}, not ready to start")
        facts = old_facts(ctx)
        if not facts["running"]:
            raise Refused("the OpsTend to move is not running")
        if guest_state(ctx, st) != "running":
            raise Refused(f"the {st.get('kind', 'container')} is not running")
        st.update(
            state="starting", key=secrets.token_hex(32), seconds=req.seconds,
            until=ctx.now() + req.seconds, hold_days=req.hold_days, confirm=req.confirm,
            host_node=req.host_node, host_name=req.host_name, site=req.site, old=facts,
        )  # fmt: skip
        _write(ctx.state / f"{req.id}.token", req.host_token.get_secret_value(), 0o600)
        note(st, "the way back is armed; the move starts", ctx.now())
        save(ctx, st)
        command = own_command(ctx)
        try:
            ctx.run(
                [
                    "systemd-run", f"--unit=opstend-core-deadline-{req.id}",
                    f"--on-active={req.seconds}s", "--timer-property=AccuracySec=1s",
                    "--collect", "--quiet", command, "core-guest", "--run", "deadline", req.id,
                ]
            )  # fmt: skip
            ctx.run(
                [
                    "systemd-run", f"--unit=opstend-core-work-{req.id}", "--collect", "--quiet",
                    command, "core-guest", "--run", "work", req.id,
                ]
            )  # fmt: skip
        except (subprocess.CalledProcessError, OSError):
            stop_timers(ctx, req.id)
            st["state"] = "staged"
            save(ctx, st)
            raise
    return {"state": "starting", "seconds": req.seconds, "id": req.id}


def work(ctx: Ctx, id_: str) -> None:
    """The move itself, run on the host and not by the controller that is being moved."""
    with locked(ctx, id_):
        st = load(ctx, id_)
        if st.get("state") != "starting":
            return
        try:
            _move(ctx, st)
        except Exception as exc:
            reason = f"the move failed: {str(exc).strip()[-250:]}"
            note(st, reason, ctx.now())
            save(ctx, st)
            _take_back(ctx, st, reason)


def _fill_container(ctx: Ctx, st: dict[str, Any], old_cfg: dict[str, Any], vpn_text: str) -> None:
    """The container's disk gets what the controller holds (it is stopped, and mounted here
    for the copy), then it starts."""
    lay = ctx.layout
    vmid = int(st["vmid"])
    ctx.run(["pct", "shutdown", str(vmid), "--timeout", "60", "--forceStop", "1"], timeout=150)
    ctx.run(["pct", "mount", str(vmid)])
    root = Path(f"/var/lib/lxc/{vmid}/rootfs")
    try:
        new = (
            _id_of((root / "etc/passwd").read_text(), "opstend"),
            _id_of((root / "etc/group").read_text(), "opstend"),
        )
        old = (
            _id_of((lay.root / "etc/passwd").read_text(), "opstend"),
            _id_of((lay.root / "etc/group").read_text(), "opstend"),
        )
        if None in new or None in old:
            raise Refused("the user opstend is missing on one of the two machines")
        pair_new, pair_old = (
            (int(new[0] or 0), int(new[1] or 0)),
            (int(old[0] or 0), int(old[1] or 0)),
        )
        data, etc = root / DATA_MOUNT.lstrip("/"), root / "etc/opstend"
        owner = into_container(lay.uid_base, pair_old, pair_new, BASE_ID)
        clear(data)
        copy_owned(lay.data, data, owner)
        clear(etc / "secrets")
        for name in (*CONFIG_FILES, "secrets"):
            if (lay.etc / name).exists():
                copy_owned(lay.etc / name, etc / name, owner)
        # what the host writes itself belongs to root, like in the old settings
        for name, text in (
            ("opstend.yaml", new_config(old_cfg, st)),
            *((("vpn.json", vpn_text),) if vpn_text else ()),
        ):
            _write(etc / name, text, 0o600)
            if name == "opstend.yaml":
                os.lchown(etc / name, BASE_ID + pair_new[0], BASE_ID + pair_new[1])
            else:
                os.lchown(etc / name, BASE_ID, BASE_ID)
        marker = {
            "id": st["id"], "role": "guest", "state": "cutover", "key": st["key"],
            "confirm": st["confirm"], "until": st["until"], "host_name": st["host_name"],
            "old_name": str((old_cfg.get("node") or {}).get("name") or ""),
            "hold_days": st["hold_days"], "address": st["address"],
        }  # fmt: skip
        _write(data / MARKER, json.dumps(marker), 0o600)
        os.lchown(data / MARKER, BASE_ID + pair_new[0], BASE_ID + pair_new[1])
    finally:
        ctx.run(["pct", "unmount", str(vmid)], check=False)
    ctx.run(["pct", "start", str(vmid)], timeout=120)
    _wait(ctx, lambda: _up(ctx, st), 90, "the container's network")


def _fill_vm(ctx: Ctx, st: dict[str, Any], old_cfg: dict[str, Any], vpn_text: str) -> None:
    """The same for the VM, which keeps running: what the controller holds is streamed into
    its data disk (a tar, by names), and the settings, the marker and the VPN are written."""
    lay = ctx.layout
    old = (
        _id_of((lay.root / "etc/passwd").read_text(), "opstend"),
        _id_of((lay.root / "etc/group").read_text(), "opstend"),
    )
    if None in old:
        raise Refused("the user opstend is missing on the old machine")
    gexec(ctx, st, ["systemctl", "stop", "opstend.service"], check=False, timeout=120)
    keep = "! -name lost+found"
    gexec(
        ctx, st,
        ["sh", "-c", f"find {DATA_MOUNT} -mindepth 1 -maxdepth 1 {keep} -exec rm -rf {{}} +"],
    )  # fmt: skip
    stream(ctx, st, ["tar", "-C", str(lay.data), "-cf", "-", "."],
           ["tar", "-C", DATA_MOUNT, "-xpf", "-"])  # fmt: skip
    gexec(ctx, st, ["rm", "-rf", "/etc/opstend/secrets"])
    names = [n for n in (*CONFIG_FILES, "secrets") if (lay.etc / n).exists()]
    if names:
        stream(ctx, st, ["tar", "-C", str(lay.etc), "-cf", "-", *names],
               ["tar", "-C", "/etc/opstend", "-xpf", "-"])  # fmt: skip
    # a name the VM does not know came over as the old number: it is the controller's
    for flag, number, who in (("-uid", old[0], "opstend"), ("-gid", old[1], ":opstend")):
        gexec(
            ctx, st,
            ["sh", "-c", f"find {DATA_MOUNT} /etc/opstend {flag} {number} -exec chown -h {who} {{}} +"],
        )  # fmt: skip
    for name, text in (
        ("opstend.yaml", new_config(old_cfg, st)),
        *((("vpn.json", vpn_text),) if vpn_text else ()),
    ):
        owner = "opstend:opstend" if name == "opstend.yaml" else "root:root"
        gexec(ctx, st, ["tee", f"/etc/opstend/{name}"], input=text, timeout=60)
        gexec(ctx, st, ["chown", owner, f"/etc/opstend/{name}"])
        gexec(ctx, st, ["chmod", "0600", f"/etc/opstend/{name}"])
    marker = {
        "id": st["id"], "role": "guest", "state": "cutover", "key": st["key"],
        "confirm": st["confirm"], "until": st["until"], "host_name": st["host_name"],
        "old_name": str((old_cfg.get("node") or {}).get("name") or ""),
        "hold_days": st["hold_days"], "address": st["address"],
    }  # fmt: skip
    target = f"{DATA_MOUNT}/{MARKER}"
    gexec(ctx, st, ["tee", target], input=json.dumps(marker), timeout=60)
    gexec(ctx, st, ["chown", "opstend:opstend", target])
    gexec(ctx, st, ["chmod", "0600", target])


def _move(ctx: Ctx, st: dict[str, Any]) -> None:
    lay = ctx.layout
    old_cfg = read_config(lay)
    vpn_text = ""
    if (lay.etc / "vpn.json").is_file():
        vpn_text = (lay.etc / "vpn.json").read_text()
        _write(ctx.state / f"{st['id']}.vpn", vpn_text, 0o600)
        st["vpn"] = True
    # 1. the old controller stops, and its VPN with it: the container brings the VPN up
    old_run(ctx, ["systemctl", "stop", lay.service])
    st["old_stopped"] = True
    save(ctx, st)
    if vpn_text:
        old_run(ctx, [lay.own, "vpn-apply"], input=json.dumps({"role": "off"}))
        note(st, "the host's VPN is down", ctx.now())
    # 2. the guest gets what the controller holds, and the controller starts there
    if is_vm(st):
        _fill_vm(ctx, st, old_cfg, vpn_text)
    else:
        _fill_container(ctx, st, old_cfg, vpn_text)
    # its web certificate names every address
    gexec(
        ctx, st,
        [OWN, "web-certificate", "--renew",
         *[a for n in (st["address"], st["host_address"], st["name"]) for a in ("--address", n)]],
        check=False, timeout=60,
    )  # fmt: skip
    gexec(ctx, st, ["systemctl", "restart", "opstend.service"], check=False, timeout=120)
    if vpn_text:
        gexec(ctx, st, [OWN, "vpn-apply"], input=vpn_text, check=False, timeout=600)
    st["state"] = "waiting"
    note(st, "the container runs the controller; waiting for its confirmation", ctx.now())
    save(ctx, st)
    apply_forward(ctx, st, lay)
    ctx.run(
        [
            "systemd-run", f"--unit=opstend-core-poll-{st['id']}", "--on-active=5s",
            "--on-unit-active=5s", "--timer-property=AccuracySec=1s", "--collect", "--quiet",
            own_command(ctx), "core-guest", "--run", "poll", st["id"],
        ]
    )  # fmt: skip


def stop_timers(ctx: Ctx, id_: str) -> None:
    for name in (f"opstend-core-poll-{id_}", f"opstend-core-deadline-{id_}"):
        ctx.run(["systemctl", "stop", f"{name}.timer"], check=False)


# -- confirmation, or the way back --------------------------------------------------------


def asked(ctx: Ctx, st: dict[str, Any]) -> bool:
    """Whether the controller in the container proved that it is healthy and stays."""
    nonce = secrets.token_hex(16)
    found = ctx.ask(f"https://{st['address']}:{WEB_PORT}", nonce)
    proof = str((found or {}).get("proof") or "")
    return bool(proof) and hmac.compare_digest(proof, digest(str(st["key"]), nonce))


def poll(ctx: Ctx, id_: str, *, deadline: bool = False) -> str:
    """One look: confirmed, or (at the deadline, or when the host has not seen it) back."""
    with locked(ctx, id_):
        st = load(ctx, id_)
        if st.get("state") not in ("waiting", "starting"):
            stop_timers(ctx, id_)
            return str(st.get("state"))
        if st["state"] == "waiting" and asked(ctx, st):
            _finish(ctx, st)
            return "confirmed"
        if deadline or ctx.now() > float(st.get("until") or 0) + 30:
            _take_back(ctx, st, "the new controller did not confirm in time")
            return "rolled_back"
        return str(st["state"])


def _finish(ctx: Ctx, st: dict[str, Any]) -> None:
    """The move is final: the host becomes a managed node, the old copy waits. From the first
    change on, the way back puts the old copy back; a failure on the way takes the move back."""
    try:
        _demote(ctx, st)
    except Exception as exc:
        reason = f"the host could not be made a managed node: {str(exc).strip()[-200:]}"
        note(st, reason, ctx.now())
        _take_back(ctx, st, reason)
        return
    if is_vm(st):
        _drop_login(ctx, st)
    st["state"] = "confirmed"
    st["confirmed"] = ctx.now()
    st["hold_until"] = ctx.now() + float(st["hold_days"]) * 86400
    note(st, "confirmed: the host is a managed node; the old copy is kept", ctx.now())
    save(ctx, st)
    if float(st["hold_days"]) == 0:
        _cleanup(ctx, st)


def _drop_login(ctx: Ctx, st: dict[str, Any]) -> None:
    """The VM's one-off login goes away once the move is final (best effort: the VM is not
    reached again)."""
    with contextlib.suppress(Exception):
        gexec(
            ctx, st,
            ["sh", "-c", f"rm -f /home/{SETUP_USER}/.ssh/authorized_keys /etc/sudoers.d/90-cloud-init-users"],
            timeout=60,
        )  # fmt: skip
    forget_login(ctx, str(st["id"]))


def _demote(ctx: Ctx, st: dict[str, Any]) -> None:
    lay = ctx.layout
    stop_timers(ctx, st["id"])
    old_cfg = read_config(lay)
    keep = ctx.state / f"{st['id']}.old"
    st["demoted"] = True
    save(ctx, st)
    keep.mkdir(parents=True, exist_ok=True, mode=0o700)
    # the old copy: the data folder (moved, so that it is never used by mistake) and the
    # settings and secrets (copied)
    for name in (*CONFIG_FILES, "secrets"):
        source = lay.etc / name
        if source.exists() and not (keep / "etc" / name).exists():
            (keep / "etc").mkdir(parents=True, exist_ok=True)
            copy_owned(source, keep / "etc" / name)
    stat = lay.data.stat()
    if not (keep / "data").exists():
        shutil.move(str(lay.data), str(keep / "data"))
        lay.data.mkdir(mode=0o750)
        os.chown(lay.data, stat.st_uid, stat.st_gid)
        os.chmod(lay.data, stat.st_mode & 0o7777)
    # the host as a managed node: its own id and name, the join code, nothing else
    cfg_stat = (lay.etc / "opstend.yaml").stat()
    token = lay.etc / "secrets" / "join-token"
    (lay.etc / "opstend.yaml").write_text(managed_config(old_cfg, st, token))
    clear(lay.etc / "secrets")
    token.write_text((ctx.state / f"{st['id']}.token").read_text())
    os.chmod(token, 0o600)
    os.chown(token, cfg_stat.st_uid, cfg_stat.st_gid)
    (lay.etc / "directory-ca.pem").unlink(missing_ok=True)
    old_run(ctx, ["systemctl", "start", lay.service])
    (ctx.state / f"{st['id']}.token").unlink(missing_ok=True)


def _take_back(ctx: Ctx, st: dict[str, Any], reason: str) -> None:
    """The way back: the container stops, the old address answers by itself again, the old
    controller starts. Every step is tried even when an earlier one failed."""
    lay = ctx.layout
    stop_timers(ctx, st["id"])
    (ctx.state / f"{st['id']}.token").unlink(missing_ok=True)
    st["state"] = "rolling_back"
    note(st, f"going back: {reason}", ctx.now())
    save(ctx, st)
    problems: list[str] = []

    def attempt(what: str, fn: Callable[[], Any]) -> None:
        try:
            fn()
        except Exception as exc:
            problems.append(f"{what}: {str(exc).strip()[-120:]}")

    attempt(
        "stop the container",
        lambda: ctx.run(
            ["qm" if is_vm(st) else "pct", "stop", str(st["vmid"])], check=False, timeout=180
        ),
    )
    attempt("remove the forward", lambda: drop_forward(ctx))
    keep = ctx.state / f"{st['id']}.old"
    if st.get("demoted") or (keep / "data").is_dir():
        old_run(ctx, ["systemctl", "stop", lay.service], check=False)
        if (keep / "data").is_dir():

            def restore() -> None:
                shutil.rmtree(lay.data, ignore_errors=True)
                shutil.move(str(keep / "data"), str(lay.data))
                for name in (*CONFIG_FILES, "secrets"):
                    source = keep / "etc" / name
                    target = lay.etc / name
                    if target.is_dir():
                        shutil.rmtree(target)
                    if source.exists():
                        copy_owned(source, target)

            attempt("restore the old data", restore)
        attempt("restore the settings", lambda: _restore_yaml(ctx, st))
    if st.get("vpn") and (ctx.state / f"{st['id']}.vpn").is_file():
        text = (ctx.state / f"{st['id']}.vpn").read_text()
        attempt(
            "bring the VPN back",
            lambda: old_run(ctx, [lay.own, "vpn-apply"], input=text, timeout=300),
        )
    attempt("leave a note for the old controller", lambda: _leave_note(ctx, st, reason))
    if st.get("old_stopped") or st.get("demoted"):
        attempt(
            "start the old controller", lambda: old_run(ctx, ["systemctl", "start", lay.service])
        )
    st["state"] = "rolled_back"
    st["problems"] = problems
    st["finished"] = ctx.now()
    note(
        st,
        "back to the old controller" + (f" ({'; '.join(problems)})" if problems else ""),
        ctx.now(),
    )
    if not problems:  # the old copy is back in place; its secrets must not stay around
        shutil.rmtree(keep, ignore_errors=True)
        (ctx.state / f"{st['id']}.vpn").unlink(missing_ok=True)
        forget_login(ctx, str(st["id"]))
    save(ctx, st)
    if problems:
        raise Refused("the way back had problems: " + "; ".join(problems))


def _restore_yaml(ctx: Ctx, st: dict[str, Any]) -> None:
    source = ctx.state / f"{st['id']}.old" / "etc" / "opstend.yaml"
    if source.is_file():
        shutil.copy2(source, ctx.layout.etc / "opstend.yaml")


def _leave_note(ctx: Ctx, st: dict[str, Any], reason: str) -> None:
    folder = ctx.layout.data
    if not folder.is_dir():
        return
    stat = folder.stat()
    path = folder / MARKER
    path.write_text(
        json.dumps({"id": st["id"], "role": "host", "state": "rolled_back", "reason": reason})
    )
    os.chown(path, stat.st_uid, stat.st_gid)
    os.chmod(path, 0o600)


# -- the rest of the actions ----------------------------------------------------------------


def back(ctx: Ctx, req: Request) -> dict[str, Any]:
    with locked(ctx, req.id):
        st = load(ctx, req.id)
        if st.get("state") not in ("starting", "waiting", "confirmed"):
            raise Refused(f"the move is {st.get('state')}; there is nothing to take back")
        _take_back(ctx, st, "asked for")
        return {"state": "rolled_back"}


def _cleanup(ctx: Ctx, st: dict[str, Any]) -> None:
    shutil.rmtree(ctx.state / f"{st['id']}.old", ignore_errors=True)
    for suffix in ("vpn", "token"):
        (ctx.state / f"{st['id']}.{suffix}").unlink(missing_ok=True)
    st["state"] = "cleaned"
    st["cleaned"] = ctx.now()
    note(st, "the old copy is deleted", ctx.now())
    save(ctx, st)


def cleanup(ctx: Ctx, req: Request) -> dict[str, Any]:
    with locked(ctx, req.id):
        st = load(ctx, req.id)
        if st.get("state") != "confirmed":
            raise Refused(f"the move is {st.get('state')}; there is no old copy to delete")
        _cleanup(ctx, st)
        return {"state": "cleaned"}


def remove(ctx: Ctx, req: Request) -> dict[str, Any]:
    """Take the container away (a move that was never started, went back, or failed)."""
    with locked(ctx, req.id):
        st = load(ctx, req.id)
        if st.get("state") not in ("staged", "failed", "rolled_back", "creating"):
            raise Refused(f"the move is {st.get('state')}; the container is in use")
        destroy(ctx, st)
        (ctx.state / f"{st['id']}.token").unlink(missing_ok=True)
        st["state"] = "removed"
        note(st, "the container is removed", ctx.now())
        save(ctx, st)
        return {"state": "removed"}


def status(ctx: Ctx, req: Request) -> dict[str, Any]:
    st = load(ctx, req.id)
    out = {
        k: st.get(k)
        for k in (
            "id", "state", "mode", "vmid", "name", "address", "host_address", "version", "until",
            "hold_until", "confirmed", "problems", "log", "seconds", "hold_days",
        )
    }  # fmt: skip
    out["container"] = guest_state(ctx, st)
    return out


def sweep(ctx: Ctx) -> list[str]:
    """What a timer does once a minute: settle what a restart interrupted, delete old copies
    whose hold time has passed."""
    done: list[str] = []
    for st in all_moves(ctx):
        id_ = str(st["id"])
        try:
            state = str(st.get("state"))
            if state in ("waiting", "starting") and ctx.now() > float(st.get("until") or 0):
                done.append(f"{id_}: {poll(ctx, id_, deadline=True)}")
            elif state == "confirmed" and ctx.now() > float(st.get("hold_until") or 0):
                with locked(ctx, id_):
                    _cleanup(ctx, load(ctx, id_))
                done.append(f"{id_}: cleaned")
        except Exception as exc:
            done.append(f"{id_}: {str(exc)[-100:]}")
    if not any(
        m.get("state") in ("waiting", "starting", "confirmed", "staged") for m in all_moves(ctx)
    ):
        drop_sweeper(ctx)
    return done


def handle(req: Request, ctx: Ctx | None = None) -> dict[str, Any]:
    ctx = ctx or Ctx()
    req = req.checked()
    if req.action == "probe":
        return probe(ctx, req)
    if req.action == "create":
        return create(ctx, req)
    if req.action == "cutover":
        return cutover(ctx, req)
    if req.action == "status":
        return status(ctx, req)
    if req.action == "back":
        return back(ctx, req)
    if req.action == "cleanup":
        return cleanup(ctx, req)
    if req.action == "remove":
        return remove(ctx, req)
    if req.action == "repair":
        return repair(ctx, req)
    if req.action == "join-server":
        return join_server(ctx, req)
    st = load(ctx, req.id)
    if st.get("mode") == "new":
        drop_forward(ctx)
    else:
        apply_forward(ctx, st, ctx.layout)
    return {"state": st.get("state")}


def cli(
    run: list[str] | None = None,
    is_pve: Callable[[], bool] = lambda: PVE.is_dir(),
    ctx: Ctx | None = None,
) -> int:
    """`opstend core-guest` (JSON on stdin), or `--run <step> [id]` for the host's own timers."""
    if not is_pve():
        print("this machine is not a Proxmox VE server (no /etc/pve)", file=sys.stderr)
        return 2
    if os.geteuid() != 0 and ctx is None:
        print("this needs root", file=sys.stderr)
        return 2
    ctx = ctx or Ctx()
    try:
        if run:
            step, *rest = run
            if step == "sweep":
                print(json.dumps(sweep(ctx)))
            elif step in ("work", "poll", "deadline") and rest and ID.fullmatch(rest[0]):
                if step == "work":
                    work(ctx, rest[0])
                else:
                    print(poll(ctx, rest[0], deadline=step == "deadline"))
            else:
                print("not a step", file=sys.stderr)
                return 2
            return 0
        req = Request.model_validate_json(sys.stdin.read(MAX_REQUEST))
        out = handle(req, ctx)
    except ValidationError as exc:
        fields = sorted({".".join(map(str, e["loc"])) for e in exc.errors()})
        print("invalid request: " + ", ".join(fields), file=sys.stderr)  # no values: a join code
        return 2
    except Refused as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except subprocess.CalledProcessError as exc:
        print(str(exc.stderr or exc).strip()[-300:], file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError) as exc:
        print(str(exc).strip()[-300:], file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0
