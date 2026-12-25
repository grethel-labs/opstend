"""What OpsTend holds of the password manager: in memory only, found by address or field."""

# ruff: noqa: F811 - the fixtures imported from other tests are used as arguments

import asyncio
import json

import pytest

from appbao import AppBao
from opstend.subscriptions import services, vault
from opstend.subscriptions.vault import setup, snapshot
from test_openbao import managed, rt  # noqa: F401 - the fixture
from vaultfake import (
    ANNA,
    CLIENT_ID,
    CLIENT_SECRET,
    OTHER_ORG,
    PASSWORD,
    SECRETS,
    contents,
    item,
    with_vaultwarden,
)


@pytest.fixture
def bao(monkeypatch):
    import httpx

    from opstend import openbao, secretstore

    fake = AppBao()
    monkeypatch.setattr(openbao, "TRANSPORT", httpx.MockTransport(fake))
    secretstore._clients.clear()
    secretstore._synced.clear()
    return fake


@pytest.fixture
async def fleet(rt, bao):
    await managed(rt)
    run = with_vaultwarden(rt)
    await setup.connect(rt, "OpsTend", CLIENT_ID, CLIENT_SECRET, PASSWORD, "ada")
    return rt, run


NETFLIX = services.load()["netflix"]
SPOTIFY = services.load()["spotify"]


async def test_found_by_the_address_it_signs_in_at(fleet):
    rt, _run = fleet
    assert await vault.find(rt, "household", NETFLIX) == {
        "username": "made-up-value-user-1", "password": "made-up-value-pass-1"}  # fmt: skip
    assert await vault.find(rt, "household", SPOTIFY) is None
    assert await vault.find(rt, "person:nobody", NETFLIX) is None


async def test_the_field_opstend_wins_over_the_address(fleet):
    rt, run = fleet
    run.data = contents(
        item(1, uris=("open.spotify.com",)),
        item(2, uris=("https://intranet.lab.test",), fields={"opstend": "spotify"}),
        item(3, fields={"opstend": "spotify"}, collection=ANNA),
    )
    await vault.sync(rt)
    assert (await vault.find(rt, "household", SPOTIFY))["username"] == "made-up-value-user-2"
    assert (await vault.find(rt, "person:anna", SPOTIFY))["username"] == "made-up-value-user-3"
    assert await vault.find(rt, "person:anna", NETFLIX) is None, "tagged for another service"


async def test_two_entries_without_the_field_are_none_and_named(fleet):
    rt, run = fleet
    run.data = contents(item(1), item(2))
    result = await vault.sync(rt)
    assert await vault.find(rt, "household", NETFLIX) is None
    assert {"kind": "ambiguous", "collection": "Household", "service": "netflix"} in (
        result.status.needs_you)  # fmt: skip


async def test_only_the_set_organisation_counts(fleet):
    rt, run = fleet
    run.data = contents(item(1, organisation=OTHER_ORG), item(2, collection="elsewhere"))
    await vault.sync(rt)
    assert await vault.find(rt, "household", NETFLIX) is None


async def test_two_collections_of_one_name_are_none_and_named(fleet):
    rt, run = fleet
    data = contents(item(1, collection=ANNA))
    data["collections"].append(
        {"id": "x", "name": "anna", "organizationId": data["organisations"][0]["id"]}
    )
    run.data = data
    result = await vault.sync(rt)
    assert await vault.find(rt, "person:anna", NETFLIX) is None
    assert {"kind": "duplicate_collection", "collection": "anna", "service": None} in (
        result.status.needs_you)  # fmt: skip


async def test_fields_beyond_name_and_password_come_from_custom_fields(fleet):
    rt, run = fleet
    run.data = contents(item(1, uris=("themoviedb.org",), fields={"api_key": "made-up-value-key"}))
    await vault.sync(rt)
    assert await vault.find(rt, "household", services.load()["tmdb"]) == {
        "api_key": "made-up-value-key"
    }


async def test_a_change_is_named_by_collection_and_service(fleet):
    rt, run = fleet
    assert (await vault.sync(rt)).changed == set(), "read when it was connected, not changed since"
    run.data = contents(item(1, revision="2026-12-22T00:00:00Z"))
    assert (await vault.sync(rt)).changed == {("household", "netflix")}
    run.data = contents()
    assert (await vault.sync(rt)).changed == {("household", "netflix")}
    assert (await vault.sync(rt)).changed == set()


async def test_changes_are_known_after_a_restart(fleet):
    rt, _run = fleet
    await vault.sync(rt)
    snapshot.forget(rt)
    assert (await vault.sync(rt)).changed == set()


async def test_a_value_is_in_memory_only(fleet, bao):
    rt, _run = fleet
    await vault.sync(rt)
    status = await vault.status(rt)
    kinds = ["vault_entry", "workload", "job", "incident", "audit"]
    stored = json.dumps([rt.store.list(k) for k in kinds], default=str)
    stored += json.dumps([rt.store.meta(setup.META)], default=str)
    audit = json.dumps(rt.audit.entries(), default=str)
    for text in (stored, audit, repr(status), repr(snapshot.held(rt))):
        assert not any(s in text for s in SECRETS)


async def test_vaultwarden_away_keeps_what_was_read(fleet):
    rt, run = fleet
    await vault.sync(rt)
    run.error = "unreachable"
    result = await vault.sync(rt)
    assert result.status.state == "unreachable" and result.changed == set()
    assert (await vault.find(rt, "household", NETFLIX))["username"] == "made-up-value-user-1"


async def test_vaultwarden_away_with_nothing_read_is_not_nowhere(fleet):
    rt, run = fleet
    snapshot.forget(rt)
    run.error = "unreachable"
    with pytest.raises(vault.VaultUnavailable):
        await vault.find(rt, "household", NETFLIX)


async def test_without_a_running_application_it_is_unreachable(fleet):
    rt, _run = fleet
    snapshot.forget(rt)
    rt.store.delete("workload", "vaultwarden")
    with pytest.raises(vault.VaultUnavailable):
        await vault.find(rt, "household", NETFLIX)


@pytest.mark.parametrize("role", [0, 1, 3, 4])
async def test_a_role_that_sees_more_than_was_shared_drops_everything(fleet, role):
    rt, run = fleet
    await vault.sync(rt)
    run.data = contents(item(1), role=role)
    result = await vault.sync(rt)
    assert result.status.state == "wrong_role" and result.changed == set()
    with pytest.raises(vault.VaultUnavailable):
        await vault.find(rt, "household", NETFLIX)


async def test_an_unconfirmed_account_is_named(fleet):
    rt, run = fleet
    run.data = contents(status=1)
    result = await vault.sync(rt)
    assert result.status.state == "setup"
    assert {"kind": "not_confirmed", "collection": None, "service": None} in result.status.needs_you
    with pytest.raises(vault.VaultUnavailable):
        await vault.find(rt, "household", NETFLIX)


async def test_a_failed_sign_in_pauses_before_the_next_try(fleet, monkeypatch):
    rt, run = fleet
    now = [1000.0]
    monkeypatch.setattr(snapshot, "_clock", lambda: now[0])
    snapshot.forget(rt)
    run.error = "rate_limited"
    await vault.sync(rt)
    calls = len(run.calls)
    await vault.sync(rt)
    with pytest.raises(vault.VaultUnavailable):
        await vault.find(rt, "household", NETFLIX)
    assert len(run.calls) == calls, "no run while the pause lasts"
    now[0] += snapshot.PAUSE + 1
    run.error = None
    assert (await vault.sync(rt)).status.state == "ok"


async def test_runs_go_one_after_another(fleet):
    rt, run = fleet
    snapshot.forget(rt)
    await asyncio.gather(vault.sync(rt), vault.sync(rt), vault.find(rt, "household", NETFLIX))
    assert run.most_at_once == 1


async def test_status_says_what_is_there(fleet):
    rt, _run = fleet
    await vault.sync(rt)
    status = await vault.status(rt)
    assert status.connected and status.state == "ok" and status.organisation == "OpsTend"
    assert status.collections == ["Household", "anna"] and status.last_sync


async def test_lookups_do_not_start_a_run_each_while_it_is_away(fleet, monkeypatch):
    rt, run = fleet
    now = [1000.0]
    monkeypatch.setattr(snapshot, "_clock", lambda: now[0])
    snapshot.forget(rt)
    run.error = "unreachable"
    calls = len(run.calls)
    for _ in range(3):
        with pytest.raises(vault.VaultUnavailable):
            await vault.find(rt, "household", NETFLIX)
    assert len(run.calls) == calls + 1
    run.error = None
    assert (await vault.sync(rt)).status.state == "ok", "Sync now is not held back by this"
    snapshot.forget(rt)
    now[0] += snapshot.RETRY + 1
    assert await vault.find(rt, "household", NETFLIX)


async def test_somebody_elses_organisation_of_the_same_name_changes_nothing(fleet):
    rt, run = fleet
    data = contents(item(1), item(2, organisation=OTHER_ORG))
    data["organisations"][1]["name"] = "OpsTend"
    run.data = data
    assert (await vault.sync(rt)).status.state == "ok"
    assert (await vault.find(rt, "household", NETFLIX))["username"] == "made-up-value-user-1"


async def test_the_tag_is_read_without_regard_to_case(fleet):
    rt, run = fleet
    run.data = contents(item(1, uris=(), fields={"opstend": "Spotify"}))
    await vault.sync(rt)
    assert await vault.find(rt, "household", SPOTIFY)


async def test_a_holder_is_named_as_the_lookup_names_it(fleet):
    """The literal words of the seam (common.md): "household" and "person:anna"."""
    rt, run = fleet
    run.data = contents(item(1), item(2, collection=ANNA))
    assert (await vault.sync(rt)).changed == {("person:anna", "netflix")}
    household = await vault.find(rt, "household", NETFLIX)
    assert household["username"] == "made-up-value-user-1"
    anna = await vault.Source().find(rt, "person:anna", NETFLIX)
    assert anna["username"] == "made-up-value-user-2"


@pytest.mark.parametrize("holder", ["Household", "anna", "person:", "typed", ""])
async def test_anything_else_is_not_a_holder(fleet, holder):
    rt, _run = fleet
    with pytest.raises(ValueError, match="holder"):
        await vault.find(rt, holder, NETFLIX)


async def test_what_is_held_is_named_without_values_and_without_a_run(fleet):
    rt, run = fleet
    run.data = contents(
        item(1),
        item(2, collection=ANNA, totp="made-up-value-totp", revision="2026-12-20T01:00:00Z"),
        item(3, fields={"opstend": "spotify"}, collection=ANNA),
        item(4, fields={"opstend": "spotify"}, collection=ANNA),
    )
    await vault.sync(rt)
    reads = len(run.calls)
    held = vault.holdings(rt)
    assert held == {
        ("household", "netflix"): vault.Holding(("password", "username"), "2026-12-21T05:00:00Z"),
        ("person:anna", "netflix"): vault.Holding(("password", "username"), "2026-12-20T01:00:00Z"),
    }, "two entries for one service are answered by nobody"
    for holder, service in held:
        found = await vault.find(rt, holder, services.load()[service])
        assert tuple(sorted(found)) == held[holder, service].fields
    assert len(run.calls) == reads and "made-up-value" not in repr(held)


async def test_nothing_is_held_before_a_read_or_without_a_connection(rt, bao):
    assert vault.holdings(rt) == {}
    await managed(rt)
    with_vaultwarden(rt)
    await setup.connect(rt, "OpsTend", CLIENT_ID, CLIENT_SECRET, PASSWORD, "ada")
    snapshot.forget(rt)
    assert vault.holdings(rt) == {}


def without_access(kept: tuple[str, ...] = ()):
    """What Vaultwarden answers once OpsTend's account lost its collections (#616)."""
    data = contents(item(2, collection=ANNA)) if ANNA in kept else contents()
    data["collections"] = [c for c in data["collections"] if c["id"] in kept]
    return data


@pytest.mark.parametrize("kept", [(), (ANNA,)])
async def test_what_the_account_cannot_see_is_neither_gone_nor_changed(fleet, kept):
    rt, run = fleet
    noted = rt.store.list(snapshot.KIND)
    before, run.data = run.data, without_access(kept)
    lost = await vault.sync(rt)
    assert lost.status.state == "setup" and lost.changed == set()
    assert {"kind": "no_household", "collection": "Household", "service": None} in (
        lost.status.needs_you)  # fmt: skip
    for holder in ("household", "person:anna"):
        with pytest.raises(vault.VaultUnavailable, match="setup"):
            await vault.find(rt, holder, NETFLIX)
    assert vault.holdings(rt) == {} and rt.store.list(snapshot.KIND) == noted
    # Away after that: still nothing is known.
    run.error = "unreachable"
    await vault.sync(rt)
    with pytest.raises(vault.VaultUnavailable):
        await vault.find(rt, "household", NETFLIX)
    run.error, run.data = None, before
    back = await vault.sync(rt)
    assert back.status.state == "ok" and back.changed == set(), "the same entries as before"
    assert await vault.find(rt, "household", NETFLIX)


async def test_two_collections_called_household_are_read_as_none(fleet):
    rt, run = fleet
    data = contents(item(1))
    data["collections"].append({**data["collections"][0], "id": "x"})
    run.data = data
    result = await vault.sync(rt)
    assert result.status.state == "setup" and result.changed == set()
    assert [n["kind"] for n in result.status.needs_you] == ["duplicate_collection"]
    with pytest.raises(vault.VaultUnavailable):
        await vault.find(rt, "household", NETFLIX)


def anna_lost(how: str, *household):
    """The household is still seen; anna's collection is taken away, or is there twice."""
    data = contents(*household)
    if how == "gone":
        data["collections"] = [c for c in data["collections"] if c["id"] != ANNA]
    else:
        data["collections"].append({**data["collections"][1], "id": "x"})
    return data


@pytest.mark.parametrize("how", ["gone", "twice"])
async def test_a_persons_collection_that_is_lost_removes_nothing(fleet, how):
    """#647: what was read before and is now out of sight is not a removed entry."""
    rt, run = fleet
    run.data = contents(item(1), item(2, collection=ANNA))
    await vault.sync(rt)
    noted = rt.store.list(snapshot.KIND)
    run.data = anna_lost(how, item(1))
    lost = await vault.sync(rt)
    assert lost.changed == set() and lost.status.state == "ok"
    assert {"kind": "lost_collection", "collection": "anna", "service": None} in (
        lost.status.needs_you)  # fmt: skip
    assert rt.store.list(snapshot.KIND) == noted
    with pytest.raises(vault.VaultUnavailable, match="lost_collection"):
        await vault.find(rt, "person:anna", NETFLIX)
    # The household, and what was never read for the person, answer as before.
    assert await vault.find(rt, "household", NETFLIX)
    assert await vault.find(rt, "person:anna", SPOTIFY) is None
    run.data = contents(item(1), item(2, collection=ANNA))
    back = await vault.sync(rt)
    assert back.changed == set() and back.status.needs_you == []
    assert await vault.find(rt, "person:anna", NETFLIX)


async def test_a_lost_collection_counts_as_removed_once_a_person_says_so(fleet):
    rt, run = fleet
    run.data = contents(item(1), item(2, collection=ANNA))
    await vault.sync(rt)
    with pytest.raises(LookupError):
        await snapshot.confirm_lost(rt, "anna")  # seen: nothing to confirm
    run.data = anna_lost("gone", item(1))
    await vault.sync(rt)
    assert await snapshot.confirm_lost(rt, "anna") == {("person:anna", "netflix")}
    assert await vault.find(rt, "person:anna", NETFLIX) is None
    assert snapshot.status(rt).needs_you == []
    assert (await vault.sync(rt)).changed == set()


async def test_an_entry_removed_from_a_collection_that_is_seen_is_a_change(fleet):
    rt, run = fleet
    run.data = contents(item(1), item(2, collection=ANNA))
    await vault.sync(rt)
    run.data = contents(item(1))
    assert (await vault.sync(rt)).changed == {("person:anna", "netflix")}
