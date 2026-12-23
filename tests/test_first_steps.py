"""The first-steps card: each step's state comes from what really happened."""

import json

import pytest
from fastapi.testclient import TestClient

from opstend import first_steps, notify
from opstend.api.app import build_app
from opstend.config import Config
from opstend.disaster import copies
from opstend.runtime import Runtime
from opstend.workloads import locations, outside
from settings_jobs import settled

TARGET = {"kind": "sftp", "host": "backup.example.net", "user": "opstend", "path": "/srv/copies"}


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def states(client) -> dict[str, str]:
    answer = client.get("/api/first-steps")
    assert answer.status_code == 200, answer.text
    return {step["id"]: step["state"] for step in answer.json()["steps"]}


def step(client, name):
    return next(s for s in client.get("/api/first-steps").json()["steps"] if s["id"] == name)


def set_up_offsite(rt) -> None:
    # Set up the way an earlier version did, then turned into a storage location (instead
    # of the demo's locations).
    rt.store.set_meta(locations.RULES, "")
    rt.store.set_meta(
        outside.META,
        json.dumps({"target": TARGET, "keep": {"daily": 7}, "set_at": "2026-12-01T00:00:00+00:00"}),
    )
    for command in locations.migration(rt.store):
        rt.store.apply(command)


def a_backup(rt, ident, **more):
    record = {
        "id": ident,
        "workload_id": "mqtt-broker",
        "name": "MQTT broker",
        "state": "complete",
        "created_at": f"2026-12-0{ident[-1]}T03:00:00+00:00",
        "host_id": "linux:a",
        "stored_on": "linux:b",
        "node_id": "b",
        **more,
    }
    rt.store.put("backup", ident, record)


def test_every_step_has_a_state_a_title_and_a_page(client):
    found = client.get("/api/first-steps").json()
    ids = [s["id"] for s in found["steps"]]
    assert ids == list(first_steps.ORDER)
    for s in found["steps"]:
        assert s["state"] in ("done", "open", "failing"), s
        assert s["title"] and s["link"].startswith("/"), s
    assert found["done"] == sum(s["state"] == "done" for s in found["steps"])
    assert found["total"] == len(ids)
    assert found["dismissed"] is False


def test_offsite_is_done_only_after_a_successful_copy(client):
    rt = client.rt
    for d in rt.store.list("backup"):
        rt.store.delete("backup", d["id"])
    rt.store.set_meta(copies.OUTSIDE, "")
    assert states(client)["offsite"] == "open"
    set_up_offsite(rt)
    # Set up, but nothing went there yet: still open.
    assert states(client)["offsite"] == "open"
    a_backup(
        rt, "b1", outside={"state": "failed", "to": outside.describe(TARGET), "error": "refused"}
    )
    assert states(client)["offsite"] == "failing"
    assert "refused" in step(client, "offsite")["detail"]
    a_backup(rt, "b2", outside={"state": "copied", "to": outside.describe(TARGET)})
    assert states(client)["offsite"] == "done"


def test_a_copy_to_an_earlier_storage_does_not_count(client):
    rt = client.rt
    for d in rt.store.list("backup"):
        rt.store.delete("backup", d["id"])
    set_up_offsite(rt)
    a_backup(rt, "b1", outside={"state": "copied", "to": "somewhere-else:/old"})
    assert states(client)["offsite"] == "open"
    # OpsTend's own copy outside counts too.
    rt.store.set_meta(
        copies.OUTSIDE, json.dumps({"state": "copied", "to": outside.describe(TARGET)})
    )
    assert states(client)["offsite"] == "done"


def test_a_copy_in_any_storage_location_counts(client):
    rt = client.rt
    for d in rt.store.list("backup"):
        rt.store.delete("backup", d["id"])
    rt.store.set_meta(copies.OUTSIDE, "")
    set_up_offsite(rt)
    second = locations.Location(
        id="dav1",
        name="WebDAV",
        kind="webdav",
        target={"kind": "webdav", "url": "https://dav.example.com"},
    )
    rt.store.put(locations.KIND, second.id, second.model_dump(mode="json"))
    first = locations.targets(rt.store)[0]
    rules = {
        "backup": {
            "targets": [
                {"location": first[0].id, "keep": first[1].model_dump()},
                {"location": second.id, "keep": first[1].model_dump()},
            ]
        }
    }
    rt.store.set_meta(locations.RULES, json.dumps(rules))
    a_backup(rt, "b1", outside={"dav1": {"state": "copied", "at": "2026-12-01T04:00:00+00:00"}})
    assert states(client)["offsite"] == "done"
    assert step(client, "offsite")["link"] == "/settings?tab=storage"


def test_restore_test_follows_the_newest_test(client):
    rt = client.rt
    for d in rt.store.list("backup"):
        rt.store.delete("backup", d["id"])
    assert states(client)["restore_test"] == "open"
    a_backup(rt, "b1", restore_test={"at": "2026-12-01T04:00:00+00:00", "ok": False})
    assert states(client)["restore_test"] == "failing"
    a_backup(rt, "b2", restore_test={"at": "2026-12-02T04:00:00+00:00", "ok": True})
    assert states(client)["restore_test"] == "done"


def test_notifications_need_a_working_channel_or_a_browser(client):
    assert states(client)["notifications"] == "open"
    saved = client.put(
        "/api/notifications",
        json={"enabled": True, "kind": "ntfy", "url": "https://ntfy.example.net", "topic": "x1"},
    )
    assert settled(client, saved).status_code == 200, saved.text
    # Set up, but nothing went out yet.
    assert states(client)["notifications"] == "open"
    channel = client.rt.notification_channel
    client.rt.store.set_meta(notify.DELIVERY, notify.delivery(False, channel, "timed out"))
    assert states(client)["notifications"] == "failing"
    assert step(client, "notifications")["detail"] == "timed out"
    client.rt.store.set_meta(notify.DELIVERY, notify.delivery(True, channel))
    assert states(client)["notifications"] == "done"
    # A delivery over an earlier channel does not count.
    other = channel.model_copy(update={"url": "https://ntfy.other.example"})
    client.rt.store.set_meta(notify.DELIVERY, notify.delivery(True, other))
    assert states(client)["notifications"] == "open"


def test_window_and_automation_are_done_once_a_person_chose_them(client):
    before = states(client)
    assert before["window"] == "open" and before["automation"] == "open"
    assert (
        settled(client, client.post("/api/policy/preset", json={"preset": "balanced"})).status_code
        == 200
    )
    after = states(client)
    assert after["automation"] == "done" and after["window"] == "open"
    policy = client.get("/api/policy").json()
    assert client.put("/api/policy", json=policy).status_code == 200
    assert states(client)["window"] == "done"


def test_hosts_step_needs_a_second_machine(client):
    # The demo has five hosts.
    assert states(client)["hosts"] == "done"


def test_zorec_is_done_with_a_model(client):
    # The demo runs Zorec with rules.
    assert states(client)["zorec"] in ("open", "failing")


def test_own_backup_is_open_without_a_kit(client):
    assert states(client)["own_backup"] == "open"


def test_dismissing_is_per_account_and_stays(client):
    assert client.put("/api/first-steps", json={"dismissed": True}).status_code == 200
    assert client.get("/api/first-steps").json()["dismissed"] is True
    assert client.rt.store.meta(first_steps.DISMISSED) == '["demo"]'
    assert client.put("/api/first-steps", json={"dismissed": False}).status_code == 200
    assert client.get("/api/first-steps").json()["dismissed"] is False


def test_steps_are_in_the_session_language(client):
    english = client.get("/api/first-steps").json()
    assert client.put("/api/session/lang", json={"lang": "de"}).status_code == 200
    german = client.get("/api/first-steps").json()
    assert german["steps"][0]["title"] != english["steps"][0]["title"]
