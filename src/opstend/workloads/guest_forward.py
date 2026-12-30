"""The ports of an application that runs in a guest of its own stay on its host.

An application in a Proxmox container or a VM has an address of its own. Its old address and
ports (the host's) keep working, and the public entry reaches it as before, because the host
passes each published port on to the guest: a small forwarder (the one of `ingress`, under the
same name `<id>-in-<port>`, so that its checks and the entry's probes work unchanged), on a
network that may reach the LAN, with the guest's address in its configuration.
"""

from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass

from opstend.i18n import tr
from opstend.workloads import ingress, isolation
from opstend.workloads.models import Workload
from opstend.workloads.plan import OPSTEND, UNPRIVILEGED_PORTS, Command


@dataclass(frozen=True)
class Way:
    """One published port and where it goes."""

    service: str
    port: int  # the port of the service (and the forwarder's own)
    address: str  # the guest
    target_port: int  # where the guest listens (the same, for a container of its own)
    callers: bool = False  # the public entry's TLS port: its forwarder says who asks


def ways_for(w: Workload, addresses: dict[str, str], inside_ports: bool = False) -> list[Way]:
    """The ways of `w`. `addresses` gives each service's guest address; for a VM
    (`inside_ports`) the guest publishes the ports as the host did (`Workload.host_port`),
    for a container of its own the service listens on its own port."""
    out = []
    for service, port in ingress.ports(w):
        address = addresses.get(service.name) or addresses.get("*", "")
        if not address:
            raise ValueError(tr("The address of {service} is not known.", service=service.name))
        ipaddress.ip_address(address)
        target = w.host_port(port.container) if inside_ports else port.container
        out.append(Way(service.name, port.container, address, target))
    return out


def network_name(w: Workload) -> str:
    """The network of the forwarders to guests: one of its own, not the isolated entry
    network of a Podman application (Podman's isolation would keep the forwarder from the
    guest as well)."""
    return f"{w.network_name}-gin"


def network_name_of(workload_id: str) -> str:
    """`network_name` of an application that is not stored any more."""
    return f"opstend-wl-{workload_id}-gin"


def reach_label(ways: list[tuple[str, int]]) -> str:
    """What the forwarders' network says it may reach (`isolation.REACH_LABEL`)."""
    return ",".join(f"{address}/{port}" for address, port in ways)


# Marks a network that a forwarder of this application joins beside its own: the path to a
# public entry on the same server (#1023).
LINK_LABEL = "opstend.link-to"


def links_command(w: Workload) -> list[str]:
    """The networks that say a forwarder of `w` belongs in them."""
    wanted = f"label={LINK_LABEL}={w.id}"
    return ["podman", "network", "ls", "--filter", wanted, "--format", "{{.Name}}"]


def subnets_command(network: str) -> list[str]:
    """The address ranges of a network, one after another."""
    shown = "{{range .Subnets}}{{.Subnet}} {{end}}"
    return ["podman", "network", "inspect", "--format", shown, network]


def drop_commands(workload_id: str, ports: list[int], keep_units: bool) -> list[list[str]]:
    """Take the forwarders of these ports and their network away, also of an application
    that is not stored any more. `keep_units`: what carries these names now is the
    application's own (it moved to Podman on this host); only the network goes."""
    out = []
    for port in [] if keep_units else ports:
        name = ingress.container_name(workload_id, port)
        out.append(["podman", "rm", "-f", "--time", "0", name])
        out.append(["podman", "secret", "rm", ingress.config_name(workload_id, port)])
    out.append(["podman", "network", "rm", "-f", network_name_of(workload_id)])
    # The host's rules still let that network's subnet to the guest; another may get it.
    out.append([OPSTEND, "isolate"])
    return out


def look_command(w: Workload) -> list[str]:
    """What the forwarders' network says it may reach."""
    said = '{{index .Labels "' + isolation.REACH_LABEL + '"}}'
    return ["podman", "network", "inspect", "--format", said, network_name(w)]


@dataclass(frozen=True)
class Passed:
    """What the public entry needs of one port of an application with internet access,
    whose ports are otherwise at its own address only."""

    publish: bool = False  # an entry on another host: the server listens for it
    sources: tuple[str, ...] = ()  # who the forwarder lets in there, nobody else
    beside: bool = False  # an entry on the server itself: it shares a network with it


def forwarder_command(
    w: Workload,
    way: Way,
    bind: str,
    dns: tuple[str, ...] = (),
    links: tuple[str, ...] = (),
    publish: bool = True,
) -> list[str]:
    """Like `plan.forwarder_command`, without the workload's own network (it has none on
    this host) and with the check aimed at the guest."""
    name = ingress.container_name(w.id, way.port)
    return [
        "podman", "run", "--detach", "--replace",
        "--name", name,
        "--label", f"opstend.workload={w.id}",
        "--network", network_name(w),  # first: the way to the guest is the default route
        *(x for n in links for x in ("--network", n)),
        *(x for s in dns for x in ("--dns", s)),
        "--cap-drop=ALL",
        UNPRIVILEGED_PORTS,
        "--security-opt=no-new-privileges",
        "--userns=auto",
        "--read-only",
        "--memory=32m",
        "--restart=always",
        *(("--publish", f"{ingress.endpoint(bind, w.host_port(way.port))}:{way.port}/tcp")
          if publish else ()),
        "--secret",
        f"{ingress.config_name(w.id, way.port)},type=mount,target={ingress.CONFIG_PATH},mode=0444",
        "--health-cmd",
        json.dumps(["busybox", "nc", "-z", "-w", "2", way.address, str(way.target_port)]),
        f"--health-interval={ingress.HEALTH_EVERY}",
        '--entrypoint=["haproxy"]',
        ingress.IMAGE,
        "-db", "-f", ingress.CONFIG_PATH,
    ]  # fmt: skip


def _network_create(
    w: Workload, dns: tuple[str, ...], ways: list[tuple[str, int]], name: str = ""
) -> list[str]:
    """The entry network, marked as the application's, with the only places inside the
    local network it may reach (`isolation.REACH_LABEL`)."""
    servers = [x for s in dns for x in ("--dns", s)]
    label = f"opstend.workload={w.id}"
    reach = reach_label(ways)
    return [
        "podman", "network", "create", "--label", label,
        "--label", f"{isolation.REACH_LABEL}={reach}", *servers, name or network_name(w),
    ]  # fmt: skip


def unknown_entry() -> str:
    return tr(
        "No IPv4 address of the entry is known, so its server cannot be let in and "
        "nothing is opened."
    )


def forward_plan(
    w: Workload,
    bind: str,
    ways: list[Way],
    dns: tuple[str, ...] = (),
    links: tuple[str, ...] = (),
    passed: dict[int, Passed] | None = None,
) -> list[Command]:
    """What the host runs to pass the ports on: the entry network, then per port its
    configuration and its forwarder. Safe to run again (it replaces what is there)."""
    if not ways:
        return []
    steps = [
        Command(
            ["podman", "pull", "--quiet", ingress.IMAGE],
            tr("Download {image}", image=ingress.IMAGE),
            stoppable=True,
        ),
        # An earlier network cannot be changed, and it may lack the way to the guest.
        Command(
            ["podman", "network", "rm", "-f", network_name(w)],
            tr("Remove the isolated network"),
            check=False,
        ),
        Command(
            _network_create(w, dns, [(x.address, x.target_port) for x in ways]),
            tr("Create the entry network"),
        ),
        Command([OPSTEND, "isolate"], tr("Update the host firewall")),
    ]
    for way in ways:
        only = None if passed is None else passed[way.port]
        if only and only.publish and not only.sources:
            raise ValueError(unknown_entry())  # never a port without a list of who may
        sources = only.sources if only and only.publish else ()
        publish = only is None or only.publish
        cfg = ingress.config_name(w.id, way.port)
        steps.append(
            Command(["podman", "secret", "rm", cfg], tr("Replace the configuration"), check=False)
        )
        steps.append(
            Command(
                ["podman", "secret", "create", cfg, "-"],
                tr("Configure the TCP forwarder for {service}", service=way.service),
                stdin_text=ingress.config(
                    way.service,
                    way.port,
                    way.address,
                    way.target_port,
                    sources=sources,
                    callers=way.callers,
                ),
                creates=cfg,
            )
        )
        steps.append(
            Command(
                forwarder_command(w, way, bind, dns, links, publish),
                tr("Open port {port} for {service}", port=way.port, service=way.service),
                undo=["podman", "rm", "-f", "--time", "0", ingress.container_name(w.id, way.port)],
            )
        )
    return steps


def removal_plan(w: Workload) -> list[Command]:
    """Take the forwarders and their network away (what `plan.removal_plan` does for the
    ones of a Podman application)."""
    steps: list[Command] = []
    for _, port in ingress.offered(w):  # also those made for a publication
        steps.append(
            Command(
                ["podman", "rm", "-f", "--time", "0", ingress.container_name(w.id, port.container)],
                tr("Close port {port}", port=port.container),
                check=False,
            )
        )
        steps.append(
            Command(
                ["podman", "secret", "rm", ingress.config_name(w.id, port.container)],
                tr("Remove the configuration"),
                check=False,
            )
        )
    steps.append(
        Command(
            ["podman", "network", "rm", "-f", network_name(w)],
            tr("Remove the entry network"),
            check=False,
        )
    )
    # As in `drop_commands`: the host's rules still name that network.
    steps.append(Command([OPSTEND, "isolate"], tr("Update the host firewall"), check=False))
    return steps


def knock_plan(w: Workload, address: str, port: int, dns: tuple[str, ...] = ()) -> list[list[str]]:
    """The host talks to `address` once, so that its neighbour table says who answered.
    From a network of its own: the forwarders' stays as it is while they serve."""
    net = f"{network_name(w)}-knock"
    return [
        _network_create(w, dns, [(address, port)], net),
        [OPSTEND, "isolate"],
        ["podman", "pull", "--quiet", ingress.IMAGE],
        ["podman", "run", "--rm", "--network", net, "--cap-drop=ALL",
         "--security-opt=no-new-privileges", "--userns=auto", "--read-only",
         "--entrypoint", "busybox", ingress.IMAGE, "nc", "-z", "-w", "2", address, str(port)],
        ["podman", "network", "rm", "-f", net],
    ]  # fmt: skip


def close_plan(w: Workload, port: int) -> list[list[str]]:
    """Take away the forwarder of one port."""
    return [
        ["podman", "rm", "-f", "--time", "0", ingress.container_name(w.id, port)],
        ["podman", "secret", "rm", ingress.config_name(w.id, port)],
    ]


OPEN_IN_UFW = "ufw"  # among the names of `held_by`: what ufw lets through for it


def held_by(w: Workload, host_id: str, own_units: bool) -> frozenset[str]:
    """What passes the ports of `w` on carries the same names wherever `w` runs. The names
    that are its own on this host now, so that removing another copy of it there leaves
    them. `own_units`: with Podman, whose forwarders are in a network of another name."""
    passed = (w.guest or {}).get("forwarded") or {}
    if passed.get("way") == "host":
        return frozenset()  # libvirt: no container passes them on
    if (passed.get("host") if w.guest else w.host_id) != host_id:
        return frozenset()
    names = {OPEN_IN_UFW}  # what a person let through is asked for by the application
    for _, port in ingress.offered(w):
        names |= {ingress.container_name(w.id, port.container)}
        names |= {ingress.config_name(w.id, port.container)}
    if w.guest or not own_units:
        names.add(network_name(w))
    return frozenset(names)


def leaves(cmd: Command, held: frozenset[str]) -> bool:
    """Whether this step of a removal would take something of `held_by`. A forwarder of the
    copy that goes, where there still is one, goes with the network it is in."""
    if cmd.argv[:2] == [OPSTEND, "guest-forward"]:
        return OPEN_IN_UFW in held and json.loads(cmd.stdin_text or "{}")["action"] == "revoke"
    return cmd.argv[0] == "podman" and "rm" in cmd.argv[1:3] and cmd.argv[-1] in held


def drop_network(w: Workload) -> list[list[str]]:
    """Take the forwarders' network away, and what the host's rules say of it."""
    return [["podman", "network", "rm", "-f", network_name(w)], [OPSTEND, "isolate"]]
