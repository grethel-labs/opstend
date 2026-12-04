"""The vulnerability data slot: where the security scan gets its knowledge from.

- **builtin** (default): OpsTend asks osv.dev, the CISA KEV catalog and the EPSS API
  itself. Needs internet on the leading node; what leaves the network are the names and
  versions of installed packages.
- **managed**: OpsTend runs the vulnerability data service
  (https://github.com/grethel-labs/advisories) as an application from its curated
  adapter. The service keeps a local copy of the data; the scan asks only it.
- **external**: a service of that kind which runs somewhere else: its address, a key,
  and optionally the certificate authority to trust.

The key is OpsTend's own secret: it stays in the built-in store, whatever fills the
secrets slot. The address and the authority are settings and replicate with the
cluster's data.

When the service does not answer, the scan says so (a finding and an incident, with
what to do) and, unless turned off, falls back to the built-in lookup. See
`opstend.security.fleet` for the scan itself.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field

from opstend import i18n
from opstend.i18n import tr
from opstend.security import advisories

if TYPE_CHECKING:
    from opstend.runtime import Runtime
    from opstend.workloads.catalog import Adapter

log = logging.getLogger("opstend.security")

SLOT = "vulnerability-data"
CONFIG = "vulnerability-data.provider"  # store meta
LOADING = "vulnerability-data.loading"  # store meta: how far a first load is
KEY = "vulnerability-data-key"  # OpsTend's own secret: the key it sends
ADAPTER = "advisories"  # the default; any adapter that meets the contract below may run
SLOT = "vulnerability-data"
KEY_SETTING = "api_key"  # the adapter's setting that takes the first key
TARGET = "system/vulnerability-data"
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
# The first load of the service downloads several gigabytes.
LOAD_PATIENCE = 6 * 3600.0
ANSWER_PATIENCE = 600.0  # for the first answer of a freshly started service
POLL = 10.0

# Set by tests: every client then talks to this instead of the network.
transport: httpx.AsyncBaseTransport | None = None


class Settings(BaseModel):
    provider: Literal["builtin", "managed", "external"] = "builtin"
    address: str = Field(default="", max_length=300)
    ca_pem: str = Field(default="", max_length=20000)
    workload: str = ""  # managed: the application that runs the service
    # When the service does not answer: ask the public services directly meanwhile.
    fallback: bool = True


def load(rt: Runtime) -> Settings:
    raw = rt.store.meta(CONFIG)
    return Settings.model_validate_json(raw) if raw else Settings()


async def save(rt: Runtime, settings: Settings) -> None:
    await rt.write({"op": "meta", "key": CONFIG, "value": settings.model_dump_json()})


def _key(rt: Runtime) -> str:
    try:
        return str(rt.vault.reveal(KEY))
    except KeyError:
        return ""


def client(rt: Runtime, settings: Settings | None = None) -> advisories.Client | None:
    """The service, as OpsTend asks it; None while the slot is built in."""
    settings = settings or load(rt)
    if settings.provider == "builtin" or not settings.address:
        return None
    return advisories.Client(settings.address, _key(rt), settings.ca_pem, transport=transport)


# -- addresses -------------------------------------------------------------------------


def inside(rt: Runtime, host: str) -> bool:
    """Whether `host` is inside the cluster's own networks: an address of a machine or
    node OpsTend manages, or a private address. Only there may the key travel without TLS.
    """
    known = {str(d.get("address") or "") for d in rt.store.list("host")}
    known |= {str(d.get("address") or "") for d in rt.store.list("node")}
    if host in known - {""}:
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


def checked_address(rt: Runtime, address: str) -> str:
    """The address as it is stored, or ValueError with what is wrong with it."""
    address = address.strip().rstrip("/")
    parts = urlsplit(address)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(tr("The address starts with https:// and names a host."))
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError(tr("The address holds no user name, password or query."))
    try:
        _ = parts.port
    except ValueError:
        raise ValueError(tr("The address starts with https:// and names a host.")) from None
    if parts.scheme == "http" and not inside(rt, parts.hostname):
        raise ValueError(
            tr(
                "Without TLS the key could be read on the way. Use https://; plain http:// is "
                "accepted only for an address inside your own network."
            )
        )
    return address


# -- the curated adapter ---------------------------------------------------------------


def candidates(rt: Runtime) -> list[Adapter]:
    """Every adapter that offers the slot, curated or your own; the default first."""
    found = [a for a in rt.adapters().values() if SLOT in (a.provides or [])]
    return sorted(found, key=lambda a: (a.id != ADAPTER, a.name.lower()))


def adapter(rt: Runtime, adapter_id: str | None = None) -> Adapter | None:
    """The adapter OpsTend runs the service from: the one asked for, else the default."""
    found = {a.id: a for a in candidates(rt)}
    return found.get(adapter_id or ADAPTER)


def contract_problems(found: Adapter, demo: bool = False) -> list[str]:
    """What an adapter lacks to be run as the vulnerability data service (the contract
    in docs/reference/interfaces.md); empty when it may run."""
    from opstend.workloads.catalog import AdapterStatus

    problems = []
    if found.status not in (AdapterStatus.CURATED, AdapterStatus.APPROVED):
        problems.append(tr("It is not approved yet: it runs only in a sandbox."))
    if SLOT not in (found.provides or []):
        problems.append(tr("It does not say that it provides vulnerability data."))
    served = [s for s in found.services if s.ports]
    if len(served) != 1:
        problems.append(tr("Exactly one of its services must publish a port (the API)."))
    if not demo and not pinned(found):
        problems.append(tr("Not every image is named by its digest."))
    key = next((s for s in found.settings if s.name == KEY_SETTING), None)
    if key is None or key.type != "secret" or not key.generate or not key.env:
        problems.append(
            tr(
                "It needs a setting {name} of type secret that OpsTend may generate and that "
                "the service accepts as its first key.",
                name=KEY_SETTING,
            )
        )
    return problems


def pinned(found: Adapter | None) -> bool:
    """Whether every image of the adapter is named by its digest. OpsTend runs a system
    service only from an image it can identify exactly.
    """
    return found is not None and all(s.image and DIGEST.search(s.image) for s in found.services)


def not_installable(rt: Runtime, adapter_id: str | None = None) -> str:
    """Why OpsTend cannot run the service itself from this adapter, or ""."""
    found = adapter(rt, adapter_id)
    if found is None:
        if adapter_id:
            return tr("No adapter {name} offers vulnerability data.", name=adapter_id)
        return tr("This version of OpsTend has no adapter for the vulnerability data service.")
    problems = contract_problems(found, rt.demo)
    if problems:
        return tr(
            "OpsTend cannot run {name} as the vulnerability data service: {problems} Run "
            "the service yourself and connect it as your own.",
            name=found.name,
            problems=" ".join(problems),
        )
    return ""


def port(found: Adapter) -> int:
    """The port the service listens on, from its adapter: the one service with a port."""
    served = next(s for s in found.services if s.ports)
    return int(served.ports[0].container)


def managed_address(rt: Runtime, workload_id: str) -> str:
    """Where the application answers: on the host it really runs on."""
    doc = rt.store.get("workload", workload_id) or {}
    host = rt.store.get("host", doc.get("host_id") or "") or {}
    found = rt.adapters().get(doc.get("adapter") or "")
    if not host.get("address") or found is None:
        return ""
    own = str(doc.get("address") or "").split("/")[0]
    return f"http://{own or host['address']}:{port(found)}"


def _workload_key(rt: Runtime, workload_id: str) -> str:
    """The key the application was given when it was installed."""
    doc = rt.store.get("workload", workload_id) or {}
    found = rt.adapters().get(doc.get("adapter") or "")
    setting = next((s for s in found.settings if s.name == KEY_SETTING), None) if found else None
    secret_id = (doc.get("secrets") or {}).get((setting.env if setting else "") or KEY_SETTING)
    if not secret_id:
        raise RuntimeError(tr("The application has no key that OpsTend could use."))
    return str(rt.vault.reveal(secret_id))


# -- what the pages show ---------------------------------------------------------------


def overview(rt: Runtime) -> dict[str, Any]:
    """The slot as the app shows it. Never the key, never the certificate."""
    from opstend.security import fleet

    settings = load(rt)
    app = None
    if settings.workload:
        doc = rt.store.get("workload", settings.workload)
        if doc is not None and doc.get("state") != "removed":
            host = rt.store.get("host", doc.get("host_id") or "") or {}
            app = {
                "id": doc["id"],
                "name": doc.get("name", doc["id"]),
                "state": doc.get("state"),
                "host_name": host.get("name"),
            }
    loading = json.loads(rt.store.meta(LOADING) or "null")
    return {
        "provider": settings.provider,
        "address": settings.address,
        "workload": settings.workload,
        "fallback": settings.fallback,
        "has_key": rt.store.get("secret", KEY) is not None,
        "has_ca": bool(settings.ca_pem),
        "application": app,
        "not_installable": str(not_installable(rt)),
        # Every adapter that offers the slot; one with problems is shown, not offered.
        "adapters": [
            {
                "id": a.id,
                "name": a.name,
                "version": a.version,
                "default": a.id == ADAPTER,
                "problems": [str(x) for x in contract_problems(a, rt.demo)],
            }
            for a in candidates(rt)
        ],
        "loading": i18n.localize(loading) if loading else None,
        "scan": fleet.shown(rt.store),
        # Stated plainly, wherever the data comes from (checked 3 December 2026).
        "no_source": ["Fedora", "Arch Linux"],
    }


def describe(rt: Runtime) -> tuple[str, str]:
    """(provider, one sentence) for the list of system services."""
    settings = load(rt)
    if settings.provider == "managed":
        return "managed", tr("The service OpsTend runs at {address}.", address=settings.address)
    if settings.provider == "external":
        return "external", tr("Your service at {address}.", address=settings.address)
    return "builtin", tr("OpsTend asks osv.dev, the CISA KEV catalog and EPSS itself.")


# -- trying a service ------------------------------------------------------------------


async def test(
    rt: Runtime, address: str = "", key: str = "", ca_pem: str | None = None
) -> dict[str, Any]:
    """Ask a service for its status and a real answer. With no address: the service in
    use, with what is stored. Returns `{ok, problem, …}`; never raises for a service
    that fails.
    """
    settings = load(rt)
    if address:
        try:
            address = str(checked_address(rt, address))
        except ValueError as exc:
            return {"ok": False, "problem": str(exc), "address": address}
        # The stored key goes only to the address it was stored for.
        key = key or (_key(rt) if address == settings.address else "")
        if not key:
            return {
                "ok": False,
                "problem": str(tr("Enter the key of the service.")),
                "address": address,
            }
        tried = advisories.Client(
            address,
            key,
            settings.ca_pem if ca_pem is None else ca_pem,
            transport=transport,
            timeout=30.0,
        )
    else:
        found = client(rt, settings)
        if found is None:
            return {"ok": False, "problem": str(tr("No service is connected.")), "address": ""}
        if rt.demo and settings.provider == "managed":
            # The demo runs no containers: what a service that works answers.
            updated = (datetime.now(UTC) - timedelta(hours=4)).isoformat()
            return {
                "ok": True, "problem": "", "address": settings.address, "ready": True,
                "version": "0.1.0", "updated": updated, "progress": None, "phase": "",
                "sample": {"package": f"{advisories.SAMPLE['name']} {advisories.SAMPLE['version']}",
                           "ecosystem": advisories.SAMPLE["ecosystem"], "findings": 12,
                           "source": "mirror"},
                "age": age(updated),
            }  # fmt: skip
        tried, address = found, settings.address
        tried.timeout = 30.0
    try:
        result = await tried.check()
    except advisories.Unavailable as exc:
        return {
            "ok": False,
            "address": address,
            "problem": str(
                tr("The service at {address} cannot be used: {reason}.", address=address,
                   reason=exc.reason)
            ),
            "advice": str(advice(exc)),
        }  # fmt: skip
    return {"ok": True, "problem": "", "address": address, **result, "age": age(result["updated"])}


def advice(exc: advisories.Unavailable) -> str:
    """What to do about a failure, in one sentence."""
    if exc.status in (401, 403):
        return tr("Create a new key at the service and enter it here.")
    if exc.status == 429:
        return tr("Raise the limit for this key at the service, or try again later.")
    if exc.status is None:
        return tr(
            "Check that the service runs, that the address and port are right and that the "
            "certificate authority fits its certificate."
        )
    return tr("Look at the state and the logs of the service.")


def age(updated: str | None) -> float | None:
    """How many hours old data refreshed at `updated` is."""
    at = advisories.moment(updated)
    if at is None:
        return None
    return round(max(0.0, (datetime.now(UTC) - at).total_seconds()) / 3600, 1)


# -- the jobs --------------------------------------------------------------------------


async def _progress(rt: Runtime, job_id: str | None, text: str, share: float | None) -> None:
    """Say how far the first load is: on the job and for the slot's page."""
    doc = {
        "text": str(text),
        "progress": share,
        "at": time.time(),
        "i18n": i18n.capture({"text": text}),
    }
    if json.loads(rt.store.meta(LOADING) or "null") != doc:
        await rt.write({"op": "meta", "key": LOADING, "value": json.dumps(doc)})
    if job_id:
        await rt.engine.progress(job_id, text)


async def wait_until_loaded(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Wait for a freshly installed service to finish its first load. The built-in
    lookup keeps serving the scan meanwhile: the slot is switched only afterwards.
    """
    started = time.monotonic()
    job_id = p.get("job")
    if rt.demo:
        for share in (20.0, 60.0, 100.0):
            await _progress(
                rt, job_id, tr("Loading vulnerability data: {progress} %", progress=share), share
            )
            await asyncio.sleep(rt.demo_delay)
        await rt.write({"op": "meta", "key": LOADING, "value": "null"})
        return {"seconds": 0}
    address = managed_address(rt, p["workload"]) or p["address"]
    service = advisories.Client(
        address, _workload_key(rt, p["workload"]), transport=transport, timeout=30.0
    )
    answered = False
    try:
        while True:
            waited = time.monotonic() - started
            try:
                if await service.ready():
                    break
                answered = True
                status = await service.status()
                text = (
                    tr("Loading vulnerability data: {progress} %", progress=status.progress)
                    if status.progress is not None
                    else tr("Loading vulnerability data ({minutes} minutes so far)",
                            minutes=int(waited // 60))
                )  # fmt: skip
                await _progress(rt, job_id, text, status.progress)
            except advisories.Unavailable as exc:
                # A key that is refused never gets better; a service that is still
                # starting does.
                if exc.status in (401, 403) or (not answered and waited > ANSWER_PATIENCE):
                    raise RuntimeError(
                        tr("The service at {address} cannot be used: {reason}.",
                           address=address, reason=exc.reason)
                    ) from None  # fmt: skip
                await _progress(
                    rt, job_id, tr("Waiting for the service to answer ({reason})", reason=exc.reason),
                    None,
                )  # fmt: skip
            if waited > LOAD_PATIENCE:
                raise RuntimeError(
                    tr(
                        "The service did not finish loading its data within {hours} hours. It "
                        "stays installed; look at its logs, then connect it under System "
                        "services.",
                        hours=int(LOAD_PATIENCE // 3600),
                    )
                )
            await asyncio.sleep(POLL)
    finally:
        await rt.write({"op": "meta", "key": LOADING, "value": "null"})
    return {"seconds": int(time.monotonic() - started)}


async def use(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Switch the slot. A service is asked a real question first; only when it answers
    does the scan use it. Returns what was set before, for the way back.
    """
    wanted = Settings.model_validate(p["settings"])
    before = load(rt)
    if wanted.provider == "managed":
        # The host the application really runs on, should it differ from the preview.
        wanted.address = managed_address(rt, wanted.workload) or wanted.address
    if wanted.provider == "managed" and not rt.demo:
        key = _workload_key(rt, wanted.workload)
        service = advisories.Client(wanted.address, key, wanted.ca_pem, transport=transport)
        try:
            checked = await service.check()
        except advisories.Unavailable as exc:
            raise RuntimeError(
                tr("The service at {address} cannot be used: {reason}.",
                   address=wanted.address, reason=exc.reason)
            ) from None  # fmt: skip
        await put_key(rt, key)
    else:
        checked = {}
        if wanted.provider == "managed":
            await put_key(rt, "demo-" + wanted.workload)
    await save(rt, wanted)
    return {"before": before.model_dump(mode="json"), "checked": checked}


async def put_key(rt: Runtime, key: str) -> None:
    doc = rt.vault.inside(KEY, key, label="Vulnerability data: OpsTend's key", owner=SLOT)
    await rt.write({"op": "put", "kind": "secret", "id": KEY, "data": doc})


async def forget_key(rt: Runtime) -> None:
    if rt.store.get("secret", KEY) is not None:
        await rt.write({"op": "delete", "kind": "secret", "id": KEY})


async def action(rt: Runtime, name: str, p: dict[str, Any]) -> Any:
    """The jobs of the slot and their checks (called by the action backends)."""
    if name == "vulnerability_data.load":
        return await wait_until_loaded(rt, p)
    if name == "vulnerability_data.use":
        return await use(rt, p)
    if name == "verify:vulnerability_data.load":
        if rt.demo:
            return True
        key = _workload_key(rt, p["workload"])
        address = managed_address(rt, p["workload"]) or p["address"]
        return await advisories.Client(address, key, transport=transport).ready()
    if name == "verify:vulnerability_data.use":
        wanted, now = Settings.model_validate(p["settings"]), load(rt)
        return (now.provider, now.workload) == (wanted.provider, wanted.workload)
    if name == "undo:vulnerability_data.use":
        await save(rt, Settings.model_validate(p["before"]))
        return {}
    raise RuntimeError(f"unknown action {name}")


async def tidy(rt: Runtime) -> None:
    """On the leader: a key nobody uses any more is deleted (after going back to the
    built-in lookup), unless a job of the slot is still under way.
    """
    if load(rt).provider != "builtin" or rt.store.get("secret", KEY) is None:
        return
    busy = any(
        step.action.startswith("vulnerability_data.")
        for job in rt.engine.list(open_only=True)
        for step in job.steps
    )
    if not busy:
        await forget_key(rt)
