"""The history of one thing is found by the database through an index (#1173). It must
answer exactly as reading every job did."""

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from opstend.core.audit import AuditLog
from opstend.core.jobs import TERMINAL, ActionRegistry, Engine, Job, JobState, Step
from opstend.core.store import Store

TARGETS = ["workload/a", "workload/b", "host/a", 'it\'s "odd" $.x']
KEYS = [None, "restart:a", "restart:b", 'it\'s "odd" $.x']


def fill(store: Store) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    states = [*JobState]
    for i in range(96):
        # Ids and times run against each other, and several share a time.
        job = Job(title="t", category="network", target=TARGETS[i % 4], requested_by="anna",
                  reason="r", steps=[Step(action="a")], id=f"j{200 - i:03d}",
                  state=states[i % len(states)], idempotency_key=KEYS[i // 4 % 4],
                  created_at=start + timedelta(minutes=i % 5))  # fmt: skip
        store.put("job", job.id, job)
    # Another kind of document with the same fields is not a job's history.
    store.put("other", "o", {"target": "workload/a", "idempotency_key": "restart:a"})


def engine_of(tmp_path, store: Store) -> Engine:
    return Engine(store, AuditLog(tmp_path / "audit.log"), ActionRegistry())


@pytest.mark.parametrize("open_only", [False, True])
def test_one_history_is_the_same_as_read_from_everything(tmp_path, open_only):
    store = Store()
    fill(store)
    engine = engine_of(tmp_path, store)
    everything = engine.list()
    if open_only:
        everything = [j for j in everything if j.state not in TERMINAL]
    for target in [*TARGETS, "workload/none"]:
        expected = [j for j in everything if j.target == target]
        assert engine.list(target=target, open_only=open_only) == expected
    for key in [*KEYS[1:], "none"]:
        expected = [j for j in everything if j.idempotency_key == key]
        assert engine.list(key=key, open_only=open_only) == expected


def plan_of(store: Store, ask: Callable[[], object]) -> str:
    """How SQLite answers the question the store really asks."""
    asked: list[str] = []
    store._db.set_trace_callback(asked.append)
    ask()
    store._db.set_trace_callback(None)
    rows = store._db.execute("EXPLAIN QUERY PLAN " + asked[-1]).fetchall()
    return " ".join(str(row[-1]) for row in rows)


def uses(store: Store, field: str, index: str) -> None:
    for ask in (
        lambda: store.where("job", field, "x"),
        lambda: store.where_in("job", field, ["x", "y"]),
    ):
        assert f"INDEX {index} (<expr>=?)" in plan_of(store, ask)


@pytest.mark.parametrize(
    ("field", "index"),
    [
        ("target", "docs_job_target"),
        ("idempotency_key", "docs_job_key"),
        ("state", "docs_job_state"),
    ],
)
def test_the_database_finds_them_by_the_index(field, index):
    store = Store()
    fill(store)
    uses(store, field, index)
    store.restore(store.dump())  # a snapshot of another node replaces every document
    uses(store, field, index)


def test_a_database_from_before_gets_the_index_and_an_older_version_still_writes(tmp_path):
    path = tmp_path / "state.db"
    old = sqlite3.connect(path, isolation_level=None)  # what an older version made
    old.execute(
        "CREATE TABLE docs (kind TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL, "
        "data TEXT NOT NULL, PRIMARY KEY (kind, id))"
    )
    old.execute("""INSERT INTO docs VALUES('job','one',1,'{"target":"t"}')""")
    store = Store(path)
    assert store.where("job", "target", "t") == [{"target": "t"}]
    # Back on the older version: it knows nothing of the index, the database keeps it.
    old.execute("""INSERT INTO docs VALUES('job','two',1,'{"target":"t"}')""")
    old.execute("DELETE FROM docs WHERE id='one'")
    old.close()
    assert Store(path).where("job", "target", "t") == [{"target": "t"}]
