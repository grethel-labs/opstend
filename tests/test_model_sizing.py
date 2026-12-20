"""Which models a host can run, with which context and about how fast (issue 278).

The rule that matters most: a model on a GPU never needs more than 85 % of the memory
the GPU has free. On a machine whose GPU shares the system memory (GTT), that memory is
not counted against a container's limit, so an oversized model takes the whole host down.
"""

import pytest

from opstend import model_service as ms
from opstend import model_sizing as sizing
from opstend.workloads.catalog import load_builtin

GIB = 1024  # MiB

# The controller of the live test: Radeon 8060S, 64 GiB GTT usable, 128 GiB RAM.
CONTROLLER = sizing.Hardware(
    ram_free_mb=120 * GIB,
    cpus=32,
    gpu="yes",
    gpu_name="AMD Radeon 8060S",
    vram_total_mb=512,
    vram_used_mb=100,
    gtt_total_mb=64 * GIB,
    gtt_used_mb=1 * GIB,
    disk_free_gb=400,
)
CPU_16 = sizing.Hardware(ram_free_mb=14 * GIB, cpus=8, disk_free_gb=100)
VRAM_8 = sizing.Hardware(
    ram_free_mb=28 * GIB,
    cpus=12,
    gpu="yes",
    gpu_name="AMD Radeon RX 7600",
    vram_total_mb=8 * GIB,
    vram_used_mb=300,
    gtt_total_mb=16 * GIB,
    gtt_used_mb=50,
    disk_free_gb=200,
)


def _table():
    return {m["id"]: m for m in ms.table("inference-engine")}


def _offered(hw):
    return {(s.where, s.model): s for s in sizing.offer(list(_table().values()), hw)}


@pytest.mark.parametrize("hw", [CONTROLLER, CPU_16, VRAM_8], ids=["controller", "cpu16", "vram8"])
def test_no_gpu_model_ever_needs_more_than_85_percent_of_the_free_gpu_memory(hw):
    for sized in sizing.offer(list(_table().values()), hw):
        if not sized.fits:
            continue
        if sized.where == "gpu":
            free = hw.gpu_free_mb()
            assert free is not None
            assert sized.need_mb <= 0.85 * free, sized
        else:
            assert sized.need_mb <= 0.85 * hw.ram_free_mb, sized
        # The need covers weights (with draft and embedding table), cache and buffers.
        model = _table()[sized.model]
        assert (
            sized.need_mb * 2**20
            >= ms.model_bytes(model) + sizing.kv_per_token(model) * sized.context
        )


def test_the_controller_gets_the_big_models_on_its_gpu_with_a_long_context():
    found = _offered(CONTROLLER)
    qwen4 = found[("gpu", "qwen4-35b-a3b")]
    assert qwen4.fits and qwen4.context >= 262144
    assert found[("gpu", "qwen3.6-35b-a3b")].fits
    assert qwen4.speed is not None and qwen4.speed > 20
    # The GPU of the controller shares the system memory: it is what counts.
    assert CONTROLLER.unified and CONTROLLER.gpu_free_mb() == 63 * GIB
    best = sizing.best(sizing.offer(list(_table().values()), CONTROLLER))
    assert best is not None and best.where == "gpu" and best.model.startswith("qwen")
    assert _table()[best.model]["purpose"] != "test"


def test_a_host_without_a_gpu_gets_only_cpu_models_that_fit_its_memory():
    found = _offered(CPU_16)
    assert not any(s.fits for (where, _), s in found.items() if where == "gpu")
    gpu = found[("gpu", "qwen4-35b-a3b")]
    assert "GPU" in gpu.reasons[0]
    four = found[("cpu", "qwen3.5-4b")]
    assert four.fits and four.context >= 32768
    assert found[("cpu", "qwen3-0.6b")].fits
    best = sizing.best(sizing.offer(list(_table().values()), CPU_16))
    assert best is not None and best.model == "qwen3.5-4b", "a test model is never chosen first"
    # The CPU models are not offered on the GPU image's place: no GPU here.
    assert four.speed is not None and four.speed >= 5


def test_a_gpu_with_8_gib_vram_gets_no_35b_model():
    found = _offered(VRAM_8)
    assert not VRAM_8.unified
    for name in ("qwen4-35b-a3b", "qwen3.6-35b-a3b", "qwen4-35b-a3b-q8-ple"):
        too_big = found[("gpu", name)]
        assert not too_big.fits and "GPU" in too_big.reasons[0], too_big
    # The small models still run, on the CPU.
    assert found[("cpu", "qwen3.5-4b")].fits


# Seen live: the same Radeon 8060S on a host whose firmware gives the GPU 4 GiB of its
# own. The driver still reports half of the system memory as shared.
SHARED_4 = sizing.Hardware(
    ram_free_mb=67 * GIB,
    cpus=32,
    gpu="yes",
    gpu_name="AMD Radeon 8060S",
    vram_total_mb=4 * GIB,
    vram_used_mb=3857,
    gtt_total_mb=62206,
    gtt_used_mb=200,
)


def test_a_gpu_with_4_gib_of_its_own_and_far_more_shared_memory_gets_the_35b_model():
    """Seen live: replacing the model was refused with "needs 42894 MB; 3481 MB are free
    for it", because exactly 4096 MiB counted as a graphics card with its own memory."""
    assert SHARED_4.unified and SHARED_4.gpu_free_mb() == 62206 - 200
    assert sizing.budget_mb(SHARED_4, "gpu") == int((62206 - 200) * 0.85)
    assert sizing.size(_table()["qwen4-35b-a3b"], SHARED_4, "gpu").fits


@pytest.mark.parametrize(
    ("vram", "gtt", "shared"),
    [
        (None, None, True),  # the driver says nothing: sized against the system memory
        (512, 64 * GIB, True),
        (2 * GIB, 3 * GIB, True),  # little memory of its own always shares
        (4 * GIB, 62206, True),  # 4 GiB of its own, fifteen times as much shared
        (4 * GIB, None, False),
        (8 * GIB, 16 * GIB, False),  # a graphics card: the driver offers half the RAM too
        (8 * GIB, 31 * GIB, False),
        (24 * GIB, 62 * GIB, False),
    ],
)
def test_which_gpus_share_the_system_memory(vram, gtt, shared):
    assert sizing.shares_system_memory(vram, gtt) is shared


def test_the_context_shrinks_before_a_model_is_refused():
    table = _table()
    tight = sizing.Hardware(ram_free_mb=2 * GIB + 512, cpus=4, disk_free_gb=50)
    small = sizing.size(table["qwen3-0.6b"], tight, "cpu")
    roomy = sizing.size(table["qwen3-0.6b"], CPU_16, "cpu")
    assert small.fits and roomy.fits and small.context < roomy.context == 32768
    assert small.context >= table["qwen3-0.6b"]["context"]
    tiny = sizing.Hardware(ram_free_mb=2 * GIB, cpus=2, disk_free_gb=50)
    refused = sizing.size(table["qwen3.5-4b"], tiny, "cpu")
    assert not refused.fits and "memory" in refused.reasons[0]


def test_the_disk_must_hold_the_download():
    table = _table()
    full = sizing.Hardware(ram_free_mb=14 * GIB, cpus=8, disk_free_gb=2)
    refused = sizing.size(table["qwen3.5-4b"], full, "cpu")
    assert not refused.fits and "disk" in refused.reasons[0]


def test_the_largest_context_that_fits_caps_what_the_engine_says():
    table = _table()
    qwen4 = table["qwen4-35b-a3b"]
    # The engine serves 1048576 tokens; the controller holds that.
    assert sizing.largest_context(qwen4, CONTROLLER, "gpu") == 1048576
    small = sizing.Hardware(ram_free_mb=60 * GIB, cpus=16, gpu="yes", vram_total_mb=512,
                            gtt_total_mb=56 * GIB, gtt_used_mb=0)  # fmt: skip
    capped = sizing.largest_context(qwen4, small, "gpu")
    assert capped is not None and 32768 <= capped < 1048576


def test_gpu_memory_unknown_is_sized_against_the_system_memory():
    hw = sizing.Hardware(ram_free_mb=20 * GIB, cpus=8, gpu="yes", gpu_name="Intel Arc")
    assert hw.unified and hw.gpu_free_mb() == 20 * GIB
    sized = sizing.size(_table()["qwen4-35b-a3b"], hw, "gpu")
    assert not sized.fits


def test_the_reply_budget_is_at_least_4096_tokens():
    assert sizing.reply_budget(4096) == 4096
    assert sizing.reply_budget(32768) >= 4096
    assert sizing.reply_budget(1048576) <= 32000


def test_every_model_of_the_table_has_a_known_architecture():
    """An unknown model would be sized with a guess: a new model in the table needs its
    cache size here first."""
    for model_id, model in _table().items():
        assert sizing.arch_of(model) is not sizing.UNKNOWN, model_id
    assert ms.table("inference-engine") == ms.table("inference-engine-vulkan")
    assert {"inference-engine", "inference-engine-vulkan"} <= set(load_builtin())


def test_catalog_names_are_shown_in_the_readers_language():
    """Seen live: "AI gateway (engines elsewhere)" in English on a German page."""
    from opstend import i18n
    from opstend.workloads.catalog import localized

    remote = load_builtin()[ms.GATEWAY_REMOTE].model_dump(mode="json")
    token = i18n.current.set("de")
    try:
        assert localized(remote)["name"] == "KI-Gateway (Engines anderswo)"
        assert ms.shown_name("AI gateway (engines elsewhere)", ms.GATEWAY_REMOTE) == (
            "KI-Gateway (Engines anderswo)"
        )
        assert ms.shown_name("my gateway", ms.GATEWAY_REMOTE) == "my gateway", (
            "a name of one's own stays"
        )
    finally:
        i18n.current.reset(token)


def test_a_finetune_is_sized_like_the_model_it_shares_memory_with():
    base = {"id": "qwen4-35b-a3b", "options": {"cache-type-k": "q8_0", "cache-type-v": "q8_0"}}
    tune = {**base, "id": "qwen4-35b-a3b-uncensored", "memory_profile": "qwen4-35b-a3b"}
    assert sizing.kv_per_token(tune) == sizing.kv_per_token(base)
    assert sizing.arch_of({"id": "unknown"}) == sizing.UNKNOWN


def test_the_long_profile_goes_without_the_draft_head_and_its_cache():
    model = {"id": "qwen4-35b-a3b", "size": 36_000_000_000,
             "draft": {"size": 1_288_913_056}, "options": {}}  # fmt: skip
    assert sizing.files_bytes(model) - sizing.files_bytes(model, draft=False) == 1_288_913_056
    with_head = sizing.need_mb(model, 262144, "gpu")
    without = sizing.need_mb(model, 262144, "gpu", draft=False)
    head_cache = sizing.kv_per_token(model) // 10 * 262144
    assert with_head - without == -(-(1_288_913_056 + head_cache) // sizing.MIB) or (
        abs(with_head - without - (1_288_913_056 + head_cache) / sizing.MIB) <= 1
    )
