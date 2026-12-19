from test_move import workload

from opstend.workloads import relocate_offers as offers

PVE = {"linux:a": {"platform": "linux", "facts": {"proxmox": {"version": "9"}}}}
READY = {"linux:a": {"proxmox-lxc": ""}}


def two():
    data = workload()
    free = workload(id="web", name="Web")
    free.services[0].volumes = []
    return [data, free]


def test_stateless_applications_are_proposed_first():
    found = offers.offers(two(), PVE, {}, READY)
    assert [o["workload"] for o in found] == ["web", "mqtt"]
    assert found[0]["stateless"] and not found[1]["stateless"]


def test_a_declined_proposal_is_not_made_again():
    found = offers.offers(two(), PVE, {"web": {"declined": True}}, READY)
    assert [o["workload"] for o in found] == ["mqtt"]


def test_nothing_is_proposed_where_the_runtime_is_not_offered_or_not_proxmox():
    assert offers.offers(two(), PVE, {}, {"linux:a": {"proxmox-lxc": "firewall off"}}) == []
    assert offers.offers(two(), {"linux:a": {"platform": "linux"}}, {}, READY) == []
    assert offers.offers(two(), PVE, {}, {}) == []


def test_applications_in_a_guest_already_are_not_proposed():
    w = two()
    w[0].runtime = "proxmox-lxc"
    assert [o["workload"] for o in offers.offers(w, PVE, {}, READY)] == ["web"]
