"""The AI model slot, filled by the model service OpsTend runs itself.

Zorec gets its free-form answers from a model source (see `opstend.zorec`): a cloud API,
or a model server the owner runs. The third way is the model service
(https://github.com/grethel-labs/inference) run by OpsTend as an application, from the
curated adapters shipped with it (`catalog/inference.yaml` for the CPU,
`catalog/inference-vulkan.yaml` for a GPU through Vulkan) and the model table of the same
release (`catalog/inference-models.json`). Nothing is downloaded to choose a model.

Setting it up is one job a person approves:

1. `workload.deploy` starts the application, with only its way out checked: the first
   start downloads the model (2.7 GB and more) before the port opens, longer than the
   usual checks wait.
2. `model_service.start` follows that download in the service's log and says on the
   job how far it is. It waits as long as the size of the model needs at 1 MB/s and
   stops earlier when the download stands still; then the application's own checks run.
   (`inference fetch` as a separate one-off container is not used: it needs the
   application's volumes and network, which exist only once it runs, and would download
   the same file as the service at the same time.)
3. `model_service.connect` runs the adapter's action "connection"
   (`inference connect --format json`) for the address, the certificate authority and
   the models; asks the service for its models (`GET /v1/models`) and one short answer
   with the key and that authority; only then does Zorec use it.

Going back is one job too: `model_service.forget`, then `workload.remove`.

The key is the secret OpsTend generated for the application (`api_key`); Zorec gets a
copy of its own, sealed with the data key, so it stays in OpsTend's store whatever fills
the secrets slot. It is deleted when Zorec stops using the service.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import math
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import BaseModel

from opstend import i18n, model_table
from opstend import model_sizing as sizing
from opstend.i18n import tr, trn
from opstend.workloads import first_start
from opstend.workloads.catalog import (
    CATALOG_DIR,
    Adapter,
    AdapterStatus,
    ControlAction,
    Setting,
)
from opstend.zorec.providers import Kind, OpenAICompatible, ProviderConfig, ProviderError
from opstend.zorec.settings import AISettings

if TYPE_CHECKING:
    from opstend.runtime import Runtime

SLOT = "ai-model"
ENGINE_SLOT = "ai-engine"
CONFIG = "model-service.managed"  # store meta: the application Zorec's model source is
PROGRESS = "model-service.progress"  # store meta: how far the first start is
SPEED = "model-service.speed"  # store meta: how fast the model Zorec uses wrote last
DEFAULT_ADAPTER = "inference"  # chosen first
GPU_ADAPTER = "inference-vulkan"  # chosen first when the host has a GPU OpsTend knows
# The settings the contract gives a meaning (docs/reference/interfaces.md, "ai-model, run
# by OpsTend"); every other required setting needs a default.
KEY_SETTING = "api_key"
MODEL_SETTING = "model"
# A gateway's local engine: the model it loads at start. Filled and sized like `model`,
# but the service names its models itself (`local:<id>`), so it is not what Zorec asks for.
LOCAL_MODEL_SETTING = "local_model"
NAMES_SETTING = "names"
CONTEXT_SETTING = "context"
CONNECTION = "connection"  # the adapter's action that prints the connection data
PRESET = "inference"  # how a model source made by this module is marked
TABLE = CATALOG_DIR / "inference-models.json"
# Extras for adapters OpsTend knows: their model table (size, memory per model) and the
# lines their log says how far the first start is (`read_log`).
# The gateway's engine is the model service of the same repository; the table of 0.1.0
# gives the same sizes and memory as the one of 0.2.0, which the gateway was released with.
TABLES = {
    "inference": TABLE,
    "inference-vulkan": TABLE,
    "inference-gateway": TABLE,
    "inference-gateway-vulkan": TABLE,
    "inference-engine": TABLE,
    "inference-engine-vulkan": TABLE,
}
LOG_FORMAT = frozenset(
    {"inference", "inference-vulkan", "inference-engine", "inference-engine-vulkan"}
)
# Engines alone (`provides: [ai-engine]`) and the gateway that uses every engine of the
# fleet: what Settings, Inference installs in one step (`setup_steps`).
ENGINES = {"cpu": "inference-engine", "gpu": "inference-engine-vulkan"}
GATEWAY_REMOTE = "inference-gateway-remote"
# The AI gateway: subscriptions and cloud connections besides local models. It is offered
# but never chosen by itself: it is worth it only to someone who signs in there.
GATEWAYS = frozenset({"inference-gateway", "inference-gateway-vulkan", "inference-gateway-remote"})
MARGIN_MB = 512  # reserved beyond what the model table says the model needs
# How long a first start may take and how it is followed: `opstend.workloads.first_start`.
STALL = first_start.STALL  # a download that does not move for this long has failed
POLL = first_start.POLL
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
_MODEL_TEXT = re.compile(r"[A-Za-z0-9._:/@+-]{1,200}")
_PATH = re.compile(r"/[A-Za-z0-9._~/-]{0,100}")

# Set by tests: every client then talks to this instead of the network.
transport: httpx.AsyncBaseTransport | None = None


class Managed(BaseModel):
    """Which application Zorec's model source is (store meta `CONFIG`)."""

    workload: str
    provider: str
    model: str
    address: str = ""
    # What Zorec used before the service, put back when the service goes.
    previous_active: str | None = None
    previous_fallback: str | None = None


def load(rt: Runtime) -> Managed | None:
    return managed_in(rt.store)


def managed_in(store: Any) -> Managed | None:
    raw = store.meta(CONFIG)
    return Managed.model_validate_json(raw) if raw and raw != "null" else None


async def save(rt: Runtime, managed: Managed | None) -> None:
    value = managed.model_dump_json() if managed else "null"
    await rt.write({"op": "meta", "key": CONFIG, "value": value})


# -- the contract ---------------------------------------------------------------------------


@dataclass
class Fit:
    """How an adapter meets the contract for a model service OpsTend runs, and what it
    misses, in plain words (empty: it can be chosen).
    """

    adapter: Adapter
    missing: list[str]
    service: str = ""  # the service with the API
    port: int = 0  # its port, published in your network
    key: Setting | None = None  # the generated secret that becomes the client key
    model: Setting | None = None  # `model`, else a gateway's `local_model`
    names: Setting | None = None
    context: Setting | None = None
    connection: ControlAction | None = None

    @property
    def ok(self) -> bool:
        return not self.missing

    @property
    def local(self) -> bool:
        """The model setting chooses what a local engine loads (`local_model`); the
        service offers it under a name of its own, so Zorec takes the model the service
        marks as its default.
        """
        return self.model is not None and self.model.name == LOCAL_MODEL_SETTING

    def beside(self) -> tuple[int, list[str]]:
        """Memory (MB) of the services beside the one that loads the model, and their
        names: a gateway's own share. Nothing when the model setting names no service.
        """
        if self.model is None or not self.model.service:
            return 0, []
        others = [s for s in self.adapter.services if s.name != self.model.service]
        return sum(s.memory_mb for s in others), [s.name for s in others]

    @property
    def model_kind(self) -> str:
        """`table` (a model table ships with OpsTend), `select`, `text` or `none`."""
        if self.model is None:
            return "none"
        if self.adapter.id in TABLES:
            return "table"
        return "select" if self.model.options else "text"


def key_setting(found: Adapter) -> tuple[Setting | None, str]:
    """The secret OpsTend generates as the client key, or why there is none."""
    generated = [s for s in found.settings if s.type == "secret" and s.generate]
    named = [s for s in generated if s.name == KEY_SETTING]
    if named:
        return named[0], ""
    if len(generated) == 1:
        return generated[0], ""
    if not generated:
        return None, tr(
            "It has no secret setting that OpsTend generates for the client key (type secret, "
            "generate: true, best named api_key)."
        )
    return None, tr(
        "It has several generated secrets and none named api_key, so OpsTend cannot tell "
        "which one is the client key."
    )


PUBLIC_PORT_ENV = "GATEWAY_PUBLIC_PORT"


def person_keys_port(found: Adapter) -> int | None:
    """The one public port of an AI gateway, when the gateway names it as its port for
    people's own keys (`GATEWAY_PUBLIC_PORT`, see opstend.ai_keys): it takes those keys
    only, and only for local models. Any other public port breaks the contract."""
    public = [(s, p) for s in found.services for p in s.ports if p.exposure == "public"]
    if len(public) != 1:
        return None
    service, port = public[0]
    named = {e.name: e.value for e in service.env}.get(PUBLIC_PORT_ENV)
    return port.container if port.protocol == "tcp" and named == str(port.container) else None


def contract(found: Adapter) -> Fit:
    """Check an adapter against the contract (docs/reference/interfaces.md)."""
    missing: list[str] = []
    if SLOT not in [str(s) for s in found.provides]:
        missing.append(tr("It does not say that it provides an AI model (provides: [ai-model])."))
    if found.status not in (AdapterStatus.CURATED, AdapterStatus.APPROVED):
        missing.append(
            tr("A drafted adapter runs only in a sandbox until it passes and is approved.")
        )
    published = [(s.name, p) for s in found.services for p in s.ports if p.exposure != "internal"]
    if any(p.exposure == "public" for _, p in published) and not person_keys_port(found):
        missing.append(
            tr("It publishes a port to the internet; Zorec's model stays in your network.")
        )
    lan = [(name, p) for name, p in published if p.exposure == "lan" and p.protocol == "tcp"]
    service, port = (lan[0][0], lan[0][1].container) if len(lan) == 1 else ("", 0)
    if not lan:
        missing.append(tr("No service publishes a TCP port to your network for the API."))
    elif len(lan) > 1:
        missing.append(
            trn(
                "It publishes {count} port to your network; OpsTend cannot tell whether it is "
                "the API.",
                "It publishes {count} ports to your network; OpsTend cannot tell which one is "
                "the API.",
                count=len(lan),
            )
        )
    for svc in found.services:
        if not (svc.image and DIGEST.search(svc.image)):
            missing.append(
                tr(
                    "The image of its service {service} is not named by its digest "
                    "(image:tag@sha256:…).",
                    service=svc.name,
                )
            )
    key, why = key_setting(found)
    if key is None:
        missing.append(why)
    by_name = {s.name: s for s in found.settings}
    for s in found.settings:
        if s is key or s.name in (
            MODEL_SETTING,
            LOCAL_MODEL_SETTING,
            NAMES_SETTING,
            CONTEXT_SETTING,
        ):
            continue
        if s.required and s.default is None and not s.generate and not s.template:
            missing.append(
                tr(
                    "Its setting {setting} is required and has no default; OpsTend fills only "
                    "model (or local_model), names, context and the key.",
                    setting=s.name,
                )
            )
    action = next((a for a in found.actions if a.id == CONNECTION), None)
    model = by_name.get(MODEL_SETTING) or by_name.get(LOCAL_MODEL_SETTING)
    if model is not None and model.type == "secret":
        missing.append(tr("Its setting {setting} must not be a secret.", setting=model.name))
        model = None
    names = by_name.get(NAMES_SETTING)
    context = by_name.get(CONTEXT_SETTING)
    return Fit(
        adapter=found,
        missing=[str(m) for m in missing],
        service=service,
        port=port,
        key=key,
        model=model,
        names=names if names is not None and names.type == "string" else None,
        context=context if context is not None and context.type == "number" else None,
        connection=action,
    )


def sources(rt: Runtime) -> list[Fit]:
    """Every adapter that says it provides an AI model, with how it meets the contract:
    the default first, then the GPU image, then by name.
    """
    order = {DEFAULT_ADAPTER: 0, GPU_ADAPTER: 1}
    found = [a for a in rt.adapters().values() if SLOT in [str(s) for s in a.provides]]
    found.sort(key=lambda a: (order.get(a.id, 2), a.name.lower(), a.id))
    return [contract(a) for a in found]


def adapter(rt: Runtime, adapter_id: str) -> Adapter | None:
    """An adapter that says it provides an AI model."""
    found = rt.adapters().get(adapter_id)
    return found if found is not None and SLOT in [str(s) for s in found.provides] else None


def is_model_service(rt: Runtime, doc: dict[str, Any]) -> bool:
    """Whether an application was installed from an adapter that meets the contract."""
    found = adapter(rt, doc.get("adapter") or "")
    return found is not None and contract(found).ok


def pinned(found: Adapter | None) -> bool:
    """Whether every image is named by its digest: a system service runs only from an
    image OpsTend can identify exactly.
    """
    return found is not None and all(s.image and DIGEST.search(s.image) for s in found.services)


def not_installable(rt: Runtime) -> str:
    """Why OpsTend can run no model service here, or ""."""
    found = sources(rt)
    if not found:
        return str(tr("This version of OpsTend has no adapter for the model service."))
    if not any(f.ok for f in found):
        return str(
            tr(
                "No adapter that provides an AI model meets what OpsTend needs to run it. "
                "Run the service yourself and add it as a model server in your network."
            )
        )
    return ""


# -- the model table --------------------------------------------------------------------


def table(adapter_id: str = DEFAULT_ADAPTER) -> tuple[dict[str, Any], ...]:
    """The models an adapter of the model service can load: the live table
    (`opstend.model_table`), for the adapters whose table OpsTend knows."""
    return tuple(model_table.entries()) if adapter_id in TABLES else ()


def entry(model_id: str, adapter_id: str = DEFAULT_ADAPTER) -> dict[str, Any] | None:
    return next((m for m in table(adapter_id) if m["id"] == model_id), None)


def live_options(adapters: dict[str, Adapter]) -> dict[str, Adapter]:
    """The adapters with their setting that chooses the model offering the live table's
    ids (after the release's own options, which stay for a fresh installation)."""
    live = model_table.entries()
    for adapter_id in TABLES:
        found = adapters.get(adapter_id)
        setting = model_setting(found) if found is not None else None
        if found is None or setting is None or not setting.options:
            continue
        cpu = runs_on(found) == "cpu"  # a model that needs a GPU is not offered there
        more = [m["id"] for m in live if m["id"] not in setting.options
                and not (cpu and (m.get("needs") or {}).get("gpu"))]  # fmt: skip
        if not more:
            continue
        wider = setting.model_copy(update={"options": [*setting.options, *more]})
        settings = [wider if s.name == setting.name else s for s in found.settings]
        adapters[adapter_id] = found.model_copy(update={"settings": settings})
    return adapters


def model_setting(found: Adapter) -> Setting | None:
    """The setting that chooses the model: `model`, else a gateway's `local_model`."""
    by_name = {s.name: s for s in found.settings}
    return by_name.get(MODEL_SETTING) or by_name.get(LOCAL_MODEL_SETTING)


def model_bytes(model: dict[str, Any] | None) -> int:
    return 0 if model is None else sizing.files_bytes(model)


def patience(model: dict[str, Any] | None) -> float:
    """How long the first start may take: the download at 1 MB/s, plus half an hour;
    two hours when the size is not known (`first_start.patience`).
    """
    return first_start.patience(model_bytes(model))


waiting_time = first_start.waiting_time


def gigabytes(size: int) -> str:
    return f"{size / 1e9:.1f} GB"


# -- what a host can run ------------------------------------------------------------------


MESA_VENDORS = ("1002", "8086")  # PCI ids of AMD and Intel


def gpu_of(host: dict[str, Any]) -> str:
    """`yes`: the host reports a render node of an AMD or Intel GPU, whose Vulkan driver
    (Mesa) the GPU image brings. `unknown`: a render node OpsTend cannot place. `no`: none.
    """
    nodes = [d for d in host.get("devices") or [] if d.get("kind") == "gpu"]
    if not nodes:
        return "no"
    if any(d.get("vendor") in MESA_VENDORS for d in nodes):
        return "yes"
    named = " ".join(str(d.get("name") or "") for d in nodes).lower()
    return "yes" if re.search(r"\b(amd|ati|radeon|intel)\b", named) else "unknown"


def _others(rt: Runtime, but: str = "") -> list[Any]:
    from opstend.workloads.models import Workload

    return [
        Workload.model_validate(d)
        for d in rt.store.list("workload")
        if d.get("state") != "removed" and d["id"] != but
    ]


def room(rt: Runtime, host_doc: dict[str, Any], but: str = "") -> tuple[float, int]:
    """Free CPUs and memory (MB) of a host, counted as placement counts them; `but`: as if
    that application did not run."""
    from opstend.core.models import Host
    from opstend.workloads.models import Resources, Workload
    from opstend.workloads.plan import candidates, reservations

    probe = Workload(id="model-probe", name="", resources=Resources(cpus=0, memory_mb=0))
    found = candidates(probe, [Host.model_validate(host_doc)], [], reservations(_others(rt, but)))
    return (found[0].free_cpu, found[0].free_memory_mb) if found else (0.0, 0)


def gpu_device(host_doc: dict[str, Any]) -> dict[str, Any]:
    """The GPU a model would run on: the one with most memory the driver reports."""
    gpus = [d for d in host_doc.get("devices") or [] if d.get("kind") == "gpu"]
    return max(
        gpus,
        key=lambda d: (d.get("vendor") in MESA_VENDORS, d.get("gtt_total_mb") or 0,
                       d.get("vram_total_mb") or 0),
        default={},
    )  # fmt: skip


def hardware(
    rt: Runtime, host_doc: dict[str, Any], but: str = "", using_mb: int = 0
) -> sizing.Hardware:
    """What a host has free for a model. `but` and `using_mb`: as if that engine and the
    memory its model takes on the GPU now were free (to size the engine that runs)."""
    cpus, free = room(rt, host_doc, but)
    gpu = gpu_device(host_doc)
    facts = host_doc.get("facts") or {}

    def less(value: Any) -> int | None:
        return None if value is None else max(0, int(value) - using_mb)

    unified = sizing.shares_system_memory(gpu.get("vram_total_mb"), gpu.get("gtt_total_mb"))
    return sizing.Hardware(
        ram_free_mb=free,
        cpus=cpus,
        gpu=gpu_of(host_doc),
        gpu_name=str(gpu.get("name") or ""),
        vram_total_mb=gpu.get("vram_total_mb"),
        vram_used_mb=gpu.get("vram_used_mb") if unified else less(gpu.get("vram_used_mb")),
        gtt_total_mb=gpu.get("gtt_total_mb"),
        gtt_used_mb=less(gpu.get("gtt_used_mb")) if unified else gpu.get("gtt_used_mb"),
        disk_free_gb=facts.get("storage_free_gb"),
    )


def runs_on(found: Adapter | None) -> str:
    """`gpu` for an adapter whose engine needs a GPU, else `cpu`."""
    return "gpu" if found is not None and any(d.kind == "gpu" for d in found.devices) else "cpu"


def engine_of(rt: Runtime, doc: dict[str, Any], model_id: str) -> dict[str, Any]:
    """The application that runs a model Zorec is given: the application itself, or for a
    gateway the engine wired to it that loads that model."""
    from opstend.workloads import engines

    base = model_id.removeprefix("local:")
    wired = {x.get("provider") for x in doc.get("wiring") or []}
    for w in engines.every(rt):
        if w.id in wired and str(w.settings.get(MODEL_SETTING) or "") == base:
            return w.model_dump(mode="json")
    return doc


def context_for(rt: Runtime, doc: dict[str, Any], model_id: str, said: int | None) -> int:
    """The context Zorec is told about: what the engine serves, capped by what fits the
    memory of its host (as if the engine itself were not there, since it runs)."""
    base = model_id.removeprefix("local:")
    engine = engine_of(rt, doc, model_id)
    known = entry(base, engine.get("adapter") or "") or entry(base)
    # Behind a gateway, the engine's own setting is what it serves: the gateway lists a
    # local model with the table's context (inference 1.5.0).
    own = (engine.get("settings") or {}).get(CONTEXT_SETTING) if engine is not doc else None
    served = int(own or said or (known or {}).get("context") or 8192)
    host = rt.store.get("host", engine.get("host_id") or "")
    if known is None or host is None:
        return max(1024, served)
    found = rt.adapters().get(engine.get("adapter") or "")
    where = runs_on(found)
    using = sizing.need_mb(known, min(served, int(known.get("context_max") or served)), where)
    hw = hardware(rt, host, but=str(engine.get("id") or ""),
                  using_mb=using if where == "gpu" else 0)  # fmt: skip
    cap = sizing.largest_context(known, hw, where)
    return max(1024, min(served, cap) if cap else served)


def resources(
    found: Adapter, model: dict[str, Any] | None, free_cpu: float, beside_mb: int = 0
) -> Any:
    """What the application reserves: the memory the chosen model needs when a model
    table says it (the adapter's own figure fits only its default model), plus what the
    services beside the engine need (a gateway's own share), otherwise the adapter's; and
    the adapter's CPUs, or fewer on a smaller host - CPU time is shared, memory is not.
    """
    from opstend.workloads.models import Resources

    cpus = min(found.resources.cpus, max(1.0, float(math.floor(free_cpu))))
    if model is None:
        return found.resources.model_copy(update={"cpus": cpus})
    return Resources(
        cpus=cpus,
        memory_mb=int(model["needs"]["memory_mb"]) + MARGIN_MB + beside_mb,
        storage_gb=max(found.resources.storage_gb, math.ceil(model_bytes(model) / 1e9) + 2),
    )


def free_id(rt: Runtime, base: str = DEFAULT_ADAPTER) -> str:
    taken = {d["id"] for d in rt.store.list("workload") if d.get("state") != "removed"}
    base = base[:50]
    return next(
        name for name in (f"{base}-{n}" if n else base for n in range(100)) if name not in taken
    )


def settings_for(fit: Fit, model: str, names: str, context: int | None = None) -> dict[str, Any]:
    """The settings of the application, as the contract gives them their meaning."""
    out: dict[str, Any] = {}
    if fit.model is not None and model:
        out[fit.model.name] = model
    if fit.names is not None and names:
        out[fit.names.name] = names
    if fit.context is not None and context:
        out[fit.context.name] = context
    return out


def candidate(
    rt: Runtime,
    host_doc: dict[str, Any],
    fit: Fit,
    model: str,
    known: dict[str, Any] | None,
    wid: str = "",
) -> tuple[Any, list[str]]:
    """The application as it would be built for this host, and why it does not fit there
    (empty when it does): placement's own reasons, the same as at installation.
    """
    from opstend.core.models import Host
    from opstend.workloads.plan import candidates, reservations

    found = fit.adapter
    wid = wid or free_id(rt, found.id)
    free_cpu, _ = room(rt, host_doc)
    placeholders = {s.name: f"preview-{s.name}" for s in found.settings if s.type == "secret"}
    values = settings_for(fit, model or "preview", host_doc.get("address") or "x")
    w = found.instantiate(wid, found.name, values, placeholders)
    w.resources = resources(found, known, free_cpu, fit.beside()[0])
    others = _others(rt, wid)
    host = Host.model_validate(host_doc)
    ranked = candidates(w, [host], [], reservations(others), found.architectures, others)
    return w, ([] if ranked and ranked[0].fits else (ranked[0].reasons if ranked else []))


def api_url(fit: Fit, host_doc: dict[str, Any]) -> str:
    """Where the API of an adapter without the action `connection` is expected first: plain
    HTTP on its port at the host's address; the person may change it.
    """
    return f"http://{host_doc.get('address') or 'localhost'}:{fit.port}/v1"


def valid_url(url: str, fit: Fit, allowed_hosts: list[str]) -> str:
    """The address of the API of an adapter without the action `connection`: HTTP or
    HTTPS, at the application's own address and port.
    """
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        parts, port = None, None
    if (
        parts is None
        or parts.scheme not in ("http", "https")
        or (parts.hostname or "") not in allowed_hosts
        or port != fit.port
        or parts.query
        or parts.fragment
        or not _PATH.fullmatch(parts.path or "/")
    ):
        raise ValueError(
            tr(
                "Enter the API address as http:// or https://, the address of the host, port "
                "{port} and the path, for example {example}.",
                port=fit.port,
                example=f"http://{(allowed_hosts or ['host'])[0]}:{fit.port}/v1",
            )
        )
    return f"{parts.scheme}://{parts.netloc}{(parts.path or '/').rstrip('/') or ''}"


def valid_model(fit: Fit, model: str) -> tuple[str, dict[str, Any] | None]:
    """The model for an adapter, as its setting accepts it, and its row of a model table."""
    if fit.model is None:
        return "", None
    kind = fit.model_kind
    if kind in ("table", "select"):
        if model not in fit.model.options or (
            kind == "table" and entry(model, fit.adapter.id) is None
        ):
            raise ValueError(tr("{model} is not a model of this service.", model=model[:80]))
        return model, entry(model, fit.adapter.id)
    model = model.strip() or str(fit.model.default or "")
    if not model:
        if fit.model.required:
            raise ValueError(tr("Enter the model the service should load."))
        return "", None
    if not _MODEL_TEXT.fullmatch(model):
        raise ValueError(
            tr("{model} is not a model name the service could take.", model=model[:80])
        )
    return model, None


def choices(rt: Runtime, host_doc: dict[str, Any]) -> dict[str, Any]:
    """For one host: every adapter that provides an AI model (with what it misses of the
    contract), and every model each one that meets it offers there, whether it fits, why
    not, and which is chosen first: the default adapter, the GPU image when the host has a
    GPU OpsTend knows a driver for. Within each adapter its largest model that fits and is
    meant for work is chosen first (`preselected`), none when no such model fits; this
    holds for an AI gateway's local model too, while the gateway itself is never chosen
    first.
    """
    gpu = gpu_of(host_doc)
    _, free_mem = room(rt, host_doc)
    adapters: list[dict[str, Any]] = []
    out: list[dict[str, Any]] = []
    for fit in sources(rt):
        found = fit.adapter
        on_gpu = any(d.kind == "gpu" for d in found.devices)
        adapters.append(
            {
                "id": found.id,
                "name": str(i18n.translate(found.name)),
                "version": found.version,
                "status": str(found.status),
                "image": next((s.image for s in found.services if s.name == fit.service), None)
                or next((s.image for s in found.services), None),
                "gpu": on_gpu,
                "ok": fit.ok,
                "missing": fit.missing,
                "model": fit.model_kind,
                "model_default": str(fit.model.default or "") if fit.model else "",
                "names": fit.names is not None,
                "context": fit.context is not None,
                "connection": fit.connection is not None,
                "url": "" if fit.connection else api_url(fit, host_doc),
                "port": fit.port,
                "preselected": False,
            }
        )
        if not fit.ok:
            continue
        kind = fit.model_kind
        share, beside = fit.beside()
        rows: list[tuple[str, dict[str, Any] | None]]
        if kind == "table" and fit.model is not None:
            rows = [(m["id"], m) for m in table(found.id) if m["id"] in fit.model.options]
        elif kind == "select" and fit.model is not None:
            rows = [(option, None) for option in fit.model.options]
        else:
            rows = [(str(fit.model.default or "") if fit.model else "", None)]
        for model_id, known in rows:
            w, reasons = candidate(rt, host_doc, fit, model_id, known)
            notes = []
            if on_gpu and gpu == "unknown":
                notes.append(
                    tr(
                        "Only if this machine has a GPU with an OpenGL/Vulkan driver (AMD or "
                        "Intel through Mesa); OpsTend cannot tell."
                    )
                )
            if known and known.get("purpose") == "test":
                notes.append(
                    tr("For trying the installation: small and quick, not meant for work.")
                )
            if known and share:
                notes.append(
                    tr(
                        "The memory includes {memory} MB for the services beside the model "
                        "({services}).",
                        memory=share,
                        services=", ".join(beside),
                    )
                )
            out.append(
                {
                    "adapter": found.id,
                    "model": model_id,
                    "name": (known or {}).get("name") or model_id or found.name,
                    "purpose": (known or {}).get("purpose") or "chat",
                    "gpu": on_gpu,
                    "size": model_bytes(known),
                    "needs_memory_mb": int(
                        (known or {}).get("needs", {}).get("memory_mb") or w.resources.memory_mb
                    ),
                    "memory_mb": w.resources.memory_mb,
                    "cpus": w.resources.cpus,
                    "free_memory_mb": free_mem,
                    "context": (known or {}).get("context"),
                    "tools": bool((known or {}).get("tools")),
                    "fits": not reasons,
                    "reasons": [str(r) for r in reasons],
                    "notes": [str(n) for n in notes],
                    "wait": str(waiting_time(patience(known))),
                    "preselected": False,
                }
            )
    # The model chosen first: never a gateway, a GPU image only for a GPU OpsTend knows.
    usable = [
        c
        for c in out
        if c["fits"]
        and c["purpose"] != "test"
        and c["adapter"] not in GATEWAYS
        and (not c["gpu"] or gpu == "yes")
    ]
    order = {DEFAULT_ADAPTER: 1, GPU_ADAPTER: 2 if gpu == "yes" else 0}
    best = max(
        usable,
        key=lambda c: (
            order.get(c["adapter"], 0) > 0,
            c["needs_memory_mb"],
            order.get(c["adapter"], 0),
        ),
        default=None,
    )
    if best:
        best["preselected"] = True
    # Within each adapter that offers a list of models (an AI gateway's local model too):
    # its largest model that fits and is meant for work, for when a person chooses it.
    for a in adapters:
        if a["model"] not in ("table", "select"):
            continue
        mine = [c for c in out if c["adapter"] == a["id"] and c["fits"] and c["purpose"] != "test"]
        if mine:
            max(mine, key=lambda c: c["needs_memory_mb"])["preselected"] = True
    chosen = best["adapter"] if best else None
    chosen = chosen or next(
        (a["id"] for a in adapters if a["ok"] and a["id"] not in GATEWAYS), None
    )
    for a in adapters:
        a["preselected"] = a["id"] == chosen
    return {"adapters": adapters, "choices": out}


def gateway_app(rt: Runtime) -> dict[str, Any] | None:
    """The AI gateway that uses every engine of the fleet, if one is installed."""
    docs = [
        d
        for d in rt.store.list("workload")
        if d.get("adapter") == GATEWAY_REMOTE
        and d.get("state") not in ("removed", "draft", "expired")
        and d.get("environment") != "sandbox"
    ]
    return min(docs, key=lambda d: d["id"], default=None)


def _placed(
    rt: Runtime, host_doc: dict[str, Any], found: Adapter, values: dict[str, Any],
    resources: Any, wid: str,
) -> tuple[Any, list[str]]:  # fmt: skip
    """The application as it would be built for this host, and placement's reasons
    against it (empty: it fits)."""
    from opstend.core.models import Host
    from opstend.workloads.plan import candidates, reservations

    placeholders = {s.name: f"preview-{s.name}" for s in found.settings if s.type == "secret"}
    w = found.instantiate(wid, found.name, values, placeholders)
    w.resources = resources
    others = _others(rt, wid)
    host = Host.model_validate(host_doc)
    ranked = candidates(w, [host], [], reservations(others), found.architectures, others)
    return w, ([] if ranked and ranked[0].fits else (ranked[0].reasons if ranked else []))


def engine_settings(
    found: Adapter, model: str, names: str, sized: sizing.Sized, hw: sizing.Hardware
) -> dict[str, Any]:
    """The settings of an engine for a model sized for its host."""
    have = {s.name for s in found.settings}
    out: dict[str, Any] = {
        MODEL_SETTING: model,
        NAMES_SETTING: names,
        CONTEXT_SETTING: sized.context,
    }
    if sized.where == "gpu" and hw.unified and "unified_memory" in have:
        out["unified_memory"] = "1"  # the model's memory is the system's: the engine counts it so
    return {k: v for k, v in out.items() if k in have}


def engine_resources(found: Adapter, model: dict[str, Any], sized: sizing.Sized,
                     free_cpu: float) -> Any:  # fmt: skip
    from opstend.workloads.models import Resources

    return Resources(
        cpus=min(found.resources.cpus, max(1.0, float(math.floor(free_cpu)))),
        memory_mb=sized.need_mb + MARGIN_MB,
        storage_gb=max(found.resources.storage_gb, math.ceil(model_bytes(model) / 1e9) + 2),
    )


def setup_hardware(rt: Runtime, host_doc: dict[str, Any]) -> sizing.Hardware:
    """What a host has free for an engine installed in one step: without the gateway's
    share when the gateway comes along, so that both fit."""
    hw = hardware(rt, host_doc)
    remote = rt.adapters().get(GATEWAY_REMOTE)
    if gateway_app(rt) is not None or remote is None:
        return hw
    return dataclasses.replace(
        hw,
        ram_free_mb=max(0, hw.ram_free_mb - remote.resources.memory_mb),
        cpus=max(1.0, hw.cpus - remote.resources.cpus),
    )


def engine_choices(rt: Runtime, host_doc: dict[str, Any]) -> list[dict[str, Any]]:
    """For one host: each model of the engines' table on its GPU and on its CPU, whether
    it fits (never more than 85 % of the free memory where it runs, see `model_sizing`),
    with the context it gets and about how fast it writes. The largest that fits and is
    meant for work is chosen first, on the GPU before the CPU."""
    hw = setup_hardware(rt, host_doc)
    out: list[dict[str, Any]] = []
    for where, adapter_id in ENGINES.items():
        found = rt.adapters().get(adapter_id)
        setting = model_setting(found) if found else None
        if found is None or setting is None:
            continue
        for model in table(adapter_id):
            if model["id"] not in setting.options:
                continue
            sized = sizing.size(model, hw, where)
            reasons = list(sized.reasons)
            res = engine_resources(found, model, sized, hw.cpus)
            if not reasons:
                values = engine_settings(
                    found, model["id"], host_doc.get("address") or "x", sized, hw
                )
                _, why = _placed(rt, host_doc, found, values, res, free_id(rt, adapter_id))
                reasons += [str(r) for r in why]
            notes = []
            if model.get("purpose") == "test":
                notes.append(
                    str(tr("For trying the installation: small and quick, not meant for work."))
                )
            if where == "gpu" and hw.gpu == "unknown":
                notes.append(str(tr("Only if this machine has a GPU with an OpenGL/Vulkan driver (AMD or "
                                    "Intel through Mesa); OpsTend cannot tell.")))  # fmt: skip
            out.append(
                {
                    "adapter": adapter_id,
                    "model": model["id"],
                    "name": model.get("name") or model["id"],
                    "purpose": model.get("purpose") or "chat",
                    "gpu": where == "gpu",
                    "size": model_bytes(model),
                    "context": sized.context,
                    "need_mb": sized.need_mb,
                    "budget_mb": sized.budget_mb,
                    "memory_mb": res.memory_mb,
                    "cpus": res.cpus,
                    "speed": sized.speed,
                    "tools": bool(model.get("tools")),
                    "fits": not reasons,
                    "reasons": reasons,
                    "notes": notes,
                    "wait": str(waiting_time(patience(model))),
                    "preselected": False,
                }
            )
    usable = [c for c in out if c["fits"] and c["purpose"] != "test"
              and (not c["gpu"] or hw.gpu == "yes")]  # fmt: skip
    first = max(usable, key=lambda c: (c["gpu"], c["need_mb"]), default=None)
    if first is not None:
        first["preselected"] = True
    return out


def valid_names(names: str) -> list[str]:
    """The addresses and names clients use, as the service accepts them."""
    found = [n.strip() for n in names.split(",") if n.strip()]
    if not found or len(found) > 10:
        raise ValueError(tr("Enter the address or name clients use."))
    for name in found:
        if not re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", name):
            raise ValueError(tr("{name} is not an address or host name.", name=name[:60]))
    return found


# -- reading the service ----------------------------------------------------------------------

_DOWNLOADING = re.compile(r"^downloading https?://\S+ \((\d+(?:\.\d+)?) GB\)$")
_SHARE = re.compile(r"^(\S+\.gguf): (\d+(?:\.\d+)?) of (\d+(?:\.\d+)?) GB$")
# No models in its trial mode (`INFERENCE_TRIAL`): "serving  on port 9444".
_SERVING = re.compile(r"^serving +(?:(.+?) +)?on port (\d+)$")
_FAILED = re.compile(r"^(?:failed|invalid configuration): (.+)$")
# Said once the model files are there: keys and certificate come next.
_PREPARED = re.compile(
    r"^(?:new .+ for .+|the key of client \S+ was set from the environment|"
    r"using the certificate that was provided .*)$"
)


@dataclass
class Start:
    """What the service's log says about its start; the last words count."""

    phase: str = "waiting"  # waiting | downloading | loading | serving | failed
    done_gb: float | None = None
    total_gb: float | None = None
    reason: str = ""

    @property
    def share(self) -> float | None:
        if self.done_gb is None or not self.total_gb:
            return None
        return round(min(100.0, 100.0 * self.done_gb / self.total_gb), 1)


def read_log(text: str) -> Start:
    """The state of a start from the lines the service writes (see its `files.say`):
    `downloading URL (2.7 GB)`, `  NAME.gguf: 1.2 of 2.7 GB` every 30 seconds,
    `serving MODELS on port 9444`, `failed: REASON` or `invalid configuration: REASON`.
    """
    seen = Start()
    for raw in text.splitlines():
        line = raw.strip()
        if _DOWNLOADING.match(line):
            seen = Start("downloading")
        elif m := _SHARE.match(line):
            seen = Start("downloading", float(m.group(2)), float(m.group(3)))
        elif _SERVING.match(line):
            seen = Start("serving")
        elif m := _FAILED.match(line):
            seen = Start("failed", reason=m.group(1)[:300])
        elif _PREPARED.match(line) and seen.phase in ("waiting", "downloading"):
            seen = Start("loading")
    if seen.phase == "downloading" and seen.share is not None and seen.share >= 100:
        seen.phase = "loading"
    return seen


def progress_text(seen: Start, model: str, minutes: int) -> Any:
    if seen.phase == "downloading" and seen.share is not None:
        return tr(
            "Downloading {model}: {done} of {total} GB ({progress} %)",
            model=model,
            done=f"{seen.done_gb:.1f}",
            total=f"{seen.total_gb:.1f}",
            progress=seen.share,
        )
    if seen.phase == "downloading":
        return trn(
            "Downloading {model} ({minutes} minute so far)",
            "Downloading {model} ({minutes} minutes so far)",
            model=model,
            minutes=minutes,
            by="minutes",
        )
    if seen.phase == "loading":
        return tr(
            "{model} is downloaded; the service loads it and answers a first question", model=model
        )
    return trn(
        "Waiting for the model service to start ({minutes} minute so far)",
        "Waiting for the model service to start ({minutes} minutes so far)",
        minutes=minutes,
        by="minutes",
    )


def parse_connection(output: str) -> dict[str, Any]:
    """The JSON object the action `connection` prints (`inference connect --format json`):
    `url`, optional `ca_pem`, and `models`, as ids or as objects with an `id`. The object
    may stand on one line among others, or be the whole output.
    """
    candidates = [output.strip(), *(line.strip() for line in output.splitlines())]
    for text in candidates:
        if not text.startswith("{"):
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        if not isinstance(data, dict) or not isinstance(data.get("url"), str):
            continue
        if not str(data["url"]).startswith(("http://", "https://")):
            continue
        models = data.get("models")
        if models is not None and not isinstance(models, list):
            continue
        data["models"] = [
            m if isinstance(m, dict) else {"id": str(m)}
            for m in models or []
            if isinstance(m, (str, dict))
        ]
        if data.get("ca_pem") is not None and not isinstance(data["ca_pem"], str):
            data["ca_pem"] = None
        return data
    raise RuntimeError(
        tr(
            "The action connection did not print the connection data: a JSON object with url, "
            "and optionally ca_pem and models."
        )
    )


# -- what the pages show ---------------------------------------------------------------------


def application(rt: Runtime) -> dict[str, Any] | None:
    """The application of the model service OpsTend runs: the one Zorec uses, else the
    first one installed.
    """
    managed = load(rt)
    docs = [
        d
        for d in rt.store.list("workload")
        if d.get("state") not in ("removed", "draft")
        and d.get("environment") != "sandbox"
        and is_model_service(rt, d)
    ]
    doc = next((d for d in docs if managed and d["id"] == managed.workload), None)
    doc = doc or next(iter(sorted(docs, key=lambda d: d["id"])), None)
    if doc is None:
        return None
    host = rt.store.get("host", doc.get("host_id") or "") or {}
    return {
        "id": doc["id"],
        "name": shown_name(doc.get("name", doc["id"]), doc.get("adapter")),
        "adapter": doc.get("adapter"),
        "state": doc.get("state"),
        "model": (doc.get("settings") or {}).get(MODEL_SETTING)
        or (managed.model if managed and managed.workload == doc["id"] else None),
        "host": doc.get("host_id"),
        "host_name": host.get("name"),
    }


def overview(rt: Runtime) -> dict[str, Any]:
    """The model service as the app shows it. Never the key."""
    managed = load(rt)
    ai = rt.ai
    provider = ai.provider(managed.provider) if managed else None
    starting = json.loads(rt.store.meta(PROGRESS) or "null")
    hosts = [
        {
            "id": h["id"],
            "name": h.get("name", h["id"]),
            "address": h.get("address") or "",
            "gpu": gpu_of(h),
        }
        for h in rt.store.list("host")
        if h.get("platform") == "linux" and "podman" in (h.get("tags") or []) and h.get("address")
    ]
    gateway = gateway_app(rt)
    return {
        "application": application(rt),
        "engines": engines_overview(rt, gateway),
        "gateway": gateway_overview(rt, gateway),
        "managed": managed.model_dump(mode="json") if managed else None,
        "connected": provider is not None,
        "active": provider is not None and ai.active == provider.id,
        "enabled": ai.enabled,
        "starting": i18n.localize(starting) if starting else None,
        "not_installable": str(not_installable(rt)),
        "hosts": sorted(hosts, key=lambda h: h["name"]),
        "release": (adapter(rt, DEFAULT_ADAPTER) or Adapter.model_construct(version="")).version,
    }


async def remember_speed(rt: Runtime) -> None:
    """Keep how fast the model Zorec uses wrote its last answer, for the Inference page;
    at most once a minute."""
    from opstend.zorec.providers import LAST_SPEED

    managed = load(rt)
    said = LAST_SPEED.get(managed.provider) if managed else None
    if said is None:
        return
    before = json.loads(rt.store.meta(SPEED) or "null") or {}
    if before.get("at") and said[2] - float(before["at"]) < 60:
        return
    value = {"model": said[0], "tokens_per_s": said[1], "at": said[2]}
    await rt.write({"op": "meta", "key": SPEED, "value": json.dumps(value)})


def shown_name(name: str, adapter_id: str | None) -> str:
    """An application's name in the reader's language, when it is its catalog adapter's."""
    from opstend.workloads.catalog import builtin_names

    english = builtin_names().get(adapter_id or "")
    return str(i18n.translate(english)) if english and name == english else name


def _checks(doc: dict[str, Any]) -> dict[str, int]:
    tests = doc.get("tests") or []
    return {"ok": sum(1 for t in tests if t.get("ok")), "all": len(tests)}


def engines_overview(rt: Runtime, gateway: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Each engine of the fleet as the Inference page shows it."""
    from opstend.workloads import engines

    speed = json.loads(rt.store.meta(SPEED) or "null") or {}
    wired = {x.get("provider") for x in (gateway or {}).get("wiring") or []}
    out = []
    for w in engines.every(rt):
        host = rt.store.get("host", w.host_id or "") or {}
        found = rt.adapters().get(w.adapter or "")
        where = runs_on(found)
        model = str(w.settings.get(MODEL_SETTING) or "")
        known = entry(model, w.adapter or "") or {}
        gpu = gpu_device(host) if where == "gpu" else {}
        unified = sizing.shares_system_memory(gpu.get("vram_total_mb"), gpu.get("gtt_total_mb"))
        used, total = (
            (gpu.get("gtt_used_mb"), gpu.get("gtt_total_mb"))
            if unified
            else (gpu.get("vram_used_mb"), gpu.get("vram_total_mb"))
        )
        out.append(
            {
                "id": w.id,
                "name": shown_name(w.name, w.adapter),
                "adapter": w.adapter,
                "state": str(w.state),
                "host": w.host_id,
                "host_name": host.get("name", w.host_id),
                "gpu": where == "gpu",
                "gpu_name": gpu.get("name") or "",
                "gpu_memory": {"used_mb": used, "total_mb": total} if total else None,
                "memory_mb": w.resources.memory_mb,
                "model": model,
                "model_name": known.get("name") or model,
                "context": int(w.settings.get(CONTEXT_SETTING) or known.get("context") or 0)
                or None,
                "checks": _checks(w.model_dump(mode="json")),
                "speed": speed.get("tokens_per_s")
                if speed.get("model") in (model, f"local:{model}")
                else None,
                "connected": w.id in wired,
            }
        )
    return out


def gateway_overview(rt: Runtime, doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    host = rt.store.get("host", doc.get("host_id") or "") or {}
    names = {d["id"]: (d.get("name", d["id"]), d.get("adapter")) for d in rt.store.list("workload")}
    return {
        "id": doc["id"],
        "name": shown_name(doc.get("name", doc["id"]), doc.get("adapter")),
        "state": doc.get("state"),
        "host": doc.get("host_id"),
        "host_name": host.get("name", doc.get("host_id")),
        "checks": _checks(doc),
        "engines": [
            shown_name(*names.get(str(x.get("provider")), (str(x.get("provider")), None)))
            for x in doc.get("wiring") or []
            if x.get("slot") == ENGINE_SLOT
        ],
    }


def describe(rt: Runtime) -> str:
    """One sentence for Zorec: which model it uses and where that runs."""
    ai = rt.ai
    return answer_text(ai, load(rt), rt.store)


def answer_text(ai: AISettings, managed: Managed | None, store: Any) -> str:
    from opstend.zorec.settings import status

    active = ai.usable(ai.active)
    if active is None:
        return str(
            tr("Zorec answers with rules; no language model is in use. {reason}",
               reason=status(ai)["reason"])
        )  # fmt: skip
    where = active.url or active.command or ""
    if managed and active.id == managed.provider:
        doc = store.get("workload", managed.workload) or {}
        host = store.get("host", doc.get("host_id") or "") or {}
        return str(
            tr(
                "Zorec uses {model} from the model service OpsTend runs: {app} on {host}, "
                "at {address}. Nothing leaves your network.",
                model=active.model or managed.model,
                app=doc.get("name", managed.workload),
                host=host.get("name", doc.get("host_id") or "?"),
                address=where,
            )
        )
    if active.local:
        return str(
            tr("Zorec uses {model} from {label} at {address}, in your network.",
               model=active.model or "–", label=active.label, address=where)
        )  # fmt: skip
    return str(
        tr(
            "Zorec uses {model} from {label} ({address}), outside your network: names, "
            "states and findings of your systems go there, never secrets.",
            model=active.model or "–",
            label=active.label,
            address=where or active.kind,
        )
    )


# -- the jobs ------------------------------------------------------------------------------


async def _progress(rt: Runtime, job_id: str | None, text: Any, share: float | None) -> None:
    """Say how far the first start is: on the job and for the AI settings."""
    doc = {"text": str(text), "progress": share, "at": time.time(),
           "i18n": i18n.capture({"text": text})}  # fmt: skip
    before = json.loads(rt.store.meta(PROGRESS) or "null") or {}
    if (before.get("text"), before.get("progress")) != (doc["text"], share):
        await rt.write({"op": "meta", "key": PROGRESS, "value": json.dumps(doc)})
    if job_id:
        await rt.engine.progress(job_id, str(text))


async def _done_starting(rt: Runtime) -> None:
    await rt.write({"op": "meta", "key": PROGRESS, "value": "null"})


def _workload(rt: Runtime, workload_id: str) -> dict[str, Any]:
    doc = rt.store.get("workload", workload_id)
    if doc is None or doc.get("state") == "removed":
        raise RuntimeError(tr("The application {id} no longer exists.", id=workload_id))
    return doc


def workload_key(rt: Runtime, workload_id: str) -> str:
    """The key the application was given when it was installed."""
    doc = _workload(rt, workload_id)
    found = rt.adapters().get(doc.get("adapter") or "")
    setting = key_setting(found)[0] if found else None
    secrets = doc.get("secrets") or {}
    where = [t.env for t in setting.targets()] + [setting.name] if setting else [KEY_SETTING]
    secret_id = next((secrets[k] for k in where if secrets.get(k)), None)
    if not secret_id:
        raise RuntimeError(tr("The application has no key that OpsTend could use."))
    return str(rt.vault.reveal(secret_id))


def _api_of(rt: Runtime, doc: dict[str, Any]) -> tuple[str, int, bool]:
    """The service and port of the API of an application, and whether OpsTend reads how far
    its start is in its log.
    """
    found = rt.adapters().get(doc.get("adapter") or "")
    if found is not None and is_engine(found):
        # An engine alone: the first port it publishes answers requests (`engines.listens`).
        published = [(s.name, p.container) for s in found.services for p in s.ports
                     if p.exposure != "internal"]  # fmt: skip
        if published:
            return published[0][0], published[0][1], found.id in LOG_FORMAT
    fit = contract(found) if found else None
    if fit is None or not fit.service:
        raise RuntimeError(tr("This application is not the model service."))
    return fit.service, fit.port, found is not None and found.id in LOG_FORMAT


def is_engine(found: Adapter) -> bool:
    """An adapter of an AI engine alone, which a gateway uses (`provides: [ai-engine]`)."""
    return ENGINE_SLOT in [str(s) for s in found.provides]


async def wait_for_start(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Wait for the first start of a freshly deployed service, then run the application's
    checks. For a service whose log OpsTend reads (the model service of grethel-labs) it
    follows the model download and fails when the service says it failed or the download
    stands still; for any other, it waits for the API port to open and fails when the
    container stops. Either way it fails, in plain words, when the container is gone or
    the start takes longer than allowed.
    """
    from opstend.workloads import manager
    from opstend.workloads.models import Workload

    started = time.monotonic()
    job_id = p.get("job")
    doc = _workload(rt, p["workload"])
    service, port, reads_log = _api_of(rt, doc)
    known = entry(p.get("model") or "", doc.get("adapter") or "") if reads_log else None
    model = known or {
        "id": p.get("model") or "",
        "name": p.get("name") or p.get("model") or doc.get("name", ""),
        "size": 0,
    }
    name = model["name"]
    allowed = float(p.get("patience") or patience(known))
    if rt.demo:
        for part in (25.0, 70.0, 100.0):
            if reads_log:
                size = model_bytes(model) / 1e9
                seen = Start("downloading", size * part / 100, size)
                await _progress(rt, job_id, progress_text(seen, name, 0), part)
            else:
                await _progress(rt, job_id, waiting_text(doc.get("name", ""), port, 0), None)
            await asyncio.sleep(rt.demo_delay)
        doc = i18n.with_text({**doc, "state": "running",
               "tests": [{**t, "ok": True, "detail": ""} for t in doc.get("tests") or []]},
               "message", "")  # fmt: skip
        await rt.write({"op": "put", "kind": "workload", "id": doc["id"], "data": doc})
        await _done_starting(rt)
        return {"seconds": 0}
    w = Workload.model_validate(doc)
    host_id = w.host_id or ""
    machines = getattr(rt.backend, "linux", {})
    if host_id not in machines:
        raise RuntimeError(tr("No managed Linux host for this workload"))
    runner = machines[host_id].runner
    seen_by = first_start.Watch(
        workload=w.name, service=service, port=port, allowed=allowed, reads_log=reads_log,
        model=name,
    )  # fmt: skip

    async def say(text: Any, share: float | None) -> None:
        await _progress(rt, job_id, text, share)

    try:
        await first_start.follow(
            w, runner, seen_by, say, poll=POLL, stall=STALL,
            late=lambda allowed: tr(
                "The model service did not start within {time}. It stays installed; "
                "look at its log on its page, then connect it to Zorec there.",
                time=allowed,
            ),
        )  # fmt: skip
        tests = await manager.smoke_tests(w, runner, vault=rt.vault)
        doc = _workload(rt, p["workload"])
        doc = i18n.with_text({**doc, "tests": tests}, "message", "")
        failed = [t for t in tests if not t["ok"]]
        if not failed:
            host = rt.store.get("host", host_id) or {}
            try:
                await manager.verify_ingress(w, runner, w.bind(host.get("address", "")))
            except manager.IngressError as exc:
                doc = i18n.with_text({**doc, "state": "failed"}, "message", exc.args[0])
                await rt.write({"op": "put", "kind": "workload", "id": doc["id"], "data": doc})
                raise
        doc["state"] = "failed" if failed else "running"
        await rt.write({"op": "put", "kind": "workload", "id": doc["id"], "data": doc})
        if failed:
            raise RuntimeError(manager.checks_failed(failed))
        found = rt.adapters().get(doc.get("adapter") or "")
        if found is not None and is_engine(found):
            from opstend.workloads import engines

            # A gateway installed next is connected to it at once.
            await engines.learn(rt, Workload.model_validate(doc))
    finally:
        await _done_starting(rt)
    return {"seconds": int(time.monotonic() - started)}


waiting_text = first_start.waiting_text


def _demo_connection(doc: dict[str, Any], url: str = "", asked: str = "") -> dict[str, Any]:
    """What the action `connection` prints, for the demo, which runs no containers. A
    gateway offers the model it was asked for (an engine's, as `local:<id>`)."""
    settings = doc.get("settings") or {}
    names = str(settings.get(NAMES_SETTING) or "localhost").split(",")[0].strip()
    chosen = str(settings.get(MODEL_SETTING) or asked.removeprefix("local:"))
    model = entry(chosen, doc.get("adapter") or "") or entry(chosen) or {}
    wanted = asked or model.get("id") or settings.get(MODEL_SETTING) or "model"
    return {
        "api": "openai",
        "url": url or f"https://{names}:9444/v1",
        "ca_pem": None,
        "models": [{"id": wanted, "context_tokens": model.get("context"),
                    "tools": model.get("tools"), "default": True}],
    }  # fmt: skip


async def check(cfg: ProviderConfig, key: str, strict: bool = True) -> dict[str, Any]:
    """A real request: the models the service offers, and one short answer. When no
    model is named, or it is not offered and `strict` is off (a service that names its
    model otherwise than the setting that chose it), the first one it offers is taken and
    written into `cfg`.
    """
    service = OpenAICompatible(cfg, key, transport)
    try:
        # Every model the service has, wherever it runs (a server that does not know the
        # scope lists them all); where each runs decides whether Zorec may send to it.
        listed = await service.catalog(scope="cloud")
        # A model in your network first: it needs no permission to send fleet data out.
        listed = sorted(listed, key=lambda m: m.cls not in (None, "local"))
        offered = [m.id for m in listed]
        cfg.model_classes = {m.id: m.cls for m in listed if m.cls}
        if offered and (not cfg.model or (not strict and cfg.model not in offered)):
            cfg.model = offered[0]
            service = OpenAICompatible(cfg, key, transport)
        if cfg.model not in offered:
            raise RuntimeError(
                tr(
                    "The model service does not offer {model}; it offers {models}.",
                    model=cfg.model or "–",
                    models=", ".join(offered) or "–",
                )
            )
        reply = await service.complete(
            "Reply with exactly: OK", [{"role": "user", "content": "Ping"}], 16
        )
    except ProviderError as exc:
        raise RuntimeError(
            tr("The model service at {address} does not answer as it should: {reason}.",
               address=cfg.url, reason=str(exc))
        ) from None  # fmt: skip
    finally:
        await service.client.aclose()
    if not reply.text.strip():
        raise RuntimeError(
            tr("The model service at {address} answered without any text.", address=cfg.url)
        )
    return {"models": offered, "reply": reply.text.strip()[:40], "seconds": round(reply.seconds, 1)}


def provider_id(ai: AISettings, workload_id: str) -> str:
    """The id of the model source for this application: kept if it exists."""
    base = re.sub(r"[^a-z0-9-]", "-", workload_id.lower())[:40].strip("-") or "inference"
    taken = {p.id for p in ai.providers if p.preset != PRESET or p.id != base}
    return next(
        name for name in (base, *(f"{base[:36]}-{n}" for n in range(2, 99))) if name not in taken
    )


async def connect(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Fetch the connection data (from the action `connection`, or the address given for
    an adapter without it), check the service with a real request and add it as Zorec's
    model source. Returns what was set before, for the way back.
    """
    doc = _workload(rt, p["workload"])
    found = rt.adapters().get(doc.get("adapter") or "")
    fit = contract(found) if found else None
    if fit is None or not fit.ok:
        raise RuntimeError(tr("This application is not the model service."))
    if fit.connection is not None:
        if rt.demo:
            data = _demo_connection(doc, asked=str(p.get("model") or ""))
        else:
            live: Any = rt.backend  # only the live backend runs commands in containers
            action = fit.connection
            output = await live.backup_ops().run_command(doc["id"], action.command, action.service)
            data = parse_connection(output)
    else:
        url = str(p.get("url") or "")
        if not url:
            raise RuntimeError(tr("The model service did not say how to connect to it."))
        data = _demo_connection(doc, url) if rt.demo else {"url": url, "ca_pem": None, "models": []}
    wanted = str(p.get("model") or (doc.get("settings") or {}).get(MODEL_SETTING) or "")
    offered = {str(m.get("id")): m for m in data.get("models") or [] if m.get("id")}
    if offered and wanted not in offered:
        if fit.connection is not None and wanted:
            raise RuntimeError(
                tr("The model service does not offer {model}; it offers {models}.",
                   model=wanted, models=", ".join(offered) or "–")
            )  # fmt: skip
        # A model the service names otherwise than its setting (a file or repository):
        # the one it marks as its default, else its first.
        default = [m for m in offered.values() if m.get("default")]
        wanted = str((default or list(offered.values()))[0]["id"])
    key = workload_key(rt, doc["id"])
    ai = rt.ai
    before = ai.model_copy(deep=True)
    pid = provider_id(ai, doc["id"])
    # Run again after a change of leader: what was set before is without this source.
    before.providers = [x for x in before.providers if x.id != pid]
    if before.active == pid:
        before.active = None
    host = rt.store.get("host", doc.get("host_id") or "") or {}
    said = (offered.get(wanted) or {}).get("context_tokens")
    tokens = context_for(rt, doc, wanted, int(str(said)) if str(said or "").isdigit() else None)
    cfg = ProviderConfig(
        id=pid,
        label=f"{doc.get('name') or fit.adapter.name} · {host.get('name', doc.get('host_id') or '')}".strip(
            " ·"
        ),
        kind=Kind.OPENAI,
        preset=PRESET,
        url=str(data["url"]),
        model=wanted,
        ca_pem=data.get("ca_pem") or None,
        context_tokens=min(tokens, 2_000_000),
        max_reply_tokens=sizing.reply_budget(tokens),
        local=True,
        timeout_s=300,
        secret_id=f"zorec-{pid}",
    )
    checked = {"demo": True} if rt.demo else await check(cfg, key, fit.connection is not None)
    wanted = cfg.model or wanted
    sealed = await asyncio.to_thread(rt.vault.seal, cfg.secret_id or "", key,
                                     label=f"Zorec: {cfg.label}", owner=f"zorec/{pid}")  # fmt: skip
    await rt.write({"op": "put", "kind": "secret", "id": cfg.secret_id, "data": sealed})
    new = ai.model_copy(deep=True)
    new.providers = [*(x for x in new.providers if x.id != pid), cfg]
    previous = load(rt)
    kept = previous if previous and previous.workload == doc["id"] else None
    was_active = kept.previous_active if kept else (before.active if p.get("use", True) else None)
    was_fallback = kept.previous_fallback if kept else before.fallback
    if p.get("use", True):
        # The model Zorec uses now stays as the fallback, as the step says.
        if new.active and new.active != pid:
            new.fallback = new.active
        new.active = pid
        # The demo's service does not really answer: there, Zorec stays as it was.
        new.enabled = new.enabled or not rt.demo
    await rt.save_ai(new)
    await save(
        rt,
        Managed(
            workload=doc["id"],
            provider=pid,
            model=wanted,
            address=cfg.url or "",
            previous_active=was_active,
            previous_fallback=was_fallback,
        ),
    )
    rt.publish({"type": "zorec.settings"})
    return {
        "workload": doc["id"],
        "before": before.model_dump(mode="json"),
        "managed": previous.model_dump(mode="json") if previous else None,
        "provider": pid,
        "checked": checked,
    }


async def follow(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """After the application Zorec uses was built again (an adapter update, a change of
    settings, a restore, a move): read its connection again, as `connect` does after the
    installation, and take over a new address or authority. Nothing happens for any
    other application or one without the action `connection`.
    """
    managed = load(rt)
    wid = str(p.get("workload") or "")
    if managed is None or managed.workload != wid:
        return {}
    doc = _workload(rt, wid)
    found = rt.adapters().get(doc.get("adapter") or "")
    fit = contract(found) if found else None
    if fit is None or fit.connection is None:
        return {}
    if rt.demo:
        data = _demo_connection(doc)
    else:
        live: Any = rt.backend  # only the live backend runs commands in containers
        output = await live.backup_ops().run_command(
            wid, fit.connection.command, fit.connection.service
        )
        data = parse_connection(output)
    ai = rt.ai
    cfg = ai.provider(managed.provider)
    if cfg is None:
        return {}
    offered = [str(m.get("id")) for m in data.get("models") or [] if m.get("id")]
    if offered and cfg.model not in offered:
        raise RuntimeError(
            tr("The model service does not offer {model}; it offers {models}.",
               model=cfg.model or "–", models=", ".join(offered))
        )  # fmt: skip
    url, ca_pem = str(data["url"]), data.get("ca_pem") or None
    if (cfg.url, cfg.ca_pem) == (url, ca_pem):
        return {"changed": False}
    new = ai.model_copy(deep=True)
    new.providers = [
        x.model_copy(update={"url": url, "ca_pem": ca_pem}) if x.id == cfg.id else x
        for x in new.providers
    ]
    await rt.save_ai(new)
    await save(rt, managed.model_copy(update={"address": url}))
    rt.publish({"type": "zorec.settings"})
    rt.audit.record("opstend", "model_service.follow", f"workload/{wid}", detail={"url": url})
    return {"changed": True}


async def forget(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Zorec stops using the service: its model source and the copy of the key go."""
    managed = load(rt)
    ai = rt.ai
    before = ai.model_copy(deep=True)
    pid = managed.provider if managed and managed.workload == p["workload"] else ""
    pid = pid or next(
        (
            x.id
            for x in ai.providers
            if x.preset == PRESET and x.id == provider_id(ai, p["workload"])
        ),
        "",
    )
    new = ai.model_copy(deep=True)
    gone = new.provider(pid)
    if gone is not None:
        new.providers = [x for x in new.providers if x.id != pid]
        if new.fallback == pid:
            new.fallback = None
        if new.active == pid:
            new.active, new.fallback = new.fallback, None
        # Back to what Zorec used before the service, where those sources still exist.
        mine = managed if managed and managed.provider == pid else None
        if mine and mine.previous_active and new.provider(mine.previous_active):
            new.active = mine.previous_active
            fallback = mine.previous_fallback
            new.fallback = (
                fallback if fallback and fallback != new.active and new.provider(fallback) else None
            )
        await rt.save_ai(new)
        if gone.secret_id and rt.store.get("secret", gone.secret_id) is not None:
            await rt.write({"op": "delete", "kind": "secret", "id": gone.secret_id})
    if managed and managed.workload == p["workload"]:
        await save(rt, None)
    rt.publish({"type": "zorec.settings"})
    return {
        "workload": p["workload"],
        "before": before.model_dump(mode="json"),
        "managed": managed.model_dump(mode="json") if managed else None,
        "provider": pid,
    }


async def _restore(rt: Runtime, result: dict[str, Any], key_from: str = "") -> None:
    """Put Zorec's settings back as they were before a step of this module."""
    before = AISettings.model_validate(result["before"])
    now = rt.ai
    kept = {x.secret_id for x in before.providers if x.secret_id}
    for gone in now.providers:
        if gone.secret_id and gone.secret_id not in kept:
            await rt.write({"op": "delete", "kind": "secret", "id": gone.secret_id})
    if key_from:
        for x in before.providers:
            if x.preset == PRESET and x.secret_id and rt.store.get("secret", x.secret_id) is None:
                key = workload_key(rt, key_from)
                sealed = await asyncio.to_thread(rt.vault.seal, x.secret_id, key,
                                                 label=f"Zorec: {x.label}",
                                                 owner=f"zorec/{x.id}")  # fmt: skip
                await rt.write({"op": "put", "kind": "secret", "id": x.secret_id, "data": sealed})
    await rt.save_ai(before)
    previous = result.get("managed")
    await save(rt, Managed.model_validate(previous) if previous else None)
    rt.publish({"type": "zorec.settings"})


async def action(rt: Runtime, name: str, p: dict[str, Any]) -> Any:
    """The jobs of the model service and their checks (called by the action backends)."""
    from opstend import model_replace

    base = name.split(":", 1)[-1]
    if base in model_replace.STEPS:
        return await model_replace.action(rt, name, p)
    if name == "model_service.start":
        return await wait_for_start(rt, p)
    if name == "model_service.connect":
        return await connect(rt, p)
    if name == "model_service.forget":
        return await forget(rt, p)
    if name == "model_service.follow":
        return await follow(rt, p)
    if name == "verify:model_service.start":
        doc = rt.store.get("workload", p["workload"]) or {}
        return doc.get("state") == "running" and all(t.get("ok") for t in doc.get("tests") or [])
    if name == "verify:model_service.connect":
        managed = load(rt)
        return (
            managed is not None
            and managed.workload == p["workload"]
            and rt.ai.provider(managed.provider) is not None
        )
    if name == "verify:model_service.forget":
        managed = load(rt)
        return managed is None or managed.workload != p["workload"]
    if name == "undo:model_service.connect":
        await _restore(rt, p)
        return {}
    if name == "undo:model_service.forget":
        await _restore(rt, p, key_from=p.get("workload", ""))
        return {}
    raise RuntimeError(f"unknown action {name}")
