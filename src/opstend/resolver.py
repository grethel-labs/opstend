"""Names of the Directory's zone on a node (run as root: `opstend resolver-apply`).

Input is JSON on stdin: `{"zone": "ipa.home.arpa", "servers": ["10.96.0.10"],
"name": "ipa01.ipa.home.arpa"}`; an empty `zone` removes what this wrote.

- With systemd-resolved, a drop-in gives the Directory as DNS server with the zone as a
  routing domain: names in the zone are asked there, and a Directory that does not
  answer leaves every other name to the servers the host had.
- Without it, the Directory is put first into `/etc/resolv.conf`, inside a marked
  block, with a one-second timeout: the servers the host had stay behind it, so public
  names still resolve when the Directory is down.

Containers do not see that order. Podman's DNS (aardvark-dns, on every network with DNS)
forwards a name it does not know to the host's first server and hands on its answer; the
Directory refuses every name outside its zone, and glibc in the container takes that
refusal as final. So with the block, containers keep the servers the host had before it
(those of `/etc/resolv.conf` outside the block, in order, at most three; loopback
addresses and IPv6 link-local ones are left out, containers cannot use them):

- every existing Podman network with DNS gets them as its upstream (`podman network
  update --dns-add`, live, without restarting a container), internal networks and the
  way to the Directory (`-dir`) too: a container on several networks asks each of their
  addresses of aardvark-dns, an egress proxy its internal network first, and a server
  given to the container itself (`dns_servers`) reaches only the network it was created
  on. A network's servers only tell aardvark-dns, on the host, where to forward; they
  open no way out of the network, and aardvark-dns forwards nothing for a container that
  is only on internal networks;
- `/etc/containers/containers.conf.d/50-opstend-directory-dns.conf` gives them to
  containers created later (`dns_servers`); the networks OpsTend creates later get them
  as `--dns` from the leader, which keeps what this printed (`directory_resolver`).

What was added to which network is kept in `/etc/opstend/directory-dns.json`; taking the
zone out (or a server the host no longer has) drops exactly that. Names of the
Directory's zone are not resolved inside containers: applications that use the Directory
get its address as a hosts entry (`--add-host`). A host with no server besides the
Directory has nothing to give: its containers cannot resolve public names, the output
says so (`containers.servers` empty).

Nothing is written through a symlink (nor into a linked directory); a `/etc/resolv.conf`
that is a link not to systemd-resolved (resolvconf, NetworkManager, netconfig) is left
alone and reported.
Afterwards the Directory's own name (`name`) is looked up and the answer printed. When
that finds nothing, each server is also asked directly (one DNS question over UDP), so
the answer tells a Directory the node cannot reach from a resolver that does not ask it.
With systemd-resolved, its own answer (`resolvectl query`, cache bypassed) and the lines
of `resolvectl status` that say where names go are added (`resolvectl`).
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import stat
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
CONTAINERS_DNS = Path("/etc/containers/containers.conf.d/50-opstend-directory-dns.conf")
# The configuration that drop-in adds to: every user's Podman reads it.
CONTAINERS_CONF = (Path("/etc/containers/containers.conf"),
                   Path("/usr/share/containers/containers.conf"))  # fmt: skip
CONTAINERS_STATE = Path("/etc/opstend/directory-dns.json")  # network -> servers added
CONTAINER_SERVERS = 3  # what Podman writes into a container's resolv.conf at most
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


def _write(path: Path, text: str, like: Path | None = None, *, shared: bool = False) -> str | None:
    """Replace a file atomically, with the permissions of `like` (the file it replaces,
    or the configuration it adds to: every user resolves names), else for root only
    (0600). A symlink in its place, or as its directory or the one above, is refused.
    `shared`: its directory is read by others (systemd-resolved runs as its own user),
    see `_shared_dir`; the directory it widened is returned."""
    _refuse_links(path)
    widened = _shared_dir(path.parent) if shared else None
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        if like is None:
            os.chmod(tmp, 0o600)
        else:
            shutil.copymode(like, tmp)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return widened


def _shared_dir(folder: Path) -> str | None:
    """Make `folder` a directory others may read as far as the one above it allows: one
    that is missing is made with the permissions of the directory above (the agent's
    umask 0077 would close it to systemd-resolved), one that exists gets the read and
    search rights for group and others that the directory above has. Returns `folder`
    when it existed and was widened (an earlier version made it closed)."""
    missing = []
    at = folder
    while not at.exists():
        missing.append(at)
        at = at.parent
    for made in reversed(missing):
        made.mkdir()
        shutil.copymode(made.parent, made)
    if missing:
        return None
    have = stat.S_IMODE(folder.stat().st_mode)
    want = have | (stat.S_IMODE(folder.parent.stat().st_mode) & 0o055)
    if want == have:
        return None
    os.chmod(folder, want)
    return str(folder)


def _linked(path: Path) -> Path | None:
    return next((p for p in (path, path.parent, path.parent.parent) if p.is_symlink()), None)


def _refuse_links(path: Path) -> None:
    if (link := _linked(path)) is not None:
        raise RuntimeError(f"{link} is a symbolic link; it is left alone")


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


def kept_servers(text: str, directory: list[str]) -> list[str]:
    """The servers of resolv.conf outside OpsTend's block, in order, that a container can
    ask: no Directory, no loopback (the container's own), no IPv6 link-local address
    (it needs an interface), nothing that is not an address; at most three."""
    out: list[str] = []
    for line in without_block(text).splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[0] != "nameserver":
            continue
        try:
            ip = ipaddress.ip_address(parts[1])
        except ValueError:
            continue
        server = str(ip)
        if (
            ip.is_loopback
            or (isinstance(ip, ipaddress.IPv6Address) and (ip.is_link_local or ip.scope_id))
            or server in directory
            or server in out
        ):
            continue
        out.append(server)
    return out[:CONTAINER_SERVERS]


def containers_conf(servers: list[str]) -> str:
    return (
        "# Written by OpsTend (opstend resolver-apply): containers ask the servers the host\n"
        "# had before the Directory, which answers only the names of its own zone.\n"
        "[containers]\n"
        f"dns_servers = [{', '.join(json.dumps(s) for s in servers)}]\n"
    )


def _conf_servers() -> list[str]:
    """The servers of an existing containers.conf drop-in (also one a person wrote)."""
    try:
        text = CONTAINERS_DNS.read_text()
    except OSError:
        return []
    found = re.search(r"^\s*dns_servers\s*=\s*\[([^\]]*)\]", text, re.MULTILINE)
    return re.findall(r'"([^"]+)"', found.group(1)) if found else []


def _podman(*args: str) -> subprocess.CompletedProcess[str] | None:
    """`podman args`; None when there is no Podman or it did not end in time."""
    try:
        return subprocess.run(
            ["podman", *args],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _networks() -> list[dict[str, object]] | None:
    """Podman's networks (with `network_dns_servers`), None when they cannot be read.
    No Podman at all: no networks."""
    try:
        res = subprocess.run(
            ["podman", "network", "ls", "--format", "json"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except FileNotFoundError:
        return []
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout or "[]")
    except ValueError:
        return None
    return [n for n in data if isinstance(n, dict)] if isinstance(data, list) else None


def _added_before() -> dict[str, list[str]] | None:
    """network -> servers this added; None when nothing was recorded."""
    try:
        data = json.loads(CONTAINERS_STATE.read_text())
    except (OSError, ValueError):
        return None
    nets = data.get("networks") if isinstance(data, dict) else None
    if not isinstance(nets, dict):
        return None
    return {str(k): [str(s) for s in v] for k, v in nets.items() if isinstance(v, list)}


def sync_networks(
    servers: list[str], before: dict[str, list[str]], adopted: set[str]
) -> dict[str, object]:
    """Give every Podman network with DNS the `servers` it lacks and drop those this added
    (`before`, network -> servers; and `adopted` on any network) that are no longer
    wanted."""
    nets = _networks()
    failed: list[str] = []
    if nets is None:
        return {"changed": 0, "failed": ["podman network ls"], "record": before}
    record: dict[str, list[str]] = {}
    changed = 0
    for net in nets:
        name = str(net.get("name") or "")
        raw = net.get("network_dns_servers")
        have = [str(s) for s in raw] if isinstance(raw, list) else []
        mine = [s for s in have if s in before.get(name, []) or s in adopted]
        if not name or net.get("dns_enabled") is not True:
            continue
        drop = [s for s in mine if s not in servers]
        add = [s for s in servers if s not in have]
        if drop or add:
            args = [x for s in drop for x in ("--dns-drop", s)]
            args += [x for s in add for x in ("--dns-add", s)]
            res = _podman("network", "update", name, *args)
            if res is None or res.returncode != 0:
                failed.append(name)
                add, drop = [], []
            else:
                changed += 1
        kept = [s for s in mine if s not in drop] + add
        if kept:
            record[name] = kept
    return {"changed": changed, "failed": failed, "record": record}


def containers(servers: list[str], repaired: list[str] | None = None) -> dict[str, object]:
    """Containers ask `servers` (none: what this gave them is taken back). Without a
    record, the servers of a drop-in that was there already (a person put the same fix in
    place) count as added by this where a network has them. A directory of the drop-in
    that had to be opened is added to `repaired`."""
    before = _added_before()
    adopted = set(_conf_servers()) if before is None else set()
    if servers:
        text = containers_conf(servers)
        if not CONTAINERS_DNS.is_file() or CONTAINERS_DNS.read_text() != text:
            widened = _write(
                CONTAINERS_DNS, text, like=_like(CONTAINERS_DNS, *CONTAINERS_CONF), shared=True
            )
            if widened and repaired is not None:
                repaired.append(widened)
    synced = sync_networks(servers, before or {}, adopted)
    if not servers and _linked(CONTAINERS_DNS) is None:
        CONTAINERS_DNS.unlink(missing_ok=True)
    record = synced["record"]
    if record:
        _write(CONTAINERS_STATE, json.dumps({"networks": record}, sort_keys=True))
    elif _linked(CONTAINERS_STATE) is None:
        CONTAINERS_STATE.unlink(missing_ok=True)
    out: dict[str, object] = {"servers": servers, "networks": synced["changed"]}
    if synced["failed"]:
        out["failed"] = synced["failed"]
    return out


def apply(req: Request) -> dict[str, object]:
    backend = "resolved" if _resolved() else "resolv.conf"
    kept: dict[str, object] | None = None
    repaired: list[str] = []
    if backend == "resolved":
        if req.zone:
            widened = _write(DROPIN, dropin(req), like=_like(DROPIN), shared=True)
            repaired += [widened] if widened else []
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
        servers = kept_servers(current, req.servers) if req.zone else []
        if servers:  # refused before anything changes
            _refuse_links(CONTAINERS_DNS)
            _refuse_links(CONTAINERS_STATE)
        wanted = with_block(current, req) if req.zone else without_block(current)
        if wanted != current:
            _write(RESOLV, wanted, like=_like(RESOLV))
        kept = containers(servers, repaired)
    out: dict[str, object] = {"backend": backend, "zone": req.zone, "resolved": []}
    if repaired:
        out["repaired"] = repaired
    if kept is not None:
        out["containers"] = kept
    if req.zone and req.name:
        found = lookup(req.name)
        out["resolved"] = found
        if not found:
            out["probes"] = [probe(s, req.name) for s in req.servers]
            if backend == "resolved":
                out["resolvectl"] = resolved_view(req.name)
    return out


# What `resolvectl status` lines tell about why a name was not asked where expected.
VIEW_KEYS = ("Protocols", "resolv.conf mode", "Current DNS Server", "DNS Servers",
             "DNS Domain", "Default Route")  # fmt: skip
VIEW_LINES = 40


def _resolvectl(*args: str) -> tuple[int, str]:
    try:
        res = subprocess.run(
            ["resolvectl", *args],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
    return res.returncode, (res.stdout or "") + (res.stderr or "")


def status_lines(text: str) -> list[str]:
    """The lines of `resolvectl status` that say where names go, each with its section
    (Global, Link 2 (eth0) …); search domains and the rest are left out."""
    out: list[str] = []
    section = ""
    for line in text.splitlines():
        if line and not line[0].isspace():
            section = line.strip()
            continue
        key, sep, value = line.strip().partition(":")
        if sep and key in VIEW_KEYS:
            out.append(f"{section}: {key}: {value.strip()}"[:200])
    return out[:VIEW_LINES]


def resolved_view(name: str) -> dict[str, object]:
    """What systemd-resolved says itself: its answer for `name` (bypassing its cache) and
    where it sends names (global settings and every link's servers and domains)."""
    _code, said = _resolvectl("query", "--cache=no", "--legend=no", "-4", name)
    _code, status = _resolvectl("status", "--no-pager")
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    return {"query": (lines[-1] if lines else "")[:300], "status": status_lines(status)}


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
