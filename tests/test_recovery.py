"""When a host is gone: starting applications elsewhere, and the old copy when it returns."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from opstend.adapters.runner import Result
from opstend.core.models import Host, Node, NodeState, Platform, Resources, Usage
from opstend.selfmanage import recovery
from opstend.workloads import fence
from opstend.workloads.backups import RestoreTest, VolumeCopy
from test_backups import app, at, cluster, lab, made, operations, puller, sides

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def node(name, state=NodeState.HEALTHY, away=0, external=False, features=("fence",)):
    return Node(
        features=list(features),
        id=f"node-{name}",
        name=name,
        address="x",
        host_id=f"linux:{name}",
        state=state,
        last_seen=NOW - timedelta(minutes=away),
        labels={"external": "yes"} if external else {},
    )


def host(name):
    return Host(
        id=f"linux:{name}",
        name=name,
        platform=Platform.LINUX,
        address="10.0.0.1",
        capacity=Resources(cpu_cores=4, memory_mb=8000),
        usage=Usage(memory_mb=500),
        tags=["arch=amd64"],
    )


def backup(hours, on="node-b", tested=None):
    record = made("scheduled", 0)
    record.id = f"{hours:012d}"
    record.created_at = NOW - timedelta(hours=hours)
    record.node_id = on
    if tested is not None:
        record.restore_test = RestoreTest(ok=tested, at=record.created_at)
    return record


def proposals(nodes, records, hosts=("a", "b", "c"), **changes):
    return recovery.propose(
        [app(**changes).model_dump(mode="json")],
        [r.model_dump(mode="json") for r in records],
        nodes,
        [host(name) for name in hosts],
        NOW,
        str,
    )


def test_a_short_outage_starts_nothing():
    for state, away in ((NodeState.HEALTHY, 60), (NodeState.SUSPECT, 60), (NodeState.DOWN, 5)):
        assert not proposals([node("a", state, away), node("b")], [backup(5)]), (state, away)


def test_a_gone_host_offers_the_newest_usable_backup_and_a_person_decides():
    nodes = [node("a", NodeState.DOWN, 30), node("b"), node("c", external=True)]
    records = [
        backup(30),
        backup(6),
        backup(2, on="node-a"),  # kept on the dead host
        backup(3, tested=False),  # proven not to restore
    ]
    [found] = proposals(nodes, records)
    assert found.ask and found.steps[0].action == "workload.recover"
    assert found.steps[0].params == {"workload": "notes", "backup": f"{6:012d}", "host": "linux:b"}
    [auto] = proposals(nodes, records, recovery="automatic")
    assert not auto.ask
    assert not proposals(nodes, records, recovery="off")
    assert not proposals(nodes, records, environment="sandbox")
    # A removed machine counts as gone too: its host is no longer in the fleet.
    assert proposals([node("b")], records, hosts=("b", "c"))


def test_a_host_without_a_node_of_its_own_is_not_taken_to_be_gone():
    """A host managed over SSH has no node; starting its applications elsewhere would
    run them twice.
    """
    assert not proposals([node("b")], [backup(5)])


def test_without_a_backup_or_room_a_person_is_told_why():
    nodes = [node("a", NodeState.DOWN, 30), node("b")]
    [none] = proposals(nodes, [])
    assert not none.steps and "no usable backup" in none.reason
    [full] = proposals([node("a", NodeState.DOWN, 30), node("b", external=True)], [backup(2)])
    assert not full.steps and "No other host" in full.reason


async def test_recovery_restores_there_and_marks_the_old_host(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log = []
    store, record = lab()
    # The roles swap: the application ran on a, which is gone; b keeps the backup.
    dead = store.get("node", "node-a") | {"state": "down"}
    store.put("node", "node-a", dead)
    old, new = sides(log)
    ops = operations(log, store, old, new, puller(log))
    result = await ops.recover_elsewhere("notes", record.id, "linux:b")
    assert result == {"from": "linux:a", "to": "linux:b"}
    after = store.get("workload", "notes")
    assert after["host_id"] == "linux:b" and after["state"] == "running"
    assert after["abandoned_on"] == ["linux:a"]
    assert not any(line.startswith("a: ") for line in log), "the dead host is never asked"
    assert at(log, "b: podman create") < at(log, f"copy backup:notes/{record.id}/")


async def test_a_failed_recovery_leaves_nothing_behind(monkeypatch):
    log = []
    store, record = lab()
    store.put("node", "node-a", store.get("node", "node-a") | {"state": "down"})
    old, new = sides(log)
    ops = operations(log, store, old, new, puller(log, fail_on=1))
    with pytest.raises(RuntimeError, match="did not work"):
        await ops.recover_elsewhere("notes", record.id, "linux:b")
    after = store.get("workload", "notes")
    assert after["host_id"] == "linux:a" and not after["abandoned_on"]
    assert any("b: podman volume rm -f opstend-notes-db" in line for line in log)


class Returned:
    """A host that was away and still has the containers."""

    def __init__(self, stubborn=False, silent=False):
        self.calls, self.containers = [], ["notes-db", "notes-web"]
        self.stubborn, self.silent = stubborn, silent

    async def run(self, argv, **_):
        self.calls.append(argv)
        if argv[:2] == ["podman", "ps"]:
            if self.silent:
                return Result(argv, 125, "", "podman broken")
            return Result(argv, 0, "\n".join(self.containers), "")
        if argv[:2] == ["podman", "rm"] and not self.stubborn:
            self.containers = [c for c in self.containers if c not in argv]
        return Result(argv, 0, "", "")


async def fenced(runner, **changes):
    store = cluster(("a", "home", NodeState.HEALTHY, False))
    doc = app(**{"host_id": "linux:b", "abandoned_on": ["linux:a"], **changes})
    store.put("workload", doc.id, doc)

    async def write(command):
        return store.apply(command)

    done = await fence.fence(store, write, "linux:a", runner)
    return done, store.get("workload", "notes")


async def test_a_returning_host_stops_its_old_copy_but_keeps_the_data():
    runner = Returned()
    done, after = await fenced(runner, address="192.168.1.9/24")
    assert done == ["notes"] and after["abandoned_on"] == [] and not runner.containers
    commands = [" ".join(c) for c in runner.calls]
    assert any(c.endswith("opstend service-address") for c in commands)  # address released
    assert not any("volume rm" in c for c in commands)


async def test_nothing_is_crossed_off_unless_the_copy_is_really_gone():
    for runner in (Returned(stubborn=True), Returned(silent=True)):
        done, after = await fenced(runner)
        assert not done and after["abandoned_on"] == ["linux:a"]


async def test_only_what_the_cluster_names_is_touched():
    for changes in ({"abandoned_on": []}, {"abandoned_on": ["linux:z"]}, {"host_id": "linux:a"}):
        runner = Returned()
        done, _ = await fenced(runner, **changes)
        assert not done and not runner.calls, changes


def test_the_backup_used_is_a_complete_one():
    record = backup(1)
    record.volumes = [VolumeCopy(volume="opstend-notes-db", name="db")]
    record.state = "running"
    assert not recovery.usable_backups(app(), [record], [node("b")])


def test_an_application_without_data_needs_no_backup():
    stateless = app()
    for service in stateless.services:
        service.volumes = []
    [found] = recovery.propose(
        [stateless.model_dump(mode="json")],
        [],
        [node("a", NodeState.DOWN, 30), node("b")],
        [host("a"), host("b")],
        NOW,
        str,
    )
    assert found.steps[0].params["backup"] == "" and "nothing is lost" in found.reason


async def test_an_application_with_data_is_never_started_empty():
    log = []
    store, _record = lab()
    old, new = sides(log)
    ops = operations(log, store, old, new, puller(log))
    with pytest.raises(RuntimeError, match="choose a backup"):
        await ops.recover_elsewhere("notes", "", "linux:b")
    assert not log


def test_a_host_where_a_port_is_taken_is_not_chosen():
    """Seen live: recovery chose a host on which another application used port 8080."""
    from opstend.workloads.plan import candidates, host_ports_on, port_conflicts

    other = app(id="reader", name="Reader", host_id="linux:b")
    assert any("8080 is used by Reader" in r for r in port_conflicts(app(), host("b"), [other]))
    assert not port_conflicts(app(), host("c"), [other])
    # With its own fixed address the ports are its own.
    assert not port_conflicts(app(address="10.0.0.9/24"), host("b"), [other])
    ssh = app()
    ssh.services[1].ports[0].container = 22
    # A port every host uses is published on another one there (#1143).
    assert not port_conflicts(ssh, host("c"), [])
    assert host_ports_on(ssh, host("c"), [])["22/tcp"] != 22
    ranked = candidates(app(), [host("b"), host("c")], [], {}, None, [other])
    assert [(c.host_id, c.fits) for c in ranked] == [("linux:c", True), ("linux:b", False)]
    nodes = [node("a", NodeState.DOWN, 30), node("b"), node("c")]
    [found] = recovery.propose(
        [app().model_dump(mode="json"), other.model_dump(mode="json")],
        [backup(2).model_dump(mode="json")],
        nodes,
        [host("a"), host("b"), host("c")],
        NOW,
        str,
    )
    assert found.steps[0].params["host"] == "linux:c"


def test_where_it_did_not_work_the_next_host_is_tried():
    nodes = [node("a", NodeState.DOWN, 30), node("b"), node("c")]
    records = [backup(2)]
    [first] = proposals(nodes, records)
    chosen = first.steps[0].params["host"]
    [second] = proposals(nodes, records, recovery_failed={chosen: "port in use"})
    assert second.steps[0].params["host"] != chosen
    # Still one offer for the application, but the other host has its own retries.
    assert second.key == first.key and second.budget != first.budget
    both = {"linux:b": "port in use", "linux:c": "no space left"}
    [none] = proposals(nodes, records, recovery_failed=both)
    assert not none.steps and "no space left" in none.reason


async def test_after_a_failed_recovery_it_is_shown_as_failed(monkeypatch):
    log = []
    store, record = lab()
    store.put("node", "node-a", store.get("node", "node-a") | {"state": "down"})
    old, new = sides(log)
    ops = operations(log, store, old, new, puller(log, fail_on=1))
    with pytest.raises(RuntimeError, match="did not work"):
        await ops.recover_elsewhere("notes", record.id, "linux:b")
    after = store.get("workload", "notes")
    assert after["state"] == "failed" and "linux:b" in after["recovery_failed"]


def test_a_dead_voter_without_other_roles_is_not_moved_again_and_again():
    """Seen live: a job to move its roles every ten minutes, then "paused; needs you"."""
    from opstend.core.policy import Governor, Policy
    from opstend.selfmanage.reconciler import Observations, Reconciler

    reconciler = Reconciler(Governor(Policy()), engine=None)
    dead = node("a", NodeState.DOWN, 30)
    held = Observations(nodes=[dead], roles={"web": ["node-a"], "controller": ["node-a"]})
    [move] = reconciler.propose(held, NOW)
    assert move.steps[0].action == "cluster.replace_node"
    moved = Observations(nodes=[dead], roles={"web": ["node-b"], "controller": ["node-a"]})
    [told] = reconciler.propose(moved, NOW)
    assert not told.steps and "is down" in told.title and told.key == move.key


def test_where_the_old_copy_might_keep_running_it_never_happens_by_itself():
    old = [node("a", NodeState.DOWN, 30, features=()), node("b")]
    [asked] = proposals(old, [backup(2)], recovery="automatic")
    assert asked.ask and "too old to stop its copy" in asked.reason
    [removed] = proposals([node("b")], [backup(2)], hosts=("b", "c"), recovery="automatic")
    assert removed.ask and "removed from the fleet" in removed.reason


def test_a_node_that_is_behind_reads_what_a_newer_one_stored():
    """Seen live: a returning node could not read a new field, so it did not fence."""
    from opstend.api.workloads import NewBackupPolicy
    from opstend.core.jobs import Job
    from opstend.workloads.backups import Backup
    from opstend.workloads.catalog import Adapter
    from opstend.workloads.models import Workload

    doc = app().model_dump(mode="json") | {"from_the_future": 1}
    doc["backup"]["also_new"] = True
    doc["network"]["newer"] = "x"
    assert Workload.model_validate(doc).id == "notes"
    for model, base in (
        (Node, node("a").model_dump(mode="json")),
        (Host, host("a").model_dump(mode="json")),
        (Backup, backup(1).model_dump(mode="json")),
        (Job, {"title": "t", "category": "x", "target": "y", "steps": []}),
    ):
        assert model.model_validate(base | {"from_the_future": 1})
    # What people and models send in is still checked strictly.
    with pytest.raises(ValueError, match="Extra inputs"):
        NewBackupPolicy.model_validate({"evry_hours": 6})
    with pytest.raises(ValueError, match="Extra inputs"):
        Adapter.model_validate(
            {
                "id": "x",
                "name": "x",
                "version": "1",
                "description": "x",
                "services": [{"name": "a", "image": "b:1", "prots": []}],
            }
        )


async def test_a_running_application_is_never_started_a_second_time():
    log = []
    store, record = lab()
    old, new = sides(log)
    ops = operations(log, store, old, new, puller(log))
    with pytest.raises(RuntimeError, match="Its host answers"):
        await ops.recover_elsewhere("notes", record.id, "linux:b")
    assert not log


def test_a_repair_that_keeps_failing_says_why():
    """After a failed restart the incident names its reason, not only the failed checks
    (seen when an application's data was gone: "restore it from a backup")."""
    from opstend.core.jobs import Job, JobState, Step
    from opstend.core.models import Service
    from opstend.core.policy import Governor, Policy
    from opstend.selfmanage.reconciler import Observations, ProbeResult, Reconciler

    failed = Job(
        title="Restart Notes",
        category="restart",
        target="service/notes",
        state=JobState.FAILED,
        steps=[
            Step(
                action="service.restart",
                error="The data of this application is not on its host any more (data). Restore it from a backup.",
            )
        ],
    )
    jobs = [failed]

    def listed(self, target=None):
        return [j for j in jobs if target in (None, j.target)]

    engine = type("E", (), {"list": listed})()
    obs = Observations(
        services=[Service(id="notes", name="Notes")],
        probes={"notes": [ProbeResult.UNHEALTHY] * 3},
    )
    reason = Reconciler(Governor(Policy()), engine).propose(obs)[0].reason
    assert "health checks in a row failed" in reason and "Restore it from a backup" in reason
    failed.state = JobState.SUCCEEDED
    assert "last repair" not in Reconciler(Governor(Policy()), engine).propose(obs)[0].reason
    assert "last repair" not in Reconciler(Governor(Policy()), None).propose(obs)[0].reason


def test_a_copy_of_half_written_data_is_never_offered_elsewhere():
    """#953: the newest complete copy may be one of data a cut-off job left half written."""
    half, good = backup(1), backup(6)
    half.partial = True
    nodes = [node("b")]
    assert [b.id for b in recovery.usable_backups(app(), [half, good], nodes)] == [good.id]


def test_one_held_by_a_cut_off_change_is_not_moved_and_that_is_said():
    nodes = [node("a", NodeState.DOWN, 30), node("b")]
    [said] = recovery.propose(
        [app().model_dump(mode="json")],
        [backup(6).model_dump(mode="json")],
        nodes,
        [host(name) for name in "ab"],
        NOW,
        str,
        frozenset({app().id}),
    )
    assert not said.steps and said.urgent
    assert "cut off" in said.reason and "Bring its host back" in said.reason
