"""The vulnerability data slot: where the security scan gets its knowledge from.

- **builtin** (default): OpsTend asks osv.dev, the CISA KEV catalog and the EPSS API
  itself. Needs internet on the leading node; what leaves the network are the names and
  versions of installed packages.
- **managed**: OpsTend runs the vulnerability data service
  (https://github.com/grethel-labs/advisories) as an application from its curated
  adapter. The service keeps a local copy of the data; the scan asks only it. An
  adapter with the action `connection` serves HTTPS only, with a certificate authority
  of its own: OpsTend puts the address it reaches the service at into the setting
  `names` (the certificate's names), reads the authority with that action (through the
  container runtime, not over the network) and trusts only it. Once an authority is
  known for the application, OpsTend never talks to it over plain HTTP again.
- **external**: a service of that kind which runs somewhere else: its address, a key,
  and optionally the certificate authority to trust.

The key is a secret of a service: like every secret that is not OpsTend's own access
data, it lives in OpenBao (see `opstend.secrets`). The address and the authority are settings and replicate with the
cluster's data.

When the service does not answer, the scan says so (a finding and an incident, with
what to do) and, unless turned off, falls back to the built-in lookup. See
`opstend.security.fleet` for the scan itself.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import ssl
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field

from opstend import i18n
from opstend.i18n import tr, trn
from opstend.security import advisories

if TYPE_CHECKING:
    from opstend.runtime import Runtime
    from opstend.workloads.catalog import Adapter

log = logging.getLogger("opstend.security")

SLOT = "vulnerability-data"
CONFIG = "vulnerability-data.provider"  # store meta
LOADING = "vulnerability-data.loading"  # store meta: how far a first load is
KEY = "vulnerability-data-key"  # the key OpsTend sends; in OpenBao
ADAPTER = "advisories"  # the default; any adapter that meets the contract below may run
SLOT = "vulnerability-data"
KEY_SETTING = "api_key"  # the adapter's setting that takes the first key
NAMES_SETTING = "names"  # the adapter's setting for the names in its TLS certificate
CONNECTION_ACTION = "connection"  # the adapter's action that prints address and authority
CONNECTION = "vulnerability-data.connection"  # store meta: what that action said, per app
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
    """The key, or "" when there is none or OpenBao cannot give it now: the service then
    refuses, and the scan says so.
    """
    from opstend.secrets import MissingKey

    try:
        return str(rt.vault.reveal(KEY))
    except (KeyError, MissingKey):
        return ""


def client(rt: Runtime, settings: Settings | None = None) -> advisories.Client | None:
    """The service, as OpsTend asks it; None while the slot is built in."""
    settings = settings or load(rt)
    if settings.provider == "builtin" or not settings.address:
        return None
    if settings.provider == "managed" and settings.workload:
        # Where the application runs now, with the authority read from it.
        try:
            address, ca_pem = managed_connection(rt, settings.workload)
        except RuntimeError:
            address, ca_pem = "", ""
        if address:
            return advisories.Client(address, _key(rt), ca_pem, transport=transport)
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


def connection_action(found: Adapter | None) -> Any:
    """The adapter's action `connection`, or None: then it serves plain HTTP."""
    if found is None:
        return None
    return next((a for a in found.actions if a.id == CONNECTION_ACTION), None)


def _host(address: str) -> str:
    return f"[{address}]" if ":" in address else address


def reach(rt: Runtime, workload_id: str) -> tuple[str, int]:
    """(address, port) at which OpsTend reaches the application: its own fixed address
    or that of its host, and the port it publishes, as installed (not as its adapter
    says now: an application installed from an older adapter keeps its port).
    """
    doc = rt.store.get("workload", workload_id) or {}
    host = rt.store.get("host", doc.get("host_id") or "") or {}
    own = str(doc.get("address") or "").split("/")[0]
    address = own or str(host.get("address") or "")
    for service in doc.get("services") or []:
        for published in service.get("ports") or []:
            if published.get("container"):
                return address, int(published["container"])
    found = rt.adapters().get(doc.get("adapter") or "")
    return address, (port(found) if found is not None and found.services else 0)


def known_connection(rt: Runtime, workload_id: str) -> dict[str, Any] | None:
    """What the action `connection` of the application said last, or None."""
    every = json.loads(rt.store.meta(CONNECTION) or "{}")
    found = every.get(workload_id)
    return found if isinstance(found, dict) and found.get("ca_pem") else None


def managed_connection(rt: Runtime, workload_id: str) -> tuple[str, str]:
    """(address, authority) of the application OpsTend runs: HTTPS with the authority
    its action `connection` gave, plain HTTP for one from an adapter without that
    action. ("", "") while it is not placed yet.
    """
    address, served = reach(rt, workload_id)
    if not address or not served:
        return "", ""
    known = known_connection(rt, workload_id)
    if known is not None:
        return f"https://{_host(address)}:{served}", str(known["ca_pem"])
    settings = load(rt)
    if settings.workload == workload_id and (
        settings.ca_pem or settings.address.startswith("https://")
    ):
        # Never back to plain HTTP once the application was reached with TLS.
        raise RuntimeError(
            tr(
                "OpsTend knows no certificate authority of {workload} any more and does not "
                "fall back to plain HTTP. Read its connection again under System services, "
                "Vulnerability data.",
                workload=workload_id,
            )
        )
    return f"http://{_host(address)}:{served}", ""


def managed_address(rt: Runtime, workload_id: str) -> str:
    """Where the application answers: on the host it really runs on."""
    try:
        return managed_connection(rt, workload_id)[0]
    except RuntimeError:
        return ""


def parse_connection(output: str) -> dict[str, Any]:
    """The JSON object the action `connection` prints (`advisories connection`): `url`
    and `ca_pem`, perhaps over several lines and among other lines of the command."""
    lines = output.splitlines()
    texts = [output.strip(), *(line.strip() for line in lines)]
    starts = [n for n, line in enumerate(lines) if line.startswith("{")]
    ends = [n for n, line in enumerate(lines) if line.rstrip().endswith("}")]
    texts += ["\n".join(lines[a : b + 1]) for a in starts for b in ends if b >= a]
    for text in texts:
        if not text.startswith("{"):
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get("url"), str):
            return data
    raise RuntimeError(
        tr(
            "The action connection did not print the connection data: a JSON object with url "
            "and ca_pem."
        )
    )


def checked_connection(data: dict[str, Any], served: int) -> dict[str, Any]:
    """`url` and `ca_pem` as OpsTend takes them: HTTPS on the port the application
    publishes, and an authority that is one or more PEM certificates."""
    parts = urlsplit(str(data.get("url") or ""))
    try:
        port_said = parts.port
    except ValueError:
        port_said = None
    if parts.scheme != "https" or port_said != served:
        raise RuntimeError(
            tr(
                "The service names {url} as its address; OpsTend expects HTTPS on port {port}.",
                url=str(data.get("url") or "")[:200],
                port=served,
            )
        )
    ca_pem = data.get("ca_pem")
    if not isinstance(ca_pem, str) or "-----BEGIN CERTIFICATE-----" not in ca_pem:
        raise RuntimeError(tr("The service did not give its certificate authority."))
    if len(ca_pem) > 20000:
        raise RuntimeError(tr("The certificate authority of the service is too long."))
    try:
        ssl.create_default_context(cadata=ca_pem)
    except (ssl.SSLError, ValueError) as exc:
        raise RuntimeError(
            tr("The certificate authority of the service cannot be read: {error}", error=str(exc))
        ) from None
    names = [str(n) for n in data.get("names") or [] if isinstance(n, str)][:20]
    return {"url": str(data["url"]), "ca_pem": ca_pem, "names": names}


def fingerprint(ca_pem: str) -> str:
    """A short, stable name of an authority for job results and the audit log."""
    return hashlib.sha256(ca_pem.strip().encode()).hexdigest()[:16]


def _demo_authority() -> str:
    return (
        "-----BEGIN CERTIFICATE-----\n"
        "ZGVtbyBhdXRob3JpdHkgb2YgdGhlIHZ1bG5lcmFiaWxpdHkgZGF0YSBzZXJ2aWNl\n"
        "-----END CERTIFICATE-----\n"
    )


async def read_connection(rt: Runtime, workload_id: str) -> dict[str, Any]:
    """Run the application's action `connection` and check what it says. The authority
    comes through the container runtime of the host, not over the network."""
    doc = rt.store.get("workload", workload_id) or {}
    found = rt.adapters().get(doc.get("adapter") or "")
    action = connection_action(found)
    if action is None:
        raise RuntimeError(tr("The application does not say how to connect to it with TLS."))
    address, served = reach(rt, workload_id)
    if rt.demo:
        names = str((doc.get("settings") or {}).get(NAMES_SETTING) or address)
        return {"url": f"https://{_host(names.split(',')[0])}:{served}",
                "ca_pem": _demo_authority(), "names": names.split(",")}  # fmt: skip
    live: Any = rt.backend  # only the live backend runs commands in containers
    output = await live.backup_ops().run_command(doc["id"], action.command, action.service)
    data = checked_connection(parse_connection(output), served)
    if data["names"] and address not in data["names"]:
        raise RuntimeError(_not_named(workload_id, address))
    return data


async def remember_connection(rt: Runtime, workload_id: str, data: dict[str, Any]) -> bool:
    """Store what the action said; True when the authority is another one than before."""
    every = json.loads(rt.store.meta(CONNECTION) or "{}")
    before = every.get(workload_id) or {}
    every[workload_id] = {"url": data["url"], "ca_pem": data["ca_pem"], "at": time.time()}
    if data.get("names"):  # what its certificate names: a move can leave them behind
        every[workload_id]["names"] = data["names"]
    await rt.write({"op": "meta", "key": CONNECTION, "value": json.dumps(every)})
    return bool(before) and before.get("ca_pem") != data["ca_pem"]


def unnamed_address(rt: Runtime, workload_id: str) -> Any:
    """Why a client cannot connect although the service runs: its certificate does not
    name the address it is reached at now. Empty when it does, or nothing is known."""
    names = (known_connection(rt, workload_id) or {}).get("names")
    address = reach(rt, workload_id)[0]
    if not names or address in names:
        return ""
    return _not_named(workload_id, address)


def _not_named(workload_id: str, address: str) -> Any:
    return tr(
        "The certificate of {workload} does not name {address}, where OpsTend reaches "
        "it. Read its connection again under System services, Vulnerability data: "
        "that puts the address into its setting names first.",
        workload=workload_id,
        address=address,
    )


async def forget_connection(rt: Runtime, workload_id: str) -> None:
    every = json.loads(rt.store.meta(CONNECTION) or "{}")
    if every.pop(workload_id, None) is not None:
        await rt.write({"op": "meta", "key": CONNECTION, "value": json.dumps(every)})


def names_value(rt: Runtime, workload_id: str, host_doc: dict[str, Any] | None = None) -> str:
    """What goes into the setting `names`: the address OpsTend reaches the application
    at (its own fixed address, else its host's)."""
    if host_doc is not None:
        return str(host_doc.get("address") or "")
    return reach(rt, workload_id)[0]


def install_settings(found: Adapter, host_doc: dict[str, Any]) -> dict[str, Any]:
    """The settings OpsTend gives a new application of the slot on this host."""
    names = next((s for s in found.settings if s.name == NAMES_SETTING), None)
    if connection_action(found) is None or names is None or not host_doc.get("address"):
        return {}
    return {NAMES_SETTING: str(host_doc["address"])}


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
        # Managed: whether the service is reached over HTTPS, and whether OpsTend can
        # switch it there or has to read its connection again.
        "tls": settings.provider == "managed" and settings.address.startswith("https://"),
        "reconnect": reconnect_steps(rt) if settings.provider == "managed" else [],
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
    address, ca_pem = managed_connection(rt, p["workload"])
    address = address or p["address"]
    service = advisories.Client(
        address, _workload_key(rt, p["workload"]), ca_pem, transport=transport, timeout=30.0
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
                    else trn('Loading vulnerability data ({minutes} minute so far)', "Loading vulnerability data ({minutes} minutes so far)",
                            minutes=int(waited // 60), by='minutes')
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
                    trn(
                        "The service did not finish loading its data within {hours} hour. It "
                        "stays installed; look at its logs, then connect it under System "
                        "services.",
                        "The service did not finish loading its data within {hours} hours. It "
                        "stays installed; look at its logs, then connect it under System "
                        "services.",
                        hours=int(LOAD_PATIENCE // 3600),
                        by="hours",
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
        # The host the application really runs on, should it differ from the preview,
        # and the authority its action `connection` gave.
        address, ca_pem = managed_connection(rt, wanted.workload)
        wanted.address, wanted.ca_pem = address or wanted.address, ca_pem
        if before.workload == wanted.workload and before.ca_pem and not ca_pem:
            raise RuntimeError(
                tr("OpsTend does not go back from HTTPS to plain HTTP for {workload}.",
                   workload=wanted.workload)
            )  # fmt: skip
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


async def connect(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Read address and authority from the application's action `connection` and keep
    them for the steps that follow; the scan takes them over with `use`."""
    data = await read_connection(rt, p["workload"])
    before = json.loads(rt.store.meta(CONNECTION) or "{}").get(p["workload"])
    changed = await remember_connection(rt, p["workload"], data)
    return {"authority": fingerprint(data["ca_pem"]), "changed": changed,
            "workload": p["workload"], "previous": before}  # fmt: skip


async def back_from_connect(rt: Runtime, result: dict[str, Any]) -> None:
    """The way back of `connect`: what was known before."""
    every = json.loads(rt.store.meta(CONNECTION) or "{}")
    if result.get("previous"):
        every[result["workload"]] = result["previous"]
    else:
        every.pop(result["workload"], None)
    await rt.write({"op": "meta", "key": CONNECTION, "value": json.dumps(every)})


def redefined(rt: Runtime, workload_id: str) -> Any:
    """The application as its adapter describes it now, with its settings, its secrets,
    its host and its data: what `vulnerability_data.https` switches it to. This is the
    adapter update every application gets (`workloads.redefine`), with the setting
    `names` set to the address OpsTend reaches it at."""
    from opstend.workloads import redefine
    from opstend.workloads.models import Workload

    current = Workload.model_validate(rt.store.get("workload", workload_id) or {})
    found = rt.adapters().get(current.adapter or "")
    if found is None or connection_action(found) is None:
        raise RuntimeError(tr("The application does not say how to connect to it with TLS."))
    key = next((s for s in found.settings if s.name == KEY_SETTING), None)
    if key is not None and not redefine.held_secret(current, key, None):
        raise RuntimeError(tr("The application has no key that OpsTend could use."))
    target, _notes = redefine.rebuilt(
        current, found, redefine.stored(current), values=_names(rt, workload_id, found)
    )
    return target


def _names(rt: Runtime, workload_id: str, found: Adapter) -> dict[str, Any]:
    """The setting `names` of a new definition: the address OpsTend reaches it at."""
    if not any(s.name == NAMES_SETTING for s in found.settings):
        return {}
    address = names_value(rt, workload_id)
    if not address:
        raise RuntimeError(tr("OpsTend does not know the address of {workload}.",
                              workload=workload_id))  # fmt: skip
    return {NAMES_SETTING: address}


def reconnect_steps(rt: Runtime) -> list[str]:
    """The steps that bring the managed service to HTTPS with a known authority again:
    empty when nothing is to do or nothing can be done."""
    settings = load(rt)
    if settings.provider != "managed" or not settings.workload:
        return []
    doc = rt.store.get("workload", settings.workload) or {}
    found = rt.adapters().get(doc.get("adapter") or "")
    if doc.get("state") != "running" or connection_action(found) is None or found is None:
        return []
    steps = ["vulnerability_data.connect", "vulnerability_data.use"]
    current = (doc.get("settings") or {}).get(NAMES_SETTING)
    names = [n.strip() for n in str(current or "").split(",")]
    has_names = any(s.name == NAMES_SETTING for s in found.settings)
    if doc.get("adapter_version") != found.version or (
        has_names and reach(rt, settings.workload)[0] not in names
    ):
        steps.insert(0, "vulnerability_data.https")
    return steps


def reconnect_job(rt: Runtime) -> list[Any]:
    """The steps of `reconnect_steps` with their parameters, as one job carries them."""
    from opstend.core.jobs import Step

    settings = load(rt)
    wid = settings.workload
    wanted = settings.model_copy(update={"provider": "managed", "workload": wid})
    return [
        Step(action=action, params={"workload": wid})
        if action != "vulnerability_data.use"
        else Step(action=action, params={"settings": wanted.model_dump(mode="json")})
        for action in reconnect_steps(rt)
    ]


def adapter_update_steps(rt: Runtime, workload_id: str) -> list[Any]:
    """How the service the scan uses is updated to a newer adapter while OpsTend reaches
    it without TLS: switched to HTTPS with its connection read and the scan moved, in
    one job (the card's button does the same). Empty for every other application, and
    for this one once its connection is known: then the plain adapter update applies,
    after which OpsTend reads the connection again by itself."""
    settings = load(rt)
    if settings.provider != "managed" or settings.workload != workload_id:
        return []
    if known_connection(rt, workload_id) is not None:
        return []
    if "vulnerability_data.https" not in reconnect_steps(rt):
        return []
    return reconnect_job(rt)


async def to_https(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Switch the application to its adapter as it is now (HTTPS only, the address in
    its certificate), on the careful path of a change of settings: tried on a copy of
    its data first, and back to before when it fails. Returns the application as it was,
    for the way back."""
    before = rt.store.get("workload", p["workload"]) or {}
    target = redefined(rt, p["workload"])
    if rt.demo:
        await rt.write({"op": "put", "kind": "workload", "id": target.id,
                        "data": target.model_dump(mode="json")})  # fmt: skip
    else:
        from opstend.workloads import redefine
        from opstend.workloads.models import Workload

        found = rt.adapters().get(before.get("adapter") or "")
        live: Any = rt.backend
        ops = live.backup_ops()
        current = ops.running(p["workload"])
        if found is not None and redefine.is_newer(current, found):
            # The adapter update of every application, with the address in its certificate.
            await ops.update_adapter(p["workload"], found, found.version, None,
                                     values=_names(rt, p["workload"], found))  # fmt: skip
        else:  # the same version: only the address in its certificate changes
            await ops.configure(current, Workload.model_validate(target))
    await forget_connection(rt, p["workload"])
    return {"before": before}


async def back_from_https(rt: Runtime, result: dict[str, Any]) -> None:
    """The way back of `to_https`: the application as it was."""
    from opstend.workloads.models import Workload

    before = Workload.model_validate(result["before"])
    if rt.demo:
        await rt.write({"op": "put", "kind": "workload", "id": before.id,
                        "data": before.model_dump(mode="json")})  # fmt: skip
        return
    live: Any = rt.backend
    ops = live.backup_ops()
    await ops.configure(ops.running(before.id), before)


async def follow(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """After the application was updated, changed, restored or moved: read its
    connection again, so that a new authority (its data was lost) or a new address is
    used. Nothing happens for an application the slot does not use, or one without TLS.
    """
    settings = load(rt)
    wid = str(p.get("workload") or "")
    if settings.provider != "managed" or settings.workload != wid:
        return {}
    if known_connection(rt, wid) is None:
        return {}
    data = await read_connection(rt, wid)
    changed = await remember_connection(rt, wid, data)
    address, ca_pem = managed_connection(rt, wid)
    if (address, ca_pem) != (settings.address, settings.ca_pem):
        await save(rt, settings.model_copy(update={"address": address, "ca_pem": ca_pem}))
    if changed:
        log.warning("the vulnerability data service %s has a new certificate authority", wid)
        rt.audit.record("opstend", "vulnerability_data.authority", TARGET,
                        detail={"workload": wid, "authority": fingerprint(ca_pem)})  # fmt: skip
    return {"authority": fingerprint(ca_pem), "changed": changed}


async def put_key(rt: Runtime, key: str) -> None:
    doc = await asyncio.to_thread(
        rt.vault.seal, KEY, key, label="Vulnerability data: OpsTend's key", owner=SLOT
    )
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
    if name == "vulnerability_data.connect":
        return await connect(rt, p)
    if name == "vulnerability_data.https":
        return await to_https(rt, p)
    if name == "vulnerability_data.follow":
        return await follow(rt, p)
    if name == "verify:vulnerability_data.connect":
        return known_connection(rt, p["workload"]) is not None
    if name == "verify:vulnerability_data.https":
        doc = rt.store.get("workload", p["workload"]) or {}
        found = rt.adapters().get(doc.get("adapter") or "")
        return found is not None and doc.get("adapter_version") == found.version
    if name == "undo:vulnerability_data.connect":
        await back_from_connect(rt, p)
        return {}
    if name == "undo:vulnerability_data.https":
        await back_from_https(rt, p)
        return {}
    if name == "verify:vulnerability_data.load":
        if rt.demo:
            return True
        key = _workload_key(rt, p["workload"])
        address, ca_pem = managed_connection(rt, p["workload"])
        return await advisories.Client(address or p["address"], key, ca_pem,
                                       transport=transport).ready()  # fmt: skip
    if name in ("verify:vulnerability_data.follow",):
        return True
    if name == "verify:vulnerability_data.use":
        wanted, now = Settings.model_validate(p["settings"]), load(rt)
        return (now.provider, now.workload) == (wanted.provider, wanted.workload)
    if name == "undo:vulnerability_data.use":
        await save(rt, Settings.model_validate(p["before"]))
        return {}
    raise RuntimeError(f"unknown action {name}")


async def tidy(rt: Runtime) -> None:
    """On the leader: a key nobody uses any more is deleted (after going back to the
    built-in lookup), unless a job of the slot is still under way. What the action
    `connection` of a removed application said is forgotten.
    """
    every = json.loads(rt.store.meta(CONNECTION) or "{}")
    gone = [
        wid
        for wid in every
        if (rt.store.get("workload", wid) or {}).get("state", "removed") == "removed"
    ]
    if gone:
        await rt.write({"op": "meta", "key": CONNECTION,
                        "value": json.dumps({k: v for k, v in every.items() if k not in gone})})  # fmt: skip
    if load(rt).provider != "builtin" or rt.store.get("secret", KEY) is None:
        return
    busy = any(
        step.action.startswith("vulnerability_data.")
        for job in rt.engine.list(open_only=True)
        for step in job.steps
    )
    if not busy:
        await forget_key(rt)
