"""A published port is asked for from another computer of the same network (#1239)."""

import pytest

from opstend.selfmanage import outside_view as view
from opstend.workloads.backends import traits_of
from opstend.workloads.models import Workload

ROUTES = """Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU
vmbr0\t00000000\t010A0A0A\t0003\t0\t0\t0\t00000000\t0
vmbr0\t000A0A0A\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0
wg0\t0014140A\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0
"""


@pytest.mark.parametrize(
    ("address", "found"),
    [
        ("10.10.10.7", True),
        ("10.20.20.7", False),  # behind a tunnel: another network
        ("10.99.0.7", False),  # behind the gateway
        ("0.0.0.0", False),
        ("not one", False),
    ],
)
def test_only_an_address_on_a_wire_of_this_computer_is_asked(tmp_path, address, found):
    (tmp_path / "route").write_text(ROUTES)
    for name, kind in (("vmbr0", 1), ("wg0", 65534)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "type").write_text(f"{kind}\n")
    assert view.directly_connected(address, tmp_path / "route", tmp_path) is found


@pytest.mark.parametrize(
    ("sources", "may"),
    [(None, True), ((), False), (("10.10.10.0/24",), True), (("10.10.10.9",), False)],
)
def test_a_port_kept_to_some_addresses_is_asked_only_by_those(sources, may):
    guards = [] if sources is None else [("10.10.10.5", 80, sources)]
    assert view.may_ask(guards, "10.10.10.5", 80, "10.10.10.2") is may


async def test_a_port_is_called_closed_after_three_rounds_and_open_at_once():
    answers = {("10.0.0.5", 8443): True, ("10.0.0.5", 80): False, ("10.0.0.5", 81): True}

    async def connects(address, port):
        return answers[address, port]

    observer = view.Observer(connects)
    wanted = {"web": (("10.0.0.5", 8443), [("10.0.0.5", 80, True), ("10.0.0.5", 81, True),
                                           ("10.0.0.5", 82, False)])}  # fmt: skip
    first = await observer.look(wanted)
    assert first == {"web": {"10.0.0.5:81": "open", "10.0.0.5:82": "restricted"}}
    await observer.look(wanted)
    third = await observer.look(wanted)
    assert third["web"]["10.0.0.5:80"] == "closed"
    answers["10.0.0.5", 80] = True
    assert (await observer.look(wanted))["web"]["10.0.0.5:80"] == "open"


async def test_nothing_is_said_about_a_computer_that_cannot_be_reached_at_all():
    async def connects(address, port):
        return False

    observer = view.Observer(connects)
    wanted = {"web": (("10.0.0.5", 8443), [("10.0.0.5", 80, True)])}
    for _ in range(4):
        assert await observer.look(wanted) == {"web": {}}


async def test_a_port_that_answered_is_left_alone_for_a_while():
    # Every connection is a line in a log, and reason enough for fail2ban to shut us out.
    now, answers, asked = [0.0], {80: True, 8443: True}, []

    async def connects(address, port):
        asked.append(port)
        return answers[port]

    observer = view.Observer(connects, lambda: now[0], lambda: 0.5)
    wanted = {"web": (("10.0.0.5", 8443), [("10.0.0.5", 80, True)])}
    assert await observer.look(wanted) == {"web": {"10.0.0.5:80": "open"}}
    asked.clear()
    now[0] = view.AGAIN_S - 30
    assert await observer.look(wanted) == {"web": {"10.0.0.5:80": "open"}}
    assert asked == [], "neither the port nor its computer"
    answers[80] = False
    now[0] = view.AGAIN_S + 1
    for said in ("open", "open", "closed", "closed"):  # asked every round until the verdict
        assert (await observer.look(wanted))["web"]["10.0.0.5:80"] == said
        now[0] += 30
    assert asked.count(80) == 4
    answers[80] = True
    assert (await observer.look(wanted))["web"]["10.0.0.5:80"] == "open", "gone at once"


@pytest.mark.parametrize(("jitter", "after"), [(0.0, 0.8), (1.0, 1.2)])
async def test_the_next_question_is_spread_in_time(jitter, after):
    now, asked = [0.0], []

    async def connects(address, port):
        asked.append(port)
        return True

    observer = view.Observer(connects, lambda: now[0], lambda: jitter)
    wanted = {"web": (("10.0.0.5", 8443), [("10.0.0.5", 80, True)])}
    await observer.look(wanted)
    for moment, times in ((view.AGAIN_S * after - 1, 1), (view.AGAIN_S * after + 1, 2)):
        now[0] = moment
        await observer.look(wanted)
        assert asked.count(80) == times


async def test_what_another_computer_hears_is_not_asked_again():
    asked = []

    async def connects(address, port):
        asked.append(port)
        return True

    wanted = {"web": (("10.0.0.5", 8443), [("10.0.0.5", 80, True)])}
    observer = view.Observer(connects)
    assert await observer.look(wanted, heard=frozenset({("web", "10.0.0.5:80")})) == {"web": {}}
    assert asked == []


def test_the_computer_with_the_first_id_asks_and_another_only_once_it_hears_nothing():
    def record(node, state):
        return {"workload_id": "web", "node_id": node, "ports": {"10.0.0.5:80": state}}

    port = frozenset({("web", "10.0.0.5:80")})
    present = {"a", "b"}
    assert view.heard_before([record("a", "open")], "b", present) == port
    assert view.heard_before([record("b", "open")], "a", present) == frozenset(), "a asks"
    for state in ("closed", "restricted"):
        assert view.heard_before([record("a", state)], "b", present) == frozenset()
    assert view.heard_before([record("a", "open")], "b", {"b"}) == frozenset(), "a is away"


def seen(node, **ports):
    return {"node_id": node, "ports": {k.replace("p", "10.0.0.5:"): v for k, v in ports.items()}}


def test_one_computer_that_gets_an_answer_is_enough():
    records = [seen("a", p80="closed", p81="closed"), seen("b", p80="open", p81="restricted")]
    found = view.judge(records, {"a", "b"})
    assert found["10.0.0.5:80"] == {"state": "open", "by": ["b"]}
    assert found["10.0.0.5:81"] == {"state": "closed", "by": ["a"]}
    assert view.judge(records, {"b"})["10.0.0.5:81"]["state"] == "restricted", "a is away"


@pytest.mark.parametrize(
    ("apps", "silent"),
    [
        ({"x": "closed", "y": "closed"}, True),
        ({"x": "closed", "y": "open"}, False),
        ({"x": "closed"}, False),  # one application says nothing about the computer
        ({"x": "closed", "y": "restricted"}, False),
    ],
)
def test_all_applications_of_a_computer_silent_is_one_matter_of_the_computer(apps, silent):
    found = {a: {"10.0.0.5:80": {"state": s, "by": ["a"]}} for a, s in apps.items()}
    assert view.all_silent(found) is silent


def app(**changes):
    doc = {
        "id": "web",
        "name": "Web",
        "state": "running",
        "host_id": "linux:b",
        "services": [
            {
                "name": "web",
                "image": "docker.io/library/nginx:1",
                "ports": [
                    {"container": 80, "exposure": "lan"},
                    {"container": 53, "protocol": "udp", "exposure": "lan"},
                    {"container": 9000},
                ],
            }
        ],
    }
    return Workload.model_validate({**doc, **changes})


def targets(w, guards=None):
    return view.wanted(
        [w],
        {"linux:b": "10.0.0.5"},
        "10.0.0.2",
        guards or {},
        8443,
        lambda runtime: traits_of(runtime).shares_host_ports,
        lambda _a: True,
    )


def test_only_offered_tcp_ports_of_running_containers_are_asked():
    assert targets(app()) == {"web": (("10.0.0.5", 8443), [("10.0.0.5", 80, True)])}
    kept = {"linux:b": [("10.0.0.5", 80, ("10.0.0.9",))]}
    assert targets(app(), kept)["web"][1] == [("10.0.0.5", 80, False)]
    assert targets(app(runtime="podman")), "named, and still containers of the computer"
    for other in ({"state": "stopped"}, {"environment": "sandbox"}, {"runtime": "proxmox-lxc"},
                  {"host_id": "linux:mine"}):  # fmt: skip
        assert targets(app(**other)) == {}
