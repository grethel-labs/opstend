"""The model catalog (opstend.model_catalog): shipped models, candidates the engines found,
and the gate between a candidate and an installation."""

# ruff: noqa: F811 - pytest fixtures are redefined as arguments
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from opstend import model_catalog as mc
from opstend import model_service as ms
from test_ai_engines import Fleet, fleet  # noqa: F401 - fixture
from test_service_uses import world  # noqa: F401 - fixture

REPO = "owner/model"
COMMIT = "a" * 40
SHA = "b" * 64


def candidate(**over: Any) -> dict[str, Any]:
    return {
        "registry": "huggingface", "repository": REPO, "reference": "main", "revision": COMMIT,
        "publisher": "owner", "license": "apache-2.0", "checked_at": "2026-12-13T10:00:00Z",
        "state": "fresh", "installable": False, "admission": "pending",
        "admission_reason": "waits",
        "requirements": {"architecture": "qwen4", "context_tokens": 262144},
        "artifacts": [{"file": "a.gguf", "size_bytes": 10, "sha256": SHA, "pin_state": "pinned",
                       "malware_scan": {"state": "incomplete_coverage", "scanner": "ClamAV"}}],
        **over,
    }  # fmt: skip


class Engine:
    """What the engine's control API answers, and what it was asked."""

    def __init__(self) -> None:
        self.found: list[dict[str, Any]] = [candidate()]
        self.verification: dict[str, Any] = {"state": "idle"}
        self.asked: list[tuple[str, str, Any]] = []
        self.refresh_status = 202
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.asked.append((request.method, request.url.path, body))
        assert request.headers["authorization"] == "Bearer engine-key"
        if self.down:
            raise httpx.ConnectError("down")
        if request.url.path == "/control/v1/models" and request.method == "GET":
            return httpx.Response(200, json={"models": [], "discovery": self.found,
                                             "discovery_verification": self.verification})  # fmt: skip
        if request.url.path == "/control/v1/templates":
            return httpx.Response(200, json={"templates": [{"name": "chatml"}, {"name": "qwen4"}]})
        if request.url.path == "/control/v1/admission":
            self.verification = {"state": "checking", **body}
            return httpx.Response(202, json=self.verification)
        if request.url.path == "/control/v1/discovery/refresh":
            return httpx.Response(self.refresh_status, json={"state": "refreshing"})
        if request.url.path == "/control/v1/models":
            return httpx.Response(202, json={"id": "m", "state": "downloading"})
        return httpx.Response(404, json={"error": "no such endpoint"})


@pytest.fixture
async def engine(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> Engine:
    fleet.engine("engine-a")
    await fleet.refresh()
    served = Engine()
    monkeypatch.setattr(ms, "transport", httpx.MockTransport(served))
    monkeypatch.setattr(ms, "workload_key", lambda rt, wid: "engine-key")
    return served


def verified(**over: Any) -> dict[str, Any]:
    return {"state": "done", "repository": REPO, "revision": COMMIT, "files": ["a.gguf"],
            "artifacts_verified": True,
            "artifacts": [{"sha256": SHA, "size_bytes": 10, "state": "passed",
                           "malware_scan": {"state": "no_findings", "scanner": "YARA-X",
                                            "scanner_version": "1.25.0", "rules_version": "r1",
                                            "scanned_at": "2026-12-13T10:01:00Z",
                                            "covered_bytes": 10, "internal": "hidden"}}],
            **over}  # fmt: skip


def test_the_shipped_models_are_always_there(world):
    shipped = mc.curated(world.rt)
    ids = [m["id"] for m in shipped]
    assert "qwen4-35b-a3b" in ids and all(m["size"] > 0 for m in shipped)


async def test_a_discovered_candidate_shows_its_origin_and_that_nothing_is_admitted(fleet, engine):
    built = await mc.build(fleet.rt)
    [report] = built["engines"]
    assert report["state"] == "ok"
    [one] = report["candidates"]
    assert (one["repository"], one["revision"], one["publisher"], one["license"]) == (
        REPO, COMMIT, "owner", "apache-2.0")  # fmt: skip
    assert one["admission"] == "pending" and one["may_install"] is False
    assert one["artifacts"][0]["malware_scan"]["state"] == "incomplete_coverage"
    assert built["shipped"] and built["fallback"] is False
    assert report["templates"] == ["chatml", "qwen4"]


async def test_a_registry_that_does_not_answer_keeps_the_shipped_models(fleet, engine):
    engine.found = [candidate(state="stale", error="Hugging Face metadata unavailable")]
    built = await mc.build(fleet.rt)
    assert built["fallback"] is True and built["shipped"]
    engine.down = True
    built = await mc.build(fleet.rt)
    assert built["engines"][0]["state"] == "unreachable" and built["fallback"] is True
    assert built["shipped"]


async def test_the_scan_record_shows_only_what_is_meant_to_be_shown(fleet, engine):
    engine.verification = verified()
    engine.found = [candidate(admission="verified")]
    [one] = (await mc.build(fleet.rt))["engines"][0]["candidates"]
    scan = one["verification"]["artifacts"][0]["malware_scan"]
    assert scan["covered_bytes"] == 10 and scan["rules_version"] == "r1" and "internal" not in scan
    assert one["may_install"] is True
    # An engine that still says "pending" for everything (older release): its check counts.
    engine.found = [candidate()]
    [older] = (await mc.build(fleet.rt))["engines"][0]["candidates"]
    assert older["admission"] == "verified"
    engine.verification = verified(state="checking", artifacts_verified=False)
    [older] = (await mc.build(fleet.rt))["engines"][0]["candidates"]
    assert older["admission"] == "checking" and older["may_install"] is False
    engine.verification = verified(artifacts_verified=False)
    [older] = (await mc.build(fleet.rt))["engines"][0]["candidates"]
    assert older["admission"] == "blocked"


async def test_nothing_is_installable_before_admission(fleet, engine):
    wanted = {"repository": REPO, "revision": COMMIT, "file": "a.gguf", "template": "chatml"}
    with pytest.raises(PermissionError):
        await mc.install(fleet.rt, "engine-a", wanted)
    assert not [a for a in engine.asked if a[1] == "/control/v1/models" and a[0] == "POST"]
    # Another revision, a failed check, one still running, a file outside the verified set:
    for verification in (
        verified(revision="c" * 40),
        verified(artifacts_verified=False),
        verified(state="checking"),
    ):
        engine.verification = verification
        with pytest.raises(PermissionError):
            await mc.install(fleet.rt, "engine-a", wanted)
    engine.verification = verified()
    with pytest.raises(PermissionError):
        await mc.install(fleet.rt, "engine-a", {**wanted, "artifacts": [{"file": "other.gguf"}]})
    assert not [a for a in engine.asked if a[0] == "POST" and a[1] == "/control/v1/models"]


async def test_after_admission_the_engine_is_asked_to_add_it(fleet, engine):
    wanted = {"repository": REPO, "revision": COMMIT, "file": "a.gguf", "template": "chatml"}
    sent = await mc.admit(fleet.rt, "engine-a", REPO, COMMIT, ["a.gguf"])
    assert sent["state"] == "checking"
    engine.verification = verified()  # the engine finished
    done = await mc.install(fleet.rt, "engine-a", wanted)
    assert done["state"] == "downloading"
    [(_, _, body)] = [a for a in engine.asked if a[0] == "POST" and a[1] == "/control/v1/models"]
    assert body["revision"] == COMMIT and body["template"] == "chatml"
    # The context follows the model's own metadata (262144), within the engine's window.
    assert body["context_max"] == 262144 and 1024 <= body["context"] <= 262144


async def test_admission_and_refresh_take_valid_requests_only(fleet, engine):
    for revision in ("main", "A" * 40):
        with pytest.raises(ValueError):
            await mc.admit(fleet.rt, "engine-a", REPO, revision, ["a.gguf"])
    with pytest.raises(ValueError):
        await mc.admit(fleet.rt, "engine-a", REPO, COMMIT, ["../a.gguf"])
    with pytest.raises(LookupError):
        await mc.admit(fleet.rt, "nobody", REPO, COMMIT, ["a.gguf"])
    assert (await mc.refresh(fleet.rt, "engine-a"))["state"] == "refreshing"
    engine.refresh_status = 404  # an engine of an older release
    assert (await mc.refresh(fleet.rt, "engine-a"))["state"] == "unsupported"


async def test_hosted_models_show_what_the_gateway_says_and_never_more(fleet, monkeypatch):
    from opstend.zorec.providers import Kind, ProviderConfig

    fleet.rt.ai.providers.append(ProviderConfig(
        id="gw", label="Gateway", kind=Kind.OPENAI, preset=ms.PRESET, url="https://10.0.0.9:9445/v1",
        model="gemini-3", local=False))  # fmt: skip
    fleet.rt.ai.providers.append(
        ProviderConfig(id="other", label="Not ours", kind=Kind.OPENAI, url="https://api.example/v1")
    )

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models" and request.url.params["scope"] == "cloud"
        return httpx.Response(200, json={"data": [
            {"id": "local:q", "class": "local"},
            {"id": "gemini-3", "class": "subscription", "backend": "gemini",
             "catalog_state": "stale", "catalog_access": "account",
             "catalog_checked_at": "2026-12-13T09:00:00Z"},
            {"id": "gpt-x", "class": "cloud", "backend": "openai"},
            {"id": "gone", "class": "cloud", "visible": False},
        ]})  # fmt: skip

    monkeypatch.setattr(ms, "transport", httpx.MockTransport(handle))
    [gateway] = await mc.hosted(fleet.rt)
    by = {m["id"]: m for m in gateway["models"]}
    assert set(by) == {
        "gemini-3",
        "gpt-x",
    }  # local models are the engines'; hidden ones stay hidden
    assert by["gemini-3"]["state"] == "stale" and by["gemini-3"]["access"] == "account"
    assert by["gemini-3"]["selected"] and not by["gpt-x"]["selected"]
    # A gateway that said nothing about a model is shown as unknown and unconfirmed.
    assert by["gpt-x"]["state"] == "unknown" and by["gpt-x"]["access"] == "unconfirmed"
    assert fleet.rt.ai.provider("gw").model == "gemini-3"  # reading changes nothing
    assert gateway["selection"] == {"model": "gemini-3", "listed": True}
    # The model retires: it is reported as unavailable, and nothing is switched.
    monkeypatch.setattr(
        ms,
        "transport",
        httpx.MockTransport(
            lambda r: httpx.Response(200, json={"data": [{"id": "gpt-x", "class": "cloud"}]})
        ),
    )
    [gateway] = await mc.hosted(fleet.rt)
    assert gateway["selection"] == {"model": "gemini-3", "listed": False}
    assert fleet.rt.ai.provider("gw").model == "gemini-3"
