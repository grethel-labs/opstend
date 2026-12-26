"""AI engines that run as services of their own (docs/design-requirements.md, 4).

An engine adapter says `provides: [ai-engine]`; the AI gateway says `uses` it with
`many: true` and is given every engine of the fleet, numbered. What OpsTend needs to
know of an engine is where it listens, which it knows itself, and the certificate
authority to trust, which the engine's action `connection` prints.

An engine's ports are published on the local network, so its host lets only the hosts
that use it open them (`guards`), and OpsTend's controllers, which ask whether keys are
still accepted. An engine nobody uses is closed.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import ssl
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from opstend import i18n
from opstend.entry.hostside import Guard
from opstend.i18n import I18nStr, tr
from opstend.system_services import Slot
from opstend.workloads.models import Environment, Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.engines")

FEATURE = "ai-engines"  # in a node's feature list: it connects engines and guards their ports
SLOT = Slot.AI_ENGINE.value
CONNECTION = "uses.engines"  # store meta: workload id -> {host, ca_pem} or {host, why}
READ_EVERY = 600.0  # seconds after which an engine is asked for its authority again
GONE = (WorkloadState.REMOVED, WorkloadState.EXPIRED, WorkloadState.DRAFT)


def provides(rt: Runtime, workload_id: str) -> bool:
    from opstend.actions import running_adapter

    adapter = running_adapter(rt.store, workload_id)
    return adapter is not None and Slot.AI_ENGINE in adapter.provides


def every(rt: Runtime, extra: list[Workload] | None = None) -> list[Workload]:
    """The engines of the fleet that are not removed, by id. `extra` are applications as
    they are about to be."""
    apps = {d["id"]: Workload.model_validate(d) for d in rt.store.list("workload")}
    apps.update({w.id: w for w in extra or []})
    return [
        w
        for _, w in sorted(apps.items())
        if w.environment == Environment.PRODUCTION
        and w.state not in GONE
        and w.host_id
        and provides(rt, w.id)
    ]


def listens(rt: Runtime, w: Workload) -> tuple[str, int, int | None]:
    """(address, API port, control port) as the engine is installed: the first port it
    publishes answers requests, a second one is its control API. ("", 0, None) while that
    is not known."""
    host = rt.store.get("host", w.host_id or "") or {}
    address = str(w.address or "").split("/")[0] or str(host.get("address") or "")
    ports = [w.host_port(p.container, p.protocol)
             for s in w.services for p in s.ports if p.exposure != "internal"]  # fmt: skip
    try:
        address = str(ipaddress.IPv4Address(address))
    except ValueError:
        return "", 0, None
    if not ports:
        return "", 0, None
    return address, ports[0], ports[1] if len(ports) > 1 else None


# -- the certificate authority ----------------------------------------------------------


def known(rt: Runtime) -> dict[str, dict[str, Any]]:
    try:
        found = json.loads(rt.store.meta(CONNECTION) or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


async def _read(rt: Runtime, w: Workload) -> dict[str, str]:
    """What the engine's action `connection` says, checked against where it listens."""
    from opstend import vulndata
    from opstend.actions import running_adapter

    address = listens(rt, w)[0]
    adapter = running_adapter(rt.store, w.id)
    action = next((a for a in adapter.actions if a.id == "connection"), None)
    if action is None or not address:
        raise RuntimeError(
            tr("{name} has no action that says which certificate to trust.", name=w.name)
        )
    live: Any = rt.backend
    said = vulndata.parse_connection(
        str(await live.backup_ops().run_command(w.id, action.command, action.service))
    )
    url = urlsplit(str(said.get("url") or ""))
    if url.hostname != address:
        raise RuntimeError(
            tr(
                "The certificate of {name} does not name the address of its host. Set its "
                "setting for the address clients use to {address}.",
                name=w.name,
                address=address,
            )
        )
    ca_pem = str(said.get("ca_pem") or "")
    try:
        ssl.create_default_context(cadata=ca_pem)
    except (ssl.SSLError, ValueError):
        raise RuntimeError(
            tr("{name} has no action that says which certificate to trust.", name=w.name)
        ) from None
    return {"ca_pem": ca_pem}


async def refresh(rt: Runtime, read: dict[str, float]) -> None:
    """Learn the authority of every running engine: when it is new or on another host,
    and every `READ_EVERY` seconds (it may have been given a new one). `read` remembers
    when each was asked."""
    before = known(rt)
    after: dict[str, dict[str, Any]] = {}
    now = time.monotonic()
    for w in every(rt):
        have = before.get(w.id)
        if have is not None:
            after[w.id] = have
        if w.state != WorkloadState.RUNNING:
            continue
        moved = have is None or have.get("host") != w.host_id
        if not moved and now - read.get(w.id, -READ_EVERY) < READ_EVERY:
            continue
        read[w.id] = now
        try:
            after[w.id] = {"host": w.host_id or "", **await _read(rt, w)}
        except Exception as exc:
            log.warning("%s did not say its connection: %s", w.id, str(exc)[:200])
            if moved:
                after[w.id] = {"host": w.host_id or "", "why": _kept(exc)}
    value = json.dumps(after, sort_keys=True)
    if value != json.dumps(before, sort_keys=True):
        await rt.write({"op": "meta", "key": CONNECTION, "value": value})


async def learn(rt: Runtime, w: Workload) -> None:
    """Read the authority of one engine now, right after its first start, so that a
    gateway installed in the same job is connected to it at once instead of after the
    next round of `refresh`. A failure says why, in plain words."""
    said = {"host": w.host_id or "", **await _read(rt, w)}
    before = known(rt)
    if before.get(w.id) != said:
        value = json.dumps({**before, w.id: said}, sort_keys=True)
        await rt.write({"op": "meta", "key": CONNECTION, "value": value})


def _kept(exc: Exception) -> dict[str, Any]:
    """Why, as stored: a text of ours keeps its template, to be read in any language."""
    text = exc.args[0] if exc.args else ""
    if isinstance(text, I18nStr):
        return text.meta()
    return {"t": "{reason}", "p": {"reason": i18n.said(exc, 400)}}


def why(said: dict[str, Any]) -> str:
    """Why the engine's connection is not known."""
    meta = said.get("why")
    if not isinstance(meta, dict):
        return ""
    return tr(str(meta.get("t") or ""), **dict(meta.get("p") or {}))


# -- who may open an engine's ports -----------------------------------------------------


def _ipv4(value: str) -> str | None:
    try:
        return str(ipaddress.IPv4Address(value.split("/")[0]))
    except ValueError:
        return None


def guards(rt: Runtime, extra: list[Workload] | None = None) -> dict[str, list[Guard]]:
    """Per host: its engines' ports, and who may open them: the hosts of the applications
    wired to the engine, those applications' outbound networks when they are on the same
    host, and OpsTend's controllers."""
    found = every(rt, extra)
    if not found:
        return {}
    hosts = {d["id"]: str(d.get("address") or "") for d in rt.store.list("host")}
    controllers = {a for n in rt.fleet().nodes() if n.voter and (a := _ipv4(n.address)) is not None}
    apps = [Workload.model_validate(d) for d in rt.store.list("workload")]
    apps += extra or []  # what they are about to be counts as well as what they are
    out: dict[str, list[Guard]] = {}
    for engine in found:
        address, port, control = listens(rt, engine)
        if not address:
            continue
        sources, networks = set(controllers), set()
        for w in apps:
            if (
                not w.host_id
                or w.environment != Environment.PRODUCTION
                or w.state in GONE
                or not any(x.provider == engine.id for x in w.wiring)
            ):
                continue
            if w.host_id == engine.host_id:
                networks.add(w.network_name if w.network.egress == "internet" else
                             f"{w.network_name}-out")  # fmt: skip
            elif where := _ipv4(str(w.address or "")) or _ipv4(hosts.get(w.host_id, "")):
                sources.add(where)
                if host := _ipv4(hosts.get(w.host_id, "")):
                    sources.add(host)  # its way out leaves with the host's address
        for p in filter(None, (port, control)):
            out.setdefault(engine.host_id or "", []).append(
                Guard(
                    address=address,
                    port=p,
                    sources=tuple(sorted(sources)),
                    networks=tuple(sorted(networks)),
                )
            )
    return out
