"""Applications that use services of the fleet.

An adapter says `uses: [{slot: vulnerability-data}]`. OpsTend then gives the application
what it needs, so that nobody types an address or a key:

* **where**: environment variables `OPSTEND_<SLOT>_URL` (the base address) and, for a
  service that speaks TLS with its own authority, `OPSTEND_<SLOT>_CA_FILE` (a file with
  the certificate authority to trust). `<SLOT>` is the slot's name in capitals with
  underscores: `VULNERABILITY_DATA`, `AI_MODEL`.
  A slot with `many: true` (AI engines) gives every service of the fleet, numbered:
  `OPSTEND_<SLOT>_<n>_URL`, `_TOKEN`, `_CA_FILE`, `_NAME` and `_CONTROL_PORT`. A
  service keeps its number while the application is connected to it.
* **who**: `OPSTEND_<SLOT>_TOKEN`, a key made for this application alone. The service makes
  it when OpsTend asks (the provider's action `client-key-add`), OpsTend keeps it sealed
  like every secret of the application and never shows it again, and the service can
  switch it off (`client-key-revoke`) without touching any other. One application's key
  opens one service, and not another application's place in it.
* **how it gets there**: the application's network stays closed. Its way out is the
  outbound proxy that every application with an allowlist has, which may open exactly the
  address and port of the service, and the host firewall gets the same single way.

The Directory (`directory`) is not an application OpsTend runs but the FreeIPA of the
integration `directory`. OpsTend makes the application's account itself, through its own
account there: a system account that reads (`read`, over LDAPS) or a user in the group of
applications that manage people and groups (`manage`, over its JSON-RPC API). The
application is also told the account's DN and the base DN (`OPSTEND_DIRECTORY_BIND_DN`,
`OPSTEND_DIRECTORY_BASE_DN`), reaches the Directory by its host name (an entry in its
containers' /etc/hosts), and LDAPS, which no HTTP proxy carries, gets a network of its
own that leads to that one address and port and nowhere else.

What is wired is kept in the application's record (`wiring`), so that every rebuild, move
and restore starts it the same way. The reconciler compares that with where the services
are now and proposes the job `workload.rewire` when they differ (the service moved, was
installed after the application, its authority or key changed, or its key was refused).
Nodes that do not know this yet (`FEATURE`) hold it back: see `ready`.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import secrets as pysecrets
import ssl
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from opstend import i18n
from opstend.deploy.spec import EnvVar
from opstend.entry import hostside, watched
from opstend.entry.hostside import Guard, HostRules, Reach, Watched
from opstend.i18n import in_one_line, tr
from opstend.system_services import Slot, titles
from opstend.workloads.models import (
    LEAST,
    SCOPES,
    USABLE_SLOTS,
    Egress,
    Environment,
    Use,
    Wired,
    Workload,
    WorkloadState,
    scope_text,
)

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.uses")

FEATURE = "service-uses"  # in a node's feature list: it keeps applications wired
DIRECTORY_FEATURE = "directory-uses"  # ... and gives them the Directory (`direct_ways`)
DIRECTORY = Slot.DIRECTORY.value
ADD = "client-key-add"  # the provider's action: makes a key for the client named by its argument
REVOKE = "client-key-revoke"  # the provider's action: switches that key off
PENDING = "uses.revoke"  # store meta: keys that could not be switched off yet
APPLIED = "uses.applied"  # store meta: host id -> digest of the ways it was given
OPSTEND = "/opt/opstend/current/bin/opstend"
KEY_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{24,512}")
CHECK_EVERY = 600.0  # seconds between asking a service whether it still accepts a key
# Set by tests: every client then talks to this instead of the network.
transport: httpx.AsyncBaseTransport | None = None


# -- what the application is told ------------------------------------------------------------


def slug(slot: str) -> str:
    return slot.upper().replace("-", "_")


@dataclass(frozen=True)
class Names:
    url: str
    token: str
    ca_file: str
    ca_path: str  # where the authority is mounted in the container
    name: str  # of one service among several
    control: str  # the port of its control API
    bind_dn: str = ""  # the Directory: the account's DN
    base_dn: str = ""  # the Directory: where its entries are


def names(slot: str, index: int | None = None) -> Names:
    """The environment variables of a slot, and the file that holds its authority; for
    one service among several, with its number."""
    base = f"OPSTEND_{slug(slot)}" + (f"_{index}" if index else "")
    file = f"/run/secrets/opstend-{slot}{f'-{index}' if index else ''}-ca.pem"
    return Names(
        f"{base}_URL",
        f"{base}_TOKEN",
        f"{base}_CA_FILE",
        file,
        f"{base}_NAME",
        f"{base}_CONTROL_PORT",
        f"{base}_BIND_DN",
        f"{base}_BASE_DN",
    )


def _given(name: str) -> bool:
    """Whether a variable is one OpsTend gives for a service."""
    slots = "|".join(slug(s) for s in USABLE_SLOTS)
    return bool(
        re.fullmatch(
            rf"OPSTEND_({slots})(_[0-9]+)?_(URL|TOKEN|CA_FILE|NAME|CONTROL_PORT|BIND_DN|BASE_DN)",
            name,
        )
    )


def strip(w: Workload) -> Workload:
    """`w` without anything that was given for the services it uses: the variables, the
    keys, the authority files and the record. A copy for trials gets this: no key, no way.
    """
    out = w.model_copy(deep=True)
    for service in out.services:
        service.env = [e for e in service.env if not _given(e.name)]
    out.secrets = {k: v for k, v in out.secrets.items() if not _given(k)}
    slots = "|".join(USABLE_SLOTS)
    mounted = re.compile(rf"/run/secrets/opstend-({slots})(-[0-9]+)?-ca\.pem")
    out.files = [f for f in out.files if not mounted.fullmatch(str(f.get("path")))]
    out.wiring = []
    return out


def apply(w: Workload, wired: list[Wired]) -> Workload:
    """`w` with the variables, key and authority files for what it was given."""
    out = strip(w)
    for x in wired:
        n = names(x.slot, x.index)
        receivers = [s for s in out.services if x.service in (None, s.name)]
        for service in receivers:
            service.env.append(EnvVar(name=n.url, value=x.url))
            service.env.append(EnvVar(name=n.token, secret=True, required=True))
            if x.bind_dn:
                service.env.append(EnvVar(name=n.bind_dn, value=x.bind_dn))
                service.env.append(EnvVar(name=n.base_dn, value=x.base_dn))
            if x.index:
                service.env.append(EnvVar(name=n.name, value=x.provider))
                if x.control_port:
                    service.env.append(EnvVar(name=n.control, value=str(x.control_port)))
            if x.ca_pem:
                service.env.append(EnvVar(name=n.ca_file, value=n.ca_path))
                out.files.append({"service": service.name, "path": n.ca_path, "content": x.ca_pem})
        out.secrets[n.token] = x.secret_id
    out.wiring = list(wired)
    return out


# -- where the services are -------------------------------------------------------------------


class Unavailable(Exception):
    """A service cannot be given to an application now, and why, in the reader's language.
    `kind`: `missing` (the fleet has none), `unable` (it is not run by OpsTend, or cannot
    make keys per client), `stopped`, `waiting` (nodes that do not know this yet).
    """

    def __init__(self, text: Any, kind: str = "missing") -> None:
        super().__init__(text)
        self.text = text
        self.kind = kind


@dataclass(frozen=True)
class Provided:
    """A service as it is now."""

    slot: str
    workload: str  # the application that runs it
    url: str
    ca_pem: str
    address: str
    port: int
    control_port: int | None = None
    hostname: str = ""  # reached by this name (the Directory), which leads to `address`


def _title(slot: str) -> Any:
    return titles()[Slot(slot)]


def _endpoint(slot: str, workload: str, url: str, ca_pem: str) -> Provided:
    parts = urlsplit(url)
    try:
        address = str(ipaddress.IPv4Address(parts.hostname or ""))
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise Unavailable(
            tr(
                "The {service} service is at {url}. An application can only be connected to a "
                "service at an IPv4 address.",
                service=_title(slot),
                url=url[:200],
            ),
            "unable",
        ) from None
    return Provided(slot, workload, url.rstrip("/"), ca_pem, address, port)


def _running(rt: Runtime, slot: str, workload: str) -> None:
    doc = rt.store.get("workload", workload) or {}
    if doc.get("state") != WorkloadState.RUNNING:
        raise Unavailable(
            tr("The {service} service is not running at the moment.", service=_title(slot)),
            "stopped",
        )


def _none(slot: str) -> Unavailable:
    return Unavailable(
        tr(
            "There is no {service} service in this fleet yet. Set one up under System services.",
            service=_title(slot),
        )
    )


def _not_ours(slot: str) -> Unavailable:
    return Unavailable(
        tr(
            "The {service} service is not run by OpsTend, so OpsTend cannot give an application a "
            "key of its own for it.",
            service=_title(slot),
        ),
        "unable",
    )


def _vulnerability_data(rt: Runtime) -> Provided:
    from opstend import vulndata

    slot = Slot.VULNERABILITY_DATA.value
    settings = vulndata.load(rt)
    provider = str(settings.provider)
    if provider == "external":
        raise _not_ours(slot)
    if provider != "managed" or not settings.workload:
        raise _none(slot)
    _running(rt, slot, settings.workload)
    if why := vulndata.unnamed_address(rt, settings.workload):
        raise Unavailable(why, "stopped")
    try:
        url, ca_pem = vulndata.managed_connection(rt, settings.workload)
    except RuntimeError as exc:
        raise Unavailable(i18n.said(exc), "stopped") from exc
    if not url:
        raise Unavailable(
            tr("The {service} service is not running at the moment.", service=_title(slot)),
            "stopped",
        )
    return _endpoint(slot, settings.workload, url, ca_pem)


def _ai_model(rt: Runtime) -> Provided:
    from opstend import model_service

    slot = Slot.AI_MODEL.value
    managed = model_service.load(rt)
    if managed is None:
        if rt.ai.usable(rt.ai.active) is not None:
            raise _not_ours(slot)
        raise _none(slot)
    _running(rt, slot, managed.workload)
    config = rt.ai.provider(managed.provider)
    if config is None or not config.url:
        raise Unavailable(
            tr("The {service} service is not running at the moment.", service=_title(slot)),
            "stopped",
        )
    return _endpoint(slot, managed.workload, config.url, config.ca_pem or "")


def _directory(rt: Runtime, scope: str | None) -> Provided:
    """The Directory, if OpsTend has an account there to make the application's own. LDAPS
    for `read`, its JSON-RPC API for `manage`; both by its host name."""
    from opstend import directory
    from opstend.workloads import holdback

    slot = DIRECTORY
    if old := holdback.old_nodes(rt, DIRECTORY_FEATURE):
        raise Unavailable(
            tr(
                "Update OpsTend on these nodes first: {names}. An older version could not "
                "give an application the Directory.",
                names=", ".join(old),
            ),
            "waiting",
        )
    connection = directory._connection(rt) if directory.selected(rt) != "disabled" else None
    if connection is None:
        raise _none(slot)
    if directory.account(rt) is None:
        raise Unavailable(
            tr(
                "OpsTend has no account in the Directory yet, so it cannot make one for an "
                "application. Make it under System services, Directory."
            ),
            "unable",
        )
    manage = scope == "manage"
    url = f"https://{connection.hostname}/ipa" if manage else f"ldaps://{connection.hostname}:636"
    return Provided(
        slot,
        directory.APPS,
        url,
        connection.ca_pem,
        str(ipaddress.IPv4Address(connection.address)),
        443 if manage else 636,
        hostname=connection.hostname.lower(),
    )


RESOLVERS = {Slot.VULNERABILITY_DATA.value: _vulnerability_data, Slot.AI_MODEL.value: _ai_model}


def old_nodes(rt: Runtime) -> list[str]:
    """Nodes that do not know this feature: an application wired now would lose its wiring
    where one of them rebuilds it. Empty in the demo."""
    from opstend.workloads import holdback

    return holdback.old_nodes(rt, FEATURE)


def _engines(rt: Runtime) -> list[tuple[str, Provided | Unavailable]]:
    """Every engine of the fleet: as it is now, or why it cannot be given now."""
    from opstend.workloads import engines, holdback

    slot = engines.SLOT
    if old := holdback.old_nodes(rt, engines.FEATURE):
        raise Unavailable(
            tr(
                "Update OpsTend on these nodes first: {names}. An older version would leave the "
                "port of an AI engine open to the local network.",
                names=", ".join(old),
            ),
            "waiting",
        )
    out: list[tuple[str, Provided | Unavailable]] = []
    known = engines.known(rt)
    for w in engines.every(rt):
        address, port, control = engines.listens(rt, w)
        said = known.get(w.id) or {}
        if w.state != WorkloadState.RUNNING or not address:
            why = tr("The {service} service is not running at the moment.", service=_title(slot))
            out.append((w.id, Unavailable(why, "stopped")))
        elif said.get("host") != w.host_id or not said.get("ca_pem"):
            why = engines.why(said) or tr(
                "OpsTend has not read the certificate of {name} yet.", name=w.name
            )
            out.append((w.id, Unavailable(why, "stopped")))
        else:
            url = f"https://{address}:{port}"
            found = Provided(slot, w.id, url, said["ca_pem"], address, port, control)
            out.append((w.id, found))
    return out


def offered(rt: Runtime, use: Use) -> list[tuple[str, Provided | Unavailable]]:
    """What there is for one `use`: for most slots the one service (or why there is
    none), for a slot with several, each of them. An empty list: there is none."""
    if use.many:
        return _engines(rt)
    try:
        found = provided(rt, use.slot, use.scope)
    except Unavailable as exc:
        return [("", exc)]
    return [(found.workload, found)]


def provided(rt: Runtime, slot: str, scope: str | None = None) -> Provided:
    """The service now, or `Unavailable` with the reason."""
    if old := old_nodes(rt):
        raise Unavailable(
            tr(
                "Update OpsTend on these nodes first: {names}. An older version would not keep "
                "an application connected to the services it uses.",
                names=", ".join(old),
            ),
            "waiting",
        )
    if slot == DIRECTORY:
        return _directory(rt, scope)
    return RESOLVERS[slot](rt)


def _actions(rt: Runtime, found: Provided) -> tuple[Any, Any]:
    """The actions of the provider that make and revoke a client's key."""
    from opstend.actions import running_adapter

    adapter = running_adapter(rt.store, found.workload)
    listed = {a.id: a for a in (adapter.actions if adapter else [])}
    for needed in (ADD, REVOKE):
        if needed not in listed:
            raise Unavailable(
                tr(
                    "The {service} service needs an update before it can give each application a key "
                    "of its own: its adapter has no action {action}.",
                    service=_title(found.slot),
                    action=needed,
                ),
                "unable",
            )
    return listed[ADD], listed[REVOKE]


# -- keys ---------------------------------------------------------------------------------------


def asks(scope: str | None) -> bool:
    """Whether a key of this scope reaches farther than the least, and so needs a person's
    approval when it is given."""
    return scope is not None and scope not in LEAST.values()


async def _run(
    rt: Runtime, workload: str, action: Any, key_name: str, scope: str | None = None
) -> str:
    """The provider's action, then `--scope <scope> --` (one of `SCOPES`, only when given)
    and the key's name as its last argument, in a one-off container beside the service.
    Both are checked: no free text reaches the command, and a name is never an option."""
    if not KEY_NAME.fullmatch(key_name):
        raise ValueError("a key name is lowercase letters, digits and dashes")
    if scope is not None and scope not in SCOPES:
        raise ValueError("a scope is one of: " + ", ".join(SCOPES))
    argv = [*action.command, key_name]
    if scope:  # `--scope S --` NAME: the name is never taken for an option
        argv = [
            *action.command,
            "--scope",
            scope,
            *([] if action.command[-1:] == ["--"] else ["--"]),
            key_name,
        ]
    if rt.demo:
        return "demo-" + pysecrets.token_urlsafe(32) if action.id == ADD else ""
    live: Any = rt.backend  # only the live backend runs commands in containers
    return str(await live.backup_ops().run_command(workload, argv, action.service))


def _said(text: str) -> str:
    return " ".join(text.split())[:200]


async def issue(rt: Runtime, found: Provided, key_name: str, scope: str | None = None) -> str:
    """A new key at the service for the client `key_name`. It is returned to the caller
    and nowhere else: never logged, never part of an error."""
    add, _revoke = _actions(rt, found)
    try:
        output = await _run(rt, found.workload, add, key_name, scope)
    except RuntimeError as exc:
        await _forget(rt, found.workload, key_name)
        raise Unavailable(
            tr(
                "The {service} service did not make a key: {reason}",
                service=_title(found.slot),
                reason=in_one_line(exc, 200),
            ),
            "unable",
        ) from None
    first = next((line.strip() for line in output.splitlines() if line.strip()), "")
    if not TOKEN.fullmatch(first):
        await _forget(rt, found.workload, key_name)
        raise Unavailable(
            tr(
                "The {service} service did not print a key where its action {action} should.",
                service=_title(found.slot),
                action=ADD,
            ),
            "unable",
        )
    return first


async def _forget(rt: Runtime, provider: str, key_name: str) -> None:
    """A try to make a key failed, and the service may have made it before it failed: the
    name is switched off, or kept in the list until it can be. The name is never used again."""
    if not await revoke(rt, provider, key_name):
        await _keep_pending(rt, [*_pending(rt), {"provider": provider, "key_name": key_name}])


async def revoke(rt: Runtime, provider: str, key_name: str) -> bool:
    """Switch the key off at the service. False when that could not be done now: the key
    is then kept in a list and tried again (`settle`). A service that is gone took its
    keys with it."""
    if provider == _apps():
        from opstend import directory

        try:
            await directory.app_account_remove(rt, key_name)
        except Exception as exc:
            log.warning("an account in the Directory could not be removed yet: %s",
                        _said(str(exc)))  # fmt: skip
            return False
        return True
    doc = rt.store.get("workload", provider)
    if doc is None or doc.get("state") in (WorkloadState.REMOVED, WorkloadState.EXPIRED):
        return True
    from opstend.actions import running_adapter

    adapter = running_adapter(rt.store, provider)
    action = next((a for a in (adapter.actions if adapter else []) if a.id == REVOKE), None)
    if action is None:
        return True  # it cannot make keys either: there is nothing to switch off
    try:
        await _run(rt, provider, action, key_name)
    except Exception as exc:
        log.warning("a key of %s could not be switched off yet: %s", provider, _said(str(exc)))
        return False
    return True


def _pending(rt: Runtime) -> list[dict[str, str]]:
    return [x for x in json.loads(rt.store.meta(PENDING) or "[]") if isinstance(x, dict)]


async def _keep_pending(rt: Runtime, items: list[dict[str, str]]) -> None:
    value = json.dumps(sorted(items, key=lambda x: (x["provider"], x["key_name"])))
    if value != (rt.store.meta(PENDING) or "[]"):
        await rt.write({"op": "meta", "key": PENDING, "value": value})


async def settle(rt: Runtime) -> None:
    """Switch off the keys that could not be switched off when their application was
    removed or given another key."""
    left = []
    for item in _pending(rt):
        if not await revoke(rt, item["provider"], item["key_name"]):
            left.append(item)
    await _keep_pending(rt, left)


async def _drop(rt: Runtime, old: list[Wired]) -> None:
    """Switch the keys off and delete their secrets."""
    later = _pending(rt)
    for x in old:
        if not await revoke(rt, x.provider, x.key_name):
            later.append({"provider": x.provider, "key_name": x.key_name})
        if rt.store.get("secret", x.secret_id) is not None:
            await rt.write({"op": "delete", "kind": "secret", "id": x.secret_id})
    await _keep_pending(rt, later)


async def _seal(rt: Runtime, w: Workload, slot: str, key: str) -> str:
    from opstend.workloads.manager import new_secret_id

    secret_id = new_secret_id(w.id, f"uses-{slot}")
    doc = await asyncio.to_thread(
        rt.vault.seal,
        secret_id,
        key,
        label=f"{w.name}: {slot}",
        owner=f"workload/{w.id}",
    )
    await rt.write({"op": "put", "kind": "secret", "id": secret_id, "data": doc})
    return secret_id


# -- wiring ----------------------------------------------------------------------------------


@dataclass
class Line:
    """What happened for one service, for the person: `state` is `wired` or a kind of
    `Unavailable`."""

    slot: str
    state: str
    text: Any
    required: bool = False


@dataclass
class Outcome:
    wired: list[Wired] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    made: list[Wired] = field(default_factory=list)  # keys made now (undone if the change fails)
    old: list[Wired] = field(default_factory=list)  # keys that are no longer needed
    blocked: Any = ""  # why a required service stops the start

    def fields(self, w: Workload) -> dict[str, Any]:
        """The parts of the application's record that wiring changes."""
        now = apply(w, self.wired).model_dump(mode="json")
        return {k: now[k] for k in ("services", "secrets", "files", "wiring")}


def _key_name(workload: str, slot: str = "") -> str:
    # A service uses a name once, also after the key is switched off: every key gets a new one,
    # also when an earlier try failed.
    if slot == DIRECTORY:
        from opstend import directory

        return directory.app_account_name(workload)
    return f"{workload}-{pysecrets.token_hex(4)}"


def _apps() -> str:
    from opstend import directory

    return directory.APPS


def _same(old: Wired, found: Provided) -> bool:
    """The key still belongs to this service: the same application, the same authority."""
    return old.provider == found.workload and old.ca_pem == found.ca_pem


async def wire(rt: Runtime, w: Workload, rotate: bool = False) -> Outcome:
    """Work out what `w` is given for the services it uses, making keys where it has none
    for the service as it is now. Nothing is stored about the application, only the new
    keys' secrets: the caller saves `Outcome.fields` with the change it makes, and calls
    `done` when that worked or `undo` when it did not. Only production applications are
    wired; a sandbox or a copy for a trial is never given a key.
    """
    out = Outcome()
    if w.environment != Environment.PRODUCTION:
        return out
    for use in w.uses:
        held = {x.provider if use.many else "": x for x in w.wiring if x.slot == use.slot}
        try:
            if use.many and (old := old_nodes(rt)):
                raise Unavailable(
                    tr(
                        "Update OpsTend on these nodes first: {names}. An older version would "
                        "not keep an application connected to the services it uses.",
                        names=", ".join(old),
                    ),
                    "waiting",
                )
            there = offered(rt, use)
        except Unavailable as exc:
            there = [(provider, exc) for provider in held] or [("", exc)]
        if not there:
            out.lines.append(Line(use.slot, "missing", _none(use.slot).text, use.required))
        taken = {x.index for x in held.values()}
        for provider, found in there:
            before = held.get(provider if use.many else "")
            if isinstance(found, Provided):
                try:
                    index = None
                    if use.many:
                        index = before.index if before else None
                        if index is None:
                            index = next(n for n in range(1, 100) if n not in taken)
                            taken.add(index)
                    await _give(rt, w, use, found, before, rotate, index, out)
                    continue
                except Unavailable as exc:
                    found = exc
            if before is not None:  # it keeps what it has: the service is only away now
                out.wired.append(before)
            out.lines.append(Line(use.slot, found.kind, found.text, use.required))
        if use.required and not any(x.slot == use.slot for x in out.wired):
            why = next((ln.text for ln in out.lines if ln.slot == use.slot), "")
            out.blocked = tr(
                "{name} needs the {service} service and was not started: {reason}",
                name=w.name,
                service=_title(use.slot),
                reason=why,
            )
    declared = {u.slot for u in w.uses}
    kept = {x.key_name for x in out.wired}
    replaced = {x.key_name for x in out.old}
    # A slot it no longer uses, or an engine that is gone: its key goes as well.
    out.old += [
        x
        for x in w.wiring
        if x.key_name not in kept | replaced and (x.slot not in declared or x.index)
    ]
    return out


async def _give(
    rt: Runtime,
    w: Workload,
    use: Use,
    found: Provided,
    before: Wired | None,
    rotate: bool,
    index: int | None,
    out: Outcome,
) -> None:
    """Connect `w` to one service: with the key it has, if that still fits, or a new one."""
    reuse = before is not None and not rotate and _same(before, found)
    if before is not None and before.scope != use.scope:
        reuse = False  # another reach is another key, and the old one goes after it
    if before is not None and reuse and await accepted(rt, before) is False:
        reuse = False  # the service lost its keys (its data was made anew): a new one
    bind_dn, base_dn, made_at = "", "", ""
    if before is not None and reuse:
        key_name, secret_id = before.key_name, before.secret_id
        bind_dn, base_dn, made_at = before.bind_dn, before.base_dn, before.made_at
    elif found.workload == _apps():
        key_name = _key_name(w.id, use.slot)
        key, bind_dn, base_dn = await _directory_account(rt, key_name, use.scope or "read")
        secret_id = await _seal(rt, w, use.slot, key)
        made_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    else:
        key_name = _key_name(w.id)
        key = await issue(rt, found, key_name, use.scope)
        secret_id = await _seal(rt, w, use.slot, key)
    x = Wired(
        slot=use.slot,
        service=use.service,
        url=found.url,
        ca_pem=found.ca_pem,
        provider=found.workload,
        address=found.address,
        port=found.port,
        scope=use.scope,
        key_name=key_name,
        secret_id=secret_id,
        index=index,
        control_port=found.control_port,
        hostname=found.hostname,
        bind_dn=bind_dn,
        base_dn=base_dn,
        made_at=made_at,
    )
    out.wired.append(x)
    if not reuse:
        out.made.append(x)
        if before is not None:
            out.old.append(before)
    out.lines.append(
        Line(
            use.slot,
            "wired",
            tr(
                "Connected to the {service} service at {url}, with a key of its own.",
                service=_title(use.slot),
                url=found.url,
            ),
            use.required,
        )
    )


async def _directory_account(rt: Runtime, name: str, scope: str) -> tuple[str, str, str]:
    """A new account of an application in the Directory: (password, DN, base DN). A try
    that failed is removed again, like a key a service may have made before it failed."""
    from opstend import directory

    try:
        return await directory.app_account(rt, name, scope)
    except Exception as exc:
        await _forget(rt, _apps(), name)
        raise Unavailable(
            tr(
                "The Directory did not make an account for the application: {reason}",
                reason=in_one_line(exc, 200) or "–",
            ),
            "unable",
        ) from None


async def done(rt: Runtime, out: Outcome) -> None:
    """The change that used `out` worked: the keys it replaced are switched off."""
    await _drop(rt, out.old)


async def undo(rt: Runtime, out: Outcome) -> None:
    """The change did not work: the keys made for it are switched off, and the application
    keeps the ones it had."""
    await _drop(rt, out.made)


async def unwire(rt: Runtime, w: Workload) -> None:
    """The application is removed: its keys are switched off and their secrets deleted,
    whether it was removed with its data or not. A key is made again if it comes back."""
    await _drop(rt, w.wiring)


# -- the host firewall --------------------------------------------------------------------------


def reaches(rt: Runtime, extra: list[Workload] | None = None) -> dict[str, set[Reach]]:
    """Per host: the single ways out that the applications on it need for their services.
    `extra` are applications as they are about to be."""
    apps = {d["id"]: Workload.model_validate(d) for d in rt.store.list("workload")}
    apps.update({w.id: w for w in extra or []})
    out: dict[str, set[Reach]] = {}
    for w in apps.values():
        if (
            not w.host_id
            or not w.wiring
            or w.environment != Environment.PRODUCTION
            or w.state in (WorkloadState.REMOVED, WorkloadState.EXPIRED, WorkloadState.DRAFT)
        ):
            continue
        egress = Egress(w.network.egress)
        network = w.network_name if egress == Egress.INTERNET else f"{w.network_name}-out"
        out.setdefault(w.host_id, set()).update(
            Reach(network=network, address=a, port=p) for a, p in w.ways()
        )
        # LDAPS goes past the proxy, on a network that leads only there.
        out[w.host_id].update(
            Reach(network=w.direct_network, address=a, port=p) for a, p in w.direct_ways()
        )
    return out


def wanted(rt: Runtime, extra: list[Workload] | None = None) -> dict[str, HostRules]:
    """Per host: the ways out its applications need, and the guards of the ports of the
    AI engines on it."""
    from opstend.workloads import engines

    ways, guards = reaches(rt, extra), engines.guards(rt, extra)
    others = _watched(rt, ways, guards)
    return {
        host: HostRules(
            reach=sorted(ways.get(host, set()), key=_order),
            guards=sorted(guards.get(host, []), key=lambda g: (g.address, g.port)),
            watch=others.get(host, []),
        )
        for host in set(ways) | set(guards) | set(others)
    }


def _watched(
    rt: Runtime, ways: dict[str, set[Reach]], engine_guards: dict[str, list[Guard]]
) -> dict[str, list[Watched]]:
    """What each server that can read it watches of the ports guarded elsewhere."""
    from opstend.entry import service as entry_service

    held = entry_service.guarded(rt.store)
    for host, more in engine_guards.items():
        held[host] = [*held.get(host, []), *more]
    addresses = {d["id"]: str(d.get("address") or "") for d in rt.store.list("host")}
    able = {
        n.get("host_id")
        for n in rt.store.list("node")
        if hostside.WATCH_FEATURE in (n.get("features") or [])
    }
    found = watched.per_host(held, ways, addresses)
    return {host: rules for host, rules in found.items() if host in able}


def _both(now: HostRules, coming: HostRules) -> HostRules:
    """What lets through what either lets through."""
    guards = {(g.address, g.port, g.protocol): g for g in now.guards}
    for g in coming.guards:
        old = guards.get((g.address, g.port, g.protocol))
        guards[g.address, g.port, g.protocol] = g if old is None else Guard(
            address=g.address,
            port=g.port,
            protocol=g.protocol,
            sources=tuple({*old.sources, *g.sources}),
            networks=tuple({*old.networks, *g.networks}),
        )  # fmt: skip
    watch = {(k.address, k.port, k.protocol): k for k in now.watch}
    for k in coming.watch:
        had = watch.get((k.address, k.port, k.protocol))
        watch[k.address, k.port, k.protocol] = k if had is None else k.model_copy(
            update={"sources": tuple(sorted({*had.sources, *k.sources}))}
        )  # fmt: skip
    return HostRules(
        reach=sorted({*now.reach, *coming.reach}, key=_order),
        guards=sorted(guards.values(), key=lambda g: (g.address, g.port)),
        watch=[watch[key] for key in sorted(watch)],
    )


def _digest(rules: HostRules) -> str:
    return hashlib.sha256(rules.model_dump_json().encode()).hexdigest()[:16]


async def sync_hosts(rt: Runtime, adding: list[Workload] | None = None) -> None:
    """Give every host the ways its applications need, and take away those no application
    needs any more. With `adding` (applications as they are about to be) ways are only
    added: what an application has now keeps working until it is replaced."""
    if rt.demo:
        return
    want = wanted(rt)
    for host_id, more in wanted(rt, adding).items() if adding else []:
        want[host_id] = _both(want[host_id], more) if host_id in want else more
    try:
        applied = {str(k): str(v) for k, v in json.loads(rt.store.meta(APPLIED) or "{}").items()}
    except ValueError:
        applied = {}
    now = dict(applied)
    for host_id in sorted(set(want) | set(applied)):
        rules = want.get(host_id, HostRules())
        digest = _digest(rules)
        if applied.get(host_id, _digest(HostRules())) == digest or host_id not in rt.machines:
            continue
        res = await rt.machines[host_id].runner.run(
            [OPSTEND, "uses-apply"],
            input_data=rules.model_dump_json().encode(),
            check=False,
            timeout=120,
        )
        if res.code != 0:
            raise RuntimeError(
                tr(
                    "The way to the services of applications could not be set on {host}: {reason}",
                    host=host_id,
                    reason=_said(res.stderr or res.stdout) or "–",
                )
            )
        now[host_id] = digest
    now = {k: v for k, v in now.items() if v != _digest(HostRules())}
    if now != applied:
        await rt.write({"op": "meta", "key": APPLIED, "value": json.dumps(now, sort_keys=True)})


def _order(r: Reach) -> tuple[str, str, int]:
    return (r.network, r.address, r.port)


def stale_hosts(rt: Runtime) -> bool:
    """Whether the hosts were given other ways than the applications need now."""
    if rt.demo:
        return False
    try:
        applied = {str(k): str(v) for k, v in json.loads(rt.store.meta(APPLIED) or "{}").items()}
    except ValueError:
        return True
    return {h: _digest(rules) for h, rules in wanted(rt).items()} != applied


# -- looking after it -----------------------------------------------------------------------------


def _live(rt: Runtime) -> list[Workload]:
    return [
        w
        for w in (Workload.model_validate(d) for d in rt.store.list("workload"))
        if w.environment == Environment.PRODUCTION and (w.uses or w.wiring)
    ]


def due(rt: Runtime, refused: set[str] | None = None) -> list[dict[str, Any]]:
    """The running applications that are not wired as the services are now: `{workload,
    reason, ask}`, `ask` when a person has to approve it: it would give a key that reaches
    farther than the least. A service that is away changes nothing: the application keeps
    what it has."""
    out = []
    for w in _live(rt):
        if w.state != WorkloadState.RUNNING:
            continue
        reasons: list[Any] = []
        ask = False
        for use in w.uses:
            try:
                there = offered(rt, use)
            except Unavailable:
                continue
            held = {x.provider if use.many else "": x for x in w.wiring if x.slot == use.slot}
            title = _title(use.slot)
            if use.many and set(held) - {provider for provider, _ in there}:
                reasons.append(tr("One {service} service is no longer there", service=title))
            for provider, found in there:
                if not isinstance(found, Provided):
                    continue
                x = held.get(provider if use.many else "")
                if asks(use.scope) and (x is None or x.scope != use.scope):
                    ask = True
                if x is not None and x.scope != use.scope:
                    reasons.append(
                        tr("What the application may use of the {service} service has changed",
                           service=title)
                    )  # fmt: skip
                if x is None:
                    reasons.append(tr("The {service} service is available now", service=title))
                elif not _same(x, found):
                    reasons.append(tr("The {service} service is another one now", service=title))
                elif (x.url, x.address, x.port) != (found.url, found.address, found.port):
                    reasons.append(
                        tr("The {service} service is at another address now", service=title)
                    )
                elif refused and w.id in refused:
                    reasons.append(
                        tr("The {service} service no longer accepts the key of {name}",
                           service=title, name=w.name)
                    )  # fmt: skip
        if {x.slot for x in w.wiring} - {u.slot for u in w.uses}:
            reasons.append(tr("Its adapter no longer says that it uses all of these services"))
        if reasons:
            if ask:
                reasons += [scope_text(u.scope) for u in w.uses if asks(u.scope)]
            reason = reasons[0]
            for more in reasons[1:]:
                reason = tr("{what}. {then}", what=reason, then=more)
            out.append({"workload": w.id, "reason": reason, "ask": ask})
    return out


async def check_keys(rt: Runtime, asked: dict[str, float]) -> set[str]:
    """Ask each service whether it still accepts the key of every application wired to it,
    at most every `CHECK_EVERY` seconds. Returns the applications whose key was refused.
    A service that does not answer proves nothing."""
    refused: set[str] = set()
    now = time.monotonic()
    for w in _live(rt):
        if w.state != WorkloadState.RUNNING:
            continue
        for x in w.wiring:
            key = f"{w.id}/{x.slot}" + (f"/{x.provider}" if x.index else "")
            if now - asked.get(key, -CHECK_EVERY) < CHECK_EVERY and key + "!" not in asked:
                continue
            asked[key] = now
            asked.pop(key + "!", None)
            if await accepted(rt, x) is False:
                refused.add(w.id)
                asked[key + "!"] = now  # asked again at the next round, until it is mended
    return refused


async def accepted(rt: Runtime, x: Wired) -> bool | None:
    """Whether the service accepts the key: True, False (401 or 403), or None when it did
    not answer."""
    if x.slot == DIRECTORY:
        return await _directory_accepted(rt, x)
    path = {
        Slot.VULNERABILITY_DATA.value: "/v1/status",
        Slot.AI_MODEL.value: "/models",
        Slot.AI_ENGINE.value: "/v1/models",
    }[x.slot]
    try:
        key = await asyncio.to_thread(rt.vault.reveal, x.secret_id)
    except Exception:
        return None
    context: ssl.SSLContext | bool = True
    if x.ca_pem:
        context = ssl.create_default_context(cadata=x.ca_pem)
    try:
        async with httpx.AsyncClient(
            verify=context, transport=transport, timeout=10.0, follow_redirects=False
        ) as client:
            answer = await client.get(x.url + path, headers={"Authorization": f"Bearer {key}"})
    except (httpx.HTTPError, ssl.SSLError, OSError):
        return None
    if answer.status_code in (401, 403):
        return False
    return True if answer.status_code < 400 else None


async def _directory_accepted(rt: Runtime, x: Wired) -> bool | None:
    """A `manage` account signs in to the Directory with its password, and gets a new one
    well before FreeIPA lets the password run out. A system account (`read`) has no expiry
    and is not asked: OpsTend speaks no LDAP."""
    from datetime import UTC, datetime

    from opstend import directory

    if x.scope != "manage":
        return None
    try:
        made = datetime.fromisoformat(x.made_at.replace("Z", "+00:00"))
    except ValueError:
        made = None
    if made is not None and datetime.now(UTC) - made > directory.APP_RENEW:
        return False
    try:
        key = await asyncio.to_thread(rt.vault.reveal, x.secret_id)
    except Exception:
        return None
    return await directory.app_account_works(rt, x.key_name, key)


# -- what the person sees -----------------------------------------------------------------------


def status(rt: Runtime, w: Workload) -> list[dict[str, Any]]:
    """Per service the application uses: whether it is connected, and if not, why."""
    out = []
    for use in w.uses:
        given = [x for x in w.wiring if x.slot == use.slot]
        x = given[0] if given else None
        entry: dict[str, Any] = {
            "service": use.slot,
            "title": _title(use.slot),
            "required": use.required,
            "connected": x is not None,
            "url": ", ".join(g.url for g in given) or None,
            "scope": use.scope,
            "may": scope_text(use.scope),
        }
        try:
            there = offered(rt, use)
            if not there:
                raise _none(use.slot)
            if why := next((f for _, f in there if isinstance(f, Unavailable)), None):
                raise why
            if x is None:
                entry["text"] = tr(
                    "The {service} service is available now. {name} is connected to it next.",
                    service=_title(use.slot),
                    name=w.name,
                )
        except Unavailable as exc:
            entry["text"] = exc.text
        out.append(entry)
    return out


def notes(rt: Runtime, w: Workload) -> list[Any]:
    """What the application's page says about services it uses that are not as they
    should be. Sandboxes are not connected, so there is nothing to say."""
    if w.environment != Environment.PRODUCTION:
        return []
    said = {str(x["text"]): x["text"] for x in status(rt, w) if "text" in x}
    return list(said.values())


def preview(rt: Runtime, w: Workload) -> tuple[Any, list[Any]]:
    """Before an application is installed: why a required service stops it, and one
    sentence for every service it can use."""
    blocked: Any = ""
    notes: list[Any] = []
    if w.environment != Environment.PRODUCTION:
        return blocked, notes
    for use in w.uses:
        try:
            there = offered(rt, use) or [("", _none(use.slot))]
        except Unavailable as exc:
            there = [("", exc)]
        connected, why = False, None
        for _, found in there:
            try:
                if isinstance(found, Unavailable):
                    raise found
                if found.workload != _apps():
                    _actions(rt, found)  # a service that cannot make a key is not "connected"
            except Unavailable as exc:
                why = exc
                continue
            connected = True
            notes.append(
                tr(
                    "Is connected to the {service} service at {url}, with a key of its own.",
                    service=_title(use.slot),
                    url=found.url,
                )
            )
        if why is None or (use.required and connected):
            continue
        if use.required:
            blocked = blocked or tr(
                "{name} needs the {service} service and cannot be installed yet: {reason}",
                name=w.name,
                service=_title(use.slot),
                reason=why.text,
            )
        else:
            notes.append(
                tr(
                    "Starts without the {service} service ({reason}) and is connected to it "
                    "as soon as it is there.",
                    service=_title(use.slot),
                    reason=why.text,
                )
            )
    return blocked, notes


def warnings(w: Workload) -> list[Any]:
    """Before an application is installed: what its keys would let it use beyond the
    models of this machine, in plain words. Empty when it asks for no more."""
    if w.environment != Environment.PRODUCTION:
        return []
    return [scope_text(u.scope) for u in w.uses if asks(u.scope)]


def waiting(rt: Runtime) -> list[Any]:
    """For the incidents: running applications whose services are not there, so that
    nobody is left wondering why an application does without them."""
    out = []
    for w in _live(rt):
        if w.state != WorkloadState.RUNNING:
            continue
        held = {x.slot for x in w.wiring}
        for use in w.uses:
            if use.slot in held:
                continue
            try:
                there = offered(rt, use)
            except Unavailable as exc:
                out.append((w, use, exc))
                continue
            # A gateway without any engine is a choice (its other models); one that is
            # there and cannot be given is not.
            if why := next((f for _, f in there if isinstance(f, Unavailable)), None):
                out.append((w, use, why))
    return out


# -- what the jobs call -----------------------------------------------------------------------


def _workload(rt: Runtime, workload_id: str) -> Workload:
    doc = rt.store.get("workload", workload_id)
    if doc is None:
        raise RuntimeError(tr("The application no longer exists."))
    return Workload.model_validate(doc)


async def action(rt: Runtime, what: str, p: dict[str, Any]) -> dict[str, Any]:
    """`wire`: the fields of an application's record for the services it uses (a required
    service that is not there raises, after the keys made for the others are switched off);
    `done` / `undo`: the change that used them worked / did not; `unwire`: the application
    is removed; `sync`: the hosts hold the ways applications need."""
    if what == "wire":
        w = _workload(rt, p["workload"])
        out = await wire(rt, w, bool(p.get("rotate")))
        if out.blocked:
            await undo(rt, out)
            raise RuntimeError(out.blocked)
        try:
            coming = apply(w, out.wired).model_copy(
                update={
                    "host_id": p.get("host") or w.host_id,
                    "state": WorkloadState.DEPLOYING,
                }
            )
            await sync_hosts(rt, [coming])
        except Exception:
            await undo(rt, out)
            raise
        return {"fields": out.fields(w), "outcome": out}
    if what == "done":
        await done(rt, p["outcome"])
        await sync_hosts(rt)
        return {}
    if what == "undo":
        await undo(rt, p["outcome"])
        return {}
    if what == "unwire":
        w = _workload(rt, p["workload"])
        await unwire(rt, w)
        gone = strip(w).model_dump(mode="json")
        # Whoever may use an emergency path was decided for this key: it goes with it.
        return {**{k: gone[k] for k in ("services", "secrets", "files", "wiring")}, "emergency": []}
    if what == "sync":
        await settle(rt)
        await sync_hosts(rt)
        return {}
    raise RuntimeError(f"unknown request {what}")
