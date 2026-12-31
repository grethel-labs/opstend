"""A host that left the fleet and joins again may still hold what the public entry gave it
then; it is given its rules and forwards once more, also when there are none (#1271)."""

import json

import pytest

from opstend.entry import service
from opstend.entry.hostside import HostRules
from test_entry_service import CATALOG, EDGE, HOME, World, app, entry, host


def joined(world, *ids):
    for host_id in ids:
        world.store.put("node", host_id, {"id": host_id, "host_id": host_id})


async def gone(world):
    """A guarded application on HOME, whose host then leaves the fleet with it."""
    await world.publish()
    assert service.guarded(world.store)[HOME]
    world.store.delete("workload", "media")
    world.store.delete("publication", "pub-media-example-org")
    world.store.delete("host", HOME)
    await service.run(world.ctx, "entry.apply", {})


def given(world, where=HOME):
    return [HostRules.model_validate_json(data)
            for at, argv, data in world.hosts.calls
            if at == where and argv[-1] == "entry-apply"]  # fmt: skip


def back(world, node=True):
    world.store.put("host", HOME, host(HOME, "192.168.1.21"))
    if node:
        joined(world, HOME)
    world.hosts.calls.clear()


async def test_a_host_that_joins_again_is_given_empty_rules_once():
    world = World(entry(), app("media", HOME))
    await gone(world)
    assert not service.stale(world.store, CATALOG)
    back(world)
    assert service.stale(world.store, CATALOG)
    await service.run(world.ctx, "entry.apply", {})
    assert given(world) == [HostRules()]
    assert not service.stale(world.store, CATALOG)
    assert service.left(world.store) == {}


async def test_a_host_that_is_only_seen_and_not_joined_is_left_alone():
    world = World(entry(), app("media", HOME))
    await gone(world)
    back(world, node=False)
    assert not service.stale(world.store, CATALOG)
    assert service.left(world.store)


async def test_a_host_that_does_not_confirm_stays_noted_and_is_asked_again():
    world = World(entry(), app("media", HOME))
    await gone(world)
    back(world)
    world.hosts.refuse = "entry-apply"
    done = await service.run(world.ctx, "entry.apply", {})
    assert service.left(world.store) == {HOME: ["rules"]}
    assert HOME in done["open"]
    # The job's readback fails with its name, and it is proposed again as any other.
    with pytest.raises(service.EntryError, match=HOME.split(":")[1]):
        await service.verify(world.ctx, "entry.apply", {}, done)
    assert service.due(world.store, CATALOG)
    world.hosts.refuse = None
    world.hosts.calls.clear()
    await service.run(world.ctx, "entry.apply", {})
    assert given(world) == [HostRules()] and service.left(world.store) == {}


async def test_a_host_that_comes_back_in_use_is_given_its_rules_not_empty_ones():
    world = World(entry(), app("media", HOME))
    await gone(world)
    back(world)
    world.store.put("workload", "media", app("media", HOME))
    await world.publish()
    assert given(world) and all(rules.guards for rules in given(world))
    assert service.left(world.store) == {}


async def test_the_forwards_of_a_host_that_joins_again_are_emptied():
    world = World(entry(), app("media", HOME))
    await world.publish()
    world.store.set_meta(service.FORWARDED, json.dumps({HOME: [{"public_port": 2222}]}))
    world.store.delete("host", HOME)
    await service.run(world.ctx, "entry.apply", {})
    assert "forwards" in service.left(world.store)[HOME]
    back(world)
    await service.run(world.ctx, "entry.apply", {})
    sent = [data for at, argv, data in world.hosts.calls
            if at == HOME and argv[-1] == "entry-forward-apply"]  # fmt: skip
    assert len(sent) == 1 and json.loads(sent[0])["forwards"] == []


async def test_only_so_many_hosts_are_noted(monkeypatch):
    world = World(entry(), app("media", EDGE))
    monkeypatch.setattr(service, "LEFT_KEPT", 2)
    for name in ("a", "b", "c"):
        await service._note_left(world.ctx, f"linux:{name}", "rules")
    assert list(service.left(world.store)) == ["linux:b", "linux:c"]


async def test_a_note_left_beside_a_host_still_in_the_fleet_empties_nothing():
    """A stop between noting and forgetting can leave both."""
    world = World(entry(), app("media", HOME))
    await world.publish()
    joined(world, HOME)
    await service._note_left(world.ctx, HOME, "rules")
    world.hosts.calls.clear()
    await service.run(world.ctx, "entry.apply", {})
    assert given(world) and all(rules.guards for rules in given(world))
    # Removed after all: it is noted again, as what it holds is now newer than the note.
    world.store.delete("workload", "media")
    world.store.delete("publication", "pub-media-example-org")
    world.store.delete("host", HOME)
    await service.run(world.ctx, "entry.apply", {})
    assert service.left(world.store) == {HOME: ["rules"]}
