"""While an application changes its runtime, a port meant for the public entry is kept
to it at the place it leaves and at the place it goes to."""

import pytest

from opstend.adapters.runner import Result
from opstend.entry import service
from opstend.workloads import comeback
from test_entry_service import EDGE, HOME, World, app
from test_entry_vm_beside import VM, VM_ADDRESS, in_a_vm, world

HOME_ADDRESS = "192.168.1.21"


def moving(w: World, before: dict, after: dict) -> None:
    mark = comeback.Mark(
        id="media", host_id=before["host_id"], before=before, after=after, was_running=True,
        runtime_change=True,
    )  # fmt: skip
    w.store.put(comeback.RUNTIME, "media", mark.model_dump(mode="json"))


def guards(w, host):
    rules = w.desired().rules.get(host)
    return {(g.address, g.port): set(g.sources) for g in (rules.guards if rules else [])}


async def published_at_home() -> World:
    w = world()
    w.store.put("workload", "media", app("media", HOME))
    await w.publish()
    return w


async def test_both_places_are_kept_on_the_way_into_a_machine():
    w = await published_at_home()
    old = guards(w, HOME)
    moving(w, app("media", HOME), in_a_vm())
    assert old and guards(w, HOME) == old
    assert set(guards(w, VM)) == {(VM_ADDRESS, 80)}
    assert "192.168.1.20" in guards(w, VM)[(VM_ADDRESS, 80)]


async def test_both_places_are_kept_on_the_way_back():
    w = world()
    await w.publish()
    moving(w, in_a_vm(), app("media", HOME))
    assert set(guards(w, HOME)) == {(HOME_ADDRESS, 80)}
    assert set(guards(w, VM)) == {(VM_ADDRESS, 80)}


async def test_the_entry_beside_the_old_place_is_admitted_at_the_new_one():
    w = world()
    w.store.put("workload", "media", app("media", EDGE))
    await w.publish()
    moving(w, app("media", EDGE), in_a_vm())
    assert "192.168.1.20" in guards(w, VM)[(VM_ADDRESS, 80)]


async def test_nothing_is_kept_at_a_second_place_once_the_change_is_over():
    w = await published_at_home()
    moving(w, app("media", HOME), in_a_vm())
    w.store.delete(comeback.RUNTIME, "media")
    assert guards(w, VM) == {}


async def test_the_server_has_its_address_toward_the_new_machine_looked_up():
    w = await published_at_home()
    moving(w, app("media", HOME), in_a_vm())
    await service.look_up_seen_from(w.ctx)
    assert "10.9.0.1" in guards(w, VM)[(VM_ADDRESS, 80)]


async def test_a_server_that_passes_the_port_on_is_let_in_to_the_machine():
    w = world()
    w.store.put("node", "node-home", {"id": "node-home", "host_id": HOME})
    doc = in_a_vm("node-home")
    doc["guest"]["forwarded"] = {"host": HOME, "ports": [80]}
    w.store.put("workload", "media", doc)
    w.store.put("node", "node-edge", {"id": "node-edge", "host_id": EDGE})
    await w.publish()
    # Its forwarder reaches the machine; what reaches the server's port is the entry only.
    assert "10.9.0.1" in guards(w, VM)[(VM_ADDRESS, 80)]
    assert guards(w, HOME)[(HOME_ADDRESS, 80)] >= {"192.168.1.20"}


async def test_the_ports_are_kept_and_read_back_before_the_new_place_starts():
    w = await published_at_home()
    moving(w, app("media", HOME), in_a_vm())
    asked = []
    run = w.hosts.run

    async def shows(argv, **kw):
        asked.append(argv[:2])
        if argv[:2] == ["nft", "list"]:
            lines = "\n".join(
                f"ip daddr {a} tcp dport 80 ct state new drop" for a in (VM_ADDRESS, HOME_ADDRESS)
            )
            return Result(argv, 0, lines, "")
        return await run(argv, **kw)

    w.hosts.run = shows
    await service.keep_while_moving(w.ctx, "media")
    assert ["nft", "list"] in asked


async def test_a_rule_that_cannot_be_read_back_stops_the_move():
    w = await published_at_home()
    moving(w, app("media", HOME), in_a_vm())
    run = w.hosts.run

    async def empty(argv, **kw):
        if argv[:2] == ["nft", "list"]:
            return Result(argv, 0, "", "")
        return await run(argv, **kw)

    w.hosts.run = empty
    with pytest.raises(service.EntryError):
        await service.keep_while_moving(w.ctx, "media")


async def test_nothing_is_asked_for_an_application_that_is_not_published():
    w = world()
    moving(w, app("media", HOME), in_a_vm())
    asked = []

    async def run(argv, **kw):
        asked.append(argv)

    w.hosts.run = run
    await service.keep_while_moving(w.ctx, "media")
    assert asked == []
