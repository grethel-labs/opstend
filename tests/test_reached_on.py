"""An application behind libvirt's NAT is reached at its server: every place that says
where an application is asks `Workload.reached_on` (#926)."""

from types import SimpleNamespace

import pytest

from opstend import actions, directory_dns, system_services, vulndata
from opstend.core.models import Host, Node, Platform
from opstend.core.store import Store
from opstend.entry import endpoint as endpoints
from opstend.workloads.models import Workload


def fleet(passed):
    store = Store(":memory:")
    for host_id, name, address in (
        ("linux:server", "server", "192.168.1.10"),
        ("linux:vm", "vm-mqtt", "192.168.122.50"),
    ):
        host = Host(id=host_id, name=name, platform=Platform.LINUX, address=address)
        store.put("host", host_id, host.model_dump(mode="json"))
    guest = {"forwarded": {"host": "linux:server", "ports": [1883], "way": "host"}}
    w = Workload(
        id="mqtt", name="mqtt", state="running", runtime="libvirt-vm", host_id="linux:vm",
        guest=guest if passed else {},
        services=[{"name": "broker", "image": "docker.io/library/eclipse-mosquitto:2",
                   "ports": [{"container": 1883, "exposure": "lan"}]}],
    )  # fmt: skip
    store.put("workload", w.id, w.model_dump(mode="json"))
    return store


def target(store):
    wanted = endpoints.Endpoint(kind="workload", workload="mqtt", service="broker", port=1883)
    found = endpoints.resolve(store, wanted)
    assert isinstance(found, endpoints.Resolved)
    return found.address, found.node_host


def test_a_publication_leads_to_the_server_that_passes_the_port_on():
    assert target(fleet(True)) == ("192.168.1.10", "linux:server")
    assert target(fleet(False)) == ("192.168.122.50", "linux:vm")


def test_the_name_in_the_directory_leads_to_the_server(monkeypatch):
    for passed, address in ((True, "192.168.1.10"), (False, "192.168.122.50")):
        rt = SimpleNamespace(store=fleet(passed))
        names, _ambiguous = directory_dns.wanted_names(rt)
        assert names["mqtt"] == address


@pytest.mark.parametrize("action", ["publication.withdraw", "publication.remove"])
@pytest.mark.parametrize("exposure", ["public", "lan"])
def test_taking_a_name_away_says_when_the_port_opens_again(action, exposure):
    store = fleet(True)
    doc = store.get("workload", "mqtt")
    doc["services"][0]["ports"][0].update(exposure=exposure, hostname="a.example.org")
    store.put("workload", "mqtt", doc)
    pub = {"workload_id": "mqtt", "port": 1883, "hostname": "a.example.org", "state": "live"}
    store.put("publication", "pub", pub)
    said = actions.descriptions(store)[action][1]({"publication": "pub"})
    again = "Port 1883 of server is then open again for everyone who reaches server."
    assert (again in said) is (exposure == "public")
    if exposure == "public":
        assert f". {again}" in said, "the sentence before it ends"
    # A second name for the same port keeps it closed.
    store.put("publication", "other", {**pub, "hostname": "b.example.org"})
    assert again not in actions.descriptions(store)[action][1]({"publication": "pub"})


@pytest.mark.parametrize(("passed", "address"), [(True, "192.168.1.10"), (False, "192.168.122.50")])
def test_opstend_reaches_the_application_at_the_server(passed, address):
    rt = SimpleNamespace(store=fleet(passed), adapters=dict)
    assert vulndata.reach(rt, "mqtt") == (address, 1883)


@pytest.mark.parametrize(("passed", "used"), [(True, True), (False, False)])
def test_an_address_of_the_server_counts_as_the_service_it_passes_on(passed, used):
    rt = SimpleNamespace(store=fleet(passed), adapters=dict)
    found = system_services._Fleet(rt).serving_at("192.168.1.10", 1883)
    assert bool(found) is used


@pytest.mark.parametrize("passed", [False, True])
def test_the_deployment_says_that_the_server_will_pass_the_ports_on(passed):
    store = fleet(passed)
    server = Node(id="node-a", name="server", address="192.168.1.10", host_id="linux:server")
    store.put("node", server.id, server.model_dump(mode="json"))
    doc = store.get("workload", "mqtt")
    doc["guest"] = {**(doc.get("guest") or {}), "server": "node-a"}
    store.put("workload", "mqtt", doc)
    effect = actions.descriptions(store)["workload.deploy"][1]
    said = effect({"workload": "mqtt", "host": "linux:vm"})
    sentence = "From now on server passes these TCP ports on to mqtt, for everyone who reaches server: 1883."
    assert (sentence in said) is not passed
    assert ("firewalld or ufw" in said) is not passed
    assert ("vm-mqtt. From now on" in said) is not passed
