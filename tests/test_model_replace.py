"""Replacing the model of an engine in one job without AI: prepare, switch, the standard
battery, keep or go back. The engine's control API and the model are fakes that follow
the contract (docs/design-model-table.md, "Interfaces"); that it works with a real engine
is for the live test on cn-0001."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend import engine_control
from opstend import model_replace as mr
from opstend import model_service as ms
from opstend import model_table as mt
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.zorec.providers import Kind, ProviderConfig
from opstend.zorec.settings import AISettings
from test_model_table import UNCENSORED

OLD = "qwen4-35b-a3b"
NEW = UNCENSORED["id"]


class Engine:
    """An engine's control API: one model loaded at a time, downloads that finish."""

    def __init__(self, active=(OLD, "long"), have=(OLD,), refuse: int = 0, digests=None):
        self.digests = digests  # id -> entry_sha256 the engine stores (None: an older engine)
        self.running = digests.get(active[0]) if digests else None
        self.active = list(active)
        self.have = set(have)
        self.refuse = refuse
        self.calls: list[tuple[str, str, object]] = []
        self.loaded_at_once = 1

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"null")
        self.calls.append((request.method, request.url.path, body))
        path = request.url.path
        if request.method == "GET":
            listed = {
                "active": {"id": self.active[0], "profile": self.active[1]},
                "models": [{"id": m, "downloaded": m in self.have, "fits": True,
                            "profiles": {"fast": {"fits": True}, "long": {"fits": True}}}
                           for m in sorted(self.have | {NEW})],
            }  # fmt: skip
            if self.digests is not None:
                listed["active"].update(entry_sha256=self.running, entry_changed=False)
                for m in listed["models"]:
                    m["entry_sha256"] = self.digests.get(m["id"])
            return httpx.Response(200, json=listed)
        if path == "/control/v1/models" and request.method == "POST":
            if self.refuse:
                return httpx.Response(self.refuse, json={"error": "not enough disk"})
            most = body["entry"]["context_max"]  # the engine's rule (inference/profiles.py)
            for name, profile in body["entry"].get("profiles", {}).items():
                if profile["context"] > most or (profile["draft"] and "draft" not in body["entry"]):
                    return httpx.Response(400, json={"error": f"profile {name}"})
            digest = engine_control.entry_sha256(body["entry"])
            known = self.digests is not None and self.digests.get(body["entry"]["id"])
            if known and known != digest:
                self.digests[body["entry"]["id"]] = digest
                return httpx.Response(
                    200,
                    json={"id": body["entry"]["id"], "state": "updated", "entry_sha256": digest},
                )
            self.have.add(body["entry"]["id"])
            return httpx.Response(
                202, json={"id": body["entry"]["id"], "state": "downloading", "pinned": {}}
            )
        if path == "/control/v1/active":
            self.active = [body["id"], body["profile"]]  # the old one unloaded first
            if self.digests is not None:
                self.running = self.digests.get(body["id"])
            return httpx.Response(
                200, json={"id": body["id"], "profile": body["profile"], "loaded_s": 70}
            )
        if request.method == "DELETE":
            mid = path.rsplit("/", 1)[-1]
            if mid == self.active[0]:
                return httpx.Response(409, json={"error": "active"})
            self.have.discard(mid)
            return httpx.Response(200, json={"id": mid})
        return httpx.Response(404, json={"error": "no such endpoint"})


class Model:
    """The model behind the gateway, answering the battery; `bad` makes one check fail."""

    def __init__(self, engine: Engine, speed: float = 50.0, bad: str = ""):
        self.engine, self.speed, self.bad = engine, speed, bad

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": f"local:{self.engine.active[0]}"}]})
        body = json.loads(request.content)
        text = body["messages"][-1]["content"]
        if body.get("stream"):
            chunk = json.dumps({"choices": [{"delta": {"content": "Hallo"}}]})
            return httpx.Response(200, text=f"data: {chunk}\n\ndata: [DONE]\n\n")
        message: dict = {"content": ""}
        if body.get("tools"):
            message["tool_calls"] = [{"id": "c1", "function": {"name": "get_system",
                                                               "arguments": json.dumps({"id": "cn-0001"})}}]  # fmt: skip
        elif "Woche" in text:
            message["content"] = "8" if self.bad == "german" else "7"
        elif "JSON" in text:
            message["content"] = '{"stadt": "Berlin", "einwohner": 3700000}'
        elif "Archiv" in text:
            message["content"] = "Amsel-4711"
        else:
            message["content"] = "Es war einmal ein Leuchtturm."
        return httpx.Response(200, json={"model": body["model"], "choices": [{"message": message}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 200},
                                         "timings": {"predicted_per_second": self.speed}})  # fmt: skip


def _setup(monkeypatch, engine: Engine, model: Model):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    entry = mt.added(mt.check_entry(UNCENSORED), "owner")
    rt.store.put(mt.KIND, NEW, entry)
    for raw in mt.release():
        rt.store.put(mt.KIND, raw["id"], {**raw, "origin": {"kind": "suggested"}})
    adapter = rt.catalog["inference-engine-vulkan"]
    w = adapter.instantiate(
        "inference-qwen4", "Inference engine (GPU)", {"model": OLD, "names": "10.0.0.5"}, {}
    )
    w.host_id = "linux:gpu"
    doc = w.model_dump(mode="json")
    doc["state"] = "running"
    rt.store.put("workload", w.id, doc)
    rt.store.put("host", "linux:gpu", {"id": "linux:gpu", "name": "gpu", "address": "10.0.0.5",
                                       "platform": "linux", "tags": ["podman"],
                                       "capacity": {"memory_mb": 124414, "cpu_cores": 32},
                                       "usage": {"memory_mb": 40000}})  # fmt: skip
    cfg = ProviderConfig(id="gw", label="gateway", kind=Kind.OPENAI, url="https://10.0.0.5:9445/v1",
                         model=f"local:{OLD}", preset=ms.PRESET, context_tokens=262144)  # fmt: skip
    rt.store.apply({"op": "meta", "key": "zorec",
                    "value": AISettings(enabled=True, providers=[cfg], active="gw").model_dump_json()})  # fmt: skip
    rt.store.apply({"op": "meta", "key": ms.CONFIG, "value": ms.Managed(
        workload="gw", provider="gw", model=f"local:{OLD}").model_dump_json()})  # fmt: skip
    rt.store.apply({"op": "meta", "key": ms.SPEED,
                    "value": json.dumps({"model": f"local:{OLD}", "tokens_per_s": 40.0, "at": 1})})  # fmt: skip
    control = engine_control.Control(
        "https://10.0.0.5:9446", "k", "", httpx.MockTransport(engine.handler)
    )
    monkeypatch.setattr(engine_control, "control_for", lambda rt, wid: control)
    monkeypatch.setattr(mr, "control_for", lambda rt, wid: control)
    monkeypatch.setattr(ms, "transport", httpx.MockTransport(model.handler))
    monkeypatch.setattr(mr, "LISTED_WAIT", 0.0)
    return rt


def _direct(rt):
    """Outside the app: writes go to the store at once, as on a leader of one node."""

    async def write(command, patience=10.0):
        return rt.store.apply(command)

    rt.write = write
    return rt


def _run(monkeypatch, engine, model, to=NEW, profile="fast"):
    rt = _setup(monkeypatch, engine, model)
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        answer = web.post(
            "/api/model-service/replace",
            json={"to": to, "profile": profile, "engine": "inference-qwen4"},
        )
        assert answer.status_code == 200, answer.text
        job = answer.json()
        assert any(s["params"].get("approved_by_a_person") for s in job["steps"])
        ok = web.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
        assert ok.status_code == 200, ok.text
        for _ in range(500):
            job = web.get(f"/api/jobs/{job['id']}").json()["job"]
            if job["state"] in ("succeeded", "failed", "rolled_back"):
                break
            asyncio.run(asyncio.sleep(0.02))
    return rt, job


def test_replace_happy_path_deletes_old(monkeypatch):
    engine = Engine()
    rt, job = _run(monkeypatch, engine, Model(engine))
    assert job["state"] == "succeeded", job
    assert [s["action"] for s in job["steps"]] == [
        "model_service.prepare",
        "model_service.switch",
        "model_service.prove",
        "model_service.keep",
    ]
    assert engine.active == [NEW, "fast"]
    assert OLD not in engine.have and NEW in engine.have
    assert ("POST", "/control/v1/active", {"id": NEW, "profile": "fast"}) in engine.calls
    assert ms.load(rt).model == f"local:{NEW}"
    assert rt.ai.provider("gw").model == f"local:{NEW}"
    assert rt.store.get("workload", "inference-qwen4")["settings"]["model"] == NEW
    battery = json.loads(rt.store.meta(mr.BATTERY))
    assert battery["ok"] and len(battery["checks"]) == 8


def test_replace_battery_fail_goes_back(monkeypatch):
    engine = Engine()
    rt, job = _run(monkeypatch, engine, Model(engine, bad="german"))
    assert job["state"] == "rolled_back", job
    assert engine.active == [OLD, "long"], "the old model with its previous profile"
    assert not any(c[0] == "DELETE" for c in engine.calls), "nothing deleted"
    assert NEW in engine.have, "the new files stay for inspection"
    assert ms.load(rt).model == f"local:{OLD}" and rt.ai.provider("gw").model == f"local:{OLD}"
    failed = [c for c in json.loads(rt.store.meta(mr.BATTERY))["checks"] if not c["ok"]]
    assert [c["name"] for c in failed] == ["A short German question with a known answer"]


def test_battery_speed_floor(monkeypatch):
    engine = Engine()
    rt = _direct(_setup(monkeypatch, engine, Model(engine, speed=25.0)))
    rt.store.apply({"op": "meta", "key": ms.SPEED, "value": "null"})
    engine.active = [NEW, "fast"]

    async def go():
        return await mr.battery(rt, "inference-qwen4", NEW, OLD)

    checks = {c.name: c for c in asyncio.run(go())}
    speed = checks["Writing speed in tokens a second"]
    assert speed.ok and speed.limit == f">= {mr.SPEED_FLOOR}"
    rt.store.apply(
        {
            "op": "meta",
            "key": ms.SPEED,
            "value": json.dumps({"model": f"local:{OLD}", "tokens_per_s": 40.0}),
        }
    )
    checks = {c.name: c for c in asyncio.run(go())}
    assert not checks["Writing speed in tokens a second"].ok, "25 < 0.8 * 40"


def test_battery_fails_closed_without_host_memory(monkeypatch):
    engine = Engine(active=(NEW, "fast"))
    rt = _direct(_setup(monkeypatch, engine, Model(engine)))
    rt.store.put("host", "linux:gpu", {"id": "linux:gpu", "name": "gpu", "address": "10.0.0.5"})
    checks = asyncio.run(mr.battery(rt, "inference-qwen4", NEW, OLD))
    memory = checks[-1]
    assert not memory.ok and memory.value == "unknown"


def test_profile_switch_no_download_no_delete(monkeypatch):
    engine = Engine(active=(NEW, "fast"), have=(NEW,))
    model = Model(engine)
    rt = _setup(monkeypatch, engine, model)
    rt.store.apply({"op": "meta", "key": ms.CONFIG, "value": ms.Managed(
        workload="gw", provider="gw", model=f"local:{NEW}").model_dump_json()})  # fmt: skip
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        job = web.post("/api/model-service/replace", json={"to": NEW, "profile": "long"}).json()
        assert [s["action"] for s in job["steps"]] == [
            "model_service.switch",
            "model_service.prove",
            "model_service.keep",
        ]
        web.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
        for _ in range(500):
            job = web.get(f"/api/jobs/{job['id']}").json()["job"]
            if job["state"] in ("succeeded", "failed", "rolled_back"):
                break
            asyncio.run(asyncio.sleep(0.02))
    assert job["state"] == "succeeded", job
    assert engine.active == [NEW, "long"]
    assert not any(
        c[0] in ("DELETE",) or (c[1] == "/control/v1/models" and c[0] == "POST")
        for c in engine.calls
    )
    assert rt.ai.provider("gw").context_tokens == 1048576


def test_a_profile_switch_fetches_what_the_engine_no_longer_has(monkeypatch):
    """Seen live on cn-0001 (2026-12-21): after the switch to long the engine had pruned
    the MTP head, and the switch back to fast was refused with 409 "not downloaded and
    checked yet". The job then prepares first; nothing is deleted."""
    engine = Engine(active=(NEW, "long"), have=())
    model = Model(engine)
    rt = _setup(monkeypatch, engine, model)
    rt.store.apply({"op": "meta", "key": ms.CONFIG, "value": ms.Managed(
        workload="gw", provider="gw", model=f"local:{NEW}").model_dump_json()})  # fmt: skip
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        job = web.post("/api/model-service/replace", json={"to": NEW, "profile": "fast"}).json()
        assert [s["action"] for s in job["steps"]] == [
            "model_service.prepare",
            "model_service.switch",
            "model_service.prove",
            "model_service.keep",
        ]
        web.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
        for _ in range(500):
            job = web.get(f"/api/jobs/{job['id']}").json()["job"]
            if job["state"] in ("succeeded", "failed", "rolled_back"):
                break
            asyncio.run(asyncio.sleep(0.02))
    assert job["state"] == "succeeded", job
    assert engine.active == [NEW, "fast"]
    assert ("POST", "/control/v1/models") in [(c[0], c[1]) for c in engine.calls]
    assert not any(c[0] == "DELETE" for c in engine.calls)


def test_prepare_refusal_changes_nothing(monkeypatch):
    engine = Engine(refuse=507)
    _rt, job = _run(monkeypatch, engine, Model(engine))
    assert job["state"] in ("failed", "rolled_back")
    assert engine.active == [OLD, "long"]
    assert not any(c[1] == "/control/v1/active" for c in engine.calls)
    assert "not enough disk" in json.dumps(job["steps"][0])


def test_a_new_model_that_does_not_load_brings_the_old_one_back(monkeypatch):
    engine = Engine()
    original = engine.handler

    def handler(request):
        body = json.loads(request.content or b"null")
        if request.url.path == "/control/v1/active" and body["id"] == NEW:
            engine.active = ["", ""]
            return httpx.Response(
                502, json={"error": "out of memory", "stage": "start", "restored": False}
            )
        return original(request)

    engine.handler = handler  # type: ignore[method-assign]
    rt, job = _run(monkeypatch, engine, Model(engine))
    assert job["state"] in ("failed", "rolled_back")
    assert engine.active == [OLD, "long"]
    assert ms.load(rt).model == f"local:{OLD}"


@pytest.mark.parametrize("profile", ["fast", "long"])
def test_the_same_model_and_profile_is_refused(monkeypatch, profile):
    engine = Engine(active=(NEW, profile), have=(NEW,))
    rt = _setup(monkeypatch, engine, Model(engine))
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        answer = web.post("/api/model-service/replace", json={"to": NEW, "profile": profile})
    assert answer.status_code == 409


def test_an_engine_that_restored_the_old_model_itself_is_not_asked_again(monkeypatch):
    engine = Engine()
    original = engine.handler

    def handler(request):
        body = json.loads(request.content or b"null")
        if request.url.path == "/control/v1/active" and body["id"] == NEW:
            engine.calls.append((request.method, request.url.path, body))
            return httpx.Response(
                502, json={"error": "no answer", "stage": "answer", "restored": True}
            )
        return original(request)

    engine.handler = handler  # type: ignore[method-assign]
    _rt, job = _run(monkeypatch, engine, Model(engine))
    assert job["state"] in ("failed", "rolled_back")
    assert [c[2] for c in engine.calls if c[1] == "/control/v1/active"] == [
        {"id": NEW, "profile": "fast"}
    ]
    assert engine.active == [OLD, "long"]


def test_the_setting_model_of_an_engine_is_not_a_way_to_change_it(monkeypatch):
    from opstend.workloads import configure
    from opstend.workloads.models import Workload

    engine = Engine()
    rt = _setup(monkeypatch, engine, Model(engine))
    w = Workload.model_validate(rt.store.get("workload", "inference-qwen4"))
    with pytest.raises(ValueError, match="Replace the model"):
        configure.changed_settings(w, rt.adapters()["inference-engine-vulkan"], {"model": NEW}, {})
    plain, _ = configure.changed_settings(
        w, rt.adapters()["inference-engine-vulkan"], {"parallel": 2}, {}
    )
    assert plain == {"parallel": 2}


def test_new_options_of_the_running_model_are_applied_in_one_job(monkeypatch):
    """The engine runs an entry OpsTend once posted; the live table has new options for it
    (a release brought tuning). The same model and profile is then one job: post the entry
    (the engine keeps answering), load it again, the battery, keep. Nothing is deleted."""
    engine = Engine(active=(NEW, "fast"), have=(NEW,), digests={})
    rt = _setup(monkeypatch, engine, Model(engine))
    # Added by hand, so that the release's own import at the start leaves it as it is.
    posted = mt.added(mt.check_entry(UNCENSORED), "owner")
    engine.digests[NEW] = engine.running = engine_control.entry_sha256(mr.engine_entry(posted))
    rt.store.put(mt.KIND, NEW, {**posted, "options": {"cache-ram": "8192"}})
    rt.store.apply({"op": "meta", "key": ms.CONFIG, "value": ms.Managed(
        workload="gw", provider="gw", model=f"local:{NEW}").model_dump_json()})  # fmt: skip
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        row = web.get("/api/model-table").json()["engines"][0]
        assert row["options_changed"] is True
        job = web.post("/api/model-service/replace", json={"to": NEW, "profile": "fast"}).json()
        assert [s["action"] for s in job["steps"]] == [
            "model_service.prepare",
            "model_service.switch",
            "model_service.prove",
            "model_service.keep",
        ]
        assert job["steps"][0]["params"]["refresh"] is True
        web.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
        for _ in range(500):
            job = web.get(f"/api/jobs/{job['id']}").json()["job"]
            if job["state"] in ("succeeded", "failed", "rolled_back"):
                break
            asyncio.run(asyncio.sleep(0.02))
        assert job["state"] == "succeeded", job
        assert web.get("/api/model-table").json()["engines"][0]["options_changed"] is False
    sent = [c[2]["entry"] for c in engine.calls if c[:2] == ("POST", "/control/v1/models")]
    assert sent and sent[-1]["options"] == {"cache-ram": "8192"}
    assert engine.active == [NEW, "fast"]
    assert not any(c[0] == "DELETE" for c in engine.calls)


def test_the_same_model_and_profile_without_new_options_is_still_refused(monkeypatch):
    engine = Engine(active=(NEW, "fast"), have=(NEW,), digests={})
    rt = _setup(monkeypatch, engine, Model(engine))
    posted = mt.added(mt.check_entry(UNCENSORED), "owner")
    rt.store.put(mt.KIND, NEW, posted)
    engine.digests[NEW] = engine.running = engine_control.entry_sha256(mr.engine_entry(posted))
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        assert web.get("/api/model-table").json()["engines"][0]["options_changed"] is False
        answer = web.post("/api/model-service/replace", json={"to": NEW, "profile": "fast"})
    assert answer.status_code == 409


def test_the_entry_digest_follows_the_engines_rule():
    """The test vector of the engine's docs/interfaces.md."""
    entry = {"id": "x", "options": {"b": 1, "a": "\u00fc"}, "note": "n"}
    assert engine_control.entry_sha256(entry) == (
        "75396ce02f0280f1afe8aff01a0713471f57006ae9cb802e444e3e6db8957d66"
    )


def test_a_small_model_is_sent_with_profiles_it_can_run():
    """Seen live: the default profiles went out as they are (1,048,576 tokens and a draft
    head for a model with 40,960 and none), which the engine refuses."""
    raw = next(m for m in mt.release() if m["id"] == "qwen3-0.6b")
    sent = mr.engine_entry({**raw, "origin": {}, "checks": {}, "profiles": mt.PROFILES})
    assert sent["profiles"] == {
        "fast": {"context": 40960, "draft": False},
        "long": {"context": 40960, "draft": False},
    }
    assert not {"origin", "checks"} & set(sent)
    own = {"fast": {"context": 262144, "draft": True, "options": {"cache-ram": "8192"}}}
    assert mr.engine_entry({**UNCENSORED, "profiles": own})["profiles"] == own


def test_an_entry_the_engine_knows_without_its_files_is_still_fetched(monkeypatch):
    """The engine's own table has the model with other profiles and no files: it takes the
    entry ("updated") without a download, so OpsTend asks again for the files."""
    small = "qwen3-0.6b"
    engine = Engine(digests={OLD: "0" * 64, small: "1" * 64})
    rt = _setup(monkeypatch, engine, Model(engine))
    p = {"workload": "inference-qwen4", "from": OLD, "to": small, "profile": "fast"}
    assert asyncio.run(mr.prepare(rt, p)) == {"model": small, "downloaded": True}
    posts = [c for c in engine.calls if c[0] == "POST" and c[1] == "/control/v1/models"]
    assert len(posts) == 2 and small in engine.have


def test_a_memory_profile_the_engine_does_not_know_stays_here():
    """Seen live: a model added "like" Qwen3 0.6B was refused (400, "unknown memory
    profile"). The engine only knows the profiles its own table names."""
    found = {
        "repository": "acme/tune",
        "revision": "a" * 40,
        "files": [{"file": "t.gguf", "kind": "model", "size": 1, "sha256": "b" * 64,
                   "quantization": "Q4_K_M"}],
    }  # fmt: skip
    table = {m["id"]: m for m in mt.release()}
    small = mt.entry_from(found, "t.gguf", model_id="mine", like=table["qwen3-0.6b"])
    assert small["memory_profile"] == "qwen3-0.6b", "OpsTend estimates with it"
    assert "memory_profile" not in mr.engine_entry(small)
    tune = mt.entry_from(found, "t.gguf", model_id="mine", like=table["qwen4-35b-a3b"])
    assert mr.engine_entry(tune)["memory_profile"] == "qwen4-35b-a3b"
