"""Access to OpenBao for applications outside OpsTend (docs/design-app-access.md).

An administrator gives an application that runs outside OpsTend - the workstation
service on a Proxmox host, say - an OpenBao AppRole of its own, and stores the values
it reads. The access reads only below `apps/<name>/` of OpsTend's KV mount and never
writes; both the input and the policy text are checked here before anything is written.

The role ID and secret IDs are shown once to the person who made them and kept nowhere
by OpsTend: not in its state, its logs or its audit log. Values are listed by path and
field, never by value.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import re
import secrets as pysecrets
import string
import time
import uuid
import weakref
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from opstend import openbao, openbao_rights, secretstore
from opstend.core.host_names import name_of
from opstend.i18n import said, tr, trn
from opstend.logtext import one_line
from opstend.openbao import MOUNT, Unavailable
from opstend.workloads import ingress
from opstend.workloads.backends import Can, backend_for, publishes_on_host
from opstend.workloads.backends.podman import PODMAN, gateways_command, networks_command
from opstend.workloads.models import Workload

log = logging.getLogger("opstend.secrets")

if TYPE_CHECKING:
    from opstend.runtime import Runtime

PREFIX = openbao.APP_PREFIX
KIND = "app_access"  # store: one record per access, never its role ID or secret IDs
VALUE = "app_value"  # store: path and fields of a value OpsTend stored, never the value
TARGET = "app_access/{name}"
LOGIN_TTL = "15m"
LOGIN_MAX_TTL = "1h"
SECRET_ID_DAYS = 365
WARN_DAYS = 30
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
SEGMENT = re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}")
FIELD = re.compile(r"[A-Za-z0-9_.-]{1,64}")
DEPTH = 8  # segments below apps/<name>/
ALPHABET = string.ascii_letters + string.digits
LENGTH = 32  # about 190 bits
# The host agent runs root-side commands through it (see opstend.openbao_rights).
OPSTEND = "/opt/opstend/current/bin/opstend"


def valid_name(name: str) -> str:
    if not NAME.fullmatch(name):
        raise ValueError(
            tr(
                "A name has 1 to 40 small letters, digits and hyphens, and starts with a "
                "letter or digit."
            )
        )
    return name


def role_name(name: str) -> str:
    """The AppRole and the policy of an access in OpenBao."""
    return PREFIX + valid_name(name)


WRITER = ".writer"  # a dot is no part of a name, so no access can be called like a writer


def writer_name(name: str) -> str:
    """The AppRole and the policy of the optional writer of an access."""
    return role_name(name) + WRITER


def _segments(parts: list[str]) -> list[str]:
    if len(parts) > DEPTH or not all(SEGMENT.fullmatch(p) and ".." not in p for p in parts):
        raise ValueError(
            tr(
                "Each part of a path has small letters, digits, dots, hyphens or "
                "underscores, and starts with a letter or digit."
            )
        )
    return parts


def prefix(name: str, raw: str) -> str:
    """A prefix the access may read, as `apps/<name>/…/`. Anything outside
    `apps/<name>/`, and wildcards, are refused.
    """
    valid_name(name)
    parts = raw.strip().strip("/").split("/")
    if parts[:2] != ["apps", name]:
        raise ValueError(tr("An access reads only below apps/{name}/.", name=name))
    rest = _segments(parts[2:])
    return "/".join(["apps", name, *rest]) + "/"


def value_path(name: str, rel: str) -> str:
    """Where a value lives: `apps/<name>/<rel>`; `rel` has at least one part."""
    valid_name(name)
    parts = rel.strip().split("/")
    if not rel.strip() or not all(parts):
        raise ValueError(tr("Give a path such as {example}.", example="ws-main/anna"))
    return "/".join(["apps", name, *_segments(parts)])


def valid_field(field: str) -> str:
    if not FIELD.fullmatch(field):
        raise ValueError(tr("A field has 1 to 64 letters, digits, dots, hyphens or underscores."))
    return field


def generate(length: int = LENGTH) -> str:
    """A strong random value of letters and digits: safe to type and to put anywhere."""
    return "".join(pysecrets.choice(ALPHABET) for _ in range(length))


_DATA = '{{ capabilities = ["read"] }}'
_META = '{{ capabilities = ["read", "list"] }}'


def rules(name: str, prefixes: list[str]) -> str:
    """The policy of an access: read and list below each prefix, nothing else."""
    lines = [f"# OpsTend: access for the application {name}; read only"]
    for raw in sorted(set(prefixes)):
        p = prefix(name, raw)
        if p != raw:
            raise ValueError(tr("An access reads only below apps/{name}/.", name=name))
        lines.append(f'path "{MOUNT}/data/{p}*" ' + _DATA.format())
        lines.append(f'path "{MOUNT}/metadata/{p}*" ' + _META.format())
    check_rules(name, "\n".join(lines))
    return "\n".join(lines)


_WRITE = '{{ capabilities = ["create", "update"] }}'


def writer_rules(name: str, prefixes: list[str]) -> str:
    """The policy of a writer: create and update below each prefix; it cannot read, list
    or delete, and has no right on the metadata.
    """
    lines = [f"# OpsTend: writer for the application {name}; creates and updates only"]
    for raw in sorted(set(prefixes)):
        p = prefix(name, raw)
        if p != raw:
            raise ValueError(tr("An access reads only below apps/{name}/.", name=name))
        lines.append(f'path "{MOUNT}/data/{p}*" ' + _WRITE.format())
    check_writer_rules(name, "\n".join(lines))
    return "\n".join(lines)


_WRITE_LINE = re.compile(
    r'path "' + re.escape(MOUNT) + r'/data/([^"*]+)\*" \{ capabilities = \["create", "update"\] \}'
)


def check_writer_rules(name: str, text: str) -> None:
    """Refuse a writer policy with a path outside `apps/<name>/` or a right beyond
    creating and updating the data.
    """
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        found = _WRITE_LINE.fullmatch(line)
        if found is None or prefix(name, found.group(1)) != found.group(1):
            raise ValueError(tr("OpsTend refused to write this policy: {line}", line=line))


_LINE = re.compile(
    r'path "' + re.escape(MOUNT) + r'/(data|metadata)/([^"*]+)\*" '
    r'\{ capabilities = (\["read"\]|\["read", "list"\]) \}'
)


def check_rules(name: str, text: str) -> None:
    """Refuse a policy with any path outside `apps/<name>/` or any right beyond reading.
    A second check, independent of how the policy was made.
    """
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        found = _LINE.fullmatch(line)
        if found is None:
            raise ValueError(tr("OpsTend refused to write this policy: {line}", line=line))
        kind, path, caps = found.groups()
        wanted = '["read"]' if kind == "data" else '["read", "list"]'
        if caps != wanted or prefix(name, path) != path:
            raise ValueError(tr("OpsTend refused to write this policy: {line}", line=line))


# -- accesses ------------------------------------------------------------------------------


class Conflict(RuntimeError):
    """The request does not fit what exists; the text says why."""


class AccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=40, description="`[a-z0-9-]`, starts with a letter or digit")
    prefixes: list[str] = Field(
        default_factory=list, max_length=20,
        description="what it may read, each below `apps/<name>/`; empty: `apps/<name>/`",
    )  # fmt: skip
    secret_id_days: int = Field(
        default=SECRET_ID_DAYS, ge=0, le=3650, description="secret ID lifetime; 0: no expiry"
    )
    secret_id_uses: int = Field(
        default=0, ge=0, le=1_000_000, description="sign-ins per secret ID; 0: unlimited"
    )
    cidrs: list[str] = Field(
        default_factory=list, max_length=20,
        description="networks the application signs in from (CIDR); empty: any",
    )  # fmt: skip
    writer: bool = Field(
        default=False,
        description="also make a writer role (create and update below the same prefixes, "
                    "no read); off by default",
    )  # fmt: skip


def _networks(cidrs: list[str]) -> list[str]:
    out = []
    for raw in cidrs:
        try:
            out.append(str(ipaddress.ip_network(raw.strip(), strict=False)))
        except ValueError as exc:
            raise ValueError(tr("{value} is no network (CIDR).", value=raw[:60])) from exc
    return out


def role_settings(record: dict[str, Any], policy: str | None = None) -> dict[str, Any]:
    """The AppRole of an access (or, with its `policy`, of its writer): short tokens with
    that policy only; its secret IDs as chosen.
    """
    days = int(record.get("secret_id_days", SECRET_ID_DAYS))
    body: dict[str, Any] = {
        "token_policies": [policy or role_name(record["name"])],
        "token_ttl": LOGIN_TTL,
        "token_max_ttl": LOGIN_MAX_TTL,
        "token_type": "service",
        "bind_secret_id": True,
        "secret_id_ttl": f"{days * 24}h" if days else 0,
        "secret_id_num_uses": int(record.get("secret_id_uses", 0)),
    }
    if record.get("cidrs"):
        body["secret_id_bound_cidrs"] = list(record["cidrs"])
        body["token_bound_cidrs"] = list(record["cidrs"])
    return body


def _expires(record: dict[str, Any], now: float) -> float | None:
    days = int(record.get("secret_id_days", SECRET_ID_DAYS))
    return now + days * 86400 if days else None


def _client(rt: Runtime) -> openbao.Client:
    settings = secretstore.load(rt)
    bao = secretstore.client(rt, settings)
    if bao is None or not settings.active:
        raise Conflict(tr("OpenBao is not set up. Set it up under Settings, Secrets."))
    return bao


def _check_rights(bao: openbao.Client) -> None:
    if missing(bao):
        raise Conflict(
            tr(
                "OpsTend needs more rights in OpenBao once before it can do this; see "
                "Settings, Secrets."
            )
        )


def _taken(rt: Runtime, name: str) -> None:
    doc = rt.store.get("workload", name)
    if doc is not None and doc.get("state") != "removed":
        raise Conflict(
            tr(
                "An application of OpsTend is called {name}; its secrets are in "
                "apps/{name}/. Choose another name.",
                name=name,
            )
        )


def record_of(rt: Runtime, name: str) -> dict[str, Any]:
    doc = rt.store.get(KIND, valid_name(name))
    if doc is None:
        raise LookupError(tr("There is no access {name}.", name=name))
    return doc


# -- whether a network limit can work ----------------------------------------------------

# No access can be called so (a dot is no part of a name).
ASKING = PREFIX + "probe.network"
NOWHERE = "192.0.2.1/32"  # reserved for documentation: nobody signs in from there
_SEEN = re.compile(r'source address "([^"]+)" unauthorized')


def _address_seen(bao: openbao.Client) -> str:
    """The address OpenBao sees when OpsTend signs in: a role for a moment, bound to an
    address nobody has, refuses the sign-in and names it. "" when it cannot be told."""
    role = {
        "token_policies": [], "bind_secret_id": True, "secret_id_num_uses": 1,
        "secret_id_ttl": "1m", "token_bound_cidrs": [NOWHERE],
        "secret_id_bound_cidrs": [NOWHERE],
    }  # fmt: skip
    try:
        bao.put_role(ASKING, role)
        body = {"role_id": bao.read_role_id(ASKING), "secret_id": bao.new_secret_id(ASKING)[0]}
        bao.request("POST", "auth/approle/login", body, auth=False)
    except openbao.Unavailable as exc:
        found = _SEEN.search(str(exc))
        return found[1] if found else ""
    finally:
        with contextlib.suppress(Exception):
            bao.forget_role(ASKING)
    return ""


async def _forwarder_addresses(rt: Runtime, w: Workload) -> set[str]:
    """The addresses of the forwarder in front of OpenBao; none when it cannot be told."""
    runner = rt.host_runner(w.host_id or "")
    if runner is None:
        return set()
    name = ingress.container_name(w.id, secretstore.PORT)
    argv = networks_command(name)
    try:
        found = await runner.run(argv, check=False, timeout=60)
        networks = json.loads(found.stdout) if found.code == 0 else {}
        return {str(n["IPAddress"]) for n in networks.values() if n.get("IPAddress")}
    except Exception:
        return set()


UNSEAL_WAIT_S = 60
# The adapter version that reads its networks this way carries this file.
NETWORKS_FILE = "without-host.awk"
# The line its start command writes, with the list it gives OpenBao.
_LIST = re.compile(r"opstend: client addresses are believed from (\S+)")


def _believes(listed: str, addresses: list[str]) -> bool:
    nets = [ipaddress.ip_network(x.strip(), strict=False) for x in listed.split(",") if x.strip()]
    return any(ipaddress.ip_address(a) in n for a in addresses for n in nets)


async def client_address_problem(rt: Runtime, w: Workload) -> str:
    """After the secrets store was changed: why it does not take a client's address from
    its forwarder alone; "" when it does, or when that cannot be told. Raises nothing."""
    settings = secretstore.load(rt)
    if settings.provider != "managed" or settings.workload != w.id:
        return ""
    if not any(str(f.get("path", "")).endswith(NETWORKS_FILE) for f in w.files):
        return ""  # an earlier version of its adapter, which does not claim this
    if not publishes_on_host(w) or not ingress.ports(w):
        return ""
    runner = rt.host_runner(w.host_id or "")
    if runner is None:
        return ""
    try:
        found = await runner.run(gateways_command(w.network_name), timeout=60)
        said_at_start = await PODMAN.log_tail(runner, w.container(w.services[0].name), 5000)
        lists = _LIST.findall(said_at_start)  # the last start counts
        if lists and _believes(lists[-1], found.stdout.split()):
            return tr(
                "OpenBao would still take a client's address from its host, not only from "
                "the forwarder in front of it."
            )
    except Exception as exc:
        log.warning("which addresses OpenBao believes cannot be read: %s", one_line(exc))
    bao = secretstore.client(rt, settings)
    if bao is None:
        return ""
    # Sealed, it signs nobody in; in manual mode a person unseals it later.
    deadline = time.monotonic() + UNSEAL_WAIT_S
    while settings.unseal == "auto" and time.monotonic() < deadline:
        await asyncio.to_thread(secretstore.watch_sync_with, rt, bao)
        with contextlib.suppress(Unavailable):
            if not (await asyncio.to_thread(bao.status)).sealed:
                break
        await asyncio.sleep(2)
    forwarder = await _forwarder_addresses(rt, w)
    seen = await asyncio.to_thread(_address_seen, bao)
    if seen and seen in forwarder:
        return tr(
            "OpenBao does not take the client's address from the forwarder in front of it: "
            "accesses limited to networks could not sign in."
        )
    return ""


async def network_limit_refusal(rt: Runtime, bao: openbao.Client) -> str:
    """Why an access limited to networks could never sign in; "" when it can, as far as
    OpsTend runs this OpenBao (your own OpenBao is yours to set up). Only reads, but for
    a role that is there for a moment. What cannot be told counts as not working."""
    settings = secretstore.load(rt)
    if settings.provider != "managed":
        return ""
    unsure = tr(
        "OpsTend could not make sure that a network limit works with this OpenBao, so it "
        "made no access that might never sign in. Check that OpenBao and its host can be "
        "reached and try again, or make the access without a network limit."
    )
    doc = rt.store.get("workload", settings.workload)
    if doc is None:
        return unsure
    w = Workload.model_validate(doc)
    # What the runtime itself says. A forwarder of Podman's is looked at below: it passes
    # the address on where the OpenBao that runs now takes it.
    if backend_for(w).why_not(Can.SEE_CALLERS, w.name):
        return tr(
            "A network limit does not work here: OpenBao runs in a guest of its own, where "
            "it does not see the address an application comes from. Make the access without "
            "a network limit; role ID and secret ID are still needed."
        )
    if not publishes_on_host(w) or not ingress.ports(w):
        return ""  # nothing in between
    forwarder = await _forwarder_addresses(rt, w)
    seen = await asyncio.to_thread(_address_seen, bao) if forwarder else ""
    if not seen:
        return unsure
    if seen in forwarder:
        return tr(
            "A network limit does not work with the OpenBao that runs now: it sees only the "
            "address of the forwarder in front of it, so this access could never sign in. "
            "Update OpenBao on its page, then make the access again, or make it without a "
            "network limit."
        )
    return ""


async def create(rt: Runtime, req: AccessRequest, user: str) -> dict[str, Any]:
    """Make an access: its policy and AppRole in OpenBao, and the record here. Returns
    the record with the role ID and a secret ID, for the person to see once.
    """
    name = valid_name(req.name)
    prefixes = sorted({prefix(name, p) for p in req.prefixes or [f"apps/{name}/"]})
    cidrs = _networks(req.cidrs)
    _taken(rt, name)
    if rt.store.get(KIND, name) is not None:
        raise Conflict(tr("There is an access {name} already.", name=name))
    now = time.time()
    record: dict[str, Any] = {
        "id": name, "name": name, "prefixes": prefixes,
        "secret_id_days": req.secret_id_days, "secret_id_uses": req.secret_id_uses,
        "cidrs": cidrs, "token_ttl": LOGIN_TTL, "token_max_ttl": LOGIN_MAX_TTL,
        "writer": req.writer, "by": user, "at": now, "renewed_by": user, "renewed_at": now,
        "expires_at": _expires({"secret_id_days": req.secret_id_days}, now),
    }  # fmt: skip
    text = rules(name, prefixes)
    written: dict[str, str] = {}
    if rt.demo:
        role_id, secret_id = f"demo-{uuid.uuid4()}", f"demo-{uuid.uuid4()}"
        if req.writer:
            written = {
                "writer_role_id": f"demo-{uuid.uuid4()}",
                "writer_secret_id": f"demo-{uuid.uuid4()}",
            }
    else:
        bao = _client(rt)
        role = role_name(name)
        if cidrs:
            await asyncio.to_thread(_check_rights, bao)
            if why := await network_limit_refusal(rt, bao):
                raise Conflict(why)

        def make() -> tuple[str, str]:
            _check_rights(bao)
            check_rules(name, text)
            try:
                bao.put_policy(role, text)
                bao.put_role(role, role_settings(record))
                if req.writer:
                    written.update(_make_writer(bao, record))
                return bao.read_role_id(role), bao.new_secret_id(role)[0]
            except Exception:
                with contextlib.suppress(Exception):
                    bao.forget_role(role)
                    bao.forget_role(writer_name(name))
                raise

        role_id, secret_id = await asyncio.to_thread(make)
    await rt.write({"op": "put", "kind": KIND, "id": name, "data": record})
    rt.audit.record(user, "secrets.app_access.create", TARGET.format(name=name),
                    detail={"writer": True} if req.writer else None)  # fmt: skip
    return {"access": record, "role_id": role_id, "secret_id": secret_id, **written}


def _make_writer(bao: openbao.Client, record: dict[str, Any]) -> dict[str, str]:
    """The writer policy and AppRole of an access, and a new secret ID for it (the earlier
    ones end). Returns the role ID and secret ID for the person to see once.
    """
    name = record["name"]
    role = writer_name(name)
    text = writer_rules(name, record["prefixes"])
    check_writer_rules(name, text)
    bao.put_policy(role, text)
    bao.put_role(role, role_settings(record, role))
    secret_id, accessor = bao.new_secret_id(role)
    for old in bao.secret_id_accessors(role):
        if old != accessor:
            bao.destroy_secret_id(role, old)
    return {"writer_role_id": bao.read_role_id(role), "writer_secret_id": secret_id}


async def set_writer(rt: Runtime, name: str, enabled: bool, user: str) -> dict[str, Any]:
    """Switch the writer of an access on (or issue a new secret ID for it, the old ones
    end) or off (its AppRole and policy go). The read role is never touched.
    """
    record = record_of(rt, name)
    written: dict[str, str] = {}
    if rt.demo:
        if enabled:
            written = {
                "writer_role_id": f"demo-{uuid.uuid4()}",
                "writer_secret_id": f"demo-{uuid.uuid4()}",
            }
    else:
        bao = _client(rt)

        def change() -> None:
            _check_rights(bao)
            if enabled:
                written.update(_make_writer(bao, record))
            else:
                bao.forget_role(writer_name(name))

        await asyncio.to_thread(change)
    record = {**record, "writer": enabled}
    await rt.write({"op": "put", "kind": KIND, "id": name, "data": record})
    rt.audit.record(user, "secrets.app_access.writer", TARGET.format(name=name),
                    detail={"enabled": enabled})  # fmt: skip
    return {"access": record, **written}


async def renew(rt: Runtime, name: str, keep_old: bool, user: str) -> dict[str, Any]:
    """A new secret ID; the earlier ones end unless `keep_old` (for a hand-over)."""
    record = record_of(rt, name)
    if rt.demo:
        role_id, secret_id = f"demo-{uuid.uuid4()}", f"demo-{uuid.uuid4()}"
    else:
        bao = _client(rt)
        role = role_name(name)

        def again() -> tuple[str, str]:
            secret_id, accessor = bao.new_secret_id(role)
            if not keep_old:
                for old in bao.secret_id_accessors(role):
                    if old != accessor:
                        bao.destroy_secret_id(role, old)
            return bao.read_role_id(role), secret_id

        role_id, secret_id = await asyncio.to_thread(again)
    now = time.time()
    record = {**record, "renewed_by": user, "renewed_at": now, "expires_at": _expires(record, now)}
    await rt.write({"op": "put", "kind": KIND, "id": name, "data": record})
    rt.audit.record(user, "secrets.app_access.renew", TARGET.format(name=name))
    return {"access": record, "role_id": role_id, "secret_id": secret_id}


async def remove(rt: Runtime, name: str, user: str) -> None:
    """End an access: its AppRole and policy go; its values stay."""
    record_of(rt, name)
    if not rt.demo:
        bao = _client(rt)
        await asyncio.to_thread(bao.forget_role, role_name(name))
        await asyncio.to_thread(bao.forget_role, writer_name(name))
    await rt.write({"op": "delete", "kind": KIND, "id": name})
    rt.audit.record(user, "secrets.app_access.remove", TARGET.format(name=name))


# -- values -------------------------------------------------------------------------------

# The demo has no OpenBao: values it is given stay in memory, per runtime.
_demo: weakref.WeakKeyDictionary[Any, dict[str, dict[str, str]]] = weakref.WeakKeyDictionary()


def _demo_values(rt: Runtime) -> dict[str, dict[str, str]]:
    return _demo.setdefault(rt, {})


def _value_id(name: str, rel: str) -> str:
    return f"{name}:{rel}"


async def put_value(
    rt: Runtime, name: str, rel: str, field: str, value: str | None, length: int, user: str
) -> dict[str, Any]:
    """Store one field of an entry below `apps/<name>/`: the value typed, or (None) one
    OpsTend generates, which the answer carries once. Other fields of the entry stay.
    """
    record_of(rt, name)
    path = value_path(name, rel)
    rel = path.removeprefix(f"apps/{name}/")
    valid_field(field)
    generated = value is None
    value = generate(length) if value is None else value
    if not value:
        raise ValueError(tr("Give a value, or let OpsTend make one."))
    if rt.demo:
        _demo_values(rt).setdefault(path, {})[field] = value
    else:
        bao = _client(rt)

        def write() -> None:
            try:
                data, version = bao.fields(path)
            except KeyError:
                data, version = {}, 0
            bao.write_fields(path, {**data, field: value}, cas=version)

        await asyncio.to_thread(write)
    vid = _value_id(name, rel)
    before = rt.store.get(VALUE, vid) or {}
    doc = {
        "id": vid, "access": name, "path": rel,
        "fields": sorted({*before.get("fields", []), field}),
        "by": user, "at": time.time(),
    }  # fmt: skip
    await rt.write({"op": "put", "kind": VALUE, "id": vid, "data": doc})
    rt.audit.record(user, "secrets.app_value.put", TARGET.format(name=name),
                    detail={"path": rel, "field": field, "generated": generated})  # fmt: skip
    return {"path": rel, "field": field, "value": value if generated else None}


async def values(rt: Runtime, name: str) -> list[dict[str, Any]]:
    """The entries below `apps/<name>/`: their paths (from OpenBao) and the fields OpsTend
    stored (from its records); never a value.
    """
    record_of(rt, name)
    kept = {d["path"]: d for d in rt.store.list(VALUE) if d.get("access") == name}
    if rt.demo:
        paths = {p.removeprefix(f"apps/{name}/") for p in _demo_values(rt)
                 if p.startswith(f"apps/{name}/")} | set(kept)  # fmt: skip
    else:
        bao = _client(rt)
        paths = set(await asyncio.to_thread(bao.tree, f"apps/{name}/"))
    return [
        {"path": p, "fields": kept.get(p, {}).get("fields", []), "by": kept.get(p, {}).get("by"),
         "at": kept.get(p, {}).get("at"), "known": p in kept}
        for p in sorted(paths)
    ]  # fmt: skip


async def reveal(rt: Runtime, name: str, rel: str, field: str, user: str) -> str:
    """One value, for a person in the web app; recorded with path and field."""
    record_of(rt, name)
    path = value_path(name, rel)
    rel = path.removeprefix(f"apps/{name}/")
    valid_field(field)
    if rt.demo:
        # What the demo starts with has a record and no value: it shows a stand-in.
        known = (rt.store.get(VALUE, _value_id(name, rel)) or {}).get("fields", [])
        data = {f: "demo-value" for f in known} | _demo_values(rt).get(path, {})
    else:
        bao = _client(rt)
        try:
            data = (await asyncio.to_thread(bao.fields, path))[0]
        except KeyError:
            data = {}
    if field not in data:
        raise LookupError(tr("There is no value {field} at {path}.", field=field, path=rel))
    rt.audit.record(user, "secrets.app_value.reveal", TARGET.format(name=name),
                    detail={"path": rel, "field": field})  # fmt: skip
    return data[field]


async def remove_value(rt: Runtime, name: str, rel: str, user: str) -> None:
    """Delete an entry with every version of it."""
    record_of(rt, name)
    path = value_path(name, rel)
    rel = path.removeprefix(f"apps/{name}/")
    if rt.demo:
        _demo_values(rt).pop(path, None)
    else:
        bao = _client(rt)
        await asyncio.to_thread(bao.delete, path)
    await rt.write({"op": "delete", "kind": VALUE, "id": _value_id(name, rel)})
    rt.audit.record(user, "secrets.app_value.remove", TARGET.format(name=name),
                    detail={"path": rel})  # fmt: skip


# -- OpsTend's own rights ----------------------------------------------------------------

# For your own OpenBao or Vault: the lines OpsTend's policy needs in addition.
RIGHTS_LINES = "\n".join(
    line
    for line in openbao.OPSTEND_RULES.strip().splitlines()
    if PREFIX in line or line.startswith('path "auth/approle/role"')
)


def missing(bao: openbao.Client) -> list[str]:
    """The paths where OpsTend lacks a right it needs for the access of applications."""
    found = bao.capabilities(list(openbao.APP_RIGHTS))
    return [
        path for path, wanted in openbao.APP_RIGHTS.items()
        if "root" not in found[path] and not wanted <= found[path]
    ]  # fmt: skip


def has_socket(rt: Runtime, workload_id: str) -> bool:
    """Whether the OpenBao OpsTend runs was built from an adapter with the local socket
    (catalog/openbao.yaml 1.1.0 and newer), through which its host agent gives OpsTend
    its rights."""
    doc = rt.store.get("workload", workload_id) or {}
    wanted = f"/openbao/data/{openbao_rights.SOCKET}"
    return any(wanted in str(f.get("content") or "") for f in doc.get("files") or [])


def rights(rt: Runtime) -> dict[str, Any]:
    """Whether OpsTend may manage the access of applications in OpenBao, and what a
    person can do when it may not: `missing` (OpsTend can give itself the rights),
    `update` (OpenBao must be updated to the adapter with the local socket first; it
    restarts once), `unknown`, `none`.
    """
    settings = secretstore.load(rt)
    state: dict[str, Any] = {
        "state": "ok", "provider": settings.provider, "unseal": settings.unseal,
        "threshold": settings.threshold, "lines": RIGHTS_LINES, "problem": "",
        "workload": settings.workload if settings.provider == "managed" else "",
    }  # fmt: skip
    if rt.demo:
        return state
    bao = secretstore.client(rt, settings)
    if bao is None or not settings.active:
        return {**state, "state": "none"}
    try:
        state["state"] = "missing" if missing(bao) else "ok"
    except (openbao.Unavailable, KeyError) as exc:
        return {**state, "state": "unknown", "problem": said(exc)}
    if state["state"] == "missing" and settings.provider == "managed":
        if not has_socket(rt, settings.workload):
            state["state"] = "update"
    return state


async def overview(rt: Runtime) -> dict[str, Any]:
    """The rights, and every access with whether OpenBao still has it (never an ID)."""
    seen = await asyncio.to_thread(rights, rt)
    present: set[str] | None = None
    if not rt.demo and seen["state"] == "ok":
        bao = secretstore.client(rt)
        if bao is not None:
            with contextlib.suppress(openbao.Unavailable):
                present = {r for r in await asyncio.to_thread(bao.roles) if r.startswith(PREFIX)}
    now = time.time()
    accesses = []
    for doc in sorted(rt.store.list(KIND), key=lambda d: d["name"]):
        expires = doc.get("expires_at")
        accesses.append({
            **doc,
            "present": True if rt.demo else (None if present is None
                                             else role_name(doc["name"]) in present),
            "expiring": expires is not None and expires - now < WARN_DAYS * 86400,
        })  # fmt: skip
    return {"rights": seen, "accesses": accesses}


def upgrade_steps() -> list[str]:
    return [
        tr("Check OpenBao"),
        tr("Start a one-time root token"),
        tr("Give the unseal key shares"),
        tr("Give OpsTend the new rights"),
        tr("Give the root token up and check"),
    ]


# What the host agent's reason codes mean (opstend.openbao_rights).
def _said(problem: str, detail: str) -> str:
    texts = {
        "sealed": tr("OpenBao is sealed"),
        "under_way": tr(
            "A root token generation is under way in OpenBao already. Finish it, or let "
            "OpsTend cancel it and start again."
        ),
        "shares": tr("OpenBao did not accept the unseal key shares that were given."),
        "different": tr("OpenBao gave back another policy than was written."),
        "revoke": tr(
            "OpsTend could not revoke the one-time root token. Nobody knows it, but revoke "
            "the root tokens in OpenBao to be sure."
        ),
        "socket": tr("The host agent could not reach OpenBao's local socket."),
        "request": tr("The host agent refused the request."),
    }
    text = texts.get(problem) or tr("OpenBao refused the request.")
    return tr("{text} ({detail})", text=text, detail=detail) if detail else text


async def upgrade(rt: Runtime, shares: list[str], restart: bool, progress: Any) -> dict[str, Any]:
    """Give OpsTend's policy the rights an installation made before them lacks, once.

    OpenBao generates a root token without signing in only on its local socket, which
    only root on its host reaches; so the host agent there does the whole sequence
    (`opstend openbao-rights`): generate-root with a one-time password and the unseal key
    shares (those OpsTend keeps in automatic mode, `shares` typed by a person in manual
    mode), OpsTend's compiled policy written and read back, the root token revoked in any
    case. The token never reaches this process. Only for an OpenBao OpsTend runs, built
    from an adapter with that socket (`rights` says `update` otherwise).
    """
    settings = secretstore.load(rt)
    if settings.provider != "managed":
        raise Conflict(
            tr(
                "OpsTend gets its rights in your own OpenBao or Vault from you: add the lines "
                "shown to its policy."
            )
        )
    if not has_socket(rt, settings.workload):
        raise Conflict(
            tr(
                "Update OpenBao first: the newer version of its adapter has the local socket "
                "OpsTend needs for this. OpenBao restarts once."
            )
        )
    doc = rt.store.get("workload", settings.workload) or {}
    host_id = str(doc.get("host_id") or "")
    runner = rt.host_runner(host_id)
    if runner is None:
        raise Conflict(
            tr("OpsTend cannot reach the agent of the host that runs OpenBao ({host}).",
               host=name_of(rt.store, host_id) or "?")
        )  # fmt: skip
    bao = _client(rt)
    if settings.unseal == "auto" and not shares:
        try:
            shares = [str(s) for s in json.loads(rt.vault.reveal(secretstore.SHARES))]
        except KeyError:
            shares = []
    shares = [s.strip() for s in shares if s.strip()]
    if len(shares) < settings.threshold:
        raise ValueError(
            trn("Give {count} unseal key share.", "Give {count} unseal key shares.",
                count=settings.threshold)
        )  # fmt: skip
    steps = upgrade_steps()
    progress.plan(*steps)
    found: dict[str, Any] = {}

    async def check() -> str:
        status = await asyncio.to_thread(bao.status)
        if status.sealed:
            raise Conflict(tr("OpenBao is sealed"))
        if not await asyncio.to_thread(missing, bao):
            found["already"] = True
        return ""

    await progress.step(0, check)
    if found.get("already"):
        for index in range(1, len(steps)):
            progress.skip(index, tr("OpsTend has these rights already."))
        return {"done": True}

    answer: dict[str, Any] = {}

    async def ask_agent() -> None:
        body = json.dumps({"workload": settings.workload, "shares": shares, "restart": restart})
        try:
            res = await runner.run([OPSTEND, "openbao-rights"], input_data=body.encode(),
                                   check=False, timeout=180)  # fmt: skip
        finally:
            shares.clear()
            body = ""
        lines = (res.stdout or "").strip().splitlines()
        try:
            answer.update(json.loads(lines[-1]) if lines else {})
        except ValueError:
            answer.update({"done": [], "problem": "request", "detail": ""})
        if not answer:
            answer.update({"done": [], "problem": "request", "detail": f"exit {res.code}"})

    def outcome(name: str) -> Any:
        async def run() -> str:
            if name == "start" and not answer:
                await ask_agent()
            if name not in answer.get("done", []):
                text = _said(answer.get("problem", ""), answer.get("detail", ""))
                if answer.get("problem") == "under_way":
                    raise Conflict(text)
                raise Unavailable(text)
            return ""

        return run

    try:
        await progress.step(1, outcome("start"))
        await progress.step(2, outcome("shares"))
        await progress.step(3, outcome("policy"))
    except Exception:
        if answer.get("revoke"):
            progress.note(4, _said("revoke", answer["revoke"]))
        elif "revoke" in answer.get("done", []):
            progress.note(4, tr("The root token was revoked."))
        raise

    async def verify() -> str:
        if "revoke" not in answer.get("done", []):
            raise Unavailable(_said(answer.get("problem") or "revoke", answer.get("detail", "")))
        if await asyncio.to_thread(missing, bao):
            raise Unavailable(tr("OpenBao still refuses OpsTend the new rights."))
        return tr("The root token was revoked; OpsTend has the new rights.")

    await progress.step(4, verify)
    return {"done": True}
