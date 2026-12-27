"""A node in a machine that got another address is followed: by itself only where every
check passes and the owner's rule allows it, by a job a person approves otherwise (#923)."""

import json
from types import SimpleNamespace

import pytest

from opstend import agent_rules
from opstend.cluster import addresses, follow
from opstend.core.jobs import PERSON, JobError
from opstend.core.policy import Autonomy, Category, Governor, Policy

OLD, NEW = "192.168.122.50", "192.168.122.60"


def fleet(monkeypatch, *, seen=(NEW,), answering=(NEW,), level=None, network="192.168.122.0/24"):
    guest = {"kind": "libvirt-vm", "node": "opr-mqtt", "server": "server", "address": OLD,
             "mac": "52:54:00:aa:bb:cc"}  # fmt: skip
    docs = {
        "node": [
            {
                "id": "server",
                "address": "10.0.0.1",
                "state": "healthy",
                "features": [follow.guest_probe.FEATURE],
            },
            {
                "id": "opr-mqtt",
                "address": OLD,
                "state": "down",
                "name": "mqtt",
                "features": [follow.FEATURE],
            },
        ],
        "workload": [{"id": "mqtt", "guest": guest}],
    }
    metas: dict[str, str] = {}
    jobs: list = []
    reached: list = []

    async def write(op):
        if op["op"] == "meta":
            metas[op["key"]] = op["value"]
        else:
            rows = docs[op["kind"]]
            rows[:] = [op["data"] if d["id"] == op["id"] else d for d in rows]

    async def preview(job, auto_approve=False):
        jobs.append((job, auto_approve))
        return job

    policy = Policy()
    if level:
        policy.autonomy[Category.ADDRESS] = level
    rt = SimpleNamespace(
        store=SimpleNamespace(
            list=lambda k: list(docs.get(k, [])),
            get=lambda k, i: next((d for d in docs.get(k, []) if d["id"] == i), None),
            meta=metas.get,
        ),
        write=write,
        governor=Governor(policy),
        engine=SimpleNamespace(preview=preview, list=lambda open_only=False: [j for j, _ in jobs]),
        audit=SimpleNamespace(record=lambda *a, **k: None),
    )
    found = {"addresses": list(seen), "network": network, "gateway": "", "dns": []}

    async def where(rt_, server, **request):
        return found

    async def ask(rt_, server, node_id, address):
        return address in answering

    async def reach(rt_, workload):
        reached.append(workload)

    monkeypatch.setattr(follow.guest_door, "_ask", where)
    monkeypatch.setattr(follow.guest_probe, "ask", ask)
    monkeypatch.setattr(follow, "_reach", reach)
    return rt, jobs, reached


def step(jobs):
    ((job, auto),) = jobs
    return job.steps[0], auto


async def test_a_change_within_the_network_is_followed_by_itself(monkeypatch):
    rt, jobs, _ = fleet(monkeypatch)
    await follow.tick(rt)
    one, auto = step(jobs)
    assert one.action == "cluster.follow_address" and auto
    assert one.params == {"node": "opr-mqtt", "workload": "mqtt", "old": OLD, "new": NEW}
    assert jobs[0][0].title == "Follow the new address of mqtt"
    await follow.tick(rt)
    assert len(jobs) == 1  # one open job per node


@pytest.mark.parametrize("level", [Autonomy.PROPOSE])
async def test_the_owners_rule_holds_for_it(monkeypatch, level):
    rt, jobs, _ = fleet(monkeypatch, level=level)
    await follow.tick(rt)
    assert step(jobs)[1] is False


async def test_report_only_makes_no_job(monkeypatch):
    rt, jobs, _ = fleet(monkeypatch, level=Autonomy.OBSERVE)
    await follow.tick(rt)
    assert jobs == []


@pytest.mark.parametrize(
    "given",
    [{"network": "192.168.122.48/29", "seen": ("192.168.122.99",), "answering": ("192.168.122.99",)},
     {"seen": (NEW, "192.168.122.61"), "answering": (NEW,)}],
    ids=["another network", "more than one candidate"],
)  # fmt: skip
async def test_anything_doubtful_waits_for_a_person(monkeypatch, given):
    rt, jobs, _ = fleet(monkeypatch, level=Autonomy.AUTO, **given)
    await follow.tick(rt)
    one, auto = step(jobs)
    assert one.params[PERSON] is True and not auto


@pytest.mark.parametrize(
    "given",
    [{"answering": (OLD, NEW)}, {"answering": ()}, {"seen": (OLD,)}],
    ids=["still at the old one", "nobody answers", "nothing new"],
)
async def test_nothing_is_proposed_without_reason(monkeypatch, given):
    rt, jobs, _ = fleet(monkeypatch, **given)
    await follow.tick(rt)
    assert jobs == []


async def test_a_change_that_keeps_happening_waits_for_a_person(monkeypatch):
    rt, jobs, _ = fleet(monkeypatch)
    for _ in range(follow.FLAPS):
        rt.governor.spend(Category.ADDRESS, "node/opr-mqtt")
        await follow._remember(rt, "opr-mqtt", OLD, NEW)
    await follow.tick(rt)
    assert step(jobs)[0].params[PERSON] is True


async def test_the_job_checks_again_and_leaves_the_old_address_nowhere(monkeypatch):
    rt, _, reached = fleet(monkeypatch)
    params = {"node": "opr-mqtt", "workload": "mqtt", "old": OLD, "new": NEW}
    await follow.apply(rt, params, "policy")
    assert addresses.of(rt.store, "opr-mqtt", OLD) == NEW
    assert rt.store.get("node", "opr-mqtt")["address"] == NEW
    assert rt.store.get("workload", "mqtt")["guest"]["address"] == NEW
    assert reached == ["mqtt"]
    await follow.apply(rt, params, "policy")  # taken up again after a change of leader
    assert reached == ["mqtt", "mqtt"]


async def test_the_job_withdraws_when_the_old_address_answers_again(monkeypatch):
    rt, _, reached = fleet(monkeypatch, answering=(OLD, NEW))
    with pytest.raises(JobError, match="old address again"):
        await follow.apply(
            rt, {"node": "opr-mqtt", "workload": "mqtt", "old": OLD, "new": NEW}, "x"
        )
    assert reached == [] and json.loads(rt.store.meta(addresses.META) or "{}") == {}


async def test_the_policy_alone_never_applies_what_needs_a_person(monkeypatch):
    rt, _, reached = fleet(monkeypatch, network="192.168.122.48/29",
                           seen=("192.168.122.99",), answering=("192.168.122.99",))  # fmt: skip
    params = {"node": "opr-mqtt", "workload": "mqtt", "old": OLD, "new": "192.168.122.99"}
    with pytest.raises(JobError, match="person"):
        await follow.apply(rt, params, "policy")
    assert reached == []


async def test_an_address_written_by_hand_becomes_a_job_for_a_person(monkeypatch):
    rt, jobs, reached = fleet(monkeypatch, answering=(OLD, NEW), level=Autonomy.AUTO)
    node = rt.store.get("node", "opr-mqtt")
    node.update(state="healthy", address_note={"by_hand": NEW})
    await follow.tick(rt)
    one, auto = step(jobs)
    assert one.params[PERSON] is True and one.params["wish"] is True and not auto
    await follow.apply(rt, one.params, "labadmin")
    assert reached == ["mqtt"]


def alone(monkeypatch, *, interfaces, level=None, old="10.0.0.5"):
    rt, jobs, _ = fleet(monkeypatch, level=level)
    docs = [{"id": "solo", "address": old, "name": "solo"}]
    rt.store.list = lambda kind: docs if kind == "node" else []
    rt.store.get = lambda kind, key: docs[0] if kind == "node" and key == "solo" else None
    rt.config = SimpleNamespace(node=SimpleNamespace(id="solo"))
    rt.my_address = lambda: old

    async def shown(rt_):
        return interfaces

    monkeypatch.setattr(follow, "_interfaces", shown)
    return rt, jobs


async def test_a_single_node_follows_itself_where_only_one_address_can_be_meant(monkeypatch):
    rt, jobs = alone(monkeypatch, interfaces=[("10.0.0.9", 24), ("10.88.0.1", 16)])
    await follow.own(rt)
    one, auto = step(jobs)
    assert auto and one.params == {"node": "solo", "old": "10.0.0.5", "new": "10.0.0.9"}
    await follow.apply(rt, one.params, "policy")
    assert addresses.of(rt.store, "solo", "10.0.0.5") == "10.0.0.9"


@pytest.mark.parametrize(
    "interfaces",
    [[("10.0.0.5", 24), ("10.0.0.9", 24)], [], [("10.0.0.9", 24), ("10.0.0.10", 24)]],
    ids=["the old one is still there", "no network", "two it could be"],
)
async def test_a_single_node_that_cannot_tell_proposes_nothing_by_itself(monkeypatch, interfaces):
    rt, jobs = alone(monkeypatch, interfaces=interfaces)
    await follow.own(rt)
    assert jobs == []


async def test_a_single_node_in_another_network_asks(monkeypatch):
    rt, jobs = alone(monkeypatch, interfaces=[("192.168.7.9", 24)])
    await follow.own(rt)
    one, auto = step(jobs)
    assert one.params[PERSON] is True and one.params["new"] == "192.168.7.9" and not auto


async def test_a_node_of_an_earlier_version_is_not_followed(monkeypatch):
    rt, jobs, _ = fleet(monkeypatch)
    rt.store.get("node", "opr-mqtt")["features"] = []
    await follow.tick(rt)
    assert jobs == []
    assert follow.too_old(rt, "opr-mqtt") == "opr-mqtt"


@pytest.mark.parametrize(
    ("stored", "level"),
    [
        ({"reschedule": "auto"}, "auto"),
        ({"reschedule": "propose"}, "propose"),
        ({"restart": "auto"}, "propose"),
        ({"reschedule": "auto", "address": "observe"}, "observe"),
    ],
)
def test_a_fleet_from_before_keeps_to_what_it_said_of_recovery(stored, level):
    assert Policy(autonomy=stored).autonomy[Category.ADDRESS] == level


def test_every_node_learns_which_addresses_were_followed():
    from opstend.cluster import views

    # A node that only carries out lives from a view: without this it keeps the old one.
    assert {addresses.META, follow.HISTORY} <= set(views.SHARED_META)


def test_an_application_in_a_machine_listens_on_every_address_of_it():
    from opstend.workloads.models import Workload

    w = Workload(id="mqtt", name="mqtt", runtime="libvirt-vm", guest={"address": OLD})
    assert w.bind(OLD) == "0.0.0.0"  # inside: a new address needs no new containers
    assert w.bind("10.0.0.1") == "10.0.0.1"  # the server's side keeps to its own address


def test_a_followed_machine_is_shown_at_its_new_address():
    from opstend.core import host_names
    from opstend.core.models import Host

    metas = {addresses.META: json.dumps({"opr-mqtt": NEW})}
    store = SimpleNamespace(
        meta=metas.get,
        list=lambda k: [{"id": "opr-mqtt", "name": "mqtt", "host_id": "linux:mqtt"}],
    )
    host = Host(id="linux:mqtt", name="mqtt", platform="linux", address=OLD)
    assert host_names.shown(store, host).address == NEW


async def test_a_running_application_is_set_up_again_by_the_same_job(monkeypatch):
    rt, jobs, reached = fleet(monkeypatch)
    doc = rt.store.get("workload", "mqtt")
    doc.update(state="running", host_id="linux:mqtt")
    await follow.tick(rt)
    ((job, _),) = jobs
    assert [s.action for s in job.steps] == ["cluster.follow_address", "workload.deploy"]
    assert job.steps[1].params == {"workload": "mqtt", "host": "linux:mqtt"}
    await follow.apply(rt, job.steps[0].params, "policy")
    assert reached == []  # it answers only once it is set up again, which passes it on


@pytest.mark.parametrize(
    "given",
    [{"state": "stopped"}, {"state": "running", "every": True}],
    ids=["stopped stays stopped", "listens on every address already"],
)
async def test_no_application_is_set_up_again_without_need(monkeypatch, given):
    rt, jobs, _ = fleet(monkeypatch)
    doc = rt.store.get("workload", "mqtt")
    doc.update(state=given["state"], host_id="linux:mqtt")
    if given.get("every"):
        doc["guest"]["every_address"] = True
    await follow.tick(rt)
    ((job, _),) = jobs
    assert [s.action for s in job.steps] == ["cluster.follow_address"]


async def test_a_single_node_asks_the_agent_for_its_addresses():
    # The service's own system call filter kills `ip` (seen live): only the agent runs it.
    asked = []

    class Runner:
        async def run(self, argv):
            asked.append(argv)
            links = [{"addr_info": [{"local": NEW, "prefixlen": 24}]}]
            return SimpleNamespace(stdout=json.dumps(links))

    rt = SimpleNamespace(
        config=SimpleNamespace(node=SimpleNamespace(id="solo")),
        runner_for=lambda node_id: Runner(),
    )
    assert await follow._interfaces(rt) == [(NEW, 24)]
    assert asked == [["ip", "-j", "-4", "addr", "show", "scope", "global"]]
    agent_rules.check("ip", asked[0][1:])


async def test_the_next_leader_finishes_what_was_already_recorded(monkeypatch):
    rt, jobs, reached = fleet(monkeypatch)
    await follow.tick(rt)
    params = jobs[0][0].steps[0].params
    await follow.apply(rt, params, "policy")
    await follow.apply(rt, params, "policy")  # the step runs again from the start
    assert rt.store.get("workload", "mqtt")["guest"]["address"] == NEW
    assert reached == ["mqtt", "mqtt"] and addresses.of(rt.store, "opr-mqtt", OLD) == NEW
