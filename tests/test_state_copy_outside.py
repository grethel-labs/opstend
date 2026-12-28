"""OpsTend's own state goes outside the fleet by itself, and "ready" means that it can be
read there."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.store import Store
from opstend.disaster import copies
from opstend.runtime import Runtime
from opstend.secrets import DataKey, Vault
from opstend.selfmanage import backups as planner
from opstend.workloads import locations
from opstend.workloads.backup_ops import BackupOps
from opstend.workloads.locations import Location

NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)  # midday: the daily backup waits for the night
S3 = {"kind": "s3", "endpoint": "https://192.0.2.10", "bucket": "b", "access_key": "a"}
NAME = "opstend-state-20261130T110000Z.opr"
TARGET = ("l1", "S3", {"own"})


def app(adapter="openbao", **more):
    return {
        "id": "bao",
        "name": "OpenBao",
        "adapter": adapter,
        "environment": "production",
        "state": "running",
        "host_id": "h",
        "services": [
            {"name": "a", "image": "i", "volumes": [{"name": "d", "path": "/d", "backup": True}]}
        ],
        **more,
    }


def propose(workloads, records=(), **more):
    return planner.propose(
        list(workloads), list(records), NOW, "UTC", lambda _: "OpenBao", [TARGET], **more
    )


def record(**more):
    return {
        "id": "0123456789ab",
        "workload_id": "bao",
        "name": "OpenBao",
        "state": "complete",
        "created_at": (NOW - timedelta(hours=3)).isoformat(),
        "host_id": "h",
        "stored_on": "s",
        "node_id": "own",
        **more,
    }


def actions(proposals):
    return [s.action for p in proposals for s in p.steps]


def test_the_state_is_sent_without_waiting_for_any_application():
    found = propose([], state_to_outside={"l1": NAME})
    assert [(s.action, s.params) for p in found for s in p.steps] == [
        ("storage.send_state", {"location": "l1"})
    ]
    assert not found[0].ask, "it runs by itself"


def test_the_state_travels_with_an_application_copy_when_there_is_one():
    held = record(outside={"l1": {"state": "copied", "verified": {"at": NOW.isoformat()}}})
    found = propose([app()], [held], state_to_outside={"l1": NAME})
    assert "storage.send_state" not in actions(found)
    assert "workload.offsite_push" in actions(found)


def test_no_machine_reaches_the_storage_so_nothing_is_sent():
    found = planner.propose(
        [], [], NOW, "UTC", lambda _: "x", [("l1", "S3", set())], state_to_outside={"l1": NAME}
    )
    assert actions(found) == []


def test_a_failed_try_is_told_once_per_place_while_it_waits():
    failed = {"state": "failed", "name": NAME, "at": NOW.isoformat(), "error": "no route"}
    found = propose([], state_to_verify={"l1": failed})
    assert [(p.steps, p.key) for p in found] == [([], "offsite-state-failed:l1")]
    assert "no route" in str(found[0].reason)


def test_the_secrets_service_gets_its_first_backup_offered_and_not_started():
    found = [p for p in propose([app()]) if "workload.backup" in actions([p])]
    assert [(p.ask, p.key) for p in found] == [(True, "first-backup:bao")]
    assert propose([app(adapter="whoami")]) == [], "other applications wait for the night"
    assert planner.propose([app()], [], NOW, "UTC", lambda _: "x", []) == [], "no storage yet"
    night = planner.propose([app()], [], NOW.replace(hour=3), "UTC", lambda _: "x", [TARGET])
    assert [p.key for p in night] == ["backup:bao"], "at night it runs by itself"
    failed = record(state="failed", created_at=(NOW - timedelta(minutes=1)).isoformat())
    assert propose([app()], [failed]) == []


def test_the_pause_after_a_failure_grows_and_ends():
    class Meta:
        def __init__(self, tries):
            done = {"name": "old.opr", "state": "failed", "at": NOW.isoformat(), "tries": tries}
            self.values = {
                copies.LATEST: json.dumps({"name": NAME}),
                copies.OUTSIDE: json.dumps({"l1": done}),
            }

        def meta(self, key):
            return self.values.get(key)

    def sent(tries, minutes):
        return copies.unsent_outside(Meta(tries), "l1", NOW + timedelta(minutes=minutes))

    assert sent(1, 9) is None and sent(1, 11) == NAME, "a newer copy does not skip the pause"
    assert sent(3, 39) is None and sent(3, 41) == NAME
    assert sent(50, 119) is None and sent(50, 121) == NAME


def ops_with(answers):
    """BackupOps whose machines answer from `answers`: host id to (code, output)."""
    store = Store()
    asked = []

    async def write(command):
        return store.apply(command)

    class Runner:
        def __init__(self, host):
            self.host = host

        async def run(self, argv, input_data=None, **kw):
            op = json.loads(input_data)["op"]
            asked.append((self.host, op))
            code, out = answers[self.host]
            if op == "verify":
                out = {"snapshot": "cd34" * 16, "checked": ["x"]}
            error = out.get("error", "")
            return type("R", (), {"code": code, "stdout": json.dumps(out), "stderr": error})()

    for host in answers:
        doc = {"id": f"node-{host}", "name": host, "address": "192.0.2.1", "host_id": host}
        doc["state"] = "healthy"
        store.apply({"op": "put", "kind": "node", "id": doc["id"], "data": doc})
    loc = Location(id="l1", name="S3", kind="s3", target=S3)
    store.apply(
        {"op": "put", "kind": locations.KIND, "id": "l1", "data": loc.model_dump(mode="json")}
    )
    store.apply({"op": "meta", "key": copies.LATEST, "value": json.dumps({"name": NAME})})
    ops = BackupOps(store=store, write=write, vault=Vault(store, DataKey.generate()), pull=None,
                    side=lambda host: (SimpleNamespace(runner=Runner(host)), None), restore_checks=lambda _w: None)  # fmt: skip
    return ops, store, asked


ABSENT = (1, {"refused": "absent", "error": "this copy is not on this machine"})
SENT = (0, {"snapshot": "ab12" * 16})


async def test_sending_asks_the_next_machine_when_one_has_no_copy_yet_and_reads_it_back():
    ops, store, asked = ops_with({"a": ABSENT, "b": SENT})
    await ops.send_state("l1", ["node-a", "node-b"])
    held = copies.outside_copies(store)["l1"]
    assert held["state"] == "copied" and held["name"] == NAME and held["verified"]
    assert asked == [("a", "state"), ("b", "state"), ("b", "verify")]


async def test_sending_that_fails_says_why_and_counts_the_tries():
    ops, store, _ = ops_with({"a": (1, {"error": "no space left"})})
    for tries in (1, 2):
        with pytest.raises(RuntimeError, match="no space left"):
            await ops.send_state("l1", ["node-a"])
        assert copies.outside_copies(store)["l1"]["tries"] == tries


async def test_sending_without_any_machine_holding_the_copy_fails():
    ops, _, _ = ops_with({"a": ABSENT})
    with pytest.raises(RuntimeError):
        await ops.send_state("l1", ["node-a"])


async def test_a_machine_without_the_copy_does_not_leave_it_behind():
    ops, store, asked = ops_with({"a": ABSENT, "b": SENT})
    kept = record(node_id="node-a", stored_on="a", host_id="a")
    store.apply({"op": "put", "kind": "backup", "id": kept["id"], "data": kept})
    await ops.push_outside(kept["id"], "l1", state_only=True)
    assert copies.outside_copies(store)["l1"]["name"] == NAME, "from the machine that has it"
    assert asked[-2:] == [("b", "state"), ("b", "verify")]
    ops, store, _ = ops_with({"a": ABSENT})
    store.apply({"op": "put", "kind": "backup", "id": kept["id"], "data": kept})
    with pytest.raises(RuntimeError):
        await ops.push_outside(kept["id"], "l1", state_only=True)


async def test_a_lost_machine_keeping_the_backup_does_not_keep_the_copy_inside():
    ops, store, asked = ops_with({"a": SENT, "b": SENT})
    gone = {"id": "node-a", "name": "a", "address": "192.0.2.1", "host_id": "a", "state": "down"}
    store.apply({"op": "put", "kind": "node", "id": "node-a", "data": gone})
    kept = record(node_id="node-a", stored_on="a", host_id="a")
    store.apply({"op": "put", "kind": "backup", "id": kept["id"], "data": kept})
    await ops.push_outside(kept["id"], "l1", state_only=True)
    assert copies.outside_copies(store)["l1"]["name"] == NAME
    assert asked == [("b", "state"), ("b", "verify")]


@pytest.fixture
def web():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        client.post("/api/disaster/kit", json={})
        yield rt, client


def storage(rt, entry=None):
    loc = Location(id="l1", name="S3", kind="s3", target=S3)
    rt.store.apply(
        {"op": "put", "kind": locations.KIND, "id": "l1", "data": loc.model_dump(mode="json")}
    )
    rules = {"backup": {"targets": [{"location": "l1"}]}}
    rt.store.apply({"op": "meta", "key": locations.RULES, "value": json.dumps(rules)})
    value = {"l1": entry} if entry else {}
    rt.store.apply({"op": "meta", "key": copies.OUTSIDE, "value": json.dumps(value)})


def ago(**delta):
    return (datetime.now(UTC) - timedelta(**delta)).isoformat()


def copied(**more):
    return {"state": "copied", "name": NAME, "to": "s3/b", "at": ago(hours=1), **more}


@pytest.mark.parametrize(
    "entry, ready, says",
    [
        (None, False, "not in your storage yet"),
        ({"state": "failed", "name": NAME, "to": "s3/b", "error": "no route"}, False, "no route"),
        (copied(), True, ""),
        (copied(verified={"at": ago(hours=1)}), True, ""),
        (copied(at=ago(days=4)), False, "Nothing newer"),
        (copied(verify_failed={"at": ago(minutes=1), "error": "damaged"}), False, "damaged"),
    ],
)
def test_ready_means_that_a_copy_can_be_read_in_the_storage(web, entry, ready, says):
    rt, client = web
    storage(rt, entry)
    found = client.get("/api/disaster").json()
    assert found["ready"] is ready and found["storage"] is True
    assert says in found["missing"] and bool(found["missing"]) is not ready
    assert found["checking"] is (ready and "verified" not in entry)


def test_without_storage_two_places_are_needed(web):
    rt, client = web
    rt.store.apply({"op": "meta", "key": locations.RULES, "value": "{}"})
    found = client.get("/api/disaster").json()
    assert found["ready"] and found["places_with_current_copy"] == 2 and not found["storage"]
    for node in rt.store.list("node"):
        rt.store.apply(
            {"op": "put", "kind": "node", "id": node["id"], "data": {**node, "site": "one"}}
        )
    found = client.get("/api/disaster").json()
    assert not found["ready"] and "one place" in found["missing"]
