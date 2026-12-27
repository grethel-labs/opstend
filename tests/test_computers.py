"""A computer is not restarted or updated under a job that works on an application there, and
the other way round (#968)."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from opstend import hostpower, i18n
from opstend.api.app import build_app
from opstend.cluster.consensus import Role
from opstend.config import Config
from opstend.core.jobs import FunctionAction, Job, JobState, NeedsAPerson, Step
from opstend.core.models import Guest
from opstend.core.policy import Autonomy, Category, Policy
from opstend.runtime import Runtime
from opstend.selfmanage import computers
from opstend.updates import host_mode
from opstend.workloads.models import Workload, WorkloadState

FAKED = ("host.update_check", "workload.backup", "host.reboot", "host.patch", "host.update_apps_stop", "guest.power", "workload.move",
         "workload.test", "workload.recover", "opstend.self_update")  # fmt: skip


class Fleet:
    """A runtime whose jobs only wait until the test lets them end."""

    def __init__(self, monkeypatch):
        self.rt = rt = Runtime(Config(), demo=True, demo_delay=0.0)
        rt.raft.role = Role.LEADER
        self.gates, self.ran, self.number = {}, [], 0

        async def put(command):
            rt.store.apply(command)

        rt.engine._writer = put
        monkeypatch.setattr(rt, "write", put)

        async def run(params, ctx):
            self.ran.append(ctx.job.id)
            await self.gates.setdefault(ctx.job.id, asyncio.Event()).wait()
            return {}

        for action in FAKED:
            rt.registry._actions.pop(action, None)
            rt.registry.register(
                FunctionAction(action, action, describe=lambda p: "x", execute=run)
            )

    async def start(self):
        for job in self.rt.engine.list(open_only=True):
            await self.rt.engine.withdraw(job.id, "not part of this test")
        for app in self.rt.store.list("workload"):
            self.rt.store.apply({"op": "delete", "kind": "workload", "id": app["id"]})
        auto = dict.fromkeys(Category, Autonomy.AUTO)
        await self.rt.save_policy(Policy(autonomy=auto))
        linux = [h for h in self.rt.fleet().hosts() if h.platform == "linux"]
        self.one, self.two, self.three = (h.id for h in linux[:3])
        nodes = {n["host_id"] for n in self.rt.store.list("node")}
        assert nodes, "the demo has nodes"

    def app(self, name, host):
        doc = Workload(id=name, name=name, state=WorkloadState.RUNNING, host_id=host)
        self.rt.store.put("workload", name, doc.model_dump(mode="json"))
        return name

    async def add(self, kind, target, *, by="alice", urgent=True, not_before=None, **params):
        """A job; `by`: who approved it ("policy" for the rules, None for nobody yet)."""
        self.number += 1
        job = Job(title=f"job {self.number}", category="patch", target=target, urgent=urgent,
                  requested_by="system" if by == "policy" else "alice", not_before=not_before,
                  steps=[Step(action=kind, params=params)])  # fmt: skip
        job = await self.rt.engine.preview(job, auto_approve=by == "policy")
        if by not in (None, "policy"):
            job = await self.rt.engine.approve(job.id, by, job.fingerprint, in_person=True)
        return job

    async def move(self, app, to, **how):
        return await self.add("workload.move", f"workload/{app}", workload=app, host=to, **how)

    async def reboot(self, host, **how):
        return await self.add("host.reboot", f"host/{host}", host=host, **how)

    async def test(self, app, **how):
        return await self.add("workload.test", f"workload/{app}", workload=app, **how)

    async def look(self, rounds=2):
        for _ in range(rounds):
            await self.rt.dispatch()
            await asyncio.sleep(0.01)

    async def finish(self, job):
        self.gates.setdefault(job.id, asyncio.Event()).set()
        if job.id in self.rt._active:
            await self.rt._active[job.id][2]
        await self.look()

    def runs(self, job):
        return self.rt.engine.get(job.id).state == JobState.RUNNING

    def said(self, job):
        return self.rt.engine.get(job.id).message

    def node_state(self, host, state):
        for node in self.rt.store.list("node"):
            if node["host_id"] == host:
                self.rt.store.put("node", node["id"], {**node, "state": state})

    def put(self, job, **change):
        kept = self.rt.engine.get(job.id).model_copy(update=change)
        self.rt.store.put("job", job.id, kept.model_dump(mode="json"))


@pytest.fixture
async def fleet(monkeypatch):
    made = Fleet(monkeypatch)
    await made.start()
    yield made
    for gate in made.gates.values():
        gate.set()
    for _lane, _touched, task in list(made.rt._active.values()):
        task.cancel()


def test_every_action_that_holds_a_computer_says_where_it_is_named():
    holding = {a for a, kind in computers.ACTIONS.items() if kind != computers.NONE}
    named, elsewhere = set(computers.NAMES), set(computers.ELSEWHERE)
    assert holding - named - elsewhere == set(), "say in computers.NAMES where it works"
    assert named & elsewhere == set()
    assert (named | elsewhere) - holding == set()


def test_every_named_parameter_leads_to_a_computer(monkeypatch):
    """One step for every parameter the table knows, on a fleet where each leads to a
    computer: a parameter nobody reads would find none."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    store = rt.store
    node = next(n for n in store.list("node") if n["host_id"])
    host = store.get("host", node["host_id"])
    store.put("host", host["id"], {**host, "address": "192.0.2.68"})
    pve = "pve:x:node:a"
    store.put("host", pve, {**host, "id": pve, "address": "192.0.2.69", "macs": []})
    store.put("guest", "pve:x:1", {"id": "pve:x:1", "host_id": pve, "native_id": "1",
                                   "name": "g", "kind": "vm"})  # fmt: skip
    store.put("backup", "b", {"id": "b", "stored_on": pve})
    store.put("service", "s", {"id": "s", "name": "s", "host_id": pve})
    store.put("firewall_left", "n", {"id": "n", "cluster": "x"})
    store.put("workload", "w", Workload(id="w", name="w", host_id=pve).model_dump(mode="json"))
    store.put("directory", "vm", {"host": pve, "server": node["id"]})
    values = {"host": pve, "node": node["id"], "server": node["id"], "guest": "pve:x:1",
              "template": "pve:x:1", "backup": "b", "address": "192.0.2.69", "service": "s",
              "cluster": "x", "note": "n", "workload": "w", "apps": ["w"]}  # fmt: skip
    keys = {key for names in computers.NAMES.values() for key in names}
    assert keys - set(values) - {"port_server"} == set()
    read = computers.Computers(store, node["id"])
    for action, names in computers.NAMES.items():
        # A rescue never holds where the application was, only where it goes.
        rescued = {"workload"} if action in computers.RESCUES else set()
        for key in set(names) - {"port_server"} - rescued:
            job = Job(title="t", category="patch", target="x",
                      steps=[Step(action=action, params={key: values[key]})])  # fmt: skip
            claim = read.claim(job, [])
            assert claim.alone | claim.shared, (action, key)
    for action in ("directory.realm", "directory.backup", "core.move_cutover"):
        job = Job(title="t", category="patch", target="x", steps=[Step(action=action)])
        assert read.claim(job, []).shared, action


async def test_a_machine_is_moved_alone_its_new_computer_shared(fleet):
    guest = Guest(id="pve:x:1", host_id=fleet.one, native_id="1", name="vm", kind="vm")
    fleet.rt.store.put("guest", guest.id, guest.model_dump(mode="json"))
    job = Job(title="t", category="reschedule", target=f"guest/{guest.id}",
              steps=[Step(action="guest.migrate",
                          params={"guest": guest.id, "host": fleet.two})])  # fmt: skip
    claim = computers.Computers(fleet.rt.store).claim(job, [])
    assert claim.alone == {guest.id}
    assert {fleet.one, fleet.two} <= claim.shared


def test_every_action_is_sorted(monkeypatch):
    names = set(Runtime(Config(), demo=True, demo_delay=0.0).registry.names())
    assert names - set(computers.ACTIONS) == set(), "say in computers.ACTIONS what they hold"
    assert set(computers.ACTIONS) - names == set()


@pytest.mark.parametrize("end", ["source", "target"])
async def test_a_restart_waits_for_a_move(fleet, end):
    app = fleet.app("broker", fleet.one)
    move = await fleet.move(app, fleet.two)
    await fleet.look()
    reboot = await fleet.reboot(fleet.one if end == "source" else fleet.two, by="policy")
    await fleet.look()
    assert fleet.runs(move) and not fleet.runs(reboot)
    assert "job 1" in fleet.said(reboot) and "it works on" in fleet.said(reboot)
    await fleet.finish(move)
    assert fleet.runs(reboot) and fleet.said(reboot) == ""


async def test_work_on_an_application_waits_for_the_restart(fleet):
    app = fleet.app("broker", fleet.one)
    reboot = await fleet.reboot(fleet.one)
    await fleet.look()
    test = await fleet.test(app)
    await fleet.look()
    assert fleet.runs(reboot) and not fleet.runs(test)
    await fleet.finish(reboot)
    assert fleet.runs(test)


async def test_two_applications_of_one_computer_run_side_by_side(fleet):
    one = await fleet.test(fleet.app("broker", fleet.one))
    two = await fleet.test(fleet.app("kuma", fleet.one))
    await fleet.look()
    assert fleet.runs(one) and fleet.runs(two)


async def test_an_update_that_stops_applications_does_not_wait_for_itself(fleet):
    app = fleet.app("broker", fleet.one)
    update = await fleet.add("host.update_apps_stop", f"host/{fleet.one}", host=fleet.one,
                             workloads=[app])  # fmt: skip
    await fleet.look()
    assert fleet.runs(update)


async def test_an_application_in_a_virtual_machine_holds_the_machine_under_it(fleet):
    mac = "02:00:00:00:00:68"
    vm = fleet.rt.store.get("host", fleet.one)
    fleet.rt.store.put("host", fleet.one, {**vm, "macs": [mac]})
    guest = Guest(id="pve:x/1", host_id=fleet.two, native_id="1", name="vm", kind="vm",
                  nics=[{"name": "n", "mac": mac}])  # fmt: skip
    fleet.rt.store.put("guest", guest.id, guest.model_dump(mode="json"))
    test = await fleet.test(fleet.app("broker", fleet.one))
    await fleet.look()
    machine = await fleet.reboot(fleet.two)
    stop = await fleet.add("guest.power", "guest/pve:x/1", guest=guest.id, action="stop")
    await fleet.look()
    assert fleet.runs(test) and not fleet.runs(machine) and not fleet.runs(stop)


async def test_what_a_person_approved_goes_before_the_rules_own_queue(fleet):
    app = fleet.app("broker", fleet.one)
    busy = await fleet.test(app)
    await fleet.look()
    automatic = await fleet.reboot(fleet.one, by="policy")
    await fleet.look()
    person = await fleet.test(fleet.app("kuma", fleet.one))
    await fleet.look()
    assert fleet.runs(busy) and not fleet.runs(automatic)
    assert fleet.runs(person), "a waiting restart of the rules does not hold a person's job"


@pytest.mark.parametrize("by", ["alice", "policy"])
async def test_a_waiting_restart_is_not_overtaken_for_ever(fleet, by):
    busy = await fleet.test(fleet.app("broker", fleet.one))
    await fleet.look()
    reboot = await fleet.reboot(fleet.one, by=by)
    later = await fleet.add("workload.test", "workload/kuma", by="policy",
                            workload=fleet.app("kuma", fleet.one))  # fmt: skip
    await fleet.look()
    assert not fleet.runs(reboot) and not fleet.runs(later)
    assert "comes first" in fleet.said(later)
    await fleet.finish(busy)
    assert fleet.runs(reboot) and not fleet.runs(later)


@pytest.mark.parametrize("why", ["unapproved", "not due", "kill switch", "restart", "secrets",
                                 "rule"])  # fmt: skip
async def test_a_job_that_could_not_start_keeps_no_computer(fleet, monkeypatch, why):
    await fleet.test(fleet.app("broker", fleet.one))
    await fleet.look()
    how = {"by": "policy"}
    if why == "unapproved":
        how = {"by": None}
    if why == "not due":
        how["not_before"] = datetime.now(UTC) + timedelta(days=1)
    if why == "rule":
        fleet.rt.store.put(host_mode.KIND, fleet.one, {"id": fleet.one, "updates": "manual"})
        stuck = await fleet.add("host.patch", f"host/{fleet.one}", host=fleet.one, **how)
        fleet.put(stuck, idempotency_key=f"patch:{fleet.one}")
    else:
        stuck = await fleet.reboot(fleet.one, **how)
    if why == "kill switch":
        policy = fleet.rt.policy.model_copy(update={"kill_switch": True})
        await fleet.rt.save_policy(policy)
    if why == "restart":
        monkeypatch.setattr(fleet.rt, "_held_for_restart", lambda job: job.id == stuck.id)
    if why == "secrets":

        def holds(self, job):
            return "waits for secrets" if job.id == stuck.id else None

        monkeypatch.setattr("opstend.secrets_wait.Round.holds", holds)
    later = await fleet.test(fleet.app("kuma", fleet.one))
    await fleet.look()
    assert not fleet.runs(stuck) and fleet.runs(later), fleet.said(later)


async def test_a_job_whose_computers_cannot_be_told_waits_alone(fleet):
    fleet.app("broker", fleet.one)
    reboot = await fleet.reboot(fleet.two)
    await fleet.look()
    broken = await fleet.add("host.reboot", "guest/none", guest="none")
    bad = await fleet.add("guest.migrate", "guest/none", guest="none")
    fleet.put(bad, steps=[Step(action="workload.test", params={"workload": "x", "host": 5})])
    fleet.rt.store.put("workload", "x", {"id": "x", "name": 7})
    fleet.put(bad, target="workload/x")
    fine = await fleet.test("broker")
    await fleet.look()
    assert fleet.runs(reboot) and fleet.runs(fine) and fleet.runs(broken)
    assert not fleet.runs(bad) and "cannot be told" in fleet.said(bad)


async def test_after_a_change_of_leader(fleet):
    app = fleet.app("broker", fleet.one)
    fleet.rt.raft.term = 3
    old = await fleet.test(app)
    fleet.put(old, state=JobState.RUNNING, term=2)  # the leader before was running it
    new = await fleet.reboot(fleet.one)
    await fleet.look()
    assert not fleet.runs(new), "what ran before still holds its computer"
    for job in (old, new):  # both carried on: they ran side by side before
        fleet.put(job, state=JobState.SCHEDULED, term=2)
    await fleet.look()
    assert fleet.runs(old) and fleet.runs(new)


async def test_an_update_of_opstend_does_not_wait_for_what_it_ends(fleet):
    node = next(n for n in fleet.rt.store.list("node") if n["host_id"])
    app = fleet.app("broker", node["host_id"])
    running, other = await fleet.test(app), await fleet.test(fleet.app("kuma", node["host_id"]))
    await fleet.look()
    update = await fleet.add("opstend.self_update", "opstend", node=node["id"],
                             interrupt=[running.id])  # fmt: skip
    await fleet.look()
    assert not fleet.runs(update), "it waits for what it does not end"
    await fleet.finish(other)
    assert fleet.runs(update) and fleet.runs(running)


async def test_a_rescue_holds_only_where_it_goes(fleet):
    app = fleet.app("broker", fleet.one)
    reboot = await fleet.reboot(fleet.one)
    await fleet.look()
    rescue = await fleet.add("workload.recover", f"workload/{app}", workload=app, host=fleet.two)
    await fleet.look()
    assert fleet.runs(reboot) and fleet.runs(rescue)


async def test_ending_a_job_lets_the_restart_in(fleet):
    move = await fleet.move(fleet.app("broker", fleet.one), fleet.two)
    await fleet.look()
    reboot = await fleet.reboot(fleet.two)
    await fleet.look()
    assert not fleet.runs(reboot)
    await fleet.rt.engine.end(move.id, "alice")
    await asyncio.sleep(0.5)
    await fleet.look()
    assert fleet.runs(reboot)


async def test_a_job_being_ended_holds_no_computer_that_does_not_answer(fleet):
    node = next(n for n in fleet.rt.store.list("node") if n["host_id"])
    dead = node["host_id"]
    alive = next(h for h in (fleet.one, fleet.two, fleet.three) if h != dead)
    app = fleet.app("broker", dead)
    move = await fleet.move(app, alive)
    await fleet.look()
    fleet.node_state(dead, "down")
    there, here = await fleet.reboot(dead), await fleet.reboot(alive)
    same = await fleet.add("workload.test", f"workload/{app}", workload=app)
    await fleet.look()
    assert not fleet.runs(there), "nobody ended the move: everything stays held"
    fleet.put(move, ended_by="alice")
    # A command of it that still waits for the dead computer.
    fleet.rt.engine._commands[move.id].until["x"] = asyncio.get_running_loop().time() + 600
    fleet.node_state(dead, "healthy")
    await fleet.look()
    assert not fleet.runs(there), "it answers again: held again"
    assert "at the latest" in fleet.said(there)
    fleet.node_state(dead, "down")
    # Woken: the cluster has its answer before the stored state says so.
    fleet.rt.raft._heard[node["id"]] = fleet.rt.raft.clock()
    await fleet.look()
    assert not fleet.runs(there), "it takes a command again, and the old one may still run"
    del fleet.rt.raft._heard[node["id"]]
    await fleet.look()
    assert fleet.runs(there)
    assert not fleet.runs(here), "where it still answers stays held, also for a person"
    assert not fleet.runs(same), "what it works on stays held until it has ended"


async def test_a_job_carried_on_does_not_run_beside_one_that_began_since(fleet, monkeypatch):
    app = fleet.app("broker", fleet.one)
    fleet.rt.raft.term = 3
    old = await fleet.reboot(fleet.one)
    fleet.put(old, state=JobState.SCHEDULED, term=2)  # the leader before was running it
    held = [old.id]
    monkeypatch.setattr(fleet.rt, "_held_for_restart", lambda job: job.id in held)
    new = await fleet.test(app)
    await fleet.look()
    assert fleet.runs(new) and not fleet.runs(old)
    held.clear()
    await fleet.look()
    assert not fleet.runs(old), "it began after this one: they never ran side by side"
    await fleet.finish(new)
    assert fleet.runs(old)


async def test_nothing_is_restarted_beside_a_job_nobody_can_place(fleet):
    broken = await fleet.test(fleet.app("broker", fleet.one))
    await fleet.look()
    assert fleet.runs(broken)
    fleet.rt.store.put("workload", "broker", {"id": "broker", "name": 7})
    reboot = await fleet.reboot(fleet.two)
    other = await fleet.test(fleet.app("kuma", fleet.one))
    await fleet.look()
    assert not fleet.runs(reboot) and "cannot be told" in fleet.said(reboot)
    assert fleet.runs(other), "work beside it carries on"
    fleet.rt.store.apply({"op": "delete", "kind": "workload", "id": "broker"})


async def test_a_rescue_does_not_wait_behind_a_waiting_restart(fleet):
    backup = await fleet.add("workload.backup", "workload/kuma",
                             workload=fleet.app("kuma", fleet.two))  # fmt: skip
    await fleet.look()
    reboot = await fleet.reboot(fleet.two)
    await fleet.look()
    assert fleet.runs(backup) and not fleet.runs(reboot)
    app = fleet.app("broker", fleet.one)
    rescue = await fleet.add("workload.recover", f"workload/{app}", workload=app, host=fleet.two)
    await fleet.look()
    assert fleet.runs(rescue), fleet.said(rescue)


@pytest.mark.parametrize("at", ["target", "elsewhere"])
async def test_a_rescue_waits_only_for_the_computer_a_rollout_is_at(fleet, at):
    now = fleet.two if at == "target" else fleet.three
    rollout = await fleet.reboot(now)
    steps = [Step(action="host.reboot", params={"host": now}),
             Step(action="host.reboot", params={"host": fleet.two if now != fleet.two
                                                else fleet.three})]  # fmt: skip
    fleet.put(rollout, steps=steps)
    await fleet.look()
    assert fleet.runs(rollout)
    app = fleet.app("broker", fleet.one)
    rescue = await fleet.add("workload.recover", f"workload/{app}", workload=app, host=fleet.two)
    plain = await fleet.test(fleet.app("kuma", fleet.two))
    await fleet.look()
    assert fleet.runs(rescue) == (at == "elsewhere")
    assert not fleet.runs(plain), "other work waits for the whole rollout"


# -- restart without waiting (#972) -----------------------------------------------------------


@pytest.mark.parametrize("way", ["approve", "start"])
async def test_a_restart_a_person_wants_anyway_does_not_wait_and_takes_the_others_place(fleet, way):
    move = await fleet.move(fleet.app("broker", fleet.one), fleet.two)
    await fleet.look()
    waiting = await fleet.reboot(fleet.one)
    await fleet.look()
    assert not fleet.runs(waiting)
    if way == "approve":
        forced = await fleet.reboot(fleet.one, anyway=True)
    else:
        forced = await fleet.add(
            "host.reboot", f"host/{fleet.one}", by=None, host=fleet.one, anyway=True
        )
        await fleet.rt.engine.start_at(forced.id, "anna", None, in_person=True)
    await fleet.look()
    assert fleet.runs(forced) and fleet.runs(move)
    replaced = fleet.rt.engine.get(waiting.id)
    assert replaced.state == JobState.CANCELLED and "without waiting" in replaced.message


@pytest.mark.parametrize("by", ["policy", "zorec"])
async def test_only_a_person_lets_a_restart_cut_off_what_runs(fleet, by):
    job = await fleet.add("host.reboot", f"host/{fleet.one}", by=None, host=fleet.one, anyway=True)
    auto = await fleet.rt.engine.preview(
        Job(title="t", category="power", target=job.target,
            steps=[Step(action="host.reboot", params={"host": fleet.one, "anyway": True})]),
        auto_approve=True,
    )  # fmt: skip
    assert auto.state == JobState.AWAITING_APPROVAL
    with pytest.raises(NeedsAPerson):
        await fleet.rt.engine.approve(job.id, by, job.fingerprint)


async def test_it_is_offered_for_a_restart_that_waits_or_was_refused_and_nowhere_else(fleet):
    def held(ident, state, message="", refused=False, steps=None):
        step = Step(action="host.reboot", params={"host": fleet.one})
        step.output = {"refused_by_computer": True} if refused else {}
        job = Job(id=ident, title="t", category="power", target=f"host/{fleet.one}",
                  steps=steps or [step], message=message)  # fmt: skip
        job.state = state
        if message == waits_for:
            job.i18n = i18n.capture({"message": waits_for})
        fleet.rt.store.put("job", ident, job.model_dump(mode="json"))

    waits_for = computers._working("t", fleet.one)
    held("waits", JobState.SCHEDULED, message=waits_for)
    held("window", JobState.SCHEDULED, message="waits for the maintenance window")
    held("refused", JobState.FAILED, refused=True)
    held("broken", JobState.FAILED)
    held("due", JobState.SCHEDULED)
    held("other", JobState.SCHEDULED, "waits", steps=[Step(action="host.patch", params={})])
    transport = httpx.ASGITransport(app=build_app(fleet.rt))
    async with httpx.AsyncClient(transport=transport, base_url="https://opstend") as client:
        client.headers["x-csrf-token"] = (await client.get("/api/session")).json()["csrf"]
        for ident, waits in (("waits", True), ("window", False), ("refused", False)):
            assert (await client.get(f"/api/jobs/{ident}")).json()["waits_for_computer"] is waits
        for ident in ("waits", "refused"):
            made = await client.post(f"/api/jobs/{ident}/restart-anyway")
            assert made.status_code == 200, made.text
            job = made.json()
            assert job["state"] == "awaiting_approval"
            [step] = job["steps"]
            assert step["params"] == {"host": fleet.one, "anyway": True,
                                      "approved_by_a_person": True}  # fmt: skip
        for ident in ("window", "broken", "due", "other"):
            assert (await client.post(f"/api/jobs/{ident}/restart-anyway")).status_code == 409


def cut_off(fleet, host):
    zone = computers.window_zone(fleet.rt.store)
    return computers.cut_off_by_restart(fleet.rt.store, host, zone)


async def test_the_preview_of_a_restart_without_waiting_names_what_it_cuts_off(fleet):
    move = await fleet.move(fleet.app("broker", fleet.one), fleet.two)
    await fleet.look()
    assert fleet.runs(move)
    said = str(hostpower.describe(fleet.rt.store, fleet.one, "box", True,
                                  cut_off(fleet, fleet.one)))  # fmt: skip
    started = fleet.rt.engine.get(move.id).steps[0].started_at
    local = started.astimezone(computers.window_zone(fleet.rt.store))
    assert "cut off" in said and "job 1" in said and f"since {local:%H:%M})" in said
    assert cut_off(fleet, fleet.three) == ""
    assert "cut off" not in str(hostpower.describe(fleet.rt.store, fleet.one, "box"))
