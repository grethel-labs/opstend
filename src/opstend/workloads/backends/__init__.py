"""One interface for what runs an application, whatever runs it.

Every operation the controller does on an application's units (its containers today)
goes through a `Backend`: creating and removing them, starting and stopping, reading
their state and logs, checks from inside the application's network, one-off commands
and consoles. `RUNTIMES` names the four backends (Podman, Proxmox containers, VMs on Proxmox
and on libvirt) and `backend_for` picks one. What differs between them is asked of the
backend, never told from its name: `Can` is what a person may want of an application (a
backend that cannot do it says why and what to do instead), `Traits` are facts. A new
runtime answers both in its backend. Root-side preparation on a host (`hostprep`,
`isolation`, `ingress`, `transfer`) is still Podman's alone.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

if TYPE_CHECKING:
    from opstend.adapters.runner import Result, Runner
    from opstend.core.models import Host, HostDevice
    from opstend.core.store import Store
    from opstend.deploy.spec import ServiceSpec
    from opstend.secrets import Vault
    from opstend.workloads.models import Workload
    from opstend.workloads.plan import Command


class Unknown(RuntimeError):
    """The backend could not say what state its units are in."""


class Unsupported(RuntimeError):
    """The backend does not do this; the words say what to do instead."""


class Kind(StrEnum):
    """What a backend runs an application's units as."""

    CONTAINER = "container"
    VM = "vm"


class Recovered(NamedTuple):
    """What the node's agent started again after a crash, where the runtime does not."""

    times: int
    exit_code: int  # of the last one
    at: int  # when it was last started, seconds since 1970
    looping: bool  # it keeps crashing


# A server's forwarder can tell the public entry in a machine who asks (`ingress.config`).
CALLERS_FEATURE = "forwarder-tells-callers"
# What the header names as the place the client asked for: an address that is nobody's
# (RFC 7600). Only a connection that says so had its caller told (`opstend.entry.caddy`).
TOLD = "192.0.0.8"


class Can(StrEnum):
    """What an application may be able to do, depending on what runs it."""

    FIXED_ADDRESS = "fixed_address"  # its ports are at an address a person chose
    OWN_GATEWAY = "own_gateway"  # that address is its machine's own, with a gateway
    PUBLISH_UDP = "publish_udp"  # the public entry passes UDP on to it
    # It sees the address a request comes from. Tried with Podman, in Proxmox containers and
    # in a virtual machine of libvirt.
    SEE_CALLERS = "see_callers"
    # The public entry itself can run in it. Of virtual machines only read from the code,
    # not yet tried on a real one.
    SERVE_ENTRY = "serve_entry"
    READ_WHILE_RUNNING = "read_while_running"  # its data can be copied while it runs
    TRY_ON_COPY = "try_on_copy"  # a change is tried on a sealed copy first
    TRY_ONLINE = "try_online"  # and that copy reaches what the application may reach
    RUN_BESIDE = "run_beside"  # a command runs in a container of its own beside it
    CONSOLE = "console"  # a person can open a console in it


@dataclass(frozen=True)
class Traits:
    """What is so with every application a backend runs."""

    # It has a machine to itself, which is made for it, joins the fleet and goes with it.
    own_machine: bool = False
    # That machine is reached only through its server, which passes the ports on.
    behind_server: bool = False
    # Installing again replaces a machine that a failed installation left unfinished. Where
    # it does not, the failed installation is discarded first, which takes it along.
    replaces_unfinished: bool = False
    # Its ports are open on the server itself, beside those of the server and of others.
    shares_host_ports: bool = False
    # Its volumes are folders of the server, which sees whether they are there and whose.
    volumes_on_host: bool = False
    # OpsTend keeps firewall rules on the server for each of its units.
    own_firewall: bool = False
    # Its units are held back when the server starts, until it is known they belong there.
    held_at_boot: bool = False
    # A unit that crashes is started again, by Podman or where it does not by the agent
    # beside it. In a virtual machine that is what runs in the machine itself: tried in one
    # of libvirt and in one of Proxmox.
    restarts_crashed: bool = False
    # Taken for a new application where it is offered and nobody chose anything.
    preferred: bool = False
    # Every server runs it, so it is offered before one is chosen.
    on_any_host: bool = False


@dataclass(frozen=True)
class UnitState:
    """One unit of an application, as its backend sees it."""

    running: bool
    status: str  # the backend's own word: "running", "exited", "created", ...
    restarts: int
    addresses: dict[str, str] = field(default_factory=dict)  # network -> address
    health_every: str = ""  # its health check interval ("0s": never), empty without one
    started: str = ""  # when this run of it began, where the backend says so
    # How a unit that is not running ended; None: it runs, never ran, or nobody knows.
    exit_code: int | None = None
    out_of_memory: bool | None = None  # it reached its memory limit in its last run
    recovered: Recovered | None = None


class Backend(Protocol):
    """What runs an application's units. Every method takes the runner of the host the
    application is on; nothing here decides, it only does and reports."""

    name: str
    kind: Kind
    traits: Traits

    def why_not(self, what: Can, name: str) -> str:
        """Why the application `name` cannot do this here and what to do instead, "" when
        it can. The words are shown to a person."""
        ...

    def unavailable(self, w: Workload, host: Host | dict[str, Any], store: Store) -> str:
        """Why this backend cannot run `w` on `host` ("" when it can): a sealing rule it
        cannot meet, a setting the host lacks. The words are shown to a person."""
        ...

    def makes(self, w: Workload, host: str) -> list[str]:
        """What installing `w` makes on the server called `host` besides its containers,
        in sentences shown before a person approves it."""
        ...

    def isolation_notes(self, w: Workload) -> list[str]:
        """What is weaker than with Podman, for the preview."""
        ...

    async def fetch_ahead(self, runner: Runner, w: Workload) -> None:
        """Load the images of `w` while the old setup still runs, where this backend does
        that; raises when one cannot be had."""
        ...

    def create_plan(
        self,
        w: Workload,
        bind: str,
        devices: list[HostDevice],
        peers: dict[str, Workload] | None = None,
        start: bool = True,
        restart: str = "always",
        dns: Sequence[str] = (),
    ) -> list[Command]: ...

    def host_steps(self, host: Host | None) -> list[Command]: ...

    def removal_plan(self, w: Workload, purge_data: bool = False) -> list[Command]: ...

    async def execute(
        self,
        plan: list[Command],
        runner: Runner,
        vault: Vault,
        log: Callable[[str], Awaitable[None] | None] | None = None,
        *,
        host_name: str = "",
    ) -> list[list[str]]: ...

    async def remove(self, w: Workload, runner: Runner, purge: bool) -> list[str]:
        """Take it away, with `purge` its data too. Without, its units are stopped first;
        returns those that did not end in their time and were killed."""
        ...

    def units(self, w: Workload) -> list[str]: ...

    async def states(
        self, runner: Runner, names: list[str], *, timeout: float = 30, strict: bool = False
    ) -> dict[str, UnitState]:
        """The units of these names that exist. With `strict`, raise `Unknown` when the
        backend could not say (rather than reporting every unit as gone)."""
        ...

    async def start_all(
        self, runner: Runner, names: list[str], network: str = "", check: bool = True
    ) -> None: ...

    async def stop(
        self,
        runner: Runner,
        names: list[str],
        *,
        grace: int | None = None,
        timeout: int = 300,
        check: bool = False,
    ) -> None: ...

    async def restart(
        self, runner: Runner, names: list[str], network: str = "", *, check: bool = True
    ) -> Result: ...

    async def set_restart_policy(self, runner: Runner, name: str, policy: str) -> int: ...

    async def discard(
        self,
        runner: Runner,
        names: list[str],
        *,
        force: bool = False,
        timeout: float | None = None,
    ) -> None: ...

    async def exists(self, runner: Runner, name: str) -> bool: ...

    async def listed(self, runner: Runner, workload_id: str) -> list[str] | None: ...

    async def published_ports(self, runner: Runner, workload: str) -> set[tuple[str, int, str]]: ...

    async def log_tail(self, runner: Runner, name: str, lines: int = 60) -> str: ...

    async def probe_tcp(
        self,
        runner: Runner,
        network: str,
        service: str,
        port: int,
        max_time: int = 5,
        *,
        image: str = ...,
        write_out: str | None = None,
    ) -> Result: ...

    async def probe_http(
        self, runner: Runner, network: str, url: str, max_time: int = 10, *, image: str = ...
    ) -> Result: ...

    async def probe_https(
        self, runner: Runner, network: str, url: str, service: str, ca_pem: str, max_time: int = 10
    ) -> Result: ...

    async def fetch_probe(self, runner: Runner) -> None: ...

    async def run_check(self, runner: Runner, name: str, *, timeout: float) -> Result: ...

    async def last_check(self, runner: Runner, name: str) -> tuple[int | None, str]: ...

    async def check_interval(self, runner: Runner, name: str) -> str | None: ...

    def one_off_args(
        self, w: Workload, found: ServiceSpec, command: list[str], name: str, **kw: Any
    ) -> list[str]: ...

    def console_argv(self, name: str, command: str | None) -> list[str]: ...

    async def secret_exists(self, runner: Runner, name: str) -> bool: ...

    async def discard_secret(self, runner: Runner, name: str) -> None: ...

    def volume_ref(self, w: Workload, volume: str, owner: str) -> str:
        """What the host agent reads or writes for a volume of `w` in its unit `owner`."""
        ...

    async def volume_exists(self, runner: Runner, name: str) -> bool: ...

    async def volume_application(self, runner: Runner, name: str) -> str: ...

    async def id_map(self, runner: Runner, name: str) -> list[str]: ...

    async def image_digest(self, runner: Runner, name: str) -> str: ...

    async def local_digests(self, runner: Runner, image: str) -> list[str]: ...


# Every runtime a unit of an application can run in: name -> "module:FACTORY", imported only
# when asked for (a host without Proxmox never loads the Proxmox backend). The factory is a
# callable that builds the backend from the runtime context (what a backend needs besides
# the host: an API client, the fleet, a runner factory; a plain dict, empty for the
# backends that need nothing). "" in `Workload.runtime` means the host's default, Podman.
RUNTIMES: dict[str, str] = {
    "podman": "opstend.workloads.backends.podman:backend",
    "proxmox-lxc": "opstend.workloads.backends.proxmox_lxc:backend",
    "proxmox-vm": "opstend.workloads.backends.proxmox_vm:backend",
    "libvirt-vm": "opstend.workloads.backends.libvirt_vm:backend",
}
DEFAULT_RUNTIME = "podman"
# Runtimes that give an application a guest of its own: offered, but only used when a
# person chooses one (a container stays the default).
VM_RUNTIMES = ("proxmox-vm", "libvirt-vm")

Context = dict[str, Any]
# What the runtime gives the backends that need more than the host (set once by the
# runtime): "proxmox" -> a function that gives the Proxmox API clients.
CONTEXT: Context = {}


def runtime_of(w: Workload | None) -> str:
    return (w.runtime if w is not None else "") or DEFAULT_RUNTIME


def load(runtime: str, context: Context | None = None) -> Backend:
    """The backend of a runtime by name, made by its factory from what every backend is
    given (`CONTEXT`: the Proxmox access) and what the caller adds to it."""
    import importlib

    target = RUNTIMES.get(runtime)
    if target is None:
        raise ValueError(f"unknown runtime {runtime!r}; known: {', '.join(sorted(RUNTIMES))}")
    module, _, attr = target.partition(":")
    factory: Callable[[Context], Backend] = getattr(importlib.import_module(module), attr)
    return factory({**CONTEXT, **(context or {})})


def backend_for(
    w: Workload | None = None,
    host: Host | dict[str, Any] | None = None,
    context: Context | None = None,
) -> Backend:
    """The backend that runs `w`: the one of its runtime, Podman when it has none."""
    return load(runtime_of(w), context)


def offered(
    w: Workload, host: Host | dict[str, Any], store: Store, context: Context | None = None
) -> dict[str, str]:
    """Every runtime, with "" when it can run `w` on `host` and else the reason why not
    (what a person reads in the install flow)."""
    return {name: load(name, context).unavailable(w, host, store) for name in RUNTIMES}


def traits_of(runtime: str) -> Traits:
    """What is so with every application of this runtime ("" is the default one). Nothing
    is known of one this version does not have: a newer node may have stored it."""
    name = runtime or DEFAULT_RUNTIME
    return load(name).traits if name in RUNTIMES else Traits()


def known(runtime: str) -> bool:
    """Whether this version has the runtime ("" is the default one)."""
    return (runtime or DEFAULT_RUNTIME) in RUNTIMES


def lacks(runtime: str, what: Can) -> bool:
    """Whether no application of this runtime ("" is the default one) can do this. Of one
    this version does not have nothing is known, so nothing is said to be missing."""
    return known(runtime) and bool(load(runtime or DEFAULT_RUNTIME).why_not(what, ""))


def takes(runtime: str, what: Can) -> bool:
    """Whether applications of this runtime can do this. Not the opposite of `lacks`: of a
    runtime this version does not have neither is said."""
    return known(runtime) and not lacks(runtime, what)


def why_not(w: Workload, what: Can) -> str:
    """Why `w` cannot do this where it runs and what to do instead, "" when it can."""
    backend = backend_for(w)
    if why := backend.why_not(what, w.name):
        return why
    # With Podman this also depends on the application's network, not only on the runtime.
    forwarder: Callable[[Workload], str] | None = getattr(backend, "behind_forwarder", None)
    return forwarder(w) if forwarder and what == Can.SEE_CALLERS else ""


def publishes_on_host(w: Workload | None) -> bool:
    """Whether the ports of `w` are published on its host (Podman), or are the address of
    each unit itself (a container or VM of its own)."""
    return bool(getattr(backend_for(w), "publishes_on_host", True))
