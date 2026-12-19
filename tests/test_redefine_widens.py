"""`redefine.widens`: what a newer version of an adapter may reach or do that the version in
use may not. Empty means a catalog entry may follow the newer version by itself
(`opstend.builder.follow`); every line is a reason for a person to decide."""

from typing import Any

import pytest

from opstend.workloads.catalog import Adapter
from opstend.workloads.redefine import widens


def adapter(**change: Any) -> Adapter:
    doc: dict[str, Any] = {
        "id": "notes",
        "name": "Notes",
        "version": "1.0.0",
        "description": "x",
        "services": [
            {
                "name": "web",
                "image": "ghcr.io/acme/notes:1.0.0",
                "ports": [{"container": 8080, "exposure": "internal"}],
            }
        ],
        "network": {"egress": "allowlist", "egress_hosts": ["a.example.org"]},
    }
    for key, value in change.items():
        if key.startswith("web_"):
            doc["services"][0][key[4:]] = value
        else:
            doc[key] = value
    return Adapter.model_validate(doc)


def test_the_same_adapter_widens_nothing():
    assert widens(adapter(), adapter(version="1.0.1")) == []


def test_reaching_the_internet_widens():
    assert widens(adapter(), adapter(network={"egress": "internet"})) == ["May reach the internet"]


def test_another_host_widens():
    new = adapter(
        network={"egress": "allowlist", "egress_hosts": ["a.example.org", "b.example.org"]}
    )
    assert widens(adapter(), new) == ["May also reach b.example.org"]


@pytest.mark.parametrize(
    "network",
    [
        {"egress": "none"},
        {"egress": "allowlist", "egress_hosts": []},
    ],
)
def test_reaching_less_widens_nothing(network):
    assert widens(adapter(), adapter(network=network)) == []


def test_from_the_internet_to_a_list_widens_nothing():
    assert widens(adapter(network={"egress": "internet"}), adapter()) == []


def test_the_local_network_widens():
    new = adapter(network={"egress": "allowlist", "egress_hosts": ["a.example.org"], "lan": True})
    assert widens(adapter(), new) == ["May reach devices in your local network"]


def test_a_new_port_outside_widens_but_an_internal_one_does_not():
    internal = adapter(web_ports=[{"container": 8080}, {"container": 9000}])
    assert widens(adapter(), internal) == []
    public = adapter(web_ports=[{"container": 8080}, {"container": 9000, "exposure": "public"}])
    lines = widens(adapter(), public)
    assert len(lines) == 1 and "9000" in lines[0]


def test_a_port_reachable_from_further_widens():
    lines = widens(adapter(), adapter(web_ports=[{"container": 8080, "exposure": "lan"}]))
    assert len(lines) == 1 and "8080" in lines[0]


def test_a_removed_port_or_service_widens_nothing():
    assert widens(adapter(), adapter(web_ports=[])) == []


def test_a_device_widens():
    new = adapter(devices=[{"kind": "gpu", "selector": "amd"}])
    assert widens(adapter(), new) == ["Asks for a device: gpu amd"]


def test_a_capability_widens():
    assert widens(adapter(), adapter(web_capabilities=["NET_BIND_SERVICE"])) == [
        "web gets the capability NET_BIND_SERVICE"
    ]


def test_containers_of_its_own_widen():
    assert widens(adapter(), adapter(web_nested_containers=True)) == [
        "web starts containers of its own"
    ]


def test_a_writable_image_widens():
    assert widens(adapter(), adapter(web_read_only=False)) == ["web may write to its own image"]


def test_filling_a_slot_of_the_fleet_widens():
    assert widens(adapter(), adapter(provides=["vulnerability-data"])) == [
        "Fills vulnerability-data for the whole fleet"
    ]


def test_using_a_slot_of_the_fleet_widens():
    assert widens(adapter(), adapter(uses=[{"slot": "vulnerability-data"}])) == [
        "Uses vulnerability-data of the fleet, with a key of its own"
    ]


def test_a_wider_key_for_a_used_slot_widens():
    old = adapter(uses=[{"slot": "ai-model"}])
    new = adapter(uses=[{"slot": "ai-model", "scope": "cloud"}])
    lines = widens(old, new)
    assert len(lines) == 1 and "cloud" in lines[0]
    assert widens(new, old) == []
