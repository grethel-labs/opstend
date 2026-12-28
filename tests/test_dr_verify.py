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
from opstend.workloads import locations, outside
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
    for loc_id in ("l1", "l2"):
        loc = locations.Location(id=loc_id, name=loc_id, kind="s3", target=S3, secrets=ids,
                                 append_only=loc_id == "l2")  # fmt: skip
        store.put(locations.KIND, loc.id, loc.model_dump(mode="json"))
    node = Node(id="n", name="n", address="10.0.0.1", host_id="h", state=NodeState.HEALTHY)
    store.put("node", node.id, node.model_dump(mode="json"))
    old = record.outside
    assert old is not None
    record.outside = {"l1": old, "l2": {**old, "snapshot": "cc33" * 16}}
    store.put("backup", record.id, record.model_dump(mode="json"))
    return made, store


async def test_a_checked_copy_is_marked_verified_in_its_record_and_the_state_copy_too():
    runner = Runner()
    made, store = ops(runner)
    store.apply({"op": "meta", "key": copies.OUTSIDE, "value": json.dumps(
        {"l1": {"state": "copied", "to": WHERE, "name": STATE, "snapshot": OLD,
                "sha256": "8" * 64, "bytes": 9},
         "l2": {"state": "copied", "name": STATE, "snapshot": "cc33" * 16}})})  # fmt: skip
    done = await made.verify_outside("0123456789ab", "l1")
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
    assert (
        record.outside["l1"]["verified"]["snapshot"] == NEW
        and record.outside["l1"]["snapshot"] == NEW
    )
    assert "verify_failed" not in record.outside["l1"] and done["snapshot"] == NEW
    assert record.outside["l2"]["snapshot"] == "cc33" * 16
    assert copies.outside_copies(store)["l2"]["snapshot"] == "cc33" * 16
    told = copies.outside_copies(store)["l1"]
    assert told["verified"]["at"] and told["snapshot"] == NEW
    # Asked again at once: the state copy was checked lately and is left alone.
    again = Runner()
    made.storage = lambda record: type("S", (), {"runner": again})()  # type: ignore[method-assign]
    await made.verify_outside("0123456789ab", "l1", thorough=True)
    assert again.sent[0]["sample"] == 100
    await made.verify_outside("0123456789ab", "l2")
    assert again.sent[-1]["protect"] is False


def test_the_planner_checks_the_application_and_state_at_each_location_independently():
    from opstend.selfmanage.backups import propose

    _, store = ops(Runner())
    app = {
        "id": "notes", "name": "Notes", "adapter": "notes", "state": "running", "environment": "production",
        "services": [{"name": "main", "image": "example/notes",
                      "volumes": [{"name": "data", "path": "/data", "backup": True}]}],
    }  # fmt: skip
    record = store.get("backup", "0123456789ab")
    assert record is not None
    now = datetime.now(UTC)
    for copy in record["outside"].values():
        copy["verified"] = {"at": now.isoformat()}
    state = {
        "l1": {"state": "copied", "name": STATE, "verified": {"at": now.isoformat()}},
        "l2": {"state": "copied", "name": STATE},
    }
    proposals = propose(
        [app],
        [record],
        now,
        "UTC",
        str,
        backup_targets=[("l1", "first", {"n"}), ("l2", "second", {"n"})],
        state_to_verify=state,
    )
    steps = [
        step
        for proposal in proposals
        for step in proposal.steps
        if step.action == "workload.offsite_verify"
    ]
    assert [(step.params["location"], step.params["state_only"]) for step in steps] == [
        ("l2", True)
    ]


async def test_a_copy_that_does_not_pass_is_recorded_and_raised_and_keeps_the_earlier_mark():
    runner = Runner(refuse={"verify": "restic: pack abc is damaged"})
    earlier = {"at": "2026-12-01T00:00:00+00:00", "snapshot": OLD}
    made, store = ops(runner, {"verified": earlier})
    with pytest.raises(RuntimeError, match="damaged"):
        await made.verify_outside("0123456789ab", "l1")
    record = made.record("0123456789ab")
    assert "damaged" in record.outside["l1"]["verify_failed"]["error"]
    assert record.outside["l1"]["verified"] == earlier, "the check before stays on record"
    status = inventory._workload_status(
        _runtime_with(store),
        _workload(),
        [made.location("l1"), made.location("l2")],
    )
    assert status.latest_offsite_verify_failed
    assert any("check" in p and "failed" in p for p in status.problems)


async def test_a_backup_that_is_not_outside_cannot_be_checked():
    made, _ = ops(Runner(), {"state": "failed"})
    with pytest.raises(RuntimeError, match="not outside"):
        await made.verify_outside("0123456789ab", "l1")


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
        await made.fetch_outside("notes", OLD, "m", "l1")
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


RESTIC_DAMAGED = (
    "Damaged pack files can be caused by backend problems, hardware problems or bugs in "
    "restic. Please open an issue at https://github.com/restic/restic/issues/new/choose"
)


class Damaged(Runner):
    """A machine whose `opstend offsite` refuses a check, as for a damaged repository."""

    def __init__(self, said: str = "", kind: str = "corrupt"):
        super().__init__()
        self.said, self.kind = said or RESTIC_DAMAGED, kind

    async def run(self, argv, **kwargs):
        body = json.loads(kwargs["input_data"])
        if body["op"] != "verify":
            return await super().run(argv, **kwargs)
        out = json.dumps({"refused": self.kind})
        return type("R", (), {"code": 1, "stdout": out, "stderr": self.said})()


async def test_a_damaged_copy_is_said_in_words_a_person_can_act_on():
    made, _ = ops(Damaged())
    with pytest.raises(RuntimeError) as failed:
        await made.verify_outside("0123456789ab", "l1")
    said = made.record("0123456789ab").outside["l1"]["verify_failed"]["error"]
    assert "copy in l1 is damaged" in said and "github" not in said + str(failed.value)


async def test_what_a_check_finds_holds_for_every_record_of_the_same_copy():
    """A copy fetched back after losing a machine is the same copy as the one it was made
    of: the newest backup the planner looks at must say what the check found."""
    made, store = ops(Damaged())
    first = made.record("0123456789ab")
    twin = first.model_copy(update={"id": "fedcba987654", "kind": "fetched"})
    store.apply(
        {"op": "put", "kind": "backup", "id": twin.id, "data": twin.model_dump(mode="json")}
    )
    with pytest.raises(RuntimeError):
        await made.verify_outside(twin.id, "l1")
    assert "verify_failed" in made.record(first.id).outside["l1"]
    assert "verify_failed" not in made.record(first.id).outside["l2"], "another copy"
    made.storage = lambda record: type("S", (), {"runner": Runner()})()  # type: ignore[method-assign]
    await made.verify_outside(twin.id, "l1")
    held = made.record(first.id).outside["l1"]
    assert "verify_failed" not in held and held["verified"]["snapshot"] == NEW


async def test_a_check_that_lost_its_connection_does_not_call_the_copy_damaged():
    lost = "Load(<data/c1b8>): connect: connection refused"
    made, _ = ops(Damaged(lost))
    with pytest.raises(RuntimeError):
        await made.verify_outside("0123456789ab", "l1")
    said = made.record("0123456789ab").outside["l1"]["verify_failed"]["error"]
    assert "connection refused" in said and "damaged" not in said


async def test_a_fetched_copy_is_checked_as_the_backup_it_was_stored_as():
    """A copy fetched back is a record of its own, but in the location it was fetched from
    it still carries the id of the backup it was made of."""
    runner = Runner()
    made, store = ops(runner)
    first = made.record("0123456789ab")
    back = {"state": "copied", "to": WHERE, "snapshot": OLD}
    twin = first.model_copy(
        update={
            "id": "fedcba987654",
            "kind": "fetched",
            "fetched_from": first.id,
            "outside": {"l1": back},
        }
    )
    store.apply(
        {"op": "put", "kind": "backup", "id": twin.id, "data": twin.model_dump(mode="json")}
    )
    await made.verify_outside(twin.id, "l1")
    assert next(b for b in runner.sent if b["what"] == "app")["backup"] == first.id
    runner.sent.clear()
    pushed = {**back, "record_sha256": "8" * 64}  # sent from here under its own id
    twin = made.record(twin.id)
    twin.outside = {"l2": pushed}
    await made.save(twin)
    await made.verify_outside(twin.id, "l2")
    assert next(b for b in runner.sent if b["what"] == "app")["backup"] == twin.id


@pytest.mark.parametrize(
    ("kind", "words"),
    [("mismatch", "not the one OpsTend saved"), ("gone", "no longer in l1")],
)
async def test_a_refused_check_is_said_in_words(kind: str, words: str):
    made, _ = ops(Damaged("the copy is of another backup than expected", kind))
    with pytest.raises(RuntimeError):
        await made.verify_outside("0123456789ab", "l1")
    said = made.record("0123456789ab").outside["l1"]["verify_failed"]["error"]
    assert words in said and "another backup" not in said
