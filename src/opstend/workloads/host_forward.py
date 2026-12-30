"""Pass a port of a server on to a virtual machine it runs on libvirt (as root:
`opstend guest-forward`, JSON on stdin) (#926).

libvirt accepts new connections into its NAT network from the server's own processes
only, so the forwarder runs in the server's network. It listens on the one address and
port that are given, and it passes on to a machine on a libvirt network only. A firewall
of the server then applies to what arrives there: what this opens in firewalld or ufw is
noted first and is the only thing closed again.

- `open`: start the forwarder and open its port. Safe to run again.
- `close`: remove the forwarder and what was opened for it.
- `knock`: talk to the machine once, so that the neighbour table says who answered.
- `allow`, `revoke`: note what a ufw shall let through for an application, or forget it
  (`workloads.app_rules`).
- `look`: the firewall of this server, and the ports that rules of its own keep closed.
- `node-open`, `node-close`: the same for the cluster port of a node in a virtual machine
  here. It listens on a port from `NODE_PORTS` and lets only the addresses through that are
  given; `workload` is the node's name. `open_port: false` leaves the firewall as it is.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import ipaddress
import json
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from opstend.workloads import app_rules, ingress, isolation
from opstend.workloads.models import ID

STORE = Path("/etc/opstend/guest-forwards.json")
# (argv, standard input) -> standard output; raises `subprocess.CalledProcessError`.
Run = Callable[..., str]
# Where the cluster ports of nodes in virtual machines listen on their server.
NODE_PORTS = range(47500, 47600)
CLUSTER_PORT = 47471
ZONE = re.compile(r"[A-Za-z0-9_-]{1,32}")


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "open", "close", "knock", "look", "allow", "revoke", "node-open", "node-close", "where"
    ]
    workload: str = Field(pattern=f"^{ID.pattern}$")
    port: int = Field(default=0, ge=0, le=65535)  # the service's own port
    listen: str = ""
    listen_port: int = Field(default=0, ge=0, le=65535)
    target: str = ""
    target_port: int = Field(default=0, ge=0, le=65535)
    ports: list[int] = []  # look
    sources: list[str] = []  # node-open: who may come through
    taken: list[int] = []  # node-open: ports that applications here publish
    open_port: bool = True  # node-open
    callers: bool = False  # open: say who asks to the public entry there
    mac: str = Field(default="", pattern=r"^([0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5})?$")  # where
    # allow: the containers' own ports to let through a ufw, and the way out
    release: list[Annotated[str, Field(pattern=r"^[1-9][0-9]{0,4}/(tcp|udp)$")]] = []
    out: bool = False

    @field_validator("listen", "target")
    @classmethod
    def _address(cls, value: str) -> str:
        return str(ipaddress.IPv4Address(value)) if value else ""

    @field_validator("sources")
    @classmethod
    def _sources(cls, value: list[str]) -> list[str]:
        return [str(ipaddress.ip_address(a)) for a in value]


def _run(argv: list[str], stdin: str | None = None) -> str:
    done = subprocess.run(
        argv, input=stdin, capture_output=True, text=True, check=True, timeout=600
    )
    return done.stdout


def _says(run: Run, argv: list[str]) -> str | None:
    """What a command prints; None where it fails or is not installed."""
    try:
        return run(argv)
    except (OSError, subprocess.CalledProcessError):
        return None


def _on_libvirt(run: Run, target: str) -> None:
    """Refuse to pass a port on to anything but a machine behind a libvirt bridge."""
    bridges = set()
    for network in run(["virsh", "net-list", "--name"]).split():
        found = re.search(r"Bridge:\s+(\S+)", _says(run, ["virsh", "net-info", network]) or "")
        if found:
            bridges.add(found.group(1))
    routes = json.loads(run(["ip", "-j", "route", "get", target]) or "[]")
    address = ipaddress.IPv4Address(target)
    ours = routes and routes[0].get("dev") in bridges and routes[0].get("type") != "local"
    if not ours or address.is_loopback or address.is_link_local:
        raise RuntimeError(f"{target} is not a virtual machine on a libvirt network here")


def firewall(run: Run) -> str:
    """The firewall OpsTend can open a port in; "" for none."""
    if _says(run, ["firewall-cmd", "--state"]) is not None:
        return "firewalld"
    if "Status: active" in (_says(run, ["ufw", "status"]) or ""):
        return "ufw"
    return ""


def _zone(run: Run, address: str) -> str:
    if address != "0.0.0.0":  # noqa: S104 - compared, not bound
        for card in json.loads(run(["ip", "-j", "addr"])):
            if any(a.get("local") == address for a in card.get("addr_info", [])):
                asked = ["firewall-cmd", f"--get-zone-of-interface={card['ifname']}"]
                found = (_says(run, asked) or "").strip()
                if ZONE.fullmatch(found):
                    return found
    return run(["firewall-cmd", "--get-default-zone"]).strip()


def _firewalld(
    run: Run, note: dict[str, Any], verb: str, kept: str, command: str = "firewall-cmd"
) -> str:
    address, port = note["listen"], note["port"]
    if address == "0.0.0.0":  # noqa: S104 - compared, not bound
        kind, what = "port", f"{port}/tcp"
    else:
        kind = "rich-rule"
        what = (
            f'rule family="ipv4" destination address="{address}" '
            f'port port="{port}" protocol="tcp" accept'
        )
    if source := note.get("source"):
        kind = "rich-rule"
        what = (
            f'rule family="ipv4" source address="{source}" destination address="{address}" '
            f'port port="{port}" protocol="tcp" accept'
        )
    # firewall-offline-cmd writes the lasting rules only and knows no `--permanent`.
    keep = ["--permanent"] if kept == "permanent" and command == "firewall-cmd" else []
    return run([command, *keep, f"--zone={note['zone']}", f"--{verb}-{kind}={what}"])


_REFUSING = ("deny", "reject")
LOCK_S = 120.0  # how long to wait for another process that changes forwarded ports


@contextlib.contextmanager
def _locked(store: Path) -> Iterator[None]:
    """Every call is a process of its own, and they share one note of what was opened: held
    from reading the firewall until the last write."""
    store.parent.mkdir(parents=True, exist_ok=True)
    with store.with_name(store.name + ".lock").open("a") as lock:
        until = time.monotonic() + LOCK_S
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > until:
                    raise RuntimeError(
                        "Another OpsTend task on this server is still changing forwarded "
                        "ports; try again."
                    ) from None
                time.sleep(0.1)
        yield  # closing the file releases it


def _ufw_rule(note: dict[str, Any]) -> list[str]:
    to = "any" if note["listen"] == "0.0.0.0" else note["listen"]  # noqa: S104
    sender = note.get("source", "any")
    return ["proto", "tcp", "from", sender, "to", to, "port", str(note["port"])]


def _ufw_rules(run: Run) -> dict[tuple[str, int], str]:
    """What a person or OpsTend added to ufw, by where it leads, with its action. ufw knows
    a rule by that alone: adding it again replaces its action and its comment."""
    found: dict[tuple[str, int], str] = {}
    for line in (_says(run, ["ufw", "show", "added"]) or "").splitlines():
        words = [w for w in line.split(" comment ")[0].split() if w not in ("log", "log-all")]
        match words:
            case ["ufw", action, one] if one.removesuffix("/tcp").isdigit():
                found["any", int(one.removesuffix("/tcp"))] = action
            case ["ufw", action, "to", to, "port", port, "proto", "tcp"] if port.isdigit():
                found[to, int(port)] = action
            case ["ufw", action, "from", sender, "to", to, "port", port, "proto", "tcp"]:
                if port.isdigit():
                    found[f"{to}<{sender}", int(port)] = action
    return found


def _read(store: Path) -> dict[str, Any]:
    try:
        found: dict[str, Any] = json.loads(store.read_text())
    except FileNotFoundError:
        return {}
    return found


def _write(store: Path, notes: dict[str, Any]) -> None:
    store.parent.mkdir(parents=True, exist_ok=True)
    part = store.with_suffix(".part")
    part.write_text(json.dumps(notes, sort_keys=True))
    part.chmod(0o600)
    part.replace(store)


def _removed(run: Run, note: dict[str, Any]) -> bool:
    """Take the noted rule away. False where it is still there; a firewall that was
    uninstalled took its rules with it."""
    try:
        if note["firewall"] == "ufw":
            run(["ufw", "delete", "allow", *_ufw_rule(note)])
            return True
        for kept in note["kept"]:
            try:
                _firewalld(run, note, "remove", kept)
            except subprocess.CalledProcessError:
                if kept == "permanent":  # also while firewalld is stopped
                    _firewalld(run, note, "remove", kept, "firewall-offline-cmd")
                elif _says(run, ["firewall-cmd", "--state"]) is not None:
                    return False  # a stopped firewalld has no rules of the moment
    except FileNotFoundError:
        return True
    except (OSError, subprocess.CalledProcessError):
        return False
    return True


def _shut(run: Run, store: Path, key: str) -> None:
    """Close what was opened for `key`. The note goes only once the rule is gone."""
    notes = _read(store)
    note = notes.get(key)
    if note is None:
        return
    if not _removed(run, note):
        raise RuntimeError(
            f"The rule for TCP port {note['port']} could not be removed from "
            f"{note['firewall']}. It stays noted, so trying again removes it."
        )
    del notes[key]
    _write(store, notes)


def _open_port(
    run: Run, store: Path, key: str, listen: str, port: int, source: str = ""
) -> dict[str, Any]:
    """Open the port in the server's firewall, noting first what is about to be added, so
    that a crash leaves nothing open that nobody knows of. A rule that is there already is
    the person's: not noted, never closed."""
    found = firewall(run)
    note: dict[str, Any] = {"firewall": found, "listen": listen, "port": port}
    if source:
        note["source"] = source
    if found == "firewalld":
        note["zone"] = _zone(run, listen)
    old = _read(store).get(key)
    same = ("firewall", "zone", "listen", "port") if found else ("listen", "port")
    if old and any(old.get(k) != note.get(k) for k in same):
        _shut(run, store, key)
        old = None
    if not found:
        return {"firewall": "", "opened": False}
    if found == "firewalld":
        missing = []
        for kept in ("runtime", "permanent"):
            try:
                _firewalld(run, note, "query", kept)
            except (OSError, subprocess.CalledProcessError):
                missing.append(kept)
        note["kept"] = sorted({*(old or {}).get("kept", []), *missing})
        ours = bool(note["kept"])
    else:
        rules, to = _ufw_rules(run), _ufw_rule(note)[-3]
        theirs = rules.get((to, port)) or rules.get((f"{to}<{source}", port))
        if source and rules.get(("any", port)) in _REFUSING:
            theirs = rules["any", port]  # it comes first: a rule of ours would do nothing
        missing = [] if theirs else ["rule"]
        # One that denies was made so by a person, over ours too: it is left as it is.
        ours = not theirs or (old is not None and theirs == "allow")
    if not ours:
        refused = found == "ufw" and {theirs, rules.get(("any", port))} & set(_REFUSING)
        return {"firewall": found, "opened": False} | ({"refused": True} if refused else {})
    _write(store, {**_read(store), key: note})
    for kept in missing:
        if found == "ufw":
            comment = key.partition("/")[0]
            run(["ufw", "allow", *_ufw_rule(note), "comment", f"opstend {comment}"])
        else:
            _firewalld(run, note, "add", kept)
    return {"firewall": found, "opened": True}


def _start(run: Run, req: Request) -> None:
    text = ingress.config(
        "app",
        req.port,
        req.target,
        req.target_port,
        bind=ingress.endpoint(req.listen, req.listen_port),
        callers=req.callers,
    )
    _forwarder(
        run,
        ingress.container_name(req.workload, req.port),
        ingress.config_name(req.workload, req.port),
        text,
        label=f"opstend.workload={req.workload}",
        listen_port=req.listen_port,
        target=(req.target, req.target_port),
    )


def _image(run: Run) -> None:
    """The image first: a registry that cannot be reached leaves what runs as it is."""
    if _says(run, ["podman", "image", "exists", ingress.IMAGE]) is None:
        run(["podman", "pull", "--quiet", ingress.IMAGE])


def _forwarder(
    run: Run,
    name: str,
    cfg: str,
    text: str,
    *,
    label: str,
    listen_port: int,
    target: tuple[str, int],
    keep: bool = False,
) -> None:
    """`keep`: one that runs with this very configuration stays, with its connections."""
    made = hashlib.sha256(f"{ingress.IMAGE}\n{text}".encode()).hexdigest()
    if keep:
        said = '{{.State.Running}} {{index .Config.Labels "opstend.config"}}'
        found = _says(run, ["podman", "inspect", "--format", said, name])
        if (found or "").strip() == f"true {made}":
            return
    _image(run)
    _says(run, ["podman", "rm", "-f", "--time", "0", name])
    _says(run, ["podman", "secret", "rm", cfg])
    run(["podman", "secret", "create", cfg, "-"], text)
    # A port below 1024 needs the right to bind it, which only counts in the server's own
    # user namespace; above it the forwarder has a user namespace of its own.
    low = listen_port < 1024
    check = ["busybox", "nc", "-z", "-w", "2", target[0], str(target[1])]
    run([
        "podman", "run", "--detach", "--replace",
        "--name", name,
        "--label", label,
        "--label", f"opstend.config={made}",
        "--network", "host",
        "--cap-drop=ALL",
        "--cap-add=NET_BIND_SERVICE" if low else "--userns=auto",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--memory=32m",
        "--restart=always",
        "--secret", f"{cfg},type=mount,target={ingress.CONFIG_PATH},mode=0444",
        "--health-cmd", json.dumps(check),
        f"--health-interval={ingress.HEALTH_EVERY}",
        '--entrypoint=["haproxy"]',
        ingress.IMAGE,
        "-db", "-f", ingress.CONFIG_PATH,
    ])  # fmt: skip


def _node_names(node: str) -> tuple[str, str, str]:
    """A node's forwarder, its configuration and the key of its firewall note."""
    return f"opstend-node-{node}", f"opstend-node-{node}-config", f"node-{node}/{CLUSTER_PORT}"


def _node_port(run: Run, req: Request, name: str) -> int:
    """The port it has, as long as that is still free for it; else the first free one."""
    listening = set()
    for line in run(["ss", "-Htln"]).splitlines():
        if len(words := line.split()) > 3:
            listening.add(words[3].rpartition(":")[2])
    if req.listen_port in NODE_PORTS and req.listen_port not in req.taken:
        ours = _says(run, ["podman", "container", "exists", name]) is not None
        if ours or str(req.listen_port) not in listening:
            return req.listen_port
    for port in NODE_PORTS:
        if port not in req.taken and str(port) not in listening:
            return port
    raise RuntimeError(f"No port from {NODE_PORTS[0]} to {NODE_PORTS[-1]} is free here.")


def _node_shut(run: Run, store: Path, key: str, keep: set[str] = frozenset()) -> None:  # type: ignore[assignment]
    """Close the node's rules, one for each sender, but the ones in `keep`."""
    for noted in [k for k in _read(store) if k.startswith(f"{key}/") and k not in keep]:
        _shut(run, store, noted)


def _ufw_said(rules: dict[tuple[str, int], str], listen: str, port: int, sender: str) -> set[str]:
    """What ufw's rules say of this way, whoever added them."""
    keys = (listen, port), ("any", port), (f"{listen}<{sender}", port), (f"any<{sender}", port)
    return {rules[k] for k in keys if k in rules}


def _let_through(run: Run, listen: str, port: int, senders: list[str]) -> dict[str, Any]:
    """Whether the firewall lets every sender through, by our rules or the person's."""
    found = firewall(run)
    if found == "ufw":
        rules = _ufw_rules(run)
        said = [_ufw_said(rules, listen, port, a) for a in senders]
        if any(one & set(_REFUSING) for one in said):
            return {"firewall": found, "opened": False, "refused": True}
        return {"firewall": found, "opened": bool(said) and all("allow" in o for o in said)}
    opened = False
    if found:
        note = {"listen": listen, "port": port, "zone": _zone(run, listen)}

        def has(one: dict[str, Any]) -> bool:
            try:
                _firewalld(run, one, "query", "runtime")
            except (OSError, subprocess.CalledProcessError):
                return False
            return True

        everyone = has(note) or has({**note, "listen": "0.0.0.0"})  # noqa: S104
        opened = bool(senders) and (everyone or all(has({**note, "source": a}) for a in senders))
    return {"firewall": found, "opened": opened}


def _node_open_ports(run: Run, store: Path, key: str, req: Request, port: int) -> dict[str, Any]:
    """The server's firewall lets each sender through by itself, and nobody else. The
    forwarder refuses the others anyway, so this holds without a firewall too."""
    senders = [a for a in req.sources if "." in a]  # the port is on an IPv4 address
    _node_shut(run, store, key, {f"{key}/{a}" for a in senders})
    for a in senders:
        _open_port(run, store, f"{key}/{a}", req.listen, port, a)
    return _let_through(run, req.listen, port, senders)


def _node_close(run: Run, store: Path, node: str) -> None:
    name, cfg, key = _node_names(node)
    _says(run, ["podman", "rm", "-f", "--time", "0", name])
    _says(run, ["podman", "secret", "rm", cfg])
    _node_shut(run, store, key)


def _node_open(run: Run, store: Path, req: Request) -> dict[str, Any]:
    if not (req.listen and req.target and req.sources):
        raise ValueError("node-open needs listen, target and sources")
    _on_libvirt(run, req.target)
    name, cfg, key = _node_names(req.workload)
    port = _node_port(run, req, name)
    text = ingress.config(
        "node",
        CLUSTER_PORT,
        req.target,
        CLUSTER_PORT,
        bind=ingress.endpoint(req.listen, port),
        sources=tuple(req.sources),
    )
    _forwarder(
        run,
        name,
        cfg,
        text,
        label=f"opstend.node={req.workload}",
        listen_port=port,
        target=(req.target, CLUSTER_PORT),
        keep=True,  # the leader asks again now and then, to put back what is gone
    )
    if req.open_port:
        return {"port": port, **_node_open_ports(run, store, key, req, port)}
    senders = [a for a in req.sources if "." in a]
    return {"port": port, **_let_through(run, req.listen, port, senders)}


def _where(run: Run, req: Request) -> dict[str, Any]:
    """Where this server has seen the machine's network card (#923): the addresses, the
    network they are in, and the gateway and DNS servers no machine may be taken for.
    `target`: the address it had, which says which of the server's networks is meant."""
    if not (req.mac and req.target):
        raise ValueError("where needs mac and target")
    mac = req.mac.lower()
    card = str(json.loads(run(["ip", "-j", "route", "get", req.target]))[0]["dev"])
    found = {
        str(one["dst"])
        for one in json.loads(run(["ip", "-j", "neigh", "show", "dev", card]) or "[]")
        if str(one.get("lladdr", "")).lower() == mac
        and not {"FAILED", "INCOMPLETE"} & set(one.get("state") or [])
    }
    for line in (_says(run, ["virsh", "net-dhcp-leases", "default"]) or "").splitlines():
        if mac in (words := line.lower().split()):
            found.update(w.partition("/")[0] for w in words if "." in w and "/" in w)
    network = ""
    for shown in json.loads(run(["ip", "-j", "addr", "show", "dev", card])):
        for one in shown.get("addr_info", []):
            if one.get("family") == "inet":
                whole = f"{one['local']}/{one['prefixlen']}"
                network = network or str(ipaddress.ip_network(whole, strict=False))
    routes = json.loads(run(["ip", "-j", "route", "show", "default"]) or "[]")
    servers = _says(run, ["cat", "/run/systemd/resolve/resolv.conf"]) or _says(
        run, ["cat", "/etc/resolv.conf"]
    )
    return {
        "addresses": sorted(a for a in found if ":" not in a),
        "network": network,
        "gateway": str(next((r["gateway"] for r in routes if "gateway" in r), "")),
        "dns": [
            words[1]
            for line in (servers or "").splitlines()
            if len(words := line.split()) > 1 and words[0] == "nameserver"
        ],
    }


def _denied(run: Run, ports: list[int]) -> list[int]:
    """The ports a person's ufw rule refuses."""
    closed = {
        port
        for (to, port), action in _ufw_rules(run).items()
        if action in _REFUSING and "<" not in to  # one sender refused is not the port closed
    }
    return [p for p in ports if p in closed]


def _narrow(expr: dict[str, Any]) -> bool:
    """A match that leaves other computers' new connections out: loopback, the state of a
    connection, ping."""
    match = expr.get("match") or {}
    left = match.get("left") or {}
    payload = left.get("payload") or {}
    return (
        "ct" in left
        or match.get("right") in ("lo", "icmp", "icmpv6", 1, 58)
        or payload.get("protocol") in ("icmp", "icmpv6")
    )


def _kept_closed(run: Run, ports: list[int]) -> tuple[list[int], list[int]]:
    """The ports an own nftables rule set keeps closed, and those it may let through: an
    input chain that drops by default, accepting none of them by name. A rule that accepts
    without naming a port (by sender, by interface) leaves it open to doubt."""
    try:
        items = json.loads(run(["nft", "-j", "list", "ruleset"]))["nftables"]
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError):
        return [], []
    drops = {
        (c["family"], c["table"], c["name"])
        for x in items
        if (c := x.get("chain")) and c.get("hook") == "input" and c.get("policy") == "drop"
    }
    if not drops:
        return [], []
    # Where a packet on its way in can come by: those chains and the ones without a hook.
    inward = drops | {
        (c["family"], c["table"], c["name"])
        for x in items
        if (c := x.get("chain")) and not c.get("hook")
    }
    open_ports: set[int] = set()
    doubt = False
    for x in items:
        rule = x.get("rule")
        if not rule or not any("accept" in e for e in rule.get("expr", [])):
            continue
        named = [
            (e.get("match") or {}).get("left", {}).get("payload", {}).get("field") == "dport"
            for e in rule["expr"]
        ]
        if (rule["family"], rule["table"], rule["chain"]) in inward and not any(named):
            doubt = doubt or not any(_narrow(e) for e in rule["expr"])
        for expr in rule["expr"]:
            match = expr.get("match") or {}
            payload = (match.get("left") or {}).get("payload") or {}
            if payload.get("field") != "dport" or payload.get("protocol") != "tcp":
                continue
            right = match.get("right")
            values = right.get("set", [right]) if isinstance(right, dict) else [right]
            for value in values:
                if isinstance(value, int):
                    open_ports.add(value)
                elif isinstance(value, dict) and "range" in value:
                    low, high = value["range"]
                    open_ports.update(p for p in ports if low <= p <= high)
    rest = [p for p in ports if p not in open_ports]
    return ([], rest) if doubt else (rest, [])


def _knock(req: Request) -> None:
    with contextlib.suppress(OSError):
        socket.create_connection((req.target, req.target_port), timeout=2).close()


def handle(req: Request, run: Run = _run, store: Path = STORE) -> dict[str, Any]:
    key = f"{req.workload}/{req.port}"
    if req.action == "look":
        found = firewall(run)
        unsure: list[int] = []
        if found == "ufw":
            blocked = _denied(run, req.ports)
        else:
            blocked, unsure = ([], []) if found else _kept_closed(run, req.ports)
        said = {
            "firewall": found or ("nftables" if blocked or unsure else ""),
            "blocked": blocked,
        }
        rules = store.with_name(app_rules.STORE.name)  # beside the forwarder's own note
        if found == "ufw" and (shut := app_rules.kept_closed(req.workload, run, rules)):
            said["kept_closed"] = shut
        return said | ({"unsure": unsure} if unsure else {})
    if req.action in ("allow", "revoke"):
        with isolation.locked():  # not beside a rebuild that reads the same note
            if req.action == "revoke":
                app_rules.revoke(req.workload)
                return {}
            shut = app_rules.allow(req.workload, req.release, out=req.out)
        return {"kept_closed": shut} if shut else {}
    if req.action == "knock":
        _on_libvirt(run, req.target)
        _knock(req)
        return {}
    if req.action == "where":
        return _where(run, req)
    if req.action == "node-open":
        _image(run)  # fetched before the lock: it may take long
        with _locked(store):
            return _node_open(run, store, req)
    if req.action == "node-close":
        with _locked(store):
            _node_close(run, store, req.workload)
        return {}
    if not req.port:
        raise ValueError(f"{req.action} needs port")
    if req.action == "close":
        with _locked(store):
            _says(run, ["podman", "rm", "-f", "--time", "0",
                        ingress.container_name(req.workload, req.port)])  # fmt: skip
            _says(run, ["podman", "secret", "rm", ingress.config_name(req.workload, req.port)])
            _shut(run, store, key)
        return {}
    if not (req.listen and req.listen_port and req.target and req.target_port):
        raise ValueError("open needs listen, listen_port, target and target_port")
    _on_libvirt(run, req.target)
    _image(run)
    with _locked(store):
        _start(run, req)
        return _open_port(run, store, key, req.listen, req.listen_port)


def cli() -> int:
    try:
        req = Request.model_validate_json(sys.stdin.read())
    except ValidationError as exc:
        fields = sorted({".".join(map(str, e["loc"])) for e in exc.errors()})
        print("invalid request: " + ", ".join(fields), file=sys.stderr)
        return 2
    try:
        out = handle(req)
    except subprocess.CalledProcessError as exc:
        print(str(exc.stderr or exc).strip()[-300:], file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(str(exc).strip()[-300:], file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0
