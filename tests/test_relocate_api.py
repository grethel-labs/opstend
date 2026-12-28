"""The API for moving applications between runtimes and for taking guests in (demo system)."""

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.workloads import relocate_job
from opstend.workloads.models import Workload
from settings_jobs import settled


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def test_the_overview_has_the_hold_time_and_no_old_copies(client):
    found = client.get("/api/relocation").json()
    assert found["hold_days"] == 14 and found["kept"] == []
    assert isinstance(found["offers"], list)


def test_the_hold_time_is_set_and_bounded(client):
    settled(client, client.put("/api/relocation/settings", json={"hold_days": 0}))
    assert client.get("/api/relocation").json()["hold_days"] == 0
    assert client.put("/api/relocation/settings", json={"hold_days": 366}).status_code == 422
    assert client.put("/api/relocation/settings", json={"hold_days": -1}).status_code == 422


def test_a_declined_proposal_is_remembered(client):
    w = client.rt.store.list("workload")[0]["id"]
    assert client.post(f"/api/workloads/{w}/relocate/decline", json={}).json()["declined"]
    assert w in client.get("/api/relocation").json()["declined"]
    client.post(f"/api/workloads/{w}/relocate/decline", json={"declined": False})
    assert w not in client.get("/api/relocation").json()["declined"]


def test_nothing_is_moved_without_a_preview_that_a_person_approves(client):
    w = client.rt.store.list("workload")[0]["id"]
    options = client.get(f"/api/workloads/{w}/relocate").json()
    assert {r["runtime"] for r in options["runtimes"]} >= {"podman", "proxmox-lxc"}
    here = next(r for r in options["runtimes"] if r["current"])
    assert here["reason"], "it runs this way already"
    refused = client.post(f"/api/workloads/{w}/relocate", json={"runtime": "podman"})
    assert refused.status_code == 409
    assert client.post(f"/api/workloads/{w}/relocate", json={"runtime": "nope"}).status_code == 409


def test_there_is_no_way_back_without_an_old_copy(client):
    w = client.rt.store.list("workload")[0]["id"]
    assert client.post(f"/api/workloads/{w}/relocate/back").status_code == 409
    assert client.post(f"/api/workloads/{w}/relocate/clean").status_code == 409


def test_guests_that_can_be_taken_in_are_listed(client):
    found = client.get("/api/adoptable-guests").json()["guests"]
    assert all({"guest", "ways", "fits"} <= set(g) for g in found)


# -- into a virtual machine with a port others use (#921) ---------------------

NOT_YET = "that port would stop answering"


def _app(**port):
    return Workload.model_validate(
        {
            "id": "mqtt",
            "name": "MQTT",
            "state": "running",
            "host_id": "linux:a",
            "services": [
                {
                    "name": "broker",
                    "image": "docker.io/library/eclipse-mosquitto:2",
                    "ports": [{"container": 1883, **port}] if port else [],
                }
            ],
        }
    )


@pytest.mark.parametrize(
    ("runtime", "port", "published", "egress", "refused"),
    [
        # The host of a virtual machine passes these on (#921, #926).
        ("proxmox-vm", {"exposure": "lan"}, False, "none", False),
        ("proxmox-vm", {"exposure": "public"}, False, "none", False),
        # What it does not pass on, and what has not been seen to work, stays refused.
        ("proxmox-vm", {"exposure": "lan"}, False, "internet", True),
        ("proxmox-vm", {"exposure": "lan", "protocol": "udp"}, False, "none", True),
        ("proxmox-vm", {"exposure": "internal"}, True, "none", True),
        # Published: its ports are kept to the entry on the way (test_entry_moving.py).
        ("proxmox-vm", {"exposure": "lan"}, True, "none", False),
        ("proxmox-vm", {"exposure": "public"}, True, "none", False),
        ("libvirt-vm", {"exposure": "lan"}, False, "none", False),
        ("libvirt-vm", {"exposure": "public"}, False, "none", False),
        # A libvirt server listens itself, so internet access costs no port there.
        ("libvirt-vm", {"exposure": "lan"}, False, "internet", False),
        ("libvirt-vm", {"exposure": "lan", "protocol": "udp"}, False, "none", True),
        ("libvirt-vm", {"exposure": "lan"}, True, "none", True),
        ("libvirt-vm", {"exposure": "internal"}, True, "none", True),
        ("libvirt-vm", {"exposure": "internal"}, False, "none", False),
        ("proxmox-vm", {}, False, "none", False),
    ],
)
def test_a_move_into_a_vm_is_refused_while_a_port_would_stop_answering(
    runtime, port, published, egress, refused
):
    w = _app(**port)
    w.network.egress = egress
    store = Store(":memory:")
    if published:
        store.put("publication", "p", {"id": "p", "workload_id": "mqtt"})
    why = relocate_job.refusal(w, runtime, {runtime: ""}, None, store)
    assert (NOT_YET in why) is refused


@pytest.mark.parametrize(
    "stored",
    [
        {"service_id": "wl-mqtt", "port": 1883},
        {"endpoint": {"kind": "workload", "workload": "mqtt", "service": "broker", "port": 1883}},
    ],
    ids=["from before endpoints", "with an endpoint"],
)
def test_a_publication_counts_however_it_was_stored(stored):
    store = Store(":memory:")
    store.put("publication", "p", {"id": "p", **stored})
    why = relocate_job.refusal(_app(), "libvirt-vm", {"libvirt-vm": ""}, None, store)
    assert NOT_YET in why


def test_a_proxmox_container_takes_the_port_along():
    w = _app(exposure="lan")
    assert relocate_job.refusal(w, "proxmox-lxc", {}, None, Store(":memory:")) == ""


def test_the_offer_and_the_request_say_so_before_anybody_approves(client):
    rt = client.rt
    doc = next(
        d for d in rt.store.list("workload") if d["state"] == "running" and not d.get("guest")
    )
    doc["services"][0]["ports"] = [{"container": 80, "exposure": "lan", "protocol": "udp"}]
    rt.store.put("workload", doc["id"], doc)
    host = rt.store.get("host", doc["host_id"])
    host["facts"] = {**(host.get("facts") or {}), "libvirt": True, "kvm": True}
    rt.store.put("host", host["id"], host)
    options = client.get(f"/api/workloads/{doc['id']}/relocate").json()
    found = next(r for r in options["runtimes"] if r["runtime"] == "libvirt-vm")
    assert NOT_YET in found["reason"] and found["preview"] is None
    refused = client.post(f"/api/workloads/{doc['id']}/relocate", json={"runtime": "libvirt-vm"})
    assert refused.status_code == 409 and NOT_YET in refused.json()["detail"]


def test_an_own_address_does_not_move_into_a_libvirt_machine():
    w = _app(exposure="lan").model_copy(update={"address": "10.0.0.60/24"})
    why = relocate_job.refusal(w, "libvirt-vm", {"libvirt-vm": ""}, None, Store(":memory:"))
    assert NOT_YET in why


@pytest.mark.parametrize("runtime", ["libvirt-vm", "proxmox-vm"])
@pytest.mark.parametrize(
    "other",
    [
        {"connections": [{"to_workload": "mqtt", "to_service": "broker", "port": 1883}]},
        {
            "wiring": [
                {
                    "slot": "model", "url": "http://10.0.0.1:1883", "provider": "mqtt",
                    "address": "10.0.0.1", "port": 1883, "key_name": "k", "secret_id": "s",
                }
            ]
        },
    ],
    ids=["a direct path", "used as a service"],
)  # fmt: skip
def test_a_move_into_a_vm_is_refused_while_another_application_reaches_it(runtime, other):
    w = _app()
    store = Store(":memory:")
    store.put("workload", "user", {**_app().model_dump(mode="json"), "id": "user", **other})
    why = relocate_job.refusal(w, runtime, {runtime: ""}, None, store)
    assert "other applications" in why


@pytest.mark.parametrize("runtime", ["libvirt-vm", "proxmox-vm"])
def test_where_a_published_application_moves(runtime):
    """Into a Proxmox machine its ports are kept along (#945); into libvirt, and out of
    a machine of its own, not yet."""
    store = Store(":memory:")
    store.put("publication", "p", {"id": "p", "workload_id": "mqtt"})
    into = relocate_job.refusal(_app(exposure="public"), runtime, {runtime: ""}, None, store)
    assert (NOT_YET in into) is (runtime == "libvirt-vm")
    inside = _app(exposure="public").model_copy(
        update={"runtime": runtime, "guest": {"server": "node-a"}}
    )
    assert relocate_job.refusal(inside, "podman", {"podman": ""}, None, store)
