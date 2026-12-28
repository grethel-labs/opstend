"""The sealed sandbox for trial containers on Proxmox VE (part of `opstend lxc-guest`, root).

A trial container has no network card from Proxmox. LXC gives it an empty network of its
own, and a hook plugs one cable from there into a network namespace made for this trial.
That namespace holds a bridge and nothing else: no interface of the server, no route, no
forwarding. So the containers of one trial reach each other and nothing else, whatever
the firewall of the data centre or the server says. Before a trial container starts, and
again once it runs, this is looked at; where it cannot be shown, the container does not
run.

No value of an adapter goes into the hook: only the container's number, the name of the
namespace and an address chosen here.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

NETWORK = "10.255.77"  # inside the trial's own namespace only: it meets no other network
PREFIX = 24
BRIDGE = "br0"
# What an error says when the seal is not there; the controller looks for it.
NOT_SHOWN = "the seal of the trial cannot be shown"

# Run inside the trial's namespace: one TCP connection, or one HTTP request.
_PROBE = """
import http.client, json, socket, sys
kind, address, port, path, timeout = sys.argv[1:6]
try:
    if kind == "tcp":
        socket.create_connection((address, int(port)), float(timeout)).close()
        out = {"open": True}
    else:
        at = http.client.HTTPConnection(address, int(port), timeout=float(timeout))
        at.request("GET", path, headers={"Host": address})
        answer = at.getresponse()
        out = {"status": answer.status, "body": answer.read(65536).decode(errors="replace")}
except (OSError, http.client.HTTPException):
    out = {"open": False} if kind == "tcp" else {"status": 0, "body": ""}
print(json.dumps(out))
"""


class Broken(RuntimeError):
    """The seal is not as it has to be."""


Run = Callable[..., Any]


def netns(trial: str) -> str:
    return f"opstend-seal-{trial}"


def address(index: int) -> str:
    return f"{NETWORK}.{10 + index}"


def _inside(name: str) -> list[str]:
    return ["nsenter", f"--net=/run/netns/{name}"]


def include_path(folder: Path, vmid: int) -> Path:
    return folder / f"{vmid}.conf"


def hook_path(folder: Path, vmid: int) -> Path:
    return folder / f"{vmid}.sh"


def include_text(folder: Path, vmid: int) -> str:
    return (
        "lxc.net.0.type = empty\n"
        "lxc.hook.version = 1\n"
        f"lxc.hook.start-host = {hook_path(folder, vmid)}\n"
    )


def hook_text(name: str, vmid: int, ip: str) -> str:
    seal = f"nsenter --net=/run/netns/{name}"
    guest = 'nsenter -t "$LXC_PID" -n'
    return (
        "#!/bin/sh\nset -e\n"
        f'ip link add eth0 netns "$LXC_PID" type veth peer name ots{vmid} netns {name}\n'
        f"{seal} ip link set ots{vmid} master {BRIDGE}\n"
        f"{seal} ip link set ots{vmid} up\n"
        f"{guest} ip link set lo up\n"
        f"{guest} ip addr add {ip}/{PREFIX} dev eth0\n"
        f"{guest} ip link set eth0 up\n"
    )


def open_network(run: Run, name: str) -> None:
    """The namespace of one trial: a bridge, no route out, no forwarding."""
    run(["ip", "netns", "add", name])
    seal = _inside(name)
    for argv in (
        ["ip", "link", "set", "lo", "up"],
        ["ip", "link", "add", BRIDGE, "type", "bridge"],
        ["ip", "addr", "add", f"{NETWORK}.1/{PREFIX}", "dev", BRIDGE],
        ["ip", "link", "set", BRIDGE, "up"],
        ["sysctl", "-qw", "net.ipv4.ip_forward=0", "net.ipv6.conf.all.forwarding=0"],
    ):
        run([*seal, *argv])


def close_network(run: Run, name: str) -> None:
    run(["ip", "netns", "del", name], check=False)


def _links(out: str) -> set[str]:
    return set(re.findall(r"(?m)^\d+:\s+([^:@\s]+)", out))


def check_before(run: Run, folder: Path, vmid: int, name: str, config: str) -> None:
    """Everything that has to be true before a trial container may start."""
    head = config.split("\n[", 1)[0]
    include = include_path(folder, vmid)
    if re.search(r"(?m)^(net\d+:|lxc\.net\.)", head):
        raise Broken(f"{NOT_SHOWN}: the container has a network card")
    if re.findall(r"(?m)^lxc\.include\s*[:=]\s*(\S+)", head) != [str(include)]:
        raise Broken(f"{NOT_SHOWN}: the setting that empties its network is missing")
    if not include.is_file() or include.read_text() != include_text(folder, vmid):
        raise Broken(f"{NOT_SHOWN}: the setting that empties its network was changed")
    seal = _inside(name)
    links = _links(run([*seal, "ip", "-o", "link", "show"]).out)
    if strangers := {x for x in links if x not in ("lo", BRIDGE) and not x.startswith("ots")}:
        raise Broken(f"{NOT_SHOWN}: its network has another interface ({min(strangers)})")
    routes = run([*seal, "ip", "route", "show", "table", "main"]).out.splitlines()
    if any(f"dev {BRIDGE}" not in r or " via " in r for r in routes if r.strip()):
        raise Broken(f"{NOT_SHOWN}: its network has a way out")
    if run([*seal, "sysctl", "-n", "net.ipv4.ip_forward"]).out.strip() != "0":
        raise Broken(f"{NOT_SHOWN}: its network passes packets on")


def check_running(run: Run, vmid: int, name: str) -> None:
    """The running container has the one cable into the seal and nothing else."""
    pid = run(["lxc-info", "-n", str(vmid), "-p", "-H"]).out.strip()
    if not pid.isdigit():
        raise Broken(f"{NOT_SHOWN}: the container has no process to look at")
    inside = _links(run(["nsenter", "-t", pid, "-n", "ip", "-o", "link", "show"]).out)
    if inside != {"lo", "eth0"}:
        raise Broken(f"{NOT_SHOWN}: the container has other interfaces than its one cable")
    if f"ots{vmid}" not in _links(run([*_inside(name), "ip", "-o", "link", "show"]).out):
        raise Broken(f"{NOT_SHOWN}: its cable does not end in the trial's network")


def probe(
    run: Run, name: str, kind: str, ip: str, port: int, path: str, timeout: float
) -> dict[str, Any]:
    done = run(
        [*_inside(name), sys.executable, "-I", "-c", _PROBE, kind, ip, str(port), path,
         str(timeout)],
        check=False,
        timeout=timeout + 15,
    )  # fmt: skip
    try:
        return dict(json.loads(done.out.strip().splitlines()[-1]))
    except (ValueError, IndexError):
        return {"open": False, "status": 0, "body": ""}
