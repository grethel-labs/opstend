"""Node configuration (`/etc/opstend/opstend.yaml`).

Secrets never live in this file. Integrations point to files under
`/etc/opstend/secrets/` (mode 0600, owned by the opstend user) or to
systemd credentials.
"""

from __future__ import annotations

import logging
import os
import socket
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

log = logging.getLogger("opstend.config")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NodeConfig(Strict):
    id: str = Field(default_factory=lambda: f"node-{socket.gethostname()}")
    name: str = Field(default_factory=socket.gethostname)
    address: str = "127.0.0.1"
    site: str = "default"
    labels: dict[str, str] = Field(default_factory=dict)
    manage_self: bool = True  # inventory, patches and workloads for this machine via the agent


class Listen(Strict):
    web: str = "127.0.0.1:8443"
    cluster: str = "0.0.0.0:47471"


class ClusterConfig(Strict):
    name: str = "opstend"
    peers: dict[str, str] = Field(default_factory=dict)  # node id -> https://addr:47471
    voters: list[str] = Field(default_factory=list)
    join_token_file: str = "/etc/opstend/secrets/join-token"  # noqa: S105 - a path
    # Renew this node's certificate this many days before it ends (default: 30 to 39).
    renew_within_days: int | None = Field(default=None, ge=1, le=90)
    # Key exchange between nodes: "required" accepts only the post-quantum hybrid group
    # (where Python can choose groups, see opstend.tlsgroups); "preferred" also accepts a
    # classical group, for a node whose OpenSSL lacks the hybrid one.
    post_quantum: Literal["required", "preferred"] = "required"
    # A node that has no leader and reaches no other node looks for them on the cluster
    # port of its own private network (at most a /22), after a router change for example.
    search_moved_nodes: bool = True


class ProxmoxIntegration(Strict):
    name: str
    url: str
    token_id: str
    token_secret_file: str
    cluster: str = "pve"
    cert_file: str | None = None
    site: str = "default"


class UnifiIntegration(Strict):
    """Deprecated: read as an entry of `integrations.network` with `type: unifi`."""

    name: str
    url: str
    username: str
    password_file: str
    site: str = "default"
    unifi_site: str = "default"
    unifi_os: bool = True
    cert_file: str | None = None


class LinuxIntegration(Strict):
    name: str
    address: str
    ssh_user: str = "opstend"
    ssh_key_file: str = "/etc/opstend/secrets/ssh_ed25519"
    known_hosts: str = "/etc/opstend/known_hosts"
    site: str = "default"
    local: bool = False


class NetworkSourceConfig(Strict):
    """A network source (see opstend.network.sources). Which fields count depends on
    `type`; secrets are files."""

    type: Literal["unifi", "snmp", "opnsense", "openwrt", "mikrotik"]
    name: str
    site: str = "default"
    url: str | None = None
    cert_file: str | None = None
    username: str | None = None
    password_file: str | None = None
    api_key: str | None = None
    api_key_file: str | None = None
    unifi_private: bool = False
    api_secret_file: str | None = None
    unifi_site: str = "default"
    unifi_os: bool = True
    address: str | None = None
    port: int = Field(default=161, ge=1, le=65535)
    version: Literal["2c", "3"] = "3"
    community_file: str | None = None
    user: str | None = None
    auth_protocol: Literal["sha256", "sha512", "sha384", "sha224", "sha", "md5"] = "sha256"
    auth_password_file: str | None = None
    priv_protocol: Literal["aes128", "aes256", "aes192", "des", "none"] = "aes128"
    priv_password_file: str | None = None
    context: str = ""

    @model_validator(mode="after")
    def _complete(self) -> NetworkSourceConfig:
        need = {
            "unifi": ("url", "api_key_file")
            if self.api_key_file
            else ("url", "username", "password_file"),
            "opnsense": ("url", "api_key", "api_secret_file"),
            "openwrt": ("url", "username", "password_file"),
            "mikrotik": ("url", "username", "password_file"),
            "snmp": ("address", "community_file")
            if self.version == "2c"
            else ("address", "user", "auth_password_file"),
        }[self.type]
        empty = [k for k in need if not getattr(self, k)]
        if empty:
            raise ValueError(f"network source {self.name} ({self.type}) needs {', '.join(empty)}")
        if self.type == "unifi" and self.api_key_file and (self.username or self.password_file):
            raise ValueError("use either a UniFi API key or a local login")
        if (
            self.type == "unifi"
            and self.unifi_private
            and (not self.unifi_os or not self.api_key_file)
        ):
            raise ValueError("private API key authentication requires UniFi OS and api_key_file")
        return self


class Integrations(Strict):
    proxmox: list[ProxmoxIntegration] = Field(default_factory=list)
    # Deprecated: still read, and taken over into `network` when loaded.
    unifi: list[UnifiIntegration] = Field(default_factory=list)
    linux: list[LinuxIntegration] = Field(default_factory=list)
    network: list[NetworkSourceConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def _take_over_unifi(self) -> Integrations:
        """Entries under the old key `unifi` become network sources of type unifi."""
        names = {n.name for n in self.network}
        for u in self.unifi:
            if u.name in names:
                continue
            log.warning(
                "integrations.unifi is deprecated: %s is read as a network source; "
                "move it to integrations.network with type: unifi",
                u.name,
            )
            self.network.append(
                NetworkSourceConfig(
                    type="unifi",
                    name=u.name,
                    site=u.site,
                    url=u.url,
                    username=u.username,
                    password_file=u.password_file,
                    unifi_site=u.unifi_site,
                    unifi_os=u.unifi_os,
                    cert_file=u.cert_file,
                )
            )
        return self


class ZorecConfig(Strict):
    """A first model for Zorec; afterwards it is managed in Settings → AI."""

    provider: str = "none"  # none | openai | ollama | anthropic | local (= ollama)
    label: str | None = None
    model: str | None = None
    url: str | None = None
    api_key_file: str | None = None
    ca_file: str | None = None  # trust a private CA (PEM)
    context_tokens: int = 8192
    local: bool | None = None  # data stays in your network; default: true for ollama


class AgentConfig(Strict):
    consoles: bool = True  # administrators may open root consoles on this host


class UpdatesConfig(Strict):
    check: bool = True  # ask GitHub for new OpsTend releases
    channel: Literal["stable", "preview"] = "stable"
    # How long a self-update announces the restart. Five minutes; shorter only in tests
    # (the lab), longer if people need more time.
    announce_seconds: int = Field(default=300, ge=10, le=900)


DirectoryMode = Literal["directory", "own", "disabled"]


class DirectoryConfig(Strict):
    hostname: str = Field(
        max_length=253,
        pattern=r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$",
        description="FreeIPA's fully qualified hostname, also verified in its HTTPS certificate",
    )
    address: IPv4Address = Field(description="Private IPv4 address of the FreeIPA HTTPS listener")
    ca_file: str = Field(description="Trusted FreeIPA CA certificate in PEM format")
    ca_sha256: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="SHA-256 of the CA certificate in DER form"
    )
    username: str | None = Field(
        default=None,
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$",
        description="Optional dedicated FreeIPA account with read access to inventory",
    )
    password_file: str | None = Field(
        default=None, description="Protected file or service credential for that read-only account"
    )

    @model_validator(mode="after")
    def private_connection(self) -> DirectoryConfig:
        private = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        if not any(self.address in IPv4Network(cidr) for cidr in private):
            raise ValueError("directory.address must be RFC 1918 IPv4")
        if (
            bool(self.username) != bool(self.password_file)
            or (self.username or "").lower() == "admin"
        ):
            raise ValueError("use a dedicated read-only directory account and password file")
        return self


class ManagedDirectoryConfig(DirectoryConfig):
    realm: str = Field(
        max_length=253,
        pattern=r"^[A-Z0-9]+(?:[.-][A-Z0-9]+)*$",
        description="Kerberos realm of the staged private Directory deployment",
    )

    @model_validator(mode="after")
    def matches_realm(self) -> ManagedDirectoryConfig:
        domain = self.hostname.partition(".")[2]
        if self.realm != domain.upper() or not domain.endswith(
            (".internal", ".home.arpa", ".test")
        ):
            raise ValueError("the managed Directory hostname must belong to its private realm")
        return self


class Config(Strict):
    node: NodeConfig = Field(default_factory=NodeConfig)
    data_dir: str = "/var/lib/opstend"
    listen: Listen = Field(default_factory=Listen)
    cluster: ClusterConfig = Field(default_factory=ClusterConfig)
    integrations: Integrations = Field(default_factory=Integrations)
    directory: DirectoryConfig | None = Field(
        default=None, description="Private connection to the fleet FreeIPA directory"
    )
    managed_directory: ManagedDirectoryConfig | None = Field(
        default=None, description="Staged Grethel Labs Directory on this OpsTend node"
    )
    zorec: ZorecConfig = Field(default_factory=ZorecConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    updates: UpdatesConfig = Field(default_factory=UpdatesConfig)
    discovery_subnets: list[str] = Field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path | None) -> Config:
        if path is None or not Path(path).exists():
            return cls()
        data = yaml.safe_load(Path(path).read_text()) or {}
        return cls.model_validate(data)


def read_secret(path: str | None) -> str | None:
    """Read a secret file and refuse files other users can read."""
    if not path:
        return None
    creds = os.environ.get("CREDENTIALS_DIRECTORY")
    candidate = (
        Path(creds) / Path(path).name if creds and not Path(path).is_absolute() else Path(path)
    )
    st = candidate.stat()
    # Readable for the service only: 0600, or 0640 with the service's own group
    # (root:opstend, so the unprivileged service can read but not change it).
    if st.st_mode & 0o007 or (st.st_mode & 0o070 and st.st_gid != os.getgid()):
        raise PermissionError(
            f"{candidate} must be readable only by OpsTend (chmod 600, or 640 with group opstend)"
        )
    return candidate.read_text().strip()
