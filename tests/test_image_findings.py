"""A takeover that no person approved tells someone what was found in its new image (#1114)."""

from datetime import UTC, datetime, timedelta

from opstend import actions, i18n, notify
from opstend.core.jobs import Job, JobState, Step, StepState
from opstend.core.store import Store
from opstend.security import candidates

NEW = "docker.io/acme/app:2@sha256:" + "a" * 64
FOUND = {
    "ref": "docker.io/acme/app@sha256:" + "a" * 64,
    "image_id": "b" * 64,
    "secrets": [
        {"rule": "private-key", "title": "Private key", "severity": "HIGH", "location": "/app/k"}
    ],
    "config": [{"id": "DS026", "title": "No healthcheck", "severity": "LOW"}],
}
NOW = datetime.now(UTC)


def checked(**found):
    store = Store()
    store.put("app_update", "w1", {"checks": {NEW: {**FOUND, **found}}})
    return store


def takeover(findings, approved="policy", state=JobState.SUCCEEDED, ident="j1"):
    job = Job(
        id=ident, title="Update Wiki", category="deploy", target="workload/w1", state=state,
        requested_by="system",
    )  # fmt: skip
    job.approved_by = approved
    job.steps = [
        Step(
            action="workload.update", params={"workload": "w1"}, state=StepState.DONE,
            output={"image_findings": findings},
        )
    ]  # fmt: skip
    return job


def told(*jobs, lang="en"):
    return notify.finding_items(list(jobs), {"w1": "Wiki"}, lang, NOW - timedelta(days=1), NOW)


def test_what_is_noted_names_the_place_and_the_rule_and_never_a_value():
    store = checked()
    found = candidates.installed_findings(store, {"workload": "w1", "images": {"app": NEW}})
    assert found == [
        {
            "service": "app",
            "digest": "a" * 12,
            "kind": "secret",
            "title": "Private key",
            "rule": "private-key",
            "where": "/app/k",
        }
    ], "a setting of little weight is no reason to disturb anybody"


def test_a_takeover_nobody_looked_at_tells_everyone_once_per_image_and_finding():
    found = candidates.installed_findings(checked(), {"workload": "w1", "images": {"app": NEW}})
    [item] = told(takeover(found), takeover(found, ident="j2"))
    assert "Wiki" in item.title and item.people is None
    assert "Private key" in item.detail and "/app/k" in item.detail
    assert i18n.render({"t": item.title, "p": {}}, "de")  # a text, not a structure
    [german] = told(takeover(found), lang="de")
    assert german.title != item.title and german.id == item.id


def test_nothing_is_told_when_a_person_approved_or_nothing_was_installed():
    found = candidates.installed_findings(checked(), {"workload": "w1", "images": {"app": NEW}})
    assert not told(takeover(found, approved="u1"))
    assert not told(takeover(found, state=JobState.ROLLED_BACK))
    assert not told(takeover([]))


async def test_the_takeover_keeps_what_was_found_in_its_images(monkeypatch):
    store = checked()
    backend = actions.LiveBackend(store, {}, {}, {})

    class Ops:
        async def update(self, workload, images, **_):
            return {"images": images}

    monkeypatch.setattr(backend, "backup_ops", lambda *_: Ops())
    done = await backend.call("workload.update", {"workload": "w1", "images": {"app": NEW}})
    assert done["image_findings"][0]["rule"] == "private-key"
