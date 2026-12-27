"""Adapters: versioned descriptions of applications.

An adapter says everything OpsTend needs to run, check, back up and update an
application safely: images, settings (with secrets), ports and their default
exposure, data volumes, resources, optional devices, outbound hosts it needs,
health checks and smoke tests. Built-in adapters ship in `opstend/catalog/`;
Zorec drafts new ones from repositories, which are tested in a sandbox before
anyone can use them in production.
"""

from __future__ import annotations

import functools
import re
import secrets as pysecrets
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from opstend.core.models import Model
from opstend.deploy.needs import ARCHITECTURES, Needs, PartNeeds, Prefers, Requires
from opstend.deploy.spec import EnvVar, Exposure, HealthSpec, PortSpec, ServiceSpec, VolumeSpec
from opstend.forge import REPOSITORY, Repository
from opstend.refusals import ForReader
from opstend.subscriptions.services import ID as SERVICE_ID
from opstend.system_services import Slot
from opstend.workloads.models import (
    DeviceRequest,
    Egress,
    NetworkPolicy,
    Resources,
    Use,
    Workload,
)
from opstend.workloads.panel import Panel
from opstend.workloads.panel import validate as panel_problems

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


APPLY_FEATURE = "adapter-setting-apply"  # in a node's feature list: it calls `apply`
SUBSCRIPTION_FEATURE = "adapter-setting-subscription"  # it reads `subscription`
HASH_FEATURE = "adapter-setting-hash"  # it hands over a `hash` instead of the password


class Apply(Model):
    """An action of the adapter that passes the setting's value on to software that keeps
    it in its own database. OpsTend calls it after the health checks at every start, move,
    update and change, with `{"value": ...}` on stdin (docs/adapters.md)."""

    action: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,30}$")


class Subscription(Model):
    """The setting is one field of a subscription credential (docs/design-subscriptions.md)."""

    # The id rule of the list of services (`subscriptions.services.ID`): any service on
    # it, also one the fleet added, can be named.
    service: str = Field(pattern=rf"^{SERVICE_ID.pattern}$")
    field: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")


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
    # How the value also reaches the application: an action of the adapter.
    apply: Apply | None = None
    # Filled from a subscription credential of the household or a person.
    subscription: Subscription | None = None
    # Secrets only: the application is given this hash of the value (a PHC string), never
    # the value itself (`opstend.workloads.hashed`).
    hash: Literal["argon2id"] | None = None

    @model_validator(mode="after")
    def _new_keys_are_sound(self) -> Setting:
        if self.apply is not None and self.template:
            raise ValueError(f"setting {self.name}: apply is not allowed on a composed secret")
        if self.hash is not None and (
            self.type != SettingType.SECRET or not self.targets() or self.template or self.apply
        ):
            raise ValueError(
                f"setting {self.name}: hash is for a secret that is passed on as a variable, "
                "neither composed nor through an action"
            )
        found = self.subscription
        if found is not None:
            if self.generate or self.template:
                raise ValueError(
                    f"setting {self.name}: a subscription is neither generated nor composed"
                )
            # Every field but the user name is secret, whatever the type says.
            if found.field != "username":
                self.type = SettingType.SECRET
        return self

    @model_serializer(mode="wrap")
    def _as_before_unless_used(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Written as before the keys existed unless it uses them: a node of an earlier
        version reads stored adapters strictly."""
        data: dict[str, Any] = handler(self)
        for key in ("apply", "subscription", "hash"):
            if data.get(key) is None:
                data.pop(key, None)
        return data

    def targets(self) -> list[Target]:
        first = [Target(env=self.env, service=self.service)] if self.env else []
        return [*first, *self.also]

    def held_as(self) -> list[str]:
        """The names under which an application keeps this setting's stored secret
        (`Workload.secrets`)."""
        return [t.env for t in self.targets()] or [self.name]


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
    """A check that the software works: its answer on a port (HTTP, or `path: tcp` for an
    open port), or, for a service without a port, a command run in its running container
    that ends with exit code 0 (see `opstend.workloads.manager.smoke_tests`).
    """

    name: str
    service: str
    port: int | None = Field(default=None, exclude_if=lambda value: value is None)
    path: str = "/"
    expect_status: list[int] = Field(default_factory=lambda: [200])
    expect_text: str | None = None
    command: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=8,
        exclude_if=lambda value: value is None,
        description="Instead of a port: run in the service's running container, as its "
        "Podman health check; passes when it ends with exit code 0 within 30 seconds (and "
        "prints `expect_text`, if set)",
    )

    @model_validator(mode="after")
    def _port_or_command(self) -> SmokeTest:
        if (self.port is None) == (self.command is None):
            raise ValueError(f"check {self.name}: give either a port or a command")
        if self.command is not None and (self.path != "/" or self.expect_status != [200]):
            raise ValueError(
                f"check {self.name}: a command check has no path or expect_status; its "
                "exit code counts"
            )
        return self


class ControlAction(Model):
    """A maintenance command the software offers, run on request in a one-off container
    with the service's image, data, settings and network.
    """

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,30}$")
    label: str = Field(max_length=80)
    help: str = Field(default="", max_length=300)
    service: str
    command: list[str] = Field(min_length=1, max_length=20)
    # Panel v1 (see `opstend.workloads.panel` and docs/reference/panels.md).
    read: bool = Field(
        default=False,
        description="Only reads: runs for viewers directly, without a job, and may be a "
        "panel's `source`",
    )
    input: dict[str, Any] | None = Field(
        default=None,
        description="A JSON Schema (2020-12) of an object: the input, given as JSON on stdin. "
        "OpsTend checks it before anything runs.",
    )
    role: Literal["operator", "admin"] = Field(
        default="operator",
        description="Who may run and approve a changing action: `operator` or `admin`. Read "
        "actions are for viewers.",
    )
    preview: bool = Field(
        default=False,
        description="OpsTend first runs the command with `OPSTEND_PREVIEW=1`; the `effect` it "
        "prints is shown in the job's preview",
    )
    secret: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Keys of the result that are shown once, and never stored or logged",
    )

    @property
    def in_panel(self) -> bool:
        """Whether it is made for a panel: it reads, takes input, asks for an administrator,
        previews or shows values once. Such an action runs only through the panel, which
        keeps those promises (see `opstend.workloads.panel_run`)."""
        return bool(
            self.read
            or self.input is not None
            or self.role != "operator"
            or self.preview
            or self.secret
        )

    @field_validator("input")
    @classmethod
    def _input_is_a_schema(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        import json

        import jsonschema

        try:
            jsonschema.Draft202012Validator.check_schema(value)
        except jsonschema.SchemaError:
            value = {}
        if value.get("type") != "object" or len(json.dumps(value)) > 16384:
            raise ValueError("input must be a JSON Schema (2020-12) of an object, at most 16 KB")
        return value

    @model_validator(mode="after")
    def _read_shows_nothing_once(self) -> ControlAction:
        if self.read and self.secret:
            raise ValueError(
                f"action {self.id}: a read action shows nothing once; secret is for changing "
                "actions"
            )
        return self

    @model_serializer(mode="wrap")
    def _as_before_unless_used(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Written as before panels existed unless it uses them: a node of an earlier
        version reads stored adapters strictly."""
        data: dict[str, Any] = handler(self)
        unused: dict[str, Any] = {
            "read": False,
            "input": None,
            "role": "operator",
            "preview": False,
            "secret": [],
        }
        for key, value in unused.items():
            if key in data and data[key] == value:
                del data[key]
        return data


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

    repository: str = Field(pattern=REPOSITORY)
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    # The release or tag this commit is, if any: newer ones are offered as updates.
    version: str | None = Field(default=None, max_length=128)
    # What the build may reach through its outbound proxy (package mirrors, registries).
    # A person approves them, as an adapter's network access.
    egress_hosts: list[str] = Field(default_factory=list, max_length=40)

    @field_validator("repository")
    @classmethod
    def _repository(cls, value: str) -> str:
        return Repository.parse(value).url

    @field_validator("egress_hosts")
    @classmethod
    def _hosts(cls, value: list[str]) -> list[str]:
        return NetworkPolicy(egress=Egress.ALLOWLIST, egress_hosts=value).egress_hosts


class ForwardAuth(Model):
    """How the public entry asks an identity service whether a request may pass (only an
    adapter that provides the slot `identity` says this; see `opstend.entry.guard`). The
    entry sends every request to a guarded name first to `path` of `service:port`; a 2xx
    answer lets it through with `copy_headers` added, any other answer goes back to the
    person (the sign-in page). Requests under `prefix` go to the identity service itself.
    """

    service: str = Field(min_length=1, max_length=60, description="The service that answers")
    port: int = Field(ge=1, le=65535, description="Its container port, plain HTTP")
    path: str = Field(
        pattern=r"^/[A-Za-z0-9._~/-]{0,200}$", description="The check: 2xx means allowed"
    )
    prefix: str = Field(
        pattern=r"^/[A-Za-z0-9._~/-]{0,200}/$",
        description="Paths on a guarded name that belong to the identity service",
    )
    copy_headers: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Headers of an allowing answer given to the application",
    )

    @field_validator("copy_headers")
    @classmethod
    def _headers(cls, value: list[str]) -> list[str]:
        for name in value:
            if not re.fullmatch(r"X-[A-Za-z0-9-]{1,60}", name):
                raise ValueError(f"{name!r} is not a header an identity service may set (X-...)")
        return value


class ClosedPath(Model):
    """A path of a port that should not be open under a public name by itself, such as an
    administration page. Publishing the port blocks it, and everything below it, unless a
    person chooses otherwise; in the local network it stays reachable."""

    service: str = Field(min_length=1, max_length=60, description="The service with the port")
    port: int = Field(ge=1, le=65535, description="Its container port")
    path: str = Field(description="Such as /admin; what is below it is meant too")
    label: str = Field(min_length=1, max_length=80, description="What is there, for people")

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        from opstend.entry.endpoint import path_of

        return path_of(value)


class WebInterface(Model):
    """The port where the software serves its own pages to people in a browser."""

    service: str = Field(min_length=1, max_length=60, description="The service with the port")
    port: int = Field(ge=1, le=65535, description="Its container port")
    https: bool = Field(default=False, description="Whether the port itself speaks HTTPS")
    path: str = Field(
        default="/", pattern=r"^/[A-Za-z0-9._~/-]{0,200}$", description="Where the pages start"
    )


WEB_FEATURE = "adapter-web"  # in a node's feature list: it reads `web`
PROGRAMS_FEATURE = "adapter-programs"  # in a node's feature list: it reads `program`
PROGRAM_ID = r"^[a-z0-9][a-z0-9-]{0,39}$"


class ProgramInfo(Model):
    """Which program an adapter is a variant of (docs/design-app-shop.md). Adapters with
    the same program id from the same place are one tile in the catalog; a person picks
    the variant while installing."""

    id: str | None = Field(
        default=None, pattern=PROGRAM_ID, description="The program; the adapter's id when left out"
    )
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, min_length=1, max_length=400)
    variant: str = Field(min_length=1, max_length=40, description="Label in the chooser")
    summary: str = Field(default="", max_length=160)
    order: int = Field(default=100, ge=0, le=10000, description="Smaller first")
    part: bool = Field(default=False, description='A component, offered under "Only a part"')


class AdapterStatus(StrEnum):
    CURATED = "curated"  # shipped with OpsTend
    DRAFT = "draft"  # drafted by Zorec or a person, not tested
    TESTED = "tested"  # passed its smoke tests in a sandbox
    APPROVED = "approved"  # a person approved it for production


class Unfilled(ForReader, ValueError):
    """A setting or secret the application needs has no value."""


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
    # What a host must offer (`requires`) and what is nicer (`prefers`); each part may
    # add to it (`services[].requires`). See `opstend.deploy.needs`.
    requires: Requires | None = None
    prefers: Prefers | None = None
    # Pages the application brings into the web app (see `opstend.workloads.panel`).
    panel: Panel | None = None
    # `identity` only: how the public entry checks sign-in in front of a published name.
    forward_auth: ForwardAuth | None = None
    # Paths a public name blocks unless a person chooses otherwise.
    closed_paths: list[ClosedPath] = Field(default_factory=list, max_length=16)
    # Which program this is a variant of (see `ProgramInfo`).
    program: ProgramInfo | None = None
    # Its own web interface, for the list of services to open (`opstend.web_apps`).
    web: WebInterface | None = None

    @property
    def program_id(self) -> str:
        """The program this adapter belongs to; itself when it names none."""
        return (self.program.id if self.program else None) or self.id

    @model_serializer(mode="wrap")
    def _leave_out_what_is_unused(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """An adapter that uses no service is written as it was before `uses` existed: a
        node of an earlier version reads stored adapters strictly and would refuse one
        with a key it does not know."""
        data: dict[str, Any] = handler(self)
        for name in ("uses", "closed_paths"):
            if not data.get(name):
                data.pop(name, None)
        for name in (
            "requires",
            "prefers",
            "panel",
            "forward_auth",
            "program",
            "web",
        ):  # the same for these
            if data.get(name) is None:
                data.pop(name, None)
        return data

    @model_validator(mode="after")
    def _panel_is_sound(self) -> Adapter:
        if problems := panel_problems(self):
            raise ValueError("panel: " + "; ".join(problems))
        return self

    @model_validator(mode="after")
    def _forward_auth_is_sound(self) -> Adapter:
        found = self.forward_auth
        if found is None:
            return self
        if Slot.IDENTITY not in self.provides:
            raise ValueError("forward_auth: only an adapter that provides identity checks sign-in")
        service = next((s for s in self.services if s.name == found.service), None)
        if service is None:
            raise ValueError(f"forward_auth: the adapter has no service {found.service}")
        port = next((p for p in service.ports if p.container == found.port), None)
        if port is None or port.exposure == Exposure.INTERNAL:
            raise ValueError(
                f"forward_auth: the service {found.service} must offer port {found.port} "
                "beyond its own network (exposure lan or public)"
            )
        return self

    @model_validator(mode="after")
    def _web_is_sound(self) -> Adapter:
        if self.web is None:
            return self
        service = next((s for s in self.services if s.name == self.web.service), None)
        if service is None or not any(
            p.container == self.web.port and p.protocol == "tcp" and p.exposure != "internal"
            for p in service.ports
        ):
            raise ValueError(
                f"web: the service {self.web.service} must offer TCP port {self.web.port} "
                "beyond its own network (exposure lan or public)"
            )
        return self

    @model_validator(mode="after")
    def _closed_paths_are_sound(self) -> Adapter:
        offered = {
            (s.name, p.container) for s in self.services for p in s.ports if p.protocol == "tcp"
        }
        seen = set()
        for c in self.closed_paths:
            if (c.service, c.port) not in offered:
                raise ValueError(f"closed_paths: {c.service} has no TCP port {c.port}")
            if (key := (c.service, c.port, c.path.lower())) in seen:
                raise ValueError(f"closed_paths: {c.path} is named twice")
            seen.add(key)
        return self

    @model_validator(mode="after")
    def _apply_names_an_action(self) -> Adapter:
        actions = {a.id: a for a in self.actions}
        for setting in self.settings:
            if setting.apply is None:
                continue
            found = actions.get(setting.apply.action)
            if found is None:
                raise ValueError(
                    f"setting {setting.name}: the adapter has no action {setting.apply.action}"
                )
            # It reads the value as JSON on stdin, like a command of a panel.
            if found.input is None or found.read:
                raise ValueError(
                    f"setting {setting.name}: action {found.id} must change something and take "
                    "input (the value as JSON on stdin)"
                )
        return self

    @model_validator(mode="after")
    def _one_check_command_per_service(self) -> Adapter:
        # It becomes the Podman health check of the service's container (plan.service_args).
        checked = [t.service for t in self.tests if t.command is not None]
        if len(set(checked)) != len(checked):
            raise ValueError("tests: a service has at most one check with a command")
        return self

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

    @model_validator(mode="after")
    def _requirements_are_sound(self) -> Adapter:
        from opstend.adapters.linux import CPU_FEATURES

        services = {s.name for s in self.services}
        blocks = [self.requires, self.prefers]
        blocks += [x for s in self.services for x in (s.requires, s.prefers)]
        for block in blocks:
            if block is None:
                continue
            # Only a fixed vocabulary: a typo must not make an adapter unplaceable.
            if unknown := sorted(set(block.cpu_features) - set(CPU_FEATURES)):
                raise ValueError(
                    f"unknown instruction sets {', '.join(unknown)}; "
                    f"choose from: {', '.join(CPU_FEATURES)}"
                )
            if isinstance(block, Requires) and (
                unknown := sorted(set(block.arch) - set(ARCHITECTURES))
            ):
                raise ValueError(f"unknown architectures {', '.join(unknown)}")
        for device in self.devices:
            if device.service is not None and device.service not in services:
                raise ValueError(f"devices: unknown service {device.service}")
        return self

    def needs(self) -> tuple[Needs | None, list[DeviceRequest]]:
        """What an application of this adapter requires of a host, and the devices that
        `requires` adds to `devices`: those of a part go to that part alone."""
        said = [("", self.requires, self.prefers)]
        said += [(s.name, s.requires, s.prefers) for s in self.services]
        parts: list[PartNeeds] = []
        devices: list[DeviceRequest] = []
        for part, requires, prefers in said:
            if requires is None and prefers is None:
                continue
            wanted = requires.model_copy(deep=True) if requires else Requires()
            for device in wanted.devices:
                devices.append(device.model_copy(update={"service": part or device.service}))
            wanted.devices = []
            if wanted.reach is not None and wanted.reach.internet is None:
                wanted.reach.internet = list(self.network.egress_hosts)
            parts.append(PartNeeds(part=part, requires=wanted, prefers=prefers or Prefers()))
        if not parts:
            return None, devices
        return Needs(parts=parts, devices=devices), devices

    def definition(self) -> dict[str, Any]:
        """The adapter as an application keeps it (`Workload.definition`)."""
        return self.model_dump(
            mode="json",
            exclude={
                "uses": True,
                "requires": True,
                "prefers": True,
                # Read from the catalog when a port is published (`opstend.entry.paths`).
                "closed_paths": True,
                # Where it shows in the catalog is no part of what it runs.
                "program": True,
                # Read from the catalog by the list of services to open (`opstend.web_apps`).
                "web": True,
                "services": {"__all__": {"requires", "prefers"}},
            },
        )

    def instantiate(
        self, workload_id: str, name: str, values: dict[str, Any], secret_ids: dict[str, str]
    ) -> Workload:
        """A workload from this adapter with the given setting values and secret ids."""
        services = [
            s.model_copy(deep=True, update={"requires": None, "prefers": None})
            for s in self.services
        ]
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
                    raise Unfilled(f"secret {setting.name} is required")
                continue
            value = values.get(setting.name, setting.default)
            if value is None:
                if setting.required:
                    raise Unfilled(f"setting {setting.name} is required")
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
        needs, added = self.needs()
        return Workload(
            id=workload_id,
            name=name,
            adapter=self.id,
            adapter_version=self.version,
            # Without `uses` and the requirements, which are below: a node of an earlier
            # version reads this strictly, and the application's record carries them.
            definition=self.definition(),
            uses=[u.model_copy() for u in self.uses],
            services=services,
            settings=settings,
            secrets=secrets,
            files=files,
            resources=self.resources,
            devices=[*self.devices, *added],
            needs=needs,
            network=self.network,
            tests=[t.model_dump() for t in self.tests],
            # Only the entry OpsTend ships answers on every address of its host.
            listen_all=Slot.PUBLIC_ENTRY in self.provides and self.status == AdapterStatus.CURATED,
        )


def written_to_a_file(adapter: Adapter, setting: Setting) -> bool:
    """Whether a configuration file of the adapter takes the setting's value. The files are
    kept with the application as they are, so no secret can be in one."""
    return any(setting.name in PLACEHOLDER.findall(f.content) for f in adapter.files)


def sealed(
    adapter: Adapter, subscriptions: Mapping[str, str], secrets: Mapping[str, str] | None = None
) -> Adapter:
    """The adapter as an application with these bindings uses it: the user name of a
    subscription's entry, a person's or the household's, is a secret like the entry's other
    fields (docs/design-subscriptions.md, "Whose it is"). `secrets`: what the application
    holds; a name kept as a secret stays one when the value is typed from now on, so that
    choosing "typed" shows nobody the name of an entry. Only the types differ; what is
    stored as the application's definition is the adapter as written."""
    out = []
    for s in adapter.settings:
        if s.subscription is not None and s.type != SettingType.SECRET:
            holder = subscriptions.get(s.subscription.service, "typed")
            held = any(n in (secrets or {}) for n in s.held_as())
            if (holder != "typed" or held) and not written_to_a_file(adapter, s):
                s = s.model_copy(update={"type": SettingType.SECRET})
        out.append(s)
    return adapter.model_copy(update={"settings": out})


def check_subscriptions(adapter: Adapter, services: Mapping[str, Any]) -> None:
    """Refuse a setting bound to a service the list does not have, or to a field that
    service has not (`opstend.subscriptions.services`)."""
    for setting in adapter.settings:
        found = setting.subscription
        if found is None:
            continue
        service = services.get(found.service)
        if service is None:
            raise ValueError(
                f"setting {setting.name}: {found.service} is not a known subscription service"
            )
        if found.field not in service.fields:
            raise ValueError(
                f"setting {setting.name}: {service.name} has no field {found.field} "
                f"(it has {', '.join(service.fields)})"
            )


@functools.lru_cache(maxsize=256)
def _read(path: Path, mtime_ns: int, size: int) -> Adapter:
    """One file of the catalog, parsed once for as long as it stays as it is."""
    return Adapter.model_validate(yaml.safe_load(path.read_text()))


def load_builtin() -> dict[str, Adapter]:
    """The adapters this OpsTend ships. Every caller gets copies of its own: parsing the
    files takes tens of milliseconds, on the loop every request waits on (#974)."""
    from opstend.subscriptions import services

    listed = services.load()
    out = {}
    for path in sorted(CATALOG_DIR.glob("*.yaml")):
        found = path.stat()
        adapter = _read(path, found.st_mtime_ns, found.st_size)
        check_subscriptions(adapter, listed)
        out[adapter.id] = adapter.model_copy(deep=True)
    return out


@functools.cache
def builtin_names() -> dict[str, str]:
    """The English name of each catalog adapter, by id (they ship with the release)."""
    return {a.id: a.name for a in load_builtin().values()}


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
    "APPLY_FEATURE",
    "HASH_FEATURE",
    "SUBSCRIPTION_FEATURE",
    "Adapter",
    "AdapterStatus",
    "Apply",
    "ConfigFile",
    "ControlAction",
    "Exposure",
    "FirstStart",
    "ForwardAuth",
    "HealthSpec",
    "PortSpec",
    "ProgramInfo",
    "Setting",
    "SettingType",
    "SmokeTest",
    "Subscription",
    "Target",
    "VolumeSpec",
    "adapter_from_spec",
    "check_subscriptions",
    "fill",
    "load_builtin",
    "sealed",
    "secret_values",
]


def texts(adapter: dict[str, Any]) -> list[str]:
    """Human-facing English texts of an adapter, for the language catalogs."""
    out = [adapter.get("name") or "", adapter.get("description") or ""]
    program = adapter.get("program") or {}
    out += [program.get(k) or "" for k in ("name", "description", "variant", "summary")]
    for s in adapter.get("settings") or []:
        out += [s.get("label") or "", s.get("help") or ""]
    out += [d.get("reason") or "" for d in _devices(adapter)]
    out += [t.get("name") or "" for t in adapter.get("tests") or []]
    out += [c.get("label") or "" for c in adapter.get("closed_paths") or []]
    for a in adapter.get("actions") or []:
        out += [a.get("label") or "", a.get("help") or ""]
    return [t for t in out if t]


def _devices(adapter: dict[str, Any]) -> list[dict[str, Any]]:
    """Every device an adapter names, wherever it names it."""
    blocks = [adapter, *(adapter.get("services") or [])]
    return [
        *(adapter.get("devices") or []),
        *(d for b in blocks for d in (b.get("requires") or {}).get("devices") or []),
    ]


def localized(adapter: dict[str, Any]) -> dict[str, Any]:
    """The adapter with its texts in the request's language (catalog adapters only)."""
    from opstend.i18n import translate as lookup

    data = dict(adapter)
    for key in ("name", "description"):
        if data.get(key):
            data[key] = lookup(data[key])
    if data.get("program"):
        program = data["program"]
        keys = ("name", "description", "variant", "summary")
        data["program"] = {**program, **{k: lookup(program[k]) for k in keys if program.get(k)}}
    data["settings"] = [
        {**s, **{k: lookup(s[k]) for k in ("label", "help") if s.get(k)}}
        for s in data.get("settings") or []
    ]

    if data.get("closed_paths"):
        data["closed_paths"] = [{**c, "label": lookup(c["label"])} for c in data["closed_paths"]]

    def reasons(devices: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        return [
            {**d, "reason": lookup(d["reason"])} if d.get("reason") else d for d in devices or []
        ]

    def required(part: dict[str, Any]) -> dict[str, Any]:
        wanted = (part.get("requires") or {}).get("devices")
        if not wanted:
            return part
        return {**part, "requires": {**part["requires"], "devices": reasons(wanted)}}

    data["devices"] = reasons(data.get("devices"))
    data = required(data)
    if data.get("services"):
        data["services"] = [required(s) for s in data["services"]]
    data["tests"] = [
        {**t, "name": lookup(t["name"])} if t.get("name") else t for t in data.get("tests") or []
    ]
    data["actions"] = [
        {**a, **{k: lookup(a[k]) for k in ("label", "help") if a.get(k)}}
        for a in data.get("actions") or []
    ]
    return data
