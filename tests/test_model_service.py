"""The model service OpsTend runs for Zorec: choosing a model for a host, the one job
that installs it, waits for its first start and connects it, and the way back.

The parts that talk to a real service are tested against fakes recorded from its source
(log lines, `inference connect` output) and an OpenAI-compatible API; that they work
with a real container is for a test on real machines.
"""

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from opstend import model_service as ms
from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import manager
from opstend.workloads.catalog import Adapter, load_builtin
from opstend.zorec.providers import Kind, ProviderConfig
from settings_jobs import settled


def _authority() -> str:
    """A real certificate authority, as the service makes one."""
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "inference authority")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(1)
        .not_valid_before(now).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )  # fmt: skip
    return cert.public_bytes(serialization.Encoding.PEM).decode()


CA = _authority()


def _wait_job(web, job_id, want="succeeded"):
    for _ in range(300):
        job = web.get(f"/api/jobs/{job_id}").json()["job"]
        if job["state"] in ("succeeded", "failed", "rolled_back"):
            break
        asyncio.run(asyncio.sleep(0.02))
    assert job["state"] == want, job
    return job


def _approve(web, job):
    answer = web.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert answer.status_code == 200, answer.text


# -- what ships ------------------------------------------------------------------------


def test_the_vendored_release_is_pinned_and_its_table_fits_the_adapters():
    adapters = load_builtin()
    for name in ("inference", "inference-vulkan"):
        found = adapters[name]
        assert ms.contract(found).ok and ms.contract(found).model_kind == "table"
        assert ms.pinned(found), "a system service runs only from an image named by digest"
        assert ":1.11.2" in found.services[0].image, "the tag stays beside the digest"
        assert "ai-model" in found.provides
        assert any(a.id == ms.CONNECTION for a in found.actions)
        options = ms.model_setting(found).options
        assert options and all(ms.entry(o) for o in options)
    raw = json.loads(ms.TABLE.read_text())
    assert raw["schema"] == 1
    assert {m["id"] for m in ms.table()} == {
        "qwen3-0.6b",
        "qwen3.5-4b",
        "qwen3.6-35b-a3b",
        "qwen4-35b-a3b",
        "qwen4-35b-a3b-q8-ple",
        "qwen4-35b-a3b-uncensored",
    }


def test_vendored_inference_engines_start_their_trial_without_models():
    adapters = load_builtin()
    for name in ("inference", "inference-vulkan", "inference-engine", "inference-engine-vulkan"):
        service = adapters[name].services[0]
        models = next(volume for volume in service.volumes if volume.name == "models")
        mode = next(env for env in service.env if env.name == "INFERENCE_TRIAL")
        assert not models.backup and models.trial == "empty", name
        assert (mode.value, mode.trial) == ("0", "1"), name


def test_a_first_start_may_take_as_long_as_the_download_needs():
    small, large = ms.entry("qwen3.5-4b"), ms.entry("qwen3.6-35b-a3b")
    assert 70 * 60 < ms.patience(small) < 80 * 60  # 2.7 GB at 1 MB/s, plus half an hour
    assert 6 * 3600 < ms.patience(large) < 7 * 3600
    assert ms.model_bytes(ms.entry("qwen4-35b-a3b")) == 36_239_364_384
    assert ms.waiting_time(ms.patience(small)) == "76 minutes"
    assert ms.waiting_time(ms.patience(large)) == "7 hours"


# -- choosing ---------------------------------------------------------------------------


def _host(**changes):
    base = {"id": "linux:h", "name": "h", "platform": "linux", "address": "10.0.0.5",
            "tags": ["arch=amd64", "podman"], "capacity": {"cpu_cores": 4, "memory_mb": 6144},
            "usage": {"memory_mb": 700}, "devices": []}  # fmt: skip
    return {**base, **changes}


def test_the_running_model_is_taken_off_the_shared_memory_of_a_gpu_with_4_gib_of_its_own():
    """To size a replacement, the memory the running model takes counts as free. On a GPU
    that shares the system memory that is its GTT, also when it has 4 GiB of its own."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    amd = {"kind": "gpu", "id": "/dev/dri/renderD128", "name": "AMD Radeon 8060S",
           "vram_total_mb": 4096, "vram_used_mb": 3857,
           "gtt_total_mb": 62206, "gtt_used_mb": 35556}  # fmt: skip
    host = _host(capacity={"cpu_cores": 32, "memory_mb": 126976}, devices=[amd])
    hw = ms.hardware(rt, host, using_mb=30000)
    assert hw.unified
    assert (hw.vram_used_mb, hw.gtt_used_mb) == (3857, 5556)
    assert hw.gpu_free_mb() == 62206 - 5556


def test_a_gpu_counts_only_when_its_driver_is_known():
    assert ms.gpu_of(_host()) == "no"
    amd = {"kind": "gpu", "id": "/dev/dri/renderD128", "name": "Advanced Micro Devices [AMD/ATI]"}
    assert ms.gpu_of(_host(devices=[amd])) == "yes"
    unnamed = {"kind": "gpu", "id": "/dev/dri/renderD128", "name": "GPU render node"}
    assert ms.gpu_of(_host(devices=[unnamed])) == "unknown"


def test_a_small_machine_is_offered_only_what_fits_and_nothing_is_chosen_for_it():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    # About 6 GB: 5222 MB usable minus 700 in use. The 4B model needs 6144 + 512.
    found = {(c["adapter"], c["model"]): c for c in ms.choices(rt, _host())["choices"]}
    small = found[("inference", "qwen3-0.6b")]
    assert small["fits"] and small["memory_mb"] == 1024 + ms.MARGIN_MB
    assert small["notes"] == ["For trying the installation: small and quick, not meant for work."]
    assert small["cpus"] == 3.0, "CPU time is shared: fewer CPUs on a smaller host"
    four = found[("inference", "qwen3.5-4b")]
    assert not four["fits"] and "memory" in four["reasons"][0]
    gpu = found[("inference-vulkan", "qwen3.5-4b")]
    assert not gpu["fits"] and "no free gpu device" in gpu["reasons"]
    assert not any(c["preselected"] for c in found.values()), "a test model is never chosen"


def _first(offered):
    """The adapter chosen first, and the model chosen first within it."""
    adapter = [a["id"] for a in offered["adapters"] if a["preselected"]]
    return adapter, [
        (c["adapter"], c["model"])
        for c in offered["choices"]
        if c["preselected"] and c["adapter"] in adapter
    ]


def test_the_largest_model_that_fits_is_chosen_and_a_gpu_of_unknown_kind_never():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    big = {"capacity": {"cpu_cores": 16, "memory_mb": 65536}, "usage": {"memory_mb": 2000}}
    amd = {"kind": "gpu", "id": "/dev/dri/renderD128", "name": "AMD Radeon 8060S"}
    offered = ms.choices(rt, _host(**big, devices=[amd]))
    assert _first(offered) == (["inference-vulkan"], [("inference-vulkan", "qwen4-35b-a3b")])
    other = {"kind": "gpu", "id": "/dev/dri/renderD128", "name": "GPU render node"}
    offered = ms.choices(rt, _host(**big, devices=[other]))
    assert _first(offered) == (["inference"], [("inference", "qwen3.5-4b")])
    vulkan = next(c for c in offered["choices"] if c["adapter"] == "inference-vulkan" and c["fits"])
    assert "OpsTend cannot tell" in vulkan["notes"][0]
    # Chosen by a person, the GPU image starts with its largest model that fits.
    within = [c["model"] for c in offered["choices"] if c["preselected"]]
    assert within.count("qwen4-35b-a3b") >= 1 and "qwen3-0.6b" not in within


def test_names_are_checked_before_anything_is_installed():
    assert ms.valid_names(" 10.0.0.5, ai.example.lan ") == ["10.0.0.5", "ai.example.lan"]
    for bad in ("", "a b", "x;rm", ",,"):
        with pytest.raises(ValueError):
            ms.valid_names(bad)


# -- reading the service ---------------------------------------------------------------


def test_the_start_is_read_from_the_services_log():
    assert ms.read_log("").phase == "waiting"
    log = (
        "downloading https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/x/Q.gguf (2.7 GB)\n"
        "  00fe79.gguf: 0.4 of 2.7 GB\n"
        "  00fe79.gguf: 1.2 of 2.7 GB\n"
    )
    seen = ms.read_log(log)
    assert (seen.phase, seen.done_gb, seen.total_gb, seen.share) == ("downloading", 1.2, 2.7, 44.4)
    text = str(ms.progress_text(seen, "Qwen3.5 4B", 3))
    assert text == "Downloading Qwen3.5 4B: 1.2 of 2.7 GB (44.4 %)"
    done = log + "  00fe79.gguf: 2.7 of 2.7 GB\nnew authority and certificate for 10.0.0.5\n"
    assert ms.read_log(done).phase == "loading"
    assert ms.read_log(done + "serving qwen3.5-4b on port 9444\n").phase == "serving"
    failed = ms.read_log(log + "failed: https://huggingface.co/x answered 401\n")
    assert failed.phase == "failed" and "answered 401" in failed.reason
    # A restart after a failure: the newest start counts.
    again = ms.read_log("failed: broken\ndownloading https://huggingface.co/x (1.0 GB)\n")
    assert again.phase == "downloading"
    assert ms.read_log("invalid configuration: INFERENCE_NAMES: …").phase == "failed"


def test_the_connection_data_is_read_from_the_commands_output():
    out = json.dumps({"api": "openai", "url": "https://10.0.0.5:9444/v1", "ca_pem": CA,
                      "models": [{"id": "qwen3.5-4b", "context_tokens": 32768}]})  # fmt: skip
    assert ms.parse_connection(f"some warning\n{out}\n")["ca_pem"] == CA
    with pytest.raises(RuntimeError, match="did not print the connection data"):
        ms.parse_connection("failed: nope")
    # Models may be plain ids, and the object may span several lines.
    pretty = json.dumps({"url": "http://10.0.0.5:8080/v1", "models": ["a", "b"]}, indent=2)
    assert ms.parse_connection(pretty)["models"] == [{"id": "a"}, {"id": "b"}]
    with pytest.raises(RuntimeError):
        ms.parse_connection(json.dumps({"url": "ftp://x", "models": []}))


def test_a_pull_that_needs_a_sign_in_is_said_in_plain_words():
    image = "ghcr.io/grethel-labs/inference:0.1.0@sha256:" + "a" * 64
    said = manager.pull_failure(
        image,
        "Error: initializing source docker://ghcr.io/grethel-labs/inference:0.1.0: reading "
        "manifest 0.1.0 in ghcr.io/grethel-labs/inference: unauthorized: authentication required",
    )
    assert said == (
        "ghcr.io/grethel-labs/inference:0.1.0 could not be downloaded: the registry asks for a "
        "sign-in (initializing source docker://ghcr.io/grethel-labs/inference:0.1.0: reading "
        "manifest 0.1.0 in ghcr.io/grethel-labs/inference: unauthorized: authentication "
        "required). The image is not public, or its name is wrong; nothing was started."
    )
    assert "does not know" in manager.pull_failure(image, "Error: manifest unknown")
    assert "dial tcp: i/o timeout" in manager.pull_failure(image, "Error: dial tcp: i/o timeout")


async def test_a_failed_pull_stops_the_deployment_with_that_sentence():
    from opstend.workloads.plan import Command

    class Runner:
        async def run(self, argv, **_):
            if argv[:2] == ["podman", "pull"]:
                return Result(argv, 125, "", "Error: unauthorized: authentication required")
            return Result(argv, 0, "", "")

    plan = [Command(["podman", "pull", "--quiet", "ghcr.io/a/b:1"], "Download ghcr.io/a/b:1")]
    with pytest.raises(RuntimeError, match="asks for a sign-in"):
        await manager.execute(plan, Runner(), SimpleNamespace())


# -- the job in the demo ------------------------------------------------------------------


def test_one_job_runs_the_service_and_zorec_uses_it_and_one_job_goes_back():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        state = web.get("/api/model-service").json()
        assert state["application"] is None and not state["connected"]
        assert state["not_installable"] == "" and state["release"] == "1.11.2"
        assert {h["id"] for h in state["hosts"]} >= {"linux:host-b", "linux:nuc-c"}

        offered = web.get("/api/model-service/choices", params={"host": "linux:nuc-c"}).json()
        assert offered["gpu"] == "no" and offered["names"] == "10.20.10.13"
        chosen = next(c for c in offered["choices"] if c["preselected"])
        assert (chosen["adapter"], chosen["model"]) == ("inference", "qwen3.5-4b")

        refused = web.post("/api/model-service", json={"host": "linux:nuc-c",
                           "adapter": "inference", "model": "qwen3.6-35b-a3b"})  # fmt: skip
        assert refused.status_code == 422  # not offered on the CPU image
        too_big = web.post("/api/model-service", json={"host": "linux:edge-01",
                           "adapter": "inference", "model": "qwen3.5-4b"})  # fmt: skip
        assert too_big.status_code == 409 and "memory" in too_big.json()["detail"]

        job = web.post(
            "/api/model-service",
            json={"host": "linux:nuc-c", "adapter": "inference", "model": "qwen3.5-4b"},
        ).json()
        assert job["title"] == "Let OpsTend run the model service"
        assert [s["action"] for s in job["steps"]] == [
            "workload.deploy", "model_service.start", "model_service.connect"]  # fmt: skip
        assert job["steps"][0]["params"]["later"] is True
        assert "up to 76 minutes" in job["steps"][1]["effect"]
        assert "let Zorec use qwen3.5-4b" in job["steps"][2]["effect"]
        doc = rt.store.get("workload", "inference")
        assert doc["resources"]["memory_mb"] == 6144 + ms.MARGIN_MB
        # The settings OpsTend gives, and the defaults of the release (ClamAV is off).
        assert doc["settings"] == {
            "model": "qwen3.5-4b", "names": "10.20.10.13", "malware_scan": "off",
        }  # fmt: skip
        assert "INFERENCE_API_KEY" in doc["secrets"], "the key is generated and sealed"
        _approve(web, job)
        _wait_job(web, job["id"])

        state = web.get("/api/model-service").json()
        assert state["connected"] and state["active"] and state["starting"] is None
        assert state["application"]["state"] == "running"
        settings = web.get("/api/zorec/settings").json()["settings"]
        source = next(p for p in settings["providers"] if p["preset"] == ms.PRESET)
        assert source["url"] == "https://10.20.10.13:9444/v1" and source["local"]
        assert source["has_key"] and settings["active"] == source["id"]
        assert settings["fallback"] == "cellar", "the model used before stays as the fallback"
        assert settings["enabled"] is False, "the demo's service does not answer: AI stays off"
        slots = {s["slot"]: s for s in web.get("/api/system-services").json()}
        assert slots["ai-model"]["provider"] == "managed"
        assert rt.store.get("secret", f"zorec-{source['id']}") is not None

        again = web.post("/api/model-service", json={"host": "linux:host-b", "model": "qwen3-0.6b"})
        assert again.status_code == 409 and "already" in again.json()["detail"]

        back = web.delete("/api/model-service").json()
        assert [s["action"] for s in back["steps"]] == ["model_service.forget", "workload.remove"]
        _approve(web, back)
        _wait_job(web, back["id"])
        settings = web.get("/api/zorec/settings").json()["settings"]
        assert all(p["preset"] != ms.PRESET for p in settings["providers"])
        assert settings["active"] == "cellar" and settings["fallback"] is None
        assert rt.store.get("secret", f"zorec-{source['id']}") is None
        assert web.get("/api/model-service").json()["application"] is None


def test_a_service_that_runs_can_be_connected_again():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        assert web.post("/api/model-service/connect", json={}).status_code == 404
        job = web.post("/api/model-service", json={"host": "linux:nuc-c", "model": "qwen3-0.6b",
                                                    "use": False}).json()  # fmt: skip
        assert "add it to Zorec's model sources" in job["steps"][2]["effect"]
        _approve(web, job)
        _wait_job(web, job["id"])
        settings = web.get("/api/zorec/settings").json()["settings"]
        assert settings["active"] == "cellar", "only added, not used"
        # Removed by hand in the AI settings; connected again in one job.
        settings["providers"] = [p for p in settings["providers"] if p["preset"] != ms.PRESET]
        settled(web, web.put("/api/zorec/settings", json={"settings": settings}))
        assert not web.get("/api/model-service").json()["connected"]
        job = web.post("/api/model-service/connect", json={}).json()
        assert job["title"] == "Connect the model service to Zorec"
        _approve(web, job)
        _wait_job(web, job["id"])
        assert web.get("/api/model-service").json()["active"]


# -- against fakes of a real service ---------------------------------------------------------


class Logs:
    """A host whose container writes these logs, one per poll."""

    def __init__(self, logs, running=True):
        self.logs, self.running, self.asked = list(logs), running, []

    async def run(self, argv, **_):
        self.asked.append(argv)
        if argv[:2] == ["podman", "inspect"]:
            if self.running is None:
                return Result(argv, 125, "", "no such container")
            state = "true\trunning" if self.running else "false\texited"
            return Result(argv, 0, f"{argv[4]}\t{state}\t0\t{{}}\t\n", "")
        if argv[:2] == ["podman", "logs"]:
            log = self.logs.pop(0) if len(self.logs) > 1 else self.logs[0]
            return Result(argv, 0, "", log)
        if argv[:2] == ["podman", "run"]:  # the TCP check of the application
            return Result(argv, 0, "000", "")
        return Result(argv, 0, "", "")


def _live(monkeypatch, runner):
    """The demo's data, run as if on real systems."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    monkeypatch.setattr(ms, "POLL", 0.0)
    rt.demo = False
    told = []

    async def write(command, patience=10.0):
        return rt.store.apply(command)

    rt.write = write  # type: ignore[method-assign]

    async def progress(job_id, text):
        told.append(text)

    rt.engine.progress = progress  # type: ignore[method-assign]
    rt.backend = SimpleNamespace(linux={"linux:nuc-c": SimpleNamespace(runner=runner)})
    found = load_builtin()["inference"]
    w = found.instantiate("inference", "Inference", {"model": "qwen3.5-4b", "names": "10.0.0.5"},
                          {"api_key": "inference-api-key"})  # fmt: skip
    w.host_id, w.state = "linux:nuc-c", "deploying"
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    rt.store.put("secret", "inference-api-key",
                 rt.vault.inside("inference-api-key", "k" * 48, label="key", owner="workload/x"))  # fmt: skip
    return rt, told


async def test_the_wait_follows_the_download_and_then_runs_the_checks(monkeypatch):
    start = "downloading https://huggingface.co/x/Q.gguf (2.7 GB)\n"
    runner = Logs([start, start + "  a.gguf: 1.4 of 2.7 GB\n",
                   start + "  a.gguf: 2.7 of 2.7 GB\nserving qwen3.5-4b on port 9444\n"])  # fmt: skip
    rt, told = _live(monkeypatch, runner)
    await ms.wait_for_start(rt, {"workload": "inference", "model": "qwen3.5-4b", "job": "j"})
    assert "Downloading Qwen3.5 4B, Q4_K_M: 1.4 of 2.7 GB (51.9 %)" in told
    doc = rt.store.get("workload", "inference")
    assert doc["state"] == "running" and all(t["ok"] for t in doc["tests"])
    assert await ms.action(rt, "verify:model_service.start", {"workload": "inference"})
    assert rt.store.meta(ms.PROGRESS) == "null"
    assert ["podman", "logs", "--tail", "60", "inference-api"] in runner.asked


async def test_a_start_that_fails_or_stands_still_stops_the_job_in_plain_words(monkeypatch):
    p = {"workload": "inference", "model": "qwen3.5-4b"}
    rt, _ = _live(monkeypatch, Logs(["failed: https://huggingface.co/x answered 403\n"]))
    with pytest.raises(
        RuntimeError, match=re.escape("did not start: https://huggingface.co/x answered 403")
    ):
        await ms.wait_for_start(rt, p)
    rt, _ = _live(monkeypatch, Logs([""], running=None))
    with pytest.raises(RuntimeError, match="container of Inference is gone"):
        await ms.wait_for_start(rt, p)
    monkeypatch.setattr(ms, "STALL", 0.0)
    stuck = "downloading https://huggingface.co/x (2.7 GB)\n  a.gguf: 0.5 of 2.7 GB\n"
    rt, _ = _live(monkeypatch, Logs([stuck]))
    with pytest.raises(RuntimeError, match="has not moved for 0 minutes"):
        await ms.wait_for_start(rt, p)
    rt, _ = _live(monkeypatch, Logs([""]))
    with pytest.raises(
        RuntimeError, match=re.escape("did not start within 0 minutes. It stays installed")
    ):
        await ms.wait_for_start(rt, {**p, "patience": -1})


def _service(seen, answer="OK", models=("qwen3.5-4b",)):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get("authorization")))
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": m} for m in models]})
        body = json.loads(request.content)
        assert body["model"] == "qwen3.5-4b" and body["max_tokens"] == 16
        return httpx.Response(200, json={"model": "qwen3.5-4b",
                                         "choices": [{"message": {"content": answer}}]})  # fmt: skip

    return httpx.MockTransport(handle)


async def test_the_service_is_connected_only_after_a_real_answer(monkeypatch):
    rt, _ = _live(monkeypatch, Logs([""]))
    doc = rt.store.get("workload", "inference")
    rt.store.put("workload", "inference", {**doc, "state": "running"})
    printed = json.dumps({"api": "openai", "url": "https://10.0.0.5:9444/v1", "ca_pem": CA,
                          "models": [{"id": "qwen3.5-4b", "context_tokens": 32768,
                                      "default": True}]})  # fmt: skip
    ran = []

    class Ops:
        async def run_command(self, workload, command, service):
            ran.append((workload, command, service))
            return f"{printed}\n"

    rt.backend.backup_ops = Ops
    seen: list = []
    monkeypatch.setattr(ms, "transport", _service(seen))
    # The CA would be checked on a real connection; the fake transport has no TLS.
    result = await ms.connect(rt, {"workload": "inference", "model": "qwen3.5-4b"})
    assert ran == [("inference", ["inference", "connect", "--format", "json"], "api")]
    assert seen == [("GET", "/v1/models", "Bearer " + "k" * 48),
                    ("POST", "/v1/chat/completions", "Bearer " + "k" * 48)]  # fmt: skip
    cfg = rt.ai.provider(result["provider"])
    assert cfg.ca_pem == CA and cfg.context_tokens == 32768 and cfg.local
    assert rt.ai.active == cfg.id and rt.ai.enabled and rt.ai.fallback == "cellar"
    assert rt.vault.reveal(cfg.secret_id) == "k" * 48
    assert await ms.action(rt, "verify:model_service.connect", {"workload": "inference"})
    # And back: Zorec as it was, the copy of the key gone.
    await ms.action(rt, "undo:model_service.connect", result)
    assert rt.ai.active == "cellar" and rt.ai.provider(cfg.id) is None
    assert rt.store.get("secret", cfg.secret_id) is None and ms.load(rt) is None

    monkeypatch.setattr(ms, "transport", _service([], answer=""))
    with pytest.raises(RuntimeError, match="answered without any text"):
        await ms.connect(rt, {"workload": "inference", "model": "qwen3.5-4b"})
    monkeypatch.setattr(ms, "transport", _service([], models=("other",)))
    with pytest.raises(RuntimeError, match=re.escape("does not offer qwen3.5-4b; it offers other")):
        await ms.connect(rt, {"workload": "inference", "model": "qwen3.5-4b"})
    assert ms.load(rt) is None, "nothing is saved for a service that does not answer"


async def test_zorec_gets_the_engine_s_context_capped_by_memory_and_room_to_reply(monkeypatch):
    """Seen live: Zorec was told 32768 tokens while the engine served 1048576, and its
    answers stopped mid-word at 800 tokens."""
    rt, _ = _live(monkeypatch, Logs([""]))
    doc = rt.store.get("workload", "inference")
    rt.store.put("workload", "inference", {**doc, "state": "running"})
    printed = json.dumps({"api": "openai", "url": "https://10.0.0.5:9444/v1", "ca_pem": CA,
                          "models": [{"id": "qwen3.5-4b", "context_tokens": 1048576,
                                      "default": True}]})  # fmt: skip

    class Ops:
        async def run_command(self, workload, command, service):
            return f"{printed}\n"

    rt.backend.backup_ops = Ops
    monkeypatch.setattr(ms, "transport", _service([]))
    result = await ms.connect(rt, {"workload": "inference", "model": "qwen3.5-4b"})
    cfg = rt.ai.provider(result["provider"])
    # nuc-c has 7.8 GB free besides the engine: 65536 tokens fit, 131072 do not.
    assert cfg.context_tokens == 65536
    assert cfg.max_reply_tokens >= 4096 and cfg.max_reply_tokens == 8192

    # What the engine serves counts when it is less than what fits.
    printed = printed.replace("1048576", "16384")
    await ms.action(rt, "undo:model_service.connect", result)
    result = await ms.connect(rt, {"workload": "inference", "model": "qwen3.5-4b"})
    cfg = rt.ai.provider(result["provider"])
    assert cfg.context_tokens == 16384 and cfg.max_reply_tokens == 4096


def test_zorec_says_which_model_it_uses_and_where_it_runs():
    from opstend.zorec.settings import AISettings

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    text = ms.answer_text(rt.ai, None, rt.store)
    assert text.startswith("Zorec answers with rules; no language model is in use.")
    ai = AISettings.model_validate({**rt.ai.model_dump(), "enabled": True})
    assert ms.answer_text(ai, None, rt.store) == (
        "Zorec uses gemma4:26b-a4b-it-q4_K_M from Ollama in the cellar at "
        "http://10.0.20.5:11434/v1, in your network."
    )


# -- a model server of one's own ------------------------------------------------------------

OWN = Path(__file__).parent / "data" / "own-model-server.yaml"


def _own(**changes) -> Adapter:
    raw = yaml.safe_load(OWN.read_text())
    return Adapter.model_validate({**raw, **changes})


def _with_own(rt, found=None):
    found = found or _own()
    rt.store.put("adapter", found.id, found.model_dump(mode="json"))
    return found


def test_an_adapter_of_ones_own_that_meets_the_contract_is_offered():
    fit = ms.contract(_own())
    assert fit.ok and (fit.service, fit.port) == ("server", 8080)
    assert fit.key is not None and fit.key.name == "api_key"
    assert fit.model_kind == "text" and fit.connection is None and fit.names is None
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    _with_own(rt)
    offered = ms.choices(rt, _host(capacity={"cpu_cores": 8, "memory_mb": 16384}))
    own = next(a for a in offered["adapters"] if a["id"] == "own-llama")
    assert own["ok"] and own["model"] == "text" and own["url"] == "http://10.0.0.5:8080/v1"
    assert own["model_default"] == "ggml-org/Qwen3-1.7B-GGUF"
    assert [a["id"] for a in offered["adapters"]][:2] == ["inference", "inference-vulkan"]
    assert [a["id"] for a in offered["adapters"] if a["preselected"]] == ["inference"]
    row = next(c for c in offered["choices"] if c["adapter"] == "own-llama")
    assert row["fits"] and row["memory_mb"] == 3072, "without a model table: the adapter's own"
    assert row["wait"] == "2 hours"


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"provides": []}, "does not say that it provides an AI model"),
        ({"status": "draft"}, "A drafted adapter runs only in a sandbox"),
        (
            {"services": [{"name": "server", "image": "registry.example/llama.cpp:server",
                           "ports": [{"container": 8080, "exposure": "lan"}]}]},
            "The image of its service server is not named by its digest",
        ),
        (
            {"services": [{"name": "server", "image": "r.example/a@sha256:" + "1" * 64,
                           "ports": [{"container": 8080}]}]},
            "No service publishes a TCP port to your network",
        ),
        (
            {"services": [{"name": "server", "image": "r.example/a@sha256:" + "1" * 64,
                           "ports": [{"container": 8080, "exposure": "lan"},
                                     {"container": 9090, "exposure": "lan"}]}]},
            "It publishes 2 ports to your network",
        ),
        (
            {"services": [{"name": "server", "image": "r.example/a@sha256:" + "1" * 64,
                           "ports": [{"container": 8080, "exposure": "public"}]}]},
            "It publishes a port to the internet",
        ),
        (
            {"settings": [{"name": "model", "label": "Model", "type": "string"}]},
            "no secret setting that OpsTend generates for the client key",
        ),
        (
            {"settings": [{"name": "a", "label": "A", "type": "secret", "generate": True},
                          {"name": "b", "label": "B", "type": "secret", "generate": True}]},
            "several generated secrets and none named api_key",
        ),
        (
            {"settings": [{"name": "api_key", "label": "K", "type": "secret", "generate": True},
                          {"name": "licence", "label": "L", "type": "string", "required": True}]},
            "Its setting licence is required and has no default",
        ),
    ],
)  # fmt: skip
def test_an_adapter_that_misses_part_of_the_contract_is_refused_saying_what(changes, said):
    fit = ms.contract(_own(**changes))
    assert not fit.ok and any(said in m for m in fit.missing), fit.missing
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    found = _with_own(rt, _own(**changes))
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        answer = web.post("/api/model-service", json={"host": "linux:nuc-c", "adapter": found.id})
        if not changes.get("provides", True):
            assert answer.status_code == 404
            return
        assert answer.status_code == 409 and said in answer.json()["detail"], answer.text
        offered = web.get("/api/model-service/choices", params={"host": "linux:nuc-c"}).json()
        own = next(a for a in offered["adapters"] if a["id"] == found.id)
        assert not own["ok"] and any(said in m for m in own["missing"])
        assert not any(c["adapter"] == found.id for c in offered["choices"])


def test_an_adapter_of_ones_own_goes_from_install_to_zorec_and_back():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    _with_own(rt)
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        bad = web.post("/api/model-service", json={"host": "linux:nuc-c", "adapter": "own-llama",
                       "url": "http://evil.example:8080/v1"})  # fmt: skip
        assert bad.status_code == 422 and "port 8080" in bad.json()["detail"]
        job = web.post("/api/model-service", json={"host": "linux:nuc-c", "adapter": "own-llama",
                       "url": "http://10.20.10.13:8080/v1/"}).json()  # fmt: skip
        assert [s["action"] for s in job["steps"]] == [
            "workload.deploy", "model_service.start", "model_service.connect"]  # fmt: skip
        assert "answers on port 8080, up to 2 hours" in job["steps"][1]["effect"]
        assert "Ask Own llama.cpp server at http://10.20.10.13:8080/v1" in job["steps"][2]["effect"]
        doc = rt.store.get("workload", "own-llama")
        assert doc["settings"] == {"model": "ggml-org/Qwen3-1.7B-GGUF"}
        assert "LLAMA_API_KEY" in doc["secrets"] and doc["resources"]["memory_mb"] == 3072
        _approve(web, job)
        _wait_job(web, job["id"])
        state = web.get("/api/model-service").json()
        assert state["connected"] and state["active"]
        assert state["application"]["adapter"] == "own-llama"
        settings = web.get("/api/zorec/settings").json()["settings"]
        source = next(p for p in settings["providers"] if p["preset"] == ms.PRESET)
        assert source["url"] == "http://10.20.10.13:8080/v1"
        assert source["model"] == "ggml-org/Qwen3-1.7B-GGUF"
        back = web.delete("/api/model-service").json()
        _approve(web, back)
        _wait_job(web, back["id"])
        assert web.get("/api/model-service").json()["application"] is None


async def test_without_a_model_table_the_wait_is_for_the_port(monkeypatch):
    class Port(Logs):
        def __init__(self, opens_after):
            super().__init__(["loading model\n"])
            self.left = opens_after

        async def run(self, argv, **kw):
            if argv[:2] == ["podman", "run"] and any("telnet://server:8080" in a for a in argv):
                self.asked.append(argv)
                self.left -= 1
                return Result(argv, 0 if self.left < 0 else 7, "000", "")
            return await super().run(argv, **kw)

    runner = Port(opens_after=2)
    rt, told = _live(monkeypatch, runner)
    found = _with_own(rt)
    w = found.instantiate("own-llama", found.name, {}, {"api_key": "inference-api-key"})
    w.host_id, w.state = "linux:nuc-c", "deploying"
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    await ms.wait_for_start(rt, {"workload": "own-llama", "model": "", "job": "j"})
    assert "Waiting for Own llama.cpp server to answer on port 8080 (0 minutes so far)" in told
    assert rt.store.get("workload", "own-llama")["state"] == "running"
    # A container that keeps stopping fails with the end of its log.
    runner = Logs(["error: no such model\n"], running=False)
    rt, _ = _live(monkeypatch, runner)
    _with_own(rt)
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    with pytest.raises(RuntimeError, match=r"stopped before its API answered.*no such model"):
        await ms.wait_for_start(rt, {"workload": "own-llama", "model": ""})


async def test_without_the_action_connection_the_first_model_offered_is_used(monkeypatch):
    rt, _ = _live(monkeypatch, Logs([""]))
    found = _with_own(rt)
    w = found.instantiate("own-llama", found.name, {}, {"api_key": "inference-api-key"})
    w.host_id, w.state = "linux:nuc-c", "running"
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    seen: list = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), request.headers.get("authorization")))
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3-1.7b-q4"}]})
        assert json.loads(request.content)["model"] == "qwen3-1.7b-q4"
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    monkeypatch.setattr(ms, "transport", httpx.MockTransport(handle))
    result = await ms.connect(
        rt, {"workload": "own-llama", "model": "", "url": "http://10.0.0.5:8080/v1"}
    )
    assert seen[0] == ("GET", "http://10.0.0.5:8080/v1/models?scope=cloud", "Bearer " + "k" * 48)
    cfg = rt.ai.provider(result["provider"])
    assert cfg.model == "qwen3-1.7b-q4" and cfg.ca_pem is None and rt.ai.active == cfg.id
    assert ms.load(rt).model == "qwen3-1.7b-q4"


def test_the_example_in_the_docs_meets_the_contract():
    text = (Path(__file__).parent.parent / "docs" / "model-service.md").read_text()
    example = re.search(r"```yaml\n(.*?)```", text, re.S)
    assert example
    fit = ms.contract(Adapter.model_validate(yaml.safe_load(example.group(1))))
    assert fit.ok, fit.missing
    assert (fit.service, fit.port, fit.model_kind, fit.connection) == ("server", 8080, "text", None)


async def test_going_back_restores_the_model_and_the_fallback_used_before(monkeypatch):
    """With a fallback already set, the model used before still becomes the fallback, and
    removing the service brings back both as they were. Found in the lab."""
    rt, _ = _live(monkeypatch, Logs([""]))
    doc = rt.store.get("workload", "inference")
    rt.store.put("workload", "inference", {**doc, "state": "running"})
    printed = json.dumps({"api": "openai", "url": "https://10.0.0.5:9444/v1",
                          "models": [{"id": "qwen3.5-4b", "default": True}]})  # fmt: skip

    class Ops:
        async def run_command(self, workload, command, service):
            return f"{printed}\n"

    rt.backend.backup_ops = Ops
    monkeypatch.setattr(ms, "transport", _service([]))
    ai = rt.ai.model_copy(deep=True)
    ai.providers.append(ai.provider("cellar").model_copy(update={"id": "attic", "label": "Attic"}))
    ai.active, ai.fallback = "cellar", "attic"
    await rt.save_ai(ai)
    result = await ms.connect(rt, {"workload": "inference", "model": "qwen3.5-4b"})
    assert rt.ai.active == result["provider"] and rt.ai.fallback == "cellar"
    await ms.forget(rt, {"workload": "inference"})
    assert (rt.ai.active, rt.ai.fallback) == ("cellar", "attic")


async def test_without_a_model_a_gateway_s_model_in_your_network_is_taken(monkeypatch):
    seen: list = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "codex:default", "class": "subscription"},
                        {"id": "local:qwen3.5-4b", "class": "local"},
                        {"id": "subscription:high", "alias": True},
                    ]
                },
            )
        assert json.loads(request.content)["model"] == "local:qwen3.5-4b"
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    monkeypatch.setattr(ms, "transport", httpx.MockTransport(handle))
    cfg = ProviderConfig(id="gw", label="Gateway", kind=Kind.OPENAI, url="https://gw:9445/v1")
    result = await ms.check(cfg, "k" * 48)
    assert seen[0] == "https://gw:9445/v1/models?scope=cloud"
    assert cfg.model == "local:qwen3.5-4b"
    assert result["models"] == ["local:qwen3.5-4b", "codex:default"], "never an alias"
    assert cfg.model_classes == {"local:qwen3.5-4b": "local", "codex:default": "subscription"}


def test_the_ai_gateway_is_offered_but_never_chosen_by_itself():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    for host in (_host(), _host(capacity={"cpu_cores": 16, "memory_mb": 65536})):
        offered = ms.choices(rt, host)
        ids = [a["id"] for a in offered["adapters"]]
        assert set(ms.GATEWAYS) <= set(ids)
        assert not [a for a in offered["adapters"] if a["preselected"] and a["id"] in ms.GATEWAYS]
        assert _first(offered)[0] == ["inference"]


def test_the_gateway_s_engine_gets_a_local_model_that_fits_the_host():
    """Regression (found in the lab): the gateway's engine always got the adapter's default
    model, whatever the host had, and the card offered no choice."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    adapters = load_builtin()
    for name in ("inference-gateway", "inference-gateway-vulkan"):
        fit = ms.contract(adapters[name])
        assert fit.ok and fit.local and fit.model_kind == "table"
        assert fit.model.name == ms.LOCAL_MODEL_SETTING
        assert fit.beside() == (1024, ["gateway"]), "the gateway's own share"
        assert all(ms.entry(o, name) for o in fit.model.options)
    remote = ms.contract(adapters["inference-gateway-remote"])
    assert remote.ok and remote.model is None and remote.model_kind == "none"

    def gateway(offered, name="inference-gateway"):
        return {c["model"]: c for c in offered["choices"] if c["adapter"] == name}

    # 9 GB: 7833 MB usable minus 700 in use. The 4B model needs 6144 + 512 alone, and
    # 1024 more beside the engine: it fits the model service, not the gateway.
    mid = _host(capacity={"cpu_cores": 8, "memory_mb": 9216})
    offered = ms.choices(rt, mid)
    plain = {c["model"]: c for c in offered["choices"] if c["adapter"] == "inference"}
    assert plain["qwen3.5-4b"]["fits"] and plain["qwen3.5-4b"]["preselected"]
    found = gateway(offered)
    assert set(found) == {"qwen3.5-4b", "qwen3-0.6b"}
    assert found["qwen3.5-4b"]["memory_mb"] == 6144 + ms.MARGIN_MB + 1024
    assert not found["qwen3.5-4b"]["fits"] and "memory" in found["qwen3.5-4b"]["reasons"][0]
    assert found["qwen3-0.6b"]["fits"] and found["qwen3-0.6b"]["memory_mb"] == 1024 + 512 + 1024
    assert not any(c["preselected"] for c in found.values()), "none when only the test fits"
    said = "The memory includes 1024 MB for the services beside the model (gateway)."
    assert said in found["qwen3-0.6b"]["notes"]
    assert not any("beside" in n for c in plain.values() for n in c["notes"])
    remote_rows = [c for c in offered["choices"] if c["adapter"] == "inference-gateway-remote"]
    assert [c["model"] for c in remote_rows] == [""] and not remote_rows[0]["preselected"]

    # 16 GB: the 4B model fits beside the gateway and is chosen first; never the test model.
    found = gateway(ms.choices(rt, _host(capacity={"cpu_cores": 8, "memory_mb": 16384})))
    assert found["qwen3.5-4b"]["fits"] and found["qwen3.5-4b"]["preselected"]
    assert not found["qwen3-0.6b"]["preselected"]

    # With a GPU and 64 GB the GPU gateway starts with the 35B model; nothing fits a tiny host.
    amd = {"kind": "gpu", "id": "/dev/dri/renderD128", "name": "AMD Radeon 8060S"}
    big = _host(capacity={"cpu_cores": 16, "memory_mb": 65536}, devices=[amd])
    found = gateway(ms.choices(rt, big), "inference-gateway-vulkan")
    assert [m for m, c in found.items() if c["preselected"]] == ["qwen4-35b-a3b"]
    assert found["qwen3.6-35b-a3b"]["memory_mb"] == 28672 + 512 + 1024
    tiny = _host(capacity={"cpu_cores": 2, "memory_mb": 2048})
    found = gateway(ms.choices(rt, tiny))
    assert not any(c["fits"] or c["preselected"] for c in found.values())


def test_the_gateway_is_installed_with_its_local_model_and_zorec_takes_its_default():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        host = rt.store.get("host", "linux:nuc-c")
        rt.store.put(
            "host",
            "linux:nuc-c",
            {**host, "capacity": {**host["capacity"], "memory_mb": 16384},
             "usage": {**(host.get("usage") or {}), "memory_mb": 1000}},
        )  # fmt: skip
        too_big = web.post("/api/model-service", json={"host": "linux:nuc-c",
                           "adapter": "inference-gateway", "model": "qwen3.6-35b-a3b"})  # fmt: skip
        assert too_big.status_code == 422, "not a local model of the CPU gateway"
        job = web.post(
            "/api/model-service",
            json={"host": "linux:nuc-c", "adapter": "inference-gateway", "model": "qwen3.5-4b"},
        )
        assert job.status_code == 200, job.text
        steps = job.json()["steps"]
        doc = rt.store.get("workload", "inference-gateway")
        assert doc["settings"]["local_model"] == "qwen3.5-4b" and "model" not in doc["settings"]
        assert doc["resources"]["memory_mb"] == 6144 + ms.MARGIN_MB + 1024
        start, connect = steps[1]["params"], steps[2]["params"]
        assert start["patience"] == ms.patience(ms.entry("qwen3.5-4b"))
        # The gateway names it local:qwen3.5-4b: Zorec takes the model it marks as default.
        assert connect["model"] == "" and "marks as its default" in steps[2]["effect"]


def test_gateway_without_engine_can_be_prepared_before_connecting_zorec():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        result = web.post(
            "/api/model-service",
            json={"host": "linux:nuc-c", "adapter": "inference-gateway-remote"},
        )
        assert result.status_code == 200, result.text
        assert [step["action"] for step in result.json()["steps"]] == [
            "workload.deploy",
            "model_service.start",
        ]


# -- one step: an engine, the gateway, and Zorec ---------------------------------------------


def test_one_step_installs_the_engine_and_the_gateway_and_zorec_uses_the_model():
    """Seen live: the gateway went in first, and Zorec failed five times in three hours
    because nothing said an engine was needed too."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        offered = web.get("/api/model-service/choices", params={"host": "linux:host-b"}).json()
        engines = {(c["adapter"], c["model"]): c for c in offered["engines"]}
        chosen = next(c for c in offered["engines"] if c["preselected"])
        assert (chosen["adapter"], chosen["model"]) == ("inference-engine", "qwen3.5-4b")
        assert chosen["fits"] and chosen["context"] >= 32768 and chosen["speed"]
        assert chosen["memory_mb"] == chosen["need_mb"] + ms.MARGIN_MB
        gpu = engines[("inference-engine-vulkan", "qwen4-35b-a3b")]
        assert not gpu["fits"] and "85 %" in gpu["reasons"][0]
        # The gateway comes along: its memory is kept free beside the engine.
        assert (
            chosen["budget_mb"]
            < 0.85 * ms.hardware(rt, rt.store.get("host", "linux:host-b")).ram_free_mb
        )
        assert offered["gateway"] is None, "there is no gateway yet: one is installed with it"

        too_big = web.post("/api/model-service/setup",
                           json={"host": "linux:host-b", "adapter": "inference-engine-vulkan",
                                 "model": "qwen4-35b-a3b"})  # fmt: skip
        assert too_big.status_code == 409, too_big.text
        job = web.post("/api/model-service/setup",
                       json={"host": "linux:host-b", "model": "qwen3.5-4b"}).json()  # fmt: skip
        assert [s["action"] for s in job["steps"]] == [
            "workload.deploy", "model_service.start",
            "workload.deploy", "model_service.start", "model_service.connect",
        ]  # fmt: skip
        engine = rt.store.get("workload", job["steps"][0]["params"]["workload"])
        gateway = rt.store.get("workload", job["steps"][2]["params"]["workload"])
        assert engine["adapter"] == "inference-engine" and gateway["adapter"] == ms.GATEWAY_REMOTE
        assert engine["settings"]["model"] == "qwen3.5-4b"
        assert engine["settings"]["context"] == chosen["context"]
        assert engine["resources"]["memory_mb"] == chosen["memory_mb"]
        assert gateway["host_id"] == engine["host_id"] == "linux:host-b"
        assert job["steps"][4]["params"]["model"] == "local:qwen3.5-4b"
        assert job["steps"][4]["params"]["workload"] == gateway["id"]
        _approve(web, job)
        _wait_job(web, job["id"])

        state = web.get("/api/model-service").json()
        assert state["connected"] and state["active"]
        assert state["managed"]["workload"] == gateway["id"]
        [shown] = state["engines"]
        assert shown["id"] == engine["id"] and shown["model"] == "qwen3.5-4b"
        assert shown["host_name"] == "host-b" and shown["context"] == chosen["context"]
        assert shown["checks"]["all"] and shown["checks"]["ok"] == shown["checks"]["all"]
        assert state["gateway"]["id"] == gateway["id"]
        assert state["gateway"]["state"] == "running"

        # Another model on another host joins the same gateway.
        offered = web.get("/api/model-service/choices", params={"host": "linux:nuc-c"}).json()
        assert offered["gateway"]["id"] == gateway["id"]
        job = web.post("/api/model-service/setup",
                       json={"host": "linux:nuc-c", "adapter": "inference-engine",
                             "model": "qwen3-0.6b", "use": False}).json()  # fmt: skip
        assert [s["action"] for s in job["steps"]] == [
            "workload.deploy", "model_service.start", "workload.rewire",
        ], "Zorec keeps its model: the new one is only offered by the gateway"  # fmt: skip
        assert job["steps"][2]["params"]["workload"] == gateway["id"]


def test_through_the_gateway_zorec_gets_the_context_the_engine_serves():
    """Seen live: the gateway lists a local model with the table's context (4096) while
    its engine serves what OpsTend set (16384)."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    adapters = load_builtin()
    engine = adapters["inference-engine"].instantiate(
        "inference-engine", "Inference engine (CPU)",
        {"model": "qwen3-0.6b", "names": "10.20.10.13", "context": 16384}, {"api_key": "k"},
    )  # fmt: skip
    engine.host_id, engine.state = "linux:nuc-c", "running"
    rt.store.put("workload", engine.id, engine.model_dump(mode="json"))
    gateway = adapters[ms.GATEWAY_REMOTE].instantiate(
        "gw", "AI gateway (engines elsewhere)", {"names": "10.20.10.13"}, {}
    )
    gateway.host_id, gateway.state = "linux:nuc-c", "running"
    doc = gateway.model_dump(mode="json")
    doc["wiring"] = [{"slot": "ai-engine", "provider": "inference-engine", "index": 1}]
    assert ms.engine_of(rt, doc, "local:qwen3-0.6b")["id"] == "inference-engine"
    assert ms.context_for(rt, doc, "local:qwen3-0.6b", 4096) == 16384
    # Without a wired engine what the gateway says counts.
    assert ms.context_for(rt, {**doc, "wiring": []}, "local:qwen3-0.6b", 4096) == 4096


def test_a_gateway_may_have_one_port_for_person_keys_that_it_names():
    image = "r.example/a@sha256:" + "1" * 64
    ports = [{"container": 8080, "exposure": "lan"}, {"container": 9447, "exposure": "public"}]
    named = {"services": [{"name": "server", "image": image, "ports": ports,
                           "env": [{"name": "GATEWAY_PUBLIC_PORT", "value": "9447"}]}]}  # fmt: skip
    fit = ms.contract(_own(**named))
    assert fit.ok, fit.missing
    assert (fit.service, fit.port) == ("server", 8080)
    other = {"services": [{"name": "server", "image": image, "ports": ports,
                           "env": [{"name": "GATEWAY_PUBLIC_PORT", "value": "9448"}]}]}  # fmt: skip
    assert not ms.contract(_own(**other)).ok
    unnamed = {"services": [{"name": "server", "image": image, "ports": ports}]}
    assert not ms.contract(_own(**unnamed)).ok
