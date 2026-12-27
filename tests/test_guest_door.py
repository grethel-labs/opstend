"""A node inside a virtual machine on libvirt is behind NAT: its server passes its cluster
port on to it, and lets only the addresses of the fleet's nodes through (#926)."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from opstend.cluster.consensus import Role
from opstend.core import inflight
from opstend.workloads import guest_door


class Store:
    def __init__(self, nodes, workloads, peers):
        self.kinds = {"node": nodes, "workload": workloads}
        self.metas = {"peers": json.dumps(peers)}

    def list(self, kind):
        return list(self.kinds.get(kind, []))

    def get(self, kind, key):
        return next((d for d in self.kinds.get(kind, []) if d["id"] == key), None)

    def meta(self, key):
        return self.metas.get(key)

    def version(self, kind, key):
        return 0


def node(name, address, **more):
    return {"id": name, "name": name, "address": address, "host_id": f"linux:{name}", **more}


def fleet(monkeypatch, *, answer=None):
    vm = node("opr-mqtt", "192.168.122.50", labels={"role": "guest-vm"})
    server = node("server", "10.0.0.1", features=[guest_door.FEATURE])
    nodes = [server, node("other", "10.0.0.2"), vm]
    guest = {"kind": "libvirt-vm", "node": "opr-mqtt", "server": "server",
             "address": "192.168.122.50"}  # fmt: skip
    store = Store(
        nodes,
        [{"id": "mqtt", "guest": guest}],
        {"other": "https://10.0.0.2:47471", "opr-mqtt": "https://192.168.122.50:47471"},
    )
    asked = []

    async def ask(side, **request):
        asked.append(request)
        if request["action"] == "node-close":
            return {}
        return {"port": 47500, "firewall": "", "opened": False, **(answer or {})}

    async def write(op):
        assert op["op"] == "meta"
        store.metas[op["key"]] = op["value"]

    async def through_(rt_, node_id, url):
        return True

    monkeypatch.setattr(guest_door, "_gets_through", through_)
    monkeypatch.setattr(guest_door.guest_reach, "ask", ask)
    monkeypatch.setattr(guest_door.guest_reach, "side_of", lambda rt, host: (host, None))
    rt = SimpleNamespace(store=store, write=write, seen_from={}, doors=guest_door.Doors())
    rt.raft = SimpleNamespace(role=Role.LEADER)
    return rt, asked


def peers(rt):
    return json.loads(rt.store.meta("peers"))


async def test_the_fleet_reaches_the_node_through_its_server(monkeypatch):
    rt, asked = fleet(monkeypatch)
    await guest_door.reconcile(rt)
    (request,) = asked
    assert request["action"] == "node-open"
    assert (request["listen"], request["target"]) == ("10.0.0.1", "192.168.122.50")
    assert request["sources"] == ["10.0.0.1", "10.0.0.2"]
    assert request["open_port"] is False  # nobody has approved an opening
    assert peers(rt)["opr-mqtt"] == "https://10.0.0.1:47500"
    assert peers(rt)["other"] == "https://10.0.0.2:47471"


async def test_nothing_is_asked_again_while_nothing_changes(monkeypatch):
    rt, asked = fleet(monkeypatch)
    await guest_door.reconcile(rt)
    await guest_door.reconcile(rt)
    assert len(asked) == 1


async def test_every_address_a_node_really_comes_from_is_let_through(monkeypatch):
    rt, asked = fleet(monkeypatch)
    await guest_door.reconcile(rt)
    rt.seen_from = {"other": "fd00::2", "opr-mqtt": "172.16.9.9", "stranger": "8.8.8.8"}
    await guest_door.reconcile(rt)
    # what a node says about itself is not asked, and neither is a stranger or the guest
    assert asked[-1]["sources"] == ["10.0.0.1", "10.0.0.2", "fd00::2"]
    assert asked[-1]["listen_port"] == 47500
    rt.seen_from = {}  # a new leader has seen nobody yet: what was let through stays
    await guest_door.reconcile(rt)
    assert len(asked) == 2


async def test_a_node_in_a_machine_on_the_same_server_comes_from_its_guest_address(monkeypatch):
    rt, asked = fleet(monkeypatch)
    rt.store.kinds["node"].append(node("opr-wiki", "192.168.122.51", labels={"role": "guest-vm"}))
    rt.store.kinds["workload"].append(
        {"id": "wiki", "guest": {"kind": "libvirt-vm", "node": "opr-wiki", "server": "server",
                                 "address": "192.168.122.51"}}
    )  # fmt: skip
    await guest_door.reconcile(rt)
    assert "192.168.122.51" in asked[0]["sources"]
    assert "192.168.122.50" not in asked[0]["sources"]


async def test_a_node_that_is_gone_loses_its_port(monkeypatch):
    rt, asked = fleet(monkeypatch)
    await guest_door.reconcile(rt)
    rt.store.kinds["node"].pop()
    await guest_door.reconcile(rt)
    assert asked[-1] == {"action": "node-close", "workload": "opr-mqtt"}
    assert json.loads(rt.store.meta(guest_door.META)) == {}


async def test_a_server_that_is_away_is_asked_again_later(monkeypatch):
    rt, _ = fleet(monkeypatch)

    async def away(side, **request):
        raise ConnectionError("away")

    working = guest_door.guest_reach.ask
    monkeypatch.setattr(guest_door.guest_reach, "ask", away)
    await guest_door.reconcile(rt)
    assert peers(rt)["opr-mqtt"] == "https://192.168.122.50:47471"
    monkeypatch.setattr(guest_door.guest_reach, "ask", working)
    await guest_door.reconcile(rt)
    assert peers(rt)["opr-mqtt"] == "https://10.0.0.1:47500"


async def test_a_join_that_reset_the_address_is_put_right_without_asking_the_server(monkeypatch):
    rt, asked = fleet(monkeypatch)
    await guest_door.reconcile(rt)
    await rt.write({"op": "meta", "key": "peers", "value": json.dumps({})})
    await guest_door.reconcile(rt)
    assert peers(rt)["opr-mqtt"] == "https://10.0.0.1:47500" and len(asked) == 1


@pytest.mark.parametrize("approved", [True, False])
async def test_the_firewall_is_opened_only_where_it_was_approved_once(monkeypatch, approved):
    answer = {"firewall": "ufw", "opened": approved}
    rt, asked = fleet(monkeypatch, answer=answer)
    await guest_door.reconcile(rt, approved=frozenset({"opr-mqtt"} if approved else ()))
    rt.seen_from = {"other": "fd00::2"}
    await guest_door.reconcile(rt)
    assert [r["open_port"] for r in asked] == [approved, approved]
    assert guest_door.record(rt.store, "opr-mqtt")["shut"] is not approved


async def test_a_new_machine_has_its_port_before_its_application_is_recorded(monkeypatch):
    rt, asked = fleet(monkeypatch)
    guest = rt.store.kinds["workload"].pop()["guest"]
    await guest_door.open_new(rt, guest["node"], guest["server"], guest["address"])
    assert asked[-1]["open_port"] is True
    assert peers(rt)["opr-mqtt"] == "https://10.0.0.1:47500"
    await guest_door.reconcile(rt)
    assert len(asked) == 1


async def test_the_job_that_makes_a_machine_names_the_port_it_opens_for_the_fleet(monkeypatch):
    from opstend.workloads import guest_reach

    rt, _ = fleet(monkeypatch)
    monkeypatch.setattr(guest_reach, "name_of", lambda store, host: "server1")
    app = SimpleNamespace(
        runtime="libvirt-vm", guest=None, address=None, services=[], name="MQTT"
    )  # fmt: skip
    said = " ".join(str(line) for line in await guest_reach.notes(rt, app, "linux:server"))
    assert "47500" in said and "server1" in said and "addresses of your nodes only" in said


async def test_a_server_of_an_earlier_version_is_left_alone(monkeypatch):
    rt, asked = fleet(monkeypatch)
    rt.store.kinds["node"][0]["features"] = []
    await guest_door.reconcile(rt)
    assert asked == []


async def test_the_fleet_is_pointed_at_the_port_only_once_the_leader_gets_through(monkeypatch):
    rt, asked = fleet(monkeypatch, answer={"firewall": "ufw", "opened": False})
    through = []

    async def probe(rt_, node_id, url):
        through.append(url)
        return len(through) > 2

    monkeypatch.setattr(guest_door, "_gets_through", probe)
    await guest_door.reconcile(rt)
    # it keeps running as today: the old address stays
    assert peers(rt)["opr-mqtt"] == "https://192.168.122.50:47471"
    assert guest_door.state(rt.store, "opr-mqtt") == {
        "server": "server",
        "shut": True,
        "open": True,
        "unreached": True,
    }
    await guest_door.reconcile(rt)
    await guest_door.reconcile(rt)
    assert peers(rt)["opr-mqtt"] == "https://10.0.0.1:47500" and len(asked) == 1
    assert guest_door.state(rt.store, "opr-mqtt") is None


async def test_a_way_that_is_not_through_without_a_firewall_is_said_without_a_job(monkeypatch):
    rt, _ = fleet(monkeypatch)

    async def probe(*a):
        return False

    monkeypatch.setattr(guest_door, "_gets_through", probe)
    await guest_door.reconcile(rt)
    assert guest_door.state(rt.store, "opr-mqtt") == {
        "server": "server",
        "shut": False,
        "open": False,
        "unreached": True,
    }


@pytest.mark.parametrize("approved_by", ["policy", "", "labadmin"])
async def test_only_a_person_opens_the_firewall_for_a_node(monkeypatch, approved_by):
    from opstend import actions
    from opstend.core.jobs import JobError

    opened = []

    async def guests(op, params):
        opened.append((op, params))
        return {"state": None}

    backend = actions.LiveBackend.__new__(actions.LiveBackend)
    backend.guests = guests
    backend.store = SimpleNamespace(get=lambda kind, key: {"approved_by": approved_by})
    params = {"node": "opr-mqtt", "job": "j1"}
    if approved_by == "labadmin":
        await backend._open_node_port(params)
        assert opened == [("port", {"node": "opr-mqtt"})]
    else:
        with pytest.raises(JobError, match="person approves"):
            await backend._open_node_port(params)
        assert opened == []


async def test_the_job_names_the_server_the_port_and_who_gets_through(monkeypatch):
    from opstend import actions

    rt, _ = fleet(monkeypatch, answer={"firewall": "ufw", "opened": False})

    async def probe(*a):
        return False

    monkeypatch.setattr(guest_door, "_gets_through", probe)
    await guest_door.reconcile(rt)
    said = str(actions._node_port_effect(rt.store, {"node": "opr-mqtt"}))
    for part in ("47500", "server", "10.0.0.1, 10.0.0.2", "opr-mqtt"):
        assert part in said


def names(monkeypatch, answers):
    """DNS as `answers` says it: a list of addresses, or an error, for each question."""

    async def lookup(name):
        found = answers[0] if len(answers) == 1 else answers.pop(0)
        if isinstance(found, Exception):
            raise found
        return found

    monkeypatch.setattr(guest_door, "_lookup", lookup)


async def test_a_name_that_stops_resolving_keeps_its_addresses(monkeypatch):
    rt, asked = fleet(monkeypatch)
    rt.store.kinds["node"][1]["address"] = "other.lan"
    names(monkeypatch, [["10.0.0.7"], OSError("no answer")])
    await guest_door.reconcile(rt)
    await guest_door.reconcile(rt)
    assert "10.0.0.7" in asked[0]["sources"] and len(asked) == 1


async def test_answers_that_take_turns_do_not_remake_the_forwarder_each_round(monkeypatch):
    rt, asked = fleet(monkeypatch)
    rt.store.kinds["node"][1]["address"] = "other.lan"
    names(monkeypatch, [["10.0.0.7"], ["10.0.0.8"], ["10.0.0.7"], ["10.0.0.8"], ["10.0.0.7"]])
    for _ in range(5):
        await guest_door.reconcile(rt)
    assert len(asked) == 2 and {"10.0.0.7", "10.0.0.8"} <= set(asked[-1]["sources"])


async def test_a_server_that_hangs_holds_up_neither_the_round_nor_other_servers(monkeypatch):
    rt, _asked = fleet(monkeypatch)
    rt.store.kinds["node"] += [
        node("server2", "10.0.0.3", features=[guest_door.FEATURE]),
        node("opr-wiki", "192.168.122.60", labels={"role": "guest-vm"}),
    ]
    rt.store.kinds["workload"].append(
        {"id": "wiki", "guest": {"kind": "libvirt-vm", "node": "opr-wiki", "server": "server2",
                                 "address": "192.168.122.60"}}
    )  # fmt: skip
    answering = guest_door.guest_reach.ask
    hung = asyncio.Event()
    stuck = []

    async def ask(side, **request):
        if side == "linux:server":
            stuck.append(request)
            await hung.wait()
        return await answering(side, **request)

    monkeypatch.setattr(guest_door.guest_reach, "ask", ask)
    guest_door.tick(rt)
    await asyncio.sleep(0.01)
    guest_door.tick(rt)
    await asyncio.sleep(0.01)
    assert peers(rt)["opr-wiki"] == "https://10.0.0.3:47500"
    assert len(stuck) == 1
    hung.set()
    await asyncio.gather(*rt.doors.tasks)


async def test_a_way_once_through_is_tried_again_and_healed(monkeypatch):
    rt, asked = fleet(monkeypatch)
    now, through, tried = [1000.0], [True], []

    async def probe(*a):
        tried.append(1)
        return through[0]

    monkeypatch.setattr(guest_door, "_now", lambda: now[0])
    monkeypatch.setattr(guest_door, "_gets_through", probe)
    await guest_door.reconcile(rt)
    await guest_door.reconcile(rt)
    assert len(tried) == 1  # not every round
    now[0] += guest_door.RECHECK_S
    through[0] = False
    await guest_door.reconcile(rt)  # due: the server is asked, what is gone comes back
    await guest_door.reconcile(rt)
    assert len(asked) == 2 and guest_door.state(rt.store, "opr-mqtt") is None
    await guest_door.reconcile(rt)  # the third miss: asked once more, and it is said
    assert len(asked) == 3 and guest_door.state(rt.store, "opr-mqtt") is not None
    await guest_door.reconcile(rt)
    assert len(asked) == 3  # and not every round after
    through[0] = True
    await guest_door.reconcile(rt)
    assert guest_door.state(rt.store, "opr-mqtt") is None


async def test_nothing_is_said_of_a_way_while_its_server_does_not_answer(monkeypatch):
    rt, _ = fleet(monkeypatch)
    now = [1000.0]
    monkeypatch.setattr(guest_door, "_now", lambda: now[0])
    await guest_door.reconcile(rt)

    async def no(*a):
        return False

    async def away(side, **request):
        raise ConnectionError("away")

    monkeypatch.setattr(guest_door, "_gets_through", no)
    monkeypatch.setattr(guest_door.guest_reach, "ask", away)
    now[0] += guest_door.RECHECK_S
    for _ in range(5):
        await guest_door.reconcile(rt)
    assert guest_door.state(rt.store, "opr-mqtt") is None


@pytest.mark.parametrize(
    ("answer", "approved", "can_open"),
    [
        ({"opened": False}, False, True),
        ({"opened": False, "refused": True}, False, False),
        ({"opened": False, "refused": True}, True, False),
        ({"opened": True}, True, False),
    ],
)
async def test_why_the_way_is_shut_is_said_and_when_a_job_helps(
    monkeypatch, answer, approved, can_open
):
    rt, _ = fleet(monkeypatch, answer={"firewall": "ufw", **answer})

    async def no(*a):
        return False

    monkeypatch.setattr(guest_door, "_gets_through", no)
    await guest_door.reconcile(rt, approved=frozenset({"opr-mqtt"} if approved else ()))
    found = guest_door.state(rt.store, "opr-mqtt")
    assert found["open"] is can_open
    assert found["shut"] is (can_open or bool(answer.get("refused")))


async def test_a_machine_on_another_server_loses_the_way_through_the_old_one(monkeypatch):
    rt, asked = fleet(monkeypatch)
    await guest_door.reconcile(rt)
    rt.store.kinds["node"].append(node("server2", "10.0.0.3", features=[guest_door.FEATURE]))
    rt.store.kinds["workload"][0]["guest"]["server"] = "server2"
    await guest_door.reconcile(rt)
    await guest_door.reconcile(rt)
    closed = [r for r in asked if r["action"] == "node-close"]
    assert closed == [{"action": "node-close", "workload": "opr-mqtt"}]
    assert list(json.loads(rt.store.meta(guest_door.META))) == ["opr-mqtt"]
    assert peers(rt)["opr-mqtt"] == "https://10.0.0.3:47500"


async def test_ports_that_applications_publish_on_the_server_are_not_taken(monkeypatch):
    rt, asked = fleet(monkeypatch)
    rt.store.kinds["workload"].append(
        {"id": "web", "host_id": "linux:server", "host_ports": {"80/tcp": 47501},
         "services": [{"ports": [{"container": 80}, {"container": 47500}]}]}
    )  # fmt: skip
    await guest_door.reconcile(rt)
    assert asked[0]["taken"] == [47500, 47501]


async def test_a_leader_on_the_server_itself_says_that_the_others_may_be_kept_out(monkeypatch):
    rt, _ = fleet(monkeypatch, answer={"firewall": "ufw", "opened": False})
    await guest_door.reconcile(rt)  # the server's own probe never meets its firewall
    assert guest_door.state(rt.store, "opr-mqtt", leader="other") is None
    found = guest_door.state(rt.store, "opr-mqtt", leader="server")
    assert found == {"server": "server", "shut": True, "open": True, "unreached": False}
    rt.store.kinds["node"].pop(1)  # no other node: nobody is kept out
    assert guest_door.state(rt.store, "opr-mqtt", leader="server") is None


@pytest.mark.parametrize("meanwhile", ["another leads", "a newer record"])
async def test_a_round_that_outlived_its_time_writes_nothing(monkeypatch, meanwhile):
    rt, _ = fleet(monkeypatch)
    answering = guest_door.guest_reach.ask

    async def slow(side, **request):
        if meanwhile == "another leads":
            rt.raft.role = Role.FOLLOWER
        else:
            rt.store.metas[guest_door.META] = json.dumps({"opr-mqtt": {"server": "server"}})
        return await answering(side, **request)

    monkeypatch.setattr(guest_door.guest_reach, "ask", slow)
    await guest_door.reconcile(rt)
    kept = json.loads(rt.store.meta(guest_door.META) or "{}")
    assert kept == ({} if meanwhile == "another leads" else {"opr-mqtt": {"server": "server"}})
    assert peers(rt)["opr-mqtt"] == "https://192.168.122.50:47471"


async def test_a_job_finishes_its_way_also_when_the_lead_moved(monkeypatch):
    rt, _ = fleet(monkeypatch)
    rt.raft.role = Role.FOLLOWER
    await guest_door.open_new(rt, "opr-mqtt", "server", "192.168.122.50")
    assert peers(rt)["opr-mqtt"] == "https://10.0.0.1:47500"


async def test_a_new_leader_elsewhere_finds_a_shut_way_without_waiting(monkeypatch):
    rt, _ = fleet(monkeypatch, answer={"firewall": "ufw", "opened": False})
    through = [True]

    async def probe(*a):
        return through[0]

    monkeypatch.setattr(guest_door, "_gets_through", probe)
    await guest_door.reconcile(rt)  # led from the server itself: past its firewall
    through[0] = False  # now another node leads
    for _ in range(guest_door.MISSES):
        await guest_door.reconcile(rt)
    assert guest_door.state(rt.store, "opr-mqtt")["unreached"] is True


async def test_the_way_to_a_new_machine_is_recorded_though_the_job_was_taken_over(monkeypatch):
    """What a job taken over may not do (#953) does not hold for this: without it the new
    leader could not reach the machine at all."""
    rt, _ = fleet(monkeypatch)
    plain = rt.write

    async def write(op):
        assert not inflight.deposed(), "the runtime refuses it"
        await plain(op)

    rt.write = write
    token = inflight.CURRENT.set(inflight.Commands(leads=lambda: False))
    try:
        await guest_door.open_new(rt, "opr-mqtt", "server", "192.168.122.50")
    finally:
        inflight.CURRENT.reset(token)
    assert peers(rt)["opr-mqtt"] == "https://10.0.0.1:47500"
