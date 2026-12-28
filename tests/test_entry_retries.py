"""What an approved job went on without is set by the background once it can be."""

import json

from opstend.entry import service
from test_entry_away import OTHER_APP, away
from test_entry_service import CATALOG, EDGE, HOME, World, app, entry


async def left_open():
    """A publication that went on while `home` did not take its rules."""
    world = World(entry(), app("media", HOME), app("other", EDGE))
    await world.publish()
    record = service.applied(world.store)
    record["hosts"][HOME] = ""  # given something it did not confirm
    world.store.set_meta(service.APPLIED, json.dumps(record))
    back = away(world, HOME)
    await world.publish(**OTHER_APP)
    return world, back


async def test_a_server_that_is_back_gets_its_rules_without_another_job():
    world, back = await left_open()
    back()
    await service.retract(world.ctx)
    assert not service.stale(world.store, CATALOG)
    world.hosts.calls.clear()
    await service.retract(world.ctx)
    assert not world.hosts.calls, "nothing is left to ask for"


async def test_a_server_that_stays_away_is_asked_less_and_less(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(service, "_clock", lambda: now[0])
    world, _ = await left_open()
    await service.retract(world.ctx)
    world.hosts.calls.clear()
    await service.retract(world.ctx)
    assert not world.hosts.calls, "not before the pause is over"
    now[0] = service.RETRY_FIRST + 1
    await service.retract(world.ctx)
    assert world.hosts.calls
    assert service.stale(world.store, CATALOG)


async def test_what_no_job_left_open_waits_for_its_approval():
    world = World(entry(), app("media", HOME))
    await world.publish()
    record = service.applied(world.store)
    record["hosts"][HOME] = ""
    world.store.set_meta(service.APPLIED, json.dumps(record))
    world.hosts.calls.clear()
    await service.retract(world.ctx)
    assert not world.hosts.calls
    assert service.stale(world.store, CATALOG)


async def test_a_load_that_changes_nothing_keeps_what_was_confirmed():
    world = World(entry(), app("media", HOME))
    await world.publish()
    result = await service.run(world.ctx, "entry.apply", {})
    assert service.applied(world.store)["configs"], "what the entry confirmed is kept"
    assert await service.verify(world.ctx, "entry.apply", {}, result)
