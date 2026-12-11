"""The file format of `opstend plan` and `opstend apply` (like a Compose file).

Every field has a description: the reference in docs/reference/apply.md and the
JSON schema for editors are generated from these models.

Secrets are never written into the file. Each one names an environment variable or
a file, so the file itself can live in Git.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from opstend.config import DirectoryMode

VERSION = "opstend/v1"
NAME = r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$"
ADDRESS = r"^[A-Za-z0-9.:-]{1,253}$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Secret(Strict):
    """Where a secret comes from: exactly one of `env` or `file`."""

    env: str | None = Field(default=None, description="Name of an environment variable")
    file: str | None = Field(
        default=None, description="Path of a file; relative paths start at the YAML file"
    )

    @model_validator(mode="after")
    def _one(self) -> Secret:
        if bool(self.env) == bool(self.file):
            raise ValueError("a secret needs exactly one of 'env' or 'file'")
        return self

    def read(self, base: Path, strip: bool = True) -> str:
        if self.env:
            value = os.environ.get(self.env)
            if not value:
                raise ValueError(f"the environment variable {self.env} is empty or not set")
            return value
        path = Path(os.path.expanduser(self.file or ""))
        text = (path if path.is_absolute() else base / path).read_text()
        return text.strip() if strip else text


class Admin(Strict):
    name: str = Field(default="admin", description="User name of the first administrator")
    password: Secret = Field(description="At least 12 characters")
    directory: DirectoryMode = Field(
        default="directory",
        description="Grethel Labs Directory, your own FreeIPA server, or disabled",
    )


class Setup(Strict):
    """What to do with a freshly installed OpsTend. Ignored once it is set up."""

    admin: Admin | None = Field(default=None, description="Start a new OpsTend with this account")
    join: Secret | None = Field(
        default=None,
        description="Join an existing OpsTend with a connection code created there",
    )
    name: str = Field(
        default="", pattern=rf"{NAME}|^$", description="With `join`: another name for this node"
    )

    @model_validator(mode="after")
    def _one(self) -> Setup:
        if bool(self.admin) == bool(self.join):
            raise ValueError("setup needs exactly one of 'admin' (new) or 'join' (existing)")
        return self


class NewNode(Strict):
    """A freshly installed OpsTend that this one should take in."""

    address: str = Field(pattern=ADDRESS)
    fingerprint: str = Field(description="`opstend fingerprint https <address>`")
    setup_code: Secret = Field(description="`sudo opstend setup-code` on the new node")
    port: int = Field(default=8443, ge=1, le=65535, description="Web port of the new node")
    name: str = Field(default="", pattern=rf"{NAME}|^$")


class Login(Strict):
    user: str = Field(default="root", description="SSH user; it must be root or may use sudo")
    password: Secret | None = None
    key: Secret | None = Field(default=None, description="Private SSH key (without passphrase)")

    @model_validator(mode="after")
    def _one(self) -> Login:
        if not self.password and not self.key:
            raise ValueError("a login needs 'password' or 'key'")
        return self


class Vpn(Strict):
    type: Literal["opstend", "wireguard", "connected"] = Field(
        default="opstend",
        description="OpsTend's VPN, your own WireGuard server (`config`), or already connected",
    )
    config: Secret | None = Field(
        default=None, description="`wireguard`: the client configuration your server made"
    )
    address: str | None = Field(
        default=None, description="`connected`: the host's address in your VPN, if not `address`"
    )
    direction: Literal["auto", "peer_dials", "hub_dials"] = Field(
        default="auto",
        description="Who opens the tunnel: the new host (needs a port forward) or your side",
    )
    endpoint: str | None = Field(
        default=None, description="Public host:port of your network, with a port forward"
    )
    access: Literal["cluster", "network"] = Field(
        default="cluster",
        description="What the host may reach: only OpsTend (cluster) or your local networks",
    )

    @model_validator(mode="after")
    def _needs(self) -> Vpn:
        if self.type == "wireguard" and self.config is None:
            raise ValueError("vpn type 'wireguard' needs 'config'")
        return self


class Host(Strict):
    """A Linux server that becomes an OpsTend node."""

    name: str = Field(pattern=NAME, description="Name of the node")
    address: str = Field(pattern=ADDRESS)
    fingerprint: str = Field(
        description="SSH host key fingerprint, `SHA256:…`: `opstend fingerprint ssh <address>`"
    )
    login: Login = Field(description="Used once for the installation, never stored")
    port: int = Field(default=22, ge=1, le=65535)
    external: bool = Field(
        default=False, description="Outside your network: connected through the site VPN"
    )
    trust: Literal["managed", "member"] = Field(
        default="managed",
        description="External hosts: `managed` only carries out; `member` may get a vote and take "
        "over applications",
    )
    vpn: Vpn = Field(default_factory=Vpn)


class Proxmox(Strict):
    """A Proxmox VE node or cluster, connected with a least-privilege token."""

    name: str = Field(description="The node's host name, as Proxmox calls it")
    address: str = Field(pattern=r"^[A-Za-z0-9.-]{1,253}$")
    fingerprint: str = Field(description="`opstend fingerprint https <address> --port 8006`")
    password: Secret = Field(description="root@pam password, used once to create the token")
    port: int = Field(default=8006, ge=1, le=65535)
    site: str = "default"


class ProxmoxCluster(Strict):
    """Join standalone Proxmox nodes (listed under `proxmox`) into one HA cluster."""

    name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9-]{0,14}$")
    nodes: list[str] = Field(
        min_length=2, max_length=32, description="Names from `proxmox`; the first creates it"
    )


class App(Strict):
    """An application from the catalog."""

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,40}$", description="Unique and permanent")
    app: str = Field(description="Catalog id, for example `uptime-kuma`")
    name: str | None = None
    host: str | None = Field(
        default=None,
        description="Host name; empty: OpsTend chooses. A change moves the running application",
    )
    environment: Literal["production", "sandbox"] = "production"
    settings: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, Secret] = Field(default_factory=dict, description="By setting name")
    address: str | None = Field(
        default=None, description="Fixed LAN address that moves along, for example 192.168.1.60/24"
    )


class PublicEntry(Strict):
    """The public entry: what serves applications under their host names over HTTPS.
    Either OpsTend runs it (`hosts`), or it is a reverse proxy of your own (`external`).
    """

    hosts: list[str] = Field(
        default_factory=list,
        max_length=2,
        description="Host names where OpsTend runs the entry (Caddy); one, or two",
    )
    external: bool = Field(
        default=False,
        description="A reverse proxy of your own is the entry; OpsTend only lists the routes",
    )
    acme_directory: str | None = Field(
        default=None,
        description="ACME directory (RFC 8555) of the certificate authority; empty: Let's Encrypt",
    )
    acme_email: str = Field(default="", description="Contact address for the authority")
    acme_root: str = Field(
        default="",
        description="Root certificate (PEM) of an authority of your own, such as step-ca",
    )
    public_addresses: list[str] = Field(
        default_factory=list,
        max_length=4,
        description="IPv4 addresses the internet reaches the entry at (your router's, usually)",
    )
    image: str | None = Field(
        default=None,
        max_length=400,
        pattern=r"^(|[a-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64})$",
        description=(
            "An image of your own with Caddy 2, named by its digest "
            "(registry/name@sha256:…); it is checked before anything changes and OpsTend "
            "offers no updates for it. Empty: the image OpsTend provides. Left out: "
            "whatever the entry runs stays"
        ),
    )

    @model_validator(mode="after")
    def _one(self) -> PublicEntry:
        if self.external and self.hosts:
            raise ValueError("public_entry: either 'hosts' or 'external', not both")
        return self


class Publication(Strict):
    """An application's port served under a host name by the public entry."""

    hostname: str = Field(
        pattern=r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$",
        description="Full host name in lowercase, for example media.example.org",
    )
    app: str = Field(description="Id of the application, as under `apps`")
    service: str | None = Field(
        default=None, description="Service of the application; needed if it offers several ports"
    )
    port: int | None = Field(default=None, ge=1, le=65535)
    access: list[str] = Field(
        default_factory=list,
        description="Address ranges that may open it, such as 192.168.1.0/24; empty: anyone",
    )
    certificate: Literal["acme", "internal"] = Field(
        default="acme",
        description="`acme`: from the entry's certificate authority. `internal`: from Caddy's "
        "own authority, for names that are not public",
    )


class File(Strict):
    opstend: Literal["opstend/v1"] = Field(description="Format version")
    setup: Setup | None = None
    nodes: list[NewNode] = Field(default_factory=list)
    hosts: list[Host] = Field(default_factory=list)
    proxmox: list[Proxmox] = Field(default_factory=list)
    proxmox_clusters: list[ProxmoxCluster] = Field(default_factory=list)
    apps: list[App] = Field(default_factory=list)
    public_entry: PublicEntry | None = None
    publications: list[Publication] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique(self) -> File:
        for section, key in (
            ("hosts", "name"),
            ("proxmox", "name"),
            ("apps", "id"),
            ("publications", "hostname"),
        ):
            values = [getattr(x, key) for x in getattr(self, section)]
            doubled = sorted({v for v in values if values.count(v) > 1})
            if doubled:
                raise ValueError(f"{section}: {', '.join(doubled)} appears more than once")
        known = {p.name for p in self.proxmox}
        for cluster in self.proxmox_clusters:
            missing = [n for n in cluster.nodes if n not in known]
            if missing:
                raise ValueError(
                    f"proxmox_clusters.{cluster.name}: {', '.join(missing)} is not listed under proxmox"
                )
        return self


def load(path: Path) -> File:
    import yaml

    data = yaml.safe_load(path.read_text()) or {}
    return File.model_validate(data)
