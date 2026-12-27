"""The vulnerability data slot: where the security scan, the advisories of applications
and the decisions that rest on them get their knowledge from.

There is one source: the vulnerability data service
(https://github.com/grethel-labs/advisories), and OpsTend has no lookup of its own.

- **managed** (the default): OpsTend runs the service as a system service from its
  curated adapter. A new fleet installs it by itself (`wanted`: a job of the policy
  category `system`); a fleet that used OpsTend's former built-in lookup is offered
  the same job, with a preview, once. The service keeps a local copy of the data; the
  scan asks only it. An adapter with the action `connection` serves HTTPS only, with
  a certificate authority of its own: OpsTend puts the address it reaches the service
  at into the setting `names` (the certificate's names), reads the authority with that
  action (through the container runtime, not over the network) and trusts only it.
  Once an authority is known for the application, OpsTend never talks to it over plain
  HTTP again.
- **external**: your own service of that kind elsewhere: its address, a key, and
  optionally the certificate authority to trust.
- **none**: no service, until the job has run, or because a person chose so. Then
  nothing is known: the scan and every decision that rests on the data say since when
  and why (`gap`), and what was found before stays.

The key is a secret of a service: like every secret that is not OpsTend's own access
data, it lives in OpenBao (see `opstend.secrets`). The address and the authority are settings and replicate with the
cluster's data.

When the service does not answer, the scan says so (a finding and an incident, with
what to do) and keeps what it knew. See `opstend.security.fleet` for the scan itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import logging
import re
import secrets
import ssl
import time
import weakref
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, model_validator

from opstend import i18n, secretstore
from opstend.core.host_names import name_of
from opstend.i18n import said, tr, trn
from opstend.security import advisories
from opstend.selfmanage import attempts

if TYPE_CHECKING:
    from opstend.runtime import Runtime
    from opstend.workloads.catalog import Adapter

log = logging.getLogger("opstend.security")

SLOT = "vulnerability-data"
CONFIG = "vulnerability-data.provider"  # store meta
LOADING = "vulnerability-data.loading"  # store meta: how far a first load is
KEY = "vulnerability-data-key"  # the key OpsTend sends; in OpenBao
ADAPTER = "advisories"  # the default; any adapter that meets the contract below may run
KEY_SETTING = "api_key"  # the adapter's setting that takes the first key
NAMES_SETTING = "names"  # the adapter's setting for the names in its TLS certificate
ECOSYSTEMS_SETTING = "ecosystems"  # the adapter's setting for what the service mirrors
# The names of distributions in that setting; every other name is a language's.
SYSTEMS = frozenset({"Debian", "Ubuntu", "Alpine", "Rocky Linux", "AlmaLinux", "Red Hat",
                     "SUSE", "openSUSE", "Arch Linux"})  # fmt: skip
# Most container images are built on these; their data is small (about 0.1 GB together),
# so the images of applications are checked whatever the hosts run.
IMAGE_BASES = ("Debian", "Alpine")
# Where Podman keeps the data of applications (rootful), as the inventory measures it.
DATA_PATH = "/var/lib"
# A host that did not say which distribution it runs is asked again after this long.
ASK_AGAIN_S = 600.0
ASK_TIMEOUT_S = 20.0
_asked: weakref.WeakKeyDictionary[Any, float] = weakref.WeakKeyDictionary()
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
    provider: Literal["none", "managed", "external"] = "none"
    address: str = Field(default="", max_length=300)
    ca_pem: str = Field(default="", max_length=20000)
    workload: str = ""  # managed: the application that runs the service
    # Since when the slot has no service (provider none), as RFC 3339.
    since: str = ""
    # This fleet scanned with OpsTend's former built-in lookup: the findings shown come
    # from it until the switch to the service has run.
    legacy: bool = False
    # A person chose to have no service: OpsTend does not install one by itself.
    chosen: bool = False

    @model_validator(mode="before")
    @classmethod
    def _former(cls, data: Any) -> Any:
        """Settings stored by an OpsTend with the built-in lookup: that lookup is gone,
        so the slot has no service until the switch has run."""
        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if k != "fallback"}
            if data.get("provider") == "builtin":
                data = {**data, "provider": "none", "legacy": True}
        return data


def load(rt: Runtime) -> Settings:
    raw = rt.store.meta(CONFIG)
    return Settings.model_validate_json(raw) if raw else Settings()


def without_service(legacy: bool = False, chosen: bool = False) -> Settings:
    """The slot without a service, from now on."""
    return Settings(since=datetime.now(UTC).isoformat(), legacy=legacy, chosen=chosen)


async def settle(rt: Runtime) -> Settings:
    """On the leader: what the slot is, written down once. A fleet without settings is
    new, unless it scanned before: then it used the former built-in lookup. Settings an
    older OpsTend stored are written in today's form, with the moment of the change."""
    from opstend.security import fleet

    raw = rt.store.meta(CONFIG)
    if raw:
        stored = json.loads(raw)
        settings = Settings.model_validate(stored)
        if settings.provider == "none" and not settings.since:
            settings.since = datetime.now(UTC).isoformat()
        if settings.model_dump(mode="json") != stored:
            await save(rt, settings)
        return settings
    settings = without_service(legacy=bool(fleet.state(rt.store).get("finished")))
    await save(rt, settings)
    return settings


def slot_now(rt: Runtime) -> dict[str, Any]:
    """What a switch of the slot is planned from: with it, `use` sees that a person chose
    something else meanwhile. The address counts only for a service of a person's own;
    the one OpsTend runs moves by itself."""
    now = load(rt)
    return {
        "provider": now.provider,
        "workload": now.workload,
        "address": now.address if now.provider == "external" else "",
        "chosen": now.chosen,
        "since": now.since,
    }


def use_params(rt: Runtime, settings: Settings) -> dict[str, Any]:
    return {"settings": settings.model_dump(mode="json"), "was": slot_now(rt)}


def _kept(rt: Runtime, wanted: Settings, was: dict[str, Any] | None) -> str:
    """Why the switch to `wanted` is not made: a person chose something else since it was
    planned. "" when it goes ahead. Without `was` (a job from before this version) any
    choice of a person stays."""
    now = load(rt)
    if wanted.provider != "managed" or (now.provider, now.workload) == ("managed", wanted.workload):
        return ""
    if was is not None and was == slot_now(rt):
        return ""
    if was is None and now.provider != "external" and not now.chosen:
        return ""
    name = str((rt.store.get("workload", wanted.workload) or {}).get("name") or wanted.workload)
    said = (
        tr("Your choice stays: the security scan keeps using your own service.")
        if now.provider == "external"
        else tr("Your choice stays: there is no vulnerability data service.")
    )
    return tr(
        "{choice} {name} is installed and runs, and nothing uses it. Remove it under "
        "Applications if you do not want it.",
        choice=said,
        name=name,
    )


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
    """The service, as OpsTend asks it; None while the slot has none."""
    settings = settings or load(rt)
    if settings.provider == "none" or not settings.address:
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
    return "" if rt.demo else secretstore.not_ready(rt)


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
    from opstend.workloads.models import Workload

    doc = rt.store.get("workload", workload_id) or {}
    at = Workload.model_validate(doc).reached_on() if doc else ""
    host = rt.store.get("host", at or "") or {}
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
            tr("The certificate authority of the service cannot be read: {error}", error=said(exc))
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


def install_settings(
    found: Adapter, host_doc: dict[str, Any], ecosystems: str = ""
) -> dict[str, Any]:
    """The settings OpsTend gives a new application of the slot on this host: the names
    in its certificate, and what it mirrors when the job named it."""
    out: dict[str, Any] = {}
    if ecosystems and any(s.name == ECOSYSTEMS_SETTING for s in found.settings):
        out[ECOSYSTEMS_SETTING] = ecosystems
    names = next((s for s in found.settings if s.name == NAMES_SETTING), None)
    if connection_action(found) is None or names is None or not host_doc.get("address"):
        return out
    return {**out, NAMES_SETTING: str(host_doc["address"])}


def offered(found: Adapter) -> list[str]:
    """The ecosystems this version of the adapter mirrors by default: the names its
    service knows."""
    setting = next((s for s in found.settings if s.name == ECOSYSTEMS_SETTING), None)
    if setting is None or not isinstance(setting.default, str):
        return []
    return [e.strip() for e in setting.default.split(",") if e.strip()]


def _systems(rt: Runtime) -> tuple[set[str], bool]:
    """The distributions the hosts of the fleet run, as names of the service, and whether
    every host has said which one it runs."""
    from opstend.adapters.linux import ECOSYSTEM
    from opstend.security import scanner

    systems: set[str] = set()
    known = True
    for machine in rt.machines.values():
        facts = getattr(machine, "facts", None)
        os_release = getattr(facts, "os", None) or {}
        if not os_release:
            known = False
            continue
        name = scanner.osv_ecosystem(ECOSYSTEM.get(getattr(facts, "manager", ""), ""), os_release)
        if name:
            systems.add(name.split(":")[0])
    return systems, known


async def learn(rt: Runtime) -> None:
    """Ask the hosts OpsTend has not asked yet which distribution they run. A node that
    just became leader knows only its own machine; without this, what the service
    mirrors would rest on a guess. A host that does not answer is asked again after
    ASK_AGAIN_S, not in every cycle of self-management."""
    if load(rt).provider == "external":
        return
    now = time.monotonic()
    waiting = [
        m
        for m in rt.machines.values()
        if not (getattr(getattr(m, "facts", None), "os", None) or {})
        and hasattr(m, "detect")
        and now - _asked.get(m, -ASK_AGAIN_S) >= ASK_AGAIN_S
    ]

    async def ask(machine: Any) -> None:
        _asked[machine] = now
        try:
            await asyncio.wait_for(machine.detect(), ASK_TIMEOUT_S)
        except Exception as exc:  # one host must not stop the others
            log.info("vulnerability data: %s did not say what it runs: %s",
                     getattr(machine, "host_id", "?"), exc)  # fmt: skip

    await asyncio.gather(*(ask(m) for m in waiting))


def needed(rt: Runtime, found: Adapter) -> list[str]:
    """What the service should mirror for this fleet, in the adapter's order: the
    distributions its hosts run, Debian and Alpine for the images of applications, and
    the languages. Everything the adapter offers while a host's distribution is not
    known (it did not answer `learn`). Empty when the adapter has no such setting.

    The default of advisories 1.0 (sixteen ecosystems; 1.1 adds Arch Linux, about 1 MB)
    downloads about 1.5 GB at the first load and
    needs up to 3 GB of disk; Ubuntu alone is two thirds of it."""
    names = offered(found)
    systems, known = _systems(rt)
    if not known:
        return names
    systems |= set(IMAGE_BASES)
    return [e for e in names if e in systems or e not in SYSTEMS]


def first_load_mb(ecosystems: list[str]) -> int:
    """About how much the first load downloads at most (measured with advisories 1.0:
    1,447 MB for the sixteen default ecosystems, 919 MB of it Ubuntu)."""
    return 1500 if "Ubuntu" in ecosystems else 600


def parse_df_free(text: str) -> int | None:
    """The free GB of the file system DATA_PATH is on, from plain `df`: the agent of a
    node takes no path."""
    from opstend.adapters.linux import df_row

    row = df_row(text, DATA_PATH)
    return row[2] // 1024**2 if row is not None else None


# Where data disks are mounted; the system's own folders never count.
DATA_MOUNTS = ("/srv", "/mnt", "/media", "/data", "/opt", "/home")


def data_volume(text: str, need: int) -> tuple[str, int] | None:
    """A mounted local data disk (under one of DATA_MOUNTS, so never the file system
    DATA_PATH is on) with at least `need` GB free, from plain `df`: the roomiest, as
    (mount point, free GB). Network shares and memory file systems do not count."""
    best: tuple[str, int] | None = None
    words: list[str] = []
    for line in text.splitlines()[1:]:
        words += line.split()
        if len(words) < 6:
            continue
        device, free, mount = words[0], words[3], " ".join(words[5:])
        words = []
        if not (device.startswith("/dev/") and free.isdigit() and mount.startswith("/")):
            continue
        if not any(mount == m or mount.startswith(m + "/") for m in DATA_MOUNTS):
            continue
        gb = int(free) // 1024**2
        if gb >= need and (best is None or gb > best[1]):
            best = (mount, gb)
    return best


async def disk_problem(rt: Runtime, host: str, need: int) -> str:
    """Why `host` has no room for the first load of the service, asked right now: the
    inventory can be hours old. "" when it has."""
    from opstend.adapters.runner import CommandError

    if rt.demo or need <= 0:
        return ""
    name = name_of(rt.store, host)
    machine = rt.machines.get(host)
    error = ""
    free = None
    listing = ""
    if machine is None:
        error = tr("OpsTend's agent does not answer there")
    else:
        try:
            done = await machine.runner.run(["df"], check=False, timeout=15)
            listing = done.stdout if done.code == 0 else ""
            free = parse_df_free(listing) if listing else None
            error = done.stderr.strip()[:200] or f"df: {done.code}"
        except (CommandError, OSError) as exc:
            error = str(exc)[:200]
    if free is None:
        return tr(
            "OpsTend could not find out how much disk {host} has free ({error}). The "
            "vulnerability data service needs {need} GB there at its peak, during its first "
            "load, so it is not installed.",
            host=name, error=error, need=need,
        )  # fmt: skip
    if free < need:
        if (room := data_volume(listing, need)) is not None:
            return tr(
                "{host} has {free} GB of free disk under {path}; the vulnerability data "
                "service needs {need} GB there at its peak, during its first load. {volume} "
                "has {room} GB free on that host, but Podman keeps the data of applications "
                "under {path}: move /var/lib/containers onto {volume}, free some space under "
                "{path}, or let OpsTend choose another host. Then retry setup.",
                host=name, free=free, path=DATA_PATH, need=need, volume=room[0], room=room[1],
            )  # fmt: skip
        return tr(
            "{host} has {free} GB of free disk under {path}; the vulnerability data service "
            "needs {need} GB there at its peak, during its first load. Free some space there "
            "or let OpsTend choose another host.",
            host=name, free=free, path=DATA_PATH, need=need,
        )  # fmt: skip
    return ""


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
    from opstend.security import fleet, scanner

    settings = load(rt)
    app = None
    if settings.workload:
        doc = rt.store.get("workload", settings.workload)
        if doc is not None and doc.get("state") != "removed":
            app = {
                "id": doc["id"],
                "name": doc.get("name", doc["id"]),
                "state": doc.get("state"),
                "host_name": name_of(rt.store, str(doc.get("host_id") or "")) or None,
            }
    loading = json.loads(rt.store.meta(LOADING) or "null")
    missing = gap(rt)
    return {
        "provider": settings.provider,
        "address": settings.address,
        "workload": settings.workload,
        # Kept for clients of 1.0: there is nothing to fall back to any more.
        "fallback": False,
        "legacy": settings.legacy,
        "chosen": settings.chosen,
        # Since when there is no usable data and why, or None.
        "unavailable": missing,
        # The job that installs or switches to the service, while it is open.
        "pending": pending_job(rt),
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
        # Stated plainly, wherever the data comes from (checked 3 December 2026). Arch
        # Linux has its security tracker, which the service mirrors.
        "no_source": list(scanner.NO_SOURCE.values()),
    }


def describe(rt: Runtime) -> tuple[str, str]:
    """(provider, one sentence) for the list of system services."""
    settings = load(rt)
    if settings.provider == "managed":
        return "managed", tr("The service OpsTend runs at {address}.", address=settings.address)
    if settings.provider == "external":
        return "external", tr("Your service at {address}.", address=settings.address)
    missing = gap(rt)
    return "none", (
        tr("Unavailable since {since:%Y-%m-%d %H:%M} UTC: {reason}", since=_moment(missing["since"]),
           reason=missing["reason"])
        if missing
        else tr("No vulnerability data service is set up.")
    )  # fmt: skip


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
            return {"ok": False, "problem": said(exc), "address": address}
        # The stored key goes only to the address it was stored for.
        key = key or (_key(rt) if address == settings.address else "")
        if not key:
            return {
                "ok": False,
                "problem": tr("Enter the key of the service."),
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
            return {"ok": False, "problem": tr("No service is connected."), "address": ""}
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
            "problem": tr("The service at {address} cannot be used: {reason}.", address=address,
                   reason=exc.reason),
            "advice": advice(exc),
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


# -- without data ----------------------------------------------------------------------

INSTALL_KEY = "system:vulnerability-data"  # the job that installs or switches to the service


def _moment(value: str | None) -> datetime:
    return advisories.moment(value) or datetime.now(UTC)


def pending_job(rt: Runtime) -> dict[str, Any] | None:
    """The open job that installs the service or switches to it: {id, state, title}."""
    for job in rt.engine.list(open_only=True):
        if job.idempotency_key == INSTALL_KEY or any(
            s.action in ("vulnerability_data.install", "vulnerability_data.use") for s in job.steps
        ):
            return {"id": job.id, "state": str(job.state), "title": str(job.title)}
    return None


def last_job(rt: Runtime, *, skip: str = "") -> dict[str, Any] | None:
    """The latest setup job from self-management, with any host preparation problem."""
    job = next(
        (j for j in rt.engine.list() if j.idempotency_key == INSTALL_KEY and j.id != skip), None
    )
    if job is None:
        return None
    from opstend.core.jobs import JobState
    from opstend.workloads.prep_diagnostics import job_problem

    failed = job.state in (JobState.FAILED, JobState.ROLLED_BACK)
    return {"id": job.id, "state": str(job.state), "host_problem": job_problem(job),
            "error": attempts.failure(job)[1] if failed else ""}  # fmt: skip


def gap(rt: Runtime) -> dict[str, Any] | None:
    """Since when there is no usable vulnerability data, and why, in one sentence each;
    None while the service answers. The scan, the decisions that rest on the data and
    the advisories of applications all say this."""
    from opstend.security import fleet

    settings = load(rt)
    if settings.provider != "none":
        last = fleet.state(rt.store)
        if last.get("unreachable_since"):
            return {"since": last["unreachable_since"],
                    "reason": i18n.stored(last.get("problem") or "",
                                          (last.get("i18n") or {}).get("problem"))}  # fmt: skip
        return None
    job = pending_job(rt)
    if job is not None and job["state"] == "awaiting_approval":
        then = tr("The job that sets up the vulnerability data service waits for your approval.")
        previous = last_job(rt, skip=job["id"])
        if previous is not None and previous["host_problem"]:
            then = i18n.joined([previous["host_problem"], then], " ")
    elif job is not None:
        then = tr(
            "The vulnerability data service is being set up; its first load can take an hour."
        )
    elif settings.chosen:
        then = tr(
            "No vulnerability data service is set up. Under Applications, System services, let "
            "OpsTend run one or connect your own."
        )
    elif (made := last_job(rt)) is not None and made["state"] == "rejected":
        then = tr(
            "The job that sets up the vulnerability data service was declined. Under "
            "Applications, System services, let OpsTend run it or connect your own."
        )
    elif made is not None and made["state"] in ("failed", "rolled_back"):
        then = made["host_problem"] or tr(
            "Setting up the vulnerability data service failed: {error}. OpsTend tries again "
            "by itself, at most three times in all, then asks for your approval.",
            error=made["error"],
        )
    else:
        then = place_problem(rt) or tr("OpsTend sets up the vulnerability data service shortly.")
    if settings.legacy:
        reason = tr(
            "The findings shown come from OpsTend's former built-in lookup, which asked osv.dev, "
            "the CISA KEV catalog and EPSS directly and is removed. {then}",
            then=then,
        )
    else:
        reason = then
    return {"since": settings.since or datetime.now(UTC).isoformat(), "reason": reason}


async def recheck(rt: Runtime) -> bool:
    """While the last scan could not use the service: ask it whether it answers again
    (`/readyz`, nothing else), and when it does, ask for a scan. True when it asked.
    What the pages say about the data comes from the last scan, which runs only every
    six hours by itself."""
    from opstend.security import fleet

    last = fleet.state(rt.store)
    if not last.get("unreachable_since") or fleet.running(last) or fleet.requested(rt.store):
        return False
    service = client(rt)
    if service is None:
        return False
    try:
        if not await service.ready():
            return False
    except advisories.Unavailable:
        return False
    await scan_soon(rt)
    return True


def gap_sentence(rt: Runtime) -> str:
    """`gap` as one sentence for a decision, or ""."""
    missing = gap(rt)
    if missing is None:
        return ""
    return tr(
        "Vulnerability data unavailable since {since:%Y-%m-%d %H:%M} UTC: {reason}",
        since=_moment(missing["since"]),
        reason=missing["reason"],
    )


# -- where OpsTend runs it ---------------------------------------------------------------


def _elsewhere(rt: Runtime) -> set[str]:
    return {
        str(n.get("host_id"))
        for n in rt.store.list("node")
        if (n.get("labels") or {}).get("external") == "yes"
    }


def _sentence(text: str) -> str:
    """`text` ending in a period, still told in each reader's language (not `str`)."""
    return text if text.endswith(".") else i18n.joined([text, "."], "")


def place(rt: Runtime, found: Adapter, workload_id: str) -> tuple[str, str]:
    """(host, "") where OpsTend runs the service, or ("", why not). A Linux host with
    room for it (processors, memory, and disk for the mirror when the host reports it),
    at home before elsewhere, and not the host of the public entry; among those the
    one with the most room."""
    from opstend.entry import service as entry_service
    from opstend.workloads import manager
    from opstend.workloads.models import Workload

    w = found.instantiate(workload_id, found.name, {}, manager.secret_placeholders(found))
    hosts = rt.fleet().hosts()
    others = [
        Workload.model_validate(d)
        for d in rt.store.list("workload")
        if d.get("state") not in ("removed", "draft") and d.get("id") != workload_id
    ]
    shown = manager.preview(w, found, hosts, others)
    by_id = {h.id: h for h in hosts}
    entry_hosts = {e.host_id for e in entry_service.entries(rt.store, dict(rt.adapters()))}
    elsewhere = _elsewhere(rt)
    need = w.resources.storage_gb
    usable = []
    for c in shown["candidates"]:
        host = by_id.get(c["host_id"])
        if not c["fits"] or host is None or not host.address:
            continue
        free = (host.capacity.disk_gb - host.usage.disk_gb
                if host.capacity.disk_gb and host.usage.disk_gb is not None else None)  # fmt: skip
        if free is not None and free < need:
            continue
        usable.append((c["host_id"] in elsewhere, c["host_id"] in entry_hosts,
                       -(free or 0), -c["score"], c["host_id"]))  # fmt: skip
    if usable:
        return min(usable)[-1], ""
    problems = shown["problems"] or [
        tr("No host has enough free resources and the requested devices.")
    ]
    return "", trn(
        "No host can run the vulnerability data service: {problem} It needs {cpus} processor, "
        "{memory} MB of memory and {disk} GB of disk on a Linux host with Podman.",
        "No host can run the vulnerability data service: {problem} It needs {cpus} processors, "
        "{memory} MB of memory and {disk} GB of disk on a Linux host with Podman.",
        by="cpus",
        problem=_sentence(problems[0]),
        cpus=w.resources.cpus,
        memory=w.resources.memory_mb,
        disk=need,
    )


def fits(rt: Runtime, found: Adapter, workload_id: str, host: str) -> str:
    """Why the service cannot run on `host`, or "" when it can."""
    from opstend.workloads import manager
    from opstend.workloads.models import Workload

    w = found.instantiate(workload_id, found.name, {}, manager.secret_placeholders(found))
    w.host_id = host
    others = [
        Workload.model_validate(d)
        for d in rt.store.list("workload")
        if d.get("state") not in ("removed", "draft") and d.get("id") != workload_id
    ]
    checked = manager.preview(w, found, rt.fleet().hosts(), others)
    if checked["host"] == host:
        return ""
    return str((checked["problems"] or [tr("Host not found")])[0])


def place_problem(rt: Runtime) -> str:
    found = adapter(rt)
    if found is None or not_installable(rt):
        return not_installable(rt)
    return place(rt, found, free_id(rt, found.id))[1]


def free_id(rt: Runtime, base: str) -> str:
    taken = {d["id"] for d in rt.store.list("workload") if d.get("state") != "removed"}
    return next(f"{base}-{n}" if n else base for n in range(100)
                if (f"{base}-{n}" if n else base) not in taken)  # fmt: skip


def _existing(rt: Runtime) -> dict[str, Any] | None:
    """An application of the slot that OpsTend runs already and nothing uses: one that
    an earlier job installed before a later step failed."""
    for doc in rt.store.list("workload"):
        found = rt.adapters().get(doc.get("adapter") or "")
        if (
            found is not None
            and SLOT in (found.provides or [])
            and doc.get("environment", "production") == "production"
            and doc.get("state") not in ("removed", "expired")
        ):
            return doc
    return None


def setup_steps(
    rt: Runtime, found: Adapter, workload_id: str, host: str, ecosystems: list[str] | None = None
) -> list[Any]:
    """The steps that install the service on `host` and let the scan use it, mirroring
    `ecosystems` (the adapter's default when not given)."""
    from opstend.core.jobs import Step

    tls = connection_action(found) is not None
    scheme = "https" if tls else "http"
    address = rt.store.get("host", host) or {}
    url = f"{scheme}://{_host(str(address.get('address') or ''))}:{port(found)}"
    settings = Settings(provider="managed", address=url, workload=workload_id)
    return [
        Step(action="vulnerability_data.install",
             params={"workload": workload_id, "adapter": found.id, "host": host,
                     **({"ecosystems": ",".join(ecosystems)} if ecosystems else {})}),
        Step(action="workload.deploy", params={"workload": workload_id, "host": host}),
        *([Step(action="vulnerability_data.connect", params={"workload": workload_id})] if tls else []),
        Step(action="vulnerability_data.load", params={"workload": workload_id, "address": url}),
        Step(action="vulnerability_data.use", params=use_params(rt, settings)),
    ]  # fmt: skip


def use_steps(rt: Runtime, doc: dict[str, Any]) -> list[Any]:
    """The steps that let the scan use an application of the slot that runs already."""
    from opstend.core.jobs import Step

    wid = doc["id"]
    found = rt.adapters().get(doc.get("adapter") or "")
    address, _served = reach(rt, wid)
    tls = connection_action(found) is not None
    url = f"{'https' if tls else 'http'}://{_host(address)}:{_served}"
    settings = Settings(provider="managed", address=url, workload=wid)
    return [
        *([Step(action="vulnerability_data.connect", params={"workload": wid})] if tls else []),
        Step(action="vulnerability_data.load", params={"workload": wid, "address": url}),
        Step(action="vulnerability_data.use", params=use_params(rt, settings)),
    ]  # fmt: skip


def more_ecosystems(rt: Runtime) -> dict[str, Any] | None:
    """The service OpsTend runs does not mirror a distribution a host of the fleet runs
    now (a new host): add it to the setting, on the careful path of every change of
    settings. Only names its adapter offers, and only while the service runs the version
    of the adapter the catalog carries; for others the scan says that the service has no
    data."""
    from opstend.core.jobs import Step

    settings = load(rt)
    if settings.provider != "managed" or not settings.workload:
        return None
    doc = rt.store.get("workload", settings.workload) or {}
    found = rt.adapters().get(doc.get("adapter") or "")
    held = (doc.get("settings") or {}).get(ECOSYSTEMS_SETTING)
    if doc.get("state") != "running" or found is None or not isinstance(held, str):
        return None
    if doc.get("adapter_version") != found.version:
        # The service runs an older version than the catalog carries, which may not know
        # a name the newer one offers. Its update is a person's decision; after it the
        # name is asked for.
        return None
    have = [e.strip() for e in held.split(",") if e.strip()]
    key = f"system:vulnerability-data:ecosystems:{settings.workload}"
    # Once added, or declined by a person, a name is not asked for again: a person who
    # leaves it out later decides so; the scan then says the data is missing.
    before = set()
    for job in rt.engine.list():
        if job.idempotency_key == key and str(job.state) in ("succeeded", "rejected"):
            for step in job.steps:
                value = (step.params.get("settings") or {}).get(ECOSYSTEMS_SETTING) or ""
                before |= {e.strip() for e in str(value).split(",")}
    # Only what hosts said they run: a host not asked yet adds nothing.
    systems, _ = _systems(rt)
    missing = [e for e in offered(found) if e in systems and e not in have and e not in before]
    if not missing:
        return None
    return {
        "target": f"workload/{settings.workload}",
        "title": tr("Mirror {ecosystems} in the vulnerability data service too",
                    ecosystems=", ".join(missing)),
        "reason": tr(
            "A host of the fleet runs {ecosystems}, which {name} does not mirror yet; until "
            "it does, the security scan of that host is incomplete",
            ecosystems=", ".join(missing), name=str(doc.get("name") or settings.workload),
        ),
        "steps": [
            Step(action="workload.configure",
                 params={"workload": settings.workload, "secrets": {},
                         "settings": {ECOSYSTEMS_SETTING: ",".join([*have, *missing])}})
        ],
        "ask": False,
        "key": key,
    }  # fmt: skip


def _runs_on(steps: list[Any]) -> str:
    """Where a setup job would run the service: what makes a new run of attempts."""
    return next((str(s.params.get("host") or "") for s in steps if "host" in s.params), "")


def setup_attempts(rt: Runtime, steps: list[Any]) -> attempts.Attempts:
    """The current run of failed setup jobs for a job with `steps` (selfmanage.attempts).
    A job a person approved (a retry, or the switch of an existing fleet) starts a run."""
    jobs = [j for j in rt.engine.list() if j.idempotency_key == INSTALL_KEY]
    people = {j.id for j in jobs if j.approved_by not in (None, "policy")}
    return attempts.series(jobs, retried=people, planned=_runs_on(steps), measure=_runs_on,
                           since=attempts.fixed_at(rt.engine.list()))  # fmt: skip


def wanted(rt: Runtime) -> list[dict[str, Any]]:
    """What the slot needs from self-management now, as proposals of the category
    `system` (see selfmanage.system_services):

    - no service, and no person chose that: install the service and switch to it. A
      new fleet runs this by itself; a fleet that used the former built-in lookup is
      asked once (preview, approval). A job that failed is tried again by itself, at
      most `attempts.LIMIT` times in all and waiting longer each time; then a person
      approves the next try (see selfmanage.attempts).
    - the service OpsTend runs moved to another host (a recovery, a move) and its
      certificate does not name the new address: switch it, as "read the connection
      again" does.
    """
    from opstend.core.jobs import Step

    settings = load(rt)
    out: list[dict[str, Any]] = []
    if settings.provider == "none" and not settings.chosen:
        found = adapter(rt)
        if found is None or not_installable(rt):
            return out
        last = last_job(rt)
        if last is not None and last["state"] == "rejected":
            return out  # a person declined; the gap says so, the page offers it again
        doc = _existing(rt)
        if doc is not None:
            steps = use_steps(rt, doc)
            if doc.get("state") != "running":
                steps.insert(0, Step(action="workload.deploy",
                                     params={"workload": doc["id"], "host": doc.get("host_id")}))  # fmt: skip
            where = str(doc.get("name") or doc["id"])
        else:
            wid = free_id(rt, found.id)
            host, _ = place(rt, found, wid)
            if not host:
                return out
            mirrors = needed(rt, found)
            steps = setup_steps(rt, found, wid, host, mirrors)
            where = name_of(rt.store, host)
        tries = setup_attempts(rt, steps)
        if tries.wait(datetime.now(UTC)) > 0:
            return out  # the next try waits a little longer after each failure
        out.append({
            "target": TARGET,
            "title": tr("Switch vulnerability data to the advisories service")
            if settings.legacy
            else tr("Set up the vulnerability data service"),
            "reason": tr(
                "OpsTend has no lookup of its own any more: the security scan, the advisories "
                "of applications and the decisions that rest on them need this service. It "
                "runs on {host}. It mirrors {ecosystems}: what the fleet runs, and what the "
                "images of applications are built on; its first load downloads up to {size} MB",
                host=where,
                ecosystems=", ".join(mirrors) if doc is None else "-",
                size=first_load_mb(mirrors) if doc is None else 1500,
            )
            if doc is None
            else tr(
                "OpsTend has no lookup of its own any more: the security scan, the advisories "
                "of applications and the decisions that rest on them need this service. It "
                "runs on {host}",
                host=where,
            ),
            "steps": steps,
            # An existing fleet decides once; after the last automatic try, a person.
            "ask": settings.legacy or tries.exhausted,
            "key": INSTALL_KEY,
        })  # fmt: skip
        if tries.exhausted:
            out[-1]["reason"] = tr(
                "{summary}. OpsTend stopped trying by itself. {reason}",
                summary=attempts.summary(tr("the vulnerability data service"), tries),
                reason=out[-1]["reason"],
            )
            out[-1]["rule"] = tr(
                "It failed three times in a row, so it waits for your approval before "
                "OpsTend tries again, whatever the automation settings say"
            )
        return out
    if (more := more_ecosystems(rt)) is not None:
        out.append(more)
    if moved(rt):
        doc = rt.store.get("workload", settings.workload) or {}
        if doc.get("state") == "running":
            out.append({
                "target": f"workload/{settings.workload}",
                "title": tr("Connect to the vulnerability data service at its new address"),
                "reason": tr(
                    "{name} runs on another host now; its certificate does not name that "
                    "address yet",
                    name=str(doc.get("name") or settings.workload),
                ),
                "steps": reconnect_job(rt),
                "ask": False,
                "key": f"system:vulnerability-data:reconnect:{settings.workload}",
            })  # fmt: skip
    return out


async def install(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Record the application of the service on its host, with a key OpsTend makes up
    and seals at once: what `POST /api/workloads` does before its job. The host is
    checked again; one that no longer fits fails the step."""
    import secrets as pysecrets

    from opstend.workloads import manager
    from opstend.workloads.models import Environment

    adapter_id = p.get("adapter")
    found = adapter(rt, adapter_id)
    reason = not_installable(rt, adapter_id)
    if found is None or reason:
        raise RuntimeError(reason)
    existing = rt.store.get("workload", p["workload"])
    if existing and existing.get("state") != "removed":
        if existing.get("adapter") == found.id and existing.get("host_id") == p["host"]:
            return {"workload": p["workload"], "kept": True}  # a step run again
        raise RuntimeError(tr("The name {id} is already used.", id=p["workload"]))
    host_doc = rt.store.get("host", p["host"]) or {}
    if not host_doc.get("address"):
        raise RuntimeError(tr("Host not found"))
    request = manager.InstallRequest(
        adapter=found.id, id=p["workload"], name=found.name,
        settings=install_settings(found, host_doc, str(p.get("ecosystems") or "")),
        host=p["host"],
        environment=Environment.PRODUCTION,
    )  # fmt: skip
    secret_ids = {KEY_SETTING: manager.new_secret_id(p["workload"], KEY_SETTING)}
    if problem := fits(rt, found, p["workload"], p["host"]):
        raise RuntimeError(problem)
    w = manager.build(request, found, secret_ids)
    if problem := await disk_problem(rt, p["host"], w.resources.storage_gb):
        raise RuntimeError(problem)
    w.host_id, w.created_by = p["host"], "opstend"
    doc = await asyncio.to_thread(
        rt.vault.seal, secret_ids[KEY_SETTING], pysecrets.token_urlsafe(32),
        label=f"{w.name}: {KEY_SETTING}", owner=f"workload/{w.id}",
    )  # fmt: skip
    await rt.write({"op": "put", "kind": "secret", "id": secret_ids[KEY_SETTING], "data": doc})
    await rt.write({"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")})
    rt.audit.record("opstend", "workload.create", f"workload/{w.id}",
                    detail={"adapter": w.adapter, "environment": w.environment})  # fmt: skip
    return {"workload": w.id, "host": p["host"]}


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
    """Wait for a freshly installed service to finish its first load. The slot is
    switched only afterwards; until then the scan uses what it used before, or says
    that it has no data.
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
    from opstend.core.jobs import SKIP

    wanted = Settings.model_validate(p["settings"])
    was = p.get("was")
    if reason := _kept(rt, wanted, was):
        return {SKIP: reason}
    before = load(rt)
    if wanted.provider == "none" and not wanted.since:
        wanted.since = datetime.now(UTC).isoformat()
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
    key, checked = "", {}
    if wanted.provider == "managed" and not rt.demo:
        key = _workload_key(rt, wanted.workload)
        service = advisories.Client(wanted.address, key, wanted.ca_pem, transport=transport)
        try:
            checked = await service.check()
        except advisories.Unavailable as exc:
            if reason := _kept(rt, wanted, was):
                return {SKIP: reason}
            raise RuntimeError(
                tr("The service at {address} cannot be used: {reason}.",
                   address=wanted.address, reason=exc.reason)
            ) from None  # fmt: skip
    elif wanted.provider == "managed":
        key = "demo-" + wanted.workload
    async with rt.slot_lock:
        # A person may have chosen while the service was asked.
        if reason := _kept(rt, wanted, was):
            return {SKIP: reason}
        before = load(rt)
        former = rt.store.get("secret", KEY)
        await switch(rt, wanted, key or None)
    # The former key, sealed, for the way back: in this node's memory only, so that it
    # does not stay in the log of the cluster. Only the latest switch's is held.
    token = secrets.token_hex(8)
    rt.former_key = (token, former) if former is not None else None
    if (wanted.provider, wanted.address) != (before.provider, before.address):
        await scan_soon(rt)
    return {
        "before": before.model_dump(mode="json"),
        "after": wanted.model_dump(mode="json"),
        "key": token,
        "checked": checked,
    }


async def back_from_use(rt: Runtime, result: dict[str, Any]) -> None:
    """The way back of `use`. What a person chose after the switch stays. The key goes
    only to the address it was given for: the former one comes back with it, or the key
    is forgotten."""
    before = Settings.model_validate(result["before"])
    async with rt.slot_lock:
        now = load(rt)
        if "after" in result and now != Settings.model_validate(result["after"]):
            return
        held, former = rt.former_key or ("", None)
        if held != result.get("key"):
            former = None
        else:
            rt.former_key = None
        if before.provider == "managed" and before.workload == now.workload:
            await save(rt, before)  # the same application: its key stays
            return
        if before.provider == "none":
            await forget_key(rt)
            await save(rt, before)
            return
        if (before.provider, before.address) == (now.provider, now.address):
            await save(rt, before)
            return
        await switch(rt, before, former)
    if before.provider == "external" and former is None:
        raise RuntimeError(
            tr(
                "Your own service is connected again, but its key is gone. Enter the key "
                "again on the page Vulnerability data."
            )
        )


async def scan_soon(rt: Runtime) -> None:
    """Ask for a scan now, as OpsTend itself: what the pages say about the data comes
    from the last scan, which runs only every six hours by itself. It does not count
    against a person's one scan in ten minutes."""
    from opstend.security import fleet

    asked = {"at": datetime.now(UTC).isoformat(), "by": "system"}
    await rt.write({"op": "meta", "key": fleet.REQUEST, "value": json.dumps(asked)})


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


def moved(rt: Runtime) -> bool:
    """Whether the service OpsTend runs answers at an address its certificate does not
    name: it was recovered or moved to another host. Not an adapter update, which a
    person decides on."""
    settings = load(rt)
    if settings.provider != "managed" or not settings.workload:
        return False
    doc = rt.store.get("workload", settings.workload) or {}
    found = rt.adapters().get(doc.get("adapter") or "")
    if (
        found is None
        or doc.get("state") != "running"
        or connection_action(found) is None
        or doc.get("adapter_version") != found.version
        or not any(s.name == NAMES_SETTING for s in found.settings)
    ):
        return False
    names = [
        n.strip() for n in str((doc.get("settings") or {}).get(NAMES_SETTING) or "").split(",")
    ]
    address = reach(rt, settings.workload)[0]
    return bool(address) and address not in names


def reconnect_job(rt: Runtime) -> list[Any]:
    """The steps of `reconnect_steps` with their parameters, as one job carries them."""
    from opstend.core.jobs import Step

    settings = load(rt)
    wid = settings.workload
    wanted = settings.model_copy(update={"provider": "managed", "workload": wid})
    return [
        Step(action=action, params={"workload": wid})
        if action != "vulnerability_data.use"
        else Step(action=action, params=use_params(rt, wanted))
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


def switch_in(store: Any, steps: list[Any]) -> dict[str, Any] | None:
    """The parameters of the switch to HTTPS when `steps` are exactly the ones of
    `adapter_update_steps` for the service the slot uses now, else None: what else a job
    names is not that update (`reviews.store.vouches`)."""
    if [s.action for s in steps] != [
        "vulnerability_data.https", "vulnerability_data.connect", "vulnerability_data.use",
    ]:  # fmt: skip
        return None
    raw = store.meta(CONFIG)
    settings = Settings.model_validate_json(raw) if raw else Settings()
    switch, connect_, use_ = (s.params for s in steps)
    if (
        settings.provider != "managed"
        or not settings.workload
        or switch.get("workload") != settings.workload
        or connect_ != {"workload": settings.workload}
        or use_.get("settings") != settings.model_dump(mode="json")
        or set(use_) - {"settings", "was"}
    ):
        return None
    return dict(switch)


async def to_https(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Switch the application to its adapter as it is now (HTTPS only, the address in
    its certificate), on the careful path of a change of settings: tried on a copy of
    its data first, and back to before when it fails. Returns the application as it was,
    for the way back.

    With `adapter` and `images` (the takeover of a review) only that version with exactly
    those images is installed; when the catalog has another one by now, nothing changes."""
    before = rt.store.get("workload", p["workload"]) or {}
    offered = rt.adapters().get(before.get("adapter") or "")
    if "adapter" in p and (offered is None or offered.version != p["adapter"]):
        raise RuntimeError(
            tr(
                "The preview is out of date: the catalog has another version of the "
                "adapter by now. Nothing was changed; check for updates again and approve "
                "the new offer."
            )
        )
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
        if found is not None and ("adapter" in p or redefine.is_newer(current, found)):
            # The adapter update of every application, with the address in its certificate.
            await ops.update_adapter(p["workload"], found, p.get("adapter", found.version),
                                     p.get("images"), values=_names(rt, p["workload"], found))  # fmt: skip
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


async def _sealed(rt: Runtime, key: str) -> dict[str, Any]:
    return await asyncio.to_thread(
        rt.vault.seal, KEY, key, label="Vulnerability data: OpsTend's key", owner=SLOT
    )


async def put_key(rt: Runtime, key: str) -> None:
    doc = await _sealed(rt, key)
    await rt.write({"op": "put", "kind": "secret", "id": KEY, "data": doc})


async def switch(rt: Runtime, settings: Settings, key: str | dict[str, Any] | None) -> None:
    """Write the slot and its key (a new one, or one sealed before; None: none is new).
    The store writes them one after the other, so for another recipient the key in place
    is forgotten first: a scan in between sees no key, never one of another service. Cut
    off in between, the service refuses: the one OpsTend runs gets its key again from
    `tidy`, a person's own says to enter it."""
    # Sealed before anything is touched: what cannot be sealed changes nothing.
    doc = await _sealed(rt, key) if isinstance(key, str) else key
    now = load(rt)
    elsewhere = (now.provider, now.workload, now.address) != (
        settings.provider,
        settings.workload,
        settings.address,
    )
    if elsewhere:
        await forget_key(rt)
        await save(rt, settings)
    if doc is not None:
        await rt.write({"op": "put", "kind": "secret", "id": KEY, "data": doc})
    if not elsewhere:
        await save(rt, settings)


async def forget_key(rt: Runtime) -> None:
    if rt.store.get("secret", KEY) is not None:
        await rt.write({"op": "delete", "kind": "secret", "id": KEY})


async def action(rt: Runtime, name: str, p: dict[str, Any]) -> Any:
    """The jobs of the slot and their checks (called by the action backends)."""
    if name == "vulnerability_data.install":
        return await install(rt, p)
    if name == "verify:vulnerability_data.install":
        return rt.store.get("workload", p["workload"]) is not None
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
        await back_from_use(rt, p)
        return {}
    raise RuntimeError(f"unknown action {name}")


async def tidy(rt: Runtime) -> None:
    """On the leader: a key nobody uses any more is deleted (the slot has no service),
    unless a job of the slot is still under way. What the action
    `connection` of a removed application said is forgotten.
    """
    from opstend.secrets import MissingKey

    every = json.loads(rt.store.meta(CONNECTION) or "{}")
    gone = [
        wid
        for wid in every
        if (rt.store.get("workload", wid) or {}).get("state", "removed") == "removed"
    ]
    if gone:
        await rt.write({"op": "meta", "key": CONNECTION,
                        "value": json.dumps({k: v for k, v in every.items() if k not in gone})})  # fmt: skip
    settings = load(rt)
    held = rt.store.get("secret", KEY) is not None
    lost = settings.provider == "managed" and settings.workload and not held
    if not lost and (settings.provider != "none" or not held):
        return
    busy = any(
        step.action.startswith("vulnerability_data.")
        for job in rt.engine.list(open_only=True)
        for step in job.steps
    )
    if busy:
        return
    if not lost:
        await forget_key(rt)
        return
    with contextlib.suppress(KeyError, MissingKey, RuntimeError):
        await put_key(rt, _workload_key(rt, settings.workload))
