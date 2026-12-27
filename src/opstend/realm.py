"""A host in the Directory's realm (run as root: `opstend realm-apply`).

Input is JSON on stdin:

- `{"action": "status"}`: the host's own name and whether and where it is enrolled.
- `{"action": "join", "server": ..., "domain": ..., "realm": ..., "ca_pem": ...,
  "otp": ...}`: enroll with the one-time password the leader made for this host.
- `{"action": "leave"}`: leave the realm; what `ipa-client-install` changed is put back.

The host keeps its name: it is enrolled under its own fully qualified name (`hostname
-f`), never renamed (`ipa-client-install --hostname` would set the system's host name,
which a Proxmox VE server must keep). Time keeping stays as it is (`--no-ntp`); people
of the Directory get a home directory at their first login (`--mkhomedir`).

The one-time password arrives on stdin. FreeIPA's own `ipa-join` takes it as an
argument, so for the seconds of the enrollment it is visible to local users of this
host; it is valid for this host only, once, and only until the enrollment uses it.
It is removed from anything this command prints.
"""

from __future__ import annotations

import configparser
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from opstend.resolver import NAME
from opstend.workloads import hostprep

DEFAULT_CONF = Path("/etc/ipa/default.conf")
INSTALL = "ipa-client-install"
REALM = re.compile(r"^[A-Z0-9]([A-Z0-9.-]{0,251}[A-Z0-9])?$")
# The package with ipa-client-install, by package manager.
PACKAGES = {"apt-get": "freeipa-client", "dnf": "freeipa-client"}


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["status", "join", "leave"]
    server: str = Field(default="", max_length=253)
    domain: str = Field(default="", max_length=253)
    realm: str = Field(default="", max_length=253)
    ca_pem: str = Field(default="", max_length=20000)
    otp: SecretStr = SecretStr("")

    @field_validator("server", "domain")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.lower().rstrip(".")
        if v and not NAME.fullmatch(v):
            raise ValueError(f"{v!r} is not a DNS name")
        return v

    @field_validator("realm")
    @classmethod
    def _realm(cls, v: str) -> str:
        if v and not REALM.fullmatch(v):
            raise ValueError(f"{v!r} is not a realm")
        return v

    @field_validator("ca_pem")
    @classmethod
    def _pem(cls, v: str) -> str:
        if v and not v.strip().startswith("-----BEGIN CERTIFICATE-----"):
            raise ValueError("the CA is not a PEM certificate")
        return v

    @field_validator("otp")
    @classmethod
    def _otp(cls, v: SecretStr) -> SecretStr:
        if len(v.get_secret_value()) > 200 or any(c.isspace() for c in v.get_secret_value()):
            raise ValueError("the one-time password is not valid")
        return v


def fqdn() -> str:
    name = socket.getfqdn().lower().rstrip(".")
    return name if NAME.fullmatch(name) and "." in name else ""


def enrolled() -> dict[str, str] | None:
    """The realm and server this host is enrolled in, or None."""
    if not DEFAULT_CONF.is_file():
        return None
    conf = configparser.ConfigParser(interpolation=None)
    try:
        conf.read(DEFAULT_CONF)
        return {
            "realm": conf.get("global", "realm"),
            "server": conf.get("global", "server", fallback=""),
            "domain": conf.get("global", "domain", fallback=""),
        }
    except (configparser.Error, OSError):
        return {"realm": "", "server": "", "domain": ""}


def _tool() -> str | None:
    """The package manager that provides the client here, or None."""
    return next((t for t in PACKAGES if shutil.which(t)), None)


def status() -> dict[str, Any]:
    return {
        "fqdn": fqdn(),
        "enrolled": enrolled(),
        "client": bool(shutil.which(INSTALL)),
        "installable": _tool() is not None,
    }


def _run(argv: list[str], secret: str = "", timeout: int = 900) -> None:
    res = subprocess.run(
        argv, capture_output=True, text=True, timeout=timeout, check=False,
        env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"},
    )  # fmt: skip
    if res.returncode != 0:
        said = (res.stderr or res.stdout).strip().splitlines()
        text = " ".join(said[-3:])
        if secret:
            text = text.replace(secret, "***")
        raise RuntimeError(f"{argv[0]} failed: {text[:400]}")


CLIENT_WAIT_S = 300


def _install_client() -> None:
    if shutil.which(INSTALL):
        return
    tool = _tool()
    if tool is None:
        raise RuntimeError("the FreeIPA client is not available for this system")

    def add() -> None:
        with hostprep.only_one():
            if tool == "apt-get":
                _run(["apt-get", "update", "-q"])
            _run([tool, "install", "-y", "-q", PACKAGES[tool]])

    try:
        # within the time the caller gives the whole join, with the install still to come
        hostprep.patiently(add, limit=CLIENT_WAIT_S)
    except hostprep.PackagePreparationError:
        raise RuntimeError(
            "another program is installing software on this computer; try again when it is done"
        ) from None


def keytab_works(name: str, realm: str) -> bool:
    """Whether the host's key is accepted by the realm (a ticket for the host)."""
    if not shutil.which("kinit"):
        return False
    res = subprocess.run(
        ["kinit", "-k", f"host/{name}@{realm}"],  # noqa: S607
        capture_output=True, timeout=60, check=False,
        env={**os.environ, "KRB5CCNAME": "MEMORY:opstend"},
    )  # fmt: skip
    return res.returncode == 0


def join(req: Request) -> dict[str, Any]:
    name = fqdn()
    if not name:
        raise RuntimeError(
            "this host has no fully qualified name (hostname -f); give it one, then try again"
        )
    if not (req.server and req.domain and req.realm and req.ca_pem):
        raise RuntimeError("server, domain, realm and CA are needed to join")
    now = enrolled()
    if now is not None:
        if now["realm"] != req.realm:
            raise RuntimeError(f"this host is already in the realm {now['realm'] or '?'}")
        return {"fqdn": name, "joined": False, "keytab": keytab_works(name, req.realm)}
    otp = req.otp.get_secret_value()
    if not otp:
        raise RuntimeError("a one-time password is needed to join")
    _install_client()
    fd, ca = tempfile.mkstemp(prefix="opstend-realm-ca-", suffix=".pem")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(req.ca_pem)
        _run(
            [
                INSTALL, "--unattended", "--server", req.server, "--domain", req.domain,
                "--realm", req.realm, "--ca-cert-file", ca, "--password", otp,
                "--no-ntp", "--no-dns-sshfp", "--mkhomedir",
            ],
            secret=otp,
        )  # fmt: skip
    finally:
        Path(ca).unlink(missing_ok=True)
    return {"fqdn": name, "joined": True, "keytab": keytab_works(name, req.realm)}


def leave() -> dict[str, Any]:
    if enrolled() is None:
        return {"fqdn": fqdn(), "left": False}
    _run([INSTALL, "--uninstall", "--unattended"])
    return {"fqdn": fqdn(), "left": True}


def apply(req: Request) -> dict[str, Any]:
    if req.action == "join":
        return join(req)
    if req.action == "leave":
        return leave()
    return status()


def cli() -> int:
    import json

    try:
        req = Request.model_validate_json(sys.stdin.read(65536))
    except ValidationError as exc:
        # Only where it is wrong: the input may hold the one-time password.
        fields = sorted({".".join(str(p) for p in e["loc"]) or "request" for e in exc.errors()})
        print(f"the request is not valid: {', '.join(fields)}"[:500], file=sys.stderr)
        return 1
    try:
        print(json.dumps(apply(req)))
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(str(exc)[:500], file=sys.stderr)
        return 1
    return 0
