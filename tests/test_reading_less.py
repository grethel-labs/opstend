"""Unfinished jobs are picked by the database, and findings are parsed once until they
change (#1173). Both must answer exactly as reading everything did."""

from datetime import UTC, datetime, timedelta

import pytest

from opstend.core.audit import AuditLog
from opstend.core.jobs import TERMINAL, ActionRegistry, Engine, Job, JobState, Step
from opstend.core.models import Finding
from opstend.core.store import Store
from opstend.state import Fleet

# The states of a job that is not over. A new state must be placed here or in `TERMINAL`.
OPEN = {
    JobState.PREVIEWED,
    JobState.AWAITING_APPROVAL,
    JobState.SCHEDULED,
    JobState.RUNNING,
    JobState.VERIFYING,
}


def test_every_state_is_open_or_over():
    assert not OPEN & TERMINAL
    assert set(JobState) == OPEN | TERMINAL


def engine_with(tmp_path, store: Store) -> Engine:
    return Engine(store, AuditLog(tmp_path / "audit.log"), ActionRegistry())


def test_the_open_jobs_are_the_same_in_the_same_order(tmp_path):
    store = Store()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for i, state in enumerate([*JobState] * 3):
        # Ids and times run against each other, and several share a time.
        job = Job(title="t", category="network", target="x", requested_by="anna", reason="r",
                  steps=[Step(action="a")], id=f"j{100 - i:03d}", state=state,
                  created_at=start + timedelta(minutes=i % 4))  # fmt: skip
        store.put("job", job.id, job)
    bare = {k: v for k, v in job.model_dump(mode="json").items() if k != "state"}
    store.put("job", "bare", {**bare, "id": "bare"})  # no state: a job that is new
    engine = engine_with(tmp_path, store)
    by_reading_all = [j for j in engine.list() if j.state not in TERMINAL]
    assert engine.list(open_only=True) == by_reading_all
    assert {j.state for j in by_reading_all} == OPEN
    assert "bare" in {j.id for j in by_reading_all}


def finding(ident: str, **changed) -> dict:
    found = Finding(id=ident, target="h", kind="vulnerability", severity="high", title="t",
                    params={"package": "x"})  # fmt: skip
    return {**found.model_dump(mode="json"), "i18n": {"title": {"t": "t", "p": {}}}, **changed}


def ids(store: Store) -> list[str]:
    return [f.id for f in Fleet(store).findings()]


def test_every_way_of_writing_is_seen():
    store = Store()
    store.put("finding", "a", finding("a"))
    assert ids(store) == ["a"]
    store.put("finding", "b", finding("b"))
    assert ids(store) == ["a", "b"]
    store.apply({"op": "put", "kind": "finding", "id": "a", "data": finding("a", title="new")})
    assert Fleet(store).findings()[0].title == "new"
    store.delete("finding", "a")
    assert ids(store) == ["b"]
    store.apply({"op": "replace", "kind": "finding", "docs": {"c": finding("c")}})
    assert ids(store) == ["c"]
    store.restore({"docs": {"finding": {"d": finding("d")}}, "meta": {}})  # a snapshot
    assert ids(store) == ["d"]
    store.restore({"docs": {}, "meta": {}})
    assert ids(store) == []


def test_what_another_connection_writes_is_seen(tmp_path):
    here, there = Store(tmp_path / "state.db"), Store(tmp_path / "state.db")
    assert ids(here) == []
    there.put("finding", "a", finding("a"))
    assert ids(here) == ["a"]


def test_nobody_changes_what_is_remembered():
    store = Store()
    store.put("finding", "a", finding("a"))
    mine = Fleet(store).findings()[0]
    mine.title, mine.params["package"], mine.i18n["title"]["p"]["n"] = "mine", "mine", 1
    other = Fleet(store).findings()[0]
    assert (other.title, other.params, other.i18n["title"]["p"]) == ("t", {"package": "x"}, {})


def test_findings_are_parsed_once_until_one_changes(monkeypatch):
    store = Store()
    store.put("finding", "a", finding("a"))
    parsed = []
    check = Finding.model_validate.__func__
    monkeypatch.setattr(
        Finding, "model_validate", classmethod(lambda cls, d: parsed.append(d) or check(cls, d))
    )
    for _ in range(3):
        ids(store)
    store.put("job", "j", {"id": "j"})  # another kind changes nothing here
    ids(store)
    assert len(parsed) == 1
    store.put("finding", "b", finding("b"))
    ids(store)
    assert len(parsed) == 3


def test_a_finding_that_cannot_be_read_is_said_every_time():
    store = Store()
    store.put("finding", "a", {"id": "a"})
    for _ in range(2):
        with pytest.raises(ValueError, match="target"):
            ids(store)
