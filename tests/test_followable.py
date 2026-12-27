"""Which new address of a node may be taken over (#923): checked in one place, a test for
each case."""

import json

import pytest

from opstend.cluster import addresses

OLD, NET = "10.0.0.50", "10.0.0.0/24"


class Store:
    def __init__(self, **kinds):
        self.kinds = kinds

    def list(self, kind):
        return list(self.kinds.get(kind, []))

    def meta(self, key):
        return self.kinds.get("meta", {}).get(key)


def refused(new, store=None, **seen):
    taken = addresses.taken(store or Store(), "node-vm", **seen)
    return addresses.refusal(new, OLD, NET, taken)


def test_a_free_address_in_the_same_network_is_followed():
    assert refused("10.0.0.51") == ""


@pytest.mark.parametrize(
    "new", ["127.0.0.1", "169.254.3.4", "224.0.0.9", "10.0.0.0", "10.0.0.255", "0.0.0.0", "nope"]
)
def test_an_address_that_can_never_be_a_nodes_is_refused(new):
    assert refused(new) == "never"


def test_an_address_in_another_network_is_left_to_a_person():
    assert refused("10.0.1.51") == "other-network"


@pytest.mark.parametrize(
    "store",
    [
        Store(node=[{"id": "node-b", "address": "10.0.0.51"}]),
        Store(meta={"peers": json.dumps({"node-b": "https://10.0.0.51:47471"})}),
        Store(host=[{"id": "linux:nas", "address": "10.0.0.51"}]),
        Store(network=[{"id": "lan", "gateway": "10.0.0.51"}]),
        Store(device=[{"id": "ap", "address": "10.0.0.51"}]),
        Store(guest=[{"id": "g", "ips": ["10.0.0.51"]}]),
        Store(workload=[{"id": "dns", "address": "10.0.0.51"}]),
        Store(vpn=[{"id": "vpn", "peers": [{"address": "10.0.0.51/32"}]}]),
        Store(integration=[{"id": "pve", "settings": {"url": "https://10.0.0.51:8006"}}]),
        Store(network_source=[{"id": "router", "address": "10.0.0.51"}]),
    ],
    ids=lambda s: next(iter(s.kinds)),
)
def test_an_address_the_fleet_knows_as_something_else_is_refused(store):
    assert refused("10.0.0.51", store) == "taken"


def test_the_gateway_and_dns_the_server_uses_are_refused():
    assert refused("10.0.0.1", gateway="10.0.0.1") == "taken"
    assert refused("10.0.0.2", dns=["10.0.0.2"]) == "taken"


def test_what_is_recorded_of_the_node_itself_does_not_stand_in_its_way():
    store = Store(
        node=[{"id": "node-vm", "address": "10.0.0.51", "host_id": "linux:vm"}],
        host=[{"id": "linux:vm", "address": "10.0.0.51"}],
        meta={"peers": json.dumps({"node-vm": "https://10.0.0.51:47471"})},
    )
    assert refused("10.0.0.51", store) == ""
