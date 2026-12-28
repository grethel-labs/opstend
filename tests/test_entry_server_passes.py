"""A virtual machine's server may pass an application's ports on (a machine an application
was moved into). What is kept for the entry in the machine is kept for it there too."""

import json

import pytest

from opstend import actions
from opstend.adapters.runner import Result
from opstend.entry import forward, service
from opstend.workloads.models import Workload
from test_entry_service import EDGE
from test_entry_vm_beside import VM, VM_ADDRESS, in_a_vm, world

SERVER = "192.168.1.20"


def passing(w, ports=(80,)):
    doc = in_a_vm()
    doc["guest"]["forwarded"] = {"host": EDGE, "ports": list(ports)}
    w.store.put("workload", "media", doc)


def guards(w, host):
    rules = w.desired().rules.get(host)
    return {(g.address, g.port): set(g.sources) for g in (rules.guards if rules else [])}


async def test_the_server_that_passes_a_port_on_keeps_it_to_the_same_sources():
    w = world()
    passing(w)
    await w.publish()
    ((key, inside),) = guards(w, VM).items()
    assert key == (VM_ADDRESS, key[1])
    assert guards(w, EDGE) == {(SERVER, key[1]): inside}


async def test_a_server_that_passes_nothing_on_gets_no_guard():
    w = world()
    await w.publish()
    assert guards(w, EDGE) == {}


async def test_a_port_that_is_not_published_is_passed_on_as_before():
    w = world()
    passing(w, ports=(81,))
    await w.publish()
    assert guards(w, EDGE) == {}


async def test_after_the_publication_is_withdrawn_the_port_is_open_as_before():
    w = world()
    passing(w)
    await w.publish()
    assert guards(w, EDGE)
    await service.run(w.ctx, "publication.withdraw", {"publication": "pub-media-example-org"})
    assert guards(w, EDGE) == {}


async def test_a_forwarded_tcp_port_is_kept_on_the_server_too():
    w = world()
    passing(w)
    w.store.put(
        "node", "node-edge", {"id": "node-edge", "host_id": EDGE, "features": [forward.FEATURE]}
    )
    doc = service.document(
        w.store, Workload.model_validate(w.store.get("workload", "media")), service="web",
        port=80, hostname="media.example.org", access=["10.0.0.0/8"], certificate="acme",
        max_upload_mb=1, user="anna", protocol="tcp", public_port=2300,
    )  # fmt: skip
    await service.run(w.ctx, "publication.publish", {"publication": doc["id"], "document": doc})
    assert set(guards(w, EDGE)) == {(SERVER, port) for _, port in guards(w, VM)}
    assert guards(w, VM)


async def test_one_published_before_is_kept_closed_without_a_job():
    w = world()
    await w.publish()  # as it was before the server's port was kept: nothing for it there
    assert EDGE not in service.guarded(w.store)
    passing(w)
    await service.keep_server_guards(w.ctx)
    ((guard,),) = (service.guarded(w.store)[EDGE],)
    assert (guard.address, guard.port) == (SERVER, 80) and guard.sources


async def test_nothing_is_loaded_where_nothing_is_missing():
    w = world()
    passing(w)
    await w.publish()
    asked = []
    run = w.hosts.run

    async def watched(argv, **kw):
        asked.append(argv)
        return await run(argv, **kw)

    w.hosts.run = watched
    await service.keep_server_guards(w.ctx)
    assert asked == []


async def test_the_guard_is_at_the_address_the_server_listens_on_for_it():
    w = world()
    passing(w)
    doc = w.store.get("workload", "media")
    w.store.put("workload", "media", {**doc, "address": "192.168.1.90/24"})
    await w.publish()
    assert [address for address, _ in guards(w, EDGE)] == ["192.168.1.90"]


async def test_it_stays_kept_while_the_application_is_set_up_again():
    w = world()
    passing(w)
    await w.publish()
    before = guards(w, EDGE)
    doc = w.store.get("workload", "media")
    w.store.put("workload", "media", {**doc, "state": "deploying"})
    assert before and guards(w, EDGE) == before


async def test_a_source_that_is_no_longer_meant_goes_without_a_job():
    w = world()
    passing(w)
    await w.publish()
    ((guard,),) = (service.guarded(w.store)[EDGE],)
    stale = guard.model_copy(update={"sources": (*guard.sources, "192.168.1.99")})
    w.store.set_meta(service.GUARDED, json.dumps({EDGE: [stale.model_dump(mode="json")]}))
    await service.keep_server_guards(w.ctx)
    assert service.guarded(w.store)[EDGE] == [guard]


async def test_nothing_is_published_where_the_servers_port_cannot_be_kept():
    w = world()
    passing(w)
    run = w.hosts.run

    async def refuse(argv, **kw):
        if argv[-1] == "entry-apply" and f'"{SERVER}"' in str(kw.get("input_data")):
            return Result(argv, 1, "", "nft said no")
        return await run(argv, **kw)

    w.hosts.run = refuse
    with pytest.raises(service.EntryError, match="nft said no"):
        await w.publish()


async def test_the_withdrawal_names_the_servers_port_as_well():
    w = world()
    passing(w)
    await w.publish()
    said = actions._reopens(w.store, "pub-media-example-org", "Withdraw")
    assert said.count("is then open again") == 2
