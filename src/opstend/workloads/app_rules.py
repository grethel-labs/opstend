"""What a ufw on the host has to let through for an application's containers (#944).

ufw refuses what is forwarded and what arrives from a container network, so published
ports are not reached from other computers, and containers resolve no names and reach
nothing outside. What a person approved is noted per application (never an address):

* names: each of its networks may ask its own gateway (DNS);
* released ports: forwarded to the network its containers answer on;
* its way out, for an application that has one.

The rules themselves are read from Podman's networks every time (`sync`, part of
``opstend isolate``), so they follow a network that is made again with another subnet,
and go with one that is removed. Only rules marked here are ever removed; a rule of a
person, allowing or refusing the same, is left as it is.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

STORE = Path("/etc/opstend/app-rules.json")
MARK = "opstend-app "
# (argv, standard input) -> standard output; raises `subprocess.CalledProcessError`.
Run = Callable[..., str]
_SHOWN = re.compile(r"ufw (route )?(allow|deny|reject|limit) (.*?)(?: comment '(.*)')?$")

# (forwarded, the words after `allow`, as `ufw show added` says them)
Rule = tuple[bool, tuple[str, ...]]


def _run(argv: list[str], data: str | None = None) -> str:
    return subprocess.run(
        argv, input=data, check=True, capture_output=True, text=True, timeout=120
    ).stdout


def notes(store: Path = STORE) -> dict[str, dict[str, Any]]:
    try:
        found: dict[str, dict[str, Any]] = json.loads(store.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return found


def _keep(found: dict[str, dict[str, Any]], store: Path) -> None:
    store.parent.mkdir(parents=True, exist_ok=True)
    new = store.with_name(store.name + ".new")
    new.write_text(json.dumps(found, sort_keys=True), encoding="utf-8")
    new.replace(store)


def wanted(networks: list[dict[str, Any]], note: dict[str, dict[str, Any]]) -> dict[Rule, str]:
    """The rules for what is noted, on the networks there are now: rule -> application."""
    out: dict[Rule, str] = {}
    for app, said in sorted(note.items()):
        name = f"opstend-wl-{app}"
        mine = [n for n in networks if (n.get("labels") or {}).get("opstend.workload") == app]
        # Its published ports are on the network of its forwarders where it has one.
        entry = {f"{name}-in", f"{name}-pub"}
        front = [n for n in mine if n["name"] in entry] or [n for n in mine if n["name"] == name]
        for network in mine:
            for part in network.get("subnets") or []:
                subnet, gateway = str(part["subnet"]), str(part.get("gateway") or "")
                if gateway:
                    for proto in ("udp", "tcp"):
                        words = ("from", subnet, "to", gateway, "port", "53", "proto", proto)
                        out[False, words] = app
                if network.get("internal"):
                    continue
                if network in front:
                    for port in said.get("ports") or []:
                        number, _, proto = str(port).partition("/")
                        out[True, ("to", subnet, "port", number, "proto", proto or "tcp")] = app
                if said.get("out") and network["name"] not in entry:
                    out[True, ("from", subnet)] = app
    return out


def _present(run: Run) -> dict[Rule, tuple[str, str]]:
    """The rules ufw was given, each with what it does and its comment."""
    found = {}
    for line in run(["ufw", "show", "added"]).splitlines():
        if match := _SHOWN.match(line.strip()):
            found[bool(match[1]), tuple(match[3].split())] = (match[2], match[4] or "")
    return found


def _argv(rule: Rule, *, delete: bool = False) -> list[str]:
    route, words = rule
    head = ["ufw", *(["route"] if route else []), *(["delete"] if delete else []), "allow"]
    # ufw leaves "from any" out when it lists a rule, and wants it when given one.
    return [*head, *(["from", "any"] if words[0] == "to" else []), *words]


def sync(run: Run = _run, store: Path = STORE) -> int:
    """Bring ufw's rules in line with the note and the networks; how many changed."""
    if run is _run and shutil.which("ufw") is None:
        return 0
    present = _present(run)
    ours = {rule for rule, (_, comment) in present.items() if comment.startswith(MARK)}
    note = notes(store)
    if not note and not ours:
        return 0
    networks = json.loads(run(["podman", "network", "ls", "--format", "json"]) or "[]")
    want = wanted(networks, note)
    stale = [r for r in sorted(ours) if want.get(r) is None or present[r][1] != MARK + want[r]]
    for rule in stale:  # first: a subnet that changed hands must not keep the old rule
        run(_argv(rule, delete=True))
    missing = [r for r in sorted(want) if r not in present or r in stale]
    for rule in missing:
        run([*_argv(rule), "comment", MARK + want[rule]])
    return len(stale) + len(missing)


def _refuses(rule: Rule, present: dict[Rule, tuple[str, str]]) -> bool:
    """Whether a rule of a person keeps what `rule` would open shut: the same words, or a
    forwarded refusal of the same port that names no other destination."""
    refusals = [r for r, (does, _) in present.items() if does in ("deny", "reject")]
    route, words = rule
    if rule in refusals:
        return True
    if not route or "port" not in words:
        return False
    port = words[words.index("port") + 1]
    for forwarded, said in refusals:
        if not forwarded or "port" not in said or said[said.index("port") + 1] != port:
            continue
        where = said[said.index("to") + 1] if "to" in said else "any"
        if where in ("any", words[1]) and ("proto" not in said or said[-1] == words[-1]):
            return True
    return False


def kept_closed(app: str, run: Run = _run, store: Path = STORE) -> list[str]:
    """What was approved for `app` and a rule of a person keeps shut: container ports
    (`80/tcp`), "names", "internet"."""
    note = notes(store)
    if app not in note or (run is _run and shutil.which("ufw") is None):
        return []
    networks = json.loads(run(["podman", "network", "ls", "--format", "json"]) or "[]")
    present = _present(run)
    found = set()
    for rule in wanted(networks, {app: note[app]}):
        if _refuses(rule, present):
            route, words = rule
            if not route:
                found.add("names")
            elif "port" in words:
                found.add(f"{words[words.index('port') + 1]}/{words[-1]}")
            else:
                found.add("internet")
    return sorted(found)


def allow(
    app: str, ports: list[str], *, out: bool, run: Run = _run, store: Path = STORE
) -> list[str]:
    """Note what a person approved for `app` and open it; what stays shut all the same
    (`kept_closed`). Where ufw refuses, nothing is noted and the error is the caller's."""
    found = notes(store)
    before = dict(found)
    found[app] = {"ports": sorted(set(ports)), "out": out}
    _keep(found, store)
    try:
        sync(run, store)
    except Exception:
        _keep(before, store)
        raise
    return kept_closed(app, run, store)


def revoke(app: str, run: Run = _run, store: Path = STORE) -> None:
    """Forget what was approved for `app` and close it."""
    found = notes(store)
    if found.pop(app, None) is not None:
        _keep(found, store)
    sync(run, store)
