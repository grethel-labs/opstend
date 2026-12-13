"""Verifying copies outside the fleet, from the cluster's side; recorded drills; and what
the recovery inventory says of both."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.models import Node, NodeState
from opstend.core.store import Store
from opstend.disaster import copies, drills, inventory
from opstend.runtime import Runtime
from opstend.secrets import DataKey, Vault
from opstend.workloads import outside
from opstend.workloads.backup_ops import BackupOps
from opstend.workloads.backups import Backup

S3 = {"kind": "s3", "endpoint": "https://s3.example.com:9000", "bucket": "copies"}
SECRETS = {"password": "p" * 20, "access_key": "AK", "secret_key": "SK"}
WHERE = outside.describe(S3)
OLD, NEW = "aa11" * 16, "bb22" * 16
STATE = "opstend-state-20261202T013221Z.opr"


class Runner:
    """Answers `opstend offsite` like the agent does, and remembers what it was asked."""

    def __init__(self, refuse: dict[str, str] | None = None):
        self.sent: list[dict] = []
        self.refuse = refuse or {}

    async def run(self, argv, input_data=None, **kw):
        body = json.loads(input_data)
        self.sent.append(body)
        if body["op"] in self.refuse:
            return type("R", (), {"code": 1, "stdout": "", "stderr": self.refuse[body["op"]]})()
        out = {"snapshot": NEW, "checked": ["repository", "record"], "bytes": 5}
        return type("R", (), {"code": 0, "stdout": json.dumps(out), "stderr": ""})()


def ops(runner: Runner, sent: dict | None = None):
    store = Store()

    async def write(command):
        return store.apply(command)

    vault = Vault(store, DataKey.generate())
    made = BackupOps(store=store, write=write, vault=vault, pull=None, side=None,
                     restore_checks=lambda _w: None)  # fmt: skip
    made.storage = lambda record: type("S", (), {"runner": runner})()  # type: ignore[method-assign]
    record = Backup(
        id="0123456789ab", workload_id="notes", name="Notes", state="complete",
        host_id="h", stored_on="h", node_id="n",
        outside={"state": "copied", "to": WHERE, "snapshot": OLD, "record_sha256": "7" * 64,
                 **(sent or {})},
    )  # fmt: skip
    store.apply(
        {"op": "put", "kind": "backup", "id": record.id, "data": record.model_dump(mode="json")}
    )
    ids = {}
    for name, value in SECRETS.items():
        sid = outside.secret_id(name)
        store.apply({"op": "put", "kind": "secret", "id": sid,
                     "data": vault.seal(sid, value, label=name, owner=outside.META)})  # fmt: skip
        ids[name] = sid
    store.apply({"op": "meta", "key": outside.META, "value": json.dumps(
        {"target": S3, "secrets": ids, "keep": {"daily": 7, "weekly": 4, "monthly": 6}})})  # fmt: skip
    return made, store


async def test_a_checked_copy_is_marked_verified_in_its_record_and_the_state_copy_too():
    runner = Runner()
    made, store = ops(runner)
    store.apply({"op": "meta", "key": copies.OUTSIDE, "value": json.dumps(
        {"state": "copied", "to": WHERE, "name": STATE, "snapshot": OLD, "sha256": "8" * 64,
         "bytes": 9})})  # fmt: skip
    done = await made.verify_outside("0123456789ab")
    app, state = runner.sent
    assert app["op"] == "verify" and app["what"] == "app" and app["snapshot"] == OLD
    assert app["expect"]["record_sha256"] == "7" * 64, "held against what was recorded"
    assert app["sample"] == 10, "a part of the data, unless a person asks for all"
    assert state["what"] == "state" and state["expect"] == {
        "name": STATE,
        "sha256": "8" * 64,
        "bytes": 9,
    }
    record = made.record("0123456789ab")
    assert record.outside["verified"]["snapshot"] == NEW and record.outside["snapshot"] == NEW
    assert "verify_failed" not in record.outside and done["snapshot"] == NEW
    told = json.loads(store.meta(copies.OUTSIDE))
    assert told["verified"]["at"] and told["snapshot"] == NEW
    # Asked again at once: the state copy was checked lately and is left alone.
    again = Runner()
    made.storage = lambda record: type("S", (), {"runner": again})()  # type: ignore[method-assign]
    await made.verify_outside("0123456789ab", thorough=True)
    assert [b["what"] for b in again.sent] == ["app"] and again.sent[0]["sample"] == 100


async def test_a_copy_that_does_not_pass_is_recorded_and_raised_and_keeps_the_earlier_mark():
    runner = Runner(refuse={"verify": "restic: pack abc is damaged"})
    earlier = {"at": "2026-12-01T00:00:00+00:00", "snapshot": OLD}
    made, store = ops(runner, {"verified": earlier})
    with pytest.raises(RuntimeError, match="damaged"):
        await made.verify_outside("0123456789ab")
    record = made.record("0123456789ab")
    assert "damaged" in record.outside["verify_failed"]["error"]
    assert record.outside["verified"] == earlier, "the check before stays on record"
    status = inventory._workload_status(
        _runtime_with(store),
        _workload(),
        S3,
    )
    assert status.latest_offsite_verify_failed
    assert any("check" in p and "failed" in p for p in status.problems)


async def test_a_backup_that_is_not_outside_cannot_be_checked():
    made, _ = ops(Runner(), {"state": "failed"})
    with pytest.raises(RuntimeError, match="not outside"):
        await made.verify_outside("0123456789ab")


async def test_a_restore_brings_what_the_cluster_recorded_of_the_copy():
    runner = Runner()
    made, store = ops(runner, {"snapshot": OLD})
    node = Node(id="m", name="m", address="10.0.0.2", host_id="h2", state=NodeState.HEALTHY)
    store.apply({"op": "put", "kind": "node", "id": "m", "data": node.model_dump(mode="json")})
    made.side = lambda host: (type("S", (), {"runner": runner})(), None)  # type: ignore[method-assign]

    async def fetched(runner, body, *more):
        new = json.loads(body)["as"]
        return {"stored_as": new,
                "workload": "notes", "backup": "0123456789ab", "snapshot": OLD,
                "record": {"id": "0123456789ab", "workload_id": "notes", "name": "Notes",
                           "host_id": "h", "stored_on": "h", "node_id": "n"}}  # fmt: skip

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(outside, "call", fetched)
        sent = []
        original = outside.request

        def watching(op, *a, **kw):
            sent.append((op, kw))
            return original(op, *a, **kw)

        patch.setattr(outside, "request", watching)
        await made.fetch_outside("notes", OLD, "m")
    _op, kw = next(s for s in sent if s[0] == "fetch")
    assert kw["snapshot"] == OLD
    assert kw["expect"] == {
        "workload": "notes",
        "backup": "0123456789ab",
        "record_sha256": "7" * 64,
    }


def _runtime_with(store: Store):
    return type("Rt", (), {"store": store})()


def _workload():
    from opstend.workloads.models import Workload

    return Workload.model_validate({"id": "notes", "name": "Notes", "state": "running"})


# --- drills ---------------------------------------------------------------------------


def moments(lost_ago=2, point_before=3, took=1.5):
    now = datetime.now(UTC)
    lost = now - timedelta(hours=lost_ago)
    return lost, lost - timedelta(minutes=point_before * 60 // 3), lost + timedelta(hours=took)


def test_recovery_point_and_time_come_from_the_three_moments():
    lost = datetime(2026, 12, 12, 12, tzinfo=UTC)
    rpo, rto = drills.figures(lost, lost - timedelta(minutes=90), lost + timedelta(minutes=45))
    assert (rpo, rto) == (90 * 60, 45 * 60)
    for bad in (
        (lost, lost + timedelta(minutes=1), lost + timedelta(hours=1)),  # copy after the loss
        (lost, lost - timedelta(hours=1), lost - timedelta(minutes=1)),  # back before the loss
        (lost, lost, datetime.now(UTC) + timedelta(days=1)),  # in the future
    ):
        with pytest.raises(ValueError):
            drills.figures(*bad)


def test_a_recorded_drill_shows_in_the_inventory_and_the_web_api():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    lost, point, back = moments()
    body = {"scope": "fleet", "what": "controller and OpenBao onto fresh VMs", "ok": True,
            "from_offsite": True, "failure_at": lost.isoformat(),
            "recovery_point": point.isoformat(), "recovered_at": back.isoformat()}  # fmt: skip
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get("/api/session").json()["csrf"]
        assert web.get("/api/disaster/drills").json() == []
        refused = web.post("/api/disaster/drills", json={**body, "scope": "nothing"})
        assert refused.status_code == 404
        wrong = web.post("/api/disaster/drills", json={**body, "recovered_at": point.isoformat()})
        assert wrong.status_code == 422
        done = web.post("/api/disaster/drills", json=body)
        assert done.status_code == 200, done.text
        entry = done.json()
        assert entry["rpo_s"] == int((lost - point).total_seconds())
        assert entry["rto_s"] == int((back - lost).total_seconds())
        assert entry["from"] == "offsite" and entry["by"]
        assert [d["what"] for d in web.get("/api/disaster/drills").json()] == [body["what"]]
        rows = web.get("/api/disaster/inventory").json()
    controller = next(r for r in rows if r["status"] and r["inventory"]["kind"] == "stateful")
    status = controller["status"]
    assert status["latest_drill"]["rto_s"] == entry["rto_s"]
    assert status["latest_restore_from_offsite"] == entry["at"]
    assert status["latest_restore_test_ok"] is True


def test_only_the_last_drills_are_kept_and_a_failed_one_is_a_problem():
    from opstend.disaster.inventory import Status, _drill

    status = Status()
    _drill(status, {"at": "2026-12-12T10:00:00+00:00", "ok": False, "from": "offsite"})
    assert status.latest_restore_test_ok is False and status.latest_restore_from_offsite is None
    assert any("drill failed" in p for p in status.problems)
