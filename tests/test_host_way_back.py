"""A host update takes a way back first and uses it when the update or the check after it
fails: a Proxmox snapshot of the guest, or snapper on openSUSE. Without one, the
preview says so. Fakes stand in for Proxmox and the machine; the real paths are tested
in the lab (see the pull request that brought this).
"""

import pytest

from opstend import actions
from opstend.adapters.linux import HostFacts
from opstend.adapters.runner import CommandError, Result
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, Job, JobState, StepState
from opstend.core.models import GuestState, Snapshot
from opstend.core.store import Store
from opstend.updates import host_way_back as wb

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

    async def upgrade(self, security_only=False, pick=None):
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
        store.put("node", "n1", {"id": "n1", "host_id": "linux:a", "state": "healthy"})
    return store


def engine_for(store, machine, pve=None, other=None):
    linux = {"linux:a": machine, **({"linux:b": other} if other else {})}
    backend = actions.LiveBackend(store, {"pve:c:": pve} if pve else {}, {}, linux)

    async def write(change):
        store.apply(change)

    backend.write = write
    backend.reboot_patience = 0.3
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


def test_with_opstend_on_the_machine_proxmox_is_no_way_back_but_snapper_is():
    found = wb.find(fleet(node=True), "linux:a")
    assert found.way == "" and "OpsTend itself runs on it" in found.reason
    snapper = wb.find(fleet(tags=("pkg=zypper", "rollback=snapper"), node=True), "linux:a")
    assert snapper.way == "snapper"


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
