"""The live model table: release entries imported as suggestions, entries added by hand
checked first, and the setting that chooses the model offering what the table has."""

import asyncio
import copy

import pytest

from opstend import model_service as ms
from opstend import model_table as mt
from opstend.config import Config
from opstend.runtime import Runtime

UNCENSORED = {
    "id": "qwen4-35b-a3b-uncensored",
    "repository": "OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF",
    "revision": "81a0b3d826fcfb27cdc3a04ee91df94218a451d7",
    "file": "Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf",
    "size": 36007915296,
    "sha256": "15de1f95" + "0" * 52 + "9e05",
    "template": "qwen4",
    "license": "apache-2.0",
    "context": 32768,
    "context_max": 1048576,
    "memory_profile": "qwen4-35b-a3b",
    "draft": {
        "repository": "OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF",
        "revision": "81a0b3d826fcfb27cdc3a04ee91df94218a451d7",
        "file": "mtp-Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf",
        "size": 1288913056,
        "sha256": "81a51bab" + "0" * 52 + "a780",
    },
}


def _rt() -> Runtime:
    """A runtime that writes to its store at once, as the leader of one node does."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)

    async def write(command, patience=10.0):
        return rt.store.apply(command)

    rt.write = write  # type: ignore[method-assign]
    return rt


def test_import_suggested_adds_every_release_entry_once():
    rt = _rt()
    assert asyncio.run(mt.import_suggested(rt)) == len(mt.release())
    stored = rt.store.get(mt.KIND, "qwen4-35b-a3b")
    assert stored["origin"]["kind"] == "suggested"
    assert stored["profiles"] == mt.PROFILES
    assert asyncio.run(mt.import_suggested(rt)) == 0, "unchanged release: nothing to do"


def test_import_keeps_added_entries_and_entries_a_release_dropped():
    rt = _rt()
    mine = mt.added(mt.check_entry(UNCENSORED), "owner")
    asyncio.run(rt.write({"op": "put", "kind": mt.KIND, "id": mine["id"], "data": mine}))
    gone = {
        **copy.deepcopy(mt.release()[0]),
        "id": "dropped-model",
        "origin": {"kind": "suggested"},
    }
    asyncio.run(rt.write({"op": "put", "kind": mt.KIND, "id": "dropped-model", "data": gone}))
    asyncio.run(mt.import_suggested(rt))
    assert rt.store.get(mt.KIND, mine["id"])["origin"]["kind"] == "added"
    assert rt.store.get(mt.KIND, "dropped-model") is not None
    assert "qwen4-35b-a3b-uncensored" in mt.ids(rt.store)


def test_a_changed_release_entry_replaces_the_suggestion_but_keeps_its_checks():
    rt = _rt()
    asyncio.run(mt.import_suggested(rt))
    old = rt.store.get(mt.KIND, "qwen3-0.6b")
    old = {**old, "size": 1, "checks": {"ok": True}}
    asyncio.run(rt.write({"op": "put", "kind": mt.KIND, "id": old["id"], "data": old}))
    docs = {d["id"]: d for d in mt.suggested(rt.store, "9.9.9")}
    assert docs["qwen3-0.6b"]["size"] != 1 and docs["qwen3-0.6b"]["checks"] == {"ok": True}


@pytest.mark.parametrize(
    "change",
    [
        {"revision": "main"},
        {"sha256": "abc"},
        {"size": 0},
        {"file": "../etc/passwd.gguf"},
        {"repository": "no-owner"},
        {"template": "from-the-file"},
        {"id": "Bad Id"},
    ],
)
def test_check_entry_refuses_what_is_not_pinned_or_reviewed(change):
    with pytest.raises(ValueError):
        mt.check_entry({**UNCENSORED, **change})


def test_check_entry_fills_profiles_from_the_model():
    entry = mt.check_entry(UNCENSORED)
    assert entry["profiles"] == {
        "fast": {"context": 262144, "draft": True},
        "long": {"context": 1048576, "draft": False},
    }
    small = mt.check_entry({**UNCENSORED, "context_max": 40960})
    assert small["profiles"]["long"]["context"] == 40960
    no_head = mt.check_entry({k: v for k, v in UNCENSORED.items() if k != "draft"})
    assert no_head["profiles"]["fast"]["draft"] is False


def test_quantization_from_the_file_name():
    assert mt.quantization("Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf") == "Q4_K_M"
    assert (
        mt.quantization("UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf") == "UD-Q4_K_XL"
    )
    assert mt.quantization("mmproj-Qwen4-35B-A3B-Uncensored-BF16.gguf") == "BF16"
    assert mt.quantization("model.gguf") == ""


def test_the_model_setting_offers_the_live_table():
    rt = _rt()
    asyncio.run(mt.import_suggested(rt))
    mine = mt.added(mt.check_entry({**UNCENSORED, "id": "qwen4-35b-a3b-mine"}), "owner")
    asyncio.run(rt.write({"op": "put", "kind": mt.KIND, "id": mine["id"], "data": mine}))
    for adapter_id in ("inference-engine-vulkan", "inference-vulkan"):
        setting = ms.model_setting(rt.adapters()[adapter_id])
        assert "qwen4-35b-a3b-mine" in setting.options
        assert setting.options[0] == "qwen3.6-35b-a3b", "the release's own come first"
    assert ms.entry("qwen4-35b-a3b-mine", "inference-engine-vulkan")["origin"]["kind"] == "added"
    assert rt.catalog["inference-engine-vulkan"] is not rt.adapters()["inference-engine-vulkan"]
    assert (
        "qwen4-35b-a3b-mine" not in ms.model_setting(rt.catalog["inference-engine-vulkan"]).options
    )


def test_profiles_a_release_brings_replace_the_stored_ones(monkeypatch):
    """The engine's maintainer measures options per profile and ships them in the table;
    an entry already suggested must take them, one without its own keeps what it had."""
    rt = _rt()
    asyncio.run(mt.import_suggested(rt))
    tuned = copy.deepcopy(mt.release())
    for raw in tuned:
        if raw["id"] == "qwen4-35b-a3b":
            raw["profiles"] = {
                "fast": {**mt.PROFILES["fast"], "options": {"cache-ram": "8192"}},
                "long": {**mt.PROFILES["long"], "options": {"ctx-checkpoints": "4"}},
            }
    monkeypatch.setattr(mt, "release", lambda: tuned)
    docs = {d["id"]: d for d in mt.suggested(rt.store, "1.10.0")}
    assert docs["qwen4-35b-a3b"]["profiles"]["fast"]["options"] == {"cache-ram": "8192"}
    assert "qwen3-0.6b" not in docs, "unchanged entries are not written again"
