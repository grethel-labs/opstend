"""Which models of the model table a host can run, with which context, and about how fast.

Pure functions over the model table (`catalog/inference-models.json`) and what a host
reports about itself (`Hardware`). Used to offer models in one step (Settings, Inference)
and to cap the context Zorec is told about (`model_service.connect`).

The rule that matters most: a model never needs more than `SHARE` (85 %) of the memory it
runs in. On the GPU that is the GPU's free memory: VRAM on a card of its own, GTT on a GPU
that shares the system memory. GTT is not counted against a container's memory limit, so
an engine that takes more than there is takes the whole host down, not only itself.

What a model needs is estimated like the model service estimates it (its
`inference/memory.py`): the files (with a draft model and an embedding table), the key and
value cache for every token of the context, and buffers. The table's own `needs.memory_mb`
is the floor. The cache per token comes from the model's architecture (`ARCH`): a model
added to the table needs its entry here, or it is sized with a large guess (`UNKNOWN`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from opstend.i18n import tr

SHARE = 0.85  # of the free memory a model may need
MIB = 2**20
GIB = 2**30
# Context windows offered, in tokens; the table's own value is offered too.
STEPS = (4096, 8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576)
# Chosen at most, at installation: long enough for Zorec's work, without reserving memory
# for a window nobody fills. On the CPU a model reads some 40 tokens a second, so a longer
# window than this would take minutes to fill.
WANTED = {"gpu": 262144, "cpu": 32768}
UNIFIED_BELOW_MB = 4096  # VRAM below this: the GPU shares the system memory (an APU)
# An APU can be given more memory of its own by its firmware (4 GiB and up). It still
# shares the system memory when the driver reports this many times as much shared (GTT)
# as its own. A graphics card is offered half of the RAM as GTT too, so "more" is not
# enough to tell them apart.
UNIFIED_GTT_TIMES = 4
REPLY_MIN = 4096  # tokens a reply may take at least
REPLY_MAX = 16384


@dataclass(frozen=True)
class Arch:
    """What a model keeps per token of its context."""

    layers: int  # layers with a key and value cache (full attention)
    width: int  # key (= value) width of one such layer: KV heads times head size
    extra: int = 0  # a further key row per layer (Qwen4's indexer)


# From the models' configurations (Hugging Face `config.json`): Qwen3 0.6B has 28 layers
# with 8 KV heads of 128; Qwen3.5 4B and Qwen3.6 35B-A3B attend fully in one layer of four
# (8 of 32, and 10 of 40 plus the MTP draft layer), with 4 and 2 KV heads of 256; Qwen4
# 35B-A3B as the model service's own estimate counts it.
ARCH = {
    "qwen3-0.6b": Arch(28, 1024),
    "qwen3.5-4b": Arch(8, 1024),
    "qwen3.6-35b-a3b": Arch(11, 512),
    "qwen4-35b-a3b": Arch(10, 512, 256),
    "qwen4-35b-a3b-q8-ple": Arch(10, 512, 256),
}
UNKNOWN = Arch(64, 1024)  # a model not listed: more than any listed one needs

# Bytes per block of values for each cache type (llama.cpp's ggml types).
CACHE = {
    "f32": (1, 4),
    "f16": (1, 2),
    "bf16": (1, 2),
    "q8_0": (32, 34),
    "q5_0": (32, 22),
    "q5_1": (32, 24),
    "q4_0": (32, 18),
    "q4_1": (32, 20),
    "iq4_nl": (32, 18),
}

# Tokens a second the model writes, as measured: on a GPU that shares the system memory
# (Radeon 8060S; the model service's docs and the live test of OpsTend 1.33), and on the
# CPU (Qwen3.5 4B with 4 threads in the model service's CI; Qwen3 0.6B through OpsTend on
# a lab VM with 4 cores). A CPU with more cores is faster up to about 8; fewer are not
# counted down, since writing is bound by memory more than by cores. Another GPU is not
# guessed.
SPEED: dict[tuple[str, str], float] = {
    ("gpu", "qwen3.6-35b-a3b"): 91,
    ("gpu", "qwen4-35b-a3b"): 46,
    ("cpu", "qwen3.5-4b"): 7.5,
    ("cpu", "qwen3-0.6b"): 60,
}


def shares_system_memory(vram_total_mb: int | None, gtt_total_mb: int | None) -> bool:
    """Whether a GPU with this much memory of its own (VRAM) and this much shared (GTT),
    as its driver says, runs a model in the system memory. Yes when the VRAM is not
    known or small, or when the shared memory is several times the GPU's own."""
    if vram_total_mb is None or vram_total_mb < UNIFIED_BELOW_MB:
        return True
    return gtt_total_mb is not None and gtt_total_mb >= UNIFIED_GTT_TIMES * vram_total_mb


@dataclass(frozen=True)
class Hardware:
    """What a host has free for a model, as it reports it. None: not known."""

    ram_free_mb: int
    cpus: float
    gpu: str = "no"  # yes | unknown | no, see `model_service.gpu_of`
    gpu_name: str = ""
    vram_total_mb: int | None = None
    vram_used_mb: int | None = None
    gtt_total_mb: int | None = None
    gtt_used_mb: int | None = None
    disk_free_gb: int | None = None

    @property
    def unified(self) -> bool:
        """The GPU uses the system memory (or how much it has is not known)."""
        return shares_system_memory(self.vram_total_mb, self.gtt_total_mb)

    def gpu_free_mb(self) -> int | None:
        """The memory free for a model on the GPU; None without a GPU. A GPU that
        shares the system memory has what its GTT has free and the system has free."""
        if self.gpu == "no":
            return None
        if not self.unified:
            return max(0, (self.vram_total_mb or 0) - (self.vram_used_mb or 0))
        if self.gtt_total_mb is None:
            return self.ram_free_mb
        return max(0, min(self.gtt_total_mb - (self.gtt_used_mb or 0), self.ram_free_mb))


@dataclass
class Sized:
    """One model on one kind of processor of a host."""

    model: str
    where: str  # gpu | cpu
    fits: bool
    context: int  # tokens, the largest that fits up to `WANTED`
    need_mb: int  # at that context
    budget_mb: int  # SHARE of the free memory it runs in
    speed: int | None  # tokens a second it writes, about; None when not known
    purpose: str = "chat"
    reasons: list[str] = field(default_factory=list)


def _row(width: int, kind: str) -> int:
    block, size = CACHE.get(str(kind).lower(), (1, 2))
    return math.ceil(width / block) * size


def arch_of(model: dict[str, Any]) -> Arch:
    """By the model's id, else by the model whose memory it shares (`memory_profile`: a
    finetune of the same architecture), else a large guess."""
    return ARCH.get(str(model.get("id"))) or ARCH.get(str(model.get("memory_profile")), UNKNOWN)


def kv_per_token(model: dict[str, Any]) -> int:
    """Bytes of key and value cache per token of context."""
    arch = arch_of(model)
    options = model.get("options") or {}
    k = options.get("cache-type-k", "f16")
    v = options.get("cache-type-v", "f16")
    extra = _row(arch.extra, k) if arch.extra else 0
    return arch.layers * (_row(arch.width, k) + _row(arch.width, v) + extra)


def files_bytes(model: dict[str, Any], draft: bool = True) -> int:
    """The model's files: weights, draft (unless a profile goes without), projector and
    the artifacts it uses."""
    companions = [model.get("draft") if draft else None, model.get("projector"),
                  *model.get("artifacts", [])]  # fmt: skip
    return int(model.get("size") or 0) + sum(
        int(item.get("size") or 0) for item in companions if item and item.get("enabled", True)
    )


def need_mb(model: dict[str, Any], context: int, where: str, draft: bool = True) -> int:
    """Memory (MiB) the model needs with this context: its files, the cache, and the
    buffers the engine keeps for reading a prompt; never less than the table says."""
    options = model.get("options") or {}
    ubatch = int(options.get("ubatch-size") or 512)
    big = where == "gpu"
    compute = (2 * GIB if big else 256 * MIB) + context * ubatch * 4
    overhead = GIB if big else 256 * MIB
    # The draft head keeps a cache of its own, as long as the main one (one layer).
    per_token = kv_per_token(model)
    if draft and model.get("draft"):
        per_token += per_token // max(1, arch_of(model).layers)
    cache = per_token * context
    total = files_bytes(model, draft) + cache + compute + overhead
    floor = int((model.get("needs") or {}).get("memory_mb") or 0)
    return max(floor, math.ceil(total / MIB))


def contexts(model: dict[str, Any], ceiling: int | None = None) -> list[int]:
    """The windows a model can be given, smallest first: its table value up to its most."""
    least = int(model.get("context") or 4096)
    most = int(model.get("context_max") or least)
    if ceiling is not None:
        most = min(most, max(least, ceiling))
    return sorted({least, *(c for c in STEPS if least < c <= most)})


def budget_mb(hw: Hardware, where: str) -> int | None:
    free = hw.gpu_free_mb() if where == "gpu" else hw.ram_free_mb
    return None if free is None else int(free * SHARE)


def largest_context(model: dict[str, Any], hw: Hardware, where: str) -> int | None:
    """The longest window the model fits with on this host, or None when not even its
    shortest does. Caps what an engine says it serves."""
    room = budget_mb(hw, where)
    if room is None:
        return None
    fitting = [c for c in contexts(model) if need_mb(model, c, where) <= room]
    return fitting[-1] if fitting else None


def speed(model_id: str, hw: Hardware, where: str) -> int | None:
    measured = SPEED.get((where, model_id))
    if measured is None:
        return None
    if where == "cpu":
        return max(1, round(measured * min(max(hw.cpus, 4.0), 8.0) / 4))
    # Measured on a GPU that shares the system memory; another kind is not guessed.
    return round(measured) if hw.unified and hw.gpu == "yes" else None


def size(model: dict[str, Any], hw: Hardware, where: str) -> Sized:
    """Whether the model fits on this host's GPU or CPU, with the longest window up to
    `WANTED` that fits, and why not."""
    model_id = str(model.get("id"))
    least = contexts(model)[0]
    room = budget_mb(hw, where)
    reasons: list[str] = []
    context = least
    if room is None:
        reasons.append(str(tr("This host has no GPU that OpsTend can use.")))
        need = need_mb(model, least, where)
    else:
        fitting = [c for c in contexts(model, WANTED[where]) if need_mb(model, c, where) <= room]
        context = fitting[-1] if fitting else least
        need = need_mb(model, context, where)
        if not fitting:
            reasons.append(
                str(
                    tr(
                        "It needs {need} MB of memory on the GPU; 85 % of what is free there "
                        "is {room} MB.",
                        need=need,
                        room=room,
                    )
                    if where == "gpu"
                    else tr(
                        "It needs {need} MB of memory; 85 % of what is free on the host is "
                        "{room} MB.",
                        need=need,
                        room=room,
                    )
                )
            )
    download = math.ceil(files_bytes(model) / 1e9) + 2
    if hw.disk_free_gb is not None and hw.disk_free_gb < download:
        reasons.append(
            str(
                tr(
                    "It needs {need} GB on the disk for its files; {free} GB are free.",
                    need=download,
                    free=hw.disk_free_gb,
                )
            )
        )
    return Sized(
        model=model_id,
        where=where,
        fits=not reasons,
        context=context,
        need_mb=need,
        budget_mb=room or 0,
        speed=speed(model_id, hw, where),
        purpose=str(model.get("purpose") or "chat"),
        reasons=reasons,
    )


def offer(models: list[dict[str, Any]], hw: Hardware) -> list[Sized]:
    """Every model on the GPU, and the ones that need none on the CPU as well."""
    out: list[Sized] = []
    for model in models:
        out.append(size(model, hw, "gpu"))
        if not (model.get("needs") or {}).get("gpu"):
            out.append(size(model, hw, "cpu"))
    return out


def best(found: list[Sized]) -> Sized | None:
    """The one chosen first: the largest model that fits and is meant for work, on the
    GPU before the CPU."""
    usable = [s for s in found if s.fits and s.purpose != "test"]
    return max(usable, key=lambda s: (s.where == "gpu", s.need_mb), default=None)


def reply_budget(context: int) -> int:
    """Tokens a reply may take: an eighth of the window, at least `REPLY_MIN`."""
    return max(REPLY_MIN, min(REPLY_MAX, context // 8))
