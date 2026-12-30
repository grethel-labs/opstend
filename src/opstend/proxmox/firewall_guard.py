"""`opstend proxmox-firewall` (root, on a Proxmox VE server): the way back for the first
enabling of the firewall, kept on the host itself.

OpsTend turns the firewall on and then checks that it still reaches the Proxmox API and
its nodes. If the firewall cut OpsTend off, OpsTend cannot take it back - and it must
not be the one to do it. So before enabling, OpsTend's agent on the host runs this
command to arm a timer on the host. It works like "commit confirmed" on a router:

* `arm`: writes what to restore and starts a systemd timer. When the timer fires, the
  host puts the options back by itself (`pvesh set …/options`, with root's own access to
  the cluster file system; no API token and no network). If that does not work on a
  datacenter or node (no quorum, say), it stops `pve-firewall`, which removes every rule:
  an open host is better than a host nobody can reach.
* `confirm`: OpsTend did reach everything. The timer is stopped and the state removed.
* `restore`: OpsTend saw it did not, and takes the firewall back at once.
* `status`: `armed`, `confirmed`, `rolled_back` or `unknown`.
* `drops`: what the firewall dropped or rejected since a moment, read from its log
  (`/var/log/pve-firewall.log`, root's to read): where from, to which port. OpsTend turns
  logging on for the watch after an enabling and takes back what cut off somebody.

The request is JSON on standard input, nothing else is read; what it may name is fixed
here: an id, a level (the datacenter, a node, a guest), and for each option the earlier
value (or none). It can restore only options of the firewall that `firewall_write` may
set, and only to values it would accept. The rollback itself is started by the timer, not
by the agent (the agent does not accept `--rollback`).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from opstend.i18n import said
from opstend.proxmox.firewall import Place
from opstend.proxmox.firewall_write import OPTIONS, ChangeError, clean_options

log = logging.getLogger(__name__)

STATE = Path("/var/lib/opstend-firewall-guard")
# Where versions before this one kept it: a way back armed just before the update still counts.
FORMER_STATE = Path("/var/lib/opstend/firewall-guard")
LOG = Path("/var/log/pve-firewall.log")
MAX_DROPS = 20000  # far more than a look apart adds: none may fall out
LOG_TAIL = 4 * 1024 * 1024  # bytes of the log that are read, from its end
# `0 6 PVEFW-HOST-IN 21/Dec/2026:05:42:10 +0100 policy DROP: IN=vmbr0 ... SRC=... DPT=22`
_LINE = re.compile(
    r"^\d+ \d+ \S+ (?P<at>\d{2}/[A-Z][a-z]{2}/\d{4}:\d{2}:\d{2}:\d{2} [+-]\d{4}) "
    r"(?:policy )?(?:DROP|REJECT): (?P<packet>.*)$"
)
_FIELD = re.compile(r"\b(IN|SRC|DST|PROTO|DPT)=(\S*)")
_VALUE = {
    "IN": re.compile(r"[A-Za-z0-9_.@-]{1,32}"),
    "SRC": re.compile(r"[0-9A-Fa-f.:]{2,45}"),
    "DST": re.compile(r"[0-9A-Fa-f.:]{2,45}"),
    "PROTO": re.compile(r"[A-Za-z0-9]{1,12}"),
    "DPT": re.compile(r"\d{1,5}"),
}
OWN = "/opt/opstend/current/bin/opstend"
UNIT = "opstend-firewall-guard-{id}"
MAX_REQUEST = 16384
MIN_SECONDS, MAX_SECONDS = 20, 3600

Run = Callable[[list[str]], str]


class Where(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["cluster", "node", "guest"]
    node: str = Field(default="", pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$|^$")
    vmid: int = Field(default=0, ge=0, le=999999999)
    guest_type: Literal["", "qemu", "lxc"] = ""

    @model_validator(mode="after")
    def _complete(self) -> Where:
        if self.kind == "node" and not self.node:
            raise ValueError("a node needs its name")
        if self.kind == "guest" and not (self.node and self.vmid and self.guest_type):
            raise ValueError("a guest needs its node, number and type")
        return self

    def place(self) -> Place:
        return Place(self.kind, self.node, self.vmid, self.guest_type)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: Literal["arm", "confirm", "restore", "status", "drops"]
    id: str = Field(pattern=r"^[0-9a-f]{12}$")
    since: float = Field(default=0.0, ge=0)  # `drops`: from this moment (seconds since 1970)
    seconds: int = Field(default=300, ge=MIN_SECONDS, le=MAX_SECONDS)
    where: Where | None = None
    # Option -> the value it had; null: it was not set (take it away again).
    restore: dict[str, str | None] = Field(default_factory=dict, max_length=20)

    @model_validator(mode="after")
    def _arm(self) -> Request:
        if self.op == "arm":
            if self.where is None or not self.restore:
                raise ValueError("arm needs a level and what to restore")
            try:
                clean_options(self.where.kind, dict(self.restore))
            except ChangeError as exc:
                raise ValueError("an option that cannot be restored") from exc
        return self


def parse_drops(text: str, since: float) -> list[dict[str, Any]]:
    """The dropped and rejected packets in the firewall log, from `since` on, oldest
    first. A line that is not well formed is left out, never guessed at."""
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        found = _LINE.match(line.strip())
        if found is None:
            continue
        try:
            at = datetime.strptime(found["at"], "%d/%b/%Y:%H:%M:%S %z").timestamp()
        except ValueError:
            continue
        fields = dict(_FIELD.findall(found["packet"]))
        if at < since or not all(k in fields for k in ("SRC", "DST", "PROTO")):
            continue
        if not all(_VALUE[k].fullmatch(v) for k, v in fields.items()):
            continue
        out.append(
            {
                "at": at,
                "src": fields["SRC"],
                "dst": fields["DST"],
                "proto": fields["PROTO"].lower(),
                "dport": int(fields.get("DPT", "0")),
                "iface": fields.get("IN", ""),
            }
        )
    return out[-MAX_DROPS:]


def _run(argv: list[str]) -> str:
    return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=60).stdout


def own_command() -> str:
    """The command the timer starts: the installed one; a copy run from elsewhere (a
    test, a checkout) names itself."""
    found = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else OWN
    return found if os.path.basename(found) == "opstend" and os.path.isfile(found) else OWN


class Guard:
    def __init__(
        self,
        run: Run = _run,
        state: Path = STATE,
        command: Callable[[], str] = own_command,
        now: Callable[[], float] = time.time,
        former: Path = FORMER_STATE,
    ) -> None:
        self.run = run
        self.state = state
        self.former = former
        self.command = command
        self.now = now
        self.log = LOG

    def _file(self, id_: str, name: str = "armed") -> Path:
        return self.state / f"{id_}.{name}"

    def _bring(self, id_: str) -> None:
        """What a version before this one armed is kept where this one looks for it. The
        folder it lies in is the service's: only a file of root's own counts, and nothing
        in it keeps the way back from working. Only one of the timer, `confirm` and
        `restore` brings it over."""
        names = ("armed", "confirmed", "rolled", "restored")
        if any(self._file(id_, name).exists() for name in names):
            return
        for name in names:
            old = self.former / f"{id_}.{name}"
            try:
                with os.fdopen(os.open(old, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as handle:
                    seen = os.fstat(handle.fileno())
                    if not (
                        stat.S_ISREG(seen.st_mode)
                        and seen.st_uid == os.geteuid()
                        and seen.st_nlink == 1
                    ):
                        raise ValueError("not a file of root's own")
                    found = json.loads(handle.read(MAX_REQUEST))
                    if not isinstance(found, dict):
                        raise ValueError("not a state")
                mine = self.former / f"{id_}.{name}.{os.getpid()}"
                old.rename(mine)
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:
                log.warning("the state %s.%s of an earlier version is left out: %s", id_, name,
                            type(exc).__name__ if isinstance(exc, OSError) else exc)  # fmt: skip
                continue
            self._write(self._file(id_, name), found)
            mine.unlink(missing_ok=True)
            return

    def _write(self, path: Path, data: dict[str, Any]) -> None:
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.state, 0o700)
        temp = path.with_suffix(".tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle)
        temp.replace(path)

    def _take(self, id_: str, to: str) -> dict[str, Any] | None:
        """Claim the armed state: only one of the timer, `confirm` and `restore` gets it."""
        try:
            self._file(id_).rename(self._file(id_, to))
        except FileNotFoundError:
            return None
        loaded = json.loads(self._file(id_, to).read_text())
        return loaded if isinstance(loaded, dict) else None

    # -- the operations ------------------------------------------------------------

    def handle(self, req: Request) -> dict[str, Any]:
        if req.op in ("confirm", "restore", "status"):
            self._bring(req.id)
        if req.op == "arm":
            return self.arm(req)
        if req.op == "confirm":
            return {"state": self.confirm(req.id)}
        if req.op == "restore":
            return {"state": self.rollback(req.id, "restored")}
        if req.op == "drops":
            return {"drops": self.drops(req.since)}
        return {"state": self.status(req.id)}

    def drops(self, since: float) -> list[dict[str, Any]]:
        """What the firewall dropped since `since`; nothing when it keeps no log."""
        text = ""
        # The rotated log first: a rotation during a watch must not take lines away.
        for path in (self.log.with_name(self.log.name + ".1"), self.log):
            try:
                with path.open("rb") as handle:
                    handle.seek(0, os.SEEK_END)
                    handle.seek(max(0, handle.tell() - LOG_TAIL))
                    text += handle.read().decode("utf-8", "replace") + "\n"
            except FileNotFoundError:
                continue
        return parse_drops(text, since)

    def arm(self, req: Request) -> dict[str, Any]:
        if req.where is None:
            raise ValueError("arm needs a level")
        unit = UNIT.format(id=req.id)
        self._write(
            self._file(req.id),
            {
                "id": req.id,
                "where": req.where.model_dump(),
                "restore": req.restore,
                "until": self.now() + req.seconds,
            },
        )
        try:
            self.run(
                [
                    "systemd-run",
                    f"--unit={unit}",
                    f"--on-active={req.seconds}s",
                    "--timer-property=AccuracySec=1s",
                    "--collect",
                    "--quiet",
                    self.command(),
                    "proxmox-firewall",
                    "--rollback",
                    req.id,
                ]
            )
        except (subprocess.CalledProcessError, OSError):
            self._file(req.id).unlink(missing_ok=True)
            raise
        return {"state": "armed", "seconds": req.seconds}

    def confirm(self, id_: str) -> str:
        if self._take(id_, "confirmed") is None:
            return self.status(id_)
        self._stop(id_)
        return "confirmed"

    def _stop(self, id_: str) -> None:
        # If it cannot be stopped, the timer fires, finds nothing armed and does nothing.
        with contextlib.suppress(subprocess.CalledProcessError, OSError):
            self.run(["systemctl", "stop", f"{UNIT.format(id=id_)}.timer"])

    def status(self, id_: str) -> str:
        for name, state in (
            ("armed", "armed"),
            ("confirmed", "confirmed"),
            ("rolled", "rolled_back"),
            ("restored", "restored"),
        ):
            if self._file(id_, name).exists():
                return state
        return "unknown"

    def rollback(self, id_: str, to: str = "rolled") -> str:
        """Put the options back (the timer, or `restore`). Does nothing when `confirm`
        or another rollback got there first."""
        found = self._take(id_, to)
        if found is None:
            return self.status(id_)
        self._stop(id_)
        where = Where.model_validate(found["where"])
        restore = {str(k): v for k, v in dict(found["restore"]).items()}
        try:
            self._set(where, restore)
        except (subprocess.CalledProcessError, OSError):
            if where.kind == "guest":
                raise
            # Not even root's own access to the cluster file system works: an open host
            # is better than one nobody can reach.
            self.run(["systemctl", "stop", "pve-firewall"])
            return "stopped"
        return "rolled_back" if to == "rolled" else "restored"

    def _set(self, where: Where, restore: dict[str, str | None]) -> None:
        values = {k: v for k, v in restore.items() if v is not None}
        gone = sorted(k for k, v in restore.items() if v is None)
        # Revalidated here, not trusted from the state file.
        clean_options(where.kind, dict(restore))
        for key in restore:
            if key not in OPTIONS[where.kind] or not re.fullmatch(r"[a-z_]+", key):
                raise ValueError(key)
        argv = ["pvesh", "set", f"{where.place().base}/options"]
        for key, value in sorted(values.items()):
            argv += [f"--{key}", str(value)]
        if gone:
            argv += ["--delete", ",".join(gone)]
        self.run(argv)


def cli(
    rollback: str | None = None,
    is_pve: Callable[[], bool] = lambda: Path("/etc/pve").is_dir(),
    guard: Guard | None = None,
    read: Callable[[int], str] | None = None,
) -> int:
    if not is_pve():
        print("this machine is not a Proxmox VE server (no /etc/pve)", file=sys.stderr)
        return 2
    guard = guard or Guard()
    try:
        if rollback is not None:
            if not re.fullmatch(r"[0-9a-f]{12}", rollback):
                print("not an id", file=sys.stderr)
                return 2
            guard._bring(rollback)
            print(json.dumps({"state": guard.rollback(rollback)}))
            return 0
        text = (read or sys.stdin.read)(MAX_REQUEST)
        answer = guard.handle(Request.model_validate_json(text))
    except ValidationError:
        print("the request is not one this command accepts", file=sys.stderr)
        return 2
    except (subprocess.CalledProcessError, OSError, ValueError) as exc:
        reason = getattr(exc, "stderr", "") or said(exc)
        print(str(reason).strip()[-300:], file=sys.stderr)
        return 1
    print(json.dumps(answer))
    return 0
