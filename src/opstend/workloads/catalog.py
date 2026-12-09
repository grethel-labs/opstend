"""Adapters: versioned descriptions of applications.

An adapter says everything OpsTend needs to run, check, back up and update an
application safely: images, settings (with secrets), ports and their default
exposure, data volumes, resources, optional devices, outbound hosts it needs,
health checks and smoke tests. Built-in adapters ship in `opstend/catalog/`;
Zorec drafts new ones from repositories, which are tested in a sandbox before
anyone can use them in production.
"""

from __future__ import annotations

import re
import secrets as pysecrets
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import (
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from opstend.core.models import Model
from opstend.deploy.spec import EnvVar, Exposure, HealthSpec, PortSpec, ServiceSpec, VolumeSpec
from opstend.system_services import Slot
from opstend.workloads.models import (
    DeviceRequest,
    Egress,
    NetworkPolicy,
    Resources,
    Use,
    Workload,
)

CATALOG_DIR = Path(__file__).resolve().parent.parent / "catalog"


class SettingType(StrEnum):
    STRING = "string"
    NUMBER = "number"
    BOOLEAN = "boolean"
    SECRET = "secret"  # noqa: S105 - a setting type, not a password
    SELECT = "select"


class Target(Model):
    """A further variable that receives the same value, e.g. the database's own name for it."""

    env: str
    service: str | None = None


class Setting(Model):
    name: str
    label: str
    type: SettingType = SettingType.STRING
    default: Any = None
    required: bool = False
    help: str = ""
    options: list[str] = Field(default_factory=list)
    env: str | None = None  # which environment variable receives it
    service: str | None = None  # which service; all services when None
    also: list[Target] = Field(default_factory=list)
    # Secrets only: made up by OpsTend when left empty.
    generate: bool = False
    # Secrets only: composed from other settings, e.g. "postgres://app:{db_password}@db/app".
    template: str | None = None

    def targets(self) -> list[Target]:
        first = [Target(env=self.env, service=self.service)] if self.env else []
        return [*first, *self.also]


PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}")


def fill(text: str, values: dict[str, Any]) -> str:
    """Replace `{setting}` placeholders. Other braces stay: configuration files use them."""
    return PLACEHOLDER.sub(lambda m: str(values.get(m.group(1), m.group(0))), text)


def secret_values(
    adapter: Adapter, values: dict[str, Any], provided: dict[str, str]
) -> dict[str, str]:
    """Every secret a new workload needs: given, generated, then composed ones."""
    wanted = [s for s in adapter.settings if s.type == SettingType.SECRET]
    out = {s.name: provided[s.name] for s in wanted if provided.get(s.name)}
    for s in wanted:
        if s.name not in out and s.generate and not s.template:
            out[s.name] = pysecrets.token_hex(24)
    plain = {s.name: values.get(s.name, s.default) for s in adapter.settings}
    known = {k: v for k, v in {**plain, **out}.items() if v is not None}
    for s in wanted:
        if s.name not in out and s.template:
            if any(name not in known for name in PLACEHOLDER.findall(s.template)):
                raise ValueError(f"secret {s.name} needs the values it is composed from")
            out[s.name] = fill(s.template, known)
    return out


class ConfigFile(Model):
    service: str
    path: str
    content: str  # may contain {setting} placeholders


class SmokeTest(Model):
    name: str
    service: str
    port: int
    path: str = "/"
    expect_status: list[int] = Field(default_factory=lambda: [200])
    expect_text: str | None = None


class ControlAction(Model):
    """A maintenance command the software offers, run on request in a one-off container
    with the service's image, data, settings and network.
    """

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,30}$")
    label: str = Field(max_length=80)
    help: str = Field(default="", max_length=300)
    service: str
    command: list[str] = Field(min_length=1, max_length=20)


class FirstStart(Model):
    """A first start that takes long: the software downloads or prepares much before its
    checks can pass. OpsTend then waits for it, on installation and when it tries a
    change on a copy of the data (see `opstend.workloads.first_start`).
    """

    download_gb: float | None = Field(default=None, gt=0, le=1000)


class SourceBuild(Model):
    """Images OpsTend builds itself from the project's source, for software that publishes
    none: from the repository's Containerfile at one exact commit, sealed in on one of
    the fleet's hosts (see `opstend.builder.image`).
    """

    repository: str = Field(pattern=r"^https://github\.com/[\w.-]+/[\w.-]+$")
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    # The release or tag this commit is, if any: newer ones are offered as updates.
    version: str | None = Field(default=None, max_length=128)
    # What the build may reach through its outbound proxy (package mirrors, registries).
    # A person approves them, as an adapter's network access.
    egress_hosts: list[str] = Field(default_factory=list, max_length=40)

    @field_validator("egress_hosts")
    @classmethod
    def _hosts(cls, value: list[str]) -> list[str]:
        return NetworkPolicy(egress=Egress.ALLOWLIST, egress_hosts=value).egress_hosts


class AdapterStatus(StrEnum):
    CURATED = "curated"  # shipped with OpsTend
    DRAFT = "draft"  # drafted by Zorec or a person, not tested
    TESTED = "tested"  # passed its smoke tests in a sandbox
    APPROVED = "approved"  # a person approved it for production


class Adapter(Model):
    id: str
    name: str
    version: str
    description: str
    category: str = "other"
    homepage: str | None = None
    status: AdapterStatus = AdapterStatus.CURATED
    # Slots this software fills for the whole system. Such an application is a system
    # service; one that provides nothing is independent.
    provides: list[Slot] = Field(default_factory=list)
    # Services of the fleet this software uses (`ai-model`, `vulnerability-data`). OpsTend
    # gives it their address and its own key as environment variables.
    uses: list[Use] = Field(default_factory=list)
    services: list[ServiceSpec]
    settings: list[Setting] = Field(default_factory=list)
    files: list[ConfigFile] = Field(default_factory=list)
    resources: Resources = Field(default_factory=Resources)
    devices: list[DeviceRequest] = Field(default_factory=list)
    network: NetworkPolicy = Field(default_factory=NetworkPolicy)
    tests: list[SmokeTest] = Field(default_factory=list)
    actions: list[ControlAction] = Field(default_factory=list)
    backup_paths: list[str] = Field(default_factory=list)
    update: str = "minor"  # none | patch | minor | major
    architectures: list[str] = Field(default_factory=lambda: ["amd64", "arm64"])
    notes: list[str] = Field(default_factory=list)
    first_start: FirstStart | None = None
    build: SourceBuild | None = Field(default=None, exclude_if=lambda value: value is None)
    origin: str | None = None  # repository the adapter was drafted from

    @model_serializer(mode="wrap")
    def _leave_out_what_is_unused(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """An adapter that uses no service is written as it was before `uses` existed: a
        node of an earlier version reads stored adapters strictly and would refuse one
        with a key it does not know."""
        data: dict[str, Any] = handler(self)
        if not data.get("uses"):
            data.pop("uses", None)
        return data

    @model_validator(mode="after")
    def _uses_are_sound(self) -> Adapter:
        slots = [u.slot for u in self.uses]
        if len(set(slots)) != len(slots):
            raise ValueError("uses: every service is listed once")
        names = {s.name for s in self.services}
        for use in self.uses:
            if use.service is not None and use.service not in names:
                raise ValueError(f"uses: {use.slot} names the unknown service {use.service}")
        return self

    def instantiate(
        self, workload_id: str, name: str, values: dict[str, Any], secret_ids: dict[str, str]
    ) -> Workload:
        """A workload from this adapter with the given setting values and secret ids."""
        services = [s.model_copy(deep=True) for s in self.services]
        by_name = {s.name: s for s in services}
        secrets: dict[str, str] = {}
        settings: dict[str, Any] = {}
        for setting in self.settings:
            if setting.type == SettingType.SECRET:
                if setting.name in secret_ids:
                    if not setting.targets():
                        secrets[setting.name] = secret_ids[setting.name]
                    for target in setting.targets():
                        secrets[target.env] = secret_ids[setting.name]
                        for svc in [by_name[target.service]] if target.service else services:
                            if not any(e.name == target.env and e.secret for e in svc.env):
                                svc.env = [e for e in svc.env if e.name != target.env]
                                svc.env.append(EnvVar(name=target.env, secret=True, required=True))
                elif setting.required and not (setting.generate or setting.template):
                    raise ValueError(f"secret {setting.name} is required")
                continue
            value = values.get(setting.name, setting.default)
            if value is None:
                if setting.required:
                    raise ValueError(f"setting {setting.name} is required")
                continue
            if isinstance(value, bool):
                value = "true" if value else "false"
            settings[setting.name] = value
            for target in setting.targets():
                for svc in [by_name[target.service]] if target.service else services:
                    svc.env = [e for e in svc.env if e.name != target.env]
                    svc.env.append(EnvVar(name=target.env, value=str(value)))
        known = {s.name: settings.get(s.name, "") for s in self.settings}
        files = [
            {"service": f.service, "path": f.path, "content": fill(f.content, known)}
            for f in self.files
        ]
        return Workload(
            id=workload_id,
            name=name,
            adapter=self.id,
            adapter_version=self.version,
            # Without `uses`, which is in `uses` below: a node of an earlier version reads
            # this strictly, and the application's record carries what it needs.
            definition=self.model_dump(mode="json", exclude={"uses"}),
            uses=[u.model_copy() for u in self.uses],
            services=services,
            settings=settings,
            secrets=secrets,
            files=files,
            resources=self.resources,
            devices=self.devices,
            network=self.network,
            tests=[t.model_dump() for t in self.tests],
            # Only the entry OpsTend ships answers on every address of its host.
            listen_all=Slot.PUBLIC_ENTRY in self.provides and self.status == AdapterStatus.CURATED,
        )


def load_builtin() -> dict[str, Adapter]:
    out = {}
    for path in sorted(CATALOG_DIR.glob("*.yaml")):
        adapter = Adapter.model_validate(yaml.safe_load(path.read_text()))
        out[adapter.id] = adapter
    return out


def adapter_from_spec(spec: Any, origin: str | None) -> Adapter:
    """Draft an adapter from an analyzed repository (deploy.analyzer.WorkloadSpec). A
    service without a published image is built from the repository at the commit that
    was read; the hosts its build may reach are added by the caller."""
    settings: list[Setting] = []
    for svc in spec.services:
        for env in svc.env:
            settings.append(
                Setting(
                    name=env.name.lower(),
                    label=env.name,
                    env=env.name,
                    service=svc.name,
                    type=SettingType.SECRET if env.secret else SettingType.STRING,
                    default=None if env.secret else env.value,
                    required=env.required,
                )
            )
        svc.env = [e for e in svc.env if not e.secret and e.value is not None]
    tests = [
        SmokeTest(
            name=f"{s.name} answers",
            service=s.name,
            port=(s.health.port if s.health and s.health.port else s.ports[0].container),
            path=s.health.path if s.health else "/",
            expect_status=[200, 301, 302, 401],
        )
        for s in spec.services
        if s.ports
    ]
    return Adapter(
        id=spec.name,
        name=spec.name.replace("-", " ").title(),
        version="0.1.0",
        description=f"Drafted from {origin}" if origin else "Drafted adapter",
        status=AdapterStatus.DRAFT,
        services=spec.services,
        settings=settings,
        network=NetworkPolicy(egress=Egress.NONE),
        tests=tests,
        notes=list(spec.notes),
        origin=origin,
        build=_source_of(spec, origin),
    )


def _source_of(spec: Any, origin: str | None) -> SourceBuild | None:
    built = any(not s.image and (s.build_context or s.dockerfile) for s in spec.services)
    commit = str(spec.revision or "")
    if not built or not origin or not re.fullmatch(r"[0-9a-f]{40}", commit):
        return None
    repository = origin.strip().rstrip("/").removesuffix(".git")
    if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+", repository):
        return None
    return SourceBuild(repository=repository, commit=commit)


__all__ = [
    "Adapter",
    "AdapterStatus",
    "ConfigFile",
    "ControlAction",
    "Exposure",
    "FirstStart",
    "HealthSpec",
    "PortSpec",
    "Setting",
    "SettingType",
    "SmokeTest",
    "Target",
    "VolumeSpec",
    "adapter_from_spec",
    "fill",
    "load_builtin",
    "secret_values",
]


def texts(adapter: dict[str, Any]) -> list[str]:
    """Human-facing English texts of an adapter, for the language catalogs."""
    out = [adapter.get("description") or ""]
    for s in adapter.get("settings") or []:
        out += [s.get("label") or "", s.get("help") or ""]
    out += [d.get("reason") or "" for d in adapter.get("devices") or []]
    out += [t.get("name") or "" for t in adapter.get("tests") or []]
    for a in adapter.get("actions") or []:
        out += [a.get("label") or "", a.get("help") or ""]
    return [t for t in out if t]


def localized(adapter: dict[str, Any]) -> dict[str, Any]:
    """The adapter with its texts in the request's language (catalog adapters only)."""
    from opstend.i18n import translate as lookup

    data = dict(adapter)
    if data.get("description"):
        data["description"] = lookup(data["description"])
    data["settings"] = [
        {**s, **{k: lookup(s[k]) for k in ("label", "help") if s.get(k)}}
        for s in data.get("settings") or []
    ]
    data["devices"] = [
        {**d, "reason": lookup(d["reason"])} if d.get("reason") else d
        for d in data.get("devices") or []
    ]
    data["tests"] = [
        {**t, "name": lookup(t["name"])} if t.get("name") else t for t in data.get("tests") or []
    ]
    data["actions"] = [
        {**a, **{k: lookup(a[k]) for k in ("label", "help") if a.get(k)}}
        for a in data.get("actions") or []
    ]
    return data
