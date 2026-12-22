"""What a console sends to Zorec loses the values of the reached applications' secrets,
whatever they are called and wherever they stand."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from opstend.api import zorec_api
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.secrets import MissingKey
from opstend.zorec.assistant import ConsoleAnswer
from opstend.zorec.commands import REDACTED, redact

APP = "container:linux:host-b:media-library-app"


def test_known_values_go_under_any_name_and_bare():
    value = "made-up-lab-value-41"  # made up for the test
    out = redact(f"TMDB_KEY={value}\nlisten 8080\n{value}\n", [value, "on"])
    assert value not in out
    assert out.count(REDACTED) == 2
    assert "listen 8080" in out  # a short known value ("on") leaves the output readable


def test_the_longer_value_goes_first():
    out = redact("abcd-efgh-ijkl", ["abcd", "abcd-efgh-ijkl"])
    assert out == REDACTED


@pytest.fixture
def lab(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    seen: dict[str, object] = {}

    async def help_(provider, question, target, output, lang, history, **kw):
        seen.update(question=question, output=output, history=history)
        return ConsoleAnswer("ok", [])

    monkeypatch.setattr(zorec_api, "console_help", help_)
    monkeypatch.setattr(type(rt.ai), "allowed", lambda self, cap: True)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        yield rt, c, seen


def values_of(rt, workload_id):
    w = rt.store.get("workload", workload_id)
    return {
        rt.vault.reveal(sid) for sid in set(w["secrets"].values()) if rt.store.get("secret", sid)
    }


def test_console_output_reaches_zorec_without_the_apps_values(lab):
    rt, c, seen = lab
    tmdb = rt.vault.reveal(rt.store.get("workload", "media-library")["secrets"]["TMDB_API_KEY"])
    output = f"TMDB_KEY={tmdb}\n{tmdb}\nstarted\n"
    r = c.post(
        "/api/zorec/console",
        json={
            "target": APP,
            "question": f"why is {tmdb} printed?",
            "output": output,
            "history": [{"role": "user", "content": tmdb}],
        },
    )
    assert r.status_code == 200, r.text
    sent = f"{seen['question']}{seen['output']}{seen['history']}"
    for value in values_of(rt, "media-library"):
        assert value not in sent
    assert "started" in str(seen["output"])
    assert str(seen["output"]).count(REDACTED) == 2


def test_a_host_console_takes_out_every_app_on_the_host(lab):
    rt, c, seen = lab
    other = values_of(rt, "passwords-sbx")
    output = "\n".join(other | values_of(rt, "media-library"))
    r = c.post(
        "/api/zorec/console",
        json={"target": "host:linux:host-b", "question": "?", "output": output},
    )
    assert r.status_code == 200, r.text
    assert set(str(seen["output"]).split("\n")) == {REDACTED}


def test_a_container_console_reaches_its_own_app_only():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    assert [w["id"] for w in zorec_api.reached(rt, APP)] == ["media-library"]
    on_host = {w["id"] for w in zorec_api.reached(rt, "container:linux:host-b:unknown")}
    assert {"media-library", "passwords-sbx"} <= on_host
    assert zorec_api.reached(rt, "nonsense") == []


def test_no_output_goes_to_zorec_when_a_secret_cannot_be_read(lab, monkeypatch):
    rt, c, seen = lab

    def sealed(secret_id):
        raise MissingKey("OpenBao is sealed (made up for the test)")

    monkeypatch.setattr(rt.vault, "reveal", sealed)
    r = c.post("/api/zorec/console", json={"target": APP, "question": "?", "output": "anything"})
    assert r.status_code == 503
    assert "OpenBao" in r.json()["detail"] and "sealed" not in r.json()["detail"]
    assert seen == {}
    ran = []

    async def shell(rt_, target, command, timeout=60):
        ran.append(command)
        return {"code": 0, "stdout": "x", "stderr": ""}

    monkeypatch.setattr(zorec_api, "shell_on", shell)
    r = c.post("/api/zorec/run", json={"target": APP, "command": "env", "confirmed": True})
    assert r.status_code == 503 and ran == []


def test_the_chat_run_takes_out_the_apps_values(lab, monkeypatch):
    rt, c, _ = lab
    tmdb = rt.vault.reveal(rt.store.get("workload", "media-library")["secrets"]["TMDB_API_KEY"])

    async def shell(rt_, target, command, timeout=60):
        return {"code": 0, "stdout": f"TMDB_KEY={tmdb}\n", "stderr": tmdb}

    monkeypatch.setattr(zorec_api, "shell_on", shell)
    r = c.post("/api/zorec/run", json={"target": APP, "command": "env", "confirmed": True})
    assert r.status_code == 200, r.text
    assert tmdb not in r.text
