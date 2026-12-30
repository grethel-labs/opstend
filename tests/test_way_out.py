"""Whether anything gets out of the applications of a computer (#1239)."""

import time

import pytest

from opstend import diagnosis
from opstend.adapters.runner import Result
from opstend.core.models import Host, NodeState, Platform, Resources
from opstend.selfmanage import way_out
from opstend.workloads import forwarding
from opstend.workloads.models import Egress, WorkloadState
from test_workload_health import watched_on_a, whoami

ROUTE = "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
NONE6 = (
    "0" * 32 + " 00 " + "0" * 32 + " 00 " + "0" * 32 + " ffffffff 00000001 00000000 00200200 lo\n"
)


@pytest.mark.parametrize(
    ("four", "six", "there"),
    [
        ("eth0\t00000000\t0100000A\t0003\t0\t0\t0\t00000000\n", "", True),
        ("eth0\t0000000A\t00000000\t0001\t0\t0\t0\t00FFFFFF\n", NONE6, False),
        ("", NONE6.replace("00200200 lo", "00000003 eth0"), True),
    ],
)
def test_a_default_route_of_either_family_counts(tmp_path, four, six, there):
    (tmp_path / "4").write_text(ROUTE + four)
    (tmp_path / "6").write_text(six)
    assert way_out.default_route(tmp_path / "4", tmp_path / "6") is there


def test_only_what_stays_so_for_ten_minutes_is_said():
    now = [0.0]
    watch = way_out.Watch(lambda: now[0])
    assert not watch.held("route", True)
    now[0] = way_out.HOLD_S - 1
    assert not watch.held("route", True), "a router that restarts"
    assert not watch.held("route", False)
    now[0] += 5
    assert not watch.held("route", True), "counted anew"
    now[0] += way_out.HOLD_S
    assert watch.held("route", True)


def line(at, status, host="a.example", action="TCP_TUNNEL"):
    return f"{at}.000 12 10.89.0.3 {action}/{status} 0 CONNECT {host}:443 - HIER_NONE/- -"


DOWN = [line(100, 503), line(400, 503, "b.example"), line(800, 503)]


@pytest.mark.parametrize(
    ("lines", "now", "out"),
    [
        (DOWN, 900, True),
        ([line(300, 503), line(800, 503, "b.example")], 900, False),  # under ten minutes
        ([line(100, 503), line(800, 503)], 900, False),  # one destination: that one is down
        ([*DOWN, line(850, 200)], 900, False),  # something got through since
        ([line(50, 200), *DOWN], 900, True),
        (DOWN, 800 + way_out.STALE_S + 1, False),  # nobody asked since: nothing known
        ([line(100, 403, action="TCP_DENIED"), line(800, 403, "b.example", "TCP_DENIED")], 900,
         False),  # refused by the allowlist
        (["not a line", "1.0 2 3 4 5 CONNECT x"], 900, False),
    ],
)  # fmt: skip
def test_the_proxies_say_nothing_gets_out_after_ten_minutes_of_it(lines, now, out):
    assert way_out.nothing_reached(["\n".join(lines)], now) is out


def test_a_network_that_leads_outside_and_does_not_forward_is_named(tmp_path):
    networks, conf = tmp_path / "networks", tmp_path / "conf"
    networks.mkdir()
    for name, internal, value in (("a", False, "0"), ("b", True, "0"), ("c", False, "1")):
        (networks / f"{name}.json").write_text(
            f'{{"network_interface": "br-{name}", "internal": {str(internal).lower()},'
            ' "labels": {"opstend.workload": "x"}}'
        )
        (conf / f"br-{name}").mkdir(parents=True)
        (conf / f"br-{name}" / "forwarding").write_text(value)
    assert forwarding.off(networks, conf) == ["a"]


def fleet(monkeypatch, *, egress=Egress.INTERNET, **seen):
    w = whoami()
    w.state, w.network.egress = WorkloadState.RUNNING, egress
    rt = watched_on_a(monkeypatch, w)
    host = Host(
        id="linux:a", name="a", platform=Platform.LINUX, address="10.0.0.1", capacity=Resources()
    )
    rt.store.put("host", host.id, host.model_dump(mode="json"))
    me = rt.config.node.id
    node = {"id": me, "name": "a", "state": NodeState.HEALTHY, "host_id": "linux:a"}
    rt.store.put("node", me, node)
    now = [0.0]
    rt._way_out = way_out.Watch(lambda: now[0])
    monkeypatch.setattr(way_out, "default_route", lambda: seen.get("route", True))
    monkeypatch.setattr(way_out, "ip_forward", lambda: seen.get("forward", True))
    monkeypatch.setattr(forwarding, "off", lambda: seen.get("bridges", []))
    return rt, now


@pytest.mark.parametrize(
    ("seen", "said"),
    [
        ({"route": False}, "a has no default route."),
        ({"forward": False}, "ip_forward"),
        ({"bridges": ["opstend-who"]}, "does not forward"),
    ],
)
async def test_a_computer_nothing_gets_out_of_is_one_incident(monkeypatch, seen, said):
    rt, now = fleet(monkeypatch, **seen)
    await rt._watch_workloads()
    assert rt._no_way_out() == []
    now[0] = way_out.HOLD_S + 1
    await rt._watch_workloads()
    (incident,) = rt._no_way_out()
    assert incident.target == "host/linux:a" and said in incident.detail


async def test_a_computer_that_forwards_nothing_is_not_told_of_its_bridges_too(monkeypatch):
    # The kernel switches every bridge off with ip_forward (seen in the lab).
    rt, now = fleet(monkeypatch, forward=False, bridges=["opstend-who"])
    await rt._watch_workloads()
    now[0] = way_out.HOLD_S + 1
    await rt._watch_workloads()
    (incident,) = rt._no_way_out()
    assert "bridge" not in incident.detail


async def test_nothing_is_asked_of_a_computer_whose_applications_stay_inside(monkeypatch):
    rt, now = fleet(monkeypatch, egress=Egress.NONE, route=False)
    await rt._watch_workloads()
    now[0] = way_out.HOLD_S + 1
    await rt._watch_workloads()
    assert rt._no_way_out() == [] and rt.store.list(way_out.KIND) == []


async def test_the_logs_of_the_proxies_are_read_now_and_then(monkeypatch):
    rt, now = fleet(monkeypatch, egress=Egress.ALLOWLIST)
    at = int(time.time())
    said = "\n".join([line(at - 700, 503), line(at - 30, 503, "b.example")])
    asked = []

    async def run(argv, **_):
        if argv[:2] == ["podman", "logs"]:
            asked.append(argv[-1])
            return Result(argv, 0, said, "")
        return Result(argv, 1, "", "")

    monkeypatch.setattr(rt.machines["linux:a"].runner, "run", run)
    await rt._watch_workloads()
    await rt._watch_workloads()
    assert asked == ["who-egress"], "not with every round"
    (incident,) = rt._no_way_out()
    assert "outbound proxies on a have reached nothing" in incident.detail
    now[0] = way_out.LOG_EVERY_S + 1
    said = line(at, 200)
    await rt._watch_workloads()
    assert len(asked) == 2 and rt._no_way_out() == []


@pytest.mark.parametrize(("egress", "named"), [("internet", True), ("none", False)])
def test_the_diagnosis_names_the_dead_way_out_to_those_that_use_one(egress, named):
    w = whoami()
    w.network.egress = Egress(egress)
    incident = {
        "id": "way_out:linux:a",
        "target": "host/linux:a",
        "title": "Nothing gets out of the applications on a",
        "detail": "a has no default route.",
        "state": "open",
    }
    found = diagnosis.application(w.model_dump(mode="json"), incidents=[incident])
    causes = [c for c in found["causes"] if c["kind"] == "no_way_out"]
    assert bool(causes) is named
