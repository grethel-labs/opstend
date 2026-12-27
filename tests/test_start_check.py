"""An update that is due but has not started is held against the rules in force when it
starts (#965)."""

import asyncio

import pytest

from opstend.cluster.consensus import Role
from opstend.config import Config
from opstend.core.jobs import FunctionAction, Job, JobState, Step
from opstend.core.policy import Autonomy, Category, Policy
from opstend.runtime import Runtime
from opstend.updates import host_mode
from opstend.workloads import reviews
from opstend.workloads.models import UpdatePolicy, Workload, WorkloadState
from opstend.workloads.reviews import store as review_store


class Fleet:
    """A runtime whose jobs only note that they ran; one may hold the lane."""

    def __init__(self, monkeypatch):
        self.rt = Runtime(Config(), demo=True, demo_delay=0.0)
        self.rt.raft.role = Role.LEADER
        self.gate, self.ran = asyncio.Event(), []

        async def put(command):
            self.rt.store.apply(command)

        self.rt.engine._writer = put
        monkeypatch.setattr(self.rt, "write", put)

        async def run(params, ctx):
            if params.get("hold"):
                await self.gate.wait()
            self.ran.append(ctx.job.id)
            return {}

        # The real names, so that the job reads as the one it stands for.
        for action in ("host.patch", "workload.update", "test.hold"):
            self.rt.registry._actions.pop(action, None)
            self.rt.registry.register(
                FunctionAction(action, action, describe=lambda p: "x", execute=run)
            )

    async def start(self):
        for job in self.rt.engine.list(open_only=True):
            await self.rt.engine.withdraw(job.id, "not part of this test")
        auto = {Category.PATCH: Autonomy.AUTO, Category.UPGRADE: Autonomy.AUTO}
        await self.rt.save_policy(Policy(autonomy={**Policy().autonomy, **auto}))
        await self.add("host/busy", "other", "test.hold", hold=True)
        await asyncio.sleep(0.01)

    async def add(self, target, key, action, *, approve=True, by="system", **params):
        job = Job(title="t", category="patch", target=target, idempotency_key=key,
                  requested_by=by, urgent=True,
                  steps=[Step(action=action, params=params)])  # fmt: skip
        return await self.rt.engine.preview(job, auto_approve=approve)

    async def lane_frees(self):
        await self.rt.dispatch()
        self.gate.set()
        for _ in range(3):
            for _, _, task in list(self.rt._active.values()):
                await task
            await asyncio.sleep(0)
            await self.rt.dispatch()

    @property
    def host(self):
        return next(h for h in self.rt.fleet().hosts() if h.platform == "linux")

    def host_rule(self, mode):
        self.rt.store.put(host_mode.KIND, self.host.id, {"id": self.host.id, "updates": mode})

    @property
    def app(self):
        return Workload.model_validate(self.rt.store.list("workload")[0])

    def app_rule(self, rule):
        doc = self.app.model_copy(update={"updates": rule, "state": WorkloadState.RUNNING})
        self.rt.store.put("workload", doc.id, doc.model_dump(mode="json"))

    async def patch(self, *, security_only=False, **how):
        return await self.add(self.host.id, f"patch:{self.host.id}", "host.patch",
                              host=self.host.id, security_only=security_only, **how)  # fmt: skip

    async def update(self, key="app-update"):
        return await self.add(f"workload/{self.app.id}", f"{key}:{self.app.id}:1",
                              "workload.update", workload=self.app.id)  # fmt: skip

    def now(self, job):
        return self.rt.engine.get(job.id)


@pytest.fixture
async def fleet(monkeypatch):
    made = Fleet(monkeypatch)
    await made.start()
    yield made
    made.gate.set()


@pytest.mark.parametrize(
    ("before", "after", "security_only", "said"),
    [
        ("all", "manual", False, "no longer installs updates"),
        ("security", "manual", True, "no longer installs updates"),
        ("all", "security", False, "only security updates"),
    ],
)
async def test_an_update_of_a_computer_its_rule_no_longer_wants(
    fleet, before, after, security_only, said
):
    fleet.host_rule(before)
    job = await fleet.patch(security_only=security_only)
    await fleet.rt.dispatch()
    assert fleet.now(job).state == JobState.SCHEDULED, "it waits for its turn"
    fleet.host_rule(after)
    await fleet.lane_frees()
    assert fleet.now(job).state == JobState.CANCELLED and job.id not in fleet.ran
    assert said in fleet.now(job).message


@pytest.mark.parametrize(
    ("rule", "security_only"), [("security", True), ("all", True), ("all", False)]
)
async def test_an_update_the_rule_still_wants_runs(fleet, rule, security_only):
    fleet.host_rule(rule)
    job = await fleet.patch(security_only=security_only)
    await fleet.lane_frees()
    assert fleet.now(job).state == JobState.SUCCEEDED


@pytest.mark.parametrize("who", ["prepared", "approved", "moved", "begun", "rollout", "follow-up"])
async def test_what_the_rules_do_not_own_stays(fleet, who):
    fleet.host_rule("all")
    if who == "prepared":
        job = await fleet.patch(by="alice")
    elif who == "approved":
        job = await fleet.patch(approve=False)
        job = await fleet.rt.engine.approve(job.id, "alice", job.fingerprint)
    elif who in ("rollout", "follow-up"):
        key = "opstend-update:9" if who == "rollout" else "subscription:kuma"
        job = await fleet.add(fleet.host.id, key, "host.patch", security_only=False)
    else:
        job = await fleet.patch()
        change = {"moved_by": "alice"} if who == "moved" else {"term": 1}
        fleet.rt.store.put("job", job.id, job.model_copy(update=change).model_dump(mode="json"))
    fleet.host_rule("manual")
    await fleet.lane_frees()
    assert fleet.now(job).state == JobState.SUCCEEDED


@pytest.mark.parametrize(
    ("rule", "key", "state", "said"),
    [
        (UpdatePolicy.OFF, "app-update", JobState.CANCELLED, "switched off"),
        (UpdatePolicy.OFF, "adapter-update", JobState.CANCELLED, "switched off"),
        (UpdatePolicy.ASK, "app-update", JobState.AWAITING_APPROVAL, "your approval"),
        (UpdatePolicy.AUTONOMOUS, "app-update", JobState.CANCELLED, "on a copy first"),
        (UpdatePolicy.AUTOMATIC, "app-update-review", JobState.AWAITING_APPROVAL, "approval"),
        (UpdatePolicy.AUTOMATIC, "app-update", JobState.SUCCEEDED, ""),
        (UpdatePolicy.AUTOMATIC, "adapter-update", JobState.SUCCEEDED, ""),
    ],
)
async def test_an_update_of_an_application_is_held_against_its_rule(fleet, rule, key, state, said):
    fleet.app_rule(UpdatePolicy.AUTOMATIC)
    if key == review_store.TAKEOVER.rstrip(":"):
        fleet.app_rule(UpdatePolicy.AUTONOMOUS)
    job = await fleet.update(key)
    fleet.app_rule(rule)
    await fleet.lane_frees()
    assert fleet.now(job).state == state
    assert said in fleet.now(job).message


async def test_a_rule_that_cannot_be_read_holds_the_job_back(fleet, caplog):
    fleet.app_rule(UpdatePolicy.AUTOMATIC)
    job = await fleet.update()
    fine = fleet.rt.store.get("workload", fleet.app.id)
    fleet.rt.store.put("workload", fine["id"], {**fine, "updates": "something new"})
    await fleet.lane_frees()
    assert fleet.now(job).state == JobState.SCHEDULED and job.id not in fleet.ran
    assert "cannot be read" in fleet.now(job).message
    logged = [r for r in caplog.records if "update rule of job" in r.getMessage()]
    assert len(logged) == 1, "once, not in every round"
    fleet.rt.store.put("workload", fine["id"], fine)
    await fleet.lane_frees()
    assert fleet.now(job).state == JobState.SUCCEEDED
    assert "cannot be read" not in fleet.now(job).message


async def test_what_a_person_approved_starts_when_no_rule_can_be_read(fleet, monkeypatch):
    def broken(*_):
        raise ValueError("unreadable")

    monkeypatch.setattr(reviews, "old_nodes", broken)
    monkeypatch.setattr(host_mode, "effective", broken)
    fleet.app_rule(UpdatePolicy.AUTOMATIC)
    patch = await fleet.patch(approve=False)
    patch = await fleet.rt.engine.approve(patch.id, "alice", patch.fingerprint)
    update = await fleet.add(f"workload/{fleet.app.id}", f"app-update:{fleet.app.id}:2",
                             "workload.update", approve=False, workload=fleet.app.id)  # fmt: skip
    update = await fleet.rt.engine.approve(update.id, "alice", update.fingerprint)
    await fleet.lane_frees()
    for job in (patch, update):
        assert fleet.now(job).state == JobState.SUCCEEDED, fleet.now(job).message
        assert "cannot be read" not in fleet.now(job).message
