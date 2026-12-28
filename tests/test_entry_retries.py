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
    asked, refused = [], world.hosts.run

    async def run(argv, **kw):
        asked.append(world.hosts.host)
        return await refused(argv, **kw)

    world.hosts.run = run
    await service.retract(world.ctx)
    assert asked
    asked.clear()
    await service.retract(world.ctx)
    assert not asked, "not before the pause is over"
    now[0] = service.RETRY_FIRST + 1
    await service.retract(world.ctx)
    assert asked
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


async def test_the_background_touches_nothing_but_what_was_noted():
    world, back = await left_open()
    back()
    record = service.applied(world.store)
    record["hosts"][EDGE] = "before an upgrade of OpsTend"  # no job left this open
    world.store.set_meta(service.APPLIED, json.dumps(record))
    # A newer OpsTend would also load the entry with something else: not by itself.
    record["configs"]["entry"] = "as an older OpsTend wrote it"
    world.store.set_meta(service.APPLIED, json.dumps(record))
    world.hosts.calls.clear()
    await service.retract(world.ctx)
    now = service.applied(world.store)
    assert now["hosts"][HOME], "the noted server has its rules"
    assert now["hosts"][EDGE] == "before an upgrade of OpsTend"
    assert now["configs"]["entry"] == "as an older OpsTend wrote it"
    assert {host for host, _, _ in world.hosts.calls} == {HOME}


async def test_no_job_is_proposed_for_what_the_background_sets():
    world, _ = await left_open()
    assert service.stale(world.store, CATALOG)
    assert not service.due(world.store, CATALOG)


async def test_a_job_is_proposed_as_soon_as_something_else_is_out_of_date_too():
    world, _ = await left_open()
    record = service.applied(world.store)
    record["hosts"][EDGE] = "before an upgrade of OpsTend"
    world.store.set_meta(service.APPLIED, json.dumps(record))
    assert service.due(world.store, CATALOG)
