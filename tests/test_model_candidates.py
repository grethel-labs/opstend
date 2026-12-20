"""Discovered model candidates (docs/design-model-candidates.md, "Interfaces"). The engine
is a fake that follows its control API; the real one is for the live test."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend import engine_control
from opstend import model_candidates as mc
from opstend import model_replace as mr
from opstend import model_table as mt
from opstend.api.app import build_app
from test_model_replace import Engine, Model, _direct, _setup
from test_model_table import UNCENSORED

REPO = "acme/finetune-GGUF"
REV = "b" * 40
MODEL_SHA = "1" * 64
DRAFT_SHA = "2" * 64
FILE = "finetune-Q4_K_M.gguf"
HEAD = "mtp-finetune-Q4_K_M.gguf"


def clam(state="pending"):
    return {"state": state, "scanner": "ClamAV", "secret": "not passed"}


def candidate(**over):
    return {
        "registry": "huggingface", "repository": REPO, "reference": "main", "revision": REV,
        "publisher": "acme", "license": "apache-2.0", "checked_at": "2026-12-20T01:00:00Z",
        "state": "fresh", "installable": False, "admission": "pending",
        "admission_reason": "await verification", "extra": "not passed",
        "requirements": {"architecture": "qwen4", "context_tokens": 4096, "cpu": None},
        "artifacts": [{"file": FILE, "size_bytes": 10, "sha256": MODEL_SHA,
                       "pin_state": "pinned", "malware_scan": clam()}],
        **over,
    }  # fmt: skip


def checked(sha, state="passed", at="2026-12-20T02:00:00+00:00"):
    return {
        "url": "https://huggingface.co/secret", "sha256": sha, "size_bytes": 10, "state": state,
        "origin": "registry", "checks": {},
        "malware_scan": {"state": "no_findings", "scanner": "YARA-X", "scanner_version": "1.25.0",
                         "rules_version": "2026.12", "rules_sha256": "9" * 64,
                         "rules_published_at": "2026-12-01", "scanned_at": at, "covered_bytes": 10,
                         "findings": []},
    }  # fmt: skip


def verification(shas=(MODEL_SHA, DRAFT_SHA), **over):
    return {
        "state": "done", "repository": REPO, "revision": REV, "files": [FILE, HEAD],
        "artifacts_verified": True, "installable": False,
        "artifacts": [checked(s) for s in shas], **over,
    }  # fmt: skip


def listed(v=None, **over):
    return {"discovery": [candidate()], "discovery_verification": v or {"state": "idle"}, **over}


def entry(**over):
    pin = {"repository": REPO, "revision": REV, "size": 10}
    return {"id": "finetune", **pin, "file": FILE, "sha256": MODEL_SHA,
            "draft": {**pin, "file": HEAD, "sha256": DRAFT_SHA}, **over}  # fmt: skip


def test_the_answer_passes_only_the_contracts_keys():
    found = mc.discovery(listed(verification()), [REPO])
    assert found["approved"] == [REPO] and found["scanner_ready"] is True
    one = found["candidates"][0]
    assert set(one) == {"repository", "reference", "revision", "publisher", "license",
                        "checked_at", "state", "error", "admission", "admission_reason",
                        "requirements", "artifacts"}  # fmt: skip
    assert one["requirements"] == {"architecture": "qwen4", "context_tokens": 4096}
    assert one["artifacts"][0]["malware_scan"] == {"state": "pending", "scanner": "ClamAV"}
    v = found["verification"]
    assert v["verified"] is True and v["files"] == [FILE, HEAD] and v["error"] is None
    assert set(v["artifacts"][0]) == {"sha256", "size_bytes", "state", "reason", "origin",
                                      "malware_scan"}  # fmt: skip
    assert "rules_sha256" not in v["artifacts"][0]["malware_scan"]


@pytest.mark.parametrize("said, ready", [("idle", True), ("scanner_disabled", False)])
def test_no_verification_without_one_and_no_scanner_without_rules(said, ready):
    found = mc.discovery(listed({"state": said}), [])
    assert found["verification"] is None and found["scanner_ready"] is ready


@pytest.mark.parametrize(
    "answer",
    [{}, {"discovery": None}, {"discovery": "x", "discovery_verification": []},
     {"discovery": [None, {"artifacts": [None], "requirements": 3}]}],
)  # fmt: skip
def test_an_engine_without_or_with_a_broken_listing_is_closed_not_broken(answer):
    found = mc.discovery(answer, [])
    assert found["scanner_ready"] is False and found["verification"] is None
    assert mc.admission("e", answer, entry()) is None


def test_a_verified_set_admits_the_entry():
    assert mc.admission("e", listed(verification()), entry()) == {
        "engine": "e", "repository": REPO, "revision": REV, "rules_version": "2026.12",
        "scanned_at": "2026-12-20T02:00:00+00:00",
    }  # fmt: skip


@pytest.mark.parametrize(
    "said, wanted",
    [
        ({"state": "idle"}, entry()),
        ({"state": "scanner_disabled"}, entry()),
        (verification(state="checking"), entry()),
        (verification(artifacts_verified=False), entry()),
        (verification(repository="other/repo"), entry()),
        (verification(revision="c" * 40), entry()),
        (verification(shas=(MODEL_SHA,)), entry()),  # the draft head was not verified
        (verification(artifacts=[checked(MODEL_SHA), checked(DRAFT_SHA, "findings")]), entry()),
        (verification(), entry(artifacts=[{"sha256": "3" * 64}])),
    ],
)
def test_anything_less_does_not(said, wanted):
    assert mc.admission("e", listed(said), wanted) is None


# -- the API ----------------------------------------------------------------------------


class Discovering(Engine):
    def __init__(self):
        super().__init__()
        self.said: dict = {"state": "idle"}
        self.answer: tuple[int, dict] = (202, {})

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in ("/control/v1/discovery/refresh", "/control/v1/admission"):
            self.calls.append((request.method, path, json.loads(request.content or b"null")))
            return httpx.Response(self.answer[0], json=self.answer[1])
        found = super().handler(request)
        if request.method == "GET":
            data = json.loads(found.content) | listed(self.said)
            return httpx.Response(200, json=data)
        return found


@pytest.fixture
def app(monkeypatch):
    engine = Discovering()
    rt = _setup(monkeypatch, engine, Model(engine))
    doc = rt.store.get("workload", "inference-qwen4")
    doc["settings"]["hub_catalog"] = f"{REPO}, other/repo@v1"
    rt.store.put("workload", doc["id"], doc)

    async def inspect(repository, revision=""):
        return {"repository": repository, "revision": revision or REV, "license": "apache-2.0",
                "files": [{"file": FILE, "size": 10, "sha256": MODEL_SHA, "kind": "model",
                           "quantization": "Q4_K_M"},
                          {"file": HEAD, "size": 10, "sha256": DRAFT_SHA, "kind": "draft",
                           "quantization": "Q4_K_M"}]}  # fmt: skip

    monkeypatch.setattr(mt, "inspect", inspect)
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        yield rt, engine, web


def add_body(**over):
    return {"repository": REPO, "revision": REV, "file": FILE, "draft": HEAD, "id": "finetune",
            "like": "qwen4-35b-a3b", "engine": "inference-qwen4", "discovered": True,
            **over}  # fmt: skip


def test_the_table_shows_each_engines_candidates(app):
    _, _, web = app
    found = web.get("/api/model-table").json()["engines"][0]["discovery"]
    assert found["approved"] == [REPO, "other/repo@v1"]
    assert found["candidates"][0]["repository"] == REPO and found["verification"] is None


def test_refresh_and_admit_call_the_engine_and_admit_is_audited(app):
    rt, engine, web = app
    answer = web.post("/api/model-table/refresh", json={"engine": "inference-qwen4"})
    assert answer.status_code == 202
    assert answer.json() == {"engine": "inference-qwen4", "state": "refreshing"}
    body = {"engine": "inference-qwen4", "repository": REPO, "revision": REV, "files": [FILE]}
    answer = web.post("/api/model-table/admit", json=body)
    assert answer.status_code == 202 and answer.json() == {**body, "state": "checking"}
    assert engine.calls[-1] == ("POST", "/control/v1/admission",
                                {"repository": REPO, "revision": REV, "files": [FILE]})  # fmt: skip
    record = [e for e in rt.audit.entries() if e["action"] == "model_table.admit"]
    assert record and record[0]["target"] == "workload/inference-qwen4"


@pytest.mark.parametrize(
    "said, status", [(400, 422), (409, 409), (404, 409), (500, 502), (401, 502)]
)
def test_the_engines_refusal_becomes_the_apis_status(app, said, status):
    _, engine, web = app
    engine.answer = (said, {"error": "no"})
    body = {"engine": "inference-qwen4", "repository": REPO, "revision": REV, "files": [FILE]}
    for path, sent in (("admit", body), ("refresh", {"engine": "inference-qwen4"})):
        answer = web.post(f"/api/model-table/{path}", json=sent)
        assert answer.status_code == status, answer.text
        assert answer.json()["detail"]


@pytest.mark.parametrize(
    "over",
    [{"repository": "nope"}, {"repository": "a/.."}, {"revision": "main"}, {"files": []},
     {"files": ["x.bin"]}, {"files": ["../x.gguf"]}, {"files": [FILE] * 17}],
)  # fmt: skip
def test_a_bad_admit_request_does_not_reach_the_engine(app, over):
    _, engine, web = app
    body = {"engine": "inference-qwen4", "repository": REPO, "revision": REV, "files": [FILE]}
    assert web.post("/api/model-table/admit", json=body | over).status_code == 422
    assert not [c for c in engine.calls if c[0] == "POST"]


def test_an_unknown_engine_is_404(app):
    _, _, web = app
    for name in ("", "nope"):
        assert web.post("/api/model-table/refresh", json={"engine": name}).status_code == 404


def test_a_discovered_add_needs_the_engines_verification(app):
    _, engine, web = app
    assert web.post("/api/model-table", json=add_body()).status_code == 409
    engine.said = verification(shas=(MODEL_SHA,))
    assert web.post("/api/model-table", json=add_body()).status_code == 409
    assert web.post("/api/model-table", json=add_body(revision="")).status_code == 422
    engine.said = verification()
    answer = web.post("/api/model-table", json=add_body())
    assert answer.status_code == 200, answer.text
    step = answer.json()["steps"][0]
    assert step["params"]["admission"]["rules_version"] == "2026.12"


def test_a_manual_add_stays_as_before(app):
    _, _, web = app
    answer = web.post("/api/model-table", json=add_body(discovered=False))
    assert answer.status_code == 200, answer.text
    assert "admission" not in answer.json()["steps"][0]["params"]


def test_a_discovered_add_fails_closed_when_the_engine_does_not_answer(app, monkeypatch):
    _, _, web = app

    def gone(rt, wid):
        def refuse(request):
            raise httpx.ConnectError("refused")

        return engine_control.Control("https://x:1", "k", "", httpx.MockTransport(refuse))

    monkeypatch.setattr(engine_control, "control_for", gone)
    assert web.post("/api/model-table", json=add_body()).status_code == 502


def test_the_entry_keeps_the_admission_also_after_a_later_download(monkeypatch):
    engine = Engine()
    rt = _direct(_setup(monkeypatch, engine, Model(engine)))
    new = mt.check_entry({**UNCENSORED, "id": "finetune"})
    record = {"engine": "inference-qwen4", "rules_version": "2026.12"}
    p = {"workload": "inference-qwen4", "entry": new, "by": "owner", "admission": record}
    asyncio.run(mr.add(rt, p))
    assert rt.store.get(mt.KIND, "finetune")["checks"]["admission"] == record

    async def download(rt, p, entry):
        return {"checks": {"structure": "ok"}}

    monkeypatch.setattr(mr, "_download", download)
    asyncio.run(
        mr.prepare(rt, {"workload": "inference-qwen4", "to": "finetune", "profile": "long"})
    )
    assert rt.store.get(mt.KIND, "finetune")["checks"] == {"structure": "ok", "admission": record}
