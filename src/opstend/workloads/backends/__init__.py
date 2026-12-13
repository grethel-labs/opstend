"""One interface for what runs an application, whatever runs it.

Every operation the controller does on an application's units (its containers today)
goes through a `Backend`: creating and removing them, starting and stopping, reading
their state and logs, checks from inside the application's network, one-off commands
and consoles. Podman is the first and, for now, only backend (`podman.PodmanBackend`);
`backend_for` picks it. Root-side preparation on a host (`hostprep`, `isolation`,
`ingress`, `transfer`) is still Podman's alone.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from opstend.adapters.runner import Result, Runner
    from opstend.core.models import Host, HostDevice
    from opstend.deploy.spec import ServiceSpec
    from opstend.secrets import Vault
    from opstend.workloads.models import Workload
    from opstend.workloads.plan import Command


class Unknown(RuntimeError):
    """The backend could not say what state its units are in."""


class Kind(StrEnum):
    """What a backend runs an application's units as."""

    CONTAINER = "container"
    VM = "vm"


@dataclass(frozen=True)
class UnitState:
    """One unit of an application, as its backend sees it."""

    running: bool
    status: str  # the backend's own word: "running", "exited", "created", ...
    restarts: int
    addresses: dict[str, str] = field(default_factory=dict)  # network -> address
    health_every: str = ""  # its health check interval ("0s": never), empty without one


class Backend(Protocol):
    """What runs an application's units. Every method takes the runner of the host the
    application is on; nothing here decides, it only does and reports."""

    name: str
    kind: Kind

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

    async def remove(self, w: Workload, runner: Runner, purge: bool) -> None: ...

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

    async def restart(self, runner: Runner, names: list[str], *, check: bool = True) -> Result: ...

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

    async def fetch_probe(self, runner: Runner) -> None: ...

    async def run_check(self, runner: Runner, name: str, *, timeout: float) -> Result: ...

    async def last_check(self, runner: Runner, name: str) -> tuple[int | None, str]: ...

    async def check_interval(self, runner: Runner, name: str) -> str | None: ...

    def one_off_args(
        self, w: Workload, found: ServiceSpec, command: list[str], name: str, **kw: Any
    ) -> list[str]: ...

    def console_argv(self, name: str, command: str | None) -> list[str]: ...

    async def secret_exists(self, runner: Runner, secret: str) -> bool: ...

    async def discard_secret(self, runner: Runner, secret: str) -> None: ...

    async def volume_exists(self, runner: Runner, name: str) -> bool: ...

    async def id_map(self, runner: Runner, name: str) -> list[str]: ...

    async def image_digest(self, runner: Runner, name: str) -> str: ...

    async def local_digests(self, runner: Runner, image: str) -> list[str]: ...


def backend_for(w: Workload | None = None, host: Host | dict[str, Any] | None = None) -> Backend:
    """The backend that runs `w` on `host`: Podman, the only one so far."""
    from opstend.workloads.backends.podman import PODMAN

    return PODMAN
