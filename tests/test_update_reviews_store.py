"""The stored update review (docs/design-autonomous-updates.md, "Stored")."""

import asyncio

import pytest

from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import reviews
from opstend.workloads.reviews import store
from opstend.workloads.reviews.model import (
    STEP_NAMES,
    ReviewState,
    UpdateReview,
    new_review,
    review_id,
)

CONTRACT = {
    "id": "notes:0123456789ab",
    "workload": "notes",
    "kind": "minor",
    "from_version": "2.2.3",
    "to_version": "2.3.0",
    "images": {"web": "ghcr.io/acme/notes:2.3.0@sha256:" + "a" * 64},
    "state": "running",
    "step": 3,
    "model": None,
    "steps": [
        {
            "n": 1,
            "name": "found",
            "state": "ok",
            "findings": [{"text": "x", "level": "info"}],
            "started_at": "2026-12-19T10:00:00+00:00",
            "ended_at": "2026-12-19T10:00:01+00:00",
        }
    ],
    "probes": [
        {"kind": "http", "target": "web:8080/", "ok_running": True, "ok_copy": True, "detail": ""}
    ],
    "adapter": None,
    "reasons": [{"text": "Held by olga", "kind": "held"}],
    "job": None,
    "scheduled_for": None,
    "created_at": "2026-12-19T10:00:00+00:00",
    "updated_at": "2026-12-19T10:00:01+00:00",
}


def test_the_document_has_exactly_the_contract_keys():
    r = UpdateReview.model_validate(CONTRACT)
    dumped = r.model_dump(mode="json", exclude={"i18n"})
    assert set(dumped) == set(CONTRACT)
    assert set(dumped["steps"][0]) == set(CONTRACT["steps"][0])
    assert set(dumped["probes"][0]) == set(CONTRACT["probes"][0])
    assert dumped["reasons"] == [{"text": "Held by olga", "kind": "held"}]


def test_a_new_review_has_six_steps_to_do():
    r = new_review("notes", "minor", "2.2.3", "2.3.0", {"web": CONTRACT["images"]["web"]})
    assert [s.name for s in r.steps] == list(STEP_NAMES) == [
        "found", "notes", "function", "security", "adapter", "plan",
    ]  # fmt: skip
    assert all(s.state == "todo" for s in r.steps)
    assert r.state == ReviewState.RUNNING and r.step == 1
    assert r.id == review_id("notes", {"web": CONTRACT["images"]["web"]}, "")


def test_the_review_id_depends_on_the_exact_bytes_and_adapter_version():
    a = review_id("notes", {"web": "x@sha256:1", "db": "y@sha256:2"}, "")
    assert a == review_id("notes", {"db": "y@sha256:2", "web": "x@sha256:1"}, "")
    assert a != review_id("notes", {"web": "x@sha256:3", "db": "y@sha256:2"}, "")
    assert a != review_id("notes", {"web": "x@sha256:1", "db": "y@sha256:2"}, "3")
    assert a.startswith("notes:") and len(a.split(":", 1)[1]) == 12


@pytest.fixture
async def rt():
    # Started on the test's own loop, not in a TestClient thread (see the test below).
    runtime = Runtime(Config(), demo=True, demo_delay=0.0)
    await runtime.start()
    try:
        yield runtime
    finally:
        await runtime.stop()


async def test_the_runtime_runs_on_the_tests_own_loop(rt):
    # One loop, one thread, as in production: the raft heartbeat in a second thread can
    # apply an entry before its writer registered to hear of it, and the write then waits
    # out its whole timeout (a flaky TimeoutError under load).
    loop = asyncio.get_running_loop()
    assert rt._tasks and all(task.get_loop() is loop for task in rt._tasks)


def _put(rt, **changes):
    doc = {**CONTRACT, **changes}
    rt.store.put(reviews.KIND, doc["id"], doc)
    return doc


def test_reviews_of_an_application_newest_first_and_the_open_one(rt):
    _put(rt, id="notes:a", state="taken_over", created_at="2026-12-01T00:00:00+00:00")
    _put(rt, id="notes:b", state="waits", created_at="2026-12-10T00:00:00+00:00")
    _put(rt, id="other:c", workload="other", created_at="2026-12-11T00:00:00+00:00")
    assert [r.id for r in store.of(rt.store, "notes")] == ["notes:b", "notes:a"]
    assert store.open_review(rt.store, "notes").id == "notes:b"
    _put(rt, id="notes:b", state="cancelled", created_at="2026-12-10T00:00:00+00:00")
    assert store.open_review(rt.store, "notes") is None


async def test_saving_is_refused_while_a_node_is_behind(rt, monkeypatch):
    r = UpdateReview.model_validate(CONTRACT)
    monkeypatch.setattr(reviews, "old_nodes", lambda rt: ["n2"])
    with pytest.raises(store.NotEverywhere):
        await store.save(rt, r)
    assert rt.store.get(reviews.KIND, r.id) is None


async def test_saving_stores_and_tells_the_web_app(rt):
    seen = []
    rt.publish = seen.append
    r = UpdateReview.model_validate(CONTRACT)
    await store.save(rt, r)
    assert store.get(rt.store, r.id).state == "running"
    assert seen == [{"type": "update_review", "id": r.id, "workload": "notes", "state": "running"}]


def _job(rt, state, not_before=None):
    rt.store.put("job", "j1", {"id": "j1", "state": state, "not_before": not_before})


@pytest.mark.parametrize(
    ("review", "job", "expected"),
    [
        ({"state": "running", "step": 3}, None, {"state": "reviewing", "step": 3, "steps": 6}),
        (
            {"state": "passed", "job": "j1", "scheduled_for": "2026-12-20T02:00:00+00:00"},
            ("scheduled", "2026-12-20T02:00:00+00:00"),
            {
                "state": "scheduled",
                "job": "j1",
                "scheduled_for": "2026-12-20T02:00:00+00:00",
                "step": None,
                "steps": None,
            },
        ),
        ({"state": "passed", "job": "j1"}, ("running", None), {"state": "running", "job": "j1"}),
        ({"state": "taken_back"}, None, {"state": "taken_back"}),
        ({"state": "waits"}, None, {"state": "waits", "text": "Held by olga"}),
        ({"state": "failed", "reasons": []}, None, {"state": "failed"}),
    ],
)
def test_the_state_the_shop_shows(rt, review, job, expected):
    _put(rt, **review)
    if job:
        _job(rt, *job)
    got = store.update_state(rt.store, "notes")
    assert set(got) == {"state", "version", "kind", "text", "step", "steps", "scheduled_for",
                        "job", "review"}  # fmt: skip
    assert got["review"] == CONTRACT["id"]
    assert got["version"] == "2.3.0" and got["kind"] == "minor" and str(got["text"])
    for key, value in expected.items():
        assert got[key] == value, key


def test_nothing_to_show_without_an_open_review(rt):
    assert store.update_state(rt.store, "notes") is None
    _put(rt, state="taken_over")
    assert store.update_state(rt.store, "notes") is None
