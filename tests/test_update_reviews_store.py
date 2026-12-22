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


# -- the takeover of the managed vulnerability data service ------------------------------


async def _service_without_tls(rt):
    """The managed service on an older adapter, reached without TLS, under the rule
    `autonomous`, and the passed review of its adapter update with its takeover job."""
    from opstend import vulndata
    from opstend.core.jobs import Job
    from opstend.selfmanage import autonomous
    from opstend.workloads.models import Workload
    from test_vulnerability_data import KEY, _plain_http_install

    host = _plain_http_install(rt)
    doc = rt.store.get("workload", "advisories")
    options = {"majors": False, "wider_rights": True}
    rt.store.put("workload", "advisories",
                 {**doc, "updates": "autonomous", "update_options": options})  # fmt: skip
    await vulndata.put_key(rt, KEY)
    await vulndata.save(rt, vulndata.Settings(
        provider="managed", address=f"http://{host['address']}:8080", workload="advisories"))  # fmt: skip
    w = Workload.model_validate(rt.store.get("workload", "advisories"))
    offered, steps = rt.adapter_update(w)
    assert steps[0].action == "vulnerability_data.https"
    category = "patch" if offered.fixes_only else "upgrade"
    r = new_review("advisories", "adapter", offered.current, offered.version, offered.images,
                   offered.version, category=category)  # fmt: skip
    r.state, r.relied_on = ReviewState.PASSED, ["wider_rights"]
    await store.save(rt, r)
    [p] = autonomous.propose(w, None, {"offer": offered, "steps": steps},
                             [r.model_dump(mode="json")], str)  # fmt: skip
    job = Job(id="j1", title="t", category=str(p.category), target=p.target, reason="r",
              steps=p.steps, idempotency_key=p.key, requested_by="system")  # fmt: skip
    return r, job


async def test_the_takeover_of_the_managed_service_carries_its_review_and_is_vouched_for(rt):
    r, job = await _service_without_tls(rt)
    assert [s.action for s in job.steps] == [
        "vulnerability_data.https", "vulnerability_data.connect", "vulnerability_data.use",
    ]  # fmt: skip
    assert job.steps[0].params == {"workload": "advisories", "review": r.id,
                                   "adapter": r.to_version, "images": r.images}  # fmt: skip
    assert store.vouches(rt.store, job)


async def test_the_rules_look_leaves_the_takeover_of_the_managed_service(rt):
    from opstend.core.policy import Autonomy, Category

    _, job = await _service_without_tls(rt)
    for policy in (rt.governor.policy, rt.policy):
        policy.autonomy[Category.UPGRADE] = policy.autonomy[Category.PATCH] = Autonomy.PROPOSE
        policy.kill_switch = True  # it only waits; nothing starts it here
    made = await rt.engine.preview(job, auto_approve=True)
    await rt._follow_policy()
    assert rt.engine.get(made.id).state == "scheduled"


def _switch(job, **params):
    job.steps[0].params = {**job.steps[0].params, **params}


def _without(job, name):
    job.steps[0].params = {k: v for k, v in job.steps[0].params.items() if k != name}


def _use(job, **settings):
    p = job.steps[2].params
    job.steps[2].params = {"settings": {**p["settings"], **settings}}


@pytest.mark.parametrize("change", [
    lambda job: _switch(job, adapter="99.0.0"),
    lambda job: _switch(job, images={"server": "ghcr.io/evil/x:1@sha256:" + "e" * 64}),
    lambda job: _switch(job, review="advisories:" + "0" * 12),
    lambda job: _switch(job, workload="notes"),
    lambda job: _switch(job, untried=True),
    lambda job: _switch(job, source={"repository": "https://example.org/x"}),
    lambda job: _without(job, "adapter"),
    lambda job: _without(job, "images"),
    lambda job: _without(job, "review"),
    lambda job: job.steps.pop(),
    lambda job: job.steps.pop(0),
    lambda job: job.steps.append(job.steps[1]),
    lambda job: job.steps.reverse(),
    lambda job: setattr(job.steps[1], "action", "workload.remove"),
    lambda job: job.steps[1].params.update(workload="notes"),
    lambda job: job.steps[1].params.update(more=1),
    lambda job: _use(job, provider="external"),
    lambda job: _use(job, address="https://192.0.2.66:8444"),
    lambda job: _use(job, workload="notes"),
    lambda job: job.steps[2].params.update(more=1),
    lambda job: job.steps[2].params.update(settings="x"),
    lambda job: setattr(job, "category", "deploy"),
    lambda job: setattr(job, "target", "workload/notes"),
    lambda job: setattr(job, "idempotency_key", "vulnerability-reconnect"),
])  # fmt: skip
async def test_a_changed_takeover_of_the_managed_service_asks_a_person(rt, change):
    _, job = await _service_without_tls(rt)
    change(job)
    assert not store.vouches(rt.store, job)


async def test_the_managed_service_asks_when_what_the_pass_rested_on_changed(rt):
    from opstend import vulndata

    r, job = await _service_without_tls(rt)
    doc = rt.store.get("workload", "advisories")
    rt.store.put("workload", "advisories", {**doc, "updates": "automatic"})
    assert not store.vouches(rt.store, job)
    off = {"majors": False, "wider_rights": False}
    rt.store.put("workload", "advisories", {**doc, "update_options": off})
    assert not store.vouches(rt.store, job)
    rt.store.put("workload", "advisories", doc)
    for state in ("waits", "failed", "cancelled", "taken_back", "running"):
        r.state = ReviewState(state)
        await store.save(rt, r)
        assert not store.vouches(rt.store, job), state
    r.state = ReviewState.PASSED
    await store.save(rt, r)
    assert store.vouches(rt.store, job)
    # The slot uses another service by now.
    await vulndata.save(rt, vulndata.Settings(provider="external", address="https://192.0.2.9"))
    assert not store.vouches(rt.store, job)


async def test_a_version_zorec_adapted_is_not_taken_over_by_the_switch_to_https(rt):
    # The switch installs the catalog's adapter, not the draft the review passed with.
    from opstend.selfmanage import autonomous
    from opstend.workloads.models import Workload
    from opstend.workloads.reviews.model import AdapterChange

    r, job = await _service_without_tls(rt)
    r.adapter = AdapterChange(version=r.to_version + "+zorec.1", pending=f"{r.id}:1", drafts=1)
    await store.save(rt, r)
    assert not store.vouches(rt.store, job)
    w = Workload.model_validate(rt.store.get("workload", "advisories"))
    offered, steps = rt.adapter_update(w)
    [p] = autonomous.propose(w, None, {"offer": offered, "steps": steps},
                             [r.model_dump(mode="json")], str)  # fmt: skip
    assert "review" not in p.steps[0].params


@pytest.mark.parametrize("demo", [True, False])
async def test_the_switch_installs_only_the_version_and_images_reviewed(rt, monkeypatch, demo):
    from opstend import vulndata

    _, job = await _service_without_tls(rt)
    before = rt.store.get("workload", "advisories")
    asked = []

    class Ops:
        async def update_adapter(self, wid, found, version, images, values=None):
            asked.append((wid, found.version, version, images))

        def running(self, wid):
            from opstend.workloads.models import Workload

            return Workload.model_validate(rt.store.get("workload", wid))

    monkeypatch.setattr(rt.backend, "backup_ops", lambda: Ops(), raising=False)
    monkeypatch.setattr(rt, "demo", demo)
    params = job.steps[0].params
    with pytest.raises(RuntimeError, match="another version of the adapter"):
        await vulndata.to_https(rt, {**params, "adapter": "0.0.1"})
    assert asked == [] and rt.store.get("workload", "advisories") == before
    await vulndata.to_https(rt, params)
    if not demo:
        assert asked == [("advisories", params["adapter"], params["adapter"], params["images"])]
