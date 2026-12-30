"""A cut-off change of the runtime goes back or is finished by the next leader (#975)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from opstend import actions, i18n
from opstend.core.audit import AuditLog
from opstend.core.jobs import PERSON, ActionRegistry, Engine, JobError, JobState, NeedsAPerson
from opstend.core.policy import Governor, Policy
from opstend.selfmanage import system_services
from opstend.selfmanage.reconciler import Reconciler
from opstend.workloads import comeback, relocate, relocate_job, runtime_resume
from test_comeback_jobs import setup

VM = "libvirt-vm"


def mark(*, ran=False, ran_min=0, since=True, back=False, after=None, before=None):
    before = before or {"id": "notes", "runtime": "", "host_id": "linux:a"}
    at = datetime.now(UTC)
    return comeback.Mark(
        id="notes", host_id=before["host_id"], was_running=True, runtime_change=True,
        before=before, after=after or {**before, "runtime": VM, "host_id": "linux:vm"},
        since=at.isoformat() if since else "", ran=ran, back=back,
        ran_at=(at - timedelta(minutes=ran_min)).isoformat() if ran else "",
    )  # fmt: skip


OLD = {"runtime": "", "state": "moving"}
NEW = {"runtime": VM, "state": "running"}


@pytest.mark.parametrize(
    # What the mark says, made in the test: its times count back from then, not from when
    # the tests were collected.
    ("said", "current", "action"),
    [
        ({}, OLD, comeback.Action.RUNTIME),
        ({"ran": True, "ran_min": 2}, OLD, comeback.Action.RUNTIME),
        ({"ran": True, "ran_min": 11}, OLD, comeback.Action.ASK),  # real new data there
        ({"since": False}, OLD, comeback.Action.ASK),  # a mark of an earlier version
        ({"since": False}, NEW, comeback.Action.DROP),
        ({}, NEW, comeback.Action.RUNTIME),  # the record of the old copy
        ({}, {"runtime": "", "state": "removed"}, comeback.Action.DROP),
        ({}, None, comeback.Action.DROP),
    ],
)
def test_what_is_done_about_a_cut_off_change(said, current, action):
    assert comeback.decide(mark(**said), current) == action


class Cut(BaseException):
    """The leader is gone in the middle of a step."""


class World:
    """Two places of one application: what runs where, and every step taken."""

    def __init__(self, store, monkeypatch, *, running: set[str]):
        self.store, self.running, self.made = store, set(running), {"linux:a", "linux:vm"}
        self.vault, self.stuck, self.shared = None, set(), []
        self.always, self.steps, self.cut_at, self.away = set(running), [], None, set()
        world = self

        class Backend:
            name = "fake"

            def units(self, w):
                return ["notes-web"]

            async def stop(self, runner, names, **_):
                world.step("stop", runner.host)
                world.running.discard(runner.host)

            async def start_all(self, runner, names, network, **_):
                world.step("start", runner.host)
                world.running.add(runner.host)
                assert len(world.running) == 1, f"two copies run: {world.steps}"

            async def states(self, runner, names, **_):
                world.reach(runner.host)
                if runner.host not in world.made or runner.host in world.stuck:
                    there = runner.host in world.stuck
                    return {n: SimpleNamespace(running=True) for n in names} if there else {}
                return {n: SimpleNamespace(running=runner.host in world.running) for n in names}

            async def remove(self, w, runner, *, purge):
                world.step("remove", runner.host, purge)
                world.made.discard(runner.host)

        async def restore_forwarders(*_):
            return None

        async def wait_running(backend, runner, names, **_):
            return []

        async def address(*_, **__):
            return None

        monkeypatch.setattr(runtime_resume, "backend_for", lambda w=None: Backend())
        monkeypatch.setattr(relocate, "restore_forwarders", restore_forwarders)
        monkeypatch.setattr(relocate, "wait_running", wait_running)
        monkeypatch.setattr(runtime_resume, "_address", address)

    def step(self, *what):
        self.reach(what[1])
        if self.cut_at is not None and len(self.steps) == self.cut_at:
            self.cut_at = None
            raise Cut
        self.steps.append(what)

    def reach(self, host):
        if host in self.away:
            raise ConnectionError("no answer")

    def side(self, host):
        return SimpleNamespace(runner=SimpleNamespace(host=host)), {}

    async def policy(self, w, runner, names, value):
        self.step("policy", runner.host, value)
        (self.always.add if value == "always" else self.always.discard)(runner.host)

    async def guests(self, op, params):
        self.step(op, "server", params.get("purge"))
        if op == "unmake" and self.shared:
            return {"shared": self.shared}
        if op == "unmake":
            self.running.discard("linux:vm")
            self.always.discard("linux:vm")
            if params["purge"]:
                self.made.discard("linux:vm")

    async def write(self, command):
        self.step("write", "server", command["op"], command["kind"])
        self.store.apply(command)

    async def _put(self, w):
        data = w.model_dump(mode="json")
        await self.write({"op": "put", "kind": "workload", "id": w.id, "data": data})


def change(monkeypatch, *, running, ran=False, back=False, current=None, **kw):
    """A change from Podman to a VM (`back`: from the VM to Podman), cut off."""
    _log, store, _ops = setup(monkeypatch)
    old = store.get("workload", "notes") | {"runtime": "", "host_id": "linux:a"}
    vm = old | {"runtime": VM, "host_id": "linux:vm", "guest": {"host": "linux:vm"}}
    before, after = (vm, old) if back else (old, vm)
    found = mark(ran=ran, back=back, before=before, after=after, **kw)
    store.put(comeback.RUNTIME, "notes", found.model_dump(mode="json"))
    store.put("workload", "notes", before | (current or {"state": "moving"}))
    return store, World(store, monkeypatch, running=running), found


async def test_nothing_of_the_new_place_ran_so_it_goes_with_the_half_copy(monkeypatch):
    store, world, found = change(monkeypatch, running=set())
    await runtime_resume.settle(world, found)
    assert world.running == {"linux:a"} and "linux:vm" not in world.made
    doc = store.get("workload", "notes")
    assert doc["state"] == "running" and "old place again" in doc["message"]
    assert store.get(relocate.KIND, "notes") is None


async def test_a_new_copy_that_ran_is_stopped_first_and_keeps_its_data(monkeypatch):
    store, world, found = change(monkeypatch, running={"linux:vm"}, ran=True)
    await runtime_resume.settle(world, found)
    assert world.running == {"linux:a"} and world.always == {"linux:a"}
    assert "linux:vm" in world.made and ("unmake", "server", True) not in world.steps
    assert world.steps.index(("stop", "linux:vm")) < world.steps.index(("start", "linux:a"))
    record = store.get(relocate.KIND, "notes")
    assert record["state"] == "left" and record["to_host"] == "linux:vm"
    assert "kept there" in store.get("workload", "notes")["message"]


async def test_nothing_starts_while_the_new_copy_cannot_be_shown_to_be_stopped(monkeypatch):
    _store, world, found = change(monkeypatch, running={"linux:vm"}, ran=True)
    world.away = {"linux:vm"}
    with pytest.raises(runtime_resume.StillRuns):
        await runtime_resume.settle(world, found)
    assert ("start", "linux:a") not in world.steps
    # A person's click may switch the machine off.
    await runtime_resume.go_back(world, found, force=True)
    assert ("unmake", "server", False) in world.steps and world.running == {"linux:a"}


async def test_a_machine_shown_to_be_off_is_not_asked_before_going_back(monkeypatch):
    _store, world, found = change(monkeypatch, running=set(), ran=True, ran_min=30)
    found = found.model_copy(update={"off": True})
    assert comeback.decide(found, {"runtime": "", "state": "moving"}) == comeback.Action.RUNTIME
    world.away = {"linux:vm"}
    await runtime_resume.settle(world, found)
    assert world.running == {"linux:a"} and ("stop", "linux:vm") not in world.steps


@pytest.mark.parametrize("goes", [True, False], ids=["it goes", "it cannot be removed"])
async def test_a_machine_without_data_does_not_keep_the_name_taken(monkeypatch, goes):
    store, world, found = change(monkeypatch, running={"linux:vm"}, ran=True)
    bare = {**found.after, "services": [{**s, "volumes": []} for s in found.after["services"]]}
    found = found.model_copy(update={"after": {**bare, "guest": {"host": "linux:vm"}}})
    world.shared = [] if goes else ["other"]
    if not goes:

        async def refuse(ops, after):
            raise RuntimeError("no")

        monkeypatch.setattr(runtime_resume, "_remove_new", refuse)
        world.shared = []
    await runtime_resume.settle(world, found)
    assert world.running == {"linux:a"}
    if goes:
        assert "linux:vm" not in world.made and store.get(relocate.KIND, "notes") is None
    else:
        assert store.get(relocate.KIND, "notes")["state"] == "left"
        assert "Clean up" in store.get("workload", "notes")["message"]


async def test_keeping_a_machine_the_leader_does_not_reach_says_what_to_do(monkeypatch):
    _store, world, found = change(monkeypatch, running=set(), ran=True, ran_min=11)
    found = found.model_copy(update={"after": {**found.after, "guest": {"host": "linux:vm"}}})
    world.away = {"linux:vm"}
    with pytest.raises(RuntimeError, match="when another node leads"):
        await runtime_resume.finish(world, found, force=True)
    assert world.running == set()


async def test_a_switched_change_without_its_record_gets_one(monkeypatch):
    current = {"runtime": VM, "host_id": "linux:vm", "state": "running"}
    store, world, found = change(monkeypatch, running={"linux:vm"}, ran=True, current=current)
    found = found.model_copy(update={"hold_days": 7})
    await runtime_resume.settle(world, found)
    record = store.get(relocate.KIND, "notes")
    assert record["state"] == "held" and record["from_host"] == "linux:a"
    assert [x[0] for x in world.steps] == ["write"]  # only the record: nothing is touched


async def test_a_cut_off_way_back_stays_in_the_new_place(monkeypatch):
    store, world, found = change(monkeypatch, running={"linux:a"}, back=True)
    await runtime_resume.settle(world, found)
    assert world.running == {"linux:vm"}
    assert "stays in its new place" in store.get("workload", "notes")["message"]


@pytest.mark.parametrize("case", ["not ran", "ran", "back", "keep"])
async def test_cut_off_again_after_any_step_it_ends_the_same(monkeypatch, case):
    running = {"not ran": set(), "ran": {"linux:vm"}, "back": {"linux:a"}, "keep": {"linux:vm"}}
    ends = {"not ran": "linux:a", "ran": "linux:a", "back": "linux:vm", "keep": "linux:vm"}

    async def act(world, found):
        if case == "keep":
            await runtime_resume.finish(world, found, force=True)
        else:
            await runtime_resume.settle(world, found)

    for at in range(20):
        store, world, found = change(
            monkeypatch, running=running[case], ran=case in ("ran", "keep"), back=case == "back"
        )
        world.cut_at = at
        try:
            await act(world, found)
        except Cut:
            # The next leader reads the mark and the application as they are now.
            assert comeback.decide(found, store.get("workload", "notes")) != comeback.Action.DROP
            await act(world, found)
        assert world.running == {ends[case]}, (at, world.steps)


async def test_where_nothing_is_done_by_itself_a_person_chooses_between_two(monkeypatch):
    store, _world, found = change(monkeypatch, running={"linux:vm"}, ran=True, ran_min=30)
    asking = found.model_copy(update={"asks": True}).model_dump(mode="json")
    store.put(comeback.RUNTIME, "notes", asking)
    registry = ActionRegistry()
    rt = SimpleNamespace(store=store)
    registry.register(runtime_resume.Resume(rt))
    engine = Engine(store, AuditLog(), registry)
    reconciler = Reconciler(Governor(Policy()), engine)
    offers = runtime_resume.wanted(rt)
    await reconciler.act(system_services.propose(offers), busy=(), gone={}, known={"notes"})
    jobs = [j for j in engine.list() if j.target == "workload/notes"]
    assert sorted(j.steps[0].params["keep"] for j in jobs) == ["new", "old"]
    for job in jobs:
        assert job.state == JobState.AWAITING_APPROVAL, job.reason
        with pytest.raises(NeedsAPerson):
            await engine.approve(job.id, "an-ai")


@pytest.mark.parametrize("keep", ["old", "new"])
async def test_the_click_settles_it_and_lifts_the_hold(monkeypatch, keep):
    store, world, _found = change(monkeypatch, running={"linux:vm"}, ran=True, ran_min=30)

    async def quiet(_mark):
        return True

    world._quiet = quiet
    rt = SimpleNamespace(store=store, write=world.write)
    rt.backend = SimpleNamespace(backup_ops=lambda: world)
    job = runtime_resume.Resume(rt)
    assert comeback.held(store, "notes")
    params = {"workload": "notes", "keep": keep}
    with pytest.raises(JobError):
        await job.run(params, None)  # not by a person
    await job.run(params | {PERSON: True}, None)
    assert world.running == {"linux:a" if keep == "old" else "linux:vm"}
    assert not comeback.held(store, "notes")
    assert await job.verify(params, None, {})


async def test_a_mark_of_an_earlier_version_keeps_what_was_made(monkeypatch):
    store, world, found = change(monkeypatch, running={"linux:vm"}, since=False)
    await runtime_resume.go_back(world, found, force=True)
    assert world.running == {"linux:a"} and "linux:vm" in world.made
    assert store.get(relocate.KIND, "notes")["state"] == "left"


def test_a_restart_beside_a_cut_off_move_is_said_to_need_a_look(monkeypatch):
    _log, store, _ops = setup(monkeypatch)
    said = actions._beside_a_cut_off_move(store, {"workload": "notes", "action": "restart"}, "X")
    assert said == "X"
    store.put(comeback.KIND, "notes", {"other": "linux:b"})
    said = actions._beside_a_cut_off_move(store, {"workload": "notes", "action": "restart"}, "X")
    assert "nothing of the application runs on" in said


@pytest.mark.parametrize("keep", ["old", "new"])
async def test_a_click_cut_off_after_any_step_can_be_approved_again(monkeypatch, keep):
    cuts = set()
    for at in range(30):
        store, world, _found = change(monkeypatch, running={"linux:vm"}, ran=True, ran_min=30)

        async def quiet(_mark):
            return True

        world._quiet = quiet
        rt = SimpleNamespace(store=store, write=world.write)
        rt.backend = SimpleNamespace(backup_ops=lambda world=world: world)
        job = runtime_resume.Resume(rt)
        params = {"workload": "notes", "keep": keep, PERSON: True}
        world.cut_at = at
        try:
            await job.run(params, None)
        except Cut:
            cuts.add(world.steps[-1][:1] if world.steps else ())
            assert comeback.held(store, "notes")
            await job.run(params, None)
        assert world.running == {"linux:a" if keep == "old" else "linux:vm"}, (at, world.steps)
        assert not comeback.held(store, "notes")
    assert ("write",) in cuts  # also between the last note and lifting the hold


async def test_a_half_copy_is_never_kept(monkeypatch):
    store, world, found = change(monkeypatch, running=set())
    asking = found.model_copy(update={"asks": True}).model_dump(mode="json")
    store.put(comeback.RUNTIME, "notes", asking)
    rt = SimpleNamespace(store=store, write=world.write)
    assert [o["steps"][0].params["keep"] for o in runtime_resume.wanted(rt)] == ["old"]
    job = runtime_resume.Resume(rt)
    params = {"workload": "notes", "keep": "new", PERSON: True}
    with pytest.raises(JobError):
        await job.preview(params, None)
    with pytest.raises(JobError):
        await job.run(params, None)
    assert not world.steps


async def test_a_cut_off_way_back_offers_what_it_does(monkeypatch):
    store, world, found = change(monkeypatch, running={"linux:a"}, back=True)
    asking = found.model_copy(update={"asks": True}).model_dump(mode="json")
    store.put(comeback.RUNTIME, "notes", asking)
    [offer] = runtime_resume.wanted(SimpleNamespace(store=store, write=world.write))
    assert offer["steps"][0].params["keep"] == "new" and "new place" in offer["title"]


@pytest.mark.parametrize("why", ["left running", "shared machine"])
async def test_the_old_one_waits_while_the_new_place_is_not_seen_gone(monkeypatch, why):
    _store, world, found = change(monkeypatch, running=set())
    if why == "shared machine":
        world.shared = ["other"]
    else:
        found = found.model_copy(update={"after": found.after | {"guest": None, "runtime": ""}})
        found = found.model_copy(update={"after": found.after | {"runtime": "proxmox-lxc"}})
        world.stuck = {"linux:vm"}
    with pytest.raises(runtime_resume.StillRuns):
        await runtime_resume.settle(world, found)
    assert not [x for x in world.steps if x[:1] == ("start",)]


def test_the_offer_reads_in_the_language_of_who_looks(monkeypatch):
    store, world, found = change(monkeypatch, running=set(), since=False)
    asking = found.model_copy(update={"asks": True}).model_dump(mode="json")
    store.put(comeback.RUNTIME, "notes", asking)
    [offer] = runtime_resume.wanted(SimpleNamespace(store=store, write=world.write))
    said = i18n.render(offer["reason"].meta(), "de")
    assert "Laufzeit wurde abgebrochen" in said and "cut off" not in said


def test_the_offer_stays_good_while_the_application_says_new_things(monkeypatch):
    store, _world, _found = change(monkeypatch, running=set(), since=False)
    job = runtime_resume.Resume(SimpleNamespace(store=store))
    params = {"workload": "notes", "keep": "old"}
    before = job.fingerprint(params, store)
    for message in ("healthy", "healthy", "a status"):  # written round after round
        store.put("workload", "notes", store.get("workload", "notes") | {"message": message})
        store.put(comeback.RUNTIME, "notes", store.get(comeback.RUNTIME, "notes"))
        assert job.fingerprint(params, store) == before
    store.put("workload", "notes", store.get("workload", "notes") | {"host_id": "linux:c"})
    assert job.fingerprint(params, store) != before


@pytest.mark.parametrize("made", [False, True])
def test_only_a_new_place_that_exists_is_said_to_keep_data(monkeypatch, made):
    store, _world, found = change(monkeypatch, running=set(), since=False)
    after = found.after if made else found.after | {"guest": None}
    asking = found.model_copy(update={"asks": True, "after": after}).model_dump(mode="json")
    store.put(comeback.RUNTIME, "notes", asking)
    [offer] = runtime_resume.wanted(SimpleNamespace(store=store))
    assert ("kept in the new place" in offer["reason"]) == made
    assert ("half made" in offer["reason"]) != made


async def test_cleaning_up_says_that_what_is_only_there_is_lost(monkeypatch):
    store, world, found = change(monkeypatch, running={"linux:vm"}, ran=True)
    await runtime_resume.settle(world, found)
    doc = store.get("workload", "notes")
    assert doc["services"][0]["volumes"]
    job = relocate_job.Clean(SimpleNamespace(store=store))
    said = await job.preview({"workload": "notes"}, None)
    assert "cannot be brought back" in said
