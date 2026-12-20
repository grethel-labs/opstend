"""The update rule `autonomous`, its options and the fleet's default rule
(docs/design-autonomous-updates.md, "The rule")."""

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import reviews
from opstend.workloads.models import UpdateOptions, UpdatePolicy, Workload
from opstend.workloads.reviews import settings as review_settings
from test_users import ADMIN_PW, PW, add, signed_in


@pytest.fixture
def demo():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        yield rt, client


@pytest.fixture
def people(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    app = build_app(rt)
    with TestClient(app):
        admin = {"id": "boss", "name": "Boss", "role": "admin"}
        rt.store.put("user", "boss", {**admin, "password": hash_password(ADMIN_PW)})
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        monkeypatch.setattr(reviews, "old_nodes", lambda rt: [])
        boss = signed_in(app, "boss", ADMIN_PW)
        add(boss, "olga", "operator")
        add(boss, "vic", "viewer")
        yield (
            rt,
            boss,
            signed_in(app, "olga", PW, "10.1.0.4"),
            signed_in(app, "vic", PW, "10.1.0.5"),
        )
        rt.demo = True


def test_put_policy_autonomous_is_stored(demo):
    rt, client = demo
    r = client.put("/api/workloads/kuma/update-policy", json={"updates": "autonomous"})
    assert r.status_code == 200, r.text
    assert r.json()["policy"] == "autonomous"
    assert r.json()["options"] == {"majors": False, "wider_rights": False}
    assert rt.store.get("workload", "kuma")["updates"] == "autonomous"


def test_options_are_stored_with_the_rule(demo):
    rt, client = demo
    r = client.put(
        "/api/workloads/kuma/update-policy",
        json={"updates": "autonomous", "options": {"majors": True, "wider_rights": False}},
    )
    assert r.status_code == 200, r.text
    assert rt.store.get("workload", "kuma")["update_options"] == {
        "majors": True,
        "wider_rights": False,
    }


def test_unknown_policy_is_refused(demo):
    _, client = demo
    r = client.put("/api/workloads/kuma/update-policy", json={"updates": "sometimes"})
    assert r.status_code == 422


def test_wider_rights_needs_an_administrator(people):
    rt, _, operator, _ = people
    w = rt.store.list("workload")[0]["id"]
    r = operator.put(
        f"/api/workloads/{w}/update-policy",
        json={"updates": "autonomous", "options": {"wider_rights": True}},
    )
    assert r.status_code == 403
    assert rt.store.get("workload", w)["updates"] != "autonomous"
    ok = operator.put(
        f"/api/workloads/{w}/update-policy",
        json={"updates": "autonomous", "options": {"majors": True}},
    )
    assert ok.status_code == 200, ok.text


def test_autonomous_waits_for_every_node(people, monkeypatch):
    rt, boss, _, _ = people
    monkeypatch.setattr(reviews, "old_nodes", lambda rt: ["n2"])
    w = rt.store.list("workload")[0]["id"]
    r = boss.put(f"/api/workloads/{w}/update-policy", json={"updates": "autonomous"})
    assert r.status_code == 409 and "n2" in r.json()["detail"]
    r = boss.put("/api/apps/update-default", json={"policy": "autonomous"})
    assert r.status_code == 409


def test_default_options_are_not_stored():
    w = Workload(id="a", name="A")
    assert "update_options" not in w.model_dump(mode="json")
    w.update_options = UpdateOptions(majors=True)
    assert w.model_dump(mode="json")["update_options"] == {"majors": True, "wider_rights": False}


def test_update_default_read_and_written_by_role(people):
    rt, boss, operator, viewer = people
    r = viewer.get("/api/apps/update-default")
    assert r.status_code == 200
    assert r.json() == {"policy": "automatic", "options": {"majors": False, "wider_rights": False}}
    assert operator.put("/api/apps/update-default", json={"policy": "ask"}).status_code == 403
    r = boss.put(
        "/api/apps/update-default",
        json={"policy": "autonomous", "options": {"majors": True}},
    )
    assert r.status_code == 200, r.text
    policy, options = review_settings.default(rt.store)
    assert policy == UpdatePolicy.AUTONOMOUS and options.majors and not options.wider_rights


def test_a_new_installation_takes_the_default_and_existing_ones_keep_theirs(demo):
    rt, client = demo
    before = {w["id"]: w.get("updates", "automatic") for w in rt.store.list("workload")}
    assert client.put("/api/apps/update-default", json={"policy": "ask"}).status_code == 200
    after = {w["id"]: w.get("updates", "automatic") for w in rt.store.list("workload")}
    assert after == before
    w = Workload(id="new", name="New")
    review_settings.apply_default(rt.store, w)
    assert w.updates == UpdatePolicy.ASK


def test_the_updates_of_an_application_name_its_open_review(demo):
    rt, client = demo
    assert client.get("/api/workloads/kuma/updates").json()["review"] is None
    rt.store.put(
        "update_review",
        "kuma:0123456789ab",
        {"id": "kuma:0123456789ab", "workload": "kuma", "kind": "patch", "state": "waits",
         "created_at": "2026-12-19T10:00:00+00:00"},
    )  # fmt: skip
    assert client.get("/api/workloads/kuma/updates").json()["review"] == "kuma:0123456789ab"
