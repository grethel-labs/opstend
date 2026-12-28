"""What a server sends on under its own address does not inherit its right to a port
that another server keeps for it."""

import json

from opstend.entry import hostside
from opstend.entry.hostside import Guard, HostRules, Reach, Watched
from opstend.entry.watched import per_host
from opstend.workloads import isolation

ENTRY_NET = {"name": "opstend-wl-entry", "network_interface": "podman1",
             "labels": {"opstend.workload": "entry"},
             "subnets": [{"subnet": "10.89.0.0/24"}]}  # fmt: skip
APP_NET = {"name": "opstend-wl-notes", "network_interface": "podman2",
           "labels": {"opstend.workload": "notes", "opstend.lan": "yes"},
           "subnets": [{"subnet": "10.89.1.0/24"}]}  # fmt: skip
FORWARDER_NET = {"name": "opstend-wl-vm-in", "network_interface": "podman3",
                 "labels": {"opstend.workload": "vm", "opstend.reach": "192.168.1.30/8080"},
                 "subnets": [{"subnet": "10.89.2.0/24"}]}  # fmt: skip
NETWORKS = isolation.parse_networks([ENTRY_NET, APP_NET, FORWARDER_NET])


def rules_for(**kw) -> HostRules:
    given = {"address": "192.168.1.30", "port": 8080, "sources": ("192.168.1.5",), **kw}
    return HostRules(watch=[Watched(**given)])


def lines(rules: HostRules) -> list[str]:
    table = isolation.rules(NETWORKS, rules)
    assert "type filter hook postrouting priority 200;" in table
    chain = table.split("chain watched {")[1].splitlines()
    return [line.strip() for line in chain if "drop" in line or "log prefix" in line]


def test_only_what_was_sent_on_under_another_address_is_dropped():
    [log, drop] = lines(rules_for())
    match = (
        "ct direction original ct status snat ct original ip daddr 192.168.1.30 "
        "meta l4proto tcp ct original proto-dst 8080"
    )
    assert drop.startswith(match) and drop.endswith("counter drop")
    assert log.startswith(match) and 'log prefix "opstend-refused "' in log
    assert "limit rate" in log


def test_who_may_use_the_port_is_left_alone_in_the_same_rule():
    ways = [Reach(network="opstend-wl-entry", address="192.168.1.30", port=8080),
            Reach(network="opstend-wl-notes", address="192.168.1.30", port=9999)]  # fmt: skip
    [_, drop] = lines(rules_for().model_copy(update={"reach": ways}))
    allowed = drop.split("ct original ip saddr != { ")[1].split(" }")[0].split(", ")
    # the entry's network and the forwarder made for this port, then the server's own
    # address; the application's way leads to another port
    assert allowed == ["10.89.0.0/24", "10.89.2.0/24", "192.168.1.5"]


def test_udp_is_kept_as_udp():
    [_, drop] = lines(rules_for(protocol="udp", port=2300))
    assert "meta l4proto udp ct original proto-dst 2300" in drop


def test_an_earlier_version_is_sent_what_it_can_read():
    assert "watch" not in json.loads(HostRules().model_dump_json())
    assert "protocol" not in json.loads(rules_for().model_dump_json())["watch"][0]


def test_a_server_with_nothing_to_keep_has_no_chain():
    assert "chain watched" not in isolation.rules(NETWORKS, HostRules())
    assert hostside.watch_lines(HostRules(), {}) == []


def guard(**kw) -> Guard:
    given = {"address": "192.168.1.30", "port": 8080, "sources": ("192.168.1.5",), **kw}
    return Guard(**given)


ADDRESSES = {"edge": "192.168.1.5", "home": "192.168.1.30", "third": "192.168.1.40",
             "vm": "192.168.122.9"}  # fmt: skip


def test_only_a_server_that_may_use_a_port_elsewhere_watches_it():
    found = per_host({"home": [guard()]}, {}, ADDRESSES)
    assert list(found) == ["edge"]
    assert found["edge"] == [Watched(address="192.168.1.30", port=8080, sources=("192.168.1.5",))]


def test_a_virtual_machine_with_an_approved_way_is_not_refused_by_its_server():
    way = Reach(network="opstend-wl-notes", address="192.168.1.30", port=8080)
    [rule] = per_host({"home": [guard()]}, {"vm": {way}}, ADDRESSES)["edge"]
    assert rule.sources == ("192.168.1.5", "192.168.122.9")


def test_a_udp_way_is_not_taken_from_a_tcp_one():
    way = Reach(network="opstend-wl-notes", address="192.168.1.30", port=8080)
    [rule] = per_host({"home": [guard(protocol="udp")]}, {"vm": {way}}, ADDRESSES)["edge"]
    assert rule.sources == ("192.168.1.5",) and rule.protocol == "udp"
