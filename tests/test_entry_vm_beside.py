"""An entry beside a virtual machine's server reaches it from another address of the server."""

import json

from opstend.adapters.runner import Result
from opstend.entry import forward, service
from opstend.entry.forward import Forward, Forwards
from opstend.workloads.models import Workload
from test_entry_service import EDGE, HOME, World, app, entry

VM = "linux:vm-media"
VM_ADDRESS = "10.9.0.5"


def in_a_vm(server: str = "node-edge") -> dict:
    doc = app("media", VM)
    guest = {"kind": "proxmox-vm", "server": server, "host": VM, "address": VM_ADDRESS}
    return {**doc, "runtime": "proxmox-vm", "guest": guest}


def world(*, server_has="10.9.0.1", comes_from="10.9.0.1") -> World:
    w = World(
        entry(), in_a_vm(), hosts=((EDGE, "192.168.1.20"), (HOME, "192.168.1.21"), (VM, VM_ADDRESS))
    )
    w.store.put("node", "node-edge", {"id": "node-edge", "host_id": EDGE})
    w.ip = {"own": server_has, "source": comes_from, "silent": False}
    plain = w.hosts.run

    async def run(argv, **kw):
        if argv[-1] == "entry-forward-apply":
            given = Forwards.model_validate_json(kw["input_data"]).forwards
            table = [f.applied() for f in sorted(given, key=Forward.key)]
            return Result(argv, 0, json.dumps({"forwards": table}), "")
        if argv[0] != "ip":
            return await plain(argv, **kw)
        if w.ip["silent"]:
            raise ConnectionError("no answer")
        if "route" in argv:
            said = [{"dst": VM_ADDRESS, "prefsrc": w.ip["source"]}]
        else:
            said = [{"addr_info": [{"local": "192.168.1.20"}, {"local": w.ip["own"]}]}]
        return Result(argv, 0, json.dumps(said), "")

    w.hosts.run = run
    return w


def admitted(w: World) -> set[str]:
    (guard,) = w.desired().rules[VM].guards
    return set(guard.sources)


async def test_the_guard_admits_the_address_the_server_has_toward_its_machine():
    w = world()
    await w.publish()
    assert admitted(w) == {"192.168.1.20", "10.9.0.1"}


async def test_an_address_that_is_not_the_servers_own_is_not_admitted():
    w = world(comes_from="10.9.0.99")
    await w.publish()
    assert admitted(w) == {"192.168.1.20"}


async def test_an_entry_elsewhere_adds_nothing():
    w = world()
    w.store.put("node", "node-edge", {"id": "node-edge", "host_id": HOME})
    await w.publish()
    assert admitted(w) == {"192.168.1.20"}


async def test_the_guard_follows_a_new_address_and_keeps_it_while_the_server_is_silent():
    w = world()
    await w.publish()
    w.ip.update(own="10.9.0.2", source="10.9.0.2")
    await service.run(w.ctx, "entry.apply", {})
    assert admitted(w) == {"192.168.1.20", "10.9.0.2"}
    w.ip["silent"] = True
    await service.look_up_seen_from(w.ctx)
    assert admitted(w) == {"192.168.1.20", "10.9.0.2"}


async def test_a_tcp_port_forwarded_from_the_server_admits_that_address_too():
    w = world()
    w.store.put(
        "node", "node-edge", {"id": "node-edge", "host_id": EDGE, "features": [forward.FEATURE]}
    )
    doc = service.document(
        w.store,
        Workload.model_validate(w.store.get("workload", "media")),
        service="web",
        port=80,
        hostname="media.example.org",
        access=["10.0.0.0/8"],
        certificate="acme",
        max_upload_mb=1,
        user="anna",
        protocol="tcp",
        public_port=2300,
    )
    await service.run(w.ctx, "publication.publish", {"publication": doc["id"], "document": doc})
    assert admitted(w) == {"192.168.1.20", "10.9.0.1"}
