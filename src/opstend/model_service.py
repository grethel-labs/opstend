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
import functools
import json
import math
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import BaseModel

from opstend import i18n
from opstend.i18n import tr
from opstend.workloads.catalog import CATALOG_DIR, Adapter, Setting
from opstend.zorec.providers import Kind, OpenAICompatible, ProviderConfig, ProviderError
from opstend.zorec.settings import AISettings

if TYPE_CHECKING:
    from opstend.runtime import Runtime

SLOT = "ai-model"
CONFIG = "model-service.managed"  # store meta: the application Zorec's model source is
PROGRESS = "model-service.progress"  # store meta: how far the first start is
ADAPTERS = ("inference", "inference-vulkan")
SERVICE = "api"
KEY_SETTING = "api_key"
CONNECTION = "connection"  # the adapter's action that prints the connection data
PRESET = "inference"  # how a model source made by this module is marked
TABLE = CATALOG_DIR / "inference-models.json"
MARGIN_MB = 512  # reserved beyond what the model table says the model needs
MIN_RATE = 1_000_000  # bytes per second the first start is given at least
BASE_PATIENCE = 1800.0  # for pulling the image, loading the model and the first answer
STALL = 1800.0  # a download that does not move for this long has failed
POLL = 15.0
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")

# Set by tests: every client then talks to this instead of the network.
transport: httpx.AsyncBaseTransport | None = None


class Managed(BaseModel):
    """Which application Zorec's model source is (store meta `CONFIG`)."""

    workload: str
    provider: str
    model: str
    address: str = ""


def load(rt: Runtime) -> Managed | None:
    return managed_in(rt.store)


def managed_in(store: Any) -> Managed | None:
    raw = store.meta(CONFIG)
    return Managed.model_validate_json(raw) if raw and raw != "null" else None


async def save(rt: Runtime, managed: Managed | None) -> None:
    value = managed.model_dump_json() if managed else "null"
    await rt.write({"op": "meta", "key": CONFIG, "value": value})


# -- the model table --------------------------------------------------------------------


@functools.cache
def table() -> tuple[dict[str, Any], ...]:
    """The models of the vendored release, as the service knows them."""
    return tuple(json.loads(TABLE.read_text())["models"])


def entry(model_id: str) -> dict[str, Any] | None:
    return next((m for m in table() if m["id"] == model_id), None)


def model_setting(found: Adapter) -> Setting | None:
    return next((s for s in found.settings if s.name == "model"), None)


def patience(model: dict[str, Any]) -> float:
    """How long the first start may take: the download at 1 MB/s, plus half an hour."""
    return BASE_PATIENCE + int(model.get("size") or 0) / MIN_RATE


def waiting_time(seconds: float) -> str:
    minutes = math.ceil(seconds / 60)
    if minutes < 120:
        return tr("{minutes} minutes", minutes=minutes)
    return tr("{hours} hours", hours=math.ceil(minutes / 60))


def gigabytes(size: int) -> str:
    return f"{size / 1e9:.1f} GB"


# -- what a host can run ------------------------------------------------------------------


def gpu_of(host: dict[str, Any]) -> str:
    """`yes`: the host reports a render node of an AMD or Intel GPU, whose Vulkan driver
    (Mesa) the GPU image brings. `unknown`: a render node OpsTend cannot place. `no`: none.
    """
    nodes = [d for d in host.get("devices") or [] if d.get("kind") == "gpu"]
    if not nodes:
        return "no"
    named = " ".join(str(d.get("name") or "") for d in nodes).lower()
    return "yes" if re.search(r"\b(amd|ati|radeon|intel)\b", named) else "unknown"


def adapter(rt: Runtime, adapter_id: str) -> Adapter | None:
    return rt.adapters().get(adapter_id) if adapter_id in ADAPTERS else None


def pinned(found: Adapter | None) -> bool:
    """Whether every image is named by its digest: a system service runs only from an
    image OpsTend can identify exactly.
    """
    return found is not None and all(s.image and DIGEST.search(s.image) for s in found.services)


def not_installable(rt: Runtime) -> str:
    """Why OpsTend cannot run the service here, or ""."""
    found = [adapter(rt, a) for a in ADAPTERS]
    if not any(found):
        return tr("This version of OpsTend has no adapter for the model service.")
    if not all(pinned(f) for f in found if f) and not rt.demo:
        return tr(
            "This version of OpsTend names no image of the model service by its digest, so it "
            "does not run it. Run the service yourself and add it as a model server in your "
            "network."
        )
    return ""


def _others(rt: Runtime, but: str = "") -> list[Any]:
    from opstend.workloads.models import Workload

    return [
        Workload.model_validate(d)
        for d in rt.store.list("workload")
        if d.get("state") != "removed" and d["id"] != but
    ]


def room(rt: Runtime, host_doc: dict[str, Any]) -> tuple[float, int]:
    """Free CPUs and memory (MB) of a host, counted as placement counts them."""
    from opstend.core.models import Host
    from opstend.workloads.models import Resources, Workload
    from opstend.workloads.plan import candidates, reservations

    probe = Workload(id="model-probe", name="", resources=Resources(cpus=0, memory_mb=0))
    found = candidates(probe, [Host.model_validate(host_doc)], [], reservations(_others(rt)))
    return (found[0].free_cpu, found[0].free_memory_mb) if found else (0.0, 0)


def resources(found: Adapter, model: dict[str, Any], free_cpu: float) -> Any:
    """What the application reserves: the memory the chosen model needs (the adapter's
    own figure fits only its default model), and the adapter's CPUs, or fewer on a smaller
    host - CPU time is shared, memory is not.
    """
    from opstend.workloads.models import Resources

    return Resources(
        cpus=min(found.resources.cpus, max(1.0, float(math.floor(free_cpu)))),
        memory_mb=int(model["needs"]["memory_mb"]) + MARGIN_MB,
        storage_gb=max(found.resources.storage_gb, math.ceil(int(model["size"]) / 1e9) + 2),
    )


def free_id(rt: Runtime) -> str:
    taken = {d["id"] for d in rt.store.list("workload") if d.get("state") != "removed"}
    return next(
        name
        for name in (f"inference-{n}" if n else "inference" for n in range(100))
        if name not in taken
    )


def candidate(
    rt: Runtime, host_doc: dict[str, Any], found: Adapter, model: dict[str, Any], wid: str = ""
) -> tuple[Any, list[str]]:
    """The application as it would be built for this host, and why it does not fit there
    (empty when it does): placement's own reasons, the same as at installation.
    """
    from opstend.core.models import Host
    from opstend.workloads.plan import candidates, reservations

    wid = wid or free_id(rt)
    free_cpu, _ = room(rt, host_doc)
    placeholders = {s.name: f"preview-{s.name}" for s in found.settings if s.type == "secret"}
    w = found.instantiate(
        wid, found.name, {"model": model["id"], "names": host_doc.get("address") or "x"},
        placeholders,
    )  # fmt: skip
    w.resources = resources(found, model, free_cpu)
    others = _others(rt, wid)
    host = Host.model_validate(host_doc)
    ranked = candidates(w, [host], [], reservations(others), found.architectures, others)
    return w, ([] if ranked and ranked[0].fits else (ranked[0].reasons if ranked else []))


def choices(rt: Runtime, host_doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Every model of the table on every image that offers it, for one host: whether it
    fits, why not, and which one is chosen first (the largest that fits and is meant
    for work; a GPU only when the host reports one OpsTend knows a driver for).
    """
    gpu = gpu_of(host_doc)
    _, free_mem = room(rt, host_doc)
    out: list[dict[str, Any]] = []
    for adapter_id in ADAPTERS:
        found = adapter(rt, adapter_id)
        setting = model_setting(found) if found else None
        if found is None or setting is None:
            continue
        on_gpu = any(d.kind == "gpu" for d in found.devices)
        for model in table():
            if model["id"] not in setting.options:
                continue
            w, reasons = candidate(rt, host_doc, found, model)
            notes = []
            if on_gpu and gpu == "unknown":
                notes.append(
                    tr(
                        "Only if this machine has a GPU with an OpenGL/Vulkan driver (AMD or "
                        "Intel through Mesa); OpsTend cannot tell."
                    )
                )
            if model.get("purpose") == "test":
                notes.append(
                    tr("For trying the installation: small and quick, not meant for work.")
                )
            out.append(
                {
                    "adapter": adapter_id,
                    "model": model["id"],
                    "name": model["name"],
                    "purpose": model.get("purpose") or "chat",
                    "gpu": on_gpu,
                    "size": int(model["size"]),
                    "needs_memory_mb": int(model["needs"]["memory_mb"]),
                    "memory_mb": w.resources.memory_mb,
                    "cpus": w.resources.cpus,
                    "free_memory_mb": free_mem,
                    "context": model.get("context"),
                    "tools": bool(model.get("tools")),
                    "fits": not reasons,
                    "reasons": [str(r) for r in reasons],
                    "notes": [str(n) for n in notes],
                    "wait": str(waiting_time(patience(model))),
                    "preselected": False,
                }
            )
    usable = [
        c for c in out if c["fits"] and c["purpose"] != "test" and (not c["gpu"] or gpu == "yes")
    ]
    if usable:
        best = max(usable, key=lambda c: (c["needs_memory_mb"], c["gpu"]))
        best["preselected"] = True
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
_SERVING = re.compile(r"^serving (.+) on port (\d+)$")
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
        return tr("Downloading {model} ({minutes} minutes so far)", model=model, minutes=minutes)
    if seen.phase == "loading":
        return tr(
            "{model} is downloaded; the service loads it and answers a first question", model=model
        )
    return tr("Waiting for the model service to start ({minutes} minutes so far)", minutes=minutes)


def parse_connection(output: str) -> dict[str, Any]:
    """The JSON object `inference connect --format json` prints, from the command's output."""
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("url"):
                return data
    raise RuntimeError(tr("The model service did not say how to connect to it."))


# -- what the pages show ---------------------------------------------------------------------


def application(rt: Runtime) -> dict[str, Any] | None:
    """The application of the model service OpsTend runs: the one Zorec uses, else the
    first one installed.
    """
    managed = load(rt)
    docs = [
        d
        for d in rt.store.list("workload")
        if d.get("adapter") in ADAPTERS and d.get("state") != "removed"
    ]
    doc = next((d for d in docs if managed and d["id"] == managed.workload), None)
    doc = doc or next(iter(sorted(docs, key=lambda d: d["id"])), None)
    if doc is None:
        return None
    host = rt.store.get("host", doc.get("host_id") or "") or {}
    return {
        "id": doc["id"],
        "name": doc.get("name", doc["id"]),
        "adapter": doc.get("adapter"),
        "state": doc.get("state"),
        "model": (doc.get("settings") or {}).get("model"),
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
    return {
        "application": application(rt),
        "managed": managed.model_dump(mode="json") if managed else None,
        "connected": provider is not None,
        "active": provider is not None and ai.active == provider.id,
        "enabled": ai.enabled,
        "starting": i18n.localize(starting) if starting else None,
        "not_installable": str(not_installable(rt)),
        "hosts": sorted(hosts, key=lambda h: h["name"]),
        "release": next((a.version for a in map(lambda x: adapter(rt, x), ADAPTERS) if a), ""),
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
    setting = next((s for s in found.settings if s.name == KEY_SETTING), None) if found else None
    secret_id = (doc.get("secrets") or {}).get((setting.env if setting else "") or KEY_SETTING)
    if not secret_id:
        raise RuntimeError(tr("The application has no key that OpsTend could use."))
    return str(rt.vault.reveal(secret_id))


async def _log(runner: Any, container: str) -> tuple[bool | None, str]:
    """(running, the last lines of its log); running is None when it does not exist."""
    state = await runner.run(
        ["podman", "inspect", "--format", "{{.State.Running}}", container],
        check=False,
        timeout=30,
    )
    if state.code != 0:
        return None, ""
    logs = await runner.run(["podman", "logs", "--tail", "60", container], check=False, timeout=30)
    return state.stdout.strip() == "true", f"{logs.stdout}\n{logs.stderr}"


async def wait_for_start(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Wait for the first start of a freshly deployed service: the model download, then
    its first answer; then the application's checks. Fails, in plain words, when the
    service says it failed, its container is gone, the download stands still or the
    start takes longer than the size of the model allows.
    """
    from opstend.workloads import manager
    from opstend.workloads.models import Workload

    started = time.monotonic()
    job_id = p.get("job")
    model = entry(p["model"]) or {"id": p["model"], "name": p["model"], "size": 0}
    name = model["name"]
    allowed = float(p.get("patience") or patience(model))
    doc = _workload(rt, p["workload"])
    if rt.demo:
        for share in (25.0, 70.0, 100.0):
            seen = Start("downloading", model["size"] / 1e9 * share / 100, model["size"] / 1e9)
            await _progress(rt, job_id, progress_text(seen, name, 0), share)
            await asyncio.sleep(rt.demo_delay)
        doc = {**doc, "state": "running", "message": "",
               "tests": [{**t, "ok": True, "detail": ""} for t in doc.get("tests") or []]}  # fmt: skip
        await rt.write({"op": "put", "kind": "workload", "id": doc["id"], "data": doc})
        await _done_starting(rt)
        return {"seconds": 0}
    w = Workload.model_validate(doc)
    host_id = w.host_id or ""
    machines = getattr(rt.backend, "linux", {})
    if host_id not in machines:
        raise RuntimeError(tr("No managed Linux host for this workload"))
    runner = machines[host_id].runner
    container = w.container(SERVICE)
    moved_at, last_done = time.monotonic(), -1.0
    try:
        while True:
            waited = time.monotonic() - started
            running, log = await _log(runner, container)
            if running is None:
                raise RuntimeError(
                    tr("The container of {workload} is gone; deploy it again.", workload=w.name)
                )
            seen = read_log(log)
            if seen.phase == "failed":
                raise RuntimeError(
                    tr("The model service did not start: {reason}", reason=seen.reason)
                )
            if seen.phase == "serving" and running:
                break
            if seen.done_gb is not None and seen.done_gb > last_done:
                moved_at, last_done = time.monotonic(), seen.done_gb
            if seen.phase == "downloading" and time.monotonic() - moved_at > STALL:
                raise RuntimeError(
                    tr(
                        "The download of {model} has not moved for {minutes} minutes. Check "
                        "that the host reaches huggingface.co; the application stays "
                        "installed, and its next start goes on from what is there.",
                        model=name,
                        minutes=int(STALL // 60),
                    )
                )
            if waited > allowed:
                raise RuntimeError(
                    tr(
                        "The model service did not start within {time}. It stays installed; "
                        "look at its log on its page, then connect it to Zorec there.",
                        time=waiting_time(allowed),
                    )
                )
            await _progress(rt, job_id, progress_text(seen, name, int(waited // 60)), seen.share)
            await asyncio.sleep(POLL)
        tests = await manager.smoke_tests(w, runner)
        doc = _workload(rt, p["workload"])
        doc = {**doc, "tests": tests, "message": ""}
        failed = [t for t in tests if not t["ok"]]
        doc["state"] = "failed" if failed else "running"
        await rt.write({"op": "put", "kind": "workload", "id": doc["id"], "data": doc})
        if failed:
            raise RuntimeError(tr("{count} check(s) failed", count=len(failed)))
    finally:
        await _done_starting(rt)
    return {"seconds": int(time.monotonic() - started)}


def _demo_connection(doc: dict[str, Any]) -> dict[str, Any]:
    """What `inference connect` prints, for the demo, which runs no containers."""
    names = str((doc.get("settings") or {}).get("names") or "localhost").split(",")[0].strip()
    model = entry(str((doc.get("settings") or {}).get("model"))) or {}
    return {
        "api": "openai",
        "url": f"https://{names}:9444/v1",
        "ca_pem": None,
        "models": [{"id": model.get("id"), "context_tokens": model.get("context"),
                    "tools": model.get("tools"), "default": True}],
    }  # fmt: skip


async def check(cfg: ProviderConfig, key: str) -> dict[str, Any]:
    """A real request: the models the service offers, and one short answer."""
    service = OpenAICompatible(cfg, key, transport)
    try:
        offered = await service.models()
        if cfg.model not in offered:
            raise RuntimeError(
                tr(
                    "The model service does not offer {model}; it offers {models}.",
                    model=cfg.model,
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
    """Fetch the connection data, check the service with a real request and add it as
    Zorec's model source. Returns what was set before, for the way back.
    """
    doc = _workload(rt, p["workload"])
    found = rt.adapters().get(doc.get("adapter") or "")
    if found is None or doc.get("adapter") not in ADAPTERS:
        raise RuntimeError(tr("This application is not the model service."))
    action = next((a for a in found.actions if a.id == CONNECTION), None)
    if action is None:
        raise RuntimeError(tr("The model service did not say how to connect to it."))
    if rt.demo:
        data = _demo_connection(doc)
    else:
        live: Any = rt.backend  # only the live backend runs commands in containers
        output = await live.backup_ops().run_command(doc["id"], action.command, action.service)
        data = parse_connection(output)
    wanted = str(p.get("model") or (doc.get("settings") or {}).get("model") or "")
    offered = {str(m.get("id")): m for m in data.get("models") or []}
    if wanted not in offered:
        raise RuntimeError(
            tr("The model service does not offer {model}; it offers {models}.",
               model=wanted, models=", ".join(offered) or "–")
        )  # fmt: skip
    key = workload_key(rt, doc["id"])
    ai = rt.ai
    before = ai.model_copy(deep=True)
    pid = provider_id(ai, doc["id"])
    # Run again after a change of leader: what was set before is without this source.
    before.providers = [x for x in before.providers if x.id != pid]
    if before.active == pid:
        before.active = None
    host = rt.store.get("host", doc.get("host_id") or "") or {}
    cfg = ProviderConfig(
        id=pid,
        label=f"{found.name} · {host.get('name', doc.get('host_id') or '')}".strip(" ·"),
        kind=Kind.OPENAI,
        preset=PRESET,
        url=str(data["url"]),
        model=wanted,
        ca_pem=data.get("ca_pem") or None,
        context_tokens=max(1024, int(offered[wanted].get("context_tokens") or 8192)),
        local=True,
        timeout_s=300,
        secret_id=f"zorec-{pid}",
    )
    checked = {"demo": True} if rt.demo else await check(cfg, key)
    sealed = rt.vault.inside(cfg.secret_id or "", key, label=f"Zorec: {cfg.label}",
                             owner=f"zorec/{pid}")  # fmt: skip
    await rt.write({"op": "put", "kind": "secret", "id": cfg.secret_id, "data": sealed})
    new = ai.model_copy(deep=True)
    new.providers = [*(x for x in new.providers if x.id != pid), cfg]
    if p.get("use", True):
        if new.active and new.active != pid and not new.fallback:
            new.fallback = new.active
        new.active = pid
        # The demo's service does not really answer: there, Zorec stays as it was.
        new.enabled = new.enabled or not rt.demo
    await rt.save_ai(new)
    previous = load(rt)
    await save(rt, Managed(workload=doc["id"], provider=pid, model=wanted, address=cfg.url or ""))
    rt.publish({"type": "zorec.settings"})
    return {
        "workload": doc["id"],
        "before": before.model_dump(mode="json"),
        "managed": previous.model_dump(mode="json") if previous else None,
        "provider": pid,
        "checked": checked,
    }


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
                sealed = rt.vault.inside(x.secret_id, key, label=f"Zorec: {x.label}",
                                         owner=f"zorec/{x.id}")  # fmt: skip
                await rt.write({"op": "put", "kind": "secret", "id": x.secret_id, "data": sealed})
    await rt.save_ai(before)
    previous = result.get("managed")
    await save(rt, Managed.model_validate(previous) if previous else None)
    rt.publish({"type": "zorec.settings"})


async def action(rt: Runtime, name: str, p: dict[str, Any]) -> Any:
    """The jobs of the model service and their checks (called by the action backends)."""
    if name == "model_service.start":
        return await wait_for_start(rt, p)
    if name == "model_service.connect":
        return await connect(rt, p)
    if name == "model_service.forget":
        return await forget(rt, p)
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
