"""Names resolve for the containers of OpsTend on a Proxmox host with its firewall on.

The resolver of a Podman network is on the host, at the network's gateway: a query to it
is input to the host, which a node firewall drops unless a rule accepts it. The rules
written when the firewall was turned on know only the networks of that moment. So the
host keeps one rule of its own at its node, naming exactly the networks OpsTend made
(split where Proxmox would not take so long a list). It is written whether the firewall
is on or not, so that turning it on later cuts nothing.

Only rules this module wrote are touched, one at a time and each with the digest of what
was read. A rule with its comment that somebody changed means hands off: nothing is
written until that rule is as it was, or gone.

Run as root by `opstend isolate`, which follows every network that comes or goes.
"""

from __future__ import annotations

import fcntl
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable, Iterable
from contextlib import suppress
from pathlib import Path
from typing import Any

COMMENT = "OpsTend: container DNS"
FAILED = "failed: "  # how `opstend container-dns` prints what stood in the way
LABEL = "opstend.workload"  # as on every network OpsTend makes (`isolation.LABEL`)
MAX_SOURCE = 512  # what Proxmox takes for a rule's source
STATE = Path("/var/lib/opstend-guests/container-dns.json")
PVE = Path("/etc/pve/local")
ROUNDS = 100

Run = Callable[[list[str]], str]


class Changed(RuntimeError):
    """A rule of ours was changed by hand: nothing is written."""


def _pvesh(argv: list[str]) -> str:
    done = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    if done.returncode:
        raise OSError((done.stderr or done.stdout).strip()[-300:] or "pvesh failed")
    return done.stdout


def wanted(subnets: Iterable[str]) -> list[str]:
    """The sources of the rules: IPv4 and IPv6 apart, neighbours merged, none too long."""
    out: list[str] = []
    nets = [ipaddress.ip_network(s) for s in subnets]
    for merged in (
        ipaddress.collapse_addresses(n for n in nets if isinstance(n, ipaddress.IPv4Network)),
        ipaddress.collapse_addresses(n for n in nets if isinstance(n, ipaddress.IPv6Network)),
    ):
        line = ""
        for net in map(str, merged):
            if line and len(line) + 1 + len(net) > MAX_SOURCE:
                out.append(line)
                line = ""
            line = f"{line},{net}" if line else net
        if line:
            out.append(line)
    return out


def _as_written(rule: dict[str, Any]) -> bool:
    return (
        rule.get("type") == "in"
        and rule.get("action") == "ACCEPT"
        and rule.get("macro") == "DNS"
        and str(rule.get("enable")) == "1"
        and not any(rule.get(k) for k in ("dest", "iface", "sport", "dport", "proto"))
    )


def sync(subnets: list[str], node: str, run: Run = _pvesh, state: Path = STATE) -> list[str]:
    """Bring the node's rules to `subnets`; what was changed, or why nothing may be."""
    path = f"/nodes/{node}/firewall/rules"
    try:
        written: list[str] | None = json.loads(state.read_text())["sources"]
    except (OSError, ValueError, KeyError):
        written = None  # nothing known: a rule as this module writes it is its own
    target = wanted(subnets)
    said: list[str] = []
    for _ in range(ROUNDS):
        rules = json.loads(run(["pvesh", "get", path, "--output-format", "json"]) or "[]")
        mine = [r for r in rules if r.get("comment") == COMMENT]
        if any(
            not _as_written(r) or (written is not None and r.get("source") not in written)
            for r in mine
        ):
            raise Changed(
                f'the rule "{COMMENT}" of the Proxmox node was changed by hand: OpsTend '
                "leaves it as it is"
            )
        kept: set[str] = set()
        stale: list[dict[str, Any]] = []
        for rule in mine:
            source = str(rule.get("source"))
            if source in target and source not in kept:
                kept.add(source)
            else:
                stale.append(rule)
        missing = [s for s in target if s not in kept]
        if not missing and not stale:
            break
        # One change, then read again: positions and the digest move with each.
        if missing:
            new = missing[0]
            if stale:
                rule = stale[0]
                argv = ["pvesh", "set", f"{path}/{rule['pos']}", "--source", new,
                        "--digest", str(rule.get("digest", ""))]  # fmt: skip
                text = f"Names resolve for {new} (before: {rule.get('source')})"
            else:
                argv = ["pvesh", "create", path, "--type", "in", "--action", "ACCEPT",
                        "--macro", "DNS", "--source", new, "--comment", COMMENT,
                        "--enable", "1"]  # fmt: skip
                text = f"Names resolve for {new}"
        else:
            rule = stale[0]
            new = ""
            argv = ["pvesh", "delete", f"{path}/{rule['pos']}", "--digest",
                    str(rule.get("digest", ""))]  # fmt: skip
            text = f"No longer let in: {rule.get('source')}"
        # Before the write: a write whose end was not seen is still known as ours.
        written = [*(written if written is not None else [str(r.get("source")) for r in mine])]
        if new:
            written.append(new)
        _keep(state, written)
        run(argv)
        said.append(text)
    written = [s for s in target]
    _keep(state, written)
    return said


def _keep(state: Path, sources: list[str]) -> None:
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"sources": sorted(set(sources))}))


def networks() -> list[str]:
    """The subnets of the networks OpsTend made (by their label)."""
    out = subprocess.run(
        ["podman", "network", "ls", "--format", "json", "--filter", f"label={LABEL}"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout
    return [s["subnet"] for n in json.loads(out or "[]") for s in n.get("subnets") or []]


PENDING = STATE.with_name("container-dns.changes")
LOCK = Path("/run/opstend-container-dns.lock")


def keep_up() -> str:
    """On a Proxmox host: the rule follows the networks. Never fails; what stood in the
    way is returned (a host that cannot be asked now, Proxmox still starting, is brought
    up to date at the next call)."""
    if not PVE.exists() or shutil.which("pvesh") is None:
        return ""
    try:
        fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            said = sync(networks(), socket.gethostname().split(".")[0])
            if said:
                with PENDING.open("a") as log:
                    log.writelines(f"{line}\n" for line in said)
        finally:
            os.close(fd)
    except Exception as exc:
        problem = " ".join(str(exc).split())[:300]
        print(f"the Proxmox rule for names could not be written: {problem}", file=sys.stderr)
        return problem
    return ""


def report() -> list[str]:
    """The changes not yet written down, once (for the audit log)."""
    with suppress(FileNotFoundError):
        lines = PENDING.read_text().splitlines()
        PENDING.unlink()
        return lines
    return []
