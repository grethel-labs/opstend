"""Island mode: a node cut off from every leader looks after its own machine only."""

import asyncio
import json
import logging
import stat
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from opstend import i18n, second_factor
from opstend.api import account
from opstend.api import island as island_api
from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.cluster import wire
from opstend.cluster.consensus import (
    AppendRequest,
    Entry,
    NotLeader,
    RaftConfig,
    RaftNode,
    Role,
)
from opstend.config import Config
from opstend.core.audit import AuditLog
from opstend.core.jobs import Job, JobState, Step
from opstend.core.models import DOWN_AFTER
from opstend.core.policy import APART, ISLAND_BACKUPS, Autonomy, Budget, Category, Policy
from opstend.core.policy import stored as stored_policy
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.selfmanage import island
from opstend.selfmanage.health import ProbeResult
from opstend.selfmanage.workloads import Check
from opstend.workloads.models import Workload
from wired import followed

PASSWORD = "correct horse battery"


NOON = datetime(2026, 11, 30, 11, 0, tzinfo=UTC)  # 12:00 in Berlin
NIGHT = datetime(2026, 11, 30, 2, 0, tzinfo=UTC)  # 03:00 in Berlin


def workload(wid="shop", host="linux:far", state="running"):
    return Workload.model_validate(
        {"id": wid, "name": wid.title(), "host_id": host, "state": state, "services": []}
    )


class Fake:
    """A node and its machine, as an island sees them."""

    def __init__(self, tmp_path=None, policy=None, now=NOON):
        # The island's clock is fixed: daily backups wait for the night (01:00-05:00 in
        # Berlin), so at which hour the tests run must not decide how many are made.
        self.now = now
        self.silent = 0.0
        self.heard = True  # a leader's word arrived since this process started
        self.policy = policy if policy is not None else Policy()
        self.apps = [workload()]
        self.results: list[ProbeResult] = []
        self.repairs: list[str] = []
        self.firewalls = 0
        self.sent: list[dict] = []
        self.refuse_send = False
        self.repair_error: str | None = None
        self.redeploy = False
        self.jobs: list[datetime] = []
        self.backups: list[str] = []
        self.forgotten: list[str] = []
        self.host = island.Host(
            silent_for=lambda: self.silent,
            enabled=lambda: True,
            policy=lambda: self.policy,
            workloads=lambda: list(self.apps),
            runner=lambda _h: None,  # type: ignore[arg-type,return-value]
            repair=self.repair,
            firewall=self.firewall,
            send=self.send,
            leader_known=lambda: self.silent == 0,
            leader_heard=lambda: self.heard,
            backup=self.backup,
            forget_backup=self.forget,
            recent_jobs=lambda _c, _t: list(self.jobs),
            check=self.check,
        )
        path = tmp_path / "island.json" if tmp_path else None
        self.island = island.Island(self.host, island.Journal(path, now=lambda: self.now))

    async def check(self, w, _runner, _before):
        result = self.results.pop(0) if self.results else ProbeResult.HEALTHY
        return Check(result, "" if result == ProbeResult.HEALTHY else "HTTP 500"), {}

    async def repair(self, workload_id):
        if self.repair_error:
            raise RuntimeError(self.repair_error)
        self.repairs.append(workload_id)
        return self.redeploy

    async def firewall(self):
        self.firewalls += 1
        return True, ""

    async def send(self, report):
        if self.refuse_send:
            raise NotLeader("node-a")
        self.sent.append(json.loads(json.dumps(report)))

    async def backup(self, w, ident):
        self.backups.append(ident)
        return {"bytes": 10}

    async def forget(self, w, ident, _form):
        self.forgotten.append(ident)

    async def cut_off(self):
        self.silent = DOWN_AFTER.total_seconds() + 1
        await self.island.tick(0.0)

    async def rounds(self, results):
        self.results = list(results)
        for _ in results:
            await self.island.check_round()

    def kinds(self):
        return [e["kind"] for e in self.island.journal.entries]


# --- entering and leaving ---------------------------------------------------------------


async def test_a_node_becomes_an_island_only_after_the_time_that_makes_a_node_down():
    fake = Fake()
    fake.silent = DOWN_AFTER.total_seconds() - 1
    await fake.island.tick(0.0)
    assert not fake.island.active and fake.island.journal.entries == []
    assert fake.island.times() == (None, None)
    fake.silent = DOWN_AFTER.total_seconds() + 1
    since, state_from = fake.island.times()
    assert since and state_from, "known before the next round writes them down"
    await fake.cut_off()
    assert fake.island.times() == (since, state_from), "the banner's time does not move"
    assert fake.island.active
    assert fake.kinds()[:2] == ["entered", "firewall"]
    status = fake.island.status()
    assert status["active"] and status["since"] and status["state_from"]
    assert datetime.fromisoformat(status["state_from"]) < datetime.fromisoformat(status["since"])


async def test_an_island_ends_the_moment_a_leader_is_heard():
    fake = Fake()
    await fake.cut_off()
    fake.silent = 0.0
    assert not fake.island.active, "no round has to pass first"
    await fake.island.tick(1.0)
    assert fake.sent[0]["entries"][-1]["kind"] == "left", "recorded and handed back"
    assert fake.island.journal.entries == []


def raft(clock, machine, voters=("a", "b", "c"), me="c"):
    return RaftNode(
        me,
        list(voters),
        SimpleNamespace(),  # type: ignore[arg-type]
        machine,
        config=RaftConfig(),
        clock=lambda: clock[0],
    )


async def test_the_island_ends_before_anything_new_from_the_leader_is_applied():
    clock = [1000.0]
    seen = []

    class Machine:
        def apply(self, command):
            seen.append((command, node_island.active))

        def dump(self):
            return {}

        def restore(self, data):
            pass

    node = raft(clock, Machine())
    fake = Fake()
    fake.host.silent_for = lambda: node.clock() - node.leader_heard_at()
    node_island = fake.island
    clock[0] += DOWN_AFTER.total_seconds() + 5
    assert node_island.active
    request = AppendRequest(
        term=2,
        leader="a",
        prev_index=0,
        prev_term=0,
        entries=[Entry(2, {"op": "put", "kind": "workload", "id": "shop", "data": {}})],
        commit=1,
        history=node.history,
    )
    answer = await node.handle_append(request)
    assert answer.success and seen and seen[0][1] is False


def test_a_fresh_start_is_no_word_from_a_leader():
    clock = [1000.0]
    node = raft(clock, SimpleNamespace())
    assert not node.led_since_start
    assert node.leader_heard_at() == 1000.0, "the wait before acting still counts from the start"
    node.receiving("a")  # part of a large message: not yet the leader's word
    assert not node.led_since_start


async def test_only_a_leaders_message_after_the_start_counts():
    clock = [1000.0]
    node = raft(clock, SimpleNamespace(apply=lambda _c: None))
    clock[0] += 5
    request = AppendRequest(
        term=2, leader="a", prev_index=0, prev_term=0, entries=[], commit=0, history=node.history
    )
    assert (await node.handle_append(request)).success
    assert node.led_since_start and node.leader_heard_at() == 1005.0


def test_a_leader_without_its_majority_counts_as_unheard():
    clock = [1000.0]
    node = raft(clock, SimpleNamespace(), me="a")
    node.role = Role.LEADER
    node._led_at = clock[0]
    node._heard = {"b": 1000.0, "c": 1000.0}
    assert node.leader_heard_at() == 1000.0
    clock[0] = 1200.0
    node._heard["c"] = 1199.0  # one other voter answers: with itself a majority of three
    assert node.leader_heard_at() == 1199.0
    node._heard["c"] = 1000.0
    assert clock[0] - node.leader_heard_at() > DOWN_AFTER.total_seconds()


# --- what an island may do --------------------------------------------------------------


async def test_three_failed_checks_restart_the_application_within_the_policy():
    fake = Fake()
    await fake.cut_off()
    await fake.rounds([ProbeResult.UNHEALTHY] * 2)
    assert fake.repairs == []
    failed = [e for e in fake.island.journal.entries if e["kind"] == "check_failed"]
    assert len(failed) == 1 and failed[0]["count"] == 2, "a streak is one entry"
    await fake.rounds([ProbeResult.UNHEALTHY])
    assert fake.repairs == ["shop"] and fake.kinds()[-1] == "restart"
    fake.redeploy = True
    await fake.rounds([ProbeResult.UNHEALTHY] * 3)
    # The default budget pauses ten minutes after an action.
    assert fake.repairs == ["shop"] and fake.kinds()[-1] == "refused"
    assert fake.island.journal.entries[-1]["reason"] == "cooldown"


async def test_a_missing_part_is_deployed_again_and_the_firewall_rebuilt():
    fake = Fake()
    fake.redeploy = True
    await fake.cut_off()
    before = fake.firewalls
    await fake.rounds([ProbeResult.UNHEALTHY] * 3)
    assert fake.kinds()[-2:] == ["redeploy", "firewall"] and fake.firewalls == before + 1


async def test_with_the_kill_switch_on_nothing_changes():
    fake = Fake(policy=Policy(kill_switch=True))
    await fake.cut_off()
    await fake.rounds([ProbeResult.UNHEALTHY] * 6)
    assert fake.repairs == [] and fake.firewalls == 0
    refused = [e for e in fake.island.journal.entries if e["kind"] == "refused"]
    assert {e["reason"] for e in refused} == {"kill_switch"}
    restarts = [e for e in refused if e["action"] == "restart"]
    assert len(restarts) == 1 and restarts[0]["count"] == 4, "one entry, counted"


async def test_the_budget_counts_what_the_cluster_did_before():
    policy = Policy(budget=Budget(max_actions=2, per_minutes=60, cooldown_minutes=0))
    fake = Fake(policy=policy)
    now = fake.now
    fake.jobs = [now - timedelta(minutes=20), now - timedelta(minutes=10)]
    await fake.cut_off()
    await fake.rounds([ProbeResult.UNHEALTHY] * 3)
    assert fake.repairs == [] and fake.island.journal.entries[-1]["reason"] == "budget"


async def test_what_the_policy_wants_approved_waits():
    policy = Policy()
    policy.autonomy[Category.RESTART] = Autonomy.PROPOSE
    fake = Fake(policy=policy)
    await fake.cut_off()
    await fake.rounds([ProbeResult.UNHEALTHY] * 3)
    assert fake.repairs == [] and fake.island.journal.entries[-1]["reason"] == "approval"


async def test_without_known_rules_an_island_does_nothing():
    fake = Fake()
    fake.host.policy = lambda: None
    await fake.cut_off()
    await fake.rounds([ProbeResult.UNHEALTHY] * 3)
    assert fake.repairs == [] and fake.firewalls == 0


async def test_only_applications_of_its_own_machine():
    fake = Fake()
    await fake.cut_off()
    with pytest.raises(island.IslandError):
        await fake.island.restart_by("anna", "elsewhere")
    done = await fake.island.restart_by("anna", "shop")
    assert done["done"] and fake.island.journal.entries[-1]["by"] == "anna"


async def test_an_application_a_cluster_job_works_on_is_left_as_that_job_left_it(monkeypatch):
    """A host update stops the machine's applications before its snapshot; if the node
    is cut off meanwhile, the island must not start them again behind the job's back.
    """
    fake = Fake(policy=Policy(island_backups=True))
    fake.host.held = lambda wid: wid == "shop"
    monkeypatch.setattr(island.Island, "_due", lambda self, w, p: True)
    await fake.cut_off()
    await fake.rounds([ProbeResult.UNHEALTHY] * 4)
    assert fake.repairs == [] and fake.backups == []
    refused = [e for e in fake.island.journal.entries if e["kind"] == "refused"]
    assert sorted((e["action"], e["reason"]) for e in refused) == [
        ("backup", "job"),
        ("restart", "job"),
    ]
    assert fake.island.journal.data["spent"] == {}, "nothing of the budget is spent on it"
    assert "job of the cluster" in island.describe(refused[0])
    with pytest.raises(island.IslandError, match="job of the cluster"):
        await fake.island.restart_by("anna", "shop")
    with pytest.raises(island.IslandError, match="job of the cluster"):
        await fake.island.backup_by("anna", "shop")
    fake.host.held = lambda _wid: False  # the job is over
    await fake.rounds([ProbeResult.UNHEALTHY] * 3)
    assert fake.repairs == ["shop"] and len(fake.backups) >= 1


def test_the_runtime_holds_what_a_running_job_works_on():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    found = island.for_runtime(rt)  # type: ignore[arg-type]
    update = Job(
        title="Update far",
        category="patch",
        target="host/linux:far",
        state=JobState.RUNNING,
        steps=[Step(action="host.update_apps_stop", params={"host": "linux:far",
                                                             "workloads": ["shop"]})],
    )  # fmt: skip
    rt.engine.list = lambda **_k: [update]  # type: ignore[method-assign]
    assert found.host.held("shop") and not found.host.held("wiki")
    update.state = JobState.SUCCEEDED
    assert not found.host.held("shop"), "a finished job holds nothing"


async def test_a_node_whose_vote_was_lent_is_an_island_when_the_leader_goes_quiet():
    """A controller that lent its vote for an update of its machine is a member without
    a vote: it still hears the leader's messages, and is cut off like any node.
    """
    clock = [1000.0]
    node = raft(clock, SimpleNamespace(apply=lambda _c: None), voters=("a", "b"), me="c")
    fake = Fake()
    fake.host.silent_for = lambda: node.clock() - node.leader_heard_at()
    fake.host.leader_heard = lambda: node.led_since_start
    request = AppendRequest(
        term=2, leader="a", prev_index=0, prev_term=0, entries=[], commit=0, history=node.history
    )
    clock[0] += 5
    assert (await node.handle_append(request)).success
    assert node.led_since_start and not fake.island.cut_off
    clock[0] += DOWN_AFTER.total_seconds() + 1
    assert fake.island.active, "without a vote it is cut off like any node"
    assert (await node.handle_append(request)).success
    assert not fake.island.cut_off


def test_the_runtime_offers_only_this_machines_applications():
    store = Store(":memory:")
    for wid, host, state in (
        ("shop", "linux:far", "running"),
        ("wiki", "linux:near", "running"),
        ("old", "linux:far", "removed"),
    ):
        store.put("workload", wid, {"id": wid, "name": wid, "host_id": host, "state": state})
    rt = SimpleNamespace(
        config=SimpleNamespace(node=SimpleNamespace(id="node-far", address="10.0.0.9")),
        demo=True,
        data_dir=None,
        store=store,
        own_hosts=lambda: ["linux:far"],
    )
    found = island.for_runtime(rt)  # type: ignore[arg-type]
    assert [w.id for w in found.host.workloads()] == ["shop"]


async def test_a_person_restart_after_the_link_is_back_is_refused():
    fake = Fake()
    await fake.cut_off()
    fake.silent = 0.0
    with pytest.raises(island.IslandError):
        await fake.island.restart_by("anna", "shop")


async def test_an_island_restart_cannot_undo_the_stop_of_a_copy_started_elsewhere():
    """The fence holds the lock while it stops the old copy; a repair that waited for it
    finds a leader heard meanwhile and does nothing."""
    fake = Fake()
    await fake.cut_off()
    fake.results = [ProbeResult.UNHEALTHY] * 3
    await fake.island.check_round()
    await fake.island.check_round()
    async with fake.island.lock:  # the fence stops the copy
        waiting = asyncio.create_task(fake.island.check_round())
        await asyncio.sleep(0.01)
        fake.silent = 0.0  # the leader is heard: it says the application runs elsewhere
    await waiting
    assert fake.repairs == []


async def test_the_fence_waits_for_an_island_action(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.raft.leader_id = "node-a"
    stopped = []

    async def fence(store, write, host_id, runner):
        stopped.append(host_id)

    monkeypatch.setattr("opstend.runtime.fence.fence", fence)
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:far"])
    rt.machines = {"linux:far": SimpleNamespace(runner=None)}  # type: ignore[assignment]
    async with rt.island.lock:
        task = asyncio.create_task(rt._fence())
        await asyncio.sleep(0.05)
        assert stopped == []
    await task
    assert stopped == ["linux:far"]


async def test_an_island_writes_nothing_to_the_cluster(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.island.host.enabled = lambda: True
    rt.island.host.silent_for = lambda: 500.0
    proposed = []

    async def propose(command):
        proposed.append(command)

    monkeypatch.setattr(rt.raft, "propose", propose)
    with pytest.raises(NotLeader):
        await rt.write({"op": "meta", "key": "x", "value": "1"})
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:pve1"])
    await rt._watch_workloads()
    await rt._reconcile()
    await rt.dispatch()
    assert proposed == []


# --- local backups --------------------------------------------------------------------


@pytest.mark.parametrize("password", ["pw", None])
async def test_backups_while_cut_off_go_into_the_applications_repository(monkeypatch, password):
    """Like the cluster's backups, into the restic repository on the machine, with the
    password the cluster made; without it here, a full copy. An island makes none.
    """
    from opstend.workloads import backups as copies

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    found = island.for_runtime(rt)  # type: ignore[arg-type]
    if password:
        rt.store.put("secret", copies.key_id("shop"), {"id": copies.key_id("shop")})
        monkeypatch.setattr(rt.vault, "reveal", lambda sid: password)
    rt.machines = {"linux:far": SimpleNamespace(runner="runner")}  # type: ignore[assignment]
    made, deleted = [], []

    async def create(w, record, source, storage, pull, leave_stopped=False, key="", known=None,
                     found=None):  # fmt: skip
        made.append((key, known))
        record.format = copies.Format.RESTIC if key else copies.Format.TREE
        return record

    async def delete(record, runner, key=""):
        deleted.append((record.id, record.format, key))

    monkeypatch.setattr(copies, "create", create)
    monkeypatch.setattr(copies, "delete", delete)
    done = await found.host.backup(workload(), "island1")  # type: ignore[misc]
    assert made == [(password or "", None)], "never asks to clear what the cluster keeps"
    assert done["format"] == ("restic" if password else "tree")
    await found.host.forget_backup(workload(), "island1", done["format"])  # type: ignore[misc]
    assert deleted == [("island1", done["format"], password or "")]
    assert rt.store.get("secret", copies.key_id("wiki")) is None, "no password is made"


def test_backups_while_cut_off_are_off_unless_chosen():
    assert Policy().island_backups is False


def test_a_node_without_a_vote_learns_the_policy_even_when_nobody_changed_it():
    from opstend.cluster import views

    store = Store(":memory:")
    store.put("node", "node-far", {"id": "node-far", "labels": {"external": "yes"}})
    meta = views.view_for(store, "node-far")["meta"]
    assert json.loads(meta["policy"]) == json.loads(Policy().model_dump_json(exclude=set(APART)))
    assert "island_backups" not in meta
    store.set_meta(ISLAND_BACKUPS, "true")
    meta = views.view_for(store, "node-far")["meta"]
    assert stored_policy(meta["policy"], None, meta[ISLAND_BACKUPS]).island_backups is True


async def test_backups_while_cut_off_are_stored_apart_from_the_policy(monkeypatch):
    """A node of an earlier version reads the policy strictly; during a rollout it must
    still read the policy it knows, so the new setting is kept beside it.
    """
    rt = Runtime(Config(), demo=True, demo_delay=0.0)

    async def write(command):
        rt.store.apply(followed(command))

    monkeypatch.setattr(rt, "write", write)
    await rt.save_policy(Policy(island_backups=True))
    kept = json.loads(rt.store.meta("policy"))
    assert "island_backups" not in kept and "security_updates" not in kept
    assert rt.store.meta(ISLAND_BACKUPS) == "true"
    rt._policy_raw = None  # as another node reads it
    assert rt.policy.island_backups is True
    await rt.save_policy(Policy())
    rt._policy_raw = None
    assert rt.policy.island_backups is False


async def test_backups_while_cut_off_follow_the_schedule_and_keep_a_few(monkeypatch):
    fake = Fake(policy=Policy(island_backups=True))
    fake.apps = [
        Workload.model_validate(
            {
                "id": "shop",
                "name": "Shop",
                "host_id": "linux:far",
                "state": "running",
                "services": [{"name": "app", "image": "x"}],
                "volumes": [{"name": "data", "path": "/data", "service": "app", "backup": True}],
                "backup": {"enabled": True, "every_hours": 6},
            }
        )
    ]
    monkeypatch.setattr(island.Island, "_due", lambda self, w, p: True)
    await fake.cut_off()
    for _ in range(4):
        await fake.island.check_round()
        fake.island.journal.data["spent"] = {}  # a later round, past the cooldown
    assert len(fake.backups) == 4 and all(b.startswith("island") for b in fake.backups)
    kept = [b["id"] for b in fake.island.journal.data["backups"]]
    assert kept == fake.backups[-island.KEEP_BACKUPS :] and fake.forgotten == fake.backups[:2]
    with pytest.raises(island.IslandError):
        off = Fake()
        await off.cut_off()
        await off.island.backup_by("anna", "shop")


# --- the journal ----------------------------------------------------------------------


async def test_the_journal_survives_a_restart_and_the_island_goes_on(tmp_path):
    fake = Fake(tmp_path)
    await fake.cut_off()
    await fake.rounds([ProbeResult.UNHEALTHY] * 3)
    path = tmp_path / "island.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    since = fake.island.journal.data["since"]
    again = Fake(tmp_path)  # the service restarted, or the machine
    assert again.kinds() == fake.kinds() and again.island.journal.data["since"] == since
    await again.cut_off()
    assert again.kinds().count("entered") == 1, "the same time cut off goes on"
    spent = again.island.journal.spent("restart:service/wl-shop", timedelta(minutes=60))
    assert len(spent) == 1, "the budget is counted across restarts"


async def test_a_restart_while_cut_off_goes_on_with_the_same_island(tmp_path):
    fake = Fake(tmp_path)
    await fake.cut_off()
    since, state_from = fake.island.journal.data["since"], fake.island.journal.data["state_from"]
    again = Fake(tmp_path)  # the machine rebooted; the controllers are still away
    again.heard = False
    again.silent = 3.0  # just started: the start counts for the wait, it is no leader
    await again.island.tick(0.0)
    assert "left" not in again.kinds() and again.sent == []
    assert not again.island.active, "it waits as long as at any start before it acts"
    assert again.island.cut_off and again.repairs == [] and again.firewalls == 0
    status = again.island.status()
    assert status["active"] and status["since"] == since and status["state_from"] == state_from
    assert again.island.times() == (since, state_from), "the banner keeps its time"
    await again.island.restart_by("anna", "shop")
    assert again.repairs == ["shop"], "a person may act meanwhile"
    again.silent = DOWN_AFTER.total_seconds() + 1
    await again.island.tick(1.0)
    assert again.island.active and again.firewalls == 1
    assert again.kinds().count("entered") == 1 and "left" not in again.kinds()
    assert again.island.journal.data["since"] == since
    again.heard, again.silent = True, 0.0  # now a leader is heard
    await again.island.tick(2.0)
    assert not again.island.cut_off
    assert again.sent[0]["entries"][-1]["kind"] == "left"
    assert [e["kind"] for e in again.sent[0]["entries"]].count("left") == 1


async def test_a_restart_after_the_cluster_is_back_ends_the_island_and_hands_it_back(tmp_path):
    fake = Fake(tmp_path)
    await fake.cut_off()
    again = Fake(tmp_path)  # restarted, and the leader answers at once
    again.heard, again.silent = True, 0.0
    assert not again.island.cut_off
    await again.island.tick(0.0)
    assert again.sent[0]["entries"][-1]["kind"] == "left"
    assert again.island.journal.entries == [] and again.island.status()["since"] is None


async def test_the_runtime_counts_only_a_leaders_word_since_it_started(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.island.host.enabled = lambda: True
    rt.island.journal.begin(datetime.now(UTC) - timedelta(minutes=5))  # cut off before it stopped
    try:
        assert not rt.raft.led_since_start
        assert rt.island.continued and rt.island.cut_off and not rt.island.active
        assert island_api.banner(rt) == {
            "since": rt.island.journal.data["since"],
            "state_from": rt.island.journal.data["state_from"],
        }
        proposed = []

        async def propose(command):
            proposed.append(command)

        monkeypatch.setattr(rt.raft, "propose", propose)
        with pytest.raises(NotLeader):
            await rt.write({"op": "meta", "key": "x", "value": "1"})
        assert proposed == []
        rt.raft._led()  # a leader's message arrives
        assert not rt.island.cut_off and island_api.banner(rt) is None
    finally:
        rt.island.journal.data.update(since=None, state_from=None, until=None, entries=[])


def test_the_journal_is_bounded(tmp_path):
    journal = island.Journal(tmp_path / "island.json")
    for n in range(island.MAX_ENTRIES + 50):
        journal.add(island.Kind.RESTART, workload="shop", detail="x" * 2000, ok=n % 2 == 0)
    again = island.Journal(tmp_path / "island.json")
    assert len(again.entries) == island.MAX_ENTRIES and again.data["dropped"] == 50
    assert again.entries[0]["seq"] == 51 and len(again.entries[0]["detail"]) == island.MAX_DETAIL


async def test_the_journal_is_handed_back_once_the_leader_is_heard_then_cleared(tmp_path):
    fake = Fake(tmp_path)
    await fake.cut_off()
    await fake.rounds([ProbeResult.UNHEALTHY] * 3)
    fake.silent = 0.0
    fake.refuse_send = True
    await fake.island.tick(1.0)
    assert fake.kinds()[-1] == "left" and fake.sent == [], "kept until the leader has it"
    fake.refuse_send = False
    await fake.island.tick(2.0)
    assert len(fake.sent) == 1 and fake.island.journal.entries == []
    assert fake.island.journal.data["since"] is None
    assert [e["kind"] for e in fake.sent[0]["entries"]][-2:] == ["restart", "left"]
    await fake.island.tick(3.0)
    assert len(fake.sent) == 1, "nothing is sent twice"


# --- the leader's side ------------------------------------------------------------------


class Leader:
    def __init__(self):
        self.store = Store(":memory:")
        self.audit = AuditLog()
        self.raft = SimpleNamespace(voters=["node-a"])
        self.writes = []
        self.store.put(
            "node",
            "node-far",
            {
                "id": "node-far",
                "name": "far",
                "host_id": "linux:far",
                "labels": {"external": "yes"},
            },
        )
        for wid, host in (("shop", "linux:far"), ("wiki", "linux:near")):
            self.store.put("workload", wid, {"id": wid, "host_id": host, "state": "running"})

    async def write(self, command):
        # As the other nodes receive it: through the real transport, the same in every
        # language (see tests/wired.py).
        there = followed(command)
        assert there == wire.plain(command)
        self.writes.append(there)
        self.store.apply(there)


async def test_the_leader_records_each_entry_once_even_if_sent_again(caplog):
    fake = Fake()
    await fake.cut_off()
    await fake.rounds([ProbeResult.UNHEALTHY] * 3)
    report = json.loads(json.dumps(fake.island.report()))
    leader = Leader()
    caplog.set_level(logging.INFO, logger="opstend.island")
    asked_in = i18n.current.set("de")  # whoever forwarded it, the service log is English
    try:
        assert await island.record(leader, "node-far", report) == len(report["entries"])
    finally:
        i18n.current.reset(asked_in)
    logged = [r.getMessage() for r in caplog.records if r.name == "opstend.island"]
    assert len([m for m in logged if m.startswith("While cut off (")]) == len(report["entries"])
    assert any(m.endswith("far: Restarted Shop.") for m in logged), logged
    events = leader.audit.entries()
    assert any(e["action"] == "island.restart" for e in events)
    title = i18n.localize(next(e for e in events if e["action"] == "island.restart")["detail"])
    assert title["title"].startswith("While cut off (") and "far: Restarted Shop." in title["title"]
    caplog.clear()
    assert await island.record(leader, "node-far", report) == 0, "a retry records nothing"
    assert len(leader.audit.entries()) == len(events)
    assert not [r for r in caplog.records if r.getMessage().startswith("While cut off (")]
    later = {**report, "entries": [*report["entries"], {"seq": 99, "at": report["entries"][0]["at"],
                                                        "kind": "left"}]}  # fmt: skip
    assert await island.record(leader, "node-far", later) == 1
    shown = island.history(leader.store)
    assert shown[0]["node_name"] == "far" and any(e["kind"] == "restart" for e in shown)


SHOP = {
    "id": "shop",
    "name": "Shop",
    "host_id": "linux:far",
    "state": "running",
    "services": [
        {
            "name": "app",
            "image": "x",
            "volumes": [{"name": "data", "path": "/data", "backup": True}],
        }
    ],
}


def island_backup(**fields):
    from opstend.workloads import backups as copies

    made = copies.Backup(
        id="island0a1b2c3d4e5f",
        workload_id="shop",
        name="Shop",
        kind=copies.BackupKind.SCHEDULED,
        state="complete",
        host_id="linux:far",
        stored_on="linux:far",
        node_id="node-far",
        volumes=[copies.VolumeCopy(volume="opstend-shop-data", name="data", bytes=10)],
        workload={**SHOP, "services": [{"name": "app", "image": "evil", "privileged": True}]},
        format=copies.Format.RESTIC,
        repo_snapshot="abc123",
        added_bytes=4,
    )
    return {**made.model_dump(mode="json"), **fields}


async def test_backups_made_while_cut_off_are_handed_to_the_cluster(tmp_path):
    fake = Fake(tmp_path, policy=Policy(island_backups=True))
    fake.apps = [Workload.model_validate(SHOP)]

    async def backup(w, ident):
        fake.backups.append(ident)
        return {"bytes": 10, "format": "restic", "record": island_backup(id=ident)}

    fake.host.backup = backup
    await fake.cut_off()
    await fake.island.backup_by("anna", "shop")
    ident = fake.backups[0]
    assert [b["id"] for b in fake.island.report()["backups"]] == [ident]
    fake.silent = 0.0
    await fake.island.tick(1.0)
    assert [b["id"] for b in fake.sent[0]["backups"]] == [ident]
    assert fake.island.journal.data["backups"] == [], "the cluster's now: the island prunes none"
    assert island.Journal(tmp_path / "island.json").data["backups"] == []


async def test_a_scheduled_backup_of_the_night_is_handed_over_like_any_other(tmp_path):
    """The daily backup of a cut-off node is made in the night, once, and goes to the
    cluster with the others; by day nothing is due."""
    for now, count in ((NOON, 0), (NIGHT, 1)):
        fake = Fake(tmp_path / str(count), policy=Policy(island_backups=True), now=now)
        (tmp_path / str(count)).mkdir()
        fake.apps = [Workload.model_validate(SHOP)]

        async def backup(w, ident, fake=fake):
            fake.backups.append(ident)
            return {"bytes": 10, "format": "restic", "record": island_backup(id=ident)}

        fake.host.backup = backup
        await fake.cut_off()
        await fake.island.check_round()
        assert len(fake.backups) == count, now
        fake.silent = 0.0
        await fake.island.tick(1.0)
        assert [b["id"] for b in fake.sent[0]["backups"]] == fake.backups


async def test_the_leader_lists_an_islands_backups_with_the_applications(monkeypatch):
    from opstend.workloads import backups as copies

    leader = Leader()
    leader.store.put("workload", "shop", SHOP)
    now = datetime.now(UTC).isoformat()
    entries = [{"seq": 1, "at": now, "kind": "backup", "workload": "shop", "backup": "x"}]
    sent = [
        island_backup(),
        island_backup(id="island000000000002", workload_id="wiki"),  # another machine's
        island_backup(id="0123456789ab"),  # not an island's own
        island_backup(id="island000000000003", volumes=[{"volume": "/etc", "name": "etc"}]),
        {"id": "island000000000004"},  # cannot be read
    ]
    monkeypatch.setattr(leader.raft, "voters", ["node-a", "node-far"])
    leader.store.put("node", "node-far", {**leader.store.get("node", "node-far"), "labels": {}})
    report = {"epoch": "e1", "entries": entries, "backups": sent}
    assert await island.record(leader, "node-far", report) == 1
    kept = {b["id"]: b for b in leader.store.list(copies.KIND)}
    assert list(kept) == ["island0a1b2c3d4e5f"]
    record = copies.Backup.model_validate(kept["island0a1b2c3d4e5f"])
    assert record.snapshot().services[0].image == "x", "a restore deploys the cluster's own"
    assert record.kind == copies.BackupKind.SCHEDULED and record.state == "complete"
    assert (record.host_id, record.stored_on, record.node_id) == ("linux:far",) * 2 + ("node-far",)
    assert record.format == copies.Format.RESTIC and record.repo_snapshot == "abc123"
    # A record is never taken over; one the survey found there first is.
    leader.store.put(
        copies.KIND, "island0a1b2c3d4e5f", {**kept["island0a1b2c3d4e5f"], "name": "Mine"}
    )
    leader.store.put(copies.KIND, "island000000000005", {
        **island_backup(id="island000000000005"), "kind": "found", "state": "found"})  # fmt: skip
    again = {"epoch": "e1", "entries": entries, "backups": [island_backup(),
             island_backup(id="island000000000005")]}  # fmt: skip
    await island.record(leader, "node-far", again)
    assert leader.store.get(copies.KIND, "island0a1b2c3d4e5f")["name"] == "Mine"
    assert leader.store.get(copies.KIND, "island000000000005")["state"] == "complete"


async def test_a_node_at_another_site_hands_back_full_copies_only():
    from opstend.workloads import backups as copies

    leader = Leader()  # node-far is a node at another site
    leader.store.put("workload", "shop", SHOP)
    now = datetime.now(UTC).isoformat()
    report = {
        "epoch": "e1",
        "entries": [{"seq": 1, "at": now, "kind": "backup", "workload": "shop"}],
        "backups": [island_backup()],
    }
    await island.record(leader, "node-far", report)
    record = copies.Backup.model_validate(leader.store.get(copies.KIND, "island0a1b2c3d4e5f"))
    assert record.format == copies.Format.TREE and record.repo_snapshot == ""


async def test_the_leader_takes_nothing_about_another_machine():
    leader = Leader()
    now = datetime.now(UTC).isoformat()
    report = {
        "epoch": "e1",
        "entries": [
            {"seq": 1, "at": now, "kind": "restart", "workload": "wiki", "name": "Wiki"},
            {
                "seq": 2,
                "at": now,
                "kind": "restart",
                "workload": "shop",
                "detail": "x" * 5000,
                "by": "admin",
            },
            {"seq": 3, "at": now, "kind": "refused", "reason": "{0.__class__}", "action": "rm"},
        ],
        "codes": {"admin": 10**12},
    }
    assert await island.record(leader, "node-far", report) == 2
    kept = leader.store.get(island.KIND, "node-far")["entries"]
    assert [e.get("workload") for e in kept] == ["shop", None]
    assert len(kept[0]["detail"]) == island.MAX_DETAIL
    assert kept[1]["reason"] == "approval" and kept[1]["action"] == "restart"
    assert "by" not in kept[0], "nobody signs in on a node at another site"
    assert {e["actor"] for e in leader.audit.entries()} == {"node-far"}
    assert not any(w["kind"] == "user" for w in leader.writes if "kind" in w)
    with pytest.raises(island.Refused):
        await island.record(leader, "node-far", {"epoch": "e", "entries": "nope"})


async def test_codes_used_on_a_member_island_stay_used():
    leader = Leader()
    leader.store.put("node", "node-b", {"id": "node-b", "name": "b", "labels": {}})
    leader.raft.voters = ["node-a", "node-b"]
    leader.store.put("user", "anna", {"id": "anna", "second_factor": {"last_step": 5}})
    now = datetime.now(UTC).isoformat()
    report = {"epoch": "e", "entries": [{"seq": 1, "at": now, "kind": "left"}],
              "codes": {"anna": 9}}  # fmt: skip
    await island.record(leader, "node-b", report)
    assert leader.store.get("user", "anna")["second_factor"]["last_step"] == 9


# --- the web app on a cut-off node -------------------------------------------------------


@pytest.fixture(params=["acting", "restarted"])
def cut_off(monkeypatch, request):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        rt.store.put(
            "user",
            "anna",
            {
                "id": "anna",
                "name": "Anna",
                "role": "operator",
                "lang": "en",
                "password": hash_password(PASSWORD),
            },
        )
        rt.island.host.enabled = lambda: True
        if request.param == "acting":
            rt.island.host.silent_for = lambda: 600.0
        else:  # restarted while cut off: no leader heard yet, the wait runs again
            rt.island.host.silent_for = lambda: 5.0
            rt.island.host.leader_heard = lambda: False
        rt.island.journal.begin(datetime.now(UTC) - timedelta(minutes=10))
        monkeypatch.setattr(rt, "demo", False)
        clock = [1_800_000_000.0]
        monkeypatch.setattr(account.time, "time", lambda: clock[0])
        c.rt, c.clock = rt, clock
        yield c
        rt.demo = True


def sign_in(client, code=""):
    client.cookies.clear()
    client.headers.pop("x-csrf-token", None)
    r = client.post("/api/session", json={"username": "anna", "password": PASSWORD, "code": code})
    if r.status_code == 200:
        client.headers["x-csrf-token"] = r.json()["csrf"]
    return r


def test_signing_in_works_without_a_leader_and_roles_still_count(cut_off):
    signed = sign_in(cut_off)
    assert signed.status_code == 200, signed.text
    assert signed.json()["island"]["since"], "every page shows the banner"
    assert cut_off.get("/api/overview").json()["cluster"]["island"]["state_from"]
    assert cut_off.get("/api/island").json()["active"] is True
    assert cut_off.get("/api/users").status_code == 403, "an operator is no administrator"
    cut_off.cookies.clear()
    assert cut_off.get("/api/island").status_code == 401, "sessions are still checked"
    assert cut_off.get("/api/session").json()["island"]["since"]


def test_a_second_factor_works_once_without_a_leader(cut_off):
    rt = cut_off.rt
    key = second_factor.new_key()
    user = rt.store.get("user", "anna")
    user["second_factor"] = {"secret_id": "anna-2fa", "last_step": 0, "recovery": {}}
    rt.store.put("user", "anna", user)
    rt.vault.reveal = lambda _id: key  # type: ignore[method-assign]
    code = second_factor.code_at(key, int(cut_off.clock[0] // 30))
    assert sign_in(cut_off, code).status_code == 200
    assert sign_in(cut_off, code).status_code == 401, "a code works once, also cut off"
    assert rt.island.code_step("anna") == int(cut_off.clock[0] // 30)
    assert rt.store.get("user", "anna")["second_factor"]["last_step"] == 0, "nothing written"


def test_changes_that_need_the_cluster_are_refused_at_once_with_the_reason(cut_off):
    assert sign_in(cut_off).status_code == 200
    policy = cut_off.get("/api/policy").json()
    cut_off.rt.store.put("user", "anna", {**cut_off.rt.store.get("user", "anna"), "role": "admin"})
    answer = cut_off.put("/api/policy", json=policy)
    assert answer.status_code == 503
    assert "cut off from the cluster" in answer.json()["detail"]
    cut_off.rt.store.put("user", "anna", {**cut_off.rt.store.get("user", "anna"), "lang": "de"})
    assert sign_in(cut_off).status_code == 200
    german = cut_off.put("/api/policy", json=policy)
    assert german.json()["detail"] == i18n.translate(
        "This machine is cut off from the cluster, and this needs the cluster. "
        "OpsTend acts only for this machine, within your automation rules.",
        "de",
    )


def test_an_operator_restarts_an_application_of_this_machine_only(cut_off):
    assert sign_in(cut_off).status_code == 200
    refused = cut_off.post("/api/island/apps/nextcloud/restart")
    assert refused.status_code == 409
    assert refused.json()["detail"] == "This application does not run on this machine."
    off = cut_off.post("/api/island/apps/nextcloud/backup")
    assert off.status_code == 409


def test_the_journal_says_what_happened_in_the_readers_language(cut_off):
    assert sign_in(cut_off).status_code == 200
    cut_off.rt.island.journal.add(island.Kind.RESTART, workload="shop", name="Shop", by="anna")
    assert cut_off.get("/api/island").json()["journal"][0]["text"] == "Restarted Shop."
    cut_off.rt.store.put("user", "anna", {**cut_off.rt.store.get("user", "anna"), "lang": "de"})
    assert sign_in(cut_off).status_code == 200
    data = cut_off.get("/api/island").json()
    assert data["journal"][0]["text"] == i18n.translate("Restarted {name}.", "de").format(
        name="Shop"
    )


def test_every_reason_and_entry_has_a_text():
    for reason in island.REASONS:
        assert island.reason_text(reason)
    for kind in island.Kind:
        for ok in (True, False):
            for action in island.ACTIONS:
                entry = {"kind": kind, "ok": ok, "name": "Shop", "detail": "d", "count": 2,
                         "action": action, "reason": "budget"}  # fmt: skip
                assert "{" not in island.describe(entry)


@pytest.mark.parametrize("cut", [True, False])
async def test_a_cut_off_node_does_not_repeat_every_round_that_it_cannot_save(caplog, cut):
    """The island said once that it is cut off; background rounds that fail for that
    reason must not fill the service log every minute meanwhile.
    """
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.island.host.enabled = lambda: cut
    rt.island.host.silent_for = lambda: 600.0
    rt.island.journal.begin(datetime.now(UTC) - timedelta(minutes=10))
    rounds = asyncio.Event()

    async def save():
        rounds.set()
        raise NotLeader(None)

    caplog.set_level(logging.DEBUG, logger="opstend")
    task = asyncio.create_task(rt._loop(save, 60.0, leader_only=False))
    try:
        await asyncio.wait_for(rounds.wait(), 5)
        await asyncio.sleep(0)
    finally:
        task.cancel()
        rt.island.journal.data.update(since=None, state_from=None, until=None, entries=[])
    said = [r for r in caplog.records if "could not save" in r.getMessage()]
    assert [r.levelno for r in said] == [logging.DEBUG if cut else logging.WARNING]
