"""Names of the Directory's zone on a node (run as root: `opstend resolver-apply`).

Input is JSON on stdin: `{"zone": "ipa.home.arpa", "servers": ["10.96.0.10"],
"name": "ipa01.ipa.home.arpa"}`; an empty `zone` removes what this wrote.

- With systemd-resolved, a drop-in gives the Directory as DNS server with the zone as a
  routing domain: names in the zone are asked there, and a Directory that does not
  answer leaves every other name to the servers the host had.
- Without it, the Directory is put first into `/etc/resolv.conf`, inside a marked
  block, with a one-second timeout: the servers the host had stay behind it, so public
  names still resolve when the Directory is down.

Nothing is written through a symlink; a `/etc/resolv.conf` that is a link not to
systemd-resolved (resolvconf, NetworkManager, netconfig) is left alone and reported.
Afterwards the Directory's own name (`name`) is looked up and the answer printed. When
that finds nothing, each server is also asked directly (one DNS question over UDP), so
the answer tells a Directory the node cannot reach from a resolver that does not ask it.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

DROPIN = Path("/etc/systemd/resolved.conf.d/opstend-directory.conf")
# Whose permissions a new file takes, first found: every user resolves names.
LIKE = (Path("/etc/systemd/resolved.conf"), Path("/usr/lib/systemd/resolved.conf"),
        Path("/etc/hosts"))  # fmt: skip
RESOLV = Path("/etc/resolv.conf")
BEGIN = "# OpsTend Directory: begin"
END = "# OpsTend Directory: end"
NAME = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}$")


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    zone: str = Field(default="", max_length=253)
    servers: list[str] = Field(default_factory=list, max_length=3)
    name: str = Field(default="", max_length=253)

    @field_validator("zone", "name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.lower().rstrip(".")
        if v and not NAME.fullmatch(v):
            raise ValueError(f"{v!r} is not a DNS name")
        return v

    @field_validator("servers")
    @classmethod
    def _servers(cls, v: list[str]) -> list[str]:
        out = []
        for s in v:
            ip = ipaddress.IPv4Address(s)
            if not ip.is_private or ip.is_loopback:
                raise ValueError(f"{s} is not a private address")
            out.append(str(ip))
        return out


def _like(*paths: Path) -> Path:
    return next((p for p in (*paths, *LIKE) if p.is_file()), LIKE[-1])


def _write(path: Path, text: str, like: Path) -> None:
    """Replace a file atomically, with the permissions of `like` (the file it replaces,
    or the configuration it adds to: every user resolves names). A symlink in its place
    is refused."""
    if path.is_symlink():
        raise RuntimeError(f"{path} is a symbolic link; it is left alone")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        shutil.copymode(like, tmp)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _resolved() -> bool:
    """Whether names on this host go through systemd-resolved."""
    if not RESOLV.is_symlink():
        return False
    target = os.readlink(RESOLV)
    return "systemd/resolve" in target and Path("/run/systemd/resolve").is_dir()


def dropin(req: Request) -> str:
    return (
        "# Written by OpsTend: names of the Directory's zone are asked there.\n"
        "[Resolve]\n"
        f"DNS={' '.join(req.servers)}\n"
        f"Domains=~{req.zone}\n"
    )


def without_block(text: str) -> str:
    out, inside = [], False
    for line in text.splitlines():
        if line.strip() == BEGIN:
            inside = True
        elif line.strip() == END:
            inside = False
        elif not inside:
            out.append(line)
    return "\n".join(out) + ("\n" if out else "")


def with_block(text: str, req: Request) -> str:
    rest = without_block(text)
    block = [BEGIN, *(f"nameserver {s}" for s in req.servers), "options timeout:1 attempts:2", END]
    return "\n".join(block) + "\n" + rest


def apply(req: Request) -> dict[str, object]:
    backend = "resolved" if _resolved() else "resolv.conf"
    if backend == "resolved":
        if req.zone:
            _write(DROPIN, dropin(req), like=_like(DROPIN))
        else:
            DROPIN.unlink(missing_ok=True)
        subprocess.run(["systemctl", "restart", "systemd-resolved"], check=True)  # noqa: S607
    else:
        if RESOLV.is_symlink():
            raise RuntimeError(
                f"{RESOLV} is managed by another program ({os.readlink(RESOLV)}); "
                "set the Directory as DNS server there"
            )
        current = RESOLV.read_text() if RESOLV.exists() else ""
        wanted = with_block(current, req) if req.zone else without_block(current)
        if wanted != current:
            _write(RESOLV, wanted, like=_like(RESOLV))
    out: dict[str, object] = {"backend": backend, "zone": req.zone, "resolved": []}
    if req.zone and req.name:
        found = lookup(req.name)
        out["resolved"] = found
        if not found:
            out["probes"] = [probe(s, req.name) for s in req.servers]
    return out


def lookup(name: str, tries: int = 2) -> list[str]:
    """The addresses the host's own resolver gives for `name`; asked twice, since a
    resolver that was just restarted may miss the first question."""
    for attempt in range(tries):
        try:
            return sorted({str(a[4][0]) for a in socket.getaddrinfo(name, None, socket.AF_INET)})
        except OSError:
            if attempt + 1 < tries:
                time.sleep(1)
    return []


def question(name: str, ident: int) -> bytes:
    """A DNS query for the A records of `name`, recursion desired."""
    labels = b"".join(bytes([len(p)]) + p.encode() for p in name.split("."))
    return struct.pack("!HHHHHH", ident, 0x0100, 1, 0, 0, 0) + labels + b"\0" + b"\0\1\0\1"


def _skip_name(data: bytes, at: int) -> int:
    while True:
        n = data[at]
        if n & 0xC0 == 0xC0:
            return at + 2
        if n == 0:
            return at + 1
        at += n + 1


def answer(data: bytes, ident: int) -> dict[str, object]:
    """What a DNS reply says: `answer` is addresses, nxdomain, refused or servfail."""
    got, flags, qd, an = struct.unpack("!HHHH", data[:8])
    if got != ident or not flags & 0x8000:
        raise ValueError("not the reply to the question")
    code = flags & 0xF
    if code:
        return {"answer": {2: "servfail", 3: "nxdomain", 5: "refused"}.get(code, f"rcode {code}")}
    at = 12
    for _ in range(qd):
        at = _skip_name(data, at) + 4
    found = []
    for _ in range(an):
        at = _skip_name(data, at)
        kind, _cls, _ttl, size = struct.unpack("!HHIH", data[at : at + 10])
        at += 10
        if kind == 1 and size == 4:
            found.append(socket.inet_ntoa(data[at : at + 4]))
        at += size
    return {"answer": "addresses", "addresses": sorted(set(found))}


def _exchange(server: str, packet: bytes, timeout: float) -> bytes:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.connect((server, 53))
        s.send(packet)
        return s.recv(4096)


def probe(server: str, name: str, timeout: float = 2.0) -> dict[str, object]:
    """Ask `server` for `name` directly. `answer` is addresses, nxdomain, refused or
    servfail when it replied, silent when nothing came back, unreachable when the host
    could not send to it (no route)."""
    ident = secrets.randbelow(0x10000)
    try:
        data = _exchange(server, question(name, ident), timeout)
    except TimeoutError:
        return {"server": server, "answer": "silent"}
    except OSError as exc:
        return {"server": server, "answer": "unreachable", "error": exc.strerror or str(exc)}
    try:
        return {"server": server, **answer(data, ident)}
    except (ValueError, IndexError, struct.error):
        return {"server": server, "answer": "garbled"}


def cli() -> int:
    try:
        print(json.dumps(apply(Request.model_validate_json(sys.stdin.read(4096)))))
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        print(str(exc)[:500], file=sys.stderr)
        return 1
    return 0
