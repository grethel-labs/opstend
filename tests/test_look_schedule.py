"""Looking by itself: the catalog look and the version look of applications follow one
schedule (`GET/PUT /api/catalog/look`), every 6 hours by default, 1 to 24 hours, or by
hand only (`null`)."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.builder import published
from opstend.config import Config
from opstend.core.models import utcnow
from opstend.runtime import Runtime
from settings_jobs import settled
from test_follow_versions import operator


@pytest.fixture
def web():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get(
            "/api/session", headers={"accept-language": "en"}
        ).json()["csrf"]
        client.rt = rt
        yield client


def test_the_schedule_is_six_hours_by_default_and_can_be_changed(web):
    assert web.get("/api/catalog/look").json() == {"interval_hours": 6}
    assert settled(web, web.put("/api/catalog/look", json={"interval_hours": 12})).json() == {
        "interval_hours": 12
    }
    assert web.get("/api/catalog/look").json() == {"interval_hours": 12}
    assert (
        settled(web, web.put("/api/catalog/look", json={"interval_hours": None})).status_code == 200
    )
    assert web.get("/api/catalog/look").json() == {"interval_hours": None}
    entry = next(e for e in web.rt.audit.entries() if e["action"] == "catalog.look")
    assert entry["detail"] == {"interval_hours": None}


@pytest.mark.parametrize("hours", [0, 25, -1, "often"])
def test_a_schedule_outside_one_to_24_hours_is_refused(web, hours):
    assert web.put("/api/catalog/look", json={"interval_hours": hours}).status_code == 422
    assert web.get("/api/catalog/look").json() == {"interval_hours": 6}


def test_only_administrators_change_the_schedule(web):
    ops = operator(web)
    assert web.put("/api/catalog/look", json={"interval_hours": 2}, headers=ops).status_code == 403
    assert web.get("/api/catalog/look", headers=ops).status_code == 403


def test_the_found_services_say_when_the_next_look_is(web):
    # The demo shows a look of its own; start from one that never looked.
    web.rt.store.set_meta(published.REPORT, published.Report().model_dump_json())
    shown = web.get("/api/catalog/published").json()
    assert shown["checked_at"] is None and shown["interval_hours"] == 6
    assert shown["next_check_at"] is not None, "never looked: due now"
    at = utcnow() - timedelta(hours=1)
    report = published.Report(checked_at=at)
    web.rt.store.set_meta(published.REPORT, report.model_dump_json())
    shown = web.get("/api/catalog/published").json()
    assert shown["next_check_at"] == (at + timedelta(hours=6)).isoformat()
    settled(web, web.put("/api/catalog/look", json={"interval_hours": None}))
    assert web.get("/api/catalog/published").json()["next_check_at"] is None


def test_next_check():
    at = utcnow()
    assert published.next_check(at, 3) == at + timedelta(hours=3)
    assert published.next_check(at, None) is None
    assert published.next_check(None, 3) is not None


@pytest.mark.parametrize(
    ("hours", "ago", "looks"),
    [(6, 7, True), (6, 5, False), (1, 2, True), (None, 48, False)],
)
async def test_the_leader_looks_when_the_schedule_says(monkeypatch, hours, ago, looks):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.store.set_meta(
        published.REPORT,
        published.Report(checked_at=utcnow() - timedelta(hours=ago)).model_dump_json(),
    )
    rt.store.set_meta(
        published.LOOK, published.LookSettings(interval_hours=hours).model_dump_json()
    )
    calls = []

    async def look(_rt):
        calls.append(1)

    monkeypatch.setattr(published, "look_and_keep", look)
    await published.look_when_due(rt)
    assert bool(calls) == looks


def test_app_versions_are_looked_at_within_the_schedule():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    assert rt.app_check_window() == timedelta(hours=6)
    rt.store.set_meta(published.LOOK, published.LookSettings(interval_hours=2).model_dump_json())
    assert rt.app_check_window() == timedelta(hours=2)
    rt.store.set_meta(published.LOOK, published.LookSettings(interval_hours=None).model_dump_json())
    assert rt.app_check_window() is None


async def test_looking_now_also_looks_at_every_application(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    for wid, env, state, updates in [
        ("a", "production", "running", "ask"),
        ("b", "production", "running", "off"),
        ("c", "sandbox", "running", "ask"),
        ("d", "production", "stopped", "ask"),
        ("e", "production", "running", "automatic"),
    ]:
        rt.store.put(
            "workload", wid, {"id": wid, "environment": env, "state": state, "updates": updates}
        )
    seen = []

    async def check(wid):
        seen.append(wid)
        if wid == "a":
            raise RuntimeError("no host")
        return {}

    monkeypatch.setattr(rt, "check_app_updates", check)
    await rt.check_all_app_updates()
    mine = [w for w in seen if w in {"a", "b", "c", "d", "e"}]
    assert mine == ["a", "e"], "one failure does not stop the others"


def test_the_look_state_is_read_for_the_applications_page(web):
    from opstend.builder import follow

    assert follow.look_state(web.rt)["interval_hours"] == 6
    at = utcnow() - timedelta(hours=2)
    web.rt.store.set_meta(published.REPORT, published.Report(checked_at=at).model_dump_json())
    assert follow.look_state(web.rt) == {
        "checked_at": at.isoformat(),
        "next_check_at": (at + timedelta(hours=6)).isoformat(),
        "interval_hours": 6,
    }


def test_the_leader_asks_often_enough_for_the_shortest_schedule():
    """With a schedule of one hour, a look is never more than a few minutes late."""
    assert published.LOOK_ROUND <= 600
