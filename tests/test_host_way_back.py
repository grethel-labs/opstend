"""A host update takes a way back first and uses it when the update or the check after it
fails: a Proxmox snapshot of the guest, or snapper on openSUSE. Without one, the
preview says so. Fakes stand in for Proxmox and the machine; the real paths are tested
in the lab (see the pull request that brought this).
"""

import json
import time

import pytest

from opstend import actions
from opstend.adapters.linux import HostFacts
from opstend.adapters.runner import CommandError, Result
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, Job, JobState, StepState
from opstend.core.models import GuestState, Snapshot
from opstend.core.store import Store
from opstend.updates import host_mode, host_update_ops
from opstend.updates import host_way_back as wb
from wired import followed

MAC = "bc:24:11:00:00:01"


class Runner:
    ssh = None

    def __init__(self, machine):
        self.m = machine

    async def run(self, argv, *, check=True, **_):
        m = self.m
        m.ran.append(argv)
        out, code = "", 0
        if argv[:2] == ["systemctl", "list-units"]:
            out = "".join(f"{u} loaded failed failed x\n" for u in sorted(m.failed))
        elif argv == ["cat", "/proc/sys/kernel/random/boot_id"]:
            out = m.boot
        elif argv == ["systemctl", "--no-block", "reboot"]:
            m.boot = f"boot-{len(m.ran)}"
        elif argv[:3] == ["snapper", "-q", "create"]:
            m.snapshots += 1
            out = f"{m.snapshots}\n"
        if check and code:
            raise CommandError(argv, code, "no")
        return Result(argv, code, out, "")


class Machine:
    """A Linux machine as the adapter sees it."""

    def __init__(self, os_id="opensuse-leap", fail=False, breaks=()):
        self.facts = HostFacts(manager="zypper", init="systemd", os={"ID": os_id})
        self.runner = Runner(self)
        self.ran: list[list[str]] = []
        self.failed: set[str] = {"old-broken.service"}
        self.boot, self.snapshots = "boot-1", 40
        self.fail, self.breaks, self.upgraded = fail, set(breaks), False

    async def detect(self):
        return self.facts

    async def upgrade(self, security_only=False, pick=None, removes=()):
        if self.fail:
            raise CommandError(["zypper", "update"], 8, "file conflicts")
        self.upgraded = True
        self.failed |= self.breaks
        return []

    async def reboot_required(self):
        return False


class Proxmox:
    def __init__(self, machine, refuse=False):
        self.machine, self.refuse = machine, refuse
        self.taken, self.rolled, self.deleted, self.started = [], [], [], 0

    async def snapshot(self, guest, name, description=""):
        if self.refuse:
            raise RuntimeError("the storage cannot take snapshots")
        self.taken.append(name)

    async def rollback_snapshot(self, guest, name):
        self.rolled.append(name)
        self.machine.upgraded = False
        self.machine.failed = {"old-broken.service"}

    async def delete_snapshot(self, guest, name):
        self.deleted.append(name)

    async def state(self, guest):
        return GuestState.STOPPED

    async def power(self, guest, action):
        self.started += 1
        self.machine.boot = "boot-after-rollback"


def fleet(tags=("pkg=zypper", "security=marked"), node=False, snapshots=()):
    store = Store()
    store.put("host", "linux:a", {"id": "linux:a", "name": "a", "platform": "linux",
                                  "address": "10.0.0.5", "macs": [MAC], "tags": list(tags)})  # fmt: skip
    store.put("guest", "pve:c:101", {
        "id": "pve:c:101", "host_id": "pve:c:node:pve1", "kind": "vm", "native_id": "101",
        "name": "web", "state": "running", "nics": [{"name": "net0", "mac": MAC.upper()}],
        "snapshots": [Snapshot(name=n).model_dump() for n in snapshots]})  # fmt: skip
    if node:
        for doc in nodes_with(node):
            store.put("node", doc["id"], doc)
    return store


def nodes_with(node):
    """The OpsTend node on machine a (`node`: "voter" or "learner") and two others."""

    def one(i, host, voter):
        # It reported after every reboot of the test (`LiveBackend._node_healthy`).
        return {"id": f"n{i}", "name": f"node-{i}", "address": f"10.0.0.{i}", "host_id": host,
                "state": "healthy", "voter": voter,
                "last_seen": "2999-01-01T00:00:00+00:00"}  # fmt: skip

    return [one(1, "linux:a", node == "voter"), one(2, "linux:b", True), one(3, "linux:c", True)]


BACKENDS: list = []  # the backend of each engine made here, newest last


def engine_for(store, machine, pve=None, other=None):
    linux = {"linux:a": machine, **({"linux:b": other} if other else {})}
    backend = actions.LiveBackend(store, {"pve:c:": pve} if pve else {}, {}, linux)

    async def write(change):
        # As in a cluster: what the followers receive must be what the leader keeps.
        store.apply(followed(change))

    backend.write = write
    backend.reboot_patience = 0.3
    BACKENDS.append(backend)
    registry = ActionRegistry()
    actions.register(registry, store, backend)
    return Engine(store, AuditLog(), registry)


async def update(store, engine, host="linux:a"):
    job = await engine.preview(
        Job(title="t", category="patch", target=host,
            steps=wb.steps(host, False, wb.find(store, host))),
        auto_approve=True,
    )  # fmt: skip
    return job, await engine.run(job.id)


# --- which way back -------------------------------------------------------------------


def test_a_guest_of_a_managed_proxmox_is_found_by_its_network_card():
    assert wb.find(fleet(), "linux:a") == wb.Way("proxmox", guest="pve:c:101")


def test_with_opstend_on_the_machine_its_vote_is_lent_and_its_applications_stop():
    store = fleet(node="voter")
    store.put("workload", "wiki", {"id": "wiki", "name": "Wiki", "host_id": "linux:a",
                                   "state": "running"})  # fmt: skip
    store.put("workload", "old", {"id": "old", "name": "Old", "host_id": "linux:a",
                                  "state": "stopped"})  # fmt: skip
    found = wb.find(store, "linux:a")
    assert found == wb.Way("proxmox", guest="pve:c:101", node="n1", lend=True, apps=["wiki"])
    assert [s.action for s in wb.steps("linux:a", False, found)] == [
        "host.update_vote", "host.update_apps_stop", "host.update_snapshot", "host.patch",
        "host.update_check", "host.update_keep", "host.update_apps_start",
        "host.update_vote_back"]  # fmt: skip
    # A node without a vote lends nothing; snapper stays as it is.
    assert wb.find(fleet(node="learner"), "linux:a").lend is False
    snapper = fleet(tags=("pkg=zypper", "rollback=snapper"), node="voter")
    snapper.delete("guest", "pve:c:101")
    assert [s.action for s in wb.steps("linux:a", False, wb.find(snapper, "linux:a"))] == [
        "host.update_snapshot",
        "host.patch",
        "host.update_check",
        "host.update_keep",
    ]


def test_the_only_controller_lends_its_vote_only_to_a_node_that_may_take_it():
    store = fleet(node="voter")
    for gone in ("n2", "n3"):
        store.delete("node", gone)
    found = wb.find(store, "linux:a")
    assert found.way == "" and "the cluster's only controller" in found.reason
    store.put("node", "n4", {"id": "n4", "name": "n4", "address": "10.0.0.4",
                             "host_id": "linux:d", "state": "healthy", "voter": False})  # fmt: skip
    assert wb.find(store, "linux:a").lend is True
    # A node excluded as a controller may not vote for it.
    store.put("node", "n4", {**store.get("node", "n4"), "labels": {"voter": "no"}})
    assert wb.find(store, "linux:a").way == ""


async def test_without_a_way_back_the_preview_says_so_plainly():
    store = fleet()
    store.delete("guest", "pve:c:101")
    job = await engine_for(store, Machine()).preview(
        Job(title="t", category="patch", target="linux:a",
            steps=wb.steps("linux:a", True, wb.find(store, "linux:a"))),
    )  # fmt: skip
    assert [s.action for s in job.steps] == ["host.patch"]
    assert "No way back on this host: it is not a VM or container on a Proxmox VE" in (
        job.steps[0].effect
    )
    assert "the machine stays as the update left it" in job.steps[0].effect


async def test_with_a_way_back_the_preview_shows_snapshot_check_and_going_back():
    store = fleet()
    job = await engine_for(store, Machine(), Proxmox(Machine())).preview(
        Job(title="t", category="patch", target="linux:a",
            steps=wb.steps("linux:a", False, wb.find(store, "linux:a"))),
    )  # fmt: skip
    effects = [s.effect for s in job.steps]
    assert effects[0] == "Take a Proxmox snapshot of web as the way back for the update of a"
    assert "OpsTend goes back to the snapshot" in effects[1]
    assert effects[2].startswith("Check a after the update") and "go back" in effects[2]
    assert effects[3].startswith("Keep the update of a")


# --- Proxmox --------------------------------------------------------------------------


async def test_proxmox_a_failing_package_manager_goes_back_to_the_snapshot():
    store, machine = fleet(), Machine(fail=True)
    pve = Proxmox(machine)
    _, done = await update(store, engine_for(store, machine, pve))
    assert done.state == JobState.ROLLED_BACK
    assert [s.state for s in done.steps] == [StepState.ROLLED_BACK, StepState.FAILED,
                                             StepState.SKIPPED, StepState.SKIPPED]  # fmt: skip
    assert pve.rolled == pve.taken == [wb.snapshot_name(done.id)] and pve.started == 1
    assert store.get(wb.KIND, "linux:a")["current"]["state"] == wb.WENT_BACK


async def test_proxmox_a_service_that_fails_after_the_update_goes_back_once():
    store, machine = fleet(), Machine(breaks={"nginx.service"})
    pve = Proxmox(machine)
    _, done = await update(store, engine_for(store, machine, pve))
    assert done.state == JobState.ROLLED_BACK
    assert [s.state for s in done.steps][:3] == [StepState.ROLLED_BACK, StepState.ROLLED_BACK,
                                                 StepState.FAILED]  # fmt: skip
    assert "nginx.service" in done.steps[2].error and "old-broken" not in done.steps[2].error
    assert len(pve.rolled) == 1 and not machine.upgraded


async def test_proxmox_a_machine_that_does_not_come_back_goes_back():
    store, machine = fleet(), Machine()
    answers = machine.detect

    async def silent_after_the_update():
        if machine.upgraded:
            raise OSError("no route to host")
        return await answers()

    machine.detect = silent_after_the_update
    pve = Proxmox(machine)
    _, done = await update(store, engine_for(store, machine, pve))
    assert done.state == JobState.ROLLED_BACK and "did not answer within" in done.steps[2].error
    assert len(pve.rolled) == 1 and not machine.upgraded


async def test_proxmox_after_a_good_update_the_earlier_snapshot_goes_and_this_one_stays():
    store, machine = fleet(snapshots=["opstend-update-old"]), Machine()
    store.put(wb.KIND, "linux:a", {"id": "linux:a", "current": {
        "job": "old", "way": "proxmox", "state": wb.PROVED, "guest": "pve:c:101",
        "name": "opstend-update-old"}})  # fmt: skip
    pve = Proxmox(machine)
    _, done = await update(store, engine_for(store, machine, pve))
    assert done.state == JobState.SUCCEEDED and pve.rolled == []
    assert pve.deleted == ["opstend-update-old"]
    kept = store.get(wb.KIND, "linux:a")
    assert kept["current"]["state"] == wb.PROVED and kept["current"]["name"] == pve.taken[0]
    assert kept["earlier"] == []


async def test_proxmox_a_refused_snapshot_changes_nothing_and_is_said_next_time():
    store, machine = fleet(), Machine()
    _, done = await update(store, engine_for(store, machine, Proxmox(machine, refuse=True)))
    assert done.state == JobState.FAILED and not machine.upgraded
    assert "No snapshot could be taken, so nothing was changed" in done.steps[0].error
    again = wb.find(store, "linux:a")
    assert again.way == "" and "Proxmox could not take a snapshot of it" in again.reason


async def test_an_update_that_proved_good_stays_when_a_later_machine_fails():
    """A rollout: machine a was updated and checked, machine b fails. a keeps its update."""
    store, a, b = fleet(), Machine(), Machine(fail=True)
    store.put("host", "linux:b", {"id": "linux:b", "name": "b", "platform": "linux",
                                  "address": "10.0.0.6", "macs": [],
                                  "tags": ["pkg=zypper", "rollback=snapper"]})  # fmt: skip
    pve = Proxmox(a)
    engine = engine_for(store, a, pve, other=b)
    steps = [*wb.steps("linux:a", False, wb.find(store, "linux:a")),
             *wb.steps("linux:b", False, wb.find(store, "linux:b"))]  # fmt: skip
    job = await engine.preview(Job(title="t", category="upgrade", target="fleet", steps=steps),
                               auto_approve=True)  # fmt: skip
    done = await engine.run(job.id)
    assert [s.state for s in done.steps[:4]] == [StepState.DONE] * 4
    assert done.steps[4].state == StepState.ROLLED_BACK  # b's snapper snapshot
    assert pve.rolled == [] and a.upgraded
    assert done.state == JobState.FAILED and "stays in place" in done.message
    assert ["snapper", "-q", "rollback", "41"] in b.ran


# --- snapper --------------------------------------------------------------------------


async def test_snapper_takes_pre_and_post_and_goes_back_with_a_reboot():
    store = fleet(tags=("pkg=zypper", "rollback=snapper"))
    store.delete("guest", "pve:c:101")
    good = Machine()
    _, done = await update(store, engine_for(store, good))
    assert done.state == JobState.SUCCEEDED
    created = [a for a in good.ran if a[:3] == ["snapper", "-q", "create"]]
    assert [a[4] for a in created] == ["pre", "post"] and "--pre-number" in created[1]
    current = store.get(wb.KIND, "linux:a")["current"]
    assert (current["number"], current["post"]) == (41, 42)

    bad = Machine(fail=True)
    _, failed = await update(store, engine_for(store, bad))
    assert failed.state == JobState.ROLLED_BACK
    assert ["snapper", "-q", "rollback", "41"] in bad.ran
    assert ["systemctl", "--no-block", "reboot"] in bad.ran
    # the pair of the good update is removed only once a later update proved good
    assert store.get(wb.KIND, "linux:a")["earlier"][0]["number"] == 41


@pytest.mark.parametrize(
    ("text", "number"), [("42\n", 42), ("  7\n", 7)]
)  # fmt: skip
def test_snapper_numbers_and_configs_are_read(text, number):
    assert wb.parse_number(text) == number
    assert wb.parse_snapper_configs("Config | Subvolume\n-------+----------\nroot   | /\n")
    assert not wb.parse_snapper_configs("Config | Subvolume\n-------+----------\nhome | /home\n")
    assert wb.parse_failed_units("nginx.service loaded failed failed nginx\n") == {"nginx.service"}


async def test_a_job_naming_another_guest_changes_nothing():
    """A job asks for the snapshot of exactly the guest the machine is, never another."""
    store, machine = fleet(), Machine()
    pve = Proxmox(machine)
    engine = engine_for(store, machine, pve)
    steps = wb.steps("linux:a", False, wb.Way("proxmox", guest="pve:c:999"))
    job = await engine.preview(Job(title="t", category="patch", target="linux:a", steps=steps),
                               auto_approve=True)  # fmt: skip
    done = await engine.run(job.id)
    assert done.state == JobState.FAILED and pve.taken == [] and not machine.upgraded
    assert "not the one this job names" in done.steps[0].error


# --- a machine with an OpsTend node and applications -----------------------------------


class Raft:
    """What the leader knows of who stored the log (`HostUpdates._ready_for_snapshot`)."""

    def __init__(self, confirmed=True):
        self.targets = ["n1", "n2", "n3"]
        self.commit_index = 40
        self.match_index = {"n1": 40 if confirmed else 12, "n2": 40, "n3": 40}


def with_node(store, machine, pve, *, hands_over=True, confirmed=True, events=None):
    """An engine whose cluster takes the vote of n1 away once a loan says so, like
    `Runtime._membership`, and gives it back when the loan returns."""
    from opstend.cluster import lent_votes

    events = events if events is not None else []
    engine = engine_for(store, machine, pve)
    b = BACKENDS[-1]

    def voters():
        loan = store.get(lent_votes.KIND, "n1") or {}
        lent = hands_over and loan.get("state") == lent_votes.LENT
        return ["n2", "n3"] if lent else ["n1", "n2", "n3"]

    async def start_app(wl):
        events.append(("start", wl.id))
        return True

    b.voters, b.consensus, b.poll, b.vote_patience = voters, Raft(confirmed), 0.01, 0.2
    b._start_app = start_app
    original = pve.snapshot

    async def snapshot(guest, name, description=""):
        events.append(("snapshot", name))
        await original(guest, name, description)

    pve.snapshot = snapshot
    machine.events = events
    return engine, events


def with_apps(store):
    store.put("workload", "wiki", {"id": "wiki", "name": "Wiki", "host_id": "linux:a",
                                   "state": "running",
                                   "services": [{"name": "app", "image": "wiki:1"}]})  # fmt: skip
    return store


class AppMachine(Machine):
    """Removing containers is seen by `podman container exists`."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.containers = {"wiki-app"}
        self.runner = AppRunner(self)


class AppRunner(Runner):
    async def run(self, argv, *, check=True, **kw):
        if argv[:2] == ["podman", "rm"]:
            self.m.ran.append(argv)
            getattr(self.m, "events", []).append(("rm", *argv[2:]))
            self.m.containers -= set(argv[2:])
            return Result(argv, 0, "", "")
        if argv[:3] == ["podman", "container", "exists"]:
            self.m.ran.append(argv)
            return Result(argv, 0 if argv[3] in self.m.containers else 1, "", "")
        return await super().run(argv, check=check, **kw)


async def test_a_controller_lends_its_vote_and_the_applications_stop_before_the_snapshot():
    store, machine = with_apps(fleet(node="voter")), AppMachine()
    pve = Proxmox(machine)
    engine, events = with_node(store, machine, pve)
    job, done = await update(store, engine)
    assert done.state == JobState.SUCCEEDED, [s.error for s in done.steps]
    assert ["podman", "stop", "--time", "30", "wiki-app"] in machine.ran
    assert events == [("rm", "wiki-app"), ("snapshot", wb.snapshot_name(job.id)),
                      ("start", "wiki")]  # fmt: skip
    assert store.get("workload", "wiki")["state"] == "running"
    record = store.get(wb.KIND, "linux:a")
    assert record["apps_minutes"] == 1 and record["current"]["state"] == wb.PROVED
    starting = next(s for s in done.steps if s.action == "host.update_apps_start")
    assert starting.output["started"] == ["wiki"]
    # Seen in the lab: a new leader ran the step again after the old one had started
    # the application, and the job said it started none.
    again = await BACKENDS[-1].host_updates().start_apps({**starting.params, "job": job.id})
    assert again["started"] == ["wiki"] and events.count(("start", "wiki")) == 1
    from opstend.cluster import lent_votes

    assert store.get(lent_votes.KIND, "n1")["state"] == lent_votes.RETURNING
    assert done.steps[-1].output["votes"] is True


async def test_going_back_starts_the_applications_again_and_returns_the_vote():
    from opstend.cluster import lent_votes

    store, machine = with_apps(fleet(node="voter")), AppMachine(fail=True)
    pve = Proxmox(machine)
    engine, events = with_node(store, machine, pve)
    _, done = await update(store, engine)
    assert done.state == JobState.ROLLED_BACK
    assert pve.rolled == pve.taken and len(pve.rolled) == 1
    assert events[-1] == ("start", "wiki"), "after going back"
    assert store.get("workload", "wiki")["state"] == "running"
    assert store.get(lent_votes.KIND, "n1")["state"] == lent_votes.RETURNING
    assert [s.state for s in done.steps][:2] == [StepState.ROLLED_BACK] * 2


async def test_no_snapshot_before_the_node_holds_the_latest_decisions():
    """Its copy of the log must say that it lent its vote and that the applications
    stopped; otherwise nothing is changed, and the applications start again."""
    store, machine = with_apps(fleet(node="voter")), AppMachine()
    pve = Proxmox(machine)
    engine, events = with_node(store, machine, pve, confirmed=False)
    _, done = await update(store, engine)
    assert done.state == JobState.ROLLED_BACK and pve.taken == [] and not machine.upgraded
    assert "did not confirm the latest decisions" in done.steps[2].error
    assert events == [("rm", "wiki-app"), ("start", "wiki")]


async def test_a_vote_that_is_not_handed_over_stops_the_update_before_anything_changes():
    store, machine = with_apps(fleet(node="voter")), AppMachine()
    pve = Proxmox(machine)
    engine, events = with_node(store, machine, pve, hands_over=False)
    _, done = await update(store, engine)
    assert done.state == JobState.FAILED and "did not hand over its vote" in done.steps[0].error
    assert pve.taken == [] and events == [] and not machine.upgraded
    assert ["podman", "stop", "--time", "30", "wiki-app"] not in machine.ran
    from opstend.cluster import lent_votes

    lent, away = lent_votes.state(store)
    assert lent == {"n1"} and away == set(), "the job is over: the loan is not needed"


async def test_applications_that_appeared_since_the_preview_stop_the_update():
    store, machine = with_apps(fleet(node="learner")), AppMachine()
    pve = Proxmox(machine)
    engine, _ = with_node(store, machine, pve)
    job = await engine.preview(
        Job(title="t", category="patch", target="linux:a",
            steps=wb.steps("linux:a", False, wb.find(store, "linux:a"))),
        auto_approve=True,
    )  # fmt: skip
    store.put("workload", "blog", {"id": "blog", "name": "Blog", "host_id": "linux:a",
                                   "state": "running"})  # fmt: skip
    done = await engine.run(job.id)
    assert done.state == JobState.FAILED and pve.taken == []
    assert "Other applications run on this machine" in done.steps[0].error
    assert [x.output["apps_came"] for x in done.steps if "apps_came" in x.output] == [["blog"]]


@pytest.mark.parametrize(("mode", "then"), [("security", "by itself"), ("manual", "Prepare the")])
async def test_an_application_that_came_since_stops_it_and_it_is_said_who_prepares_it(mode, then):
    """Nothing was changed, so nobody is sent to look; the next one comes by itself only
    where OpsTend installs updates by itself (#1241)."""
    store, machine = fleet(), AppMachine()
    store.put(host_mode.KIND, "linux:a", {"updates": mode})
    pve = Proxmox(machine)
    engine = engine_for(store, machine, pve)
    steps = wb.steps("linux:a", False, wb.find(store, "linux:a"))
    job = await engine.preview(
        Job(title="t", category="patch", target="linux:a", steps=steps), auto_approve=True
    )
    store.put("workload", "blog", {"id": "blog", "name": "Blog", "host_id": "linux:a",
                                   "state": "running"})  # fmt: skip
    done = await engine.run(job.id)
    assert done.state == JobState.FAILED and pve.taken == []
    assert "Blog" in done.steps[0].error and then in done.steps[0].error
    assert done.message == "A step failed. Nothing was changed."
    # The page offers to prepare it again only where nobody else does.
    assert done.steps[0].output.get("apps_came") == (["blog"] if mode == "manual" else None)


async def test_the_preview_says_which_applications_stop_and_for_how_long():
    store = with_apps(fleet(node="voter"))
    engine, _ = with_node(store, AppMachine(), Proxmox(AppMachine()))
    job = await engine.preview(
        Job(title="t", category="patch", target="linux:a",
            steps=wb.steps("linux:a", False, wb.find(store, "linux:a"))),
    )  # fmt: skip
    # The node runs on the host `a`: OpsTend shows it under the node's name (#894).
    effects = [s.effect for s in job.steps]
    assert effects[0].startswith("Take the vote of node-1 away until the update of node-1 proved")
    assert "another controller takes over the lead and carries this job on" in effects[0]
    assert effects[1].startswith("Stop the applications on node-1 (Wiki) and remove their")
    assert "expected after about 10 minutes" in effects[1]
    assert effects[-2] == "Start the applications on node-1 again (Wiki) and check them"
    assert effects[-1] == "Give node-1 its vote back once it is healthy"
    store.put(wb.KIND, "linux:a", {"id": "linux:a", "apps_minutes": 4})
    job = await engine.preview(
        Job(title="t", category="patch", target="linux:a",
            steps=wb.steps("linux:a", False, wb.find(store, "linux:a"))),
    )  # fmt: skip
    assert "at the last update of this machine they were stopped for 4 minutes" in (
        job.steps[1].effect
    )
    # Seen in the lab: "for 1 minutes" (German: "1 Minuten").
    store.put(wb.KIND, "linux:a", {"id": "linux:a", "apps_minutes": 1})
    job = await engine.preview(
        Job(title="t", category="patch", target="linux:a",
            steps=wb.steps("linux:a", False, wb.find(store, "linux:a"))),
    )  # fmt: skip
    assert "they were stopped for a minute at most" in job.steps[1].effect


async def test_a_new_leader_carries_the_update_on_after_the_old_one_lent_its_vote():
    """The leader runs on the machine: lending its vote ends its lead. It saves nothing
    more of the job; the next leader carries it on, and the steps done before are
    taken back too if the update then fails."""
    from opstend.cluster import lent_votes

    store, machine = with_apps(fleet(node="voter")), AppMachine(fail=True)
    pve = Proxmox(machine)
    old, _ = with_node(store, machine, pve)
    leads = {"old": True}
    old._is_leader = lambda: leads["old"]
    b = BACKENDS[-1]
    voters = b.voters

    def stepping_down():
        now = voters()
        if "n1" not in now:
            leads["old"] = False  # its vote is gone: it steps down
        return now

    b.voters = stepping_down
    job = await old.preview(
        Job(title="t", category="patch", target="linux:a",
            steps=wb.steps("linux:a", False, wb.find(store, "linux:a"))),
        auto_approve=True,
    )  # fmt: skip
    left = await old.run(job.id)
    saved = old.get(job.id)
    assert saved.state == JobState.RUNNING and saved.steps[0].state == StepState.RUNNING
    assert pve.taken == [] and left.id == job.id
    new, events = with_node(store, machine, pve)
    new._term = lambda: 2
    adopted = await new.adopt(job.id)
    assert adopted.state == JobState.SCHEDULED
    done = await new.run(job.id)
    assert done.state == JobState.ROLLED_BACK
    assert done.steps[0].state == StepState.ROLLED_BACK, "the vote comes back"
    assert pve.rolled == pve.taken and events[-1] == ("start", "wiki")
    assert store.get(lent_votes.KIND, "n1")["state"] == lent_votes.RETURNING


# --- containers that are not OpsTend's ---------------------------------------------------


class ContainerRunner(Runner):
    async def run(self, argv, *, check=True, **kw):
        if argv[:2] == ["systemctl", "is-active"]:
            state = "activating" if self.m.looked < self.m.activating else "active"
            return Result(argv, 0, f"{state}\ninactive\n", "")
        if argv[:2] == ["podman", "ps"] and "restart-policy=always" in argv:
            self.m.looked += 1
            states = self.m.after(self.m.looked) if self.m.upgraded else {"web": "running"}
            listed = [
                {"Names": [n], "State": s, "StartedAt": self.m.started(n)}
                for n, s in {**states, "off": "exited"}.items()
            ]
            own = {"Names": ["mine"], "State": "exited", "Labels": {"opstend.workload": "x"}}
            return Result(argv, 0, json.dumps([*listed, own]), "")
        return await super().run(argv, check=check, **kw)


class ContainerMachine(Machine):
    def __init__(self, after, started=lambda _name: 100):
        super().__init__()
        self.started = started
        self.facts = HostFacts(manager="zypper", init="systemd", podman="5.4.2",
                               os={"ID": "opensuse-leap"})  # fmt: skip
        self.runner, self.after, self.looked = ContainerRunner(self), after, 0
        self.activating = 0


async def test_a_container_that_does_not_run_after_the_update_goes_back():
    """Its unit no longer fails for it (#983): the containers themselves are looked at."""
    store, machine = fleet(), ContainerMachine(lambda _n: {"web": "exited"})
    pve = Proxmox(machine)
    _, done = await update(store, engine_for(store, machine, pve))
    assert done.state == JobState.ROLLED_BACK and len(pve.rolled) == 1
    assert "did not run again: web." in done.steps[2].error


async def test_containers_that_are_still_being_started_are_waited_for():
    store = fleet()
    machine = ContainerMachine(lambda n: {"web": "created" if n < 3 else "running"})
    engine = engine_for(store, machine, Proxmox(machine))
    BACKENDS[-1].poll = 0.01
    _, done = await update(store, engine)
    assert done.state == JobState.SUCCEEDED


async def test_a_task_that_was_started_again_and_has_ended_is_no_failure():
    store = fleet()
    machine = ContainerMachine(lambda _n: {"web": "exited"})
    machine.started = lambda _name: 200 if machine.upgraded else 100
    _, done = await update(store, engine_for(store, machine, Proxmox(machine)))
    assert done.state == JobState.SUCCEEDED


async def test_a_container_that_stays_down_goes_back_soon_after_the_start_is_through(monkeypatch):
    monkeypatch.setattr(host_update_ops, "SETTLE", 0.05)
    store, machine = fleet(), ContainerMachine(lambda _n: {"web": "exited"})
    machine.activating = 20  # looked at this often while the unit still starts containers
    engine = engine_for(store, machine, Proxmox(machine))
    BACKENDS[-1].poll, BACKENDS[-1].reboot_patience = 0.01, 60
    began = time.monotonic()
    _, done = await update(store, engine)
    assert done.state == JobState.ROLLED_BACK
    assert machine.looked >= 20, "not given up while they were still being started"
    assert time.monotonic() - began < 10, "and not waited for the whole patience"
