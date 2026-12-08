"""Workloads: isolated applications with explicit resources, devices and network paths.

A workload is the unit people install, test, run and remove. Every workload:

* runs in its own network; nothing else can reach it unless a `Connection` says so,
* has no internet access unless its egress policy allows named hosts or the internet,
* is reachable only internally, on the LAN or publicly through HTTPS, as chosen,
* declares CPU, memory and storage, and may request devices (GPU, USB, display,
  serial); devices always need explicit approval,
* can run as a time-limited sandbox first (no internet, no real data), then be
  promoted to production.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import Field, field_validator

from opstend.core.models import Localized, Stored, utcnow
from opstend.deploy.spec import Exposure, ServiceSpec

ID = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")


class Environment(StrEnum):
    PRODUCTION = "production"
    SANDBOX = "sandbox"


class WorkloadState(StrEnum):
    DRAFT = "draft"
    DEPLOYING = "deploying"
    MOVING = "moving"
    BACKING_UP = "backing-up"  # stopped for a moment so that the copy is consistent
    RESTORING = "restoring"
    UPDATING = "updating"
    TESTING = "testing"
    RUNNING = "running"
    STOPPED = "stopped"
    FAILED = "failed"
    EXPIRED = "expired"
    REMOVED = "removed"


class DeviceKind(StrEnum):
    GPU = "gpu"  # render node or NVIDIA via CDI
    USB = "usb"  # a USB device by vendor:product
    DISPLAY = "display"  # DRM card for HDMI/DP output
    SERIAL = "serial"  # /dev/ttyUSB*, /dev/ttyACM*
    AUDIO = "audio"


class DeviceRequest(Stored):
    kind: DeviceKind
    selector: str = ""  # vendor:product for USB, "nvidia"/"intel"/"amd" for GPU, path otherwise
    optional: bool = False
    reason: str = ""


class Egress(StrEnum):
    NONE = "none"
    ALLOWLIST = "allowlist"
    INTERNET = "internet"


class NetworkPolicy(Stored):
    egress: Egress = Egress.NONE
    egress_hosts: list[str] = Field(default_factory=list)
    # Reach devices in the local network (never the host itself). Off unless asked for.
    lan: bool = False

    @field_validator("egress_hosts")
    @classmethod
    def _hosts(cls, value: list[str]) -> list[str]:
        for host in value:
            if not re.fullmatch(
                r"(\*\.)?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", host
            ):
                raise ValueError(f"{host!r} is not a host name")
        return value


# The reason of a path the public entry made for itself (see opstend.entry.service).
ENTRY_LINK = "public entry"


class Connection(Stored):
    """An explicit path: services of this workload may reach `service:port` of another."""

    to_workload: str
    to_service: str
    port: int
    reason: str = ""


class Resources(Stored):
    cpus: float = 1.0
    memory_mb: int = 512
    storage_gb: int = 5


class RecoveryPolicy(StrEnum):
    """What happens when the application's host is gone."""

    ASK = "ask"  # offer to start it elsewhere from a backup
    AUTOMATIC = "automatic"
    OFF = "off"


class UpdatePolicy(StrEnum):
    AUTOMATIC = "automatic"  # fixes install themselves; newer versions ask
    ASK = "ask"  # every update asks
    OFF = "off"


class BackupPolicy(Stored):
    """When OpsTend backs an application up on its own, and how long it keeps that."""

    enabled: bool = True
    every_hours: int = Field(default=24, ge=1, le=24 * 31)
    keep: int = Field(default=3, ge=1, le=60)  # scheduled backups kept
    test_every_days: int = Field(default=7, ge=0, le=365)  # 0: no restore tests


class Workload(Localized):
    id: str
    name: str
    adapter: str | None = None  # catalog id
    adapter_version: str | None = None
    # The adapter as it was when the application was installed or last updated to a
    # version of it: what it runs, whatever the catalog offers by now (see
    # `workloads.redefine`). Empty for applications installed before OpsTend kept it.
    definition: dict[str, Any] | None = None
    environment: Environment = Environment.PRODUCTION
    state: WorkloadState = WorkloadState.DRAFT
    host_id: str | None = None
    # A fixed LAN address ("192.168.1.50/24") that moves with the workload.
    address: str | None = None
    services: list[ServiceSpec] = Field(default_factory=list)
    settings: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)  # env name -> secret id
    files: list[dict[str, str]] = Field(default_factory=list)  # service, path, content
    resources: Resources = Field(default_factory=Resources)
    backup: BackupPolicy = Field(default_factory=BackupPolicy)
    updates: UpdatePolicy = UpdatePolicy.AUTOMATIC
    recovery: RecoveryPolicy = RecoveryPolicy.ASK
    # Hosts it was started elsewhere from while they were away. Each of them stops its
    # old copy when it comes back, and then leaves this list.
    abandoned_on: list[str] = Field(default_factory=list)
    # Hosts where starting it after a host failure did not work, with the reason.
    recovery_failed: dict[str, str] = Field(default_factory=dict)
    # The exact images running, per service ("registry/name@sha256:…"). Set after a
    # deployment, so that repairs and rollbacks run the same bytes, not what a tag
    # points to by then.
    pins: dict[str, str] = Field(default_factory=dict)
    # Set once its volumes exist on its host: from then on they are never created again
    # by a repair or redeploy.
    has_data: bool = False
    devices: list[DeviceRequest] = Field(default_factory=list)
    network: NetworkPolicy = Field(default_factory=NetworkPolicy)
    connections: list[Connection] = Field(default_factory=list)
    # Published ports listen on every address of the host, not only on the one the
    # cluster knows: the public entry, whose host may have a public address as well.
    listen_all: bool = False
    expires_at: datetime | None = None  # sandboxes only
    # Closed off (see workloads.closeoff): what each port was, to open it again.
    closed_off: dict[str, dict[str, dict[str, Any]]] | None = None
    sandbox_of: str | None = None
    tests: list[dict[str, Any]] = Field(default_factory=list)
    created_by: str = "system"
    created_at: datetime = Field(default_factory=utcnow)
    message: str = ""
    # A person stopped it: its containers keep that through a restart of their machine,
    # and OpsTend offers to stop a system service again that runs anyway.
    keep_stopped: bool = False

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not ID.fullmatch(value):
            raise ValueError("ids use lowercase letters, digits and dashes")
        return value

    @field_validator("address")
    @classmethod
    def _address(cls, value: str | None) -> str | None:
        if not value:
            return None
        from opstend.workloads.address import lan_address

        return lan_address(value)

    def bind(self, host_address: str) -> str:
        """Where published ports listen: the workload's own address, or the host's."""
        if self.address:
            return self.address.split("/")[0]
        return "0.0.0.0" if self.listen_all else host_address  # noqa: S104

    @property
    def network_name(self) -> str:
        return f"opstend-wl-{self.id}"

    def container(self, service: str) -> str:
        return f"{self.id}-{service}"

    def exposure(self) -> Exposure:
        levels = [p.exposure for s in self.services for p in s.ports]
        for level in (Exposure.PUBLIC, Exposure.LAN):
            if level in levels:
                return level
        return Exposure.INTERNAL

    def is_expired(self, now: datetime | None = None) -> bool:
        return self.expires_at is not None and (now or datetime.now(UTC)) >= self.expires_at


def sandbox_from(source: Workload, hours: int = 4) -> Workload:
    """A copy for testing: own id, no internet, no ingress beyond the LAN, time-limited."""
    data = source.model_dump()
    data.update(
        id=f"{source.id[:30]}-sbx",
        environment=Environment.SANDBOX,
        state=WorkloadState.DRAFT,
        expires_at=datetime.now(UTC) + timedelta(hours=hours),
        sandbox_of=source.id,
        address=None,
        network=NetworkPolicy(egress=Egress.NONE).model_dump(),
        connections=[],
        tests=[{k: v for k, v in t.items() if k not in ("ok", "detail")} for t in source.tests],
        name=f"{source.name} (Sandbox)",
        i18n={},
    )
    for svc in data["services"]:
        for port in svc["ports"]:
            if port["exposure"] == Exposure.PUBLIC:
                port["exposure"] = Exposure.LAN
                port["hostname"] = None
    return Workload.model_validate(data)


def promote(sandbox: Workload) -> Workload:
    """The production workload a sandbox was tested for."""
    if sandbox.environment != Environment.SANDBOX:
        raise ValueError("only sandboxes can be promoted")
    data = sandbox.model_dump()
    data.update(
        id=sandbox.sandbox_of or sandbox.id.removesuffix("-sbx"),
        environment=Environment.PRODUCTION,
        state=WorkloadState.DRAFT,
        expires_at=None,
        sandbox_of=None,
        name=sandbox.name.replace(" (Sandbox)", ""),
        i18n={},
    )
    return Workload.model_validate(data)
