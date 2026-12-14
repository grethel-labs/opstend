"""The kinds of network sources, the fields a person fills in for each, and building a
source from the configuration file or from what was added in the web app."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from opstend.i18n import tr
from opstend.network.sources import Action, NetworkSource, Read

# Who wins when two sources describe the same device: controllers know most, then
# routers and firewalls, then plain SNMP.
RANK = {"unifi": 0, "opnsense": 1, "openwrt": 1, "mikrotik": 1, "linux-router": 1,
        "proxmox-firewall": 1, "snmp": 2}  # fmt: skip
TYPES = ("unifi", "snmp", "opnsense", "openwrt", "mikrotik")
AUTH = ("sha256", "sha512", "sha384", "sha224", "sha", "md5")
PRIV = ("aes128", "aes256", "aes192", "des", "none")


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    kind: str = "text"  # text | url | secret | number | choice | bool
    required: bool = False
    default: Any = None
    choices: tuple[str, ...] = ()
    help: str = ""
    when: tuple[str, str] | None = None  # shown only when another field has this value

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key, "label": self.label, "kind": self.kind, "required": self.required,
            "default": self.default, "choices": list(self.choices), "help": self.help,
            "when": list(self.when) if self.when else None,
        }  # fmt: skip


@dataclass(frozen=True)
class SourceType:
    type: str
    label: str
    standard: str  # the interface it uses, as named in docs/reference/interfaces.md
    reads: frozenset[Read]
    actions: frozenset[Action]
    fields: tuple[FieldSpec, ...]
    tested: str  # how it was tested, in plain words
    https: bool = True  # its certificate is pinned when it is added
    official: bool = True  # False: not the system's documented interface (a deviation)
    secrets: tuple[str, ...] = field(default=())

    def as_dict(self) -> dict[str, Any]:
        return {
            "type": self.type, "label": self.label, "standard": self.standard,
            "reads": sorted(self.reads), "actions": sorted(self.actions),
            "fields": [f.as_dict() for f in self.fields], "tested": self.tested,
            "https": self.https, "official": self.official,
        }  # fmt: skip


def _url(example: str) -> FieldSpec:
    return FieldSpec(
        "url", tr("Address"), "url", True, help=tr("For example {example}", example=example)
    )


def types() -> dict[str, SourceType]:
    """Every kind of source a person can add, with its texts in the reader's language."""
    from opstend.adapters.unifi import Unifi
    from opstend.network.sources.mikrotik import Mikrotik
    from opstend.network.sources.openwrt import OpenWrt
    from opstend.network.sources.opnsense import Opnsense
    from opstend.network.sources.snmp import SnmpSource
    from opstend.network.sources.unifi_api import UnifiApi

    v3 = ("version", "3")
    return {
        "unifi": SourceType(
            "unifi",
            "UniFi",
            tr("UniFi Network Integration API with optional private API features"),
            Unifi.reads | UnifiApi.reads,
            Unifi.actions | UnifiApi.actions,
            (
                _url("https://192.0.2.1"),
                FieldSpec(
                    "unifi_auth",
                    tr("Authentication"),
                    "choice",
                    default="api_key",
                    choices=("api_key", "password"),
                ),
                FieldSpec(
                    "username",
                    tr("User"),
                    required=True,
                    help=tr("A local account with the least role your features need"),
                    when=("unifi_auth", "password"),
                ),
                FieldSpec(
                    "password", tr("Password"), "secret", True, when=("unifi_auth", "password")
                ),
                FieldSpec("api_key", tr("API key"), "secret", True, when=("unifi_auth", "api_key")),
                FieldSpec(
                    "unifi_private",
                    tr("Include private UniFi API features"),
                    "bool",
                    default=False,
                    when=("unifi_auth", "api_key"),
                ),
                FieldSpec("unifi_site", tr("Site in the controller"), default="default"),
                FieldSpec("unifi_os", tr("UniFi OS console"), "bool", default=True),
            ),
            tr("Tested against recorded and documented API responses."),
            official=False,
            secrets=("password", "api_key"),
        ),
        "snmp": SourceType(
            "snmp",
            "SNMP",
            "SNMP v2c/v3: IF-MIB, BRIDGE-MIB, Q-BRIDGE-MIB, LLDP-MIB, ENTITY-MIB, IP-MIB, "
            "IP-FORWARD-MIB",
            SnmpSource.reads,
            frozenset(),
            (
                FieldSpec(
                    "address",
                    tr("Address"),
                    required=True,
                    help=tr("Address of the switch or router"),
                ),
                FieldSpec("port", tr("Port"), "number", default=161),
                FieldSpec(
                    "version",
                    tr("SNMP version"),
                    "choice",
                    default="3",
                    choices=("3", "2c"),
                    help=tr("Version 3 signs and encrypts; 2c sends the community in plain text."),
                ),
                FieldSpec("community", tr("Community"), "secret", True, when=("version", "2c")),
                FieldSpec("user", tr("User"), required=True, when=v3),
                FieldSpec(
                    "auth_protocol",
                    tr("Authentication"),
                    "choice",
                    default="sha256",
                    choices=AUTH,
                    when=v3,
                ),
                FieldSpec("auth_password", tr("Authentication password"), "secret", True, when=v3),
                FieldSpec(
                    "priv_protocol",
                    tr("Encryption"),
                    "choice",
                    default="aes128",
                    choices=PRIV,
                    when=v3,
                ),
                FieldSpec("priv_password", tr("Encryption password"), "secret", when=v3),
                FieldSpec(
                    "context",
                    tr("Context"),
                    when=v3,
                    help=tr("Leave empty unless the device asks for one"),
                ),
            ),
            tr(
                "Tested on {systems} in virtual machines.",
                systems="RouterOS 7.24.7, Net-SNMP 5.9 + lldpd (Debian 13)",
            ),
            https=False,
            secrets=("community", "auth_password", "priv_password"),
        ),
        "opnsense": SourceType(
            "opnsense",
            "OPNsense",
            tr("the OPNsense REST API"),
            Opnsense.reads,
            frozenset(),
            (
                _url("https://192.0.2.1"),
                FieldSpec(
                    "api_key",
                    tr("API key"),
                    required=True,
                    help=tr(
                        "Of a user with only the privileges the documentation lists"
                        " (System → Access → Users)"
                    ),
                ),
                FieldSpec("api_secret", tr("API secret"), "secret", True),
            ),
            tr("Tested on {systems} in virtual machines.", systems="OPNsense 26.7"),
            secrets=("api_secret",),
        ),
        "openwrt": SourceType(
            "openwrt",
            "OpenWrt",
            tr("ubus over HTTP (rpcd JSON-RPC, as LuCI uses it)"),
            OpenWrt.reads,
            frozenset(),
            (
                _url("https://192.0.2.1"),
                FieldSpec(
                    "username",
                    tr("User"),
                    required=True,
                    default="opstend",
                    help=tr("An rpcd login whose ACL allows only reading"),
                ),
                FieldSpec("password", tr("Password"), "secret", True),
            ),
            tr("Tested on {systems} in virtual machines.", systems="OpenWrt 25.12.6"),
            secrets=("password",),
        ),
        "mikrotik": SourceType(
            "mikrotik",
            "MikroTik RouterOS",
            tr("the RouterOS v7 REST API"),
            Mikrotik.reads,
            frozenset(),
            (
                _url("https://192.0.2.1"),
                FieldSpec(
                    "username",
                    tr("User"),
                    required=True,
                    default="opstend",
                    help=tr("In a group with the policies read, api and rest-api"),
                ),
                FieldSpec("password", tr("Password"), "secret", True),
            ),
            tr("Tested on {systems} in virtual machines.", systems="RouterOS 7.24.7 (CHR)"),
            secrets=("password",),
        ),
    }


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "source"


def missing(kind: SourceType, values: dict[str, Any], secrets: dict[str, str]) -> list[str]:
    """Required fields that are empty (only those shown for the values given)."""
    out = []
    if (
        kind.type == "unifi"
        and "unifi_auth" not in values
        and ("username" in values or "password" in secrets)
    ):
        values = {**values, "unifi_auth": "password"}
    for f in kind.fields:
        if f.when and str(values.get(f.when[0], _default(kind, f.when[0]))) != f.when[1]:
            continue
        given = secrets.get(f.key) if f.kind == "secret" else values.get(f.key)
        if f.required and given in (None, "") and f.default in (None, ""):
            out.append(f.key)
    return out


def _default(kind: SourceType, key: str) -> Any:
    return next((f.default for f in kind.fields if f.key == key), None)


def build(
    type_: str,
    source_id: str,
    name: str,
    site: str,
    values: dict[str, Any],
    secrets: dict[str, str],
    cert_pem: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> NetworkSource:
    """A source of the given kind. `values` are the plain fields, `secrets` the secret
    ones; both by the keys of `types()`."""
    from opstend.adapters.unifi import Unifi
    from opstend.network.sources.mikrotik import Mikrotik
    from opstend.network.sources.openwrt import OpenWrt
    from opstend.network.sources.opnsense import Opnsense
    from opstend.network.sources.snmp import Credentials, SnmpSource
    from opstend.network.sources.unifi_api import UnifiApi

    def v(key: str, default: Any = "") -> Any:
        value = values.get(key)
        return default if value in (None, "") else value

    if type_ == "unifi":
        auth = v("unifi_auth", "api_key" if secrets.get("api_key") else "password")
        if (
            auth not in ("password", "api_key")
            or (auth == "api_key" and (not secrets.get("api_key") or secrets.get("password")))
            or (auth == "password" and secrets.get("api_key"))
        ):
            raise ValueError("Choose one UniFi authentication method")
        if auth == "api_key":
            return UnifiApi(
                source_id, name, str(v("url")), secrets["api_key"],
                controller_site=str(v("unifi_site", "default")),
                unifi_os=bool(v("unifi_os", True)), private_api=v("unifi_private", False) is True,
                cert_pem=cert_pem, site=site, transport=transport,
            )  # fmt: skip
        return Unifi(
            str(v("url")), str(v("username")), secrets.get("password", ""),
            site=str(v("unifi_site", "default")), unifi_os=bool(v("unifi_os", True)),
            cert_pem=cert_pem, transport=transport, source_id=source_id, name=name,
            location=site,
        )  # fmt: skip
    if type_ == "opnsense":
        return Opnsense(
            source_id, name, str(v("url")), str(v("api_key")), secrets.get("api_secret", ""),
            cert_pem=cert_pem, site=site, transport=transport,
        )  # fmt: skip
    if type_ == "openwrt":
        return OpenWrt(
            source_id, name, str(v("url")), str(v("username", "opstend")),
            secrets.get("password", ""), cert_pem=cert_pem, site=site, transport=transport,
        )  # fmt: skip
    if type_ == "mikrotik":
        return Mikrotik(
            source_id, name, str(v("url")), str(v("username", "opstend")),
            secrets.get("password", ""), cert_pem=cert_pem, site=site, transport=transport,
        )  # fmt: skip
    if type_ == "snmp":
        creds = Credentials(
            version=str(v("version", "3")),
            community=secrets.get("community", ""),
            user=str(v("user")),
            auth_protocol=str(v("auth_protocol", "sha256")),
            auth_password=secrets.get("auth_password", ""),
            priv_protocol=str(v("priv_protocol", "aes128"))
            if secrets.get("priv_password")
            else "none",
            priv_password=secrets.get("priv_password", ""),
            context=str(v("context")),
        )
        return SnmpSource(
            source_id, name, str(v("address")), creds, port=int(v("port", 161)), site=site
        )
    raise ValueError(f"unknown network source type {type_}")
