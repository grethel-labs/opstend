"""What an application, or one part of it, needs from a host: data in the adapter.

`requires` is hard: a host that does not meet it is never offered. `prefers` is soft: it
changes the order of the hosts and excludes none. `opstend.workloads.requirements` judges
a host by them, and `workloads.plan.candidates` is the one place that asks.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any, Literal

from pydantic import (
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from opstend.core.models import Model, Stored

VERSION = re.compile(r"\d{1,4}(\.\d{1,4}){0,3}")
# A name on the internet, not an address: its last label has letters.
NAME = re.compile(r"(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,62}")
# As hosts report them (`adapters.linux.normalize_arch`).
ARCHITECTURES = (
    "amd64",
    "arm64",
    "armv7",
    "armv6",
    "386",
    "ppc64le",
    "s390x",
    "riscv64",
    "loong64",
)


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
    vendor: list[Literal["amd", "intel", "nvidia"]] = Field(default_factory=list)  # any of
    api: Literal["vulkan", "cuda", "opengl"] | None = None
    memory_mb: int = Field(default=0, ge=0)  # device memory: advice until it can be read
    service: str | None = None  # the part that gets it; every part when empty

    @model_serializer(mode="wrap")
    def _leave_out_what_is_unused(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """A request without them is written as it always was."""
        data: dict[str, Any] = handler(self)
        for name in ("vendor", "api", "memory_mb", "service"):
            if not data.get(name):
                data.pop(name, None)
        return data


class _Block(Model):
    @model_serializer(mode="wrap")
    def _only_what_is_said(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        return {k: v for k, v in data.items() if v not in (None, [], {}, 0, "")}


class OsNeeds(_Block):
    podman_min: str = ""
    kernel_min: str = ""

    @field_validator("podman_min", "kernel_min")
    @classmethod
    def _version(cls, value: str) -> str:
        if value and not VERSION.fullmatch(value):
            raise ValueError(f"{value!r} is not a version like 4.9 or 6.1.0")
        return value


class Reach(Model):
    """What the host itself must reach on the internet."""

    # None: the hosts of the application's outbound allowlist.
    internet: list[str] | None = Field(default=None, max_length=32)

    @field_validator("internet")
    @classmethod
    def _names(cls, value: list[str] | None) -> list[str] | None:
        for name in value or []:
            if not NAME.fullmatch(name):
                raise ValueError(f"{name!r} is not a host name")
        return value


def _labels(value: dict[str, str]) -> dict[str, str]:
    for key, item in value.items():
        if not LABEL.fullmatch(key) or not LABEL.fullmatch(item):
            raise ValueError(f"{key!r}: labels are short names and values")
    return value


class Requires(_Block):
    arch: list[str] = Field(default_factory=list)
    cpu_features: list[str] = Field(default_factory=list)  # all of them
    devices: list[DeviceRequest] = Field(default_factory=list)
    storage_gb: int = Field(default=0, ge=0, le=100_000)  # free where Podman keeps data
    os: OsNeeds | None = None
    reach: Reach | None = None
    labels: dict[str, str] = Field(default_factory=dict)  # of the node

    _check_labels = field_validator("labels")(_labels)


class Other(_Block):
    """Applications on a host: those that fill a slot, or those of an adapter."""

    slot: str | None = None
    adapter: str | None = None

    @field_validator("slot")
    @classmethod
    def _slot(cls, value: str | None) -> str | None:
        from opstend.system_services import Slot  # it needs the applications' models

        if value is not None and value not in {s.value for s in Slot}:
            raise ValueError(f"{value!r} is not a slot")
        return value

    @model_validator(mode="after")
    def _one(self) -> Other:
        if bool(self.slot) == bool(self.adapter):
            raise ValueError("name either a slot or an adapter")
        return self


class Prefers(_Block):
    model_config = ConfigDict(
        extra="forbid", use_enum_values=True, populate_by_name=True, serialize_by_alias=True
    )

    labels: dict[str, str] = Field(default_factory=dict)
    cpu_features: list[str] = Field(default_factory=list)
    apart_from: list[Other] = Field(default_factory=list)  # another host, when there is one
    together: list[Other] = Field(default_factory=list, alias="with")  # the same host

    _check_labels = field_validator("labels")(_labels)


class PartNeeds(Stored):
    """What one part needs; `part` is empty for the application as a whole."""

    part: str = ""
    requires: Requires = Field(default_factory=Requires)
    prefers: Prefers = Field(default_factory=Prefers)

    # A newer version may have added a key: a node behind still reads the record.
    @field_validator("requires", mode="before")
    @classmethod
    def _read_requires(cls, value: Any) -> Any:
        return Requires.model_validate(value, extra="ignore") if isinstance(value, dict) else value

    @field_validator("prefers", mode="before")
    @classmethod
    def _read_prefers(cls, value: Any) -> Any:
        return Prefers.model_validate(value, extra="ignore") if isinstance(value, dict) else value


class Needs(Stored):
    """The record an application keeps of what its adapter requires (`Workload.needs`)."""

    parts: list[PartNeeds] = Field(default_factory=list)
    # The devices that came from `requires`, as the adapter said them: an update tells a
    # person's own choice from the adapter's by them.
    devices: list[DeviceRequest] = Field(default_factory=list)
