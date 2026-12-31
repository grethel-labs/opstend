"""Containers of applications on a Proxmox VE server (run as root: `opstend lxc-guest`).

P3 of issue #306. Input is JSON on stdin, `action` one of the fixed ones below. The
controller never gets a free root command: everything a Proxmox container needs that only
root may write (raw LXC options, the ID range of a guest, files that hold secrets, the
guest firewall, commands inside a guest) is done here, from validated fields.

- `probe`: what this server offers (pool, storage, bridge, the firewall, tools).
- `configure`: the bridge, address range, storage and guest numbers OpsTend may use here
  (`/etc/opstend/lxc-guests.json`).
- `deploy`: make the containers of an application from their OCI images and start them,
  or make them anew from a new image and move the data volumes over (an update).
- `power`: start, stop or restart containers (the outbound proxy first).
- `destroy`: take containers away; their data stays in a stopped guest unless `purge`.
- `state`, `logs`: what a container does.
- `exec`: one command inside a container, as the user of its image (`lxc-attach`). Only
  one-off commands, checks without network and database dumps, only for guests of the
  pool `opstend`, only programs the adapter named when the guest was made, never a shell
  or an interpreter; every call is written to the audit log.
- `probe_tcp`, `probe_http`: a check of a container's port from this server.
- `backup`, `restore`: a backup of a container (and its volumes marked for backup), and a
  new container from it.

Secrets are never put into the container's settings (Proxmox shows them to everybody who
may audit a guest). They are files on this server that only root writes, bind-mounted
read-only into the guest; for software that reads a secret from an environment variable
only, a small starter reads those files into the environment of its program.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import gzip
import hashlib
import importlib
import ipaddress
import json
import logging
import math
import os
import platform
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
)

from opstend.logtext import one_line
from opstend.proxmox import lxc_seal, pct
from opstend.workloads.isolation import PRIVATE_4, PRIVATE_6

log = logging.getLogger(__name__)

POOL = "opstend"
TAG = "opstend"
SETTINGS_FILE = Path("/etc/opstend/lxc-guests.json")
STATE = Path("/var/lib/opstend-guests")
AUDIT = Path("/var/log/opstend-lxc-audit.log")
ID_RANGE = 65536
DEFAULT_BASE = 100000  # where unprivileged containers made by Proxmox start
# Where the ID ranges of the guests start: above the ranges Podman and the users of the
# host take, below 2^31. One range per guest number, so a number is never reused for
# another range while files of the first may exist.
ID_BASE = 268435456
BASE_CAPS = ("chown", "dac_override", "fowner", "setuid", "setgid", "kill")
EXTRA_CAPS = ("net_bind_service",)
PROXY_PORT = 3128
PROXY_WAIT = 60
LOW_PORTS_HOOK = "#!/bin/sh\necho 0 > /proc/sys/net/ipv4/ip_unprivileged_port_start\n"
STARTER_DIR = Path(__file__).resolve().parent / "starter"
TRIAL_TAG = "opstend-trial"
TRIAL_MEMORY_KEPT_MB = 1024  # what a trial leaves free for the server itself
TRIAL_MAX_AGE = 2 * 3600  # as long as a sandbox may live
SCRATCH = "tmp"  # the writable scratch place of a guest with a read-only root
SCRATCH_OPTIONS = "rw,nosuid,nodev,size=64m"
SCRATCH_FOLDERS = 16  # folders an image brings in /run that are made there again
STARTER_TARGET = "/.opstend/starter"
JOURNAL_WAIT = 5  # seconds one question for the state may spend on the journal, for all guests
JOURNAL_SOON = 60  # as long the journal may be about to say how a run ended
JOURNAL_AGAIN = 3600  # when to ask again where it does not say it, or takes too long
ENV_TARGET = "/.opstend/env"

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
UNIT = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
STORAGE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.-]{0,63}$")
BRIDGE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.-]{0,14}$")
IMAGE = re.compile(
    r"^[a-z0-9]+([._-][a-z0-9]+)*(:[0-9]{1,5})?(/[a-z0-9]+([._-][a-z0-9]+)*)+"
    r"(:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?$"
)
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
# What stands on a line of a container's configuration: printable characters and tabs. A
# control character or a line separator is no part of a line (`conf_line`).
NOT_ON_A_LINE = r"\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029"
UNFIT = re.compile(f"[{NOT_ON_A_LINE}]")
ENV_VALUE = re.compile(f"^[^{NOT_ON_A_LINE}]{{0,4096}}$")
CHECK_VALUE = re.compile(r"^[^\x00\n\r]{0,4096}$")  # goes to no line: it is run
# The configuration of a container holds one line for each value. What does not fit there
# goes in as a file through the starter, which reads at most this and the newline after it.
FILED_MAX = 65534
COMMAND_MAX = 1 << 20  # half of what Linux takes for the arguments and the environment
PATH = re.compile(r"^/[A-Za-z0-9_./@+=-]{0,254}$")
DEVICE = re.compile(r"^/dev/[A-Za-z0-9_./-]{1,60}$")
PROGRAM = re.compile(r"^[A-Za-z0-9_./@+-]{1,200}$")
# What `exec` refuses as a program, whatever an adapter says: shells, ways to run
# anything else (env, su, nsenter, chroot ...), interpreters and network tools.
DENIED_PROGRAMS = re.compile(
    r"(sh|bash|dash|ash|zsh|ksh|csh|tcsh|fish|busybox|env|su|sudo|doas|nsenter|chroot|"
    r"unshare|setsid|nohup|xargs|awk|gawk|mawk|sed|expect|screen|tmux|script|gdb|strace|"
    r"ltrace|python|pypy|perl|ruby|php|lua|luajit|node|nodejs|deno|bun|tclsh|wish|pwsh|"
    r"powershell|java|jshell|ssh|scp|sftp|telnet|socat|nc|ncat|netcat)[0-9._-]*",
    re.IGNORECASE,
)
EXEC_MAX_OUTPUT = 4 * 1024 * 1024
LOG_MAX_LINES = 5000
PANEL_MARK = "OPSTEND_PANEL"  # in the environment of a panel command, to find its processes
COMMAND_MARK = "OPSTEND_COMMAND"  # the same of every other command run in a container
# One byte more than the most a caller takes (the reader of a vault), so that more is seen as more.
PANEL_MAX_OUTPUT = 6 * 1024 * 1024 + 1

Run = Callable[..., "Out"]


@dataclass
class Out:
    code: int
    out: str = ""
    err: str = ""
    timed_out: bool = False


class Refused(RuntimeError):
    """A request this command will not carry out."""


class Failed(RuntimeError):
    pass


# --- the server we run on ----------------------------------------------------------------


CORE_STATE = Path("/var/lib/opstend-core-guest")


@dataclass
class Ctx:
    """Everything outside this module that a step touches, so that tests can replace it."""

    run: Run
    pve: Path = Path("/etc/pve")
    # What systemd-resolved asks itself, where resolv.conf names only its stub.
    resolved: Path = Path("/run/systemd/resolve/resolv.conf")
    state: Path = STATE
    core_state: Path = CORE_STATE  # where `core_guest` notes OpsTend's own guest
    settings_file: Path = SETTINGS_FILE
    audit: Path = AUDIT
    lock_file: Path | None = None
    panel: Callable[[list[str], bytes | None, float, str], Out] = field(
        default_factory=lambda: _run_panel
    )
    command: Callable[[list[str], bytes | None, float, str], Out] = field(
        default_factory=lambda: _run_command
    )
    now: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    connect: Callable[[str, int, float], bool] = field(default=lambda *_: False)
    http: Callable[[str, int, str, float], tuple[int, str]] = field(default=lambda *_: (0, ""))
    node: str = ""
    arch: str = ""
    starter_dir: Path = field(default=STARTER_DIR)
    etc: Path = Path("/etc")
    lxc_dir: Path = Path("/var/lib/lxc")
    meminfo: Path = Path("/proc/meminfo")
    log_dir: Path = Path("/var/log/lxc")
    has: Callable[[str], bool] = lambda program: shutil.which(program) is not None
    chown: Callable[[str, int, int], None] = field(default=lambda *_: None)
    walk_shift: Callable[[Path, int], None] = field(default=lambda *_: None)

    @property
    def conf_dir(self) -> Path:
        return self.pve / "lxc"

    def conf(self, vmid: int) -> Path:
        return self.conf_dir / f"{vmid}.conf"

    def fw(self, vmid: int) -> Path:
        return self.pve / "firewall" / f"{vmid}.fw"

    def log(self, vmid: int) -> Path:
        return self.log_dir / f"opstend-{vmid}.log"

    @property
    def meta_dir(self) -> Path:
        return self.state / "meta"

    @property
    def secrets_dir(self) -> Path:
        return self.state / "secrets"


def _run(argv: list[str], *, stdin: bytes | None = None, check: bool = True,
         timeout: float = 600) -> Out:  # fmt: skip
    done = subprocess.run(
        argv,
        input=stdin,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    out = Out(done.returncode, done.stdout.decode(errors="replace"),
              done.stderr.decode(errors="replace"))  # fmt: skip
    if check and out.code != 0:
        raise Failed(f"{argv[0]} {argv[1] if len(argv) > 1 else ''}: {out.err.strip()[-300:]}")
    return out


def _processes_of(root: int, mark: bytes, proc: Path = Path("/proc")) -> set[int]:
    """The processes of a command: those below `root`, and those that carry `mark` in
    their environment (a child that left the tree keeps it)."""
    children: dict[int, list[int]] = {}
    found: set[int] = set()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        with contextlib.suppress(OSError, ValueError, IndexError):
            parent = int((entry / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()[1])
            children.setdefault(parent, []).append(pid)
        with contextlib.suppress(OSError):
            if mark in (entry / "environ").read_bytes().split(b"\0"):
                found.add(pid)
    below = list(children.get(root, []))
    while below:
        pid = below.pop()
        found.add(pid)
        below.extend(children.get(pid, []))
    found.discard(os.getpid())
    return found


def _end(process: subprocess.Popen[bytes], mark: str) -> None:
    for _ in range(5):  # one may start another while they are looked for
        found = _processes_of(process.pid, mark.encode())
        if not found:
            break
        for pid in found:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
    process.kill()


def _run_panel(argv: list[str], stdin: bytes | None, timeout: float, mark: str,
               most: int = PANEL_MAX_OUTPUT, ends_when_full: bool = True) -> Out:  # fmt: skip
    """`_run` for a command in a container: what it prints is heard only up to a limit, and
    when it takes too long, it is ended together with its children. A command of a panel
    is ended too when it prints more than the limit."""
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)  # fmt: skip
    if not (process.stdin and process.stdout and process.stderr):
        raise Failed("the command got no pipes")
    said = (bytearray(), bytearray())
    full = threading.Event()

    def read(pipe: Any, into: bytearray) -> None:
        while chunk := pipe.read1(65536):
            into.extend(chunk[: most - len(into)])
            if ends_when_full and len(into) >= most:
                full.set()

    def write(pipe: Any) -> None:
        with contextlib.suppress(OSError):  # it may end without having read
            pipe.write(stdin or b"")
        with contextlib.suppress(OSError):
            pipe.close()

    readers = [
        threading.Thread(target=read, args=(pipe, into), daemon=True)
        for pipe, into in zip((process.stdout, process.stderr), said, strict=True)
    ]
    for thread in (*readers, threading.Thread(target=write, args=(process.stdin,), daemon=True)):
        thread.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    while process.poll() is None or any(t.is_alive() for t in readers):
        if full.is_set() or time.monotonic() > deadline:
            timed_out = not full.is_set()
            _end(process, mark)
            break
        time.sleep(0.02)
    for thread in readers:
        thread.join(timeout=5)
    code = process.wait(timeout=10)
    out, err = (bytes(x).decode(errors="replace") for x in said)
    return Out(code, out, err, timed_out=timed_out)


def _run_command(argv: list[str], stdin: bytes | None, timeout: float, mark: str) -> Out:
    """A check, a dump or an action: ended like a panel's when it takes too long, but not
    for what it prints. The limit holds any text `exec_` keeps, four bytes a character."""
    return _run_panel(argv, stdin, timeout, mark, 4 * EXEC_MAX_OUTPUT, ends_when_full=False)


def _connect(address: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((address, port), timeout=timeout):
            return True
    except OSError:
        return False


def _http(address: str, port: int, path: str, timeout: float) -> tuple[int, str]:
    import http.client

    conn = http.client.HTTPConnection(address, port, timeout=timeout)
    try:
        conn.request("GET", path, headers={"Host": address})
        reply = conn.getresponse()
        return reply.status, reply.read(65536).decode(errors="replace")
    except (OSError, http.client.HTTPException):
        return 0, ""
    finally:
        conn.close()


def _chown(path: str, uid: int, gid: int) -> None:
    os.lchown(path, uid, gid)


def _walk_shift(root: Path, delta: int) -> None:
    """Move the owner of every file below `root` (and of it) by `delta`: from the default
    range of unprivileged containers to the guest's own. Files that belong to no ID of
    that range (made by the host) stay as they are."""

    def shift(path: str | Path) -> None:
        st = os.lstat(path)
        uid, gid = st.st_uid - DEFAULT_BASE, st.st_gid - DEFAULT_BASE
        if 0 <= uid < ID_RANGE and 0 <= gid < ID_RANGE:
            os.lchown(path, st.st_uid + delta, st.st_gid + delta)

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in [*dirnames, *filenames]:
            shift(os.path.join(dirpath, name))
    shift(root)


def real_ctx() -> Ctx:
    machine = platform.machine()
    return Ctx(
        run=_run,
        connect=_connect,
        http=_http,
        node=socket.gethostname().split(".")[0],
        arch={"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine),
        chown=_chown,
        walk_shift=_walk_shift,
    )


# --- the request -------------------------------------------------------------------------


class Net(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bridge: str
    prefix: int = Field(ge=8, le=30)
    gateway: str
    first: str
    last: str
    nameservers: list[str] = Field(default_factory=list, max_length=3)
    vlan: int | None = Field(default=None, ge=1, le=4094)

    @field_validator("bridge")
    @classmethod
    def _bridge(cls, v: str) -> str:
        if not BRIDGE.fullmatch(v):
            raise ValueError("not a bridge name")
        return v

    @field_validator("gateway", "first", "last")
    @classmethod
    def _ip(cls, v: str) -> str:
        return str(ipaddress.IPv4Address(v))

    @field_validator("nameservers")
    @classmethod
    def _servers(cls, v: list[str]) -> list[str]:
        return [str(ipaddress.IPv4Address(s)) for s in v]

    def checked(self) -> Net:
        network = ipaddress.IPv4Network(f"{self.gateway}/{self.prefix}", strict=False)
        first, last = ipaddress.IPv4Address(self.first), ipaddress.IPv4Address(self.last)
        if first not in network or last not in network or int(first) > int(last):
            raise ValueError("the address range is not inside the network of the gateway")
        if int(last) - int(first) > 4096:
            raise ValueError("the address range is larger than 4096 addresses")
        return self


class Settings(BaseModel):
    """What an administrator allows OpsTend to use on this server."""

    model_config = ConfigDict(extra="forbid")

    net: Net
    storage: str = "local-lvm"  # rootfs and volumes of the guests
    template_storage: str = "local"  # where image archives are put (needs vztmpl)
    vmid_first: int = Field(default=9000, ge=100, le=999999)
    vmid_last: int = Field(default=9299, ge=100, le=999999)
    host_address: str = ""  # the server's own address on the bridge (for checks)

    @field_validator("storage", "template_storage")
    @classmethod
    def _storage(cls, v: str) -> str:
        if not STORAGE.fullmatch(v):
            raise ValueError("not a storage name")
        return v

    @field_validator("host_address")
    @classmethod
    def _host(cls, v: str) -> str:
        return str(ipaddress.IPv4Address(v)) if v else v

    def checked(self) -> Settings:
        self.net.checked()
        if self.vmid_first > self.vmid_last:
            raise ValueError("vmid_first is above vmid_last")
        return self


class File(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    content: SecretStr
    secret: bool = False  # only root may read it on the server (it is still readable inside)

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        if not PATH.fullmatch(v) or ".." in v.split("/") or v.endswith("/") or v == "/":
            raise ValueError("not a file path")
        if v.startswith(("/proc", "/sys", "/dev", "/.opstend")):
            raise ValueError("not a place for a file")
        return v


class Volume(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    path: str
    backup: bool = True
    size_gb: int = Field(default=2, ge=1, le=4096)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME.fullmatch(v):
            raise ValueError("not a volume name")
        return v

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        if not PATH.fullmatch(v) or ".." in v.split("/") or v == "/":
            raise ValueError("not a directory path")
        return v


class Port(BaseModel):
    model_config = ConfigDict(extra="forbid")

    port: int = Field(ge=1, le=65535)
    protocol: Literal["tcp", "udp"] = "tcp"
    open: bool = False  # reachable from the networks around (exposure lan or public)


class Unit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str  # the unit's full name: <application>-<service>
    service: str  # the name other units use for it
    role: Literal["service", "egress"] = "service"
    image: str  # name:tag, no registry scheme
    digest: str = ""  # sha256 of the index or manifest the image is pinned to
    cpus: float = Field(default=1.0, gt=0, le=64)
    memory_mb: int = Field(default=512, ge=16, le=1048576)
    disk_gb: int = Field(default=1, ge=1, le=512)
    user: str | None = None  # "uid[:gid]" when it differs from the image's
    command: list[str] | None = Field(default=None, max_length=64)
    env: dict[str, str] = Field(default_factory=dict)
    secret_env: dict[str, SecretStr] = Field(default_factory=dict)
    files: list[File] = Field(default_factory=list, max_length=64)
    volumes: list[Volume] = Field(default_factory=list, max_length=8)
    devices: list[str] = Field(default_factory=list, max_length=8)
    capabilities: list[str] = Field(default_factory=list, max_length=4)
    read_only: bool = True
    ports: list[Port] = Field(default_factory=list, max_length=32)
    check: list[str] | None = Field(default=None, max_length=32)
    allowed: list[str] = Field(default_factory=list, max_length=64)  # programs `exec` may run
    through_proxy: bool = False  # its way out is the application's outbound proxy
    internet: bool = False  # it may reach everything (the outbound proxy; internet egress)
    direct: list[tuple[str, int]] = Field(default_factory=list, max_length=64)
    lan: bool = False  # it may reach the local network (only asked where it has the internet)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not UNIT.fullmatch(v):
            raise ValueError("not a unit name")
        return v

    @field_validator("service")
    @classmethod
    def _service(cls, v: str) -> str:
        if not NAME.fullmatch(v):
            raise ValueError("not a service name")
        return v

    @field_validator("image")
    @classmethod
    def _image(cls, v: str) -> str:
        if not IMAGE.fullmatch(v):
            raise ValueError("not an image name with a tag")
        return v

    @field_validator("digest")
    @classmethod
    def _digest(cls, v: str) -> str:
        if v and not DIGEST.fullmatch(v):
            raise ValueError("not a sha256 digest")
        return v

    @field_validator("user")
    @classmethod
    def _user(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"[0-9]{1,9}(:[0-9]{1,9})?", v):
            raise ValueError("a user is given as a number (uid or uid:gid)")
        return v

    @field_validator("check")
    @classmethod
    def _check(cls, v: list[str] | None) -> list[str] | None:
        if v is not None and not all(CHECK_VALUE.fullmatch(x) for x in v):
            raise ValueError("not a command")
        return v

    @field_validator("env")
    @classmethod
    def _env(cls, v: dict[str, str]) -> dict[str, str]:
        for key, value in v.items():
            if not ENV_NAME.fullmatch(key) or "\x00" in value or len(value.encode()) > FILED_MAX:
                raise ValueError("not an environment variable")
        return v

    @field_validator("secret_env")
    @classmethod
    def _secret_env(cls, v: dict[str, SecretStr]) -> dict[str, SecretStr]:
        if not all(ENV_NAME.fullmatch(k) for k in v):
            raise ValueError("not an environment variable name")
        return v

    @field_validator("devices")
    @classmethod
    def _devices(cls, v: list[str]) -> list[str]:
        if not all(DEVICE.fullmatch(d) and ".." not in d for d in v):
            raise ValueError("not a device")
        return v

    @field_validator("capabilities")
    @classmethod
    def _caps(cls, v: list[str]) -> list[str]:
        if not set(v) <= set(EXTRA_CAPS):
            raise ValueError("only " + ", ".join(EXTRA_CAPS) + " may be added")
        return v

    @field_validator("allowed")
    @classmethod
    def _allowed(cls, v: list[str]) -> list[str]:
        for program in v:
            program_ok(program)
        return v

    @field_validator("direct")
    @classmethod
    def _direct(cls, v: list[tuple[str, int]]) -> list[tuple[str, int]]:
        return [(str(ipaddress.IPv4Address(a)), int(p)) for a, p in v if 0 < int(p) < 65536]


def program_ok(program: str) -> str:
    """A program `exec` may run: a name or an absolute path, never a shell or interpreter."""
    if not PROGRAM.fullmatch(program) or ".." in program.split("/"):
        raise ValueError(f"not a program: {program[:40]!r}")
    if "/" in program and not program.startswith("/"):
        raise ValueError("a program is a name or an absolute path")
    if DENIED_PROGRAMS.fullmatch(program.rsplit("/", 1)[-1]):
        raise ValueError(f"{program.rsplit('/', 1)[-1]} may not be run in a container")
    return program


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "probe",
        "suggest",
        "configure",
        "deploy",
        "power",
        "destroy",
        "state",
        "logs",
        "exec",
        "probe_tcp",
        "probe_http",
        "backup",
        "restore",
        "secrets",
        "fetch",
        "remember",
        "heal",
        "network",
    ]
    settings: Settings | None = None  # configure
    workload: str = ""
    units: list[Unit] = Field(default_factory=list, max_length=16)  # deploy
    names: list[str] = Field(default_factory=list, max_length=32)  # unit names
    hosts: dict[str, str] = Field(default_factory=dict)  # name -> address for /etc/hosts
    start: bool = True
    restart_on_boot: bool = True
    verb: Literal["start", "stop", "restart", "onboot", "noboot"] = "start"
    grace: int = Field(default=30, ge=0, le=300)
    purge: bool = False
    lines: int = Field(default=60, ge=1, le=LOG_MAX_LINES)
    argv: list[str] = Field(default_factory=list, max_length=64)
    stdin: str = ""  # base64
    mode: Literal["oneoff", "check", "dump", "panel"] = "oneoff"
    env: dict[str, str] = Field(default_factory=dict, max_length=1)  # panel: the preview only
    timeout: float = Field(default=60, gt=0, le=3600)
    port: int = Field(default=0, ge=0, le=65535)
    path: str = "/"
    destination: str = ""  # backup: a folder; restore: the archive's file name
    new_name: str = ""  # restore
    kept: bool = False  # state: the volumes in guests that were taken away without data too
    lan: bool = False  # network: the application may reach the local network
    ways: list[tuple[str, int]] = Field(default_factory=list, max_length=64)  # network
    # deploy: a trial in the sealed sandbox (`lxc_seal`) with `workload` as its own id.
    sealed: bool = False
    of: str = ""  # sealed: the application that is tried, whose volumes must stay as they are
    data_bytes: int = Field(default=0, ge=0)  # sealed: what the trial will be filled with

    @field_validator("of")
    @classmethod
    def _of(cls, v: str) -> str:
        if v and not NAME.fullmatch(v):
            raise ValueError("not an application name")
        return v

    @field_validator("ways")
    @classmethod
    def _ways(cls, v: list[tuple[str, int]]) -> list[tuple[str, int]]:
        return [(str(ipaddress.IPv4Address(a)), int(p)) for a, p in v if 0 < int(p) < 65536]

    @field_validator("workload")
    @classmethod
    def _workload(cls, v: str) -> str:
        if v and not NAME.fullmatch(v):
            raise ValueError("not an application id")
        return v

    @field_validator("names")
    @classmethod
    def _names(cls, v: list[str]) -> list[str]:
        if not all(UNIT.fullmatch(n) for n in v):
            raise ValueError("not a unit name")
        return v

    @field_validator("hosts")
    @classmethod
    def _hosts(cls, v: dict[str, str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for name, address in v.items():
            if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?", name):
                raise ValueError("not a host name")
            out[name] = str(ipaddress.IPv4Address(address))
        return out

    @field_validator("argv")
    @classmethod
    def _argv(cls, v: list[str]) -> list[str]:
        if not all("\x00" not in a and len(a) <= 8192 for a in v):
            raise ValueError("not a command")
        return v

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        if not re.fullmatch(r"/[A-Za-z0-9_./~%?=&+@:-]{0,500}", v):
            raise ValueError("not a path")
        return v

    @field_validator("stdin")
    @classmethod
    def _stdin(cls, v: str) -> str:
        if len(v) > 1_000_000:
            raise ValueError("too much input")
        return v

    @field_validator("env")
    @classmethod
    def _env(cls, v: dict[str, str]) -> dict[str, str]:
        if any(name != "OPSTEND_PREVIEW" or value != "1" for name, value in v.items()):
            raise ValueError("only OPSTEND_PREVIEW=1 is given to a command")
        return v

    def checked(self) -> Request:
        a = self.action
        if a == "configure" and self.settings is None:
            raise ValueError("configure needs settings")
        if a == "deploy":
            if not self.workload or not self.units:
                raise ValueError("deploy needs workload and units")
            names = [u.name for u in self.units]
            if len(set(names)) != len(names):
                raise ValueError("a unit is named twice")
            if not all(n.startswith(self.workload + "-") for n in names):
                raise ValueError("a unit's name starts with its application's id")
            if sum(u.role == "egress" for u in self.units) > 1:
                raise ValueError("an application has one outbound proxy")
        if a in ("power", "logs", "exec", "probe_tcp", "probe_http", "backup"):
            if not self.names and not (a == "power" and self.workload):
                raise ValueError(f"{a} needs names")
        if a == "exec" and (len(self.names) != 1 or not (self.argv or self.mode == "check")):
            raise ValueError("exec needs one name and a command")
        if a in ("probe_tcp",) and not self.port:
            raise ValueError("probe_tcp needs a port")
        if a == "destroy" and not (self.names or self.workload):
            raise ValueError("destroy needs names or an application")
        if a == "restore" and (not self.destination or not self.new_name):
            raise ValueError("restore needs destination and new_name")
        return self


# --- files and the registry ----------------------------------------------------------------


def read_settings(ctx: Ctx) -> Settings:
    try:
        return Settings.model_validate_json(ctx.settings_file.read_text()).checked()
    except FileNotFoundError:
        raise Refused(
            "this server is not set up for containers of applications yet "
            "(its bridge, address range and storage)"
        ) from None
    except (ValueError, OSError) as exc:
        raise Refused(f"the container settings of this server are not valid: {exc}"[:300]) from None


def _write(path: Path, text: str | bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode() if isinstance(text, str) else text
    fd, part = tempfile.mkstemp(dir=path.parent, prefix=".part-")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(part, path)
    except BaseException:
        Path(part).unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def _locked(ctx: Ctx) -> Iterator[None]:
    """One deployment at a time: guest numbers and addresses are chosen under it."""
    path = ctx.lock_file or (ctx.state / "lock")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def meta_path(ctx: Ctx, vmid: int) -> Path:
    return ctx.meta_dir / f"{vmid}.json"


def read_meta(ctx: Ctx, vmid: int) -> dict[str, Any] | None:
    try:
        return dict(json.loads(meta_path(ctx, vmid).read_text()))
    except (FileNotFoundError, ValueError):
        return None


def all_meta(ctx: Ctx) -> list[dict[str, Any]]:
    out = []
    if ctx.meta_dir.is_dir():
        for p in sorted(ctx.meta_dir.glob("*.json")):
            with contextlib.suppress(ValueError, OSError):
                out.append(dict(json.loads(p.read_text())))
    return out


def audit(ctx: Ctx, event: str, **fields: Any) -> None:
    """One line per call that reaches into a guest (never an argument's secret value:
    only the program and the number of arguments)."""
    line = json.dumps(
        {"time": datetime.fromtimestamp(ctx.now(), UTC).isoformat(timespec="seconds"),
         "event": event, **fields}, sort_keys=True,
    )  # fmt: skip
    ctx.audit.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(ctx.audit, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(line + "\n")


def _listed_members(ctx: Ctx) -> set[int] | None:
    """The containers of this server in the pool, read from the file Proxmox keeps them
    in; None for anything this does not fully understand."""
    try:
        lines = conf_lines((ctx.pve / "user.cfg").read_bytes().decode())
    except (OSError, UnicodeDecodeError):
        return None
    pools = [
        parts
        for parts in (line.split(":") for line in lines if line.startswith("pool:"))
        if len(parts) > 1 and parts[1] == POOL
    ]
    # pool:<name>:<comment>:<guests>:<storages>: and, in later versions, further empty fields
    if len(pools) != 1 or len(pools[0]) < 6 or any(pools[0][5:]):
        return None
    listed = pools[0][3].split(",") if pools[0][3] else []
    if not all(re.fullmatch(r"[1-9][0-9]*", v) for v in listed):
        return None
    return {int(v) for v in listed if ctx.conf(int(v)).is_file()}


def pool_members(ctx: Ctx) -> set[int]:
    """The containers in the pool. Asking Proxmox takes half a second, reading its file
    nothing; but that a guest of OpsTend is *not* one of them is only ever believed from
    Proxmox itself."""
    listed = _listed_members(ctx)
    if listed is not None and all(int(m["vmid"]) in listed for m in all_meta(ctx)):
        return listed
    found = ctx.run(["pvesh", "get", f"/pools/{POOL}", "--output-format", "json"], check=False)
    if found.code != 0:
        return set()
    doc = json.loads(found.out or "{}")
    return {int(m["vmid"]) for m in doc.get("members", []) if m.get("type") == "lxc"}


def ensure_pool(ctx: Ctx) -> None:
    found = ctx.run(["pvesh", "get", f"/pools/{POOL}"], check=False)
    if found.code != 0:
        ctx.run(["pvesh", "create", "/pools", "--poolid", POOL, "--comment",
                 "Applications of OpsTend"])  # fmt: skip


def holder(ctx: Ctx, unit: str) -> dict[str, Any] | None:
    """The guest that has a unit's data: the one in use; else the one that was taken away
    without its data and keeps it (not one that stays for a volume out of use)."""
    found = [m for m in all_meta(ctx) if m.get("unit") == unit]
    for having in (lambda m: not m.get("replaced"), lambda m: bool(m.get("volumes"))):
        if best := [m for m in found if having(m)]:
            return best[-1]
    return found[-1] if found else None


def _keeps(ctx: Ctx, entry: dict[str, Any]) -> list[str]:
    """The volumes a guest that is not in use still has on its disks."""
    vmid = int(entry["vmid"])
    if not entry.get("kept") or holder(ctx, str(entry.get("unit"))) != entry:
        return []
    try:
        text = read_conf(ctx.conf(vmid))
    except FileNotFoundError:
        return []  # deleted outside OpsTend; any other error stays one: unknown
    return [str(v["name"]) for v in entry.get("volumes", [])
            if conf_value(text, str(v["key"])) is not None]  # fmt: skip


def guest_of(ctx: Ctx, unit: str) -> dict[str, Any]:
    """The registry entry of a unit's guest; it must be in the pool `opstend` too."""
    found = [m for m in all_meta(ctx) if m.get("unit") == unit and not m.get("replaced")]
    if not found:
        raise Refused(f"{unit}: there is no container of OpsTend of this name")
    entry = found[-1]
    if int(entry["vmid"]) not in pool_members(ctx):
        raise Refused(f"{unit}: its guest is not in the pool {POOL}")
    return entry


# --- raw configuration ---------------------------------------------------------------------

MANAGED_RAW = (
    "lxc.cap.keep",
    "lxc.idmap",
    "lxc.console.logfile",
    "lxc.cgroup2.pids.max",
    "lxc.hook.mount",
    "lxc.mount.entry",
    "lxc.init.uid",
    "lxc.init.gid",
    "lxc.environment.runtime",
)


def read_conf(path: Path) -> str:
    """A container's configuration as it is on the disk: no line end is translated, and
    bytes that are no text come back as they were with `write_conf`."""
    return path.read_bytes().decode(errors="surrogateescape")


def conf_lines(text: str) -> list[str]:
    """The lines of a configuration. Proxmox VE ends one at a newline and nowhere else."""
    lines = text.split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def conf_line(key: str, value: str, what: str = "") -> str:
    """One line of a configuration. A value that does not fit on it is refused; the message
    names it by `what` and never shows it, as it may be secret."""
    if UNFIT.search(key) or UNFIT.search(value):
        raise Refused(
            f"{what or key}: a control character or a line break cannot stand in the settings "
            "of a Proxmox container"
        )
    return f"{key}: {value}"


def write_conf(path: Path, text: str) -> None:
    """The one place that writes a container's configuration. Lines that are there already
    stay as they are, whatever is in them; a new one holds only what fits on a line."""
    there = set(conf_lines(read_conf(path)))
    for line in conf_lines(text):
        if not UNFIT.search(line):
            continue
        key = re.sub(r"[^\w.]", "?", re.split("[:=]", line)[0].strip())[:60]
        if line not in there:
            raise Refused(f"{key}: a control character cannot stand in the settings of a container")
        log.warning("%s: the line %s holds a control character; it stays as it is", path.name, key)
    path.write_bytes(text.encode(errors="surrogateescape"))


def set_raw(text: str, keep: dict[str, list[str]]) -> str:
    """The text of a guest's configuration with the managed raw options replaced by
    `keep` (option -> its lines' values); other lines stay. They go before the first
    section ([pve:pending] or a snapshot), where raw options of the guest belong."""
    lines = conf_lines(text)
    cut = next((i for i, line in enumerate(lines) if line.startswith("[")), len(lines))
    head, tail = lines[:cut], lines[cut:]
    head = [
        line
        for line in head
        if not any(line.startswith(f"{key}:") or line.startswith(f"{key} =") for key in keep)
    ]
    for key, values in keep.items():
        head += [conf_line(key, value, _named(key, value)) for value in values]
    return "\n".join([*head, *tail]) + "\n"


def _named(key: str, value: str) -> str:
    """How a message names a raw option: a setting by its name."""
    name = value.partition("=")[0]
    if key == "lxc.environment.runtime" and ENV_NAME.fullmatch(name):
        return f"the setting {name}"
    return key


def raw_values(text: str, key: str) -> list[str]:
    out = []
    for line in conf_lines(text):
        if line.startswith("["):
            break
        for sep in (": ", " = "):
            if line.startswith(key + sep):
                out.append(line[len(key) + len(sep) :].strip())
    return out


def conf_value(text: str, key: str) -> str | None:
    for line in conf_lines(text):
        if line.startswith("["):
            break
        if line.startswith(key + ": "):
            return line[len(key) + 2 :].strip()
    return None


def id_base(vmid: int) -> int:
    return ID_BASE + (vmid - 100) * ID_RANGE


def taken_ranges(ctx: Ctx) -> list[tuple[int, int]]:
    """Every ID range somebody on this server holds, as (first, count): the guests of
    OpsTend (kept and replaced ones too), what /etc/subuid and /etc/subgid allow to
    anybody (Podman among them) and what the settings of any container map."""
    found = [(int(m["base"]), ID_RANGE) for m in all_meta(ctx) if m.get("base")]
    for name in ("subuid", "subgid"):
        with contextlib.suppress(FileNotFoundError):
            text = (ctx.etc / name).read_text()
            found += [(int(a), int(b)) for a, b in re.findall(r"(?m)^[^:#\n]+:(\d+):(\d+)$", text)]
    for conf in sorted(ctx.conf_dir.glob("*.conf")):
        with contextlib.suppress(OSError):
            maps = re.findall(
                r"(?m)^lxc\.idmap\s*[:=]\s*[ug]\s+\d+\s+(\d+)\s+(\d+)", read_conf(conf)
            )
            found += [(int(a), int(b)) for a, b in maps]
    return found


def free_base(vmid: int, taken: list[tuple[int, int]]) -> int:
    """The ID range of a new guest: that of its number, or the next one up that nobody
    holds. A replacement keeps the range of the guest before it, so a number that is free
    again does not say that its range is."""
    base = id_base(vmid)
    while any(base < first + count and first < base + ID_RANGE for first, count in taken):
        base += ID_RANGE
    if base + ID_RANGE > 2**32 - 1:
        raise Refused("there is no free ID range left for a new container")
    return base


def shared_ranges(ctx: Ctx) -> list[list[str]]:
    """The units of OpsTend that hold one ID range together, as versions before this one
    could leave them."""
    holders: dict[int, set[str]] = {}
    for m in all_meta(ctx):
        if m.get("base") and m.get("unit"):
            holders.setdefault(int(m["base"]), set()).add(str(m["unit"]))
    return sorted(sorted(units) for units in holders.values() if len(units) > 1)


def add_subid(ctx: Ctx, base: int) -> None:
    """The guest's range is allowed for root in /etc/subuid and /etc/subgid."""
    entry = f"root:{base}:{ID_RANGE}"
    for name in ("subuid", "subgid"):
        path = ctx.etc / name
        text = read_conf(path) if path.exists() else ""
        if entry not in conf_lines(text):
            text += ("" if text.endswith("\n") or not text else "\n") + entry + "\n"
            _write(path, text.encode(errors="surrogateescape"), 0o644)


def drop_subid(ctx: Ctx, base: int) -> None:
    entry = f"root:{base}:{ID_RANGE}"
    for name in ("subuid", "subgid"):
        path = ctx.etc / name
        if path.exists():
            kept = "".join(f"{x}\n" for x in conf_lines(read_conf(path)) if x != entry)
            _write(path, kept.encode(errors="surrogateescape"), 0o644)


def restore_ranges(ctx: Ctx) -> list[int]:
    """Allow the range of every guest there is again where it is missing: a guest without
    it runs on, and does not start the next time. Returns the ranges given back."""
    given = []
    for base in sorted({int(m["base"]) for m in all_meta(ctx) if m.get("base")}):
        entry = f"root:{base}:{ID_RANGE}"
        if not all(
            (ctx.etc / name).exists() and entry in conf_lines(read_conf(ctx.etc / name))
            for name in ("subuid", "subgid")
        ):
            add_subid(ctx, base)
            given.append(base)
    for units in shared_ranges(ctx):
        log.info("these containers hold one ID range together: %s", ", ".join(units))
    return given


# --- images ----------------------------------------------------------------------------------


def split_image(image: str, digest: str) -> tuple[str, str]:
    """(source reference for skopeo, the tag the archive gets)."""
    name, _, tag = image.rpartition(":") if re.search(r":[^/]+$", image) else (image, "", "")
    tag = tag or "latest"
    name = name or image
    source = f"docker://{name}@{digest}" if digest else f"docker://{name}:{tag}"
    return source, tag


def platform_manifest(raw: dict[str, Any], digest: str, arch: str) -> str:
    """The digest of the manifest for this machine in what a digest pins: an index names
    one per platform; a manifest is itself."""
    if "manifests" not in raw:
        return digest
    for entry in raw["manifests"]:
        p = entry.get("platform") or {}
        if p.get("os") == "linux" and p.get("architecture") == arch and not p.get("variant"):
            return str(entry["digest"])
    raise Failed(f"the pinned image has no linux/{arch} build")


def archive_manifest(path: Path) -> str:
    """The digest of the one manifest an image archive holds (its index.json)."""
    with tarfile.open(path) as tar:
        member = tar.extractfile("index.json")
        if member is None:
            raise Failed("the image archive has no index.json")
        doc = json.loads(member.read(1 << 20))
    manifests = doc.get("manifests") or []
    if len(manifests) != 1:
        raise Failed("the image archive does not hold exactly one image")
    return str(manifests[0]["digest"])


def archive_config(path: Path) -> dict[str, list[str]]:
    """What the image says to run: its entrypoint and default command."""
    with tarfile.open(path) as tar:
        index = json.loads(_member(tar, "index.json"))
        manifest = json.loads(_member(tar, _blob(index["manifests"][0]["digest"])))
        config = json.loads(_member(tar, _blob(manifest["config"]["digest"])))
    found = config.get("config") or {}
    return {"entrypoint": [str(x) for x in found.get("Entrypoint") or []],
            "cmd": [str(x) for x in found.get("Cmd") or []]}  # fmt: skip


def _blob(digest: str) -> str:
    algorithm, _, value = digest.partition(":")
    return f"blobs/{algorithm}/{value}"


def _member(tar: tarfile.TarFile, name: str) -> bytes:
    member = tar.extractfile(name)
    if member is None:
        raise Failed(f"the image archive has no {name}")
    return member.read(8 << 20)


UNKNOWN_IMAGE = "manifest unknown"
FETCH_KEPT = 3600.0  # how long an image fetched ahead waits for its container


def _said_by(err: str) -> str:
    """What skopeo said went wrong: its message without the time and level, from its end,
    where the cause is."""
    found = re.search(r'msg="((?:[^"\\]|\\.)*)"', err)
    said = (found.group(1) if found else err).replace('\\"', '"').strip()
    return said.rsplit(": ", 2)[-1][:120] if len(said) > 120 else said


def registry_image(ctx: Ctx, ref: str) -> tuple[str, str] | None:
    """(digest, text) of what the registry has under `ref`; None where it has nothing."""
    found = ctx.run(["skopeo", "inspect", "--raw", ref], check=False, timeout=300)
    if found.code != 0:
        if UNKNOWN_IMAGE in found.err:
            return None
        raise Failed(
            f"the image {ref.removeprefix('docker://')[:80]} could not be loaded from the "
            f"registry: {_said_by(found.err)}"
        )
    return "sha256:" + hashlib.sha256(found.out.encode()).hexdigest(), found.out


ROOM_KEPT = 256 << 20  # left free beside an image
SCRATCH_YOUNG = 60.0  # a working folder this new may not be marked as in use yet


class NoRoom(Failed):
    """The image does not fit; nothing of it was downloaded."""


def _free(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def _image_bytes(ctx: Ctx, name: str, expected: str, doc: dict[str, Any]) -> int:
    """The size of the image as its manifest states it; 0 where it cannot be read."""
    if "manifests" in doc:
        found = registry_image(ctx, f"docker://{name}@{expected}")
        if found is None:
            return 0
        doc = json.loads(found[1])
    parts = [doc.get("config") or {}, *(doc.get("layers") or [])]
    return sum(int(x.get("size") or 0) for x in parts)


@contextlib.contextmanager
def _scratch(folder: Path, prefix: str) -> Iterator[Path]:
    """A working folder that says it is in use, for `_clear_scratch`."""
    with (
        tempfile.TemporaryDirectory(dir=folder, prefix=prefix) as path,
        (Path(path) / ".running").open("w") as f,
    ):
        fcntl.flock(f, fcntl.LOCK_EX)
        yield Path(path)


def _clear_scratch(folder: Path) -> None:
    """Working folders of runs that were stopped half-way; never that of one that runs."""
    for left in [*folder.glob("opstend-dir-*"), *folder.glob("opstend-heal-*")]:
        with contextlib.suppress(OSError):  # held by its run, or gone meanwhile
            if time.time() - left.stat().st_mtime < SCRATCH_YOUNG:
                continue
            with (left / ".running").open("a") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.rmtree(left, ignore_errors=True)


def _download(ctx: Ctx, name: str, pin: str, raw: str, tag: str, archive: Path) -> str:
    """Download what `pin` names into an OCI archive; the digest of what the archive holds.

    An image the registry serves in Docker's format is converted on the way, so its digest
    there is none the registry knows. It is downloaded as it is first (checked against the
    registry's digest), and converted here."""
    doc = json.loads(raw)
    expected = platform_manifest(doc, pin, ctx.arch)
    kinds = [
        e.get("mediaType", "") for e in doc.get("manifests", []) if e.get("digest") == expected
    ]
    docker = "vnd.docker" in (kinds[0] if kinds else doc.get("mediaType", ""))
    pick = ["--override-os", "linux", "--override-arch", ctx.arch]
    target = f"oci-archive:{archive}:{tag}"
    # Docker's format is kept twice on the way: as downloaded, and converted.
    need = _image_bytes(ctx, name, expected, doc) * (2 if docker else 1)
    free = _free(archive.parent)
    if need and free < need + ROOM_KEPT:
        raise NoRoom(
            f"not enough room for the image: it needs about {(need + ROOM_KEPT) / 1e9:.1f} GB, "
            f"{free / 1e9:.1f} GB are free in the template storage. Nothing was downloaded"
        )
    if not docker:
        ctx.run(["skopeo", "copy", *pick, f"docker://{name}@{pin}", target], timeout=1800)
        if archive_manifest(archive) != expected:
            raise Failed(f"{name}: the downloaded image is not the pinned one")
        return expected
    with _scratch(archive.parent, "opstend-dir-") as scratch:
        layout = scratch / "image"
        ctx.run(["skopeo", "copy", *pick, f"docker://{name}@{expected}", f"dir:{layout}"],
                timeout=1800)  # fmt: skip
        got = "sha256:" + hashlib.sha256((layout / "manifest.json").read_bytes()).hexdigest()
        if got != expected:
            raise Failed(f"{name}: the downloaded image is not the pinned one")
        ctx.run(["skopeo", "copy", f"dir:{layout}", target], timeout=1800)
    return archive_manifest(archive)


def _ready(archive: Path, note: Path, digest: str) -> tuple[str, str] | None:
    """(pin, manifest) of an image fetched ahead that is still what `digest` names."""
    try:
        said = json.loads(note.read_text())
        if digest in (said["pin"], said["manifest"]) and said["manifest"] == archive_manifest(
            archive
        ):
            return str(said["pin"]), str(said["manifest"])
    except (OSError, ValueError, KeyError, tarfile.TarError, Failed):
        pass
    return None


def _clear_left(folder: Path) -> None:
    """A run that was stopped half-way leaves its archive; guests are made one at a time.
    An image that was fetched ahead waits for its container."""
    _clear_scratch(folder)
    for left in folder.glob("opstend-*.tar"):
        note = left.with_suffix(".json")
        with contextlib.suppress(OSError):
            if note.exists() and time.time() - note.stat().st_mtime < FETCH_KEPT:
                continue
            left.unlink()
            note.unlink(missing_ok=True)


def fetch_image(ctx: Ctx, unit: Unit, folder: Path, storage: str) -> tuple[str, str, Path, str]:
    """Download the unit's image into the template cache of `storage` and check it against
    its pin. Returns (volid for `pct create`, the digest of the archive's manifest, the
    archive, the digest the registry knows the image by)."""
    repository, tag = split_image(unit.image, "")[0].removeprefix("docker://").rsplit(":", 1)
    key = f"{repository}@{unit.digest or tag}{ctx.arch}"
    name = "opstend-" + hashlib.sha256(key.encode()).hexdigest()[:16] + ".tar"
    archive = folder / name
    note = archive.with_suffix(".json")
    missing = [p for p in (folder, *folder.parents) if not p.exists()]
    folder.mkdir(parents=True, exist_ok=True)
    for made in missing:
        made.chmod(0o755)
    if unit.digest and (ready := _ready(archive, note, unit.digest)):
        return f"{storage}:vztmpl/{name}", ready[1], archive, ready[0]
    _clear_left(folder)
    archive.unlink(missing_ok=True)  # `skopeo copy` would add to what is there
    note.unlink(missing_ok=True)
    found = registry_image(ctx, f"docker://{repository}@{unit.digest}") if unit.digest else None
    converted = bool(unit.digest) and found is None
    if found is None:
        # By its tag: a first installation, or a pin an earlier version took from the
        # converted archive, which the registry does not know.
        found = registry_image(ctx, f"docker://{repository}:{tag}")
        if found is None:
            raise Failed(f"{unit.image}: the registry does not have this image")
    elif found[0] != unit.digest:
        raise Failed(f"{unit.image}: the registry's answer does not match the pinned digest")
    pin, raw = found
    try:
        got = _download(ctx, repository, pin, raw, tag, archive)
        if converted and got != unit.digest:
            raise Failed(
                f"{unit.image[:60]}: OpsTend cannot find the image this application runs in "
                "the registry again. Nothing was replaced; update the application to a newer image"
            )
        # Proxmox VE reads the archive without root rights when it makes an unprivileged
        # container, and the agent's umask would keep it to root. It holds what the registry
        # serves and no settings or passwords, and is removed once the container is made.
        archive.chmod(0o644)
    except BaseException:
        archive.unlink(missing_ok=True)
        raise
    return f"{storage}:vztmpl/{name}", got, archive, pin


def fetch(ctx: Ctx, req: Request) -> dict[str, Any]:
    """Fetch the images of these units before anything of the application is stopped."""
    settings = read_settings(ctx)
    with _locked(ctx):
        # Only where a container is to be replaced: a first installation stops nothing.
        units = [u for u in req.units if holder(ctx, u.name)]
        if not units:
            return {"fetched": []}
        folder = template_folder(ctx, settings.template_storage)
        for unit in units:
            _, manifest, archive, pin = fetch_image(ctx, unit, folder, settings.template_storage)
            said = json.dumps({"pin": pin, "manifest": manifest})
            _write(archive.with_suffix(".json"), said, 0o600)
    return {"fetched": [u.name for u in units]}


def _proven_pin(ctx: Ctx, image: str, pin: str, folder: Path) -> str:
    """The digest the registry knows for what `pin` names: `pin` itself, or that of the
    image under the tag whose converted copy has this digest. "" where neither is."""
    repository, tag = split_image(image, "")[0].removeprefix("docker://").rsplit(":", 1)
    if registry_image(ctx, f"docker://{repository}@{pin}") is not None:
        return pin
    now = registry_image(ctx, f"docker://{repository}:{tag}")
    if now is None:
        return ""
    with _scratch(folder, "opstend-heal-") as scratch:
        got = _download(ctx, repository, now[0], now[1], tag, scratch / "image.tar")
    return now[0] if got == pin else ""


def heal(ctx: Ctx, req: Request) -> dict[str, Any]:
    """Containers whose remembered digest an earlier version took from a converted copy get
    the registry's, where it is proven to be the same image. Each is looked at once; what
    was corrected is said every time, so that it is not lost where it could not be kept.

    Downloads run outside the lock, so that nothing else waits for them; an entry that
    changed meanwhile, or has no room for its image, is left for later."""
    settings = read_settings(ctx)

    def mine() -> list[dict[str, Any]]:
        members = pool_members(ctx)
        return [
            m for m in all_meta(ctx)
            if m.get("workload") == req.workload and int(m["vmid"]) in members
        ]  # fmt: skip

    with _locked(ctx):
        todo = [
            m for m in mine()
            if m.get("pin") == m.get("manifest") and not m.get("pin_checked")
        ]  # fmt: skip
        if todo:
            folder = template_folder(ctx, settings.template_storage)
            folder.mkdir(parents=True, exist_ok=True)
            _clear_scratch(folder)
    later: list[str] = []
    for m in todo:
        try:
            found = _proven_pin(ctx, str(m["image"]), str(m["pin"]), folder)
        except NoRoom as exc:
            log.warning("the image of %s is looked at later: %s", m["unit"], exc)
            later.append(str(m["service"]))
            continue
        with _locked(ctx):
            if read_meta(ctx, int(m["vmid"])) != m:
                later.append(str(m["service"]))
                continue
            meta = {**m, "pin": found or m["pin"], "pin_checked": True, "pin_lost": not found}
            if found and found != m["pin"]:
                meta["converted"] = m["pin"]
            _write(meta_path(ctx, int(m["vmid"])), json.dumps(meta, indent=1), 0o600)
    changed: dict[str, dict[str, str]] = {}
    lost: set[str] = set()
    with _locked(ctx):
        for m in mine():
            if m.get("converted"):
                changed[str(m["service"])] = {"old": m["converted"], "new": m["pin"]}
            if m.get("pin_lost") and not m.get("replaced"):
                lost.add(str(m["service"]))
    return {"pins": changed, "lost": sorted(lost), "later": sorted(set(later))}


def definition(unit: Unit) -> str:
    """What a container was made of, without what may be written differently for the same
    thing (the digest, the passwords themselves, the devices found)."""
    said = unit.model_dump(mode="json", exclude={"digest", "devices", "secret_env"})
    said["secret_env"] = sorted(unit.secret_env)
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def remember(ctx: Ctx, req: Request) -> dict[str, Any]:
    """Note with each container in use what it was made of, before it is taken away: where
    the next one cannot be made, this one is taken back into use."""
    with _locked(ctx):
        kept = []
        for unit in req.units:
            entry = holder(ctx, unit.name)
            if not entry or entry.get("replaced"):
                continue
            meta = {**entry, "definition": definition(unit)}
            _write(meta_path(ctx, int(entry["vmid"])), json.dumps(meta, indent=1), 0o600)
            kept.append(unit.name)
    return {"remembered": kept}


def _take_into_use_again(ctx: Ctx, req: Request) -> dict[str, Any] | None:
    """The containers that were taken away, started again, where each of them was made of
    exactly what is asked for now and still has its data. None where one of them was not."""
    members = pool_members(ctx)
    found: list[tuple[Unit, dict[str, Any]]] = []
    for unit in req.units:
        wanted = definition(unit)
        entries = [
            m for m in all_meta(ctx)
            if m.get("unit") == unit.name and m.get("kept") and int(m["vmid"]) in members
            and m.get("definition") == wanted
            and unit.digest in ("", m.get("pin"), m.get("manifest"))
        ]  # fmt: skip
        if not entries:
            return None
        entry = entries[-1]
        text = read_conf(ctx.conf(int(entry["vmid"])))
        if any(conf_value(text, str(v["key"])) is None for v in entry.get("volumes", [])):
            return None
        found.append((unit, entry))
    taken: list[dict[str, Any]] = []
    for unit, entry in found:
        vmid = int(entry["vmid"])
        if missing_secrets(ctx, vmid):
            write_secret_files(ctx, req.workload, unit, int(entry["base"]), int(entry["uid"]),
                               int(entry["gid"]), entry.get("words", []))  # fmt: skip
        ctx.run(["pct", "set", str(vmid), "--onboot", "1" if req.restart_on_boot else "0",
                 "--tags", f"{TAG};wl-{req.workload}"])  # fmt: skip
        meta = {k: v for k, v in entry.items() if k not in ("replaced", "kept", "definition")}
        _write(meta_path(ctx, vmid), json.dumps(meta, indent=1), 0o600)
        taken.append(meta)
    restore_ranges(ctx)
    if req.start:
        start_in_order(ctx, taken)
    log.warning("the containers of %s could not be made anew; the ones before are in use",
                req.workload)  # fmt: skip
    return {"units": {m["unit"]: {"vmid": m["vmid"], "address": m["address"],
                                  "pin": m["pin"], "firewall": m["firewall"]}
                      for m in taken}, "node": ctx.node}  # fmt: skip


# How much of an image is looked through for its links. An image is nobody's to trust:
# only the list of its entries is read, nothing is unpacked.
IMAGE_ENTRIES = 2_000_000
IMAGE_LINKS = 100_000
IMAGE_PATH = 4096
IMAGE_SECONDS = 120
IMAGE_BYTES = 64 << 30  # of a layer unpacked, however small it is packed
IMAGE_HEADER = 1 << 20  # of an entry's own header, which is held in memory


class _Entry(tarfile.TarInfo):
    """An entry of a layer: a long name or other extra header of it is read whole into
    memory, so only a small one is."""

    def _proc_member(self, tar: tarfile.TarFile) -> tarfile.TarInfo:
        extra = (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.SOLARIS_XHDTYPE,
                 tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK)  # fmt: skip
        if self.type in extra and self.size > IMAGE_HEADER:
            raise ValueError("a header that is too long")
        return super()._proc_member(tar)  # type: ignore[misc]


class _Limited:
    """The unpacked bytes of a layer, looked at piece by piece: the limits hold also
    inside one huge entry that is small when packed."""

    def __init__(self, packed: Any, until: float) -> None:
        magic = packed.read(4)
        packed.seek(0)
        if magic.startswith(b"\x1f\x8b"):
            self.source: Any = gzip.GzipFile(fileobj=packed)
        elif magic == b"\x28\xb5\x2f\xfd":  # not before Python 3.14: not read there
            self.source = importlib.import_module("compression.zstd").ZstdFile(packed)
        else:
            self.source = packed
        self.until, self.left = until, IMAGE_BYTES

    def read(self, size: int = -1) -> bytes:
        if size < 0 or size > IMAGE_HEADER:
            size = IMAGE_HEADER
        data: bytes = self.source.read(size)
        self.left -= len(data)
        if self.left < 0 or time.monotonic() > self.until:
            raise ValueError("too much to read")
        return data


def image_links(archive: Path) -> dict[str, str] | None:
    """The symbolic links the image in `archive` ends up with, {path: target}, its layers
    laid over each other. None: they could not be read, or there are too many to read."""
    links: dict[str, str] = {}
    until = time.monotonic() + IMAGE_SECONDS
    seen = 0
    try:
        with tarfile.open(archive) as tar:
            index = json.loads(_member(tar, "index.json"))
            manifest = json.loads(_member(tar, _blob(index["manifests"][0]["digest"])))
            for layer in manifest["layers"]:
                blob = tar.extractfile(_blob(layer["digest"]))
                if blob is None:
                    return None
                above: dict[str, str] = {}
                holding = _folders(links)
                unpacked: Any = _Limited(blob, until)
                with tarfile.open(fileobj=unpacked, mode="r|", tarinfo=_Entry) as entries:
                    for entry in entries:
                        seen += 1
                        if seen > IMAGE_ENTRIES or time.monotonic() > until:
                            return None
                        entries.members = []  # type: ignore[attr-defined]  # else all are kept
                        parts = [x for x in entry.name.split("/") if x not in ("", ".")]
                        if not parts or ".." in parts or len(entry.name) > IMAGE_PATH:
                            continue
                        folder, name = "/".join(parts[:-1]), parts[-1]
                        path = "/".join(parts)
                        # What a layer removes or replaces is what the ones below it had.
                        if name == ".wh..wh..opq":
                            _drop(links, folder, holding, itself=False)
                        elif name.startswith(".wh."):
                            gone = f"{folder}/{name[4:]}".lstrip("/")
                            _drop(links, gone, holding)
                        elif entry.issym():
                            if len(entry.linkname) > IMAGE_PATH:
                                return None
                            _drop(links, path, holding)
                            above[path] = entry.linkname
                        elif entry.isdir():
                            links.pop(path, None)
                        else:
                            _drop(links, path, holding)
                        if len(links) + len(above) > IMAGE_LINKS:
                            return None
                links.update(above)
    except Exception as exc:
        log.info("the links of the image could not be read: %s", one_line(exc))
        return None
    return links


def _folders(links: dict[str, str]) -> set[str]:
    """Every folder that has one of `links` somewhere below it."""
    found: set[str] = set()
    for path in links:
        while "/" in path:
            path = path.rsplit("/", 1)[0]
            if path in found:
                break
            found.add(path)
    return found


def _drop(links: dict[str, str], path: str, holding: set[str], *, itself: bool = True) -> None:
    """Forget the link at `path` and those below it."""
    if itself:
        links.pop(path, None)
    if path in holding or not path:
        below = f"{path}/" if path else ""
        for gone in [x for x in links if x.startswith(below)]:
            del links[gone]


def template_folder(ctx: Ctx, storage: str) -> Path:
    found = ctx.run(["pvesh", "get", f"/storage/{storage}", "--output-format", "json"])
    config = json.loads(found.out or "{}")
    if "vztmpl" not in str(config.get("content", "")).split(","):
        raise Refused(f"the storage {storage} cannot hold container images (content vztmpl)")
    return Path(str(config.get("path") or "/var/lib/vz")) / "template" / "cache"


# --- allocating --------------------------------------------------------------------------------


def used_vmids(ctx: Ctx) -> set[int]:
    found = ctx.run(["pvesh", "get", "/cluster/resources", "--type", "vm", "--output-format",
                     "json"])  # fmt: skip
    return {int(r["vmid"]) for r in json.loads(found.out or "[]") if "vmid" in r}


def used_addresses(ctx: Ctx) -> set[str]:
    taken: set[str] = set()
    for folder in ("lxc", "qemu-server"):
        for conf in (ctx.pve / folder).glob("*.conf") if (ctx.pve / folder).is_dir() else ():
            with contextlib.suppress(OSError):
                for match in re.finditer(r"\bip=(\d+\.\d+\.\d+\.\d+)", read_conf(conf)):
                    taken.add(match.group(1))
    return taken


def pick_vmids(ctx: Ctx, settings: Settings, count: int) -> list[int]:
    used = used_vmids(ctx) | {int(m["vmid"]) for m in all_meta(ctx)}
    free = [v for v in range(settings.vmid_first, settings.vmid_last + 1) if v not in used]
    if len(free) < count:
        raise Refused(
            f"no free guest number between {settings.vmid_first} and {settings.vmid_last}"
        )
    return free[:count]


def pick_addresses(ctx: Ctx, settings: Settings, count: int) -> list[str]:
    net = settings.net
    if count <= 0:
        return []
    taken = used_addresses(ctx) | {net.gateway, settings.host_address}
    taken |= {str(m["address"]) for m in all_meta(ctx) if m.get("address")}
    found: list[str] = []
    for n in range(int(ipaddress.IPv4Address(net.first)), int(ipaddress.IPv4Address(net.last)) + 1):
        address = str(ipaddress.IPv4Address(n))
        if address in taken:
            continue
        # Something outside Proxmox may hold it: one ping tells.
        if ctx.run(["ping", "-c", "1", "-W", "1", address], check=False, timeout=5).code == 0:
            continue
        found.append(address)
        if len(found) == count:
            return found
    raise Refused(f"no free address in {net.first} - {net.last}")


# --- the firewall of a guest ---------------------------------------------------------------------


# The rules that end a guest's way out, by their comment: replaced as one when they change.
NAMESERVER = "OpsTend: name server"
WAY = "OpsTend: allowed way out"
THIS_SERVER = "OpsTend: this server"
LOCAL_NETWORK = "OpsTend: local network"
WAY_OUT = (NAMESERVER, WAY, THIS_SERVER, LOCAL_NETWORK)


def way_out_rules(facts: dict[str, Any]) -> list[dict[str, str]]:
    """What a guest may reach beyond its application, in order. With the internet its policy
    lets everything out, so this server and the local network are dropped here (as the
    isolation table does for Podman), after what it needs of them: the name servers and the
    ways it was given. `facts` without `server_addresses` come from a node of an older
    release, which cannot say which addresses are the server's."""
    ways = [
        {"type": "out", "action": "ACCEPT", "dest": str(a), "proto": "tcp", "dport": str(n),
         "comment": WAY}
        for a, n in facts.get("direct", [])
    ]  # fmt: skip
    if not facts.get("internet") or "server_addresses" not in facts:
        return ways
    rules = [
        {"type": "out", "action": "ACCEPT", "dest": a, "proto": proto, "dport": "53",
         "comment": NAMESERVER}
        for a in facts.get("nameservers", [])
        for proto in ("udp", "tcp")
    ] + ways  # fmt: skip
    own = [ipaddress.ip_address(a) for a in facts["server_addresses"]]
    for version in (4, 6):
        found = [str(a) for a in own if a.version == version]
        rules += [
            {"type": "out", "action": "DROP", "dest": ",".join(found[i : i + 4]),
             "comment": THIS_SERVER}
            for i in range(0, len(found), 4)
        ]  # fmt: skip
    if not facts.get("lan"):
        rules += [
            {"type": "out", "action": "DROP", "dest": nets.replace(" ", ""),
             "comment": LOCAL_NETWORK}
            for nets in (PRIVATE_4, PRIVATE_6)
        ]  # fmt: skip
    return rules


def server_addresses(ctx: Ctx, bridge: str) -> list[str]:
    """Every address of this server's own network cards, and that of OpsTend's own guest
    on it, which is one of the server's services. Of the link-local ones only the guests'
    `bridge` has one they can reach."""
    found = ctx.run(["ip", "-j", "addr", "show"]).out
    own = set()
    for path in ctx.core_state.glob("*.json") if ctx.core_state.is_dir() else []:
        with contextlib.suppress(OSError, ValueError, AttributeError):
            if address := json.loads(path.read_text()).get("address"):
                own.add(str(ipaddress.ip_address(address)))
    return sorted(
        own
        | {
            str(a["local"])
            for card in json.loads(found or "[]")
            if card.get("ifname") != "lo"
            for a in card.get("addr_info", [])
            if a.get("local")
            and (card.get("ifname") == bridge or not ipaddress.ip_address(a["local"]).is_link_local)
        }
    )


def _rule_line(rule: dict[str, str]) -> str:
    words = [rule["type"].upper(), rule["action"], "-dest", rule["dest"]]
    if rule.get("proto"):
        words += ["-p", rule["proto"], "-dport", rule["dport"]]
    return " ".join([*words, "-log", "nolog"])


def firewall_text(
    *, address: str, host_addresses: list[str], internet: bool, facts: dict[str, Any] | None = None
) -> str:
    """The firewall file a guest starts with: closed. Nothing comes in but from this
    server (checks, the wait for the outbound proxy) and nothing goes out unless the guest
    is the one that has the way out. The rules of its application are made right after by
    OpsTend through the Proxmox API (`firewall_job`), which replaces them."""
    rules = [f"IN ACCEPT -source {source} -log nolog" for source in host_addresses]
    if internet and facts:
        # Closed to this server and the local network from its first start on.
        own = [*facts.get("peers", []), *([facts["proxy"]] if facts.get("proxy") else [])]
        rules += [f"OUT ACCEPT -dest {a} -log nolog" for a in own]
        rules += [_rule_line(r) for r in way_out_rules(facts)]
    return "\n".join(
        [
            "[OPTIONS]",
            "enable: 1",
            "policy_in: DROP",
            f"policy_out: {'ACCEPT' if internet else 'DROP'}",
            "macfilter: 1",
            "ipfilter: 1",
            "",
            "[IPSET ipfilter-net0]",
            address,
            "",
            "[RULES]",
            *rules,
            "",
        ]
    )


# --- one guest -------------------------------------------------------------------------------------


def init_ids(user: str | None, image_uid: str | None, image_gid: str | None) -> tuple[int, int]:
    if user:
        uid, _, gid = user.partition(":")
        return int(uid), int(gid or uid)
    return int(image_uid or 0), int(image_gid or image_uid or 0)


def base_env(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for value in raw_values(text, "lxc.environment.runtime"):
        key, _, rest = value.partition("=")
        out[key] = rest
    return out


def shift_tree(ctx: Ctx, root: Path, base: int) -> None:
    """Make the files the image holds belong to this guest's ID range (they were made
    for the default range, 100000)."""
    if base != DEFAULT_BASE:
        ctx.walk_shift(root, base - DEFAULT_BASE)


def ensure_target(ctx: Ctx, rootfs: Path, target: str, kind: Literal["dir", "file"], base: int,
                  uid: int = 0, gid: int = 0) -> None:  # fmt: skip
    """The place a bind mount lands on must be there in a read-only root."""
    place = rootfs / target.lstrip("/")
    if place.is_symlink() or any(p.is_symlink() for p in place.parents if rootfs in p.parents):
        raise Failed(f"{target} in the image is a link; no file is put there")
    if kind == "dir":
        place.mkdir(parents=True, exist_ok=True)
    else:
        place.parent.mkdir(parents=True, exist_ok=True)
        place.touch(exist_ok=True)
    top = rootfs
    for part in Path(target.lstrip("/")).parts:
        top = top / part
        ctx.chown(str(top), base + uid, base + gid) if top == place and kind == "file" else None


def ensure_system_dirs(ctx: Ctx, rootfs: Path, base: int) -> None:
    """The folders a container's start mounts onto. An image built on an empty one has
    none, and `pct start` cannot make them in a read-only root (#1021). What the image
    brings stays as it is; a link there is refused, so nothing is made outside the root."""
    for name, mode in (("dev", 0o755), ("proc", 0o555), ("sys", 0o555)):
        place = rootfs / name
        if place.is_symlink():
            raise Failed(f"/{name} in the image is a link; the container is not started with it")
        if place.is_dir():
            continue
        if place.exists():
            raise Failed(f"/{name} in the image is a file, but the container needs a folder there")
        place.mkdir()
        place.chmod(mode)
        ctx.chown(str(place), base, base)


def follow(path: str, link: Callable[[str], str | None]) -> str:
    """Where `path` of a guest leads in its root, links followed as the guest follows
    them: an absolute one starts at its root, and none leads outside of it. `link` gives
    the target of the link at a path, None where there is none."""
    todo = [p for p in path.split("/") if p not in ("", ".")]
    done: list[str] = []
    links = 0
    while todo:
        part = todo.pop(0)
        if part == "..":
            done = done[:-1]
            continue
        to = link("/".join([*done, part])) if links < 40 else None
        if to is not None:
            links += 1
            if to.startswith("/"):
                done = []
            todo = [p for p in to.split("/") if p not in ("", ".")] + todo
            continue
        done.append(part)
    return "/".join(done)


def inside(rootfs: Path, path: str) -> str:
    """`follow` through the links of the root at `rootfs`."""

    def link(at: str) -> str | None:
        place = rootfs / at
        return os.readlink(place) if place.is_symlink() else None

    return follow(path, link)


def volume_places(unit: Unit, links: dict[str, str], carried: dict[str, str]) -> dict[str, str]:
    """Where each volume of `unit` is mounted: where its path leads in the image, so that
    `pct create` does not stumble over a link. `carried` are the places of the volumes
    taken over, which stay. Refused where the links lead two volumes onto each other."""
    declared = {v.name: follow(v.path, lambda at: None) for v in unit.volumes}
    real = {v.name: follow(carried.get(v.name, v.path), links.get) for v in unit.volumes}

    def nested(a: str, b: str) -> bool:
        return a == b or b.startswith(f"{a}/")

    names = sorted(real)
    for name in names:
        if not real[name]:
            raise Refused(f"{unit.name}: the volume {name} leads to the root of the image")
        for other in names:
            if (
                other != name
                and nested(real[name], real[other])
                and not nested(declared[name], declared[other])
            ):
                raise Refused(
                    f"{unit.name}: the volumes {name} and {other} lead to the same place in "
                    f"the image (/{real[name]} and /{real[other]}); one would cover the other"
                )
    places = {name: f"/{place}" for name, place in real.items()}
    for v in unit.volumes:
        # A link of the image says where, and the image is nobody's to trust: the place
        # goes into the settings of the guest, so it is checked like a declared one.
        at = places[v.name]
        if v.name not in carried and (
            not PATH.fullmatch(at)
            or (at != v.path and at.startswith(("/proc", "/sys", "/dev", "/.opstend")))
        ):
            raise Refused(
                f"{unit.name}: the volume {v.name} leads, through a link of the image, to "
                "a place that cannot be used"
            )
    return places


def scratch_entries(ctx: Ctx, rootfs: Path, base: int, volumes: list[str]) -> list[str]:
    """What a container with a read-only root may write besides /tmp, as Podman gives it
    with `--read-only`: /run and /var/tmp, in memory and limited. /run keeps the folders
    the image has there, with their owner and mode. A place with a data volume below it
    is left as it is: the memory would cover the volume."""
    entries: list[str] = []
    places = [inside(rootfs, v) for v in volumes]
    for target, mode in (("run", 0o755), ("var/tmp", 0o1777)):
        # A link is left to the image: what it leads to is writable or not on its own.
        if inside(rootfs, target) != target:
            continue
        if any(f"{v}/".startswith(f"{target}/") for v in places):
            continue
        ensure_target(ctx, rootfs, "/" + target, "dir", base)
        entries.append(f"tmpfs {target} tmpfs {SCRATCH_OPTIONS},mode={mode:o},create=dir 0 0")
    if not any(e.startswith("tmpfs run ") for e in entries):
        return entries
    found: list[Path] = []
    for folder, names, _ in os.walk(rootfs / "run"):  # links are not followed
        names.sort()
        found += [p for n in names if not (p := Path(folder) / n).is_symlink()]
    found.sort()
    if left := found[SCRATCH_FOLDERS:]:
        log.warning(
            "the image has more folders in /run than are made again; missing: %s",
            ", ".join("/" + p.relative_to(rootfs).as_posix() for p in left)[:400],
        )
    for place in found[:SCRATCH_FOLDERS]:
        target = place.relative_to(rootfs).as_posix()
        if not PATH.fullmatch("/" + target) or " " in target:
            continue
        st = place.stat()
        owner = f"uid={max(0, st.st_uid - base)},gid={max(0, st.st_gid - base)}"
        if st.st_uid < base:  # not shifted: the root of the guest
            owner = "uid=0,gid=0"
        entries.append(
            f"tmpfs {target} tmpfs {SCRATCH_OPTIONS},mode={st.st_mode & 0o7777:o},{owner},"
            "create=dir 0 0"
        )
    return entries


def secret_dir(ctx: Ctx, workload: str, unit: str) -> Path:
    return ctx.secrets_dir / workload / unit


def filed_env(env: dict[str, str]) -> dict[str, str]:
    """The settings that do not fit on a line of the container's configuration."""
    return {k: v for k, v in env.items() if not ENV_VALUE.fullmatch(v)}


def _starter_values(unit: Unit) -> dict[str, str]:
    """What reaches the program through the starter: each value as its file holds it."""
    # The starter takes one newline off again: the value arrives byte for byte.
    values = {k: f"{v}\n" for k, v in filed_env(unit.env).items()}
    return values | {k: v.get_secret_value() for k, v in unit.secret_env.items()}


def on_a_line(word: str) -> bool:
    """Whether LXC reads this word of a command as it was written. It takes the line apart
    itself: a quoted word ends at the next quote of its kind, and nothing escapes one."""
    return "'" not in word and ENV_VALUE.fullmatch(word) is not None


def filed_words(program: list[str]) -> list[str]:
    """The command, where it goes in as a file: one of its words does not stand on the line
    of the configuration as it is (`on_a_line`)."""
    if any("\x00" in word for word in program):
        raise Refused("the command holds a zero byte; no program can be given one")
    sizes = [len(word.encode()) for word in program]
    if max(sizes, default=0) > FILED_MAX or sum(sizes) > COMMAND_MAX:
        raise Refused(
            f"the command is too long: {FILED_MAX} bytes are possible for one part, "
            f"{COMMAND_MAX} for all of them"
        )
    return [] if all(on_a_line(word) for word in program) else program


def write_secret_files(ctx: Ctx, workload: str, unit: Unit, base: int, uid: int, gid: int,
                       words: list[str]) -> tuple[list[str], list[str]]:  # fmt: skip
    """The unit's secrets, its settings of several lines and the `words` of its command that
    do not fit on a line (`filed_words`), as files only root can reach on this server.
    Returns the mount entries and the file targets that need to be there in the guest."""
    root = secret_dir(ctx, workload, unit.name)
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    # The guest's own user mounts these from inside its namespace: it must be able to walk
    # to them, not to list them. The files are what keeps others out (0400, its owner).
    for folder in (ctx.state, ctx.secrets_dir, root.parent, root):
        folder.chmod(0o711)
    entries: list[str] = []
    targets: list[str] = []
    values = _starter_values(unit)
    if values or words:
        env = root / "env"
        env.mkdir()
        env.chmod(0o755)
        ctx.chown(str(env), base, base)
        for name, value in values.items():
            _write(env / name, value, 0o400)
            ctx.chown(str(env / name), base + uid, base + gid)
        if words:  # no variable has such a name, and the starter passes over it
            _write(env / ".args", "".join(f"{word}\0" for word in words), 0o400)
            ctx.chown(str(env / ".args"), base + uid, base + gid)
        entries.append(f"{env} {ENV_TARGET.lstrip('/')} none bind,ro,create=dir 0 0")
        targets.append(ENV_TARGET)
    for n, f in enumerate(unit.files):
        path = root / "files" / str(n)
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, f.content.get_secret_value(), 0o444 if not f.secret else 0o400)
        ctx.chown(str(path), base + uid, base + gid)
        entries.append(f"{path} {f.path.lstrip('/')} none bind,ro,create=file 0 0")
        targets.append(f.path)
    return entries, targets


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def shipped_starter(ctx: Ctx) -> Path | None:
    """The program the release ships for this machine's architecture, if it is there and
    its checksum is the one the release lists (the files come with the signed wheel)."""
    folder = ctx.starter_dir / "bin"
    binary = folder / f"opstend-envfile-{ctx.arch}"
    try:
        listed = {
            line.split()[1].lstrip("*"): line.split()[0]
            for line in (folder / "SHA256SUMS").read_text().splitlines()
            if len(line.split()) == 2
        }
        return binary if listed.get(binary.name) == _sha256(binary) else None
    except OSError:
        return None


def ensure_starter(ctx: Ctx) -> Path:
    """The small static program that turns files into environment variables for software
    that only reads a secret from its environment, and that starts a command which does not
    stand on a line: the one the release ships (its checksum checked, and checked again on
    the copy that guests use), else one compiled here."""
    binary = ctx.state / "bin" / "opstend-envfile"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.parent.chmod(0o755)
    stamp = binary.with_suffix(".sha256")
    shipped = shipped_starter(ctx)
    source = (ctx.starter_dir / "envfile.c").read_text()
    wanted = _sha256(shipped) if shipped else "built:" + hashlib.sha256(source.encode()).hexdigest()
    have = stamp.read_text().strip() if stamp.exists() else ""
    if binary.exists() and have == wanted and (not shipped or _sha256(binary) == wanted):
        return binary
    if shipped:
        part = binary.with_name(binary.name + ".new")
        shutil.copy(shipped, part)
        part.chmod(0o755)
        if _sha256(part) != wanted:
            part.unlink(missing_ok=True)
            raise Failed("the copy of the starter does not have the checksum of the release")
        os.replace(part, binary)
    else:
        with tempfile.TemporaryDirectory(dir=ctx.state) as work:
            (Path(work) / "starter.c").write_text(source)
            built = ctx.run(
                ["gcc", "-O2", "-static", "-o", str(Path(work) / "starter"),
                 str(Path(work) / "starter.c")], check=False, timeout=120,
            )  # fmt: skip
            if built.code != 0:
                raise Refused(
                    "a secret that the software reads from its environment, or a command "
                    "with quotes or several lines, needs a small starter program: this "
                    "release has none for this machine and the server cannot build it "
                    "(install gcc and libc6-dev)"
                )
            part = binary.with_name(binary.name + ".new")
            shutil.copy(Path(work) / "starter", part)
        part.chmod(0o755)
        os.replace(part, binary)
    stamp.write_text(wanted + "\n")
    return binary


def ensure_hook(ctx: Ctx) -> Path:
    hook = ctx.state / "hooks" / "low-ports.sh"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.parent.chmod(0o755)
    if not hook.exists() or hook.read_text() != LOW_PORTS_HOOK:
        _write(hook, LOW_PORTS_HOOK, 0o755)
    return hook


def ensure_logrotate(ctx: Ctx) -> None:
    path = ctx.etc / "logrotate.d" / "opstend-lxc"
    text = (
        f"{ctx.log_dir}/opstend-*.log " + "{\n  size 10M\n  rotate 3\n  copytruncate\n"
        "  missingok\n  compress\n}\n"
    )
    if not path.exists() or path.read_text() != text:
        _write(path, text, 0o644)


@dataclass
class Plan:
    unit: Unit
    vmid: int
    address: str
    base: int
    old: dict[str, Any] | None = None  # the guest this one replaces
    ran: bool = False  # the replaced guest ran when this call began
    trial: str = ""  # the trial it belongs to: sealed, without a network card


def write_hosts(path: Path, name: str, address: str, peers: dict[str, str]) -> None:
    """The names a guest finds without a name server: the application's other services and,
    as Podman does it, its own. A program that looks up its own name at its start (squid,
    hundreds of times) would else ask the name server outside, and wait for it."""
    found = path.read_text().splitlines() if path.exists() else []
    keep = [x for x in found if "# opstend" not in x]
    if not any("localhost" in x.split("#")[0].split()[1:] for x in keep):
        keep.insert(0, "127.0.0.1 localhost")
    lines = [f"{address} {name}", *(f"{a} {n}" for n, a in sorted(peers.items()))]
    path.write_text("\n".join([*keep, *(f"{x} # opstend" for x in lines)]) + "\n")


def make_guest(ctx: Ctx, settings: Settings, workload: str, plan: Plan,
               peers: dict[str, str], proxy: str | None, order: int, boot: bool,
               ) -> dict[str, Any]:  # fmt: skip
    """Create one guest from the unit's image, set it up and (unless asked not) leave it
    stopped; the caller starts guests in order."""
    unit, vmid, address = plan.unit, plan.vmid, plan.address
    net = settings.net
    folder = template_folder(ctx, settings.template_storage)
    volid, manifest, archive, pin = fetch_image(ctx, unit, folder, settings.template_storage)
    try:
        image = archive_config(archive)
        carried = {v["name"] for v in (plan.old or {}).get("volumes", [])}
        fresh = [v for v in unit.volumes if v.name not in carried]
        links = image_links(archive) if fresh else {}
        places = volume_places(unit, links or {}, _carried_paths(ctx, plan))
        netspec = (
            f"name=eth0,bridge={net.bridge},ip={address}/{net.prefix},gw={net.gateway},"
            "firewall=1" + (f",tag={net.vlan}" if net.vlan else "")
        )
        card = [] if plan.trial else ["--net0", netspec]
        tags = f"{TAG};wl-{workload}" + (f";{TRIAL_TAG}" if plan.trial else "")
        argv = ["pct", "create", str(vmid), volid, "--hostname", unit.name, "--unprivileged", "1",
                "--ostype", "unmanaged",  # the image is not set up by Proxmox: root may be read-only
                "--pool", POOL, "--memory", str(unit.memory_mb), "--swap", "0",
                "--cores", str(max(1, math.ceil(unit.cpus))), "--cpulimit", str(unit.cpus),
                "--rootfs", f"{settings.storage}:{unit.disk_gb}", *card,
                "--tags", tags, "--onboot", "1" if boot else "0",
                "--startup", f"order={order}",
                "--description", f"OpsTend: {unit.name}"]  # fmt: skip
        mp: list[tuple[str, str]] = []
        for i, v in enumerate(fresh):
            at = places[v.name]
            backup = 1 if v.backup and not plan.trial else 0
            spec = f"{settings.storage}:{v.size_gb},mp={at},backup={backup}"
            argv += [f"--mp{i}", spec]
            mp.append((f"mp{i}", v.name))
        with pct.open_to_guest(ctx.lxc_dir, vmid):
            try:
                ctx.run(argv, timeout=900)
            except Failed as exc:
                if links is not None or "Permission denied" not in str(exc):
                    raise
                paths = ", ".join(v.path for v in fresh)
                raise Failed(
                    f"{exc} - the image could not be looked through for links; if a volume "
                    f"path ({paths}) goes through one, this is why"
                ) from exc
    finally:
        archive.unlink(missing_ok=True)
        archive.with_suffix(".json").unlink(missing_ok=True)
    try:
        return _finish_guest(
            ctx, settings, workload, plan, peers, proxy, (pin, manifest), mp, image
        )
    except BaseException:
        with contextlib.suppress(Exception):
            destroy_guest(ctx, vmid, purge=True)
        raise


def _finish_guest(ctx: Ctx, settings: Settings, workload: str, plan: Plan,
                  peers: dict[str, str], proxy: str | None, digests: tuple[str, str],
                  mp: list[tuple[str, str]], image: dict[str, list[str]]
                  ) -> dict[str, Any]:  # fmt: skip
    unit, vmid, address, base = plan.unit, plan.vmid, plan.address, plan.base
    conf_path = ctx.conf(vmid)
    text = read_conf(conf_path)
    add_subid(ctx, base)
    uid, gid = init_ids(
        unit.user,
        next(iter(raw_values(text, "lxc.init.uid")), None),
        next(iter(raw_values(text, "lxc.init.gid")), None),
    )
    program = [*image["entrypoint"], *(unit.command or image["cmd"])]
    if (_starter_values(unit) or unit.command) and not program:
        raise Failed(f"{unit.name}: the image names no program to start")
    words = filed_words(program)
    starts_with_starter = bool(_starter_values(unit) or words)
    # Mount the root (and the volumes) here, make them the guest's own.
    ctx.run(["pct", "mount", str(vmid)])
    rootfs = ctx.lxc_dir / str(vmid) / "rootfs"
    try:
        shift_tree(ctx, rootfs, base)
        ensure_system_dirs(ctx, rootfs, base)
        # A volume taken over arrives after the setup (`_handover`), so `pct create` made
        # no folder for it, and a read-only root cannot get one at the start.
        for place_of in _carried_paths(ctx, plan).values():
            ensure_target(ctx, rootfs, "/" + inside(rootfs, place_of), "dir", base)
        entries: list[str] = []
        env: dict[str, str] = base_env(text)
        env.update(unit.env)
        for name in _starter_values(unit):  # also over a value the image brings
            env.pop(name, None)
        if unit.read_only:
            ensure_target(ctx, rootfs, "/" + SCRATCH, "dir", base)
            ctx.chown(str(rootfs / SCRATCH), base, base)
            (rootfs / SCRATCH).chmod(0o1777)
            entries.append(f"tmpfs {SCRATCH} tmpfs rw,nosuid,nodev,size=64m,create=dir 0 0")
        if unit.read_only:  # before what is mounted inside them
            entries += scratch_entries(ctx, rootfs, base, [v.path for v in unit.volumes])
        secret_entries, targets = write_secret_files(ctx, workload, unit, base, uid, gid, words)
        entries += secret_entries
        for target in targets:
            kind: Literal["dir", "file"] = "dir" if target == ENV_TARGET else "file"
            ensure_target(ctx, rootfs, target, kind, base, uid, gid)
        if starts_with_starter:
            binary = ensure_starter(ctx)
            ensure_target(ctx, rootfs, STARTER_TARGET, "file", base)
            entries.append(f"{binary} {STARTER_TARGET.lstrip('/')} none bind,ro,create=file 0 0")
        etc = rootfs / "etc"
        if etc.is_symlink():
            raise Failed("/etc in the image is a link; no file is put there")
        etc.mkdir(exist_ok=True)
        for own in (etc / "hosts", etc / "resolv.conf"):
            if own.is_dir() and not own.is_symlink():
                raise Failed(f"/etc/{own.name} in the image is a folder; no file is put there")
            if own.is_symlink() or (own.exists() and not own.is_file()):
                own.unlink()  # a file of the guest's own takes its place
        write_hosts(etc / "hosts", unit.name, address, peers)
        if settings.net.nameservers:
            (etc / "resolv.conf").write_text(
                "".join(f"nameserver {s}\n" for s in settings.net.nameservers)
            )
        # The data volumes belong to the guest's user, as the image has the directory.
        for _, name in mp:
            volume = next(v for v in unit.volumes if v.name == name)
            place = rootfs / inside(rootfs, volume.path)
            owner = (uid, gid)
            if place.exists():
                st = place.stat()
                owner = (max(0, st.st_uid - base), max(0, st.st_gid - base)) \
                    if st.st_uid >= base else (uid, gid)  # fmt: skip
            ctx.chown(str(place), base + owner[0], base + owner[1])
            # A new ext4 volume carries an empty `lost+found`, which databases refuse.
            with contextlib.suppress(OSError):
                (place / "lost+found").rmdir()
    finally:
        ctx.run(["pct", "unmount", str(vmid)], check=False)
    # Raw options, only root writes them.
    caps = [*BASE_CAPS, *(c for c in unit.capabilities if c not in BASE_CAPS)]
    hook = ensure_hook(ctx)
    ensure_logrotate(ctx)
    raw: dict[str, list[str]] = {
        "lxc.cap.keep": [" ".join(caps)],
        "lxc.idmap": [f"u 0 {base} {ID_RANGE}", f"g 0 {base} {ID_RANGE}"],
        "lxc.console.logfile": [str(ctx.log(vmid))],
        "lxc.cgroup2.pids.max": ["1024"],
        "lxc.hook.mount": [str(hook)],
        "lxc.mount.entry": entries,
        "lxc.environment.runtime": [f"{k}={v}" for k, v in env.items()],
    }
    if plan.trial:
        raw["lxc.include"] = [str(_seal_files(ctx, vmid, plan.trial, address))]
    if unit.user:
        raw["lxc.init.uid"] = [str(uid)]
        raw["lxc.init.gid"] = [str(gid)]
    text = read_conf(conf_path)
    if words:
        text = _with_entrypoint(text, [STARTER_TARGET, ENV_TARGET, "--args"])
    elif starts_with_starter:
        text = _with_entrypoint(text, [STARTER_TARGET, ENV_TARGET, "--", *program])
    elif unit.command:
        text = _with_entrypoint(text, program)
    text = _with_rootfs_ro(text, unit.read_only)
    write_conf(conf_path, set_raw(text, raw))
    for n, device in enumerate(unit.devices):
        ctx.run(["pct", "set", str(vmid), f"--dev{n}", f"{device},uid={uid},gid={gid},mode=0660"])
    firewall = None  # a trial container has no network card: nothing to open or close
    if not plan.trial:
        firewall = _guest_firewall(ctx, settings, unit, vmid, address, peers, proxy)
    meta = {
        "vmid": vmid,
        "unit": unit.name,
        "workload": workload,
        "service": unit.service,
        "role": unit.role,
        "address": address,
        "base": base,
        "uid": uid,
        "gid": gid,
        "image": unit.image,
        "pin": digests[0],
        "manifest": digests[1],
        "allowed": unit.allowed,
        "check": unit.check,
        "volumes": [{"key": key, "name": name} for key, name in mp],
        "firewall": firewall,
        **({"trial": plan.trial} if plan.trial else {}),
        "files": len(unit.files),
        "secret_env": sorted(unit.secret_env),
        **({"words": words} if words else {}),
        "made": datetime.fromtimestamp(ctx.now(), UTC).isoformat(timespec="seconds"),
    }
    _write(meta_path(ctx, vmid), json.dumps(meta, indent=1), 0o600)
    return meta


def _guest_firewall(ctx: Ctx, settings: Settings, unit: Unit, vmid: int, address: str,
                    peers: dict[str, str], proxy: str | None) -> dict[str, Any]:  # fmt: skip
    """The first rules of a guest, and what the rest of them are made from."""
    host_addresses = [settings.host_address] if settings.host_address else []
    peer_addresses = sorted(a for n, a in plan_peers(peers, unit) if a != address)
    # Closed to begin with; the rules of its application come next, from OpsTend, through
    # the Proxmox API (what the backend does with `firewall`, below).
    firewall = {
        "address": address,
        "peers": peer_addresses,
        "host_addresses": host_addresses,
        "proxy": proxy if unit.through_proxy and proxy != address else None,
        "proxy_port": PROXY_PORT,
        "internet": unit.internet,
        "ports": [{"port": p.port, "protocol": p.protocol} for p in unit.ports if p.open],
        "direct": [[a, n] for a, n in unit.direct],
        "lan": unit.lan,
        "nameservers": settings.net.nameservers,
        "server_addresses": server_addresses(ctx, settings.net.bridge),
    }
    fw = firewall_text(
        address=address, host_addresses=host_addresses, internet=unit.internet, facts=firewall
    )
    _write(ctx.fw(vmid), fw, 0o640)
    return firewall


def plan_peers(peers: dict[str, str], unit: Unit) -> list[tuple[str, str]]:
    return [(n, a) for n, a in peers.items() if n != unit.service]


def _with_entrypoint(text: str, argv: list[str]) -> str:
    lines = [x for x in conf_lines(text) if not x.startswith("entrypoint:")]
    cut = next((i for i, line in enumerate(lines) if line.startswith("[")), len(lines))
    for n, word in enumerate(argv):
        conf_line("entrypoint", word, f"part {n + 1} of the command")
    lines.insert(cut, conf_line("entrypoint", shlex.join(argv), "the command"))
    return "\n".join(lines) + "\n"


def _with_rootfs_ro(text: str, ro: bool) -> str:
    lines = []
    for line in conf_lines(text):
        if line.startswith("rootfs: "):
            parts = [p for p in line.split(",") if not p.startswith("ro=")]
            if ro:
                parts.append("ro=1")
            line = ",".join(parts)
        lines.append(line)
    return "\n".join(lines) + "\n"


# --- guests: start, stop, destroy ---------------------------------------------------------------


def status_of(ctx: Ctx, vmid: int) -> str:
    """ "running", "stopped", or "unknown". `lxc-info` answers at once where `pct` takes half
    a second; whatever else it says, `pct` is asked."""
    quick = ctx.run(["lxc-info", "-n", str(vmid), "-s", "-H"], check=False)
    said = quick.out.strip() if quick.code == 0 else ""
    if said == "RUNNING":
        return "running"
    if said == "STOPPED" and ctx.conf(vmid).is_file():  # a container of this server
        return "stopped"
    found = ctx.run(["pct", "status", str(vmid)], check=False)
    return found.out.split(":", 1)[-1].strip() if found.code == 0 else "unknown"


def _said_at(ctx: Ctx, until: float, *asked: str) -> float | None:
    """When the journal last said this; None where it does not, or does not reach so far.
    `subprocess.TimeoutExpired` when there is no answer before `until`."""
    argv = ["journalctl", "-q", "--no-pager", "-o", "short-unix", "-n", "1", *asked]
    if (left := until - ctx.now()) <= 0:
        raise subprocess.TimeoutExpired(argv, 0)
    found = ctx.run(argv, check=False, timeout=left)
    try:
        return float(found.out.split()[0]) if found.code == 0 else None
    except (IndexError, ValueError):
        return None


def _last_run(ctx: Ctx, vmid: int, until: float) -> tuple[float | None, bool | None]:
    """When the last run of a guest began, and whether the kernel ended a program of it at
    the guest's memory limit."""
    # The unit OpsTend starts a guest in (`pct start --debug`), and Proxmox's own at boot.
    units = [f"UNIT=pve-container{kind}@{vmid}.service" for kind in ("", "-debug")]
    started = _said_at(ctx, until, *units, "-g", "^Started ")
    if started is None:
        return None, None
    ended = _said_at(ctx, until, *units, "-g", "Deactivated|Failed with")
    if ended is None or ended < started:
        return started, None
    # Only that run: without its limits a search that finds nothing reads every message the
    # kernel ever left in the journal.
    killed = _said_at(
        ctx, until, f"--since=@{started:.6f}", f"--until=@{ended:.6f}",
        "_TRANSPORT=kernel", "-g", f"^oom-kill:.*,oom_memcg=/lxc/{vmid}[,/]",
    )  # fmt: skip
    return started, killed is not None


def ended_path(ctx: Ctx, vmid: int) -> Path:
    return ctx.state / "ended" / f"{vmid}.json"


def out_of_memory(ctx: Ctx, vmid: int, until: float) -> bool | None:
    """Whether a stopped guest reached its memory limit in its last run, so that the kernel
    ended a program of it: what Podman says of a container too. None: the journal does not
    say, or not before `until`. LXC keeps no exit code of a guest (`lxc-start` ends with 0).

    The answer is noted: the state is asked for all the time, and a guest may be off for
    months. Proxmox writes the guest's LXC configuration at every start, so a note is worth
    nothing once that file is another one."""
    try:
        written = (ctx.lxc_dir / str(vmid) / "config").stat().st_mtime_ns
    except OSError:
        return None  # it never ran on this server
    path, now = ended_path(ctx, vmid), ctx.now()
    first = now  # when it was first asked how this run ended
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        note = json.loads(path.read_text())
        if note["config"] == written:
            if note["said"] is not None:
                return bool(note["said"])
            if now < note["again"]:
                return None
            first = float(note["first"])
    if now >= until:
        return None  # others took the time; it has its turn the next time
    try:
        started, said = _last_run(ctx, vmid, until)
    except subprocess.TimeoutExpired:
        said, again = None, now + JOURNAL_AGAIN
    else:
        # A run without an end: the journal says it in a moment, or the server went down.
        soon = started is not None and now - first < JOURNAL_SOON
        again = now if soon else now + JOURNAL_AGAIN
        # Not while a start may be under way: the journal still tells of the run before.
        began = started is not None and started >= written / 1e9
        if not began and now - written / 1e9 < JOURNAL_SOON:
            return said
    note = {"config": written, "said": said, "first": first, "again": again}
    with contextlib.suppress(OSError):  # the state is told without the note, too
        _write(path, json.dumps(note))
    return said


def stop_guest(ctx: Ctx, vmid: int, grace: int = 30) -> None:
    if status_of(ctx, vmid) == "running":
        if (read_meta(ctx, vmid) or {}).get("role") == "egress":
            grace = 0  # it keeps no data, and its first process does not pass the signal on
        if grace == 0:
            # `pct shutdown --timeout 0` is no "at once": it waits for the container to end
            # by itself. Only `pct stop` kills it (`vm_stop` in PVE/LXC.pm: lxc-stop --kill).
            ctx.run(["pct", "stop", str(vmid)], timeout=60)
            return
        ctx.run(["pct", "shutdown", str(vmid), "--timeout", str(grace), "--forceStop", "1"],
                timeout=grace + 60)  # fmt: skip


def destroy_guest(ctx: Ctx, vmid: int, purge: bool) -> None:
    meta = read_meta(ctx, vmid)
    stop_guest(ctx, vmid, 10 if purge else 30)  # data that stays is written to the end
    if not purge:
        ctx.run(["pct", "set", str(vmid), "--onboot", "0", "--tags", f"{TAG};kept"], check=False)
        if meta:
            _write(meta_path(ctx, vmid), json.dumps({**meta, "replaced": True, "kept": True},
                                                    indent=1), 0o600)  # fmt: skip
        return
    ctx.run(["pct", "destroy", str(vmid), "--purge", "1", "--destroy-unreferenced-disks", "1"],
            timeout=300)  # fmt: skip
    ctx.fw(vmid).unlink(missing_ok=True)
    if meta:
        # What another guest still needs stays: a replacement has the range of the guest
        # before it, and the secrets are those of the unit, not of one container.
        others = [m for m in all_meta(ctx) if int(m["vmid"]) != vmid]
        if not any(m.get("base") == meta["base"] for m in others):
            drop_subid(ctx, int(meta["base"]))
        unit = (meta.get("workload"), meta.get("unit"))
        if all(unit) and not any((m.get("workload"), m.get("unit")) == unit for m in others):
            shutil.rmtree(secret_dir(ctx, str(meta["workload"]), str(meta["unit"])),
                          ignore_errors=True)  # fmt: skip
            with contextlib.suppress(OSError):  # the application's folder, once it is empty
                (ctx.secrets_dir / str(meta["workload"])).rmdir()
    meta_path(ctx, vmid).unlink(missing_ok=True)
    ended_path(ctx, vmid).unlink(missing_ok=True)
    ctx.log(vmid).unlink(missing_ok=True)
    lxc_seal.include_path(seal_folder(ctx), vmid).unlink(missing_ok=True)
    lxc_seal.hook_path(seal_folder(ctx), vmid).unlink(missing_ok=True)


def reaches(ctx: Ctx, entry: dict[str, Any], port: int, timeout: float) -> bool:
    """Whether a port of a guest answers: asked from the server, for a trial container from
    inside the trial's own network."""
    if trial := entry.get("trial"):
        found = lxc_seal.probe(ctx.run, lxc_seal.netns(str(trial)), "tcp",
                               str(entry["address"]), port, "/", timeout)  # fmt: skip
        return bool(found.get("open"))
    return ctx.connect(str(entry["address"]), port, timeout)


def wait_proxy(ctx: Ctx, entry: dict[str, Any]) -> None:
    for _ in range(PROXY_WAIT):
        if reaches(ctx, entry, PROXY_PORT, 2.0):
            return
        ctx.sleep(1)


def start_in_order(ctx: Ctx, entries: list[dict[str, Any]]) -> None:
    """Start guests, the outbound proxy first and the others once it answers."""
    proxy = [e for e in entries if e.get("role") == "egress"]
    for e in proxy:
        _start(ctx, int(e["vmid"]))
        wait_proxy(ctx, e)
    for e in entries:
        if e.get("role") != "egress":
            _start(ctx, int(e["vmid"]))


def _without_passwords(ctx: Ctx, vmid: int, text: str) -> str:
    """`text` with what the secret files of this guest hold left out."""
    meta = read_meta(ctx, vmid)
    if not meta:
        return text
    values: set[str] = set()
    for path in secret_dir(ctx, str(meta["workload"]), str(meta["unit"])).rglob("*"):
        if path.is_file():
            held = path.read_text(errors="replace")
            values.update([held.strip(), *(x.strip() for x in held.splitlines() if len(x) > 5)])
    for value in sorted(filter(None, values), key=len, reverse=True):
        text = text.replace(value, "***")
    return text


ENDED_AT_ONCE = "ended right after its start."


def _why_not(ctx: Ctx, vmid: int, log: str, printed: int) -> str:
    """Why a start failed, short enough to be passed on: the first causes LXC's log names,
    else the last lines the program itself wrote, else the end of LXC's log. Passwords are
    left out before anything is cut short."""
    said = [
        line.split(" - ", 1)[1].split(" - ", 1)[1]
        for line in log.splitlines()
        if line.startswith("ERROR ") and line.count(" - ") >= 2
    ]
    # LXC gets no answer from a container that is gone already: what it wrote says why.
    gone = next((x for x in said or log.splitlines() if "Failed to receive response" in x), "")
    if said and not gone:
        return _without_passwords(ctx, vmid, "; ".join(dict.fromkeys(said[:2])))[:260]
    wrote = ""
    with contextlib.suppress(OSError), ctx.log(vmid).open("rb") as f:
        f.seek(printed)
        wrote = f.read()[-8192:].decode(errors="replace")
    lines = " | ".join(
        x.strip() for x in _without_passwords(ctx, vmid, wrote).splitlines() if x.strip()
    )
    if gone:
        reported = _without_passwords(ctx, vmid, gone).strip()[-80:]
        last = lines[-130:] or "nothing"
        return f"{ENDED_AT_ONCE} Wrote last: {last} (reported: {reported})"
    return lines[-260:] or _without_passwords(ctx, vmid, log).strip()[-260:]


def _not_shown(exc: Exception) -> str:
    said = str(exc)
    return said if lxc_seal.NOT_SHOWN in said else f"{lxc_seal.NOT_SHOWN}: {said}"


def _start(ctx: Ctx, vmid: int) -> None:
    if status_of(ctx, vmid) != "running":
        meta = read_meta(ctx, vmid) or {}
        name = lxc_seal.netns(str(meta["trial"])) if meta.get("trial") else ""
        if name:  # no trial container starts where its seal cannot be shown
            try:
                config = read_conf(ctx.conf(vmid))
                lxc_seal.check_before(ctx.run, seal_folder(ctx), vmid, name, config)
            except (lxc_seal.Broken, Failed, OSError) as exc:
                raise Refused(_not_shown(exc)) from exc
        printed = ctx.log(vmid).stat().st_size if ctx.log(vmid).exists() else 0
        done = ctx.run(["pct", "start", str(vmid), "--debug"], check=False, timeout=300)
        if done.code != 0:
            raise Failed(f"pct start {vmid}: {_why_not(ctx, vmid, done.err + done.out, printed)}")
        if name:
            try:
                lxc_seal.check_running(ctx.run, vmid, name)
            except (lxc_seal.Broken, Failed) as exc:
                stop_guest(ctx, vmid, 0)
                raise Refused(_not_shown(exc)) from exc


# --- actions ------------------------------------------------------------------------------------


def probe(ctx: Ctx) -> dict[str, Any]:
    out: dict[str, Any] = {"node": ctx.node, "arch": ctx.arch, "features": ["lxc-seal", "panel"]}
    pools = json.loads(
        ctx.run(["pvesh", "get", "/pools", "--output-format", "json"], check=False).out or "[]"
    )
    out["pool"] = any(p.get("poolid") == POOL for p in pools)
    options = ctx.run(["pvesh", "get", "/cluster/firewall/options", "--output-format", "json"],
                      check=False)  # fmt: skip
    firewall = json.loads(options.out or "{}") if options.code == 0 else {}
    out["firewall"] = {"datacenter": str(firewall.get("enable", 0)) in ("1", "True", "true")}
    stor = json.loads(ctx.run(["pvesh", "get", f"/nodes/{ctx.node}/storage", "--output-format",
                               "json"], check=False).out or "[]")  # fmt: skip
    out["storages"] = [
        {"name": s["storage"], "content": str(s.get("content", "")).split(","),
         "avail_gb": int(s.get("avail", 0)) >> 30}
        for s in stor if s.get("active")
    ]  # fmt: skip
    out["shared_ranges"] = shared_ranges(ctx)
    out["skopeo"] = ctx.has("skopeo")
    out["compiler"] = ctx.has("gcc")
    out["shipped_starter"] = shipped_starter(ctx) is not None
    out["starter"] = bool(
        out["shipped_starter"]
        or out["compiler"]
        or (ctx.state / "bin" / "opstend-envfile").exists()
    )
    route = ctx.run(["ip", "-4", "-json", "route", "show", "default"], check=False)
    try:
        default = json.loads(route.out or "[]")[0]
        out["default"] = {"gateway": default.get("gateway"), "dev": default.get("dev")}
    except (ValueError, IndexError):
        out["default"] = None
    try:
        settings = read_settings(ctx)
        out["settings"] = json.loads(settings.model_dump_json())
    except Refused as exc:
        out["settings"] = None
        out["settings_problem"] = str(exc)
    return out


def configure(ctx: Ctx, settings: Settings) -> dict[str, Any]:
    settings.checked()
    stor = json.loads(ctx.run(["pvesh", "get", f"/nodes/{ctx.node}/storage", "--output-format",
                               "json"]).out or "[]")  # fmt: skip
    content = {s["storage"]: str(s.get("content", "")).split(",") for s in stor if s.get("active")}
    if "rootdir" not in content.get(settings.storage, []):
        raise Refused(f"the storage {settings.storage} cannot hold container disks")
    if "vztmpl" not in content.get(settings.template_storage, []):
        raise Refused(f"the storage {settings.template_storage} cannot hold container images")
    ensure_pool(ctx)
    _write(ctx.settings_file, settings.model_dump_json(indent=1), 0o644)
    return {"configured": True}


def _entry_for(ctx: Ctx, unit: str) -> dict[str, Any]:
    return guest_of(ctx, unit)


def deploy(ctx: Ctx, req: Request) -> dict[str, Any]:
    settings = read_settings(ctx)
    ensure_pool(ctx)
    if not ctx.has("skopeo"):
        raise Refused("skopeo is not installed on this server")
    if req.sealed:
        return deploy_trial(ctx, settings, req)
    with _locked(ctx):
        olds = {u.name: old for u in req.units if (old := holder(ctx, u.name))}
        new = [u for u in req.units if u.name not in olds]
        ids = pick_vmids(ctx, settings, len(req.units))
        addresses = pick_addresses(ctx, settings, len(new))
        plans: list[Plan] = []
        spare = iter(addresses)
        taken = taken_ranges(ctx)
        for u, vmid in zip(req.units, ids, strict=True):
            old = olds.get(u.name)
            if old:
                ran = status_of(ctx, int(old["vmid"])) == "running"
                plans.append(Plan(u, vmid, str(old["address"]), int(old["base"]), old, ran))
            else:
                base = free_base(vmid, taken)
                taken.append((base, ID_RANGE))
                plans.append(Plan(u, vmid, next(spare), base))
        by_service = {p.unit.service: p.address for p in plans}
        by_service.update(req.hosts)
        proxy = next((p.address for p in plans if p.unit.role == "egress"), None)
        made: list[dict[str, Any]] = []
        try:
            for i, p in enumerate(plans):
                peers = {s: a for s, a in by_service.items() if s != p.unit.service}
                made.append(make_guest(ctx, settings, req.workload, p, peers, proxy,
                                       1 if p.unit.role == "egress" else 2 + i, req.restart_on_boot))  # fmt: skip
        except BaseException as exc:
            for m in made:
                with contextlib.suppress(Exception):
                    destroy_guest(ctx, int(m["vmid"]), purge=True)
            if isinstance(exc, Exception) and (back := _take_into_use_again(ctx, req)):
                return back
            raise
        handed: list[tuple[Plan, dict[str, Any], list[tuple[str, str]]]] = []
        try:
            for p, meta in zip(plans, made, strict=True):
                if p.old:
                    handed.append((p, meta, []))
                    _handover(ctx, p, meta, handed[-1][2])
            if req.start:
                start_in_order(ctx, made)
        except BaseException as exc:
            for p, meta, moved in reversed(handed):
                with contextlib.suppress(Exception):
                    _take_back(ctx, p, meta, moved)
            stranded = _undo_new(ctx, plans, made)
            if stranded and isinstance(exc, Exception):
                raise Failed(
                    f"{exc}; data stayed on container {', '.join(map(str, stranded))}, which "
                    "was stopped and kept: installing again finds it"
                ) from exc
            if isinstance(exc, Exception) and (back := _take_into_use_again(ctx, req)):
                return back
            raise
        for p, _meta, _moved in handed:
            _drop_old(ctx, p)
    return {"units": {m["unit"]: {"vmid": m["vmid"], "address": m["address"],
                                  "pin": m["pin"], "firewall": m["firewall"]}
                      for m in made}, "node": ctx.node}  # fmt: skip


# --- trials in the sealed sandbox -------------------------------------------------------------


def seal_folder(ctx: Ctx) -> Path:
    """What LXC reads for trial containers: root's, and in no container's view."""
    return ctx.state / "seal"


def _seal_files(ctx: Ctx, vmid: int, trial: str, address: str) -> Path:
    folder = seal_folder(ctx)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    hook = lxc_seal.hook_text(lxc_seal.netns(trial), vmid, address)
    _write(lxc_seal.hook_path(folder, vmid), hook, 0o700)
    include = lxc_seal.include_path(folder, vmid)
    _write(include, lxc_seal.include_text(folder, vmid), 0o600)
    return include


def _volume_lines(ctx: Ctx, workload: str) -> dict[str, list[str]]:
    """The data volumes of the containers of one application, as their settings name them."""
    out = {}
    for m in all_meta(ctx):
        if m.get("workload") == workload and not m.get("trial"):
            with contextlib.suppress(OSError):
                text = read_conf(ctx.conf(int(m["vmid"]))).split("\n[", 1)[0]
                out[str(m["vmid"])] = sorted(re.findall(r"(?m)^mp\d+: .*$", text))
    return out


def _room_for_a_trial(ctx: Ctx, settings: Settings, req: Request) -> None:
    """A trial takes what the application takes, a second time, beside it. It does not
    start where that would leave the server short."""
    wanted = sum(u.memory_mb for u in req.units)
    found = re.search(r"(?m)^MemAvailable:\s+(\d+) kB", ctx.meminfo.read_text())
    free = int(found.group(1)) // 1024 if found else 0
    if free - wanted < TRIAL_MEMORY_KEPT_MB:
        raise Refused(
            f"not enough free memory for a second copy: it needs {wanted} MB, {free} MB are "
            f"free and {TRIAL_MEMORY_KEPT_MB} MB stay free"
        )
    listed = ctx.run(["pvesm", "status", "--storage", settings.storage]).out
    row = next(
        (x.split() for x in listed.splitlines() if x.split()[:1] == [settings.storage]), None
    )
    if row is None or len(row) < 6:
        raise Refused(f"how much room the storage {settings.storage} has could not be read")
    total, avail = int(row[3]) * 1024, int(row[5]) * 1024
    needed = req.data_bytes + sum(u.disk_gb for u in req.units) * 10**9
    keep = max(2 * 10**9, total // 10)
    if avail - needed < keep:
        raise Refused(
            f"not enough room on the storage {settings.storage}: the copy needs "
            f"{needed // 10**9} GB, {avail // 10**9} GB are free and {keep // 10**9} GB stay free"
        )


def trial_records(ctx: Ctx) -> Path:
    return ctx.state / "trials"


def deploy_trial(ctx: Ctx, settings: Settings, req: Request) -> dict[str, Any]:
    """Containers of a trial: numbers, ID ranges and addresses of their own, no network card,
    empty volumes, never started with the server. One trial at a time on a server."""
    if req.start or any(u.devices for u in req.units):
        raise Refused("a trial container gets no device and is started on its own")
    if any(holder(ctx, u.name) for u in req.units):
        raise Refused("a trial container cannot take the place of a container that exists")
    clear_trials(ctx, older_than=TRIAL_MAX_AGE)
    name = lxc_seal.netns(req.workload)
    with _locked(ctx):
        if any(m.get("trial") for m in all_meta(ctx)):
            raise Refused("another trial is running on this server")
        _room_for_a_trial(ctx, settings, req)
        record = trial_records(ctx) / f"{req.workload}.json"
        record.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        noted = {"of": req.of, "volumes": _volume_lines(ctx, req.of), "made": ctx.now()}
        _write(record, json.dumps(noted), 0o600)
        ids = pick_vmids(ctx, settings, len(req.units))
        taken = taken_ranges(ctx)
        plans = []
        for i, (u, vmid) in enumerate(zip(req.units, ids, strict=True)):
            base = free_base(vmid, taken)
            taken.append((base, ID_RANGE))
            plans.append(Plan(u, vmid, lxc_seal.address(i), base, trial=req.workload))
        by_service = {p.unit.service: p.address for p in plans}
        proxy = next((p.address for p in plans if p.unit.role == "egress"), None)
        made: list[dict[str, Any]] = []
        try:
            lxc_seal.close_network(ctx.run, name)  # one an ended trial left behind
            lxc_seal.open_network(ctx.run, name)
            for i, p in enumerate(plans):
                peers = {s: a for s, a in by_service.items() if s != p.unit.service}
                made.append(make_guest(ctx, settings, req.workload, p, peers, proxy,
                                       1 if p.unit.role == "egress" else 2 + i, False))  # fmt: skip
        except BaseException:
            for m in made:
                with contextlib.suppress(Exception):
                    destroy_guest(ctx, int(m["vmid"]), purge=True)
            with contextlib.suppress(Exception):
                end_trial(ctx, req.workload)
            raise
    audit(ctx, "trial made", trial=req.workload, of=req.of, guests=[m["vmid"] for m in made])
    return {"units": {m["unit"]: {"vmid": m["vmid"], "address": m["address"], "pin": m["pin"],
                                  "firewall": None}
                      for m in made}, "node": ctx.node, "sealed": True}  # fmt: skip


def end_trial(ctx: Ctx, trial: str) -> list[str]:
    """What is left of a trial once its containers are gone: its network and notes. Says
    which containers of the application that was tried do not have the volumes they had."""
    if any(m.get("trial") == trial for m in all_meta(ctx)):
        return []
    lxc_seal.close_network(ctx.run, lxc_seal.netns(trial))
    record = trial_records(ctx) / f"{trial}.json"
    try:
        noted = json.loads(record.read_text())
    except (OSError, ValueError):
        return []
    now = _volume_lines(ctx, str(noted.get("of") or ""))
    changed = sorted(v for v, lines in noted.get("volumes", {}).items() if now.get(v) != lines)
    if changed:
        audit(ctx, "trial: volumes changed", trial=trial, of=noted.get("of"), guests=changed)
    record.unlink(missing_ok=True)
    return changed


def clear_trials(ctx: Ctx, older_than: float = 0) -> list[int]:
    """Remove what trials left behind: all of it, or what is older than `older_than`."""
    members = pool_members(ctx)
    removed: list[int] = []
    trials: set[str] = set()
    records = trial_records(ctx)
    for path in sorted(records.glob("*.json")) if records.is_dir() else []:
        try:
            made = float(json.loads(path.read_text())["made"])
        except (OSError, ValueError, KeyError, TypeError):
            made = 0
        if ctx.now() - made >= older_than:
            trials.add(path.stem)
    for m in all_meta(ctx):
        if m.get("trial") in trials and int(m["vmid"]) in members:
            destroy_guest(ctx, int(m["vmid"]), purge=True)
            removed.append(int(m["vmid"]))
    for trial in sorted(trials):
        end_trial(ctx, trial)
    for vmid in removed:
        log.warning("container %s of an ended trial was removed", vmid)
    return removed


def _carried_paths(ctx: Ctx, p: Plan) -> dict[str, str]:
    """Where the volumes `_handover` gives the new guest are mounted: where the old one
    has them."""
    if not p.old:
        return {}
    wanted = {v.name for v in p.unit.volumes}
    text = read_conf(ctx.conf(int(p.old["vmid"])))
    found = {}
    for entry in p.old.get("volumes", []):
        spec = conf_value(text, entry["key"]) if entry["name"] in wanted else None
        if spec and (at := re.search(r"(?:^|,)mp=([^,]+)", spec)):
            found[str(entry["name"])] = at.group(1)
    return found


def _mp_keys(text: str) -> set[int]:
    return {int(m.group(1)) for m in re.finditer(r"(?m)^mp(\d+): ", text)}


def _handover(ctx: Ctx, p: Plan, meta: dict[str, Any], moved: list[tuple[str, str]]) -> None:
    """The new guest takes the old one's place: the old stops and its data volumes go over
    to the new one. `moved` gets (old key, new key) of each as it goes, and the new guest
    names it at once: whatever stops this, it is known where each volume is."""
    old = p.old or {}
    old_vmid, new_vmid = int(old["vmid"]), int(meta["vmid"])
    stop_guest(ctx, old_vmid, 30)
    wanted = {v.name for v in p.unit.volumes}
    names = {str(v["key"]): str(v["name"]) for v in meta.get("volumes", [])}
    for entry in old.get("volumes", []):
        if (
            entry["name"] not in wanted
            or conf_value(read_conf(ctx.conf(old_vmid)), entry["key"]) is None
        ):
            continue
        used = _mp_keys(read_conf(ctx.conf(new_vmid)))
        n = next(i for i in range(32) if i not in used)
        ctx.run(["pct", "move-volume", str(old_vmid), entry["key"], "--target-vmid", str(new_vmid),
                 "--target-volume", f"mp{n}"], timeout=3600)  # fmt: skip
        moved.append((entry["key"], f"mp{n}"))
        names[f"mp{n}"] = entry["name"]
        _write(meta_path(ctx, new_vmid), json.dumps(
            {**meta, "volumes": [{"key": k, "name": v} for k, v in names.items()]}, indent=1))  # fmt: skip
    _write(meta_path(ctx, old_vmid), json.dumps({**old, "replaced": True, "volumes": []}, indent=1))


def _take_back(ctx: Ctx, p: Plan, meta: dict[str, Any], moved: list[tuple[str, str]]) -> None:
    """The new guest did not start: its volumes go back to the old one. That one is started
    only if it ran before: a copy left stopped, by a move or a person, stays so."""
    old = p.old or {}
    old_vmid, new_vmid = int(old["vmid"]), int(meta["vmid"])
    stop_guest(ctx, new_vmid, 30)  # it may have written to the volumes that go back
    for old_key, new_key in moved:
        ctx.run(["pct", "move-volume", str(new_vmid), new_key, "--target-vmid", str(old_vmid),
                 "--target-volume", old_key], timeout=3600)  # fmt: skip
    _write(meta_path(ctx, old_vmid), json.dumps(old, indent=1))
    if p.ran:
        _start(ctx, old_vmid)


def _undo_new(ctx: Ctx, plans: list[Plan], made: list[dict[str, Any]]) -> list[int]:
    """Remove the guests of a deploy that failed. One that carries a volume it did not get
    empty is never removed: it stays, stopped, as the unit's guest. Returns those."""
    stranded: list[int] = []
    for p, m in zip(plans, made, strict=True):
        vmid = int(m["vmid"])
        try:
            own = {int(str(v["key"])[2:]) for v in m.get("volumes", [])}
            carries = bool(_mp_keys(read_conf(ctx.conf(vmid))) - own)
        except OSError:
            carries = True  # not known: nothing is deleted
        if not carries:
            with contextlib.suppress(Exception):
                destroy_guest(ctx, vmid, purge=True)
            continue
        stranded.append(vmid)
        with contextlib.suppress(Exception):
            stop_guest(ctx, vmid, 30)
        ctx.run(["pct", "set", str(vmid), "--onboot", "0"], check=False)
        if p.old:  # `holder` finds the guest that has the data
            old = read_meta(ctx, int(p.old["vmid"])) or p.old
            _write(meta_path(ctx, int(p.old["vmid"])),
                   json.dumps({**old, "replaced": True}, indent=1))  # fmt: skip
    return stranded


def _drop_old(ctx: Ctx, p: Plan) -> None:
    """The replaced guest is gone for good. If it still holds a volume the new unit does
    not use, it stays (stopped) with it."""
    old = p.old or {}
    vmid = int(old["vmid"])
    if _mp_keys(read_conf(ctx.conf(vmid))):
        destroy_guest(ctx, vmid, purge=False)
        return
    ctx.run(["pct", "destroy", str(vmid), "--purge", "1"], timeout=300)
    ctx.fw(vmid).unlink(missing_ok=True)
    meta_path(ctx, vmid).unlink(missing_ok=True)
    # Its ID range is the new guest's too (same base): the allowed range stays.


def power(ctx: Ctx, req: Request) -> dict[str, Any]:
    if req.verb in ("start", "restart"):
        restore_ranges(ctx)
    entries = _entries(ctx, req)
    if req.verb in ("onboot", "noboot"):
        for e in [e for e in entries if not e.get("trial")]:  # a trial never does
            ctx.run(
                ["pct", "set", str(e["vmid"]), "--onboot", "1" if req.verb == "onboot" else "0"]
            )
    elif req.verb == "stop":
        for e in sorted(entries, key=lambda e: e.get("role") == "egress"):
            stop_guest(ctx, int(e["vmid"]), req.grace)
    elif req.verb == "start":
        start_in_order(ctx, entries)
    else:
        for e in sorted(entries, key=lambda e: e.get("role") == "egress"):
            stop_guest(ctx, int(e["vmid"]), req.grace)
        start_in_order(ctx, entries)
    out: dict[str, Any] = {"units": [e["unit"] for e in entries]}
    if req.verb == "stop":  # looked at here, so that the leader need not ask again
        out["down"] = [e["unit"] for e in entries if status_of(ctx, int(e["vmid"])) == "stopped"]
    return out


def _entries(ctx: Ctx, req: Request) -> list[dict[str, Any]]:
    if req.names:
        return [guest_of(ctx, n) for n in req.names]
    members = pool_members(ctx)
    return [m for m in all_meta(ctx) if m.get("workload") == req.workload
            and not m.get("replaced") and int(m["vmid"]) in members]  # fmt: skip


def destroy(ctx: Ctx, req: Request) -> dict[str, Any]:
    removed = []
    trials: set[str] = set()
    members = pool_members(ctx)
    for m in all_meta(ctx):
        wanted = m.get("unit") in req.names or (req.workload and m.get("workload") == req.workload)
        if wanted and int(m["vmid"]) in members:
            destroy_guest(ctx, int(m["vmid"]), req.purge or bool(m.get("trial")))
            removed.append(m["unit"])
            if m.get("trial"):
                trials.add(str(m["trial"]))
    records = trial_records(ctx)
    if req.workload and (records / f"{req.workload}.json").is_file():
        trials.add(req.workload)
    changed = [v for t in sorted(trials) for v in end_trial(ctx, t)]
    return {"removed": removed, **({"changed": changed} if changed else {})}


def network(ctx: Ctx, req: Request) -> dict[str, Any]:
    """What the firewall of each container of an application is made from, as it is now:
    for containers that were made before the rules were as today. Changes nothing."""
    settings = read_settings(ctx)
    members = pool_members(ctx)
    own = server_addresses(ctx, settings.net.bridge)
    units = {}
    for m in all_meta(ctx):
        if m.get("workload") != req.workload or m.get("replaced") or int(m["vmid"]) not in members:
            continue
        facts = {
            **m["firewall"],
            "address": m["address"],
            "direct": [[a, n] for a, n in req.ways],
            "lan": req.lan,
            "nameservers": settings.net.nameservers,
            "server_addresses": own,
        }
        units[m["unit"]] = {"vmid": int(m["vmid"]), "firewall": facts}
    return {"units": units, "node": ctx.node}


def state(ctx: Ctx, req: Request) -> dict[str, Any]:
    members = pool_members(ctx)
    until = ctx.now() + JOURNAL_WAIT
    out = []
    for m in all_meta(ctx):
        if int(m["vmid"]) not in members or (m.get("replaced") and not req.kept):
            continue
        if req.names and m["unit"] not in req.names:
            continue
        if not req.names and req.workload and m.get("workload") != req.workload:
            continue
        if m.get("trial") and not (req.names or req.workload):
            continue  # a trial is nobody's application: only who asks for it sees it
        volumes = [v["name"] for v in m.get("volumes", [])]
        if m.get("replaced") and not (volumes := _keeps(ctx, m)):
            continue
        status = status_of(ctx, int(m["vmid"]))
        out.append({"unit": m["unit"], "vmid": m["vmid"], "status": status,
                    "out_of_memory": out_of_memory(ctx, int(m["vmid"]), until) if status == "stopped" else None,
                    "address": m["address"], "workload": m.get("workload"), "pin": m.get("pin"),
                    "base": m["base"], "volumes": volumes,
                    "image": m.get("image"), "check": bool(m.get("check")), "secret_env": m.get("secret_env", []),
                    "secrets_missing": bool(missing_secrets(ctx, int(m["vmid"]))),
                    "last_check": m.get("last_check")})  # fmt: skip
    return {"units": out}


def missing_secrets(ctx: Ctx, vmid: int) -> list[str]:
    """The files of this server's secrets a guest mounts that are not there any more."""
    try:
        text = read_conf(ctx.conf(vmid))
    except OSError:
        return []
    own = f"{ctx.secrets_dir}/"
    sources = [entry.split()[0] for entry in raw_values(text, "lxc.mount.entry") if entry.split()]
    return [s for s in sources if s.startswith(own) and not Path(s).exists()]


def rewrite_secrets(ctx: Ctx, req: Request) -> dict[str, Any]:
    """Write the secret files of these units again, where a guest of theirs misses them:
    without them it does not start the next time."""
    written = []
    with _locked(ctx):
        for unit in req.units:
            entry = holder(ctx, unit.name)
            if not entry or not missing_secrets(ctx, int(entry["vmid"])):
                continue
            write_secret_files(ctx, str(entry["workload"]), unit, int(entry["base"]),
                               int(entry["uid"]), int(entry["gid"]),
                               entry.get("words", []))  # fmt: skip
            written.append(unit.name)
    return {"written": written}


def logs(ctx: Ctx, req: Request) -> dict[str, Any]:
    entry = guest_of(ctx, req.names[0])
    path = ctx.log(int(entry["vmid"]))
    try:
        lines = path.read_text(errors="replace").splitlines()[-req.lines :]
    except OSError:
        lines = []
    return {"text": "\n".join(lines)}


def run_in_guest(ctx: Ctx, entry: dict[str, Any], argv: list[str], stdin: bytes | None,
                 timeout: float, panel: dict[str, str] | None = None) -> Out:  # fmt: skip
    vmid = int(entry["vmid"])
    if status_of(ctx, vmid) != "running":
        raise Refused(f"{entry['unit']} is not running")
    text = read_conf(ctx.conf(vmid))
    env = base_env(text)
    args = ["lxc-attach", "-n", str(vmid), "-u", str(entry["uid"]), "-g", str(entry["gid"]),
            "--clear-env"]  # fmt: skip
    # Only what the guest's settings show anyway (never a secret): its search path and the
    # variables of the image and the adapter.
    for key in ("PATH", "HOME", "LANG"):
        if key in env:
            args += ["-v", f"{key}={env[key]}"]
    # Ending lxc-attach leaves what it started inside the container: the mark finds it.
    mark = f"{COMMAND_MARK if panel is None else PANEL_MARK}={secrets.token_hex(16)}"
    marked = [*args]
    for value in (mark, *(f"{k}={v}" for k, v in (panel or {}).items())):
        marked += ["-v", value]
    if panel is not None:
        return ctx.panel([*marked, "--", *argv], stdin, timeout, mark)
    done = ctx.command([*marked, "--", *argv], stdin, timeout, mark)
    if done.timed_out:
        raise subprocess.TimeoutExpired([*args, "--", *argv], timeout)
    return done


def exec_(ctx: Ctx, req: Request) -> dict[str, Any]:
    entry = guest_of(ctx, req.names[0])
    argv = req.argv or (list(entry.get("check") or []) if req.mode == "check" else [])
    if not argv:
        raise Refused(f"{entry['unit']} has no check")
    program = program_ok(argv[0])
    allowed = entry.get("allowed") or []
    if program not in allowed:
        audit(ctx, "exec refused", unit=entry["unit"], program=program, why="not in the adapter")
        raise Refused(f"{program} is not a program of the adapter of {entry['unit']}")
    if req.mode == "check":
        check = entry.get("check") or []
        if not check or argv[: len(check)] != check:
            audit(ctx, "exec refused", unit=entry["unit"], program=program, why="not its check")
            raise Refused("only the check of the adapter runs as a check")
    stdin = base64.b64decode(req.stdin) if req.stdin else None
    audit(ctx, "exec", unit=entry["unit"], vmid=entry["vmid"], mode=req.mode, program=program,
          arguments=len(argv) - 1, stdin_bytes=len(stdin or b""))  # fmt: skip
    panel = req.env if req.mode == "panel" else None
    done = run_in_guest(ctx, entry, argv, stdin, req.timeout, panel)
    if req.mode == "check":
        meta = read_meta(ctx, int(entry["vmid"])) or entry
        meta["last_check"] = {"code": done.code, "output": (done.out + done.err)[-500:]}
        _write(meta_path(ctx, int(entry["vmid"])), json.dumps(meta, indent=1), 0o600)
    most = PANEL_MAX_OUTPUT if panel is not None else EXEC_MAX_OUTPUT
    return {"code": done.code, "stdout": done.out[:most], "stderr": done.err[:EXEC_MAX_OUTPUT],
            **({"timed_out": True} if done.timed_out else {})}  # fmt: skip


def probe_tcp(ctx: Ctx, req: Request) -> dict[str, Any]:
    entry = guest_of(ctx, req.names[0])
    return {"open": reaches(ctx, entry, req.port, min(req.timeout, 30))}


def probe_http(ctx: Ctx, req: Request) -> dict[str, Any]:
    entry = guest_of(ctx, req.names[0])
    port, timeout = req.port or 80, min(req.timeout, 30)
    if trial := entry.get("trial"):
        found = lxc_seal.probe(ctx.run, lxc_seal.netns(str(trial)), "http",
                               str(entry["address"]), port, req.path, timeout)  # fmt: skip
        return {"status": int(found.get("status") or 0), "body": str(found.get("body") or "")}
    status, body = ctx.http(str(entry["address"]), port, req.path, timeout)
    return {"status": status, "body": body}


BACKUP_PREFIX = "opstend-"


def backup(ctx: Ctx, req: Request) -> dict[str, Any]:
    entry = guest_of(ctx, req.names[0])
    folder = Path(req.destination)
    if not folder.is_absolute() or ".." in folder.parts:
        raise Refused("the backup folder must be an absolute path")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder.chmod(0o700)  # the archives hold the application's data
    # vzdump's tar runs as the guest's root, an ordinary user to the server, and reads the
    # configuration vzdump lays in its working folder: it must be able to walk there.
    work = ctx.state / "work"
    work.mkdir(parents=True, exist_ok=True)
    for made in (ctx.state, work):
        made.chmod(0o711)
    with pct.usual_umask():
        ctx.run(["vzdump", str(entry["vmid"]), "--mode", "stop", "--compress", "zstd",
                 "--tmpdir", str(work), "--dumpdir", str(folder)], timeout=3600)  # fmt: skip
    for written in folder.glob(f"vzdump-lxc-{entry['vmid']}-*"):
        written.chmod(0o600)
    newest = max(
        folder.glob(f"vzdump-lxc-{entry['vmid']}-*.tar.zst"), key=lambda p: p.stat().st_mtime
    )
    return {"file": newest.name}


def _own_volumes(ctx: Ctx, vmid: int, text: str, base: int, uid: int, gid: int) -> None:
    """A restored volume's top folder comes back as root's: give it to the guest's user again,
    as it was made."""
    places = re.findall(r"(?m)^mp\d+:.*?\bmp=([^,\s]+)", text)
    if not places:
        return
    ctx.run(["pct", "mount", str(vmid)])
    try:
        for place in places:
            folder = ctx.lxc_dir / str(vmid) / "rootfs" / place.lstrip("/")
            ctx.chown(str(folder), base + uid, base + gid)
            # As at the first making: the new volume carries an empty `lost+found`.
            with contextlib.suppress(OSError):
                (folder / "lost+found").rmdir()
    finally:
        ctx.run(["pct", "unmount", str(vmid)], check=False)


def restore(ctx: Ctx, req: Request) -> dict[str, Any]:
    """A new guest from a backup of one of OpsTend's: same ID range and files, a new number
    and address."""
    settings = read_settings(ctx)
    archive = Path(req.destination)
    if not archive.is_absolute() or ".." in archive.parts or not archive.is_file():
        raise Refused("the backup file must be an absolute path to a file")
    source = guest_of(ctx, req.names[0])
    with _locked(ctx):
        (vmid,) = pick_vmids(ctx, settings, 1)
        (address,) = pick_addresses(ctx, settings, 1)
        argv = ["pct", "restore", str(vmid), str(archive), "--pool", POOL, "--storage",
                 settings.storage, "--unprivileged", "1"]  # fmt: skip
        with pct.open_to_guest(ctx.lxc_dir, vmid):
            ctx.run(argv, timeout=3600)
        conf = ctx.conf(vmid)
        text = read_conf(conf)
        text = re.sub(r"ip=[0-9.]+/", f"ip={address}/", text)
        text = re.sub(r"(?m)^hostname: .*$", conf_line("hostname", req.new_name), text)
        text = re.sub(r"(?m)^lxc\.console\.logfile: .*$",
                      f"lxc.console.logfile: {ctx.log(vmid)}", text)  # fmt: skip
        write_conf(conf, text)
        _own_volumes(ctx, vmid, text, int(source["base"]), int(source["uid"]), int(source["gid"]))
        meta = {**source, "vmid": vmid, "unit": req.new_name, "address": address, "replaced": False}
        meta.pop("last_check", None)
        _write(meta_path(ctx, vmid), json.dumps(meta, indent=1))
    return {"vmid": vmid, "address": address}


@contextlib.contextmanager
def _volume_lock(ctx: Ctx, vmid: int, wait: bool = True) -> Iterator[bool]:
    """Held while the volumes of a container are mounted by this program. Yields whether
    it is held; with `wait` False it does not wait for another holder."""
    ctx.state.mkdir(parents=True, exist_ok=True)
    with (ctx.state / f"volume-{vmid}.lock").open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _left_mounted(ctx: Ctx, vmid: int) -> bool:
    """`pct mount` locks a container; a program that is ended in between leaves it so,
    and it does not start any more."""
    try:
        return re.search(r"(?m)^lock: mounted$", read_conf(ctx.conf(vmid))) is not None
    except OSError:
        return False


def _unmount(ctx: Ctx, vmid: int) -> bool:
    """Let go of a container's mount; whether its lock is gone."""
    ctx.run(["pct", "unmount", str(vmid)], check=False)
    return not _left_mounted(ctx, vmid)


def _stays_locked(vmid: int) -> str:
    return (
        f"container {vmid} stays mounted and locked, so it does not start; on its server: "
        f"`pct unmount {vmid}`"
    )


def release_mounts(ctx: Ctx) -> list[int]:
    """Let go of the containers of OpsTend that an ended copy left mounted and locked."""
    released = []
    for meta in all_meta(ctx):
        vmid = int(meta["vmid"])
        with _volume_lock(ctx, vmid, wait=False) as held:
            if held and _left_mounted(ctx, vmid):
                if _unmount(ctx, vmid):
                    released.append(vmid)
                else:
                    log.warning("%s", _stays_locked(vmid))
    return released


@contextlib.contextmanager
def volume_dir(ctx: Ctx, unit: str, volume: str) -> Iterator[Path]:
    """The folder of one data volume of a container of OpsTend, while it is read or
    written. The container must be stopped: while it runs, its volumes are mounted in its
    own view only and the folder on this server is empty. It is mounted for the time."""
    entry = guest_of(ctx, unit)
    vmid = int(entry["vmid"])
    key = next((str(v["key"]) for v in entry.get("volumes", []) if v["name"] == volume), "")
    if not key:
        raise Refused(f"{unit}: there is no data volume {volume}")
    found = re.search(rf"(?m)^{re.escape(key)}:.*?\bmp=([^,\s]+)", read_conf(ctx.conf(vmid)))
    if not found:
        raise Refused(f"{unit}: the data volume {volume} has no place in the container")
    with _volume_lock(ctx, vmid):
        if status_of(ctx, vmid) == "running":
            raise Refused(f"{unit}: stop the container first; its data is not readable while "
                          "it runs")  # fmt: skip
        if _left_mounted(ctx, vmid) and not _unmount(ctx, vmid):
            raise Refused(f"{unit}: {_stays_locked(vmid)}")
        ctx.run(["pct", "mount", str(vmid)])
        try:
            root = (ctx.lxc_dir / str(vmid) / "rootfs").resolve()
            place = (root / found.group(1).lstrip("/")).resolve()
            if root not in place.parents:
                raise Refused(f"{unit}: the data volume {volume} is outside the container")
            if not place.is_dir():
                raise Refused(f"{unit}: the folder of the data volume {volume} is not there")
            yield place
        except BaseException:
            if not _unmount(ctx, vmid):
                log.warning("%s", _stays_locked(vmid))
            raise
        if not _unmount(ctx, vmid):
            raise Refused(f"{unit}: {_stays_locked(vmid)}")


# -- a suggestion for a server that is not set up yet (#1006) -------------------------------

WANTED_ADDRESSES, FEWEST_ADDRESSES = 20, 5
ADDRESSES_TRIED = 64  # each one that is free costs a second of waiting for an answer
DISK_GB, IMAGES_GB = 10, 2  # what a storage must have free to be suggested


class _AsText:
    """This server as `core_guest`'s checks of an address look at it."""

    def __init__(self, ctx: Ctx) -> None:
        self._ctx, self.pve = ctx, ctx.pve

    def run(self, argv: list[str], check: bool = True) -> str:
        return self._ctx.run(argv, check=check).out


def _free_block(server: Any, net: dict[str, Any]) -> list[str]:
    """Addresses that follow each other and nobody has, from the upper end of the network,
    where routers seldom hand any out. Each is looked at as a typed one is (#1019)."""
    from opstend.proxmox import core_guest

    network = ipaddress.IPv4Interface(f"{net['host']}/{net['prefix']}").network
    taken = core_guest.guest_addresses(server) | {net["host"], net["gateway"]}
    best: list[str] = []
    run: list[str] = []
    for n in range(1, min(ADDRESSES_TRIED, network.num_addresses - 2) + 1):
        ip = str(network.broadcast_address - n)
        if ip in taken or core_guest._answers(server, ip, net):
            run = []
            continue
        run.append(ip)
        if len(run) > len(best):
            best = list(run)
        if len(best) >= WANTED_ADDRESSES:
            break
    return best[::-1] if len(best) >= FEWEST_ADDRESSES else []


def _roomiest(storages: list[dict[str, Any]], content: str, gb: int,
              preferred: tuple[str, ...]) -> str:  # fmt: skip
    fit = {
        str(s["storage"]): int(s.get("avail", 0))
        for s in storages
        if s.get("active")
        and content in str(s.get("content", "")).split(",")
        and int(s.get("avail", 0)) >> 30 >= gb
    }
    named = next((n for n in preferred if n in fit), "")
    return named or max(fit, key=lambda n: fit[n], default="")


def suggest(ctx: Ctx) -> dict[str, Any]:
    """Container settings that would work here, for a person to confirm. Nothing is changed.
    `missing` says in codes why there is no suggestion."""
    from opstend.proxmox import core_guest, directory_vm

    server: Any = _AsText(ctx)
    missing: list[str] = []
    said = ctx.run(["pvesh", "get", f"/nodes/{ctx.node}/storage", "--output-format", "json"],
                   check=False)  # fmt: skip
    storages = json.loads(said.out or "[]")
    disks = _roomiest(storages, "rootdir", DISK_GB, ("local-lvm", "local-zfs"))
    images = _roomiest(storages, "vztmpl", IMAGES_GB, ("local",))
    if not disks:
        missing.append("disk_storage")
    if not images:
        missing.append("image_storage")
    block: list[str] = []
    try:
        net = core_guest.host_network(server, "")
    except core_guest.Refused:
        net = {}
        missing.append("network")
    if net and not (net["gateway"] and 8 <= net["prefix"] <= 30):
        missing.append("network")
    elif net and not (block := _free_block(server, net)):
        missing.append("addresses")
    if missing:
        return {"settings": None, "missing": missing}
    try:
        resolv = directory_vm.resolv_conf(ctx.etc, ctx.resolved)
    except OSError:
        resolv = ""
    settings = Settings(
        net=Net(bridge=net["bridge"], prefix=net["prefix"], gateway=net["gateway"],
                first=block[0], last=block[-1],
                nameservers=directory_vm.host_resolvers(lambda: resolv) or [net["gateway"]]),
        storage=disks, template_storage=images, host_address=net["host"],
    )  # fmt: skip
    return {"settings": settings.checked().model_dump(mode="json"), "missing": []}


def handle(req: Request, ctx: Ctx | None = None) -> dict[str, Any]:
    ctx = ctx or real_ctx()
    req = req.checked()
    if req.action == "probe":
        return probe(ctx)
    if req.action == "suggest":
        return suggest(ctx)
    if req.action == "configure":
        if req.settings is None:
            raise ValueError("configure needs settings")
        return configure(ctx, req.settings)
    # Not for backups: an archive holds the application's data and stays the server's own.
    if req.action == "deploy":
        with pct.usual_umask():
            return deploy(ctx, req)
    handlers: dict[str, Callable[[Ctx, Request], dict[str, Any]]] = {
        "power": power, "destroy": destroy, "state": state, "secrets": rewrite_secrets,
        "fetch": fetch, "remember": remember, "heal": heal,
        "logs": logs, "exec": exec_,
        "probe_tcp": probe_tcp, "probe_http": probe_http, "backup": backup, "restore": restore,
        "network": network,
    }  # fmt: skip
    with pct.usual_umask() if req.action == "restore" else contextlib.nullcontext():
        return handlers[req.action](ctx, req)


def cli(is_pve: Callable[[], bool] = lambda: Path("/etc/pve").is_dir()) -> int:
    if not is_pve():
        print("this machine is not a Proxmox VE server (no /etc/pve)", file=sys.stderr)
        return 2
    try:
        req = Request.model_validate_json(sys.stdin.read())
    except ValidationError as exc:
        # Field names only: the input holds secrets.
        fields = sorted({".".join(map(str, e["loc"])) for e in exc.errors()})
        print("invalid request: " + ", ".join(fields), file=sys.stderr)
        return 2
    started = time.monotonic()
    try:
        out = handle(req)
    except Refused as exc:
        print(str(exc).strip()[-300:], file=sys.stderr)
        return 3
    except (Failed, ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        print(str(getattr(exc, "stderr", "") or exc).strip()[-300:], file=sys.stderr)
        return 1
    out["seconds"] = round(time.monotonic() - started)
    print(json.dumps(out))
    return 0
