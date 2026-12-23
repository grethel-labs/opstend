"""The emergency path of the AI gateway, as far as OpsTend decides it.

While the local models are not available, a gateway can answer chosen requests of
chosen applications through a provider (docs/design-requirements.md, section 5). The
gateway holds the rules, because only it sees the requests; OpsTend holds the decision:

* A person allows it, per application and local model, for a chain of providers
  (`emergency.grant`, an administrator approves the preview). Nothing else does: it is
  not part of the adapter format, and no model can prepare it.
* The grant is for the application's own key (`workloads.uses`). It is kept with the
  application, given to the gateway, read back, and put in place again when the key
  changes. Switching the key off, as removing the application does, ends it at the gateway.
* One switch turns every grant off.
* The leader looks at each gateway with a grant: an incident while the path is in use or
  waits for approval, and the start and end in the audit log. Nothing OpsTend keeps or
  says holds anything of a request.
"""

from __future__ import annotations

import json
import logging
import re
import ssl
from collections.abc import Iterable
from datetime import datetime
from fnmatch import fnmatch
from typing import TYPE_CHECKING, Any

import httpx

from opstend import i18n
from opstend.core.models import Severity
from opstend.i18n import tr, trn
from opstend.refusals import ForReader
from opstend.selfmanage.reconciler import Incident
from opstend.system_services import Slot
from opstend.workloads import holdback
from opstend.workloads.models import (
    Egress,
    Emergency,
    Environment,
    Wired,
    Workload,
    WorkloadState,
)

if TYPE_CHECKING:
    from opstend.core.store import Store
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.emergency")

FEATURE = "emergency-path"  # in a node's feature list: it keeps an application's grants
OFF = "emergency.off"  # store meta: "yes" while the one switch is off
SEEN = "emergency.seen"  # store meta: gateway id -> what it said last
ADMIN_ENV = "GATEWAY_ADMIN_PASSWORD"  # where the gateway gets its management password
ALIAS = re.compile(r"local:[a-z0-9][a-z0-9._-]{0,63}")
ENTRY = re.compile(r"[a-z][a-z0-9-]{1,30}:[\x21-\x7e]{1,160}")
# Set by tests: every request then goes to this instead of the network.
transport: httpx.AsyncBaseTransport | None = None


class Failed(ForReader, RuntimeError):
    """Why something could not be done, for the person."""


class Unsupported(Failed):
    """A gateway of an earlier version: it has no emergency path."""


class Unreachable(Failed):
    pass


# -- who is who ---------------------------------------------------------------------------


def _apps(rt: Runtime) -> list[Workload]:
    return [Workload.model_validate(d) for d in rt.store.list("workload")]


def _gone(w: Workload) -> bool:
    return w.state in (WorkloadState.REMOVED, WorkloadState.EXPIRED)


def _line(w: Workload, gateway: str) -> Wired | None:
    return next(
        (x for x in w.wiring if x.slot == Slot.AI_MODEL.value and x.provider == gateway), None
    )


def consumers(rt: Runtime, gateway: str) -> list[tuple[Workload, Wired]]:
    """The applications with a key of their own at this gateway. Zorec has none: it uses
    the gateway's shared key, and so can never be given a grant."""
    return [
        (w, x)
        for w in _apps(rt)
        if w.environment == Environment.PRODUCTION
        and not _gone(w)
        and (x := _line(w, gateway)) is not None
    ]


def is_gateway(rt: Runtime, workload: str) -> bool:
    from opstend import model_service

    managed = model_service.load(rt)
    return bool(consumers(rt, workload)) or (managed is not None and managed.workload == workload)


def switched_off(rt: Runtime) -> bool:
    return rt.store.meta(OFF) == "yes"


def _name(rt: Runtime, workload: str) -> str:
    return str((rt.store.get("workload", workload) or {}).get("name") or workload)


# -- talking to the gateway ---------------------------------------------------------------


def _endpoint(rt: Runtime, gateway: str) -> tuple[str, str]:
    """Where the gateway's management API is, and the authority to trust for it."""
    from opstend import model_service

    for _, x in consumers(rt, gateway):
        return x.url.removesuffix("/v1"), x.ca_pem
    managed = model_service.load(rt)
    if managed is not None and managed.workload == gateway:
        config = rt.ai.provider(managed.provider)
        if config is not None and config.url:
            return config.url.removesuffix("/v1"), config.ca_pem or ""
    raise Unreachable(
        tr("OpsTend does not know the address of {name} yet.", name=_name(rt, gateway))
    )


async def call(
    rt: Runtime, gateway: str, method: str, path: str, body: Any = None
) -> dict[str, Any]:
    """One request to the gateway's management API under `/admin/v1/emergency`."""
    url, ca_pem = _endpoint(rt, gateway)
    doc = rt.store.get("workload", gateway) or {}
    secret_id = (doc.get("secrets") or {}).get(ADMIN_ENV)
    name = _name(rt, gateway)
    if not secret_id:
        raise Failed(tr("OpsTend does not hold the management password of {name}.", name=name))
    password = rt.vault.reveal(secret_id)
    context: ssl.SSLContext | bool = ssl.create_default_context(cadata=ca_pem) if ca_pem else True
    try:
        async with httpx.AsyncClient(
            verify=context,
            transport=transport,
            timeout=60.0,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            answer = await client.request(
                method,
                f"{url}/admin/v1/emergency{path}",
                json=body,
                headers={"Authorization": f"Bearer {password}"},
            )
        found = answer.json()
    except (httpx.HTTPError, ssl.SSLError, OSError, ValueError) as exc:
        raise Unreachable(tr("{name} does not answer.", name=name)) from exc
    error = (found.get("error") or {}) if isinstance(found, dict) else {}
    if answer.status_code == 404 and error.get("code") == "not_found" and method == "GET":
        raise Unsupported(
            tr("This version of {name} has no emergency path. Update it first.", name=name)
        )
    if answer.status_code >= 400 or not isinstance(found, dict):
        said = " ".join(str(error.get("message") or answer.status_code).split())[:200]
        raise Failed(tr("{name} refused: {reason}", name=name, reason=said))
    return found


def _provider(entry: str) -> str:
    return entry.partition(":")[0]


def _allowed(w: Workload, host: str) -> bool:
    """Whether the gateway's outbound allowlist opens `host`."""
    if Egress(w.network.egress) == Egress.INTERNET:
        return True
    return Egress(w.network.egress) == Egress.ALLOWLIST and any(
        fnmatch(host, pattern) for pattern in w.network.egress_hosts
    )


# -- what a person decides ----------------------------------------------------------------


def check(store: Store, p: dict[str, Any]) -> tuple[Workload, Wired, Workload]:
    """The application, its way to the gateway and the gateway; refuses what cannot be."""
    app_doc = store.get("workload", str(p.get("workload")))
    gateway_doc = store.get("workload", str(p.get("gateway")))
    if app_doc is None or gateway_doc is None:
        raise Failed(tr("Workload not found"))
    app, gateway = Workload.model_validate(app_doc), Workload.model_validate(gateway_doc)
    line = _line(app, gateway.id)
    if line is None or app.environment != Environment.PRODUCTION or _gone(app):
        raise Failed(
            tr(
                "{app} has no key of its own at {gateway}, so it cannot be allowed the emergency "
                "path. Only applications connected to the AI model service have one.",
                app=app.name,
                gateway=gateway.name,
            )
        )
    chain = p.get("chain")
    if (
        not ALIAS.fullmatch(str(p.get("alias")))
        or not isinstance(chain, list)
        or not 1 <= len(chain) <= 5
        or len(set(chain)) != len(chain)
        or not all(isinstance(c, str) and ENTRY.fullmatch(c) for c in chain)
        or any(_provider(c) == "local" for c in chain)
        or p.get("secrets", "refuse") not in ("refuse", "redact")
    ):
        raise Failed(tr("Choose a local model or alias, and one to five models of providers."))
    return app, line, gateway


def describe_grant(store: Store, p: dict[str, Any]) -> Any:
    """What the preview of a grant says."""
    app, _, gateway = check(store, p)
    said = tr(
        "Let {app} use the emergency path of {gateway}: while {alias} is not available there, "
        "requests that {app} marks as shareable may go to {providers}, in this order. Text only, "
        "without files or tools, within a budget. What is sent leaves this fleet: subscriptions "
        "and cloud accounts are used under their provider's terms, and the decision is yours.",
        app=app.name,
        gateway=gateway.name,
        alias=p["alias"],
        providers=", ".join(p["chain"]),
    )
    secrets = (
        tr(
            "Passwords and keys that are recognised are removed before sending; recognising them "
            "is not certain."
        )
        if p.get("secrets") == "redact"
        else tr("A request that seems to hold a password or key is refused.")
    )
    ask = (
        tr("It waits for your approval at every outage.")
        if p.get("ask_first")
        else tr("During an outage it starts by itself.")
    )
    return i18n.joined([said, secrets, ask], " ")


async def _give(
    rt: Runtime, gateway: str, client: str, record: Emergency, state: dict[str, Any]
) -> None:
    """Put one grant in place at the gateway and see that it is there."""
    for provider in sorted({_provider(c) for c in record.chain}):
        if provider not in state.get("providers", []):
            await call(rt, gateway, "POST", "/providers", {"name": provider, "approved": True})
    wanted = {
        "client": client,
        "alias": record.alias,
        "chain": list(record.chain),
        "secrets": record.secrets,
        "ask_first": record.ask_first,
    }
    await call(rt, gateway, "POST", "/grants", wanted)
    shown = await call(rt, gateway, "GET", "")
    if not any(_is(g, wanted) for g in shown.get("grants", [])):
        raise Failed(
            tr("{name} does not show the grant, so nothing is allowed.", name=_name(rt, gateway))
        )


def _is(grant: dict[str, Any], wanted: dict[str, Any]) -> bool:
    return all(grant.get(k) == v for k, v in wanted.items())


async def _keep(rt: Runtime, workload: str, records: list[Emergency]) -> None:
    doc = rt.store.get("workload", workload)
    if doc is None:
        return
    data = {**doc, "emergency": [r.model_dump(mode="json") for r in records]}
    await rt.write({"op": "put", "kind": "workload", "id": workload, "data": data})


async def grant(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    app, line, gateway = check(rt.store, p)
    if old := holdback.old_nodes(rt, FEATURE):
        raise Failed(
            tr(
                "Update OpsTend on these nodes first: {names}. An older version would forget who "
                "may use the emergency path.",
                names=", ".join(old),
            )
        )
    if switched_off(rt):
        raise Failed(
            tr("The emergency path is switched off for every application. Switch it on first.")
        )
    state = await call(rt, gateway.id, "GET", "")
    available = {a["name"]: a for a in state.get("available", [])}
    for entry in p["chain"]:
        found = available.get(_provider(entry))
        if found is None or not found.get("ready"):
            raise Failed(
                tr(
                    "{provider} is not connected in {gateway}: sign in or add the connection "
                    "there first.",
                    provider=_provider(entry),
                    gateway=gateway.name,
                )
            )
        if found.get("host") and not _allowed(gateway, str(found["host"])):
            raise Failed(
                tr(
                    "{gateway} may not reach {host}: that address is not among its allowed "
                    "connections.",
                    gateway=gateway.name,
                    host=found["host"],
                )
            )
    record = Emergency(
        alias=p["alias"],
        chain=list(p["chain"]),
        secrets=p.get("secrets", "refuse"),
        ask_first=bool(p.get("ask_first")),
        gateway=gateway.id,
    )
    await _give(rt, gateway.id, line.key_name, record, state)
    others = [r for r in app.emergency if (r.gateway, r.alias) != (gateway.id, record.alias)]
    await _keep(rt, app.id, [*others, record])
    return {"granted": True}


async def revoke(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Take it away. What OpsTend keeps goes first: if the gateway cannot be told now, the
    leader tells it as soon as it answers."""
    doc = rt.store.get("workload", str(p.get("workload")))
    if doc is None:
        raise Failed(tr("Workload not found"))
    app = Workload.model_validate(doc)
    gateway, alias = str(p.get("gateway")), p.get("alias")
    kept = [r for r in app.emergency if r.gateway != gateway or (alias and r.alias != str(alias))]
    await _keep(rt, app.id, kept)
    await _remember(rt, gateway, {**_seen(rt).get(gateway, {}), "tidy": True})
    try:
        await _tidy(rt, gateway, await call(rt, gateway, "GET", ""))
    except Failed as exc:
        return {"revoked": True, "later": str(exc)}
    return {"revoked": True}


async def switch(rt: Runtime, on: bool, user: str) -> dict[str, Any]:
    """The one switch for every grant of every gateway."""
    await rt.write({"op": "meta", "key": OFF, "value": "" if on else "yes"})
    rt.audit.record(user, "emergency.switch", "emergency", detail={"on": on})
    later = []
    for gateway in sorted(_gateways(rt)):
        try:
            await call(rt, gateway, "POST", "", {"enabled": on})
        except Failed:
            later.append(_name(rt, gateway))
    return {"on": on, "later": later}


async def approve(
    rt: Runtime, gateway: str, app: str, alias: str, user: str, *, since: str | None = None
) -> None:
    """For a grant that asks first: yes, for the outage that is on."""
    doc = rt.store.get("workload", app)
    line = _line(Workload.model_validate(doc), gateway) if doc else None
    if line is None:
        raise Failed(tr("Workload not found"))
    if since is not None:
        state = await call(rt, gateway, "GET", "")
        if switched_off(rt) or not since or not state.get("active") or state.get("since") != since:
            raise Failed(tr("The outage changed. Read the gateway again before approving."))
    await call(rt, gateway, "POST", "/approve", {"client": line.key_name, "alias": alias})
    rt.audit.record(
        user, "emergency.approve", f"workload/{app}", detail={"gateway": gateway, "alias": alias}
    )


async def action(rt: Runtime, name: str, p: dict[str, Any]) -> dict[str, Any]:
    if name == "emergency.switch":
        return await switch(rt, p["on"], p["user"])
    if name == "emergency.approve":
        await approve(rt, p["gateway"], p["workload"], p["alias"], p["user"], since=p["since"])
        return {"approved": True}
    return await {"emergency.grant": grant, "emergency.revoke": revoke}[name](rt, p)


# -- looking after it -------------------------------------------------------------------------


def _seen(rt: Runtime) -> dict[str, dict[str, Any]]:
    return dict(json.loads(rt.store.meta(SEEN) or "{}"))


async def _remember(rt: Runtime, gateway: str, value: dict[str, Any] | None) -> None:
    all_ = _seen(rt)
    if value:
        all_[gateway] = value
    else:
        all_.pop(gateway, None)
    text = json.dumps(all_, sort_keys=True)
    if text != (rt.store.meta(SEEN) or "{}"):
        await rt.write({"op": "meta", "key": SEEN, "value": text})


def _gateways(rt: Runtime) -> set[str]:
    apps = _apps(rt)
    installed = {
        w.id
        for w in apps
        if w.environment == Environment.PRODUCTION
        and not _gone(w)
        and any(a.get("id") == "emergency-off" for a in (w.definition or {}).get("actions", []))
    }
    return installed | {r.gateway for w in apps for r in w.emergency} | set(_seen(rt))


def _records(rt: Runtime, gateway: str) -> Iterable[tuple[Workload, Wired, Emergency]]:
    for w, line in consumers(rt, gateway):
        for record in w.emergency:
            if record.gateway == gateway:
                yield w, line, record


def _ours(rt: Runtime, client: str) -> bool:
    """Whether the gateway's client is a key OpsTend made for an application."""
    found = re.fullmatch(r"(.+)-[0-9a-f]{8}", client)
    return found is not None and rt.store.get("workload", found.group(1)) is not None


async def _tidy(rt: Runtime, gateway: str, state: dict[str, Any]) -> None:
    """Make the gateway hold exactly what was decided: grants missing for an application's
    current key are put in place, those nobody decided (any more) are removed, and so are
    approvals of providers no grant names."""
    wanted = {(x.key_name, r.alias): r for _, x, r in _records(rt, gateway)}
    held = {(g["client"], g["alias"]): g for g in state.get("grants", [])}
    for client, alias in held:
        if (client, alias) not in wanted and _ours(rt, client):
            await call(rt, gateway, "DELETE", f"/grants/{client}/{alias}")
    for (client, alias), record in wanted.items():
        there = held.get((client, alias))
        same = {"chain": record.chain, "secrets": record.secrets, "ask_first": record.ask_first}
        if there is None or not _is(there, same):
            await _give(rt, gateway, client, record, state)
    used = {_provider(c) for r in wanted.values() for c in r.chain}
    used |= {_provider(c) for g in held.values() if not _ours(rt, g["client"]) for c in g["chain"]}
    for provider in state.get("providers", []):
        if provider not in used:
            await call(rt, gateway, "POST", "/providers", {"name": provider, "approved": False})


def _when(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


def _incidents(rt: Runtime, gateway: str, state: dict[str, Any]) -> list[Incident]:
    if not state.get("active"):
        return []
    name, target = _name(rt, gateway), f"workload/{gateway}"
    keys = {x.key_name: w.name for w, x in consumers(rt, gateway)}
    out = []
    waiting = sorted({keys.get(x["client"], x["client"]) for x in state.get("waiting", [])})
    since = _when(state.get("since"))
    count = int(state.get("count") or 0)
    if count or len(waiting) < len({g["client"] for g in state.get("grants", [])}):
        providers = state.get("to") or sorted(
            {c for g in state.get("grants", []) for c in g["chain"]}
        )
        out.append(
            Incident(
                f"emergency:{gateway}",
                target,
                tr("{name} uses its emergency path", name=name),
                trn(
                    "Since {time:%H:%M} UTC the AI gateway has answered {count} request through "
                    "{provider}, only those marked shareable. Everything else gets an error. "
                    "Change this under Applications, {gateway}, Emergency path.",
                    "Since {time:%H:%M} UTC the AI gateway has answered {count} requests through "
                    "{provider}, only those marked shareable. Everything else gets an error. "
                    "Change this under Applications, {gateway}, Emergency path.",
                    count=count,
                    time=since,
                    provider=", ".join(providers),
                    gateway=name,
                ),
                Severity.MEDIUM,
                "needs_operator",
            )
        )
    if waiting:
        out.append(
            Incident(
                f"emergency:{gateway}:waiting",
                target,
                tr("{name} waits for you to open its emergency path", name=name),
                tr(
                    "The local models are not available. These may use the emergency path only "
                    "after you approve it for this outage: {apps}. Approve it under "
                    "Applications, {name}, Emergency path.",
                    apps=", ".join(waiting),
                    name=name,
                ),
                Severity.HIGH,
                "needs_operator",
            )
        )
    return out


async def _note(rt: Runtime, gateway: str, state: dict[str, Any]) -> None:
    """The start and the end of using the path, in the audit log."""
    before = _seen(rt).get(gateway, {})
    target = f"workload/{gateway}"
    if state.get("active") and not before.get("active"):
        rt.audit.record(
            "opstend", "emergency.started", target, detail={"since": state.get("since")}
        )
    if before.get("active") and not state.get("active"):
        last = state.get("last") or {}
        since, until = _when(before.get("since")), _when(last.get("until"))
        ended = not state.get("engine_down") and since is not None and until is not None
        detail: dict[str, Any] = {
            "count": last.get("count", before.get("count", 0)) if ended else before.get("count", 0),
            "reason": "local_models_back" if ended else "switched_off_or_removed",
        }
        if since is not None and until is not None and ended:
            detail["minutes"] = max(1, round((until - since).total_seconds() / 60))
        rt.audit.record("opstend", "emergency.ended", target, detail=detail)
    keep = {k: state.get(k) for k in ("active", "since", "count")} if state.get("active") else None
    await _remember(rt, gateway, keep)


async def look(rt: Runtime) -> list[Incident]:
    """Look at every gateway with a grant (or with something left to tell it)."""
    out: list[Incident] = []
    for gateway in sorted(_gateways(rt)):
        doc = rt.store.get("workload", gateway)
        if doc is None or doc.get("state") in (WorkloadState.REMOVED, WorkloadState.EXPIRED):
            await _remember(rt, gateway, None)
            continue
        try:
            state = await call(rt, gateway, "GET", "")
            if state.get("enabled") == switched_off(rt):
                await call(rt, gateway, "POST", "", {"enabled": not switched_off(rt)})
                state = await call(rt, gateway, "GET", "")
            await _tidy(rt, gateway, state)
        except Unreachable:
            continue  # the gateway's own health says so; what it said last stays
        except Failed as exc:
            out.append(
                Incident(
                    f"emergency:{gateway}:grants",
                    f"workload/{gateway}",
                    tr("The emergency path of {name} is not as decided", name=_name(rt, gateway)),
                    exc.args[0],
                    Severity.MEDIUM,
                    "needs_operator",
                )
            )
            continue
        except Exception:
            log.warning("the emergency path of %s could not be looked at", gateway, exc_info=True)
            continue
        await _note(rt, gateway, state)
        out += _incidents(rt, gateway, state)
    return out


# -- what a person sees ------------------------------------------------------------------------


async def view(rt: Runtime, gateway: str) -> dict[str, Any]:
    """For the gateway's page: who may use the path, what can be chosen and what it does."""
    out: dict[str, Any] = {
        "applies": is_gateway(rt, gateway),
        "on": not switched_off(rt),
        "supported": None,
        "reason": "",
        "apps": [],
        "providers": [],
        "active": False,
        "since": None,
        "count": 0,
        "to": [],
        "waiting": [],
        "last_recovery_minutes": None,
    }
    if not out["applies"]:
        return out
    users = consumers(rt, gateway)
    out["apps"] = [
        {
            "id": w.id,
            "name": w.name,
            "grants": [
                r.model_dump(mode="json", exclude={"gateway"})
                for r in w.emergency
                if r.gateway == gateway
            ],
        }
        for w, _ in users
    ]
    try:
        state = await call(rt, gateway, "GET", "")
    except Failed as exc:
        out["supported"] = False if isinstance(exc, Unsupported) else None
        out["reason"] = exc.args[0]
        return out
    keys = {x.key_name: w for w, x in users}
    last = state.get("last") or {}
    if not state.get("engine_down") and last.get("count", 0):
        since, until = _when(last.get("since")), _when(last.get("until"))
        if since is not None and until is not None and until >= since:
            out["last_recovery_minutes"] = max(1, round((until - since).total_seconds() / 60))
    out.update(
        supported=True,
        providers=[
            {k: p.get(k) for k in ("name", "class", "ready", "models")}
            for p in sorted(
                state.get("available", []),
                key=lambda p: (p.get("class") != "subscription", p.get("name")),
            )
        ],
        active=bool(state.get("active")),
        since=state.get("since"),
        count=state.get("count", 0),
        to=state.get("to", []),
        waiting=[
            {"app": w.id, "name": w.name, "alias": x["alias"]}
            for x in state.get("waiting", [])
            if (w := keys.get(x["client"])) is not None
        ],
    )
    return out
