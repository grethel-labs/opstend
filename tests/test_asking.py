"""One rule for "a signed-in person asks, not a token, Zorec or another AI" (#666): what
it answers, and that every place that asks it still refuses the others."""

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from opstend.ai_tools import bridge
from opstend.api.asking import in_person
from opstend.api.auth import Role, Session
from opstend.core.jobs import PERSON, FunctionAction, Job, Step
from opstend.workloads.reviews import store
from opstend.workloads.reviews.model import Reason, ReviewState
from settings_jobs import settled
from test_update_reviews_api import APP, demo, started, token_of  # noqa: F401

PERSON_ONLY = "Only a person signed in to OpsTend can approve this change."
# An AI is never more than an operator, so routes for administrators turn it away earlier.
NOT_ITS_ROLE = "Your role does not allow this."


def session(*, ai):
    return Session("", "boss", "Boss", Role.ADMIN, "", 0, lang="en", ai=ai)


def request(headers=(), **scope):
    raw = [(k.encode(), v.encode()) for k, v in headers]
    return Request({"type": "http", "headers": raw, **scope})


def test_who_counts_as_a_person():
    person = session(ai=False)
    assert in_person(request(), person)
    assert in_person(request([("cookie", "opstend=x")]), person)
    for spelling in ("Bearer", "bearer", "BEARER", "bEaReR"):
        assert not in_person(request([("authorization", f"{spelling} ot_x")]), person), spelling
    assert not in_person(request(**{bridge.SESSION: person}), person)
    assert not in_person(request(), session(ai=True))


def programs(client):
    """An API token with an unusual spelling, and tool calls as the bridge makes them;
    one of those as a session not marked as a model's, so that the bridge alone counts."""
    token = token_of(client, "admin").headers["authorization"].split()[1]
    found = {
        "token": TestClient(client.app, headers={"authorization": f"bEaReR {token}"}),
        "bridge": TestClient(bridge._As(client.app, session(ai=False))),
        "ai": TestClient(bridge._As(client.app, session(ai=True))),
    }
    for who in found.values():
        who.headers["accept-language"] = "en"
    return found


def refused(response, words):
    assert response.status_code == 403, response.text
    assert words in response.json()["detail"], response.text


def test_only_a_person_approves_an_untried_review(demo):  # noqa: F811
    rt, client = demo
    review = started(rt, client)
    r = store.get(rt.store, review.id)
    r.state, r.reasons = ReviewState.WAITS, [Reason(kind="no_trial", text="x")]
    client.portal.call(store.save, rt, r)
    url = f"/api/workloads/{APP}/reviews/{review.id}/approve"
    for name, who in programs(client).items():
        refused(who.post(url), NOT_ITS_ROLE if name == "ai" else PERSON_ONLY)
    assert store.get(rt.store, review.id).state == "waits"


def test_only_a_person_approves_or_starts_a_job_that_waits_for_one(demo):  # noqa: F811
    rt, client = demo
    ran: list = []

    async def go(params, ctx):
        ran.append(params)
        return {}

    async def readback(params, ctx, result):
        return True

    rt.engine.registry.register(
        FunctionAction("t.go", "x", describe=lambda p: "x", execute=go, check=readback)
    )
    job = client.portal.call(
        rt.engine.preview,
        Job(title="t", category="deploy", target="workload/notes",
            steps=[Step(action="t.go", params={PERSON: True})]),
    )  # fmt: skip
    body = {"fingerprint": job.fingerprint}
    for name, who in programs(client).items():
        words = "An AI can prepare" if name == "ai" else PERSON_ONLY
        refused(who.post(f"/api/jobs/{job.id}/approve", json=body), words)
        refused(who.post(f"/api/jobs/{job.id}/start", json={"when": "now", **body}), words)
        rows = who.get("/api/jobs/waiting").json()["jobs"]
        assert [x["can_start"] for x in rows if x["id"] == job.id] == [False], name
    assert rt.engine.get(job.id).state == "awaiting_approval" and not ran
    rows = client.get("/api/jobs/waiting").json()["jobs"]
    assert [x["can_start"] for x in rows if x["id"] == job.id] == [True]
    assert client.post(f"/api/jobs/{job.id}/approve", json=body).status_code == 200


@pytest.mark.parametrize("url", ["update-policy", "default"])
def test_only_a_person_lets_marked_fixes_through(demo, url):  # noqa: F811
    _, client = demo
    options = {"marked_fixes": True}
    if url == "default":
        url = "/api/apps/update-default"
        payload = {"policy": "autonomous", "options": options}
    else:
        url = f"/api/workloads/{APP}/update-policy"
        payload = {"updates": "autonomous", "options": options}
    others = programs(client)
    for name, who in others.items():
        words = "A signed-in person has to switch this on"
        if name == "ai" and url.endswith("update-default"):
            words = NOT_ITS_ROLE
        refused(who.put(url, json=payload), words)
    asked = client.put(url, json=payload)
    # Nor does a program approve what the person asked for.
    job = asked.json()["job"]
    for name, who in others.items():
        words = "An AI can prepare" if name == "ai" else PERSON_ONLY
        body = {"fingerprint": job["fingerprint"]}
        refused(who.post(f"/api/jobs/{job['id']}/approve", json=body), words)
    assert settled(client, asked).status_code == 200


def test_a_program_does_not_change_how_a_person_signs_in(demo):  # noqa: F811
    _, client = demo
    for who in programs(client).values():
        refused(who.get("/api/ai-keys"), "")
