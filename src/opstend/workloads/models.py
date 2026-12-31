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

import ipaddress
import re
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    Field,
    SerializerFunctionWrapHandler,
    StringConstraints,
    field_validator,
    model_serializer,
    model_validator,
)

from opstend.core.models import Localized, Model, Stored, utcnow
from opstend.deploy.needs import DeviceKind as DeviceKind
from opstend.deploy.needs import DeviceRequest, Needs
from opstend.deploy.spec import Exposure, ServiceSpec
from opstend.i18n import tr
from opstend.workloads.backends import traits_of

ID = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")


# The slots an application can use (`uses` in an adapter). The names of the others are
# system slots too, but nothing an application could be given from them exists yet.
USABLE_SLOTS = ("ai-model", "vulnerability-data", "ai-engine", "directory")
UsableSlot = Literal["ai-model", "vulnerability-data", "ai-engine", "directory"]
# Slots an application is given every service of, not one.
MANY_SLOTS = ("ai-engine",)

# How far the key of an application for the AI model service reaches, least first: the
# models of this machine, also the signed-in subscriptions, also cloud models and their credit.
SCOPES = ("local", "subscription", "cloud")
# What an application may do in the Directory, least first: read people and groups over
# LDAPS with a system account, or manage people and groups (and read DNS and hosts) over
# its JSON-RPC API with a user of its own.
DIRECTORY_SCOPES = ("read", "manage")
Scope = Literal["local", "subscription", "cloud", "read", "manage"]
# A distinguished name as OpsTend makes them (uid=…,cn=…,dc=…): nothing a shell or an
# argument list could take for more.
DN = r"^([A-Za-z0-9=,._-]+)?$"
# The least scope of each slot that has scopes: it needs no person's approval.
LEAST = {"ai-model": SCOPES[0], "directory": DIRECTORY_SCOPES[0]}


def scope_text(scope: str | None) -> Any:
    """What a key of this scope lets the application use, in plain words; nothing for the
    least (the models of this machine)."""
    if scope == "subscription":
        return tr(
            "This application may use your AI subscriptions, and the credit behind them, as well as the models of this machine."
        )
    if scope == "cloud":
        return tr(
            "This application may use your AI subscriptions and cloud models, and the credit behind them, as well as the models of this machine."
        )
    if scope == "manage":
        return tr(
            "This application may add, change and remove people and groups in the Directory, and read its names and hosts."
        )
    return ""


class Use(Model):
    """A service of the fleet that the application uses: OpsTend gives it the address and
    its own key, and keeps them right (see `opstend.workloads.uses`).
    """

    slot: UsableSlot
    # True: the application is not started while the fleet has no such service. False:
    # it starts without and is connected as soon as the service is there.
    required: bool = False
    # Which service of the application receives the address and key; all when empty.
    service: str | None = None
    # `ai-model`: how far its key reaches (`SCOPES`); without it the least, the models of
    # this machine. `directory`: `read` (the default) or `manage` (`DIRECTORY_SCOPES`).
    # Any more than the least is shown to the person and needs their approval.
    scope: Scope | None = None
    # Every service of the slot, numbered (`ai-engine` only, where it must be said).
    many: bool = False

    @model_serializer(mode="wrap")
    def _leave_out_what_is_unused(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """A node of an earlier version reads this strictly and does not know `many`."""
        data: dict[str, Any] = handler(self)
        if not data.get("many"):
            data.pop("many", None)
        return data

    @model_validator(mode="after")
    def _many(self) -> Use:
        if self.many != (self.slot in MANY_SLOTS):
            raise ValueError("`many: true` is for ai-engine, and ai-engine needs it")
        return self

    @model_validator(mode="before")
    @classmethod
    def _scope(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        slot, scope = data.get("slot"), data.get("scope")
        if slot in LEAST and scope is None:
            return {**data, "scope": LEAST[str(slot)]}
        if slot not in LEAST and scope is not None:
            raise ValueError(
                "scope is for ai-model and directory only: the key for a vulnerability-data "
                "service can only read"
            )
        allowed = DIRECTORY_SCOPES if slot == "directory" else SCOPES
        if slot in LEAST and scope not in allowed:
            raise ValueError(f"a scope of {slot} is one of: {', '.join(allowed)}")
        return data

    @field_validator("slot", mode="before")
    @classmethod
    def _known(cls, value: Any) -> Any:
        if value not in USABLE_SLOTS:
            raise ValueError(
                f"{value!r} is not a service an application can use; "
                f"choose one of: {', '.join(USABLE_SLOTS)}"
            )
        return value


class Wired(Stored):
    """What OpsTend gave an application for one service it uses. Never the key itself:
    that is a stored secret (`secret_id`), sealed like every secret of the application.
    """

    slot: str
    service: str | None = None
    url: str  # the base address the application is told
    ca_pem: str = ""  # the authority it must trust; empty for plain HTTP
    provider: str  # the application that runs the service
    address: str  # where the way out leads: host (or address) and port
    port: int
    scope: str | None = None  # how far the key reaches; see `Use.scope`
    key_name: str  # the key's name at the service, for revoking it
    secret_id: str  # the stored secret that holds the key
    # For a slot with several services: the number in the variables' names, which stays
    # until the application is connected anew, and a second port (the control API).
    index: int | None = None
    control_port: int | None = None
    # The Directory: the host name the application reaches it by (an entry in its
    # containers' /etc/hosts leads it to `address`), its account's DN and the base DN.
    hostname: str = Field(default="", max_length=253, pattern=r"^([a-z0-9.-]+)?$")
    bind_dn: str = Field(default="", max_length=500, pattern=DN)
    base_dn: str = Field(default="", max_length=300, pattern=DN)
    made_at: str = ""  # when its account was made (the Directory: renewed in time)

    @field_validator("address")
    @classmethod
    def _address(cls, value: str) -> str:
        # It ends up in the outbound proxy's configuration and in the host firewall.
        try:
            return str(ipaddress.IPv4Address(value))
        except ValueError:
            raise ValueError("an IPv4 address is expected") from None

    @field_validator("port")
    @classmethod
    def _port(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("a port number is expected")
        return value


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
    # The other end is the forwarder `<to_workload>-<to_service>` of an application in a
    # guest, not the service itself. Left out where false, as stored before.
    forwarder: bool = Field(default=False, exclude_if=lambda v: not v)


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
    # Every offered version is reviewed (on a copy, by fixed rules, with Zorec when a
    # model is set up) and a passed one is taken over in the maintenance window
    # (`workloads.reviews`).
    AUTONOMOUS = "autonomous"
    AUTOMATIC = "automatic"  # fixes install themselves; newer versions ask
    ASK = "ask"  # every update asks
    OFF = "off"


class UpdateOptions(Stored):
    """What the rule `autonomous` also takes over: new major versions, versions that may do
    more than the running one, and fixes although the keyword rules mark a line in their
    release notes. All off unless a person switches them on."""

    majors: bool = False
    wider_rights: bool = False
    marked_fixes: bool = False


_LOCATION_ID = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"


class BackupPolicy(Stored):
    """When OpsTend backs an application up on its own, and how long it keeps that."""

    enabled: bool = True
    every_hours: int = Field(default=24, ge=1, le=24 * 31)
    keep: int = Field(default=3, ge=1, le=60)  # scheduled backups kept
    test_every_days: int = Field(default=7, ge=0, le=365)  # 0: no restore tests
    # Which backup targets (storage locations) get a copy: all, none, or these ids.
    outside: (
        Literal["all", "none"] | list[Annotated[str, StringConstraints(pattern=_LOCATION_ID)]]
    ) = "all"


class Emergency(Stored):
    """A person's decision that an application may use the emergency path of a gateway
    (`workloads.emergency`). Not part of the adapter format."""

    alias: str  # the local model or alias the application asks for
    chain: list[str]  # the providers' models, in the order they are tried
    secrets: str = "refuse"  # or "redact": recognised secrets are removed
    ask_first: bool = False  # a person approves every outage
    gateway: str  # the application that is the gateway


class ProductionNetwork(Stored):
    """Network rules chosen before sealing a sandbox, to show again on promotion."""

    network: NetworkPolicy
    connections: list[Connection]
    # Also of the application and not of its test copy: back on promotion (#900). Left
    # out while empty; a sandbox saved by an earlier version has none of them.
    host_ports: dict[str, int] = Field(default_factory=dict, exclude_if=lambda v: not v)
    chosen_ports: dict[str, int] = Field(default_factory=dict, exclude_if=lambda v: not v)
    listen_all: bool = Field(default=False, exclude_if=lambda v: not v)
    emergency: list[Emergency] = Field(default_factory=list, exclude_if=lambda v: not v)
    closed_off: dict[str, dict[str, dict[str, Any]]] | None = Field(
        default=None, exclude_if=lambda v: not v
    )


# What `promote` gives back from `ProductionNetwork`, and what an application removed
# with its data kept says itself (`api.workloads`).
KEPT_FOR_PRODUCTION = (
    "network", "connections", "host_ports", "chosen_ports", "listen_all", "emergency", "closed_off",
)  # fmt: skip


class Opens(Stored):
    """What a person approved to be let through a ufw on the host (#944): the application's
    released ports (`80/tcp`, the containers' own) and its way out. Never an address."""

    ports: list[str] = Field(default_factory=list)
    out: bool = False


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
    # What runs its units: "" is the host's default (Podman); otherwise one of
    # `backends.RUNTIMES` ("podman", "proxmox-lxc", ...). Left out while empty, so a node
    # of an earlier version reads it.
    runtime: str = Field(default="", exclude_if=lambda value: not value)
    # The guest of a VM runtime (`workloads.guests`): what removing it needs to find it.
    guest: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: not value)
    # A fixed LAN address ("192.168.1.50/24") that moves with the workload.
    address: str | None = None
    gateway: str = ""  # with `address`, until the VM made for it has both
    services: list[ServiceSpec] = Field(default_factory=list)
    settings: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)  # env name -> secret id
    # Per service of a subscription its settings take values from: "household",
    # "person:<name>" or "typed" (`workloads.subscribed`). Left out while empty, so a node
    # of an earlier version reads it.
    subscriptions: dict[str, str] = Field(default_factory=dict, exclude_if=lambda value: not value)
    files: list[dict[str, str]] = Field(default_factory=list)  # service, path, content
    resources: Resources = Field(default_factory=Resources)
    backup: BackupPolicy = Field(default_factory=BackupPolicy)
    updates: UpdatePolicy = UpdatePolicy.AUTOMATIC
    # Left out while unused: a node of an earlier version need not see it.
    update_options: UpdateOptions = Field(
        default_factory=UpdateOptions, exclude_if=lambda o: o == UpdateOptions()
    )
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
    # A new installation whose volumes were never made or checked: a volume of its name
    # on the host is its own only if it says so. Unset for everything from before.
    never_held_data: bool = False
    # The first installation never passed its checks: nothing relies on it yet (#1081).
    unproven: bool = False
    # Its first setup on the web page is still open, so SSH is not asked to answer yet
    # (`opstend.workloads.first_setup`).
    setup_open: bool = Field(default=False, exclude_if=lambda value: not value)
    # A new installation over kept data that has not succeeded yet, and only some volumes
    # were there: those are its data; the others never held any.
    kept_volumes: list[str] = Field(default_factory=list)
    # Its volumes are not on its host (`gone_data`): {"kind": "lost" | "disk", "names",
    # "mount", "was": the state before}. Nothing starts it meanwhile.
    data_gone: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: not value)
    # The file system its volumes lay on when last seen there.
    storage_id: str = Field(default="", exclude_if=lambda value: not value)
    devices: list[DeviceRequest] = Field(default_factory=list)
    # What its adapter requires of a host, per part (see `workloads.requirements`).
    needs: Needs | None = None
    network: NetworkPolicy = Field(default_factory=NetworkPolicy)
    connections: list[Connection] = Field(default_factory=list)
    # The services it uses, as its adapter says, and what it was given for them.
    uses: list[Use] = Field(default_factory=list)
    wiring: list[Wired] = Field(default_factory=list)
    emergency: list[Emergency] = Field(default_factory=list)
    # Published ports listen on every address of the host, not only on the one the
    # cluster knows: the public entry, whose host may have a public address as well.
    listen_all: bool = False
    # Host ports of its published ports where they differ from its own ("80/tcp" ->
    # 20000): on the host of the public entry, which holds 80 and 443 itself. Chosen once
    # and kept (see `plan.host_ports_on`); inside, the application keeps its own port.
    host_ports: dict[str, int] = Field(default_factory=dict)
    # Those of them a person chose (`workloads.porting`): never replaced by another one.
    chosen_ports: dict[str, int] = Field(default_factory=dict, exclude_if=lambda v: not v)
    # Memory limits a person chose, by service (`workloads.sizing`).
    memory: dict[str, int] = Field(default_factory=dict, exclude_if=lambda v: not v)
    # Sandboxes only. A draft is cleaned up then; a sandbox that started runs until then.
    expires_at: datetime | None = None
    # How long a sandbox runs, counted from its start (None: its end was fixed when asked).
    sandbox_hours: int | None = None
    # When a sandbox first started (None: it never did).
    started_at: datetime | None = None
    # Closed off (see workloads.closeoff): what each port was, to open it again.
    closed_off: dict[str, dict[str, dict[str, Any]]] | None = None
    sandbox_of: str | None = None
    production_network: ProductionNetwork | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    tests: list[dict[str, Any]] = Field(default_factory=list)
    created_by: str = "system"
    created_at: datetime = Field(default_factory=utcnow)
    message: str = ""
    # A person stopped it: its containers keep that through a restart of their machine,
    # and OpsTend offers to stop a system service again that runs anyway.
    keep_stopped: bool = False
    # The stop of a node cut its update off: the job and when (see `selfmanage.resume`).
    cut_off: dict[str, str] = Field(default_factory=dict)
    # What a ufw on the host lets through for it (`workloads.host_ufw`), approved by a
    # person. Left out while empty, so a node of an earlier version reads it.
    opens: Opens | None = Field(default=None, exclude_if=lambda value: value is None)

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

    def ways(self) -> list[tuple[str, int]]:
        """The (address, port) of the services it uses: the only places beyond its own
        network that its way out leads to, besides what its network policy names."""
        found = {(x.address, x.port) for x in self.wiring}
        found |= {(x.address, x.control_port) for x in self.wiring if x.control_port}
        return sorted(found)

    def hosts_entries(self) -> list[tuple[str, str]]:
        """(host name, address) of the services it reaches by name without the fleet's
        DNS (the Directory): an entry in the /etc/hosts of each of its containers."""
        return sorted({(x.hostname, x.address) for x in self.wiring if x.hostname})

    def direct_ways(self) -> list[tuple[str, int]]:
        """Ways out that cannot go through the outbound proxy (LDAPS to the Directory): a
        network of its own leads there, closed to everything else (`direct_network`).
        Empty with internet access: its own network has the way then."""
        if Egress(self.network.egress) == Egress.INTERNET:
            return []
        return sorted({(x.address, x.port) for x in self.wiring if x.url.startswith("ldaps:")})

    @property
    def direct_network(self) -> str:
        return f"{self.network_name}-dir"

    def hands_out_keys(self) -> bool:
        """Whether it is a service that other applications are given a key of."""
        actions = (self.definition or {}).get("actions") or []
        return any(a.get("id") == "client-key-add" for a in actions)

    def entry_network(self) -> str:
        """The network its published ports are on. A service that hands out keys has one
        that Podman does not isolate (the host firewall closes it instead), under a name
        of its own so that an isolated network made earlier is not reused."""
        return f"{self.network_name}-{'pub' if self.hands_out_keys() else 'in'}"

    def through_proxy(self) -> bool:
        """Whether its way out is the outbound proxy: an allowlist, or services it uses
        while it has no internet."""
        egress = Egress(self.network.egress)
        return egress == Egress.ALLOWLIST or (egress == Egress.NONE and bool(self.wiring))

    def host_port(self, port: int, protocol: str = "tcp") -> int:
        """The port on its host that its own `port` is published on."""
        return self.host_ports.get(f"{port}/{protocol}", port)

    def reached_on(self) -> str | None:
        """The host at whose address its published ports are reached: its own, or for a
        virtual machine on libvirt, which only its server reaches, the server that passes
        them on (`workloads.guest_reach`)."""
        passed = (self.guest or {}).get("forwarded") or {}
        return str(passed["host"]) if passed.get("way") == "host" else self.host_id

    def bind(self, host_address: str) -> str:
        """Where published ports listen: the workload's own address, or the host's."""
        if self.address:
            return self.address.split("/")[0]
        every = self.listen_all or self.in_own_machine(host_address)
        return "0.0.0.0" if every else host_address  # noqa: S104

    def in_own_machine(self, host_address: str) -> bool:
        """Whether that address is the one of the machine the application has to itself.
        In there it listens on every address, so that a new one needs no new containers;
        the server that passes its ports on keeps to its own (#923)."""
        inside = (self.guest or {}).get("address")
        if not inside or host_address != inside:
            return False
        return traits_of(self.runtime).behind_server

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


def sandbox_start(doc: dict[str, Any], now: datetime | None = None) -> bool:
    """Before a sandbox is deployed: one whose time is over is not started again, and a
    draft starts its time now (until then its end only says when the draft is cleaned
    up). True when `doc` changed."""
    if doc.get("environment") != Environment.SANDBOX:
        return False
    now = now or datetime.now(UTC)
    end = doc.get("expires_at")
    over = end is not None and _when(end) <= now
    if doc.get("state") in (WorkloadState.REMOVED, WorkloadState.EXPIRED) and over:
        raise RuntimeError(
            tr("The time of the sandbox {name} is over. To test it again, install it again.",
               name=doc.get("name") or doc.get("id"))
        )  # fmt: skip
    if doc.get("state") != WorkloadState.DRAFT:
        return False
    doc["started_at"] = now.isoformat()
    if doc.get("sandbox_hours"):
        doc["expires_at"] = (now + timedelta(hours=int(doc["sandbox_hours"]))).isoformat()
    return True


def _when(value: datetime | str) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(value)


def sandbox_from(source: Workload, hours: int = 4) -> Workload:
    """A copy for testing: own id, no internet, no ingress beyond the LAN, time-limited."""
    data = source.model_dump()
    data.update(
        id=f"{source.id[:30]}-sbx",
        environment=Environment.SANDBOX,
        state=WorkloadState.DRAFT,
        expires_at=datetime.now(UTC) + timedelta(hours=hours),
        sandbox_hours=hours,
        sandbox_of=source.id,
        has_data=False,  # its volumes are its own and empty, not the application's (#801)
        kept_volumes=[],
        # A VM runtime: it gets a machine of its own, never the application's (#900).
        guest=None,
        # What belongs to the running application, not to a copy made for a test.
        host_ports={},
        chosen_ports={},
        listen_all=False,
        emergency=[],
        abandoned_on=[],
        recovery_failed={},
        closed_off=None,
        keep_stopped=False,
        cut_off={},
        started_at=None,
        message="",
        production_network=ProductionNetwork(
            **{name: getattr(source, name) for name in KEPT_FOR_PRODUCTION}
        ).model_dump(),
        address=None,
        network=NetworkPolicy(egress=Egress.NONE).model_dump(),
        connections=[],
        wiring=[],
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
        has_data=False,
        kept_volumes=[],
        guest=None,  # the sandbox's machine goes with the sandbox (#900)
        host_ports={},  # the port it gave way to is the application's again
        expires_at=None,
        sandbox_of=None,
        production_network=None,
        name=sandbox.name.replace(" (Sandbox)", ""),
        i18n={},
    )
    if sandbox.production_network is not None:
        data.update(sandbox.production_network.model_dump())
    return Workload.model_validate(data)


# What every managed host already listens on: SSH, OpsTend's web app and cluster port.
TAKEN_PORTS = {(22, "tcp"): "SSH", (8443, "tcp"): "OpsTend", (47471, "tcp"): "OpsTend"}
# What a server passes on to its virtual machines from (`host_forward.NODE_PORTS`).
PASSED_ON = range(47500, 47600)


def own_ports(w: Workload) -> list[tuple[int, str]]:
    """The application's own ports it publishes, as its containers know them."""
    return [
        (p.container, p.protocol)
        for s in w.services
        for p in s.ports
        if p.exposure in (Exposure.LAN, Exposure.PUBLIC)
    ]
