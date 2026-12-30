"""Shared domain model.

Every object that OpsTend shows or acts on is one of these types. Adapters
translate native APIs (Proxmox, Podman, libvirt, network sources such as UniFi, SNMP or
OPNsense) into this model, so the UI, the automation and Zorec work the same way on
every platform.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from opstend import i18n
from opstend.entry.endpoint import Endpoint, PathRule, SignIn, endpoint_of
from opstend.entry.trust import TargetTrust


def utcnow() -> datetime:
    return datetime.now(UTC)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=False, use_enum_values=True)


class Stored(Model):
    """An object the cluster keeps in its replicated store.

    A newer version may have added fields. A node that is behind (during a rolling
    update, or after it was away) must still read the object, so unknown fields are
    ignored here. What people, files and models send in stays strict (`Model`).
    """

    model_config = ConfigDict(extra="ignore", frozen=False, use_enum_values=True)


class Localized(Stored):
    """A stored object whose texts can be rendered in each reader's language."""

    i18n: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _capture_texts(cls, data: Any) -> Any:
        if isinstance(data, dict):
            found = i18n.capture(data)
            if found:
                data = {**data, "i18n": {**data.get("i18n", {}), **found}}
        return data

    def stored_text(self, field: str) -> str:
        """A text of this object as `tr` made it, to build another text from it: unlike
        the plain field, it can still be told in each reader's language."""
        return i18n.stored(getattr(self, field), self.i18n.get(field))

    def remember_texts(self, *fields: str) -> None:
        """Keep templates of texts assigned after construction. A field that now holds
        other plain text (cleared, or written by a person) drops its old template, which
        would otherwise still be shown. A text as it was loaded keeps its template."""
        for field in fields:
            value = getattr(self, field)
            if isinstance(value, i18n.I18nStr):
                self.i18n[field] = value.meta()
            elif field in self.i18n and not i18n.renders(self.i18n[field], value):
                del self.i18n[field]


class Health(StrEnum):
    OK = "ok"
    WARNING = "warning"
    CRITICAL = "critical"
    UNKNOWN = "unknown"
    MAINTENANCE = "maintenance"


class Observed(Stored):
    """When and from where a fact was read. Stale facts are shown as stale."""

    source: str
    observed_at: datetime = Field(default_factory=utcnow)
    max_age_s: int = 300

    def is_stale(self, now: datetime | None = None) -> bool:
        now = now or utcnow()
        return (now - self.observed_at).total_seconds() > self.max_age_s


class Resources(Stored):
    cpu_cores: float = 0
    memory_mb: int = 0
    disk_gb: int = 0
    gpu: int = 0


class Usage(Stored):
    cpu_pct: float | None = None
    memory_mb: int | None = None
    disk_gb: int | None = None


# --- Cluster ---------------------------------------------------------------


class NodeState(StrEnum):
    JOINING = "joining"
    HEALTHY = "healthy"
    SUSPECT = "suspect"
    DOWN = "down"
    DRAINING = "draining"
    LEFT = "left"


# How long a node may be silent before the cluster calls it suspect, and then down. A
# node that has heard from no leader for DOWN_AFTER acts for its own machine only
# (see selfmanage.island).
SUSPECT_AFTER = timedelta(seconds=30)
DOWN_AFTER = timedelta(seconds=90)


class Trust(StrEnum):
    """How far a node is trusted, independent of where it is."""

    MEMBER = "member"  # part of the fleet in full: may vote, may take over applications
    MANAGED = "managed"  # only carries out and reports about itself


def trust_of(labels: dict[str, str]) -> Trust:
    """The trust a person chose; without a choice, a node at another site is only managed."""
    chosen = labels.get("trust")
    if chosen in (Trust.MEMBER, Trust.MANAGED):
        return Trust(chosen)
    return Trust.MANAGED if labels.get("external") == "yes" else Trust.MEMBER


class Node(Stored):
    """A machine running the OpsTend agent."""

    id: str
    name: str
    address: str
    version: str = ""
    state: NodeState = NodeState.JOINING
    voter: bool = False
    # In a voter set of even size, the voter that got its vote last counts half (see
    # cluster.quorum): the others decide without it, it never decides alone.
    half_vote: bool = False
    capacity: Resources = Field(default_factory=Resources)
    usage: Usage = Field(default_factory=Usage)
    labels: dict[str, str] = Field(default_factory=dict)
    site: str = "default"
    last_seen: datetime = Field(default_factory=utcnow)
    host_id: str | None = None
    cert_expires: datetime | None = None
    # The newest copy of OpsTend's state this node holds (see disaster.copies).
    recovery_copy: str | None = None
    # How the last update of OpsTend on this node went (see updates.selfupdate).
    update_result: dict[str, Any] | None = None
    # Why the node's configuration file does not say its followed address, {} where it
    # does (see cluster.own_address).
    address_note: dict[str, str] = Field(default_factory=dict)
    # Names of the data keys this node holds (see cluster.datakey); no key itself.
    data_keys: list[str] = Field(default_factory=list)
    # What this node's version can do that others rely on, e.g. "fence".
    features: list[str] = Field(default_factory=list)
    # The Python it runs on: {"version": "3.15.2", "own": True} where OpsTend brought it.
    python: dict[str, Any] | None = None
    # What its web app serves: names, network, whether OpsTend may replace the
    # certificate (see `cluster.webauthority`).
    web: dict[str, Any] | None = None


# --- Compute ---------------------------------------------------------------


class Platform(StrEnum):
    PROXMOX = "proxmox"
    LINUX = "linux"
    UNIFI = "unifi"


class HostDevice(Stored):
    """A device a workload can be given: GPU, USB, display output, serial port, audio."""

    id: str
    kind: str  # gpu | usb | display | serial | audio | pci
    name: str
    path: str | None = None
    vendor: str | None = None  # hex vendor id
    product: str | None = None  # hex product id
    driver: str | None = None
    in_use_by: str | None = None
    # Set while a plan is made: the one part of the application that gets this device.
    only_for: str | None = None
    # A GPU's memory in MiB, as its driver says it (amdgpu); None when it does not say.
    # GTT is system memory the GPU uses; on a GPU without much VRAM of its own it is
    # where a model goes, outside any container's memory limit.
    vram_total_mb: int | None = None
    vram_used_mb: int | None = None
    gtt_total_mb: int | None = None
    gtt_used_mb: int | None = None


class Facts(Stored):
    """What a host offers beyond its size, as the machine itself says, for placement.
    A value that is None has not been read: it is unknown, never "no".
    """

    cpu_features: list[str] | None = None  # instruction sets every core has
    podman: str | None = None  # its version; empty when it is not installed
    storage_free_gb: int | None = None  # free where Podman keeps its data
    labels: dict[str, str] | None = None  # of the OpsTend node that runs on it
    # Names on the internet and whether the host reached them (see `opstend.reach`).
    reach: dict[str, bool] | None = None
    # The version of Proxmox VE on it; empty when it is not a Proxmox VE server.
    proxmox: str | None = None
    # Whether libvirt is installed and whether the machine has KVM (None: not read).
    libvirt: bool | None = None
    kvm: bool | None = None
    # What a virtual machine needs on it and is not there: "qemu-img", "seed-tool" (the
    # tool that makes the cloud-init disk). None: not read (also an older agent).
    vm_missing: list[str] | None = None
    # Whether Podman can give each container user ids of its own (see
    # `hostprep.gives_id_ranges`). None: not read.
    id_ranges: bool | None = None
    # A range of user ids for application containers that is too small and can be widened
    # (see `hostprep.widenings`): file -> [first id, old count, new count].
    id_widening: dict[str, list[int]] | None = None
    # One could be widened, but the OpsTend on the host is older than that.
    id_widening_waits: bool = False


class ProxmoxSide(Stored):
    """What Proxmox itself reports about a machine that is also a Linux host OpsTend runs
    on (`core.machines`): shown next to what the agent reports, nothing is dropped."""

    id: str
    cluster: str | None = None
    version: str = ""
    health: Health = Health.UNKNOWN
    capacity: Resources = Field(default_factory=Resources)
    usage: Usage = Field(default_factory=Usage)
    managed_by: str | None = None
    observed: Observed | None = None


class Host(Stored):
    """A managed system: a Proxmox node or a Linux server."""

    id: str
    name: str
    platform: Platform
    address: str
    site: str = "default"
    os: str = ""
    version: str = ""
    health: Health = Health.UNKNOWN
    capacity: Resources = Field(default_factory=Resources)
    usage: Usage = Field(default_factory=Usage)
    cluster: str | None = None
    managed_by: str | None = None
    observed: Observed | None = None
    tags: list[str] = Field(default_factory=list)
    devices: list[HostDevice] = Field(default_factory=list)
    # Why the list of updates may be incomplete: "tools" (a program for looking is not
    # installed), "refresh" (the package lists cannot be fetched), "list" (the package
    # manager failed), "sandbox" (pacman's download sandbox cannot work in this
    # container) or "fetching" (the lists were never fetched yet). Empty when the list
    # can be trusted.
    update_problem: str = ""
    needs_reboot: bool = False  # an installed update takes effect only after a reboot
    # apt: the packages installing all waiting updates, or only the security updates,
    # would remove. Such an update waits for a person to approve, and the preview names
    # them.
    update_removes: list[str] = Field(default_factory=list)
    security_update_removes: list[str] = Field(default_factory=list)
    # The MAC addresses of its network cards: a VM or container that has one of them is
    # this machine (the way back of its updates, updates.host_way_back).
    macs: list[str] = Field(default_factory=list)
    facts: Facts | None = None
    # The machine's own name, when the host is shown under the name of the OpsTend node
    # that runs on it (see `core.host_names`). Empty otherwise: then `name` is that name.
    hostname: str = ""
    # Set where one machine is known twice (a Linux host that is a Proxmox node as well,
    # `core.machines`): the other ids that lead here, and what Proxmox reports.
    aliases: list[str] = Field(default_factory=list)
    proxmox: ProxmoxSide | None = None


class GuestKind(StrEnum):
    VM = "vm"
    LXC = "lxc"
    CONTAINER = "container"


class GuestState(StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"
    PAUSED = "paused"
    UNKNOWN = "unknown"


class Nic(Stored):
    name: str
    mac: str | None = None
    bridge: str | None = None
    vlan: int | None = None
    ips: list[str] = Field(default_factory=list)
    firewall: bool = False


class Snapshot(Stored):
    name: str
    created_at: datetime | None = None
    description: str = ""


class Guest(Stored):
    """A VM, LXC or container. The same actions apply on every platform."""

    id: str
    host_id: str
    kind: GuestKind
    native_id: str
    name: str
    state: GuestState = GuestState.UNKNOWN
    capacity: Resources = Field(default_factory=Resources)
    usage: Usage = Field(default_factory=Usage)
    # What it is held at least (a VM's ballooning minimum, else all of its memory; 0 for
    # a container, whose memory is a limit). None where the platform does not say.
    memory_min_mb: int | None = None
    onboot: bool = False  # starts when its host does
    nics: list[Nic] = Field(default_factory=list)
    snapshots: list[Snapshot] = Field(default_factory=list)
    template: bool = False
    tags: list[str] = Field(default_factory=list)
    image: str | None = None
    uptime_s: int | None = None
    observed: Observed | None = None
    # Set when `host_id` was replaced by the id of the machine that is both the Linux host
    # and the Proxmox node (`core.machines`): the id of the Proxmox node it runs on.
    hypervisor: str | None = None


# --- Network ---------------------------------------------------------------


class DeviceKind(StrEnum):
    GATEWAY = "gateway"
    SWITCH = "switch"
    ACCESS_POINT = "ap"
    OTHER = "other"


class Lldp(Stored):
    chassis: str
    port: str
    name: str | None = None


class Port(Stored):
    index: int
    name: str
    up: bool = False
    speed_mbps: int | None = None
    max_speed_mbps: int | None = None
    full_duplex: bool = True
    poe_watts: float | None = None
    poe_enabled: bool = False
    native_vlan: int | None = None
    tagged_vlans: list[int] = Field(default_factory=list)
    profile: str | None = None
    rx_errors: int = 0
    tx_errors: int = 0
    lldp: Lldp | None = None
    is_uplink: bool = False


class Device(Stored):
    """A network device such as a gateway, switch or access point."""

    id: str
    name: str
    kind: DeviceKind
    mac: str
    model: str = ""
    address: str | None = None
    firmware: str = ""
    upgrade_to: str | None = None
    health: Health = Health.UNKNOWN
    ports: list[Port] = Field(default_factory=list)
    uplink_mac: str | None = None
    uplink_port: int | None = None
    poe_budget_watts: float | None = None
    site: str = "default"
    observed: Observed | None = None
    # The network sources that report this device (ids, see opstend.network.sources).
    sources: list[str] = Field(default_factory=list)
    # Further MAC addresses of the device (other interfaces), and its LLDP chassis id
    # when that is not a MAC address: what merging and the network graph match on.
    macs: list[str] = Field(default_factory=list)
    chassis_id: str | None = None


# `Network.purpose` of the addresses a router hands out to people who dial in: not a VLAN.
REMOTE_ACCESS = "remote-access"


class Network(Stored):
    id: str
    name: str
    vlan: int | None = None
    subnet: str | None = None
    gateway: str | None = None
    dhcp_start: str | None = None
    dhcp_stop: str | None = None
    purpose: str = "corporate"
    isolated: bool = False
    # The kind of network source that reports it (unifi, snmp, opnsense, …) and which one.
    source: str = ""
    source_id: str = ""


class Client(Stored):
    mac: str
    name: str | None = None
    ip: str | None = None
    network_id: str | None = None
    vlan: int | None = None
    device_mac: str | None = None
    port: int | None = None
    wired: bool = True
    signal_dbm: int | None = None
    guest_id: str | None = None
    last_seen: datetime | None = None
    sources: list[str] = Field(default_factory=list)


class RuleAction(StrEnum):
    ALLOW = "allow"
    DROP = "drop"


class FirewallRule(Stored):
    id: str
    name: str
    action: RuleAction
    src: str = "any"
    dst: str = "any"
    protocol: str = "any"
    ports: str | None = None
    enabled: bool = True
    order: int = 1000
    source: str = ""
    source_id: str = ""


class PortForward(Stored):
    """Traffic that arrives on a gateway's port and is sent on to a machine inside."""

    id: str
    name: str = ""
    protocol: str = "tcp"
    interface: str = ""
    external_port: str = ""  # a port or range, as the source says
    target: str = ""  # the address inside
    target_port: str = ""
    enabled: bool = True
    source: str = ""
    source_id: str = ""


class Tunnel(Stored):
    """A VPN connection between two places: from a host or gateway (`a_host`) to another
    host, or to an address outside (`b_host`). `up` is None when nobody reports its state.
    """

    id: str
    name: str
    kind: str = "wireguard"
    a_host: str
    b_host: str
    networks: list[str] = Field(default_factory=list)
    up: bool | None = True
    handshake_at: datetime | None = None
    source: str = ""  # vpn (OpsTend's site VPN) or the type of a network source
    source_id: str = ""
    remote: str | None = None  # the other side's public address, where known


class PublicationState(StrEnum):
    LIVE = "live"  # the entry routes the name to the application
    WITHDRAWN = "withdrawn"  # kept, but the entry no longer serves the name


class PublicationStatus(Localized):
    """What OpsTend last saw of a public entry, looked at from the entry node."""

    checked_at: datetime | None = None
    addresses: list[str] = Field(default_factory=list)  # what the name resolves to
    dns_ok: bool | None = None  # None: could not be told
    serving: bool | None = None  # the entry answers for the name over HTTPS
    certificate_until: datetime | None = None
    certificate_issuer: str = ""
    requests: int | None = None  # since the entry last started
    # The target's own certificate (`upstream_https`): whether it passes `upstream_trust`
    # (None: could not be told), how it could be checked if not, or why it cannot.
    target_ok: bool | None = None
    target_found: TargetTrust | None = None
    target_why: str = ""
    # Whether the entry's host can connect to the target, asked from the entry's own
    # networks (None: unknown, e.g. a forwarded TCP or UDP port), and why it cannot.
    target_reached: bool | None = None
    target_unreached: Literal["", "timeout", "refused", "no_route"] = ""
    error: str = ""
    # Good to know about a publication that works, only not for everyone.
    note: str = ""


class Publication(Stored):
    """A port in the fleet made reachable under a host name through the public entry:
    of an application, a hypervisor guest, a host or a private address (`endpoint`)."""

    id: str
    hostname: str
    service_id: str
    proxy_host: str  # host id of the (first) entry node
    target: str  # where the entry sends requests: address:port, worked out from `endpoint`
    tunnel_id: str | None = None
    tls: bool = True
    public: bool = False  # anyone may open it; False: only `access`
    # What it leads to. Read from `workload_id`/`service`/`port` where it is not stored.
    endpoint: Endpoint
    # http: through the entry's reverse proxy, with a certificate. tcp/udp: the entry's
    # host forwards `public_port` to the target as it is (no certificate, no sign-in).
    protocol: Literal["http", "tcp", "udp"] = "http"
    public_port: int | None = Field(default=None, ge=1, le=65535)
    # http only: the target itself speaks HTTPS, and what its certificate is checked
    # against. None: published before that was asked, not checked (`opstend.entry.trust`).
    upstream_https: bool = False
    upstream_trust: TargetTrust | None = None
    sign_in: SignIn = Field(default_factory=SignIn)
    # http only: paths this name blocks or opens only after sign-in (`opstend.entry.paths`),
    # and which groups may pass there (empty: anyone who can sign in).
    paths: list[PathRule] = Field(default_factory=list)
    path_groups: list[str] = Field(default_factory=list)
    # The application and its port (kind=workload only; kept for readers that know no
    # endpoint).
    workload_id: str | None = None
    service: str | None = None
    port: int | None = None
    # Address ranges that may open it; empty: anyone.
    access: list[str] = Field(default_factory=list)
    # Where its certificate comes from: the ACME CA of the entry, or Caddy's own CA.
    certificate: str = "acme"
    max_upload_mb: int = 1024
    # Browsers are told to use HTTPS only (HSTS): set once a certificate was seen working.
    hsts: bool = False
    state: PublicationState = PublicationState.LIVE
    status: PublicationStatus = Field(default_factory=PublicationStatus)
    created_by: str = "system"
    created_at: datetime = Field(default_factory=utcnow)

    @model_validator(mode="before")
    @classmethod
    def _endpoint(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("endpoint"):
            data = {**data, "endpoint": endpoint_of(data)}
        return data

    @model_validator(mode="after")
    def _application_fields(self) -> Publication:
        e = self.endpoint
        if e.kind == "workload":
            self.workload_id, self.service, self.port = e.workload, e.service, e.port
        else:
            self.workload_id = self.service = self.port = None
        return self


# --- Services and deployment ----------------------------------------------


class Service(Localized):
    id: str
    name: str
    description: str = ""
    guest_id: str | None = None
    host_id: str | None = None
    health: Health = Health.UNKNOWN
    endpoints: list[str] = Field(default_factory=list)
    spec: dict[str, Any] | None = None
    core: bool = False
    version: str | None = None
    exposed: bool = False
    # Applications: which one, its latest check results (newest last) and what failed.
    workload_id: str | None = None
    checks: list[str] = Field(default_factory=list)
    detail: str = ""
    # Its port forwarders without a health check interval, on a Podman that cannot give
    # them one in place: they are made anew in the maintenance window.
    unchecked_forwarders: list[str] = Field(default_factory=list)
    # Volumes that hold data of an earlier container's user range (an OpsTend before
    # #579 made the container again): volume -> files, bytes, whether its owner is known.
    lost_data: dict[str, dict[str, Any]] = Field(default_factory=dict)
    # Restarts that changed nothing (`selfmanage.restarts`): how many, the first and the
    # last of them, from when they count, and the last one try given out of turn.
    restarts: int = 0
    restarting_since: datetime | None = None
    restarted_at: datetime | None = None
    restarts_reset_at: datetime | None = None
    freed_at: datetime | None = None
    # Since when its checks have passed without a miss; written when that begins.
    healthy_since: datetime | None = None
    # The last crashed container of it the node's agent started again: "container",
    # "exit_code" and "at" (seconds since 1970).
    recovered: dict[str, Any] = Field(default_factory=dict)
    # What other computers got from its published ports (`selfmanage.outside_view`):
    # "address:port" -> "state" and "by" (node ids).
    outside: dict[str, dict[str, Any]] = Field(default_factory=dict)


# --- Security ---------------------------------------------------------------


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class FindingKind(StrEnum):
    VULNERABILITY = "vulnerability"
    HARDENING = "hardening"
    EXPOSURE = "exposure"
    NETWORK = "network"
    CONFIGURATION = "configuration"


class Finding(Localized):
    id: str
    target: str
    kind: FindingKind
    severity: Severity
    title: str
    detail: str = ""
    cve: str | None = None
    package: str | None = None
    installed: str | None = None
    fixed: str | None = None
    kev: bool = False
    epss: float | None = None
    exposed: bool = False
    first_seen: datetime = Field(default_factory=utcnow)
    resolved_at: datetime | None = None
    recommendation: str | None = None
    action: str = ""  # a job OpsTend can prepare to fix it (POST .../{id}/fix)
    params: dict[str, str] = Field(default_factory=dict)  # of that job; empty: the host
    other_action: str = ""  # a second way out of it, with the same params


class Update(Stored):
    """An available update for any target: OS, Proxmox, firmware, app or OpsTend."""

    id: str
    target: str
    kind: str
    current: str
    available: str
    security: bool = False
    reboot: bool = False
    notes: str = ""
    # The source package it was built from, where the distribution's advisories name
    # that one (Alpine): libssl3 is fixed as openssl.
    source: str = ""
