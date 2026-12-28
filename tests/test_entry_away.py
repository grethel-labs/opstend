"""#1043: a server that is away stops only what needs a rule there."""

import json

import pytest

from opstend.entry import service
from test_entry_service import CATALOG, EDGE, HOME, World, app, entry, two_entries


def away(world: World, gone: str):
    plain = world.hosts.run

    async def run(argv, **kw):
        if world.hosts.host == gone:
            raise ConnectionError("no route to host")
        return await plain(argv, **kw)

    world.hosts.run = run

    def back() -> None:
        world.hosts.run = plain

    return back


OTHER_APP = {"workload_id": "other", "hostname": "other.example.org"}


async def test_publishing_goes_on_while_the_server_of_another_application_is_away():
    world = World(entry(), app("media", HOME), app("other", EDGE))
    await world.publish()
    assert world.desired().rules[HOME].guards, "it has a rule there"
    away(world, HOME)
    result = (await world.publish(**OTHER_APP))["result"]
    assert world.stored("pub-other-example-org")["state"] == "live"
    assert "note" not in result, "that server has what it confirmed, nothing moved there"


async def test_a_rule_still_open_on_the_server_that_is_away_stays_noted_and_is_named():
    world = World(entry(), app("media", HOME), app("other", EDGE))
    await world.publish()
    record = service.applied(world.store)
    record["hosts"][HOME] = ""  # given something it did not confirm
    world.store.set_meta(service.APPLIED, json.dumps(record))
    back = away(world, HOME)
    result = (await world.publish(**OTHER_APP))["result"]
    assert result["note"] == (
        "The rules for public access are not yet set on home; OpsTend keeps trying "
        "until they are confirmed."
    )
    assert service.stale(world.store, CATALOG), "noted as open"
    back()
    await service.run(world.ctx, "entry.apply", {})
    assert not service.stale(world.store, CATALOG)


async def test_publishing_fails_while_its_own_server_does_not_take_the_guard():
    world = World(entry(), app("media", HOME))
    away(world, HOME)
    with pytest.raises(service.EntryError, match="firewall of linux:home"):
        await world.publish()
    assert world.stored() is None
    assert "media.example.org" not in world.hosts.serving, "never served with the port open"


async def test_changing_who_may_open_a_name_goes_on_while_another_server_is_away():
    world = World(entry(), app("media", HOME), app("other", EDGE))
    await world.publish()
    await world.publish(**OTHER_APP)
    away(world, HOME)
    await service.run(
        world.ctx,
        "publication.access",
        {"publication": "pub-other-example-org", "access": ["10.0.0.0/8"]},
    )
    assert world.stored("pub-other-example-org")["access"] == ["10.0.0.0/8"]


async def test_an_entry_server_that_is_away_still_stops_publishing():
    world = two_entries()
    away(world, "linux:far")
    with pytest.raises(service.EntryError):
        await world.publish()
    assert world.stored() is None


async def whole_job(world: World, action: str, p: dict) -> bool:
    """The step as the job does it: carried out, then read back."""
    result = await service.run(world.ctx, action, p)
    return await service.verify(world.ctx, action, p, result)


async def test_the_read_back_of_an_access_change_ignores_a_server_it_needs_nothing_of():
    world = World(entry(), app("media", HOME), app("other", EDGE))
    await world.publish()
    await world.publish(**OTHER_APP)
    record = service.applied(world.store)
    record["hosts"][HOME] = ""  # something still open there
    world.store.set_meta(service.APPLIED, json.dumps(record))
    away(world, HOME)
    change = {"publication": "pub-other-example-org", "access": ["10.0.0.0/8"]}
    assert await whole_job(world, "publication.access", change)
    assert service.stale(world.store, CATALOG), "and it stays noted"


async def test_loading_the_entry_says_what_is_not_confirmed():
    world = World(entry(), app("media", HOME))
    await world.publish()
    assert await whole_job(world, "entry.apply", {})
    record = service.applied(world.store)
    record["hosts"][HOME] = ""
    world.store.set_meta(service.APPLIED, json.dumps(record))
    with pytest.raises(service.EntryError, match="on home"):
        await service.verify(world.ctx, "entry.apply", {}, {})
