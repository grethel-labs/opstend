"""Where a workload can run, and the exact commands that run it isolated.

`candidates()` ranks hosts by free resources, architecture and requested devices
and explains every rejection. `podman_plan()` turns a workload into the argument
lists the host agent executes:

* one network per workload; `--internal` unless the egress policy allows more,
* an egress proxy with a host allowlist for `allowlist` egress,
* per-connection link networks that contain only the two endpoints,
* volumes, secrets and config files as Podman secrets (values via stdin only),
* hardened containers (`--cap-drop=ALL`, `no-new-privileges`, `--userns=auto`,
  limits, read-only root where possible) with only the approved devices.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from opstend.core.models import Guest, Host, HostDevice, Platform
from opstend.deploy.spec import Exposure, PortSpec, ServiceSpec
from opstend.i18n import tr, trn
from opstend.workloads import hashed, ingress, requirements
from opstend.workloads.backends import Can, traits_of
from opstend.workloads.isolation import PRIVATE_4, PRIVATE_6
from opstend.workloads.models import (
    ENTRY_LINK,
    SCOPES,
    TAKEN_PORTS,
    Connection,
    DeviceKind,
    DeviceRequest,
    Egress,
    Environment,
    Workload,
    WorkloadState,
    own_ports,
    scope_text,
)
from opstend.workloads.ports import EVERY_ADDRESS, Listener

PROXY_FILES = 4096
EGRESS_PROXY_IMAGE = "docker.io/ubuntu/squid:6.6-24.04_edge"
PROXY_FOLDERS = ("/var/log/squid", "/var/spool/squid")  # what squid writes and nobody keeps
OPSTEND = "/opt/opstend/current/bin/opstend"  # the agent runs host preparation through it
# Low ports inside a container without NET_BIND_SERVICE (namespaced sysctl, no capability).
UNPRIVILEGED_PORTS = "--sysctl=net.ipv4.ip_unprivileged_port_start=0"
CHECK_SECONDS = 30  # a check command that takes longer fails


# --- devices -----------------------------------------------------------------------------


def parse_udev(text: str) -> list[HostDevice]:
    """Devices from `udevadm info --export-db`."""
    out: list[HostDevice] = []
    blocks = []
    for block in text.split("\n\n"):
        props: dict[str, str] = {}
        for line in block.splitlines():
            if line.startswith("E: ") and "=" in line:
                key, _, value = line[3:].partition("=")
                props[key] = value
        blocks.append(props)
    # The PCI id of each card, by its place in the tree: a render node sits below its card.
    cards = {
        p["DEVPATH"]: p["PCI_ID"].lower().partition(":")
        for p in blocks
        if p.get("DEVPATH") and p.get("PCI_ID")
    }
    for props in blocks:
        dev, subsystem = props.get("DEVNAME", ""), props.get("SUBSYSTEM", "")
        if not dev:
            continue
        vendor = props.get("ID_VENDOR_ID")
        product = props.get("ID_MODEL_ID")
        name = " ".join(
            x
            for x in (props.get("ID_VENDOR_FROM_DATABASE"), props.get("ID_MODEL_FROM_DATABASE"))
            if x
        )
        if subsystem == "drm" and re.search(r"/renderD\d+$", dev):
            path = props.get("DEVPATH", "")
            above = max((c for c in cards if path.startswith(c + "/")), key=len, default="")
            maker, _, model = cards.get(above, ("", "", ""))
            out.append(
                HostDevice(
                    id=dev,
                    kind="gpu",
                    name=name or "GPU render node",
                    path=dev,
                    vendor=maker or None,
                    product=model or None,
                    driver=props.get("ID_PATH_TAG"),
                )
            )
        elif subsystem == "drm" and re.search(r"/card\d+$", dev):
            out.append(HostDevice(id=dev, kind="display", name=name or "Display output", path=dev))
        elif subsystem == "tty" and re.search(r"/tty(USB|ACM)\d+$", dev):
            out.append(
                HostDevice(
                    id=dev,
                    kind="serial",
                    name=name or dev.rsplit("/", 1)[-1],
                    path=dev,
                    vendor=vendor,
                    product=product,
                )
            )
        elif subsystem == "usb" and props.get("DEVTYPE") == "usb_device" and vendor and product:
            if props.get("ID_USB_INTERFACES", "").startswith(":09"):
                continue  # hubs
            out.append(
                HostDevice(
                    id=f"usb:{vendor}:{product}:{dev}",
                    kind="usb",
                    name=name or f"USB {vendor}:{product}",
                    path=dev,
                    vendor=vendor,
                    product=product,
                )
            )
        elif subsystem == "sound" and re.search(r"/snd/controlC\d+$", dev):
            out.append(HostDevice(id=dev, kind="audio", name=name or "Audio", path=dev))
    return out


def choose_devices(
    requests: list[DeviceRequest], devices: list[HostDevice], workload_id: str
) -> tuple[list[HostDevice], list[tuple[DeviceRequest, str, Any]]]:
    """Devices for the requests, plus the required ones that cannot be met, each with the
    outcome (`unmet` or `unknown`) and the reason. A device chosen for one part
    (`only_for`) may serve another part too: they run on the same host."""
    chosen: list[HostDevice] = []
    missing: list[tuple[DeviceRequest, str, Any]] = []
    for req in requests:
        kind = DeviceKind(req.kind)
        taken = {d.id for d in chosen if d.only_for == req.service}
        free = [
            d
            for d in devices
            if d.kind == kind and d.id not in taken and d.in_use_by in (None, workload_id)
        ]
        if req.selector:
            sel = req.selector.lower()
            free = [
                d
                for d in free
                if sel in f"{d.vendor}:{d.product}".lower()
                or sel in (d.path or "").lower()
                or sel in d.name.lower()
            ]
        pool = [d for d in free if requirements.serves(d, req)]
        if pool:
            chosen.append(pool[0].model_copy(update={"only_for": req.service}))
        elif not req.optional:
            missing.append((req, *requirements.device_problem(req, free)))
    return chosen, missing


def match_devices(
    requests: list[DeviceRequest], devices: list[HostDevice], workload_id: str
) -> tuple[list[HostDevice], list[str]]:
    """Devices for the requests, plus the reasons required ones cannot be met."""
    chosen, missing = choose_devices(requests, devices, workload_id)
    return chosen, [
        requirements.result(req.service or "", "devices", outcome, text)["text"]
        for req, outcome, text in missing
    ]


# --- placement ------------------------------------------------------------------------------


@dataclass
class Candidate:
    host_id: str
    name: str
    fits: bool
    reasons: list[str] = field(default_factory=list)
    free_cpu: float = 0
    free_memory_mb: int = 0
    devices: list[str] = field(default_factory=list)
    score: float = 0
    # Everything that was judged: part, kind, outcome (see `requirements`) and text.
    checks: list[dict[str, Any]] = field(default_factory=list)


def published(w: Workload) -> list[tuple[int, str]]:
    """The ports the application holds on its host (`Workload.host_ports`)."""
    return [(w.host_port(port, protocol), protocol) for port, protocol in own_ports(w)]


# Host ports for an application's own ports that the public entry holds on its host (80
# and 443 on every address): the first free one of these instead. Below the range Linux
# hands out to outgoing connections (32768 and up).
MOVED_PORTS = range(20000, 21000)


def _machine_to_come(w: Workload) -> bool:
    """Whether `w` gets a machine with an address of its own that is not made yet: nothing
    of it is then published on the server it will run on. One behind its server is reached
    through the server's ports, so those count; once the machine is made, its ports are
    looked at as before."""
    kind = traits_of(w.runtime)
    return kind.own_machine and not kind.behind_server and not w.guest


def entry_ports(host_id: str, others: list[Workload]) -> set[tuple[int, str]]:
    """The ports the public entry holds on this host."""
    return {
        held
        for o in others
        if o.listen_all and o.host_id == host_id and holds_room(o)
        for held in published(o)
    }


def chosen_of(w: Workload) -> dict[str, int]:
    """The host ports a person chose, of the ports `w` publishes. A sandbox runs beside
    its original and takes none of them."""
    if w.environment == Environment.SANDBOX:
        return {}
    own = {f"{port}/{protocol}" for port, protocol in own_ports(w)}
    return {name: number for name, number in w.chosen_ports.items() if name in own}


def host_ports_on(
    w: Workload, host: Host, others: list[Workload], listeners: list[Listener] | None = None
) -> dict[str, int]:
    """The host ports of `w` on `host` that differ from its own ports. On the host's own
    address, each of its ports that every managed host uses (`TAKEN_PORTS`) or that the
    public entry holds there is published on a port from `MOVED_PORTS`: the one it was given before while no other application or OpsTend uses
    it (its own container may hold it now), else the first one nothing uses, including
    what the host reports as listening. Otherwise, and for the entry itself: none.

    A sandbox runs beside the application it is a copy of, so it gives way to every
    application on the host, not only to the entry: to its original even while that one
    holds no room (removed, to be installed again), and to OpsTend and SSH.

    A port a person chose (`chosen_of`) is that one, on every host: where it is taken,
    `port_clashes` says so.
    """
    if w.listen_all:
        return {}
    if _machine_to_come(w):
        return chosen_of(w)
    peers = [o for o in others if o.id != w.id and not _machine_to_come(o)]
    held = entry_ports(host.id, peers)
    here = w.bind(host.address)
    # As in `port_clashes`. Only Podman publishes on the host, so only there can a port
    # be another one outside; on an address of its own the application keeps 22 (#1143).
    shares = traits_of(w.runtime).shares_host_ports or w.environment == Environment.SANDBOX
    if shares and here in (host.address, EVERY_ADDRESS):
        held |= set(TAKEN_PORTS)
    if w.environment == Environment.SANDBOX:
        for o in peers:
            if (
                o.host_id == host.id
                and (holds_room(o) or o.id == w.sandbox_of)
                and (o.bind(host.address) == here or EVERY_ADDRESS in (o.bind(host.address), here))
            ):
                held.update(published(o))
    chosen = chosen_of(w)
    wanted = [
        (port, protocol)
        for port, protocol in own_ports(w)
        if (port, protocol) in held and f"{port}/{protocol}" not in chosen
    ]
    if not wanted:
        return chosen
    taken = set(TAKEN_PORTS) | {(port, protocol) for port, protocol in own_ports(w)}
    taken |= {(number, name.partition("/")[2]) for name, number in chosen.items()}
    for o in peers:
        if o.host_id == host.id and holds_room(o):
            taken.update(published(o))
    busy = {(found.port, found.protocol) for found in listeners or []}
    out: dict[str, int] = {}
    for port, protocol in sorted(set(wanted)):
        key = f"{port}/{protocol}"
        before = w.host_ports.get(key)
        if before in MOVED_PORTS and (before, protocol) not in taken:
            choice: int | None = before
        else:
            choice = next((n for n in MOVED_PORTS if (n, protocol) not in taken | busy), None)
        if choice is None:
            continue  # nothing free: the port stays as it is, and the check names it
        taken.add((choice, protocol))
        out[key] = choice
    return out | chosen


@dataclass(frozen=True)
class Clash:
    """A port the application would publish that something on the host already uses."""

    port: int
    name: str  # what uses it
    everywhere: bool = False  # a program on every address: no address of the host is free


def port_clashes(
    w: Workload, host: Host, others: list[Workload], listeners: list[Listener] | None = None
) -> list[Clash]:
    """Ports the application would publish that something on this host already uses, each
    with what uses it: OpsTend and SSH (known), other applications (known) and what the
    host itself reports as listening (`listeners`). A port is bound on one address, so an
    application with a fixed address still meets a program on every address, and the
    other way round; two different addresses do not meet.
    """
    if _machine_to_come(w):
        return []
    others = [o for o in others if not _machine_to_come(o)]
    here = w.bind(host.address)
    out: list[Clash] = []
    # Where the entry holds its own port, the application gets another on this host.
    placed = w.model_copy(update={"host_ports": host_ports_on(w, host, others, listeners)})
    for port, protocol in published(placed):
        if here in (host.address, EVERY_ADDRESS) and (port, protocol) in TAKEN_PORTS:
            out.append(Clash(port, TAKEN_PORTS[(port, protocol)]))
        for other in others:
            there = other.bind(host.address)
            if (
                other.id != w.id
                and other.host_id == host.id
                and holds_room(other)
                and (there == here or EVERY_ADDRESS in (there, here))
                and (port, protocol) in published(other)
            ):
                out.append(Clash(port, other.name))
        if any(c.port == port for c in out):
            continue  # already said, by the name people know it by
        for found in listeners or []:
            if (
                (found.port, found.protocol) == (port, protocol)
                and (found.address == here or EVERY_ADDRESS in (found.address, here))
            ):  # fmt: skip
                out.append(Clash(port, found.program or tr("another program"), found.everywhere))
                break
    return out


def port_conflicts(
    w: Workload, host: Host, others: list[Workload], listeners: list[Listener] | None = None
) -> list[str]:
    """`port_clashes` as reasons a person reads."""
    return [
        tr("port {port} is used by {name}", port=c.port, name=c.name)
        for c in port_clashes(w, host, others, listeners)
    ]


# What of a host applications may use: the rest is kept for the system and OpsTend.
CPU_SHARE = 0.9
MEMORY_SHARE = 0.85


def candidates(
    workload: Workload,
    hosts: list[Host],
    guests: list[Guest],
    reserved: dict[str, Reserved],
    architectures: list[str] | None = None,
    others: list[Workload] | None = None,
    listening: dict[str, list[Listener]] | None = None,
) -> list[Candidate]:
    """Hosts that can run the workload as Podman containers, best first. `listening` is
    what each host reports as listening (`workloads.ports`); a host not in it is not asked."""
    out: list[Candidate] = []
    for h in hosts:
        checks: list[dict[str, Any]] = []

        def lacks(
            kind: str, text: Any, outcome: str = "unmet", into: list[dict[str, Any]] = checks
        ) -> None:
            into.append({"part": "", "kind": kind, "outcome": outcome, "text": text})

        arch = next((t.split("=", 1)[1] for t in h.tags if t.startswith("arch=")), "amd64")
        held = reserved.get(h.id, Reserved())
        free_cpu = h.capacity.cpu_cores * CPU_SHARE - held.cpu
        free_mem = int(h.capacity.memory_mb * MEMORY_SHARE) - memory_committed(h, held)
        if Platform(h.platform) != Platform.LINUX:
            lacks("platform", tr("containers run on Linux hosts"))
        if architectures and arch not in architectures:
            lacks("arch", tr("the images do not support {arch}", arch=arch))
        if h.capacity.cpu_cores <= 0 or h.capacity.memory_mb <= 0:
            # Nothing is known about its size yet (the first reading is still to come).
            lacks(
                "measured",
                tr("its resources have not been measured yet; try again in a moment"),
                "unknown",
            )
        else:
            # The CPU of an application is a ceiling, not a share of its own: asking for more
            # than the machine has must not keep a small host from taking it.
            need_cpu = cpu_need(workload, h)
            if free_cpu < need_cpu:
                lacks(
                    "cpu",
                    tr(
                        "only {free:.1f} CPU not yet promised to applications, {needed:.1f} needed",
                        free=max(free_cpu, 0),
                        needed=need_cpu,
                    ),
                )
            if free_mem < workload.resources.memory_mb:
                lacks(
                    "memory",
                    tr(
                        "only {free} MB memory not yet promised to applications, "
                        "{needed} MB needed",
                        free=max(free_mem, 0),
                        needed=workload.resources.memory_mb,
                    ),
                )
        if h.health in ("critical",):
            lacks("health", tr("the host is not healthy"))
        if h.facts is not None and h.facts.id_ranges is False:
            lacks(
                "container",
                tr(
                    "it is a container itself and has no user ids to give applications of "
                    "their own; choose the server it runs on (on Proxmox VE, add it by running "
                    "OpsTend's installer there), or a virtual machine"
                ),
            )
        if "role=directory" in h.tags:
            lacks("role", tr("it is the Directory's own machine"))
        # What its adapter requires. What already lies on its own host is not asked again.
        staying = h.id == workload.host_id and workload.has_data
        checks += requirements.check(workload, h, staying)
        chosen, missing = choose_devices(workload.devices, h.devices, workload.id)
        checks += [
            requirements.result(d.service or "", "devices", outcome, text)
            for d, outcome, text in missing
        ]
        checks += requirements.memory_advice(workload)
        if h.facts is not None and h.facts.id_widening_waits:
            said = tr(
                "Update OpsTend on {host} first: then it can widen the range of user ids for "
                "application containers there, which is too small.",
                host=h.name,
            )
            checks.append(requirements.result("", "container", "advice", said, h.name))
        for text in port_conflicts(workload, h, others or [], (listening or {}).get(h.id)):
            lacks("ports", text)
        reasons = [c["text"] for c in checks if c["outcome"] in requirements.BLOCKING]
        fits = not reasons
        cards = len({d.id for d in chosen})
        score = (free_mem / max(workload.resources.memory_mb, 1)) + free_cpu + cards * 10
        # A preference weighs more than room: it decides among the hosts that fit.
        score += 1000 * requirements.preference(workload, h, others or [])
        out.append(
            Candidate(
                h.id,
                h.name,
                fits,
                reasons,
                round(free_cpu, 1),
                free_mem,
                [d.name for d in {d.id: d for d in chosen}.values()],
                score if fits else -1,
                checks,
            )
        )
    return sorted(out, key=lambda c: (c.fits, c.score), reverse=True)


class Reserved(NamedTuple):
    """What the applications of a host hold of it: their CPU ceilings, the memory of those
    that run (already part of what the host measures) and of those that do not run now but
    will need theirs again."""

    cpu: float = 0.0
    running_mb: int = 0
    idle_mb: int = 0


RUNNING_STATES = {
    WorkloadState.DEPLOYING,
    WorkloadState.MOVING,
    WorkloadState.BACKING_UP,
    WorkloadState.RESTORING,
    WorkloadState.UPDATING,
    WorkloadState.TESTING,
    WorkloadState.RUNNING,
}


def holds_room(w: Workload) -> bool:
    """Whether the application has a claim on its host. Not one that was removed, one that
    never left the draft, and not an installation that failed before anything ran: nothing
    of it exists on the host, and it must not keep other applications out. (A failed one
    that has run before still holds what it had until a person removes it.)"""
    if not w.host_id or w.state in ("removed", "expired", "draft"):
        return False
    return not (w.state == WorkloadState.FAILED and not w.pins and not w.has_data)


def reservations(workloads: list[Workload]) -> dict[str, Reserved]:
    out: dict[str, Reserved] = {}
    for w in workloads:
        if holds_room(w):
            held = out.get(w.host_id or "", Reserved())
            running = w.state in RUNNING_STATES
            out[w.host_id or ""] = Reserved(
                held.cpu + w.resources.cpus,
                held.running_mb + (w.resources.memory_mb if running else 0),
                held.idle_mb + (0 if running else w.resources.memory_mb),
            )
    return out


def memory_committed(host: Host, held: Reserved) -> int:
    """The memory of a host that is spoken for. What a running application uses is part of
    what the host measures, and its limit is what it may use: it counts once, as the
    larger of the two (the limits of all that run, against the measure). Applications that
    do not run now are added: they will need theirs again."""
    return max(host.usage.memory_mb or 0, held.running_mb) + held.idle_mb


def cpu_need(w: Workload, host: Host) -> float:
    """The CPU an application needs of a host: its ceiling, but no more than applications
    may use of that machine at all."""
    return min(w.resources.cpus, host.capacity.cpu_cores * CPU_SHARE)


# --- podman -----------------------------------------------------------------------------------


@dataclass
class Command:
    argv: list[str]
    describe: str
    stdin_secret: str | None = None  # secret id whose value goes to stdin
    stdin_hashed: bool = False  # not the value itself but its hash (`workloads.hashed`)
    stdin_text: str | None = None  # non-secret stdin (config files)
    undo: list[str] | None = None
    undo_stdin: str | None = None
    check: bool = True
    # Name of a Podman secret this command creates (its name only, never its value).
    # `execute` makes room for it first: a secret that is there is replaced.
    # (`secret create --replace` fails on Podman 4.9.3, the one of Ubuntu 24.04, when
    # nothing is there yet.)
    creates: str | None = None
    # May be cut off halfway when its job is ended (`core.inflight.stoppable`): it
    # leaves nothing half done and starts nothing that lives on. Unsaid means it is
    # waited for.
    stoppable: bool = False
    # Downloads images and changes nothing else: run before anything is taken down
    # (`comeback.fetch`). On the way back it may fail: what is there is used.
    fetches: bool = False
    # The data volume this command creates or deletes.
    volume: str = ""
    # For a data volume of an application that never had data: the application a volume
    # of this name has to belong to, when the host has one already, to be used (create)
    # or deleted (rm). Unsaid: whatever is there is this application's.
    own_of: str | None = None


def _squid_config(
    hosts: list[str],
    ways: list[tuple[str, int]] | None = None,
    access_log: str = "stdio:/dev/stdout",
    pid_file: bool = True,
    deny_local: bool = False,
) -> str:
    acl = " ".join(("." + h[2:]) if h.startswith("*.") else h for h in hosts) or "none.invalid"
    # The services an application uses: one address and one port each, nothing else
    # (`Wired` has checked both; they are an IPv4 address and a number).
    using = [
        line
        for n, (address, port) in enumerate(ways or [])
        for line in (
            f"acl way{n} dst {address}",
            f"acl way{n}_port port {port}",
            f"http_access allow way{n} way{n}_port",
        )
    ]
    return "\n".join(
        [
            "http_port 3128",
            "pinger_enable off",  # needs a raw socket: it only logs a FATAL line
            # Squid sizes its tables by this limit; a container's default is huge.
            f"max_filedescriptors {PROXY_FILES}",
            f"acl allowed dstdomain {acl}",
            "acl SSL_ports port 443",
            "acl CONNECT method CONNECT",
            *using,
            # A name that is allowed may point into the local network. Podman's isolation
            # table stops that; where there is none, the proxy does.
            *(
                [
                    f"acl local_net dst {f'{PRIVATE_4} {PRIVATE_6}'.replace(',', '')}",
                    "http_access deny local_net",
                ]
                if deny_local
                else []
            ),
            "http_access deny CONNECT !SSL_ports",
            "http_access allow allowed",
            "http_access deny all",
            "cache deny all",
            f"access_log {access_log}",
            *([] if pid_file else ["pid_filename none"]),
            "",
        ]
    )


squid_config = _squid_config


def _device_args(devices: list[HostDevice]) -> list[str]:
    args: list[str] = []
    for d in {d.id: d for d in devices}.values():  # once, however many asked for it
        if d.kind == "gpu" and d.path and d.path.startswith("nvidia"):
            args += ["--device", "nvidia.com/gpu=all"]
        elif d.path:
            args += ["--device", f"{d.path}:{d.path}:rwm"]
    if any(d.kind in ("gpu", "display") for d in devices):
        args += ["--group-add", "keep-groups"]
    return args


def image_of(w: Workload, s: ServiceSpec) -> str | None:
    """What to run: the pinned image if the application has run before, else its tag.
    An image OpsTend built from source runs by its ID: exactly those bytes, from this
    host's own storage (see `opstend.builder.built`)."""
    if s.image_id:
        return s.image_id.removeprefix("sha256:")
    return w.pins.get(s.name) or s.image


# KILL: an init that stays root and runs its services as their own user (s6-overlay,
# supervisord) passes the stop signal on; without it every stop ends in a kill. It reaches
# only processes in the container's own user and PID namespaces.
BASE_CAPABILITIES = ("CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE", "KILL")
# A part that starts containers of its own (`ServiceSpec.nested_containers`): their
# /proc is mounted inside the part's own user and PID namespaces, which needs the paths
# Podman masks. The agent allows exactly this value (`agent_rules`).
NESTED_CONTAINERS = "--security-opt=unmask=/proc/*"
# With AppArmor such a part also needs its own profile, which the Podman module that
# `opstend prepare-containers` writes on every host names (`hostprep.NESTED_MODULE`).
NESTED_START = ["podman", "--module", "opstend-nested.conf", "run"]


def service_args(
    w: Workload,
    s: ServiceSpec,
    bind: str,
    devices: list[HostDevice],
    proxy: bool,
    publish: bool = True,
) -> list[str]:
    name = w.container(s.name)
    args = [
        *(NESTED_START if s.nested_containers else ["podman", "run"]),
        "--detach",
        "--replace",
        "--name",
        name,
        "--label",
        f"opstend.workload={w.id}",
        "--label",
        f"opstend.service={s.name}",
        "--label",
        f"opstend.environment={w.environment}",
        "--network",
        f"{w.network_name}:alias={s.name}",
        *_direct(w),
        "--cap-drop=ALL",
        # Enough for images that start as root and drop to their own user, or keep an init
        # as root (KILL). Inside the user namespace these never touch the host: root there
        # is an unprivileged ID here.
        "--cap-add=" + ",".join([*BASE_CAPABILITIES, *sorted(set(s.capabilities))]),
        UNPRIVILEGED_PORTS,
        "--security-opt=no-new-privileges",
        "--userns=auto",
        f"--cpus={s.cpus}",
        f"--memory={s.memory_mb}m",
        "--pids-limit=1024",
        "--restart=always",  # podman-restart.service brings it back after a reboot
        "--log-opt",
        "max-size=10m",
    ]
    for hostname, address in w.hosts_entries():
        args.append(f"--add-host={hostname}:{address}")
    if s.image_id:
        args.append("--pull=never")  # in no registry: it is on this host, or nothing runs
    if s.nested_containers:
        args.append(NESTED_CONTAINERS)
    if s.read_only:
        args += ["--read-only", "--tmpfs=/tmp:rw,size=64m"]
    for v in s.volumes:
        args += ["--volume", f"opstend-{w.id}-{v.name}:{v.path}:Z"]
    for e in s.env:
        if e.secret and e.name in w.secrets:
            args += ["--secret", f"opstend-{w.id}-{e.name.lower()},type=env,target={e.name}"]
        elif not e.secret and e.value is not None:
            args += ["--env", f"{e.name}={e.value}"]
    for i, f in enumerate(x for x in w.files if x["service"] == s.name):
        args += [
            "--secret",
            f"opstend-{w.id}-file-{s.name}-{i},type=mount,target={f['path']},mode=0444",
        ]
    if proxy:
        proxy_url = "http://egress:3128"
        args += [
            "--env",
            f"HTTP_PROXY={proxy_url}",
            "--env",
            f"HTTPS_PROXY={proxy_url}",
            "--env",
            f"http_proxy={proxy_url}",
            "--env",
            f"https_proxy={proxy_url}",
            "--env",
            "NO_PROXY=localhost,127.0.0.1",
        ]
    if publish:
        for p in s.ports:
            if p.exposure in (Exposure.LAN, Exposure.PUBLIC):
                outside = w.host_port(p.container, p.protocol)
                args += ["--publish", f"{bind}:{outside}:{p.container}/{p.protocol}"]
    if (check := check_command(w, s.name)) is not None:
        # A service without a port is checked with a command in its running container
        # (`manager.command_check`). It is fixed here, with the container: OpsTend only
        # asks Podman to run it (`podman healthcheck run`), never by itself on a timer.
        args += [
            "--health-cmd",
            json.dumps(check),
            "--health-interval=disable",
            f"--health-timeout={CHECK_SECONDS}s",
        ]
    args += _device_args([d for d in devices if d.only_for in (None, s.name)])
    # Ports are checked from outside (a probe container in the workload network), so it
    # does not depend on tools inside the image.
    args.append(image_of(w, s) or f"localhost/opstend-{w.id}-{s.name}:latest")
    if s.command:
        args += s.command
    return args


def check_command(w: Workload, service: str) -> list[str] | None:
    """The command that checks a service without a port, if it has one: the first such
    check of the service (an adapter has at most one per service)."""
    return next(
        (
            [str(a) for a in t["command"]]
            for t in w.tests
            if t.get("service") == service and t.get("command")
        ),
        None,
    )


def one_off_args(
    w: Workload,
    s: ServiceSpec,
    command: list[str],
    name: str,
    *,
    stdin: bool = False,
    env: dict[str, str] | None = None,
    timeout: int | None = None,
    user: str | None = None,
) -> list[str]:
    """A container that runs one command beside a service and is removed afterwards.

    It sees the service's data (same volumes, same user namespace), its settings and
    the application's network, with the same hardening. It publishes nothing. With
    `stdin` it reads what it is given; `env` adds variables, `timeout` makes Podman stop
    it after that many seconds, `user` runs it as that user of the container. What such
    an exchange prints is for the caller alone, so Podman keeps no log of it (by default
    the node's journal would hold a copy).
    """
    running = w.container(s.name)
    full = service_args(w, s, "", [], w.through_proxy(), publish=False)
    # Keep what describes the software's surroundings; drop what makes it a service.
    keep: list[str] = []
    start = full[: full.index("run") + 1]
    options = iter(full[len(start) :])
    image = image_of(w, s) or ""
    for option in options:
        if option == image:
            break
        if option in ("--detach", "--replace") or option.startswith(("--restart", "--userns")):
            continue
        if option.startswith("--health-") and "=" in option:
            continue  # a one-off command is not checked
        if option in ("--name", "--network", "--volume", "--log-opt", "--health-cmd"):
            next(options)
            continue
        if option == "--label":
            value = next(options)
            if value.startswith(("opstend.service=", "opstend.environment=")):
                continue
            keep += [option, value]
            continue
        keep.append(option)
    return [
        *start,
        "--rm",
        "--name",
        name,
        "--network",
        w.network_name,
        *_direct(w),
        f"--userns=container:{running}",
        "--volumes-from",
        running,
        *keep,
        *(["--interactive", "--log-driver=none"] if stdin else []),
        *(x for k, v in sorted((env or {}).items()) for x in ("--env", f"{k}={v}")),
        *(["--timeout", str(timeout)] if timeout else []),
        *([f"--user={user}"] if user else []),
        f"--entrypoint={json.dumps([command[0]])}",
        image,
        *command[1:],
    ]


def _direct(w: Workload) -> list[str]:
    """The network of its ways past the proxy (LDAPS to the Directory), if it has any."""
    return ["--network", w.direct_network] if w.direct_ways() else []


def startup_order(services: list[ServiceSpec]) -> list[ServiceSpec]:
    done: list[ServiceSpec] = []
    pending = list(services)
    while pending:
        ready = [s for s in pending if all(d in {x.name for x in done} for d in s.depends_on)]
        if not ready:
            raise ValueError("services depend on each other in a cycle")
        done += ready
        pending = [s for s in pending if s not in ready]
    return done


def address_request(action: str, address: str) -> str:
    return json.dumps({"action": action, "address": address})


def forwarder_command(w: Workload, s: ServiceSpec, p: PortSpec, bind: str) -> list[str]:
    """The command that starts the forwarder of one published port (see ingress); it
    replaces one there is."""
    port = p.container
    return [
        "podman",
        "run",
        "--detach",
        "--replace",
        "--name",
        ingress.container_name(w.id, port),
        "--label",
        f"opstend.workload={w.id}",
        "--network",
        w.entry_network(),
        "--network",
        w.network_name,
        "--cap-drop=ALL",
        UNPRIVILEGED_PORTS,
        "--security-opt=no-new-privileges",
        "--userns=auto",
        "--read-only",
        "--memory=32m",
        "--restart=always",
        "--publish",
        f"{ingress.endpoint(bind, w.host_port(port))}:{port}/tcp",
        "--secret",
        f"{ingress.config_name(w.id, port)},type=mount,target={ingress.CONFIG_PATH},mode=0444",
        "--health-cmd",
        json.dumps(["busybox", "nc", "-z", "-w", "2", s.name, str(port)]),
        f"--health-interval={ingress.HEALTH_EVERY}",
        '--entrypoint=["haproxy"]',  # Foreground single process, no master CLI socket.
        ingress.IMAGE,
        "-db",
        "-f",
        ingress.CONFIG_PATH,
    ]


def container_names(w: Workload) -> list[str]:
    """Every container of a workload, in the order they have to be started."""
    names = [f"{w.id}-egress"] if w.through_proxy() else []
    names += [w.container(s.name) for s in startup_order(w.services)]
    names += [ingress.container_name(w.id, port.container) for _, port in ingress.ports(w)]
    return names


def volume_owners(w: Workload) -> dict[str, str]:
    """Each data volume and the container whose user namespace its files follow."""
    out: dict[str, str] = {}
    for s in startup_order(w.services):
        for v in s.volumes:
            out.setdefault(f"opstend-{w.id}-{v.name}", w.container(s.name))
    return out


# How a Podman volume is named on the host and where a guest's data is read and written:
# a Proxmox container's volume is reached as `lxc:<unit>/<volume>` (see `volume_ref`).
LXC_PREFIX = "lxc:"


# In a node's feature list: it copies a container's data only while it stands, keeps IDs
# apart and says why a copy failed.
LXC_DATA_FEATURE = "lxc-data"


def read_only_stopped(backend: Any) -> bool:
    """Whether the data of `backend`'s units is readable only while they are stopped: a
    Proxmox container's volumes are not on its server while it runs."""
    return bool(backend.why_not(Can.READ_WHILE_RUNNING, ""))


def bare_volume(w: Workload, volume: str) -> str:
    """`opstend-<id>-<name>` -> `<name>`."""
    prefix = f"opstend-{w.id}-"
    return volume[len(prefix) :] if volume.startswith(prefix) else volume


def volume_ref(backend: Any, w: Workload, volume: str, owner: str) -> str:
    """What the host agent reads or writes for one volume: its Podman name, or for a
    Proxmox container the container and the volume's own name."""
    return str(backend.volume_ref(w, volume, owner))


def _isolate_first(plan: list[Command]) -> list[Command]:
    """Create every network and close it off before the first container starts."""
    start = 1  # after preparing the host
    networks = [c for c in plan[start:] if c.argv[:3] == ["podman", "network", "create"]]
    others = [c for c in plan[start:] if c.argv[:3] != ["podman", "network", "create"]]
    isolate = Command(
        [OPSTEND, "isolate"],
        tr(
            "Close the new networks off from this host and your network; on a Proxmox host its "
            "firewall lets them resolve names"
        ),
    )
    return [*plan[:start], *networks, isolate, *others]


def egress_proxy_plan(w: Workload) -> list[Command]:
    """Store the outbound proxy's configuration and start its container."""
    plan: list[Command] = []
    cfg = f"opstend-{w.id}-egress-config"
    plan.append(
        Command(
            ["podman", "secret", "create", cfg, "-"],
            tr("Store the outbound allowlist"),
            stdin_text=_squid_config(w.network.egress_hosts, w.ways(), pid_file=False),
            undo=["podman", "secret", "rm", cfg],
            check=True,
            creates=cfg,
        )
    )
    plan.append(
        Command(
            [
                "podman",
                "run",
                "--detach",
                "--replace",
                "--name",
                f"{w.id}-egress",
                "--label",
                f"opstend.workload={w.id}",
                "--network",
                f"{w.network_name}:alias=egress",
                "--cap-drop=ALL",
                UNPRIVILEGED_PORTS,
                # Squid's own user from the start, with no capability: Podman 4.3 (Debian 12)
                # gives the output of a container to the user it starts as, and squid
                # could not open root's (#924). Its pid file would be in root's /run.
                "--user=proxy",
                "--security-opt=no-new-privileges",
                "--userns=auto",
                f"--ulimit=nofile={PROXY_FILES}:{PROXY_FILES}",
                "--memory=128m",
                "--restart=always",
                # The image declares both as volumes: without this every proxy, that of an
                # image build too, leaves two volumes without a name behind (#1218). The mode
                # is said because Podman 5 gives them to root, and squid could not write.
                *(f"--tmpfs={folder}:rw,size=8m,mode=1777" for folder in PROXY_FOLDERS),
                # The proxy looks up the names it is asked for: the Directory's, too.
                *(f"--add-host={h}:{a}" for h, a in w.hosts_entries()),
                "--secret",
                f"{cfg},type=mount,target=/etc/squid/squid.conf,mode=0444",
                EGRESS_PROXY_IMAGE,
            ],
            trn(
                "Start the outbound proxy for {count} allowed host",
                "Start the outbound proxy for {count} allowed hosts",
                count=len(w.network.egress_hosts),
            ),
            undo=["podman", "rm", "-f", f"{w.id}-egress"],
        )
    )
    return plan


def _ufw(w: Workload, action: str, said: str) -> Command:
    """What a ufw lets through for `w` (`workloads.app_rules`), noted or forgotten."""
    request: dict[str, object] = {"action": action, "workload": w.id}
    if action == "allow" and w.opens:
        request |= {"release": w.opens.ports, "out": w.opens.out}
    return Command(
        [OPSTEND, "guest-forward"], said, stdin_text=json.dumps(request), check=action == "allow"
    )


def widen_steps(host: Host | None) -> list[Command]:
    """The steps that widen a too small range of user ids before an application is set up
    on `host`; each names the old range and the new one."""
    if host is None or host.facts is None:
        return []
    return [
        Command(
            [OPSTEND, "id-range-widen"],
            tr(
                "Widen the user ids for application containers in /etc/{file} on {host} "
                "from {old} to {new}",
                file=name,
                host=host.name,
                old=f"{first}\u2013{first + old - 1}",
                new=f"{first}\u2013{first + new - 1}",
            ),
            stdin_text=json.dumps({name: [first, old, new]}),
        )
        for name, (first, old, new) in sorted((host.facts.id_widening or {}).items())
    ]


def podman_plan(
    w: Workload,
    bind: str,
    devices: list[HostDevice],
    peers: dict[str, Workload] | None = None,
    start: bool = True,
    restart: str = "always",
    dns: Sequence[str] = (),
) -> list[Command]:
    """Commands that create the workload. Each command lists how to undo it.

    With ``start=False`` containers are only created (to prepare a move), and the
    workload's fixed address is left where it is. ``restart="no"``: the containers do
    not start with their machine (an application a person stopped). ``dns``: the servers
    Podman's DNS of each new network forwards other names to, on a host that asks the
    Directory first (`directory_resolver.container_dns`); empty: the host's.
    """
    peers = peers or {}
    upstream = [x for s in dns for x in ("--dns", s)]
    plan: list[Command] = [
        Command(
            [OPSTEND, "prepare-containers"],
            tr("Prepare the host for isolated containers"),
            check=True,
        )
    ]
    if w.address and start:
        plan.append(
            Command(
                [OPSTEND, "service-address"],
                tr("Take over the fixed address {address}", address=w.address),
                stdin_text=address_request("add", w.address),
                undo=[OPSTEND, "service-address"],
                undo_stdin=address_request("remove", w.address),
            )
        )
    internal = Egress(w.network.egress) != Egress.INTERNET
    net = ["podman", "network", "create", "--label", f"opstend.workload={w.id}"]
    if w.network.lan and not internal:
        net += ["--label", "opstend.lan=yes"]
    # Internal networks have no route out; bridge networks are isolated from each other.
    net += ["--internal"] if internal else ["--opt", "isolate=true"]
    plan.append(
        Command(
            [*net, *upstream, w.network_name],
            tr("Create the isolated network"),
            undo=["podman", "network", "rm", w.network_name],
            check=False,
        )
    )
    proxy = w.through_proxy()
    if proxy:
        plan.extend(egress_proxy_plan(w))
        out_net = f"{w.network_name}-out"
        plan.append(
            Command(
                [
                    "podman",
                    "network",
                    "create",
                    "--label",
                    f"opstend.workload={w.id}",
                    "--opt",
                    "isolate=true",
                    *upstream,
                    out_net,
                ],
                tr("Create the proxy's way out"),
                undo=["podman", "network", "rm", out_net],
                check=False,
            )
        )
        plan.append(
            Command(
                ["podman", "network", "connect", out_net, f"{w.id}-egress"],
                tr("Let only the proxy reach the internet"),
                check=False,
            )
        )
    if w.direct_ways():
        plan.append(
            Command(
                [
                    "podman", "network", "create", "--label", f"opstend.workload={w.id}",
                    "--label", "opstend.ways=yes", "--opt", "isolate=true", *upstream,
                    w.direct_network,
                ],
                tr("Create the way to the Directory, closed to everything else"),
                undo=["podman", "network", "rm", w.direct_network],
                check=False,
            )
        )  # fmt: skip
    for s in w.services:
        for v in s.volumes:
            vol = f"opstend-{w.id}-{v.name}"
            plan.append(
                Command(
                    [
                        "podman",
                        "volume",
                        "create",
                        "--label",
                        f"opstend.workload={w.id}",
                        vol,
                    ],
                    tr("Create data volume {name}", name=v.name),
                    volume=vol,
                )
            )
    as_hash = hashed.variables(w)
    for env, secret_id in sorted(w.secrets.items()):
        name = f"opstend-{w.id}-{env.lower()}"
        plan.append(
            Command(
                ["podman", "secret", "create", name, "-"],
                tr("Store secret {name}", name=env),
                stdin_secret=secret_id,
                stdin_hashed=env in as_hash,
                undo=["podman", "secret", "rm", name],
                creates=name,
            )
        )
    for s in w.services:
        for i, f in enumerate(x for x in w.files if x["service"] == s.name):
            name = f"opstend-{w.id}-file-{s.name}-{i}"
            plan.append(
                Command(
                    ["podman", "secret", "create", name, "-"],
                    tr("Write {path}", path=f["path"]),
                    stdin_text=f["content"],
                    undo=["podman", "secret", "rm", name],
                    creates=name,
                )
            )
    for s in startup_order(w.services):
        if (image := image_of(w, s)) and not s.image_id:
            plan.append(
                Command(
                    ["podman", "pull", "--quiet", image],
                    tr("Download {image}", image=image),
                    stoppable=True,
                )
            )
        plan.append(
            Command(
                service_args(w, s, bind, devices, proxy, publish=not internal),
                tr("Start {service}", service=s.name),
                undo=["podman", "rm", "-f", w.container(s.name)],
            )
        )
    forwarders = ingress.ports(w)
    if forwarders:
        in_net = w.entry_network()
        # A service that gives other workloads a key is reached under the host's
        # firewall rules. Podman's bridge isolation would block that path.
        how = (
            ["--label", "opstend.published=yes"]
            if w.hands_out_keys()
            else ["--opt", "isolate=true"]
        )
        plan.append(
            Command(
                [
                    "podman",
                    "network",
                    "create",
                    "--label",
                    f"opstend.workload={w.id}",
                    *how,
                    *upstream,
                    in_net,
                ],
                tr("Create the entry network"),
                undo=["podman", "network", "rm", in_net],
                check=False,
            )
        )
    for s, p in forwarders:
        port = p.container
        name = ingress.container_name(w.id, port)
        cfg = ingress.config_name(w.id, port)
        plan.append(
            Command(
                ["podman", "secret", "create", cfg, "-"],
                tr("Configure the TCP forwarder for {service}", service=s.name),
                stdin_text=ingress.config(s.name, port, proxy=p.proxy_protocol),
                undo=["podman", "secret", "rm", cfg],
                creates=cfg,
            )
        )
        plan.append(
            Command(
                forwarder_command(w, s, p, bind),
                tr("Open port {port} for {service}", port=port, service=s.name),
                undo=["podman", "rm", "-f", "--time", "0", name],
            )
        )
    for c in w.connections:
        link = f"opstend-link-{w.id}-{c.to_workload}"
        plan.append(
            Command(
                [
                    "podman",
                    "network",
                    "create",
                    "--internal",
                    "--label",
                    f"opstend.workload={w.id}",
                    *upstream,
                    link,
                ],
                tr("Create the path to {target}", target=f"{c.to_workload}/{c.to_service}"),
                undo=["podman", "network", "rm", link],
                check=False,
            )
        )
        target = peers.get(c.to_workload)
        target_container = (
            target.container(c.to_service) if target else f"{c.to_workload}-{c.to_service}"
        )
        plan.append(
            Command(
                [
                    "podman",
                    "network",
                    "connect",
                    "--alias",
                    f"{c.to_workload}-{c.to_service}",
                    link,
                    target_container,
                ],
                tr("Attach {target} to the path", target=c.to_service),
                check=False,
            )
        )
        for s in w.services:
            plan.append(
                Command(
                    ["podman", "network", "connect", link, w.container(s.name)],
                    tr("Attach {service} to the path", service=s.name),
                    check=False,
                )
            )
    plan = _isolate_first(plan)
    if w.opens:  # the networks are there, and no container asks its way yet
        at = next(i for i, c in enumerate(plan) if c.argv == [OPSTEND, "isolate"]) + 1
        plan.insert(at, _ufw(w, "allow", tr("Let the firewall of this host through")))
    for command in plan:
        if command.argv[:3] != ["podman", "run", "--detach"]:
            continue
        if not start:
            command.argv = ["podman", "create", *command.argv[3:]]
        command.argv = [f"--restart={restart}" if a == "--restart=always" else a
                        for a in command.argv]  # fmt: skip
    return _data_follows(w, _images_first(plan), start)


def _images_first(plan: list[Command]) -> list[Command]:
    """Every image is downloaded before the first container is replaced: nothing waits for
    a download while a part of the application is down, and one that fails changes nothing."""
    pulls = [c for c in plan if c.argv[:2] == ["podman", "pull"]]
    rest = [c for c in plan if c.argv[:2] != ["podman", "pull"]]
    first = next((i for i, c in enumerate(rest) if "--name" in c.argv), len(rest))
    return [*rest[:first], *pulls, *rest[first:]]


def owned_volumes(w: Workload) -> dict[str, list[str]]:
    """The volumes whose files follow each container (`volume_owners`), by container."""
    out: dict[str, list[str]] = {}
    for volume, container in volume_owners(w).items():
        out.setdefault(container, []).append(volume)
    return out


def volume_owner_request(action: str, container: str, volumes: list[str]) -> str:
    return json.dumps({"action": action, "container": container, "volumes": volumes})


def _data_follows(w: Workload, plan: list[Command], start: bool) -> list[Command]:
    """A container whose volumes keep its data is created, then its data is given to the
    range Podman chose for it (`volume_owner`), and only then started: Podman may give a
    container made again another range than before."""
    owned = owned_volumes(w)
    out: list[Command] = []
    for command in plan:
        argv = command.argv
        run = argv.index("run") if "run" in argv[:4] else -1
        container = argv[argv.index("--name") + 1] if "--name" in argv else ""
        if container not in owned or (run < 0 and "create" not in argv[:4]):
            out.append(command)
            continue
        # `--replace` removes the container there is: its range is noted first, where
        # nothing is recorded yet (a volume of an older OpsTend), and its data closed.
        out.append(_close_data(w, container, owned[container]))
        if run >= 0:  # `podman run --detach`: create it, then start it below
            command.argv = [*argv[:run], "create", *argv[run + 2 :]]
            command.describe = tr("Create {service}", service=_service_of(w, container))
        out.append(command)
        out.append(
            Command(
                [OPSTEND, "volume-owner"],
                tr(
                    "Give the data of {service} to its container", service=_service_of(w, container)
                ),
                stdin_text=volume_owner_request("follow", container, owned[container]),
            )
        )
        if run >= 0 and start:
            out.append(
                Command(
                    ["podman", "start", container],
                    tr("Start {service}", service=_service_of(w, container)),
                    undo=["podman", "stop", "--time", "30", container],
                )
            )
    return out


def _note_owner(w: Workload, container: str, volumes: list[str]) -> Command:
    """Before a container goes: record the range its volumes follow, if nothing is
    recorded yet. Without the container, or when it fails, nothing is lost: making the
    container again then says that the range is unknown (`volume_owner.follow`)."""
    return Command(
        [OPSTEND, "volume-owner"],
        tr("Note who owns the data of {service}", service=_service_of(w, container)),
        stdin_text=volume_owner_request("remember", container, volumes),
        check=False,
    )


def _close_data(w: Workload, container: str, volumes: list[str]) -> Command:
    """Before a container is made: note its range, then close its volumes to every
    container until `follow` gave them to the new one (`volume_owner.close`), so that a
    start in between (a reboot, `--restart=always`) cannot write beside half-moved data.
    If the plan fails before anything moved, they open again as they were."""
    return Command(
        [OPSTEND, "volume-owner"],
        tr(
            "Close the data of {service} until its container is ready",
            service=_service_of(w, container),
        ),
        stdin_text=volume_owner_request("prepare", container, volumes),
        undo=[OPSTEND, "volume-owner"],
        undo_stdin=volume_owner_request("open", container, volumes),
    )


def _service_of(w: Workload, container: str) -> str:
    return next((s.name for s in w.services if w.container(s.name) == container), container)


def removal_plan(w: Workload, purge_data: bool = False) -> list[Command]:
    # Before a container goes, the range its volumes' files follow is recorded where no
    # record is yet (`volume_owner.remember`): the container made again needs it.
    plan = (
        []
        if purge_data
        else [_note_owner(w, container, volumes) for container, volumes in owned_volumes(w).items()]
    )
    plan += [
        Command(
            ["podman", "rm", "-f", "--time", "10", "--depend", w.container(s.name)],
            tr("Remove {service}", service=s.name),
            check=False,
        )
        for s in w.services
    ]
    plan.append(
        Command(
            ["podman", "rm", "-f", f"{w.id}-egress"], tr("Remove the outbound proxy"), check=False
        )
    )
    for s in w.services:
        for p in s.ports:
            plan.append(
                Command(
                    ["podman", "rm", "-f", "--time", "5", f"{w.id}-in-{p.container}"],
                    tr("Close port {port}", port=p.container),
                    check=False,
                )
            )
    plan.append(
        Command(
            ["podman", "network", "rm", "-f", f"{w.network_name}-in"],
            tr("Remove the entry network"),
            check=False,
        )
    )
    if w.hands_out_keys():
        plan.append(
            Command(
                ["podman", "network", "rm", "-f", w.entry_network()],
                tr("Remove the entry network"),
                check=False,
            )
        )
    # A path to another application holds that one's containers too, and `network rm -f`
    # would remove them: they leave it, then it goes if it is empty.
    links: dict[str, list[Connection]] = {}
    for c in w.connections:
        links.setdefault(c.to_workload, []).append(c)
    for target, paths in links.items():
        link = f"opstend-link-{w.id}-{target}"
        said = tr("Remove the path to {target}", target=target)
        plan += [
            Command(
                ["podman", "network", "disconnect", "-f", link, f"{target}-{c.to_service}"],
                said,
                check=False,
            )
            for c in paths
        ]
        plan.append(Command(["podman", "network", "rm", link], said, check=False))
    plan.append(
        Command(
            ["podman", "network", "rm", "-f", f"{w.network_name}-out"],
            tr("Remove the proxy's way out"),
            check=False,
        )
    )
    plan.append(
        Command(
            ["podman", "network", "rm", "-f", w.direct_network],
            tr("Remove the way to the Directory"),
            check=False,
        )
    )
    plan.append(
        Command(
            ["podman", "network", "rm", "-f", w.network_name],
            tr("Remove the isolated network"),
            check=False,
        )
    )
    if w.opens:
        plan.append(_ufw(w, "revoke", tr("Close what the firewall of this host let through")))
    plan.append(Command([OPSTEND, "isolate"], tr("Update the host firewall"), check=False))
    for env in w.secrets:
        plan.append(
            Command(
                ["podman", "secret", "rm", f"opstend-{w.id}-{env.lower()}"],
                tr("Remove secret {name}", name=env),
                check=False,
            )
        )
    # The proxy's allowlist and the configuration files, which are secrets too.
    files = [
        f"opstend-{w.id}-file-{s.name}-{i}"
        for s in w.services
        for i, _f in enumerate(x for x in w.files if x["service"] == s.name)
    ]
    if w.through_proxy():
        files.append(f"opstend-{w.id}-egress-config")
    files.extend(ingress.config_name(w.id, port.container) for _, port in ingress.ports(w))
    for name in files:
        plan.append(
            Command(
                ["podman", "secret", "rm", name],
                tr("Remove secret {name}", name=name.removeprefix(f"opstend-{w.id}-")),
                check=False,
            )
        )
    if w.address:
        plan.append(
            Command(
                [OPSTEND, "service-address"],
                tr("Release the fixed address {address}", address=w.address),
                stdin_text=address_request("remove", w.address),
                check=False,
            )
        )
    if purge_data:
        for s in w.services:
            for v in s.volumes:
                plan.append(
                    Command(
                        ["podman", "volume", "rm", "-f", f"opstend-{w.id}-{v.name}"],
                        tr("Delete data volume {name}", name=v.name),
                        check=False,
                        volume=f"opstend-{w.id}-{v.name}",
                        own_of=w.id if w.never_held_data or w.kept_volumes else None,
                    )
                )
        # What the host knew of the owners of the deleted volumes goes with them.
        for container, volumes in owned_volumes(w).items():
            plan.append(
                Command(
                    [OPSTEND, "volume-owner"],
                    tr("Forget who owned the data of {service}", service=_service_of(w, container)),
                    stdin_text=volume_owner_request("forget", container, volumes),
                    check=False,
                )
            )
    return plan


def public_address(address: str) -> bool:
    """Whether anybody on the internet can send packets to this address."""
    try:
        return ipaddress.ip_address(address.split("/")[0]).is_global
    except ValueError:
        return False  # a name: where it points is not known here


def _reachable(w: Workload, published: list[str], beside: bool = False) -> tuple[bool, str]:
    """Who reaches the application, as a fact: `published` are the host names the
    public entry serves for it now; `beside`: its port is open beside the entry although it
    should not be.
    """
    level = w.exposure()
    if w.listen_all:
        return False, tr(
            "This is the public entry: its ports 80 and 443 are open to every network this "
            "host is in, including the internet if your router forwards them."
        )
    if published:
        names = ", ".join(published)
        if level == Exposure.PUBLIC and not beside:
            return False, tr(
                "Reachable through the public entry under {names}. Its port is open to the "
                "entry only.",
                names=names,
            )
        return False, tr(
            "Reachable through the public entry under {names}, and from the local network.",
            names=names,
        )
    if level == Exposure.PUBLIC:
        return True, tr(
            "Meant for the internet, but nothing is published: reachable from the local "
            "network only."
        )
    if level == Exposure.LAN:
        return True, tr("Reachable from the local network.")
    return True, tr("Reachable only by OpsTend.")


def _allowed_only(hosts: list[str]) -> str:
    if not hosts:
        return tr("No host on the internet can be reached until one is allowed.")
    return tr("Internet only for: {hosts}", hosts=", ".join(hosts))


def isolation_summary(
    w: Workload,
    host_address: str | None = None,
    published: list[str] | None = None,
    beside: bool = False,
) -> list[dict[str, Any]]:
    """Plain statements the UI shows before deployment (`_reachable`)."""
    reach_ok, reach_text = _reachable(w, published or [], beside)
    egress = Egress(w.network.egress)
    lan = w.network.lan and egress == Egress.INTERNET
    lines = [
        {
            "ok": not lan,
            "text": tr(
                "May reach devices in your local network. This host's own services stay closed."
            )
            if lan
            else tr("Cannot reach this host or your local network, even if it is taken over."),
        },
        {"ok": True, "text": tr("Runs in its own network; other workloads cannot reach it.")},
        {
            "ok": egress == Egress.NONE
            or (egress == Egress.ALLOWLIST and not w.network.egress_hosts),
            "text": tr("No internet access.")
            if egress == Egress.NONE
            else (
                _allowed_only(w.network.egress_hosts)
                if egress == Egress.ALLOWLIST
                else tr("Full internet access.")
            ),
        },
        {"ok": reach_ok, "text": reach_text},
        *(
            {
                "ok": True,
                "text": tr(
                    "May also reach the service it uses at {address} on port {port}, and nothing else there.",
                    address=address,
                    port=port,
                ),
            }
            for address, port in w.ways()
        ),
        *(
            {"ok": False, "text": scope_text(x.scope)}
            for x in w.wiring
            if x.scope not in (None, SCOPES[0])
        ),
        {
            "ok": True,
            "text": tr(
                "Containers run in their own user namespace (root inside is an unprivileged user on the host), without network or system privileges and with resource limits."
            ),
        },
        *(
            {
                "ok": False,
                "text": tr(
                    "{service} starts containers of its own, inside its container and its user namespace.",
                    service=s.name,
                ),
            }
            for s in w.services
            if s.nested_containers
        ),
    ]
    if (
        w.exposure() != Exposure.INTERNAL
        and not w.listen_all
        and host_address
        and public_address(w.bind(host_address))
    ):
        # On a rented server there is no "local network" in front of the port.
        lines.append(
            {
                "ok": False,
                "text": tr(
                    "{address} is a public address: ports offered to the local network are reachable from the internet here. Use a firewall of your provider, or a VPN address.",
                    address=w.bind(host_address),
                ),
            }
        )
    for c in w.connections:
        lines.append(
            {
                "ok": True,
                "text": tr(
                    "May reach {target} on port {port}: {reason}",
                    target=f"{c.to_workload}/{c.to_service}",
                    port=c.port,
                    reason=(
                        tr("it serves that application under its host name")
                        if c.reason == ENTRY_LINK
                        else c.reason or "–"
                    ),
                ),
            }
        )
    for d in w.devices:
        lines.append(
            {
                "ok": False,
                "text": tr(
                    "Gets direct access to a {kind} device: {reason}",
                    kind=d.kind,
                    reason=d.reason or "–",
                ),
            }
        )
    if w.expires_at:
        lines.append(
            {
                "ok": True,
                "text": tr(
                    "Sandbox: removed automatically at {time}",
                    time=w.expires_at.strftime("%Y-%m-%d %H:%M"),
                ),
            }
        )
    return lines
