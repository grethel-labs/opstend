"""The health round: a published port asked from another computer (#1239)."""

import pytest

from opstend import diagnosis
from opstend.core.models import Host, NodeState, Platform, Resources
from opstend.deploy.spec import Exposure
from opstend.selfmanage import outside_view
from opstend.workloads.models import WorkloadState
from test_workload_health import watched_on_a, whoami


def published(app: str, port: int):
    w = whoami()
    w.id = w.name = app
    w.host_id, w.state = "linux:b", WorkloadState.RUNNING
    spec = w.services[0].ports[0]
    spec.exposure = Exposure.LAN
    w.host_ports = {f"{spec.container}/tcp": port}
    return w


def fleet(monkeypatch, *apps, closed=()):
    mine = whoami()
    mine.host_id = "linux:a"
    rt = watched_on_a(monkeypatch, mine)
    for host, address in (("linux:a", "10.0.0.1"), ("linux:b", "10.0.0.2")):
        made = Host(
            id=host, name=host[-1], platform=Platform.LINUX, address=address, capacity=Resources()
        )
        rt.store.put("host", host, made.model_dump(mode="json"))
    for w in apps:
        rt.store.put("workload", w.id, w.model_dump(mode="json"))
    monkeypatch.setattr(outside_view, "directly_connected", lambda _address: True)

    async def probe(_address, port):
        return port == int(rt.config.listen.web.rpartition(":")[2]) or port not in closed

    rt._observer = outside_view.Observer(probe)
    return rt


async def test_a_port_of_another_computer_is_asked_and_written_down(monkeypatch):
    rt = fleet(monkeypatch, published("shop", 8080))
    await rt._watch_workloads()
    (record,) = rt.store.list(outside_view.KIND)
    assert record == {
        "workload_id": "shop",
        "node_id": rt.config.node.id,
        "ports": {"10.0.0.2:8080": "open"},
    }
    await rt._watch_workloads()
    assert rt.store.list(outside_view.KIND) == [record]
    rt.store.put("node", "aaa", {"id": "aaa", "name": "aaa", "state": NodeState.HEALTHY})
    first = {**record, "node_id": "aaa"}
    rt.store.put(outside_view.KIND, "shop:aaa", first)
    await rt._watch_workloads()
    assert rt.store.list(outside_view.KIND) == [first], "one computer asking is enough"
    rt.store.delete(outside_view.KIND, "shop:aaa")
    await rt._watch_workloads()
    assert rt.store.list(outside_view.KIND) == [record], "that one is gone: asked again"
    rt.store.delete("workload", "shop")
    await rt._watch_workloads()
    assert rt.store.list(outside_view.KIND) == []


def seen_by_b(rt, app, state, port):
    """What another node wrote about an application of this node's own computer."""
    me = rt.config.node.id
    for node, health_ in ((me, NodeState.HEALTHY), ("other", NodeState.HEALTHY)):
        rt.store.put("node", node, {"id": node, "name": node, "state": health_})
    record = {"workload_id": app, "node_id": "other", "ports": {f"10.0.0.1:{port}": state}}
    rt.store.put(outside_view.KIND, f"{app}:other", record)


async def test_the_owner_warns_about_a_port_that_is_closed_from_outside(monkeypatch):
    rt = fleet(monkeypatch)
    seen_by_b(rt, "who", "closed", 8080)
    await rt._watch_workloads()
    service = rt.store.get("service", "wl-who")
    assert service["outside"] == {"10.0.0.1:8080": {"state": "closed", "by": ["other"]}}
    assert service["health"] == "warning"
    assert "does not answer at 10.0.0.1:8080 (checked from other)" in service["detail"]
    assert "firewall of a " in service["detail"]


async def test_a_computer_nothing_answers_on_is_one_incident(monkeypatch):
    rt = fleet(monkeypatch)
    second = whoami()
    second.id = second.name = "blog"
    second.host_id = "linux:a"
    rt.store.put("workload", "blog", second.model_dump(mode="json"))
    seen_by_b(rt, "who", "closed", 8080)
    seen_by_b(rt, "blog", "closed", 8081)
    await rt._watch_workloads()
    assert "does not answer at" not in (rt.store.get("service", "wl-who")["detail"] or "")
    (incident,) = rt._silent_hosts()
    assert incident.target == "host/linux:a" and "other" in incident.detail


def diagnosed(app, outside):
    service = {"id": f"wl-{app.id}", "name": app.name, "health": "ok", "outside": outside}
    return diagnosis.application(app.model_dump(mode="json"), services=[service])


def test_the_diagnosis_names_a_closed_way_in():
    found = diagnosed(
        published("shop", 8080), {"10.0.0.2:8080": {"state": "closed", "by": ["node-1"]}}
    )
    (cause,) = [c for c in found["causes"] if c["kind"] == "unreachable_outside"]
    assert "10.0.0.2:8080" in cause["text"] and "firewall" in cause["next_step"]
    assert not any("from outside its computer" in line for line in found["not_checked"])


@pytest.mark.parametrize(
    "outside, said",
    [
        ({}, "Whether shop answers from outside its computer was not checked."),
        (
            {"10.0.0.2:8080": {"state": "restricted", "by": ["node-1"]}},
            "10.0.0.2:8080 was not checked: only certain addresses may open it.",
        ),
    ],
)
def test_the_diagnosis_says_what_was_not_asked_from_outside(outside, said):
    found = diagnosed(published("shop", 8080), outside)
    assert said in found["not_checked"]
    assert not [c for c in found["causes"] if c["kind"] == "unreachable_outside"]


def test_udp_is_never_said_to_be_checked():
    w = published("dns", 53)
    w.services[0].ports[0].protocol = "udp"
    found = diagnosed(w, {})
    assert "Ports with UDP are not checked from outside." in found["not_checked"]


def test_the_diagnosis_says_why_a_machine_was_not_judged():
    found = diagnosed(
        published("shop", 8080), {"10.0.0.2:8080": {"state": "unsure", "by": ["node-1"]}}
    )
    assert (
        "10.0.0.2:8080 was not checked: a firewall of the virtualisation may stand before the "
        "machine, and OpsTend cannot tell who may open it." in found["not_checked"]
    )
    assert not found["causes"]


@pytest.mark.parametrize(("by", "said"), [(["pve"], True), (["pve", "other"], False)])
def test_the_diagnosis_says_when_only_the_machines_own_server_asked(by, said):
    w = published("shop", 8080)
    w.runtime, w.guest = "proxmox-vm", {"server": "pve", "address": "10.0.0.2"}
    found = diagnosed(w, {"10.0.0.2:8080": {"state": "open", "by": by}})
    line = (
        "10.0.0.2:8080 was asked only by the server its machine runs on; whether your network "
        "reaches it was not checked."
    )
    assert (line in found["not_checked"]) is said


MACHINE_PASSED = {"server": "pve", "forwarded": {"host": "linux:pve", "ports": [80]}}


@pytest.mark.parametrize(
    ("runtime", "egress", "guest", "forwarder"),
    [
        pytest.param("", "internet", None, False, id="Podman publishes it itself"),
        pytest.param("", "none", None, True, id="Podman without internet has a forwarder"),
        pytest.param("proxmox-lxc", "internet", None, True, id="a Proxmox container"),
        pytest.param("proxmox-vm", "internet", MACHINE_PASSED, True, id="passed on by Proxmox"),
        pytest.param("libvirt-vm", "internet", MACHINE_PASSED, True, id="passed on by libvirt"),
        pytest.param("proxmox-vm", "internet", {"server": "pve"}, False, id="its own address"),
        pytest.param("proxmox-vm", "none", {"server": "pve"}, True, id="forwarder in the machine"),
    ],
)
def test_the_diagnosis_says_where_only_a_forwarder_was_seen(runtime, egress, guest, forwarder):
    w = published("shop", 8080)
    w.runtime, w.guest = runtime, guest
    w.network.egress = egress
    found = diagnosed(w, {"10.0.0.2:8080": {"state": "open", "by": ["node-1"]}})
    line = (
        "10.0.0.2:8080: what answers there is the forwarder that passes the port on. Whether "
        "shop answers behind it could not be seen from outside."
    )
    assert (line in found["not_checked"]) is forwarder
