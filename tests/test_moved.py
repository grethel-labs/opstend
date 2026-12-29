"""An ordinary node that got another address says so itself, and is followed only where it
proves it is there (#977)."""

import asyncio
import ipaddress
import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from opstend.cluster import addresses, follow, moved
from opstend.core.jobs import PERSON, JobError, JobState
from opstend.core.policy import Autonomy, Category, Governor, Policy

A, B, C = "10.1.0.11", "10.1.0.12", "10.1.0.13"
B2, C2 = "10.1.0.22", "10.1.0.23"


def url(address):
    return f"https://{address}:47471"


class Fleet:
    """Three nodes as node-a sees them; `at` says which node answers where now."""

    def __init__(self, monkeypatch, tmp_path, *, leader="node-a", level=None):
        self.docs = {
            "node": [
                {"id": f"node-{n}", "name": n, "address": a, "features": [follow.FEATURE]}
                for n, a in zip("abc", (A, B, C), strict=True)
            ],
            "user": [{"id": "admin", "role": "admin"}],
        }
        self.metas = {"peers": json.dumps({"node-a": url(A), "node-b": url(B), "node-c": url(C)})}
        self.at = {A: "node-a", B: "node-b", C: "node-c"}
        self.jobs, self.recorded, self.told, self.approved = [], [], [], []
        self.details = []
        policy = Policy()
        if level:
            policy.autonomy[Category.ADDRESS] = level
        store = SimpleNamespace(
            list=lambda k: list(self.docs.get(k, [])),
            get=lambda k, i: next((d for d in self.docs.get(k, []) if d["id"] == i), None),
            meta=self.metas.get,
        )
        self.rt = SimpleNamespace(
            store=store,
            write=self.write,
            governor=Governor(policy),
            engine=SimpleNamespace(preview=self.preview, list=self.listed, approve=self.approve),
            audit=SimpleNamespace(record=lambda *a, **k: self.recorded.append((a, k))),
            identity=object(),
            config=SimpleNamespace(
                node=SimpleNamespace(id="node-a"),
                data_dir=str(tmp_path),
                cluster=SimpleNamespace(peers={}, search_moved_nodes=True),
            ),
            raft=SimpleNamespace(
                has_quorum=leader == "node-a",
                leader_id=leader,
                voters=["node-a", "node-b", "node-c"],
                transport=SimpleNamespace(peers={}),
                clock=time.monotonic,
                leader_heard_at=time.monotonic,
            ),
            my_address=lambda: addresses.of(store, "node-a", A),
            moved_note={},
            moved_reports={},
            moved_why={},
            moved_deciding=asyncio.Lock(),
            rebinding=asyncio.Lock(),
            moved_lost=0.0,
            moved_searched=float("-inf"),
        )

        async def proven(rt, node_id, address):
            return self.at.get(address) == node_id

        async def interfaces(rt):
            return [(a, 24, "eth0") for a, n in self.at.items() if n == "node-a"]

        async def ip(rt, *args):
            return [{"dev": "eth0", "gateway": "10.1.0.1"}]

        async def dns():
            return ["10.1.0.2"]

        monkeypatch.setattr(moved, "_proven", proven)
        monkeypatch.setattr(moved, "_dns", dns)
        monkeypatch.setattr(follow, "_interfaces", interfaces)
        monkeypatch.setattr(follow, "_ip", ip)

    async def write(self, op):
        if op["op"] == "meta":
            self.metas[op["key"]] = op["value"]
        else:
            rows = self.docs[op["kind"]]
            rows[:] = [op["data"] if d["id"] == op["id"] else d for d in rows]

    async def approve(self, job_id, actor, detail=None):
        self.approved.append((job_id, actor))
        self.details.append(detail)

    async def preview(self, job, auto_approve=False):
        self.jobs.append((job, auto_approve))
        return job

    def listed(self, open_only=False, target=None, key=None):
        over = (JobState.SUCCEEDED, JobState.FAILED, JobState.REJECTED)
        return [
            j
            for j, _ in self.jobs
            if not (open_only and j.state in over)
            and target in (None, j.target)
            and key in (None, j.idempotency_key)
        ]

    def move(self, node, address):
        self.at = {a: n for a, n in self.at.items() if n != node} | {address: node}

    async def report(self, node, address):
        body = {"node": node, "addresses": [address]}
        return (await moved.receive(self.rt, node, address, body))["state"]

    def age(self, by=follow.SETTLED + 1):
        found = self.rt.moved_reports
        for node, (address, since, _) in list(found.items()):
            found[node] = (address, since - by, time.monotonic())


@pytest.fixture
def fleet(monkeypatch, tmp_path):
    return lambda **kw: Fleet(monkeypatch, tmp_path, **kw)


async def test_a_moved_node_is_followed_after_it_stayed_there(fleet):
    f = fleet()
    f.move("node-b", B2)
    assert await f.report("node-b", B2) == "settling"
    assert f.jobs == []
    assert f.rt.raft.transport.peers["node-b"] == url(B2)  # dialled there meanwhile
    assert json.loads(f.metas["peers"])["node-b"] == url(B)  # nothing recorded yet
    f.age()
    assert await f.report("node-b", B2) == "proposed"
    ((job, auto),) = f.jobs
    assert auto and job.title == "Follow the new address of b"
    assert job.steps[0].params == {
        "node": "node-b",
        "old": B,
        "new": B2,
        "moves": {"node-b": [B, B2]},
    }
    assert await f.report("node-b", B2) == "open"
    assert len(f.jobs) == 1

    await follow.apply(f.rt, job.steps[0].params, "policy")
    assert json.loads(f.metas["peers"])["node-b"] == url(B2)
    assert json.loads(f.metas[addresses.META]) == {"node-b": B2}
    assert f.rt.store.get("node", "node-b")["address"] == B2
    await follow.apply(f.rt, job.steps[0].params, "policy")  # the next leader runs it again


def _apps(f, host="linux:b"):
    ports = [{"ports": [{"container": 80}]}]
    node = f.docs["node"][-1 if len(f.docs["node"]) == 1 else 1]
    node["host_id"] = host
    f.docs["host"] = [{"id": host, "address": node["address"]}]
    running = {"host_id": host, "state": "running", "services": ports}
    f.docs["workload"] = [
        {"id": "one", "name": "one", **running},
        {"id": "two", "name": "two", **running},
        {"id": "three", "name": "three", **running},
        {"id": "stopped", **running, "state": "stopped"},
        {"id": "everywhere", **running, "listen_all": True},
        {"id": "own", **running, "address": "10.1.0.90"},
        {"id": "quiet", **running, "services": [{"ports": []}]},
        {"id": "other", **running, "host_id": "linux:c"},
    ]


def _again(f):
    return [j for j, _ in f.jobs if j.steps[0].action == "workload.deploy"]


async def test_each_application_on_the_old_address_is_set_up_by_a_job_of_its_own(fleet):
    f = fleet()
    _apps(f)
    f.move("node-b", B2)
    await f.report("node-b", B2)
    f.age()
    await f.report("node-b", B2)
    job = f.jobs[0][0]
    assert [s.action for s in job.steps] == ["cluster.follow_address"]
    await follow.apply(f.rt, job.steps[0].params, "policy")
    assert f.rt.store.get("host", "linux:b")["address"] == B2  # before it reports itself
    job.state = JobState.SUCCEEDED

    await follow.rebind(f.rt)
    first = _again(f)
    assert [j.target for j in first] == ["workload/one", "workload/two", "workload/three"]
    assert first[0].title == "Set up one again at its machine's new address"
    assert first[0].steps[0].params == {"workload": "one", "host": "linux:b"}
    await follow.rebind(f.rt)
    assert len(_again(f)) == 3  # their jobs are open

    first[0].state = first[2].state = JobState.SUCCEEDED
    first[1].state = JobState.FAILED
    for _ in range(3):
        await follow.rebind(f.rt)
    assert len(_again(f)) == 3  # not at once
    for attempt in (2, 3):
        pending = json.loads(f.metas[follow.REBINDS])
        assert list(pending) == ["two"]
        pending["two"]["after"] = 0
        f.metas[follow.REBINDS] = json.dumps(pending)
        await follow.rebind(f.rt)
        assert len(_again(f)) == 2 + attempt
        _again(f)[-1].state = JobState.FAILED
        await follow.rebind(f.rt)
    assert json.loads(f.metas[follow.REBINDS]) == {}  # left to a person on its page


async def _followed(f, approved_by):
    f.move("node-b", B2)
    await f.report("node-b", B2)
    f.age()
    await f.report("node-b", B2)
    job = f.jobs[0][0]
    params = {**job.steps[0].params, "job": job.id}
    await follow.apply(f.rt, params, approved_by)
    job.state = JobState.SUCCEEDED
    return job


async def test_only_what_the_approved_job_named_runs_with_its_approval(fleet):
    f = fleet(level=Autonomy.PROPOSE)
    _apps(f)
    f.move("node-b", B2)
    await f.report("node-b", B2)
    f.age()
    await f.report("node-b", B2)
    job = f.jobs[0][0]
    assert job.steps[0].params["apps"] == ["one", "three", "two"]
    later = {**f.docs["workload"][0], "id": "later", "name": "later"}
    f.docs["workload"].append(later)  # installed after the approval
    await follow.apply(f.rt, {**job.steps[0].params, "job": job.id}, "admin")
    await follow.rebind(f.rt)
    jobs = {j.target.split("/")[1]: (j, auto) for j, auto in f.jobs[1:]}
    assert not any(auto for _, auto in jobs.values())  # never as if a rule had approved
    assert {actor for _, actor in f.approved} == {"admin"}
    assert {i for i, _ in f.approved} == {jobs[n][0].id for n in ("one", "two", "three")}
    assert jobs["one"][0].reason == f"Approved with job {job.id} by admin."
    assert f.details == [{"follow": job.id}] * 3  # the entry says where it came from
    assert "did not name it" in jobs["later"][0].reason
    audited = [a for a, _ in f.recorded if a[1] == "cluster.set_up_again"]
    assert [a[0] for a in audited] == ["admin"] * 3


@pytest.mark.parametrize("now", [[], [{"id": "admin", "role": "viewer"}]], ids=["gone", "viewer"])
async def test_an_approval_ends_with_the_right_to_give_it(fleet, now):
    f = fleet()
    _apps(f)
    await _followed(f, "admin")
    f.docs["user"] = now
    await follow.rebind(f.rt)
    assert len(_again(f)) == 3 and f.approved == []
    assert not any(auto for _, auto in f.jobs[1:])
    assert all("may no longer approve" in j.reason for j, _ in f.jobs[1:])
    assert not [a for a, _ in f.recorded if a[1] == "cluster.set_up_again"]


async def test_one_that_had_failed_by_itself_stays_a_persons(fleet):
    f = fleet()
    _apps(f)
    f.docs["workload"][0]["state"] = "failed"
    await _followed(f, "policy")
    preview, refused = f.rt.engine.preview, []

    async def busy(job, auto_approve=False):
        if job.target == "workload/one" and not refused:
            refused.append(job)
            raise JobError("another job works on it")
        return await preview(job, auto_approve)

    f.rt.engine.preview = busy
    await follow.rebind(f.rt)
    pending = json.loads(f.metas[follow.REBINDS])
    pending["one"]["after"] = 0
    f.metas[follow.REBINDS] = json.dumps(pending)
    await follow.rebind(f.rt)
    one = [(j, auto) for j, auto in f.jobs if j.target == "workload/one"]
    assert [auto for _, auto in one] == [False]
    one[0][0].state = JobState.FAILED  # the person's attempt
    await follow.rebind(f.rt)
    pending = json.loads(f.metas[follow.REBINDS])
    pending["one"]["after"] = 0
    f.metas[follow.REBINDS] = json.dumps(pending)
    await follow.rebind(f.rt)
    assert [auto for j, auto in f.jobs if j.target == "workload/one"] == [False, False]


async def test_what_a_rule_approved_runs_by_that_rule_and_a_failed_one_waits(fleet):
    f = fleet()
    _apps(f)
    f.docs["workload"][1]["state"] = "failed"
    job = await _followed(f, "policy")
    await follow.rebind(f.rt)
    jobs = {j.target.split("/")[1]: (j, auto) for j, auto in f.jobs[1:]}
    assert jobs["one"][1] and not jobs["two"][1] and f.approved == []
    assert jobs["one"][0].reason == f"It belongs to job {job.id}, which ran by your rule."
    assert jobs["two"][0].reason == "It has failed, so it waits for you."


async def test_an_application_that_is_being_worked_on_is_waited_for(fleet):
    f = fleet()
    _apps(f)
    f.docs["workload"][0]["state"] = "backing-up"
    await _followed(f, "policy")
    await follow.rebind(f.rt)
    assert [j.target for j in _again(f)] == ["workload/two", "workload/three"]
    f.docs["workload"][0]["state"] = "running"
    await follow.rebind(f.rt)
    assert _again(f)[-1].target == "workload/one"


async def test_a_second_change_while_a_job_is_open_sets_up_once_more(fleet):
    f = fleet()
    _apps(f)
    await follow.moved_machines(f.rt, {"node-b": (B, B2)}, {"apps": ["one"]}, "policy")
    await follow.rebind(f.rt)
    first = _again(f)[0]
    await follow.moved_machines(f.rt, {"node-b": (B2, "10.1.0.33")}, {"apps": ["one"]}, "policy")
    await follow.rebind(f.rt)
    assert [j.target for j in _again(f)].count("workload/one") == 1  # one after the other
    first.state = JobState.SUCCEEDED
    await follow.rebind(f.rt)
    assert [j.target for j in _again(f)].count("workload/one") == 2


async def test_a_change_that_arrives_while_jobs_are_made_is_not_lost(fleet):
    f = fleet()
    _apps(f)
    await follow.moved_machines(f.rt, {"node-b": (B, B2)}, {}, "policy")
    f.docs["node"][2]["host_id"] = "linux:c"
    preview, meanwhile = f.rt.engine.preview, []

    async def slow(job, auto_approve=False):
        if not meanwhile:
            other = follow.moved_machines(f.rt, {"node-c": (C, C2)}, {}, "policy")
            meanwhile.append(asyncio.create_task(other))
            await asyncio.sleep(0)
        return await preview(job, auto_approve)

    f.rt.engine.preview = slow
    await follow.rebind(f.rt)
    await meanwhile[0]
    assert "other" in json.loads(f.metas[follow.REBINDS])


async def test_a_single_node_sets_its_applications_up_again(fleet):
    f = fleet()
    f.docs["node"] = f.docs["node"][:1]
    _apps(f, host="linux:a")
    f.move("node-a", "10.1.0.50")
    await follow.apply(f.rt, {"node": "node-a", "old": A, "new": "10.1.0.50"}, "policy")
    assert f.rt.store.get("host", "linux:a")["address"] == "10.1.0.50"
    await follow.rebind(f.rt)
    assert [j.target for j in _again(f)] == ["workload/one", "workload/two", "workload/three"]


async def test_an_application_stopped_meanwhile_is_left_alone(fleet):
    f = fleet()
    _apps(f)
    await follow.moved_machines(f.rt, {"node-b": (B, B2)}, {}, "policy")
    for doc in f.docs["workload"]:
        doc["state"] = "stopped"
    await follow.rebind(f.rt)
    assert _again(f) == [] and json.loads(f.metas[follow.REBINDS]) == {}


async def test_a_job_for_a_person_says_why(fleet):
    f = fleet()
    now = datetime.now(UTC).isoformat()
    f.metas[addresses.HISTORY] = json.dumps({"node-b": [[now, A, B]] * follow.FLAPS})
    f.move("node-b", "10.1.0.77")
    await f.report("node-b", "10.1.0.77")
    f.age()
    await f.report("node-b", "10.1.0.77")
    ((job, auto),) = f.jobs
    assert not auto
    assert job.reason == "The address changed several times within the last hour: b."


async def test_nodes_that_swapped_addresses_are_one_job(fleet):
    f = fleet()
    f.at = {A: "node-a", C: "node-b", B: "node-c"}
    assert await f.report("node-b", C) == "settling"
    assert await f.report("node-c", B) == "settling"
    f.age()
    assert await f.report("node-b", C) == "proposed"
    ((job, auto),) = f.jobs
    assert auto and job.steps[0].params["moves"] == {"node-b": [B, C], "node-c": [C, B]}
    assert job.title == "Follow the new addresses of b, c"
    assert await f.report("node-c", B) == "open"


async def test_one_that_just_arrived_is_waited_for_but_not_for_ever(fleet):
    f = fleet()
    f.move("node-b", B2)
    await f.report("node-b", B2)
    f.age()
    f.move("node-c", C2)
    await f.report("node-c", C2)
    assert await f.report("node-b", B2) == "settling"
    f.age()
    assert await f.report("node-b", B2) == "proposed"
    assert set(f.jobs[0][0].steps[0].params["moves"]) == {"node-b", "node-c"}


@pytest.mark.parametrize(
    "address", [C, "10.1.0.1", "10.1.0.2"], ids=["another node's", "gateway", "name server"]
)
async def test_an_address_that_is_something_else_is_not_taken_over(fleet, address):
    f = fleet()
    f.move("node-b", address)
    await f.report("node-b", address)
    f.age()
    assert await f.report("node-b", address) == "taken"
    assert f.jobs == [] and moved.said(f.rt, "node-b") == ("taken", address)
    why, new, at = f.rt.moved_why["node-b"]
    f.rt.moved_why["node-b"] = (why, new, at - moved.STALE)
    f.rt.moved_reports.clear()
    assert moved.said(f.rt, "node-b") is None  # it stopped saying it


async def test_another_network_waits_for_a_person(fleet):
    f = fleet(level=Autonomy.AUTO)
    f.move("node-b", "10.9.0.5")
    await f.report("node-b", "10.9.0.5")
    f.age()
    await f.report("node-b", "10.9.0.5")
    ((job, auto),) = f.jobs
    assert job.steps[0].params[PERSON] is True and not auto
    assert job.reason == "The new address is in another network than the old one: b."
    with pytest.raises(JobError, match="person has to approve"):
        await follow.apply(f.rt, job.steps[0].params, "policy")
    await follow.apply(f.rt, job.steps[0].params, "admin")
    assert f.rt.store.get("node", "node-b")["address"] == "10.9.0.5"


async def test_the_job_changes_nothing_once_the_node_is_back(fleet):
    f = fleet()
    f.move("node-b", B2)
    await f.report("node-b", B2)
    f.age()
    await f.report("node-b", B2)
    f.move("node-b", B)
    with pytest.raises(JobError, match="old address again"):
        await follow.apply(f.rt, f.jobs[0][0].steps[0].params, "admin")
    assert addresses.META not in f.metas


async def test_what_a_person_turned_down_is_not_proposed_again(fleet):
    f = fleet()
    f.move("node-b", B2)
    await f.report("node-b", B2)
    f.age()
    await f.report("node-b", B2)
    f.jobs[0][0].state = JobState.REJECTED
    f.age()
    await f.report("node-b", B2)
    assert len(f.jobs) == 1


async def test_a_report_counts_only_with_proof(fleet):
    f = fleet()
    body = {"node": "node-b", "addresses": [B2]}
    assert await moved.receive(f.rt, "node-b", "10.1.0.99", body) == {"state": "not-a-card"}
    assert await f.report("node-b", B2) == "unproven"  # nobody answers there
    assert await f.report("node-b", C) == "unproven"  # another node does
    f.at[B2] = "node-b"  # it answers at both
    assert await f.report("node-b", B2) == "old-answers"
    assert f.jobs == [] and f.rt.moved_reports == {}


async def test_only_a_voter_passes_on_what_another_node_said(fleet):
    f = fleet()
    f.rt.raft.voters = ["node-a"]
    with pytest.raises(PermissionError):
        await moved.receive(f.rt, "node-c", C, {"node": "node-b", "address": B2})


async def test_without_the_lead_a_node_takes_a_hint_and_passes_it_on(fleet, monkeypatch):
    f = fleet(leader="node-c")

    async def tell(rt, peer, to, body):
        f.told.append((peer, to, body))
        return {"state": "settling"}

    monkeypatch.setattr(moved, "_tell", tell)
    f.move("node-b", B2)
    assert await f.report("node-b", B2) == "settling"
    assert f.told == [("node-c", url(C), {"node": "node-b", "address": B2})]
    assert moved.peers(f.rt)["node-b"] == url(B2)
    assert json.loads(f.metas["peers"])["node-b"] == url(B)


def test_hints_end_and_a_followed_address_counts_before_the_file(fleet, tmp_path):
    f = fleet()
    f.rt.config.cluster.peers = {"node-b": url(B), "node-c": url(C)}
    f.metas["peers"] = json.dumps({"node-b": url(B2), "node-c": url(C2)})
    f.metas[addresses.META] = json.dumps({"node-b": B2})
    assert moved.peers(f.rt) == {"node-b": url(B2), "node-c": url(C)}
    moved.keep_hint(tmp_path, "node-c", C2)
    assert moved.peers(f.rt)["node-c"] == url(C2)
    moved.keep_hint(tmp_path, "node-c", C2, lasts=-1)
    assert moved.peers(f.rt)["node-c"] == url(C)


def test_a_link_planted_for_the_hints_is_not_written_through(tmp_path):
    other = tmp_path / "other"
    other.write_text("kept")
    (tmp_path / (moved.HINTS + ".part")).symlink_to(other)
    moved.keep_hint(tmp_path, "node-b", B2)
    assert other.read_text() == "kept"
    assert moved.hints(tmp_path)["node-b"]["address"] == B2


async def test_a_node_that_moved_tells_every_other_one(fleet, monkeypatch):
    f = fleet(leader=None)
    f.move("node-a", "10.1.0.50")
    f.rt.config.cluster.search_moved_nodes = False

    async def tell(rt, peer, to, body):
        f.told.append(peer)
        assert body == {"node": "node-a", "addresses": ["10.1.0.50"]}
        return None

    monkeypatch.setattr(moved, "_tell", tell)
    await moved.tick(f.rt)
    assert sorted(f.told) == ["node-b", "node-c"]
    assert f.rt.moved_note == {"new": "10.1.0.50", "why": "unreachable"}
    f.move("node-a", A)
    await moved.tick(f.rt)
    assert f.rt.moved_note == {}


async def test_a_leader_that_moved_tells_the_others_where_it_is(fleet, monkeypatch):
    f = fleet()
    f.move("node-a", "10.1.0.50")
    f.rt.config.cluster.search_moved_nodes = False

    async def tell(rt, peer, to, body):
        f.told.append(peer)
        return {"state": "no-leader"}

    monkeypatch.setattr(moved, "_tell", tell)
    await moved.tick(f.rt)
    assert sorted(f.told) == ["node-b", "node-c"]
    assert f.rt.moved_note == {"new": "10.1.0.50", "why": "settling"}  # its own word counts


async def test_a_node_that_got_another_nodes_address_still_reports(fleet, monkeypatch):
    f = fleet(leader=None)
    f.at = {B: "node-a", A: "node-b", C: "node-c"}  # swapped
    f.docs["workload"] = [{"id": "own", "address": "10.1.0.90"}]
    f.at["10.1.0.90"] = "node-a"  # an application's address on the same card
    f.rt.config.cluster.search_moved_nodes = False
    bodies = []

    async def tell(rt, peer, to, body):
        bodies.append(body)

    monkeypatch.setattr(moved, "_tell", tell)
    await moved.tick(f.rt)
    assert bodies and bodies[0] == {"node": "node-a", "addresses": [B]}


async def test_an_applications_address_is_refused_as_such(fleet):
    f = fleet()
    f.docs["workload"] = [{"id": "named", "address": "10.1.0.45/24"}]
    body = {"node": "node-b", "addresses": ["10.1.0.45"]}
    assert await moved.receive(f.rt, "node-b", "10.1.0.45", body) == {"state": "taken"}
    assert moved.said(f.rt, "node-b") == ("taken", "10.1.0.45")
    assert f.rt.raft.transport.peers == {}


async def test_a_node_with_only_an_applications_address_still_reports(fleet, monkeypatch):
    f = fleet(leader=None)
    f.at = {"10.1.0.45": "node-a"}
    f.docs["workload"] = [{"id": "named", "address": "10.1.0.45/24"}]
    f.rt.config.cluster.search_moved_nodes = False
    bodies = []

    async def tell(rt, peer, to, body):
        bodies.append(body)

    monkeypatch.setattr(moved, "_tell", tell)
    await moved.tick(f.rt)
    assert bodies[0]["addresses"] == ["10.1.0.45"]


def test_only_the_own_private_network_is_searched():
    shown = [("10.1.0.11", 16, "eth0"), ("192.0.2.7", 24, "eth0"), ("10.200.0.1", 24, "wg0")]
    assert moved._searched(shown, "eth0") == [ipaddress.IPv4Network("10.1.0.0/22")]


async def test_a_node_without_leader_and_peers_searches_after_a_while(fleet, monkeypatch):
    f = fleet(leader=None)
    f.at = {A: "node-a", "10.1.0.200": "node-b"}
    opened = []

    async def open_port(address, port, limit):
        opened.append(address)
        return address if address == "10.1.0.200" else ""

    async def gets_through(rt, node_id, to):
        return False

    monkeypatch.setattr(moved, "_open_port", open_port)
    monkeypatch.setattr(moved.guest_door, "_gets_through", gets_through)
    f.rt.raft.leader_heard_at = lambda: float("-inf")
    clock = SimpleNamespace(monotonic=lambda: moved.LOST + 80.0, time=time.time)  # less than PAUSE
    monkeypatch.setattr(moved, "time", clock)
    shown = [(A, 24, "eth0")]
    await moved._search_when_lost(f.rt, shown)
    assert opened == []  # not at once
    f.rt.moved_lost -= moved.LOST
    await moved._search_when_lost(f.rt, shown)
    assert len(opened) == 253 and A not in opened
    assert moved.peers(f.rt)["node-b"] == url("10.1.0.200")
    assert json.loads(f.metas["peers"])["node-b"] == url(B)
    opened.clear()
    await moved._search_when_lost(f.rt, shown)
    assert opened == []  # a pause between two searches


def test_the_command_is_for_root(capsys, monkeypatch):
    monkeypatch.setattr(moved.os, "geteuid", lambda: 1000)
    assert moved.command("/nowhere", "b", B2) == 1
    assert "root" in capsys.readouterr().err


async def test_the_entry_lets_the_hub_in_from_its_new_address(fleet):
    """The one source of an entry's rules that is a node's address: the VPN hub's."""
    from opstend.entry.service import _tunnel_sources

    f = fleet()
    f.docs["node"][1]["host_id"] = "linux:b"
    f.docs["vpn"] = [
        {
            "id": "site",
            "hub_node": "node-b",
            "peers": [{"node_id": "node-c", "address": "10.9.0.3"}],
        }
    ]
    f.docs["node"][2]["host_id"] = "linux:c"
    assert _tunnel_sources(f.rt.store, "linux:c", "linux:a")[1] == ["10.9.0.3", B]
    await follow._record(f.rt, "node-b", B2)
    assert _tunnel_sources(f.rt.store, "linux:c", "linux:a")[1] == ["10.9.0.3", B2]


@pytest.mark.parametrize("by", ["admin", "policy"])
async def test_what_changed_since_the_approval_does_not_run_with_it(fleet, by):
    f = fleet()
    _apps(f)
    job = await _followed(f, by)
    f.docs["workload"][0]["settings"] = {"token": "stored since, approved by nobody"}
    await follow.rebind(f.rt)
    jobs = {j.target.split("/")[1]: (j, auto) for j, auto in f.jobs[1:]}
    one, auto = jobs["one"]
    assert not auto and one.id not in {i for i, _ in f.approved}
    assert (
        one.reason == f"Its settings changed since job {job.id} was approved, so it waits for you."
    )
    if by == "admin":
        assert {i for i, _ in f.approved} == {jobs[n][0].id for n in ("two", "three")}
    else:
        assert jobs["two"][1] and jobs["three"][1]


async def test_a_later_try_does_not_take_a_change_made_in_between(fleet):
    f = fleet()
    _apps(f)
    await _followed(f, "admin")
    await follow.rebind(f.rt)
    _again(f)[0].state = JobState.FAILED
    await follow.rebind(f.rt)
    f.docs["workload"][0]["services"] = [{"ports": [{"container": 81}]}]
    pending = json.loads(f.metas[follow.REBINDS])
    pending["one"]["after"] = 0
    f.metas[follow.REBINDS] = json.dumps(pending)
    before = len(f.approved)
    await follow.rebind(f.rt)
    assert _again(f)[-1].target == "workload/one" and len(f.approved) == before


async def test_what_opstend_notes_on_its_own_is_no_change(fleet):
    f = fleet()
    _apps(f)
    await _followed(f, "admin")
    f.docs["workload"][0].update(message="failed once", tests=[{"ok": False}], state="testing")
    await follow.rebind(f.rt)
    assert len(f.approved) == 3


@pytest.mark.parametrize("state", [JobState.AWAITING_APPROVAL, JobState.SUCCEEDED])
async def test_the_next_leader_makes_no_second_job(fleet, state):
    f = fleet()
    _apps(f)
    await _followed(f, "policy")
    unsaved = f.metas[follow.REBINDS]
    await follow.rebind(f.rt)
    for job in _again(f):
        job.state = state
    f.metas[follow.REBINDS] = unsaved  # the leader went before it could note its jobs
    preview = f.rt.engine.preview

    async def once(job, auto_approve=False):
        for known in f.listed(open_only=True):  # what the engine does with the same key
            if job.idempotency_key and known.idempotency_key == job.idempotency_key:
                return known
        return await preview(job, auto_approve)

    f.rt.engine.preview = once
    await follow.rebind(f.rt)
    assert len(_again(f)) == 3
