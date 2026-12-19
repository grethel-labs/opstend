"""Reading through a panel: the demo's push service brings pages, its read commands answer
viewers directly, and a service that does not keep to the envelope is named as such.
"""

import json

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.config import Config
from opstend.demo import panel as demo
from opstend.runtime import Runtime
from opstend.workloads import panel_run
from test_users import ADMIN_PW, add, signed_in

AGREED = "The service did not answer as agreed."


@pytest.fixture
def rt():
    return Runtime(Config(), demo=True, demo_delay=0.0)


@pytest.fixture
def client(rt):
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        yield c


@pytest.fixture
def people(rt, monkeypatch):
    """A boss, an operator and a viewer, checked like on a real system."""
    app = build_app(rt)
    with TestClient(app):
        admin = {"id": "boss", "name": "Boss", "role": "admin"}
        rt.store.put("user", "boss", {**admin, "password": hash_password(ADMIN_PW)})
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        boss = signed_in(app, "boss", ADMIN_PW)
        add(boss, "olga", "operator")
        add(boss, "vera", "viewer")
        from test_users import PW

        yield {
            "admin": boss,
            "operator": signed_in(app, "olga", PW, "10.1.0.2"),
            "viewer": signed_in(app, "vera", PW, "10.1.0.3"),
        }
        rt.demo = True


def test_the_panel_comes_in_the_readers_language_with_its_link(client):
    english = client.get("/api/workloads/push/panel").json()
    assert [p["id"] for p in english["pages"]] == ["topics", "settings"]
    link = english["pages"][1]["sections"][1]
    assert link["url"] == "https://push.workshop.example/", "only through its own publication"
    client.put("/api/session/lang", json={"lang": "de"})
    german = client.get("/api/workloads/push/panel").json()
    assert german["pages"][0]["title"] == "Themen"
    assert client.get("/api/workloads/kuma/panel").json()["pages"] == [], "no panel: no pages"
    assert client.get("/api/workloads/nothing/panel").status_code == 404


def test_read_action_returns_its_data(client):
    topics = client.get("/api/workloads/push/panel/data/topics")
    assert topics.status_code == 200, topics.text
    assert [t["topic"] for t in topics.json()["data"]] == ["alerts", "backups", "garden"]
    status = client.get("/api/workloads/push/panel/data/status").json()["data"]
    assert status["ok"] is True and status["messages_today"] == 48
    unknown = client.get("/api/workloads/push/panel/data/nothing")
    assert unknown.status_code == 404


@pytest.mark.parametrize(
    "printed",
    [
        "command not found",
        json.dumps({"data": [1]}),  # no format
        json.dumps({"format": 2, "data": [1]}),
        json.dumps([1, 2]),
        json.dumps({"format": 1}),  # neither data nor error
        json.dumps({"format": 1, "data": "x" * (1024 * 1024)}),  # more than 1 MiB
    ],
)
def test_non_json_or_too_big_is_an_agreed_error(client, monkeypatch, printed):
    monkeypatch.setattr(demo, "answer", lambda *a: printed)
    found = client.get("/api/workloads/push/panel/data/topics")
    assert found.status_code == 502
    assert found.json()["detail"] == AGREED
    # The rest of the page still comes: the panel itself does not run commands.
    assert client.get("/api/workloads/push/panel").status_code == 200


def test_what_the_service_says_failed_is_passed_on(client, monkeypatch):
    said = json.dumps({"format": 1, "error": "The   directory does not answer."})
    monkeypatch.setattr(demo, "answer", lambda *a: said)
    found = client.get("/api/workloads/push/panel/data/topics")
    assert found.status_code == 502 and found.json()["detail"] == "The directory does not answer."


def test_a_command_that_hangs_is_an_agreed_error(rt):
    with pytest.raises(panel_run.Disagreed):
        panel_run.read(0, "")
    assert panel_run.read(0, json.dumps({"format": 1, "data": None})).data is None
    with pytest.raises(panel_run.Failed, match="code 3"):
        panel_run.read(3, json.dumps({"format": 1, "data": {}}))
    assert (
        panel_run.read(0, '{"format": 1, "effect": " Lock  x. "}', preview=True).effect == "Lock x."
    )


async def test_input_is_validated_before_the_command_runs(rt, monkeypatch):
    ran = []
    monkeypatch.setattr(demo, "answer", lambda *a: ran.append(a) or "{}")
    add = panel_run.action_of(rt, "push", "topic-add")
    for wrong in ({}, {"topic": "Not A Name"}, {"topic": "ok", "closed": "yes"}):
        with pytest.raises(panel_run.Invalid):
            await panel_run.run(rt, "push", add, wrong)
    status = panel_run.action_of(rt, "push", "status")
    with pytest.raises(panel_run.Invalid, match="takes no input"):
        await panel_run.run(rt, "push", status, {"extra": 1})
    assert ran == [], "nothing ran"
    # Actions the panel does not use never run through it.
    with pytest.raises(panel_run.NotFound):
        panel_run.action_of(rt, "push", "client-key-add")


def test_viewer_can_read_but_not_run_a_changing_action_directly(people):
    viewer = people["viewer"]
    assert viewer.get("/api/workloads/push/panel").status_code == 200
    assert viewer.get("/api/workloads/push/panel/data/topics").status_code == 200
    direct = viewer.get("/api/workloads/push/panel/data/topic-close")
    assert direct.status_code == 409 and "data" not in direct.json()


async def test_a_name_with_line_breaks_cannot_fake_log_lines(rt, monkeypatch, caplog):
    """The name of an application is chosen by people: when its panel command hangs, the
    log gets it on one line, so it cannot fake lines of its own."""
    from opstend.actions import LiveBackend

    class Hangs:
        async def exchange(self, *args):
            raise TimeoutError

    backend = LiveBackend.__new__(LiveBackend)
    monkeypatch.setattr(backend, "backup_ops", Hangs, raising=False)
    monkeypatch.setattr(rt, "backend", backend)
    doc = rt.store.get("workload", "push")
    rt.store.put("workload", "push", {**doc, "name": "push\nERROR opstend: forged\r\x1b[2K"})
    found = panel_run.action_of(rt, "push", "topics")
    with caplog.at_level("INFO", logger="opstend.panel"), pytest.raises(panel_run.Disagreed):
        await panel_run.run(rt, "push", found, None)
    [line] = [r.getMessage() for r in caplog.records if r.name == "opstend.panel"]
    assert "\n" not in line and "\r" not in line and "\x1b" not in line
    assert line.startswith("a panel command of push ERROR opstend: forged")
