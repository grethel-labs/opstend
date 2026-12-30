"""Generate and check the TCP entry of a sealed workload."""

from __future__ import annotations

import ipaddress
import re
import shutil
import socket
import subprocess

from pydantic import Field, IPvAnyAddress

from opstend.core.models import Model
from opstend.deploy.spec import Exposure, PortSpec, ServiceSpec
from opstend.i18n import tr
from opstend.workloads.backends import TOLD
from opstend.workloads.models import ID, Egress, Workload

IMAGE = "docker.io/library/haproxy:3.2.28-alpine"
CONFIG_PATH = "/usr/local/etc/haproxy/haproxy.cfg"
# How often Podman checks that the forwarder reaches its service. Without an interval
# the status stayed "starting" after every restart of the container; with it, `podman
# ps` shows the truth within a minute. (Podman built without systemd, as on Alpine,
# does not schedule it; `probe` still runs the check itself.)
HEALTH_EVERY = "60s"

# A node knows the `proxy_protocol` key of a port (see `workloads.holdback`).
PROXY_FEATURE = "port-proxy-protocol"


def ports(w: Workload) -> list[tuple[ServiceSpec, PortSpec]]:
    if Egress(w.network.egress) == Egress.INTERNET:
        return []
    return offered(w)


def offered(w: Workload) -> list[tuple[ServiceSpec, PortSpec]]:
    """The TCP ports meant to be reached from outside, whatever the way out is."""
    return [
        (service, port)
        for service in w.services
        for port in service.ports
        if port.exposure in (Exposure.LAN, Exposure.PUBLIC) and port.protocol == "tcp"
    ]


def container_name(workload: str, port: int) -> str:
    return f"{workload}-in-{port}"


# A forwarder takes no new connection once it is told to stop, and waits for those there are.
# They end anyway: the application behind it stops as well. The public entry keeps its
# connections open, so a longer time would be waited for in full, with the port closed.
STOP_S = 5


def is_forwarder(name: str) -> bool:
    return _FORWARDER.fullmatch(name) is not None


def config_name(workload: str, port: int) -> str:
    return f"opstend-{container_name(workload, port)}-config"


def config(
    service: str,
    port: int,
    address: str = "",
    target_port: int = 0,
    proxy: str | None = None,
    bind: str = "",
    sources: tuple[str, ...] = (),
    callers: bool = False,
) -> str:
    """The forwarder's configuration. It names the service and resolves it again when the
    service is made anew; for a service in a guest of its own, `address` is where the guest
    is (an address, never a name) and `target_port` the port it listens on there. A
    forwarder in its host's own network listens on `bind` only ("address:port"). With
    `sources`, a connection from any other address is closed at once.

    `callers`: what listens there is the entry's TLS port, which may take the client's address
    ahead of the bytes. haproxy itself finds out whether it does: plain HTTP sent to a TLS
    port behind that header is answered (400) only where the header was understood. Where it
    is not (an earlier version set Caddy up), the way without it is used, so the names go on
    answering. A refusal comes at once and changes the way within two seconds; a slow answer
    has ten seconds, three times."""
    if address:
        ipaddress.ip_address(address)  # nothing else gets into the file
        server = f"{endpoint(address, target_port or port)} check"
    else:
        server = f"{service}:{port} resolvers podman init-addr none"
    if proxy:
        server += " send-proxy"  # the client's address, ahead of its bytes
    # On the server's own network the machine is one hop away: a client is told soon.
    connect = "3s\n  retries 1" if bind else "5s"
    only = ""
    if sources:
        # Addresses, or the networks a forwarder shares with an entry beside it.
        listed = " ".join(
            str(ipaddress.ip_network(a) if "/" in a else ipaddress.ip_address(a)) for a in sources
        )
        only = f"\n  acl fleet src {listed}\n  tcp-request connection reject unless fleet"
    check = ""
    if callers:
        only += f"\n  tcp-request connection set-dst ipv4({TOLD})"
        check = "\n  timeout check 10s\n  option httpchk GET /\n  http-check expect status 400"
        plain = server.removesuffix(" check")
        server = (
            f"{plain} send-proxy-v2 check check-send-proxy inter 2s fastinter 500ms "
            f"downinter 500ms fall 3 rise 1\n  server plain {plain} backup"
        )
    return f"""global
  nbthread 1
  maxconn 1024

defaults
  mode tcp
  timeout connect {connect}
  timeout client 24h
  timeout server 24h

resolvers podman
  parse-resolv-conf
  hold valid 5s

frontend ingress
  bind {bind or f":{port}"}{only}
  default_backend service

backend service{check}
  server app {server}
"""


def endpoint(address: str, port: int) -> str:
    bind = f"[{address}]" if ":" in address else address
    return f"{bind}:{port}"


class Probe(Model):
    workload: str = Field(pattern=f"^{ID.pattern}$")
    address: IPvAnyAddress
    port: int = Field(ge=1, le=65535)
    backend_ready: bool = True
    # The port on the host when it is not `port` (beside the public entry). Left out
    # otherwise, so that an agent of an earlier version reads the probe as before.
    outside: int | None = Field(default=None, ge=1, le=65535)


def _podman(*args: str) -> subprocess.CompletedProcess[str]:
    podman = shutil.which("podman")
    if podman is None:
        raise FileNotFoundError("podman")
    return subprocess.run([podman, *args], capture_output=True, text=True, timeout=10)


# `podman update --health-interval` exists from Podman 5.3 on. Older Podman keeps a
# forwarder made without an interval that way until it is made anew (see
# selfmanage.reconciler: a job in the maintenance window).
UPDATES_HEALTH_FROM = (5, 3)


def updates_health(version: str) -> bool:
    """Whether the Podman that answered `podman --version` like this changes a running
    container's health check interval in place."""
    found = re.search(r"(\d+)\.(\d+)", version)
    return found is not None and (int(found[1]), int(found[2])) >= UPDATES_HEALTH_FROM


_FORWARDER = re.compile(r"^[a-z0-9][a-z0-9-]*-in-\d{1,5}$")


def schedule_health_checks() -> list[str]:
    """Forwarders made by earlier versions had no health check interval: after any
    restart of the container Podman showed them as "starting" for good. Give them the
    interval of new ones (run as root by the agent when it starts). Only Podman 5.3 or
    newer changes it in place; for older Podman the leader makes them anew in the
    maintenance window. Returns the forwarders changed."""
    try:
        if not updates_health(_podman("--version").stdout):
            return []
        listed = _podman(
            "ps", "--all", "--filter", "label=opstend.workload", "--format", "{{.Names}}"
        )
    except (OSError, subprocess.SubprocessError):
        return []
    changed = []
    for name in listed.stdout.split():
        if not _FORWARDER.match(name):
            continue
        found = _podman(
            "container", "inspect", "--format",
            '{{.Name}} {{.Config.Healthcheck.Interval}} {{index .Config.Labels "opstend.workload"}}',
            name,
        )  # fmt: skip
        parts = found.stdout.split()
        if found.returncode or len(parts) != 3 or parts[0] != name:
            continue  # gone meanwhile, or without any health check
        _, interval, workload = parts
        if interval != "0s" or name.rpartition("-in-")[0] != workload:
            continue
        if not _podman("update", f"--health-interval={HEALTH_EVERY}", name).returncode:
            changed.append(name)
    return changed


def probe(wanted: Probe) -> str:
    """Check only a port published by the named OpsTend ingress container on this host."""
    name = container_name(wanted.workload, wanted.port)
    state = _podman(
        "container", "inspect", "--format",
        '{{index .Config.Labels "opstend.workload"}} {{.State.Running}} {{.State.ExitCode}}', name,
    )  # fmt: skip
    owner, _, rest = state.stdout.strip().partition(" ")
    if state.returncode or owner != wanted.workload:
        return tr("Forwarder {name} is missing", name=name)
    running, _, code = rest.partition(" ")
    if running != "true":
        return tr("Forwarder {name} stopped (exit code {code})", name=name, code=code or "?")
    outside = wanted.outside or wanted.port
    network = _podman("container", "inspect", "--format", "{{.HostConfig.NetworkMode}}", name)
    if network.stdout.strip() == "host":
        # In its host's own network (a virtual machine behind libvirt's NAT): nothing is
        # published, the forwarder itself listens on the address.
        return _answers(name, wanted, outside)
    published = _podman("port", name, f"{wanted.port}/tcp")
    addresses = []
    for line in published.stdout.splitlines():
        try:
            host, port = line.rsplit(":", 1)
            if int(port) == outside:
                addresses.append(ipaddress.ip_address(host.strip("[]")))
        except ValueError:
            continue
    shown = endpoint(str(wanted.address), outside)
    if published.returncode or wanted.address not in addresses:
        return tr(
            "Forwarder {name} has no published TCP port at {endpoint}", name=name, endpoint=shown
        )
    return _answers(name, wanted, outside)


def _answers(name: str, wanted: Probe, outside: int) -> str:
    """Whether the port answers and the forwarder reaches its service."""
    shown = endpoint(str(wanted.address), outside)
    address = wanted.address
    if address.is_unspecified:
        address = ipaddress.ip_address("127.0.0.1" if address.version == 4 else "::1")
    try:
        # Podman's publication can fail even with a running forwarder.
        with socket.create_connection((str(address), outside), timeout=3):
            pass
    except OSError:
        return tr("Published TCP port {endpoint} does not answer", endpoint=shown)
    # A client can reach the listener even if there is no connection to the sealed
    # service. Run the fixed TCP health command from within the forwarder's namespace.
    if wanted.backend_ready and _podman("healthcheck", "run", name).returncode:
        return tr(
            "Forwarder {name} cannot reach its service on port {port}", name=name, port=wanted.port
        )
    return ""
