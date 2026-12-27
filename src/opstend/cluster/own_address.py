"""The address line of a node's own configuration file, after its address was followed
(#923): `opstend config-address` as root, asked by the node through its agent. Only that
line changes. What a person wrote there since stays and is said."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from opstend.cluster import addresses
from opstend.logtext import one_line
from opstend.workloads import bootgate

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.guests")

FEATURE = "follow-address"  # in a node's feature list: it takes a followed address over
CONF = Path("/etc/opstend/opstend.yaml")
OPSTEND = "/opt/opstend/current/bin/opstend"
WRITTEN = "written-address"  # in the data directory: what the node had written last
_CHILD = re.compile(r"(?P<indent>[ \t]+)(?P<key>[^\s:#]+):(?:[ \t]+(?P<value>[^\s#]+))?")


def _address(text: str) -> tuple[int, int] | None:
    """Where the value of `address:` of the top-level `node:` block stands. Line by line:
    one pattern over the whole file could be made to take very long."""
    inside, indent, offset = False, "", 0
    for line in text.splitlines(keepends=True):
        if line.rstrip() == "node:":
            inside, indent = True, ""
        elif inside and line.strip() and not line.startswith((" ", "\t", "#")):
            inside = False
        elif inside and (found := _CHILD.match(line)):
            indent = indent or found["indent"]  # the block's own keys, not nested ones
            if found["indent"] == indent and found["key"] == "address" and found["value"]:
                return offset + found.start("value"), offset + found.end("value")
        offset += len(line)
    return None


def _ipv4(text: str) -> bool:
    try:
        ipaddress.IPv4Address(text)
    except ValueError:
        return False
    return True


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: str  # confirmed
    expected: str = ""  # what the file says if nobody touched it

    @field_validator("address")
    @classmethod
    def _usable(cls, value: str) -> str:
        ip = ipaddress.IPv4Address(value)
        if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise ValueError("no node is reached there")
        return str(ip)


def handle(req: Request, path: Path = CONF) -> dict[str, str]:
    if path.is_symlink():
        raise RuntimeError("the node's configuration is a link; it is not written through")
    text = path.read_text(encoding="utf-8")
    found = _address(text)
    if found is None:
        raise RuntimeError("no address line in the node's configuration")
    start, end = found
    value = text[start:end].strip("\"'")
    if value == req.address:
        return {"state": "same", "file": value}
    if not _ipv4(value):
        return {"state": "name", "file": value}
    if value != req.expected:
        return {"state": "by_hand", "file": value}
    part = path.with_name(path.name + ".part")
    old = path.stat()
    part.unlink(missing_ok=True)
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(text[:start] + req.address + text[end:])
    os.chmod(part, old.st_mode & 0o7777)
    os.chown(part, old.st_uid, old.st_gid)
    part.replace(path)
    return {"state": "written", "file": req.address}


def cli() -> int:
    if os.geteuid() != 0:
        print("must run as root", file=sys.stderr)
        return 1
    try:
        req = Request.model_validate_json(sys.stdin.read())
        print(json.dumps(handle(req)))
    except (ValidationError, OSError, RuntimeError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


def _expected(rt: Runtime, written: Path) -> str:
    try:
        return written.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        moves = json.loads(rt.store.meta(addresses.HISTORY) or "{}")
        found = moves.get(rt.config.node.id) or []
        return str(found[-1][1]) if found else ""


async def keep(rt: Runtime) -> None:
    """On every node: what it has to say about itself in `own_address_note`."""
    await _follow(rt)
    if bootgate.RULES_FAILED.exists():
        rt.own_address_note = {**rt.own_address_note, "boot_rules": "failed"}


def report(rt: Runtime) -> None:
    """What this process reports of its own machine, until it starts again with the file:
    the confirmed address. Asked before every report, so that the old one never comes back."""
    confirmed = addresses.of(rt.store, rt.config.node.id, "")
    if not confirmed:
        return
    for host_id in rt.integrations.local:
        linux = rt.integrations.linux[host_id]
        if linux.address == rt.config.node.address:
            linux.address = confirmed


async def _follow(rt: Runtime) -> None:
    """On every node: its file follows the confirmed address. A node nobody followed has
    none and keeps its file to itself."""
    node_id = rt.config.node.id
    confirmed = addresses.of(rt.store, node_id, "")
    written = Path(rt.config.data_dir) / WRITTEN
    if not confirmed:  # never followed, or forgotten: what was once written says nothing
        written.unlink(missing_ok=True)
        rt.own_address_note = {}
        return
    report(rt)
    body = {"address": confirmed, "expected": _expected(rt, written)}
    try:
        done = await rt.runner_for(node_id).run(
            [OPSTEND, "config-address"], input_data=json.dumps(body).encode(), timeout=30
        )
        found = json.loads(done.stdout)
    except Exception as exc:  # read-only, or an agent of an earlier version
        log.warning("the configuration keeps the old address: %s", one_line(exc))
        rt.own_address_note = {"failed": "yes"}
        return
    if found.get("state") in ("written", "same"):
        written.write_text(confirmed, encoding="utf-8")
    rt.own_address_note = {"by_hand": found["file"]} if found.get("state") == "by_hand" else {}
