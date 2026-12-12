"""What a publication points at, and the sign-in in front of it.

A publication leads to one **endpoint**: a port of an application OpsTend runs
(`workload`, as before), of a virtual machine or container of a hypervisor (`guest`), of a
host (`host`), or of a private address a node reaches (`address`). Publications stored
before endpoints existed name only their application (`workload_id`, `service`, `port`);
they are read as `kind: workload` unchanged (`endpoint_of`).
"""

from __future__ import annotations

import ipaddress
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

GROUP = r"^[a-z0-9][a-z0-9._-]{0,63}$"


class SignIn(BaseModel):
    """Whether people must sign in through the identity slot before the entry lets them
    through, and which groups may. Empty `groups`: anyone who can sign in."""

    model_config = ConfigDict(extra="ignore")

    mode: Literal["none", "required"] = "none"
    groups: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("groups")
    @classmethod
    def _groups(cls, value: list[str]) -> list[str]:
        import re

        for group in value:
            if not re.fullmatch(GROUP, group):
                raise ValueError(
                    "a group is written in lowercase letters, digits, dots, dashes and "
                    "underscores, such as family or ops-team"
                )
        return value


class Endpoint(BaseModel):
    """Where a publication leads. Only the fields of its kind count."""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["workload", "guest", "host", "address"]
    port: int = Field(ge=1, le=65535)  # the port at the target
    workload: str | None = Field(default=None, max_length=100)  # kind=workload
    service: str | None = Field(default=None, max_length=60)  # kind=workload
    guest: str | None = Field(default=None, max_length=200)  # kind=guest, e.g. pve:<cluster>:<vmid>
    host: str | None = Field(default=None, max_length=200)  # kind=host, a host id
    address: str | None = None  # kind=address, a private IPv4 address
    via: str | None = Field(default=None, max_length=100)  # kind=address: node id; None: the hub

    @field_validator("address")
    @classmethod
    def _address(cls, value: str | None) -> str | None:
        return None if value is None else str(ipaddress.IPv4Address(value.strip()))

    @model_validator(mode="after")
    def _fields_of_its_kind(self) -> Endpoint:
        needed = {
            "workload": ("workload", "service"),
            "guest": ("guest",),
            "host": ("host",),
            "address": ("address",),
        }[self.kind]
        # An application's service may be unnamed in very old publications: only its
        # absence counts there.
        missing = [
            name
            for name in needed
            if getattr(self, name) is None or (name != "service" and not getattr(self, name))
        ]
        if missing:
            raise ValueError(f"an endpoint of kind {self.kind} needs {', '.join(missing)}")
        return self


def endpoint_of(doc: dict[str, Any]) -> Endpoint:
    """The endpoint of a stored publication; one stored before endpoints existed leads to
    its application."""
    if doc.get("endpoint"):
        return Endpoint.model_validate(doc["endpoint"])
    workload = doc.get("workload_id") or str(doc.get("service_id") or "").removeprefix("wl-")
    port = doc.get("port")
    if not port:
        tail = str(doc.get("target") or "").rpartition(":")[2]
        port = int(tail) if tail.isdigit() and 0 < int(tail) < 65536 else 80
    return Endpoint(
        kind="workload", workload=workload or "?", service=str(doc.get("service") or ""), port=port
    )
