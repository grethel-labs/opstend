"""The overview counts from the remembered findings and reads only the open jobs (#1173).
It must say exactly what it said when it read everything, and change nothing it counts."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import Engine, Job, JobState, Step
from opstend.core.models import Finding
from opstend.runtime import Runtime
from opstend.state import Fleet


@pytest.fixture
def client(monkeypatch):
    # The demo's loops keep working: they would start the seeded jobs and write between
    # the two answers that are compared. Here the fleet stands still.
    async def still(*_args: object, **_kwargs: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(Runtime, "_loop", still)
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        c.headers["x-csrf-token"] = c.get("/api/session").json()["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def seed(rt: Runtime) -> None:
    """Findings of every severity, open and fixed, of a machine known twice and of one
    that is gone; jobs in every state."""
    hosts = [h.id for h in rt.fleet().hosts()]
    targets = [*hosts, *rt.fleet().same, "host/gone", "workload/kuma"]
    severities = ["critical", "high", "medium", "low"]
    for i, target in enumerate(targets * 6):
        found = Finding(
            id=f"f{i}", target=target, kind="vulnerability", severity=severities[i % 4],
            title="Same words", package="openssl", fixed="99.0",
            resolved_at="2026-01-01T00:00:00Z" if i % 3 == 0 else None,
        )  # fmt: skip
        rt.store.put("finding", found.id, found)
    for i, state in enumerate([*JobState] * 2):
        job = Job(title=f"Job {i}", category="network", target="x", requested_by="anna",
                  reason="r", steps=[Step(action="a")], id=f"seed{i}", state=state)  # fmt: skip
        rt.store.put("job", job.id, job)


def overview(client, language: str) -> dict:
    answer = client.get("/api/overview", headers={"accept-language": language})
    assert answer.status_code == 200, answer.text
    said = answer.json()
    said.pop("cluster")  # ages of heartbeats move between two requests
    return said


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("change", ["nothing", "a finding", "a machine known twice"])
def test_the_overview_says_what_it_said_when_it_read_everything(
    client, monkeypatch, language, change
):
    rt = client.rt
    seed(rt)
    overview(client, language)  # now the findings are remembered
    if change == "a finding":
        rt.store.delete("finding", "f1")
    if change == "a machine known twice":
        monkeypatch.setattr(Fleet, "same", {"host/gone": rt.fleet().hosts()[0].id})
    new = overview(client, language)

    read = Engine.list
    with monkeypatch.context() as old:
        old.setattr(Fleet, "findings_to_count", Fleet.findings)
        old.setattr(Engine, "list", lambda self, **_: read(self))
        assert overview(client, language) == new
    assert new["decisions"] and new["working"] and new["counts"]["findings_high"]


def test_counting_changes_nothing_that_is_remembered(client, monkeypatch):
    rt = client.rt
    seed(rt)
    monkeypatch.setattr(Fleet, "same", {"host/gone": rt.fleet().hosts()[0].id})
    for language in ("de", "en"):
        overview(client, language)
        client.get("/api/hosts", headers={"accept-language": language})
        client.get("/api/updates", headers={"accept-language": language})
    kept = rt.store.remembered_never_change("finding", Finding)
    assert kept == [Finding.model_validate(d) for d in rt.store.list("finding")]


def test_equal_texts_are_held_once_and_stay_what_they_were(client):
    rt = client.rt
    seed(rt)
    kept = rt.store.remembered_never_change("finding", Finding)
    first, second = [f for f in kept if f.title == "Same words"][:2]
    assert first.title is second.title
