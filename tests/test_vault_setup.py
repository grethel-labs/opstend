"""Connecting OpsTend's account: checked first, kept only when it may see no more than shared."""

# ruff: noqa: F811 - the fixtures imported from other tests are used as arguments

import pytest

from opstend.subscriptions import services, vault
from opstend.subscriptions.vault import VaultUnavailable, setup, snapshot
from opstend.subscriptions.vault.setup import SetupFailed
from opstend.workloads.backends import Unsupported
from test_openbao import managed, rt  # noqa: F401 - the fixture
from test_vault_snapshot import NETFLIX, bao  # noqa: F401 - the fixture
from vaultfake import CLIENT_ID, CLIENT_SECRET, ORG, PASSWORD, contents, item, with_vaultwarden

PATH = "services/password-manager"


@pytest.fixture
async def ready(rt, bao):
    await managed(rt)
    return rt, with_vaultwarden(rt), bao


def connect(rt, organisation="OpsTend", client_id=CLIENT_ID):
    return setup.connect(rt, organisation, client_id, CLIENT_SECRET, PASSWORD, "ada")


async def test_before_it_is_connected_there_is_no_source(ready):
    rt, run, _bao = ready
    assert vault.vault_source(rt) is None
    status = await vault.status(rt)
    assert not status.connected and run.calls == []


async def test_connecting_keeps_the_sign_in_in_openbao_only(ready):
    rt, _run, bao = ready
    read = await connect(rt)
    assert read.changed == {("household", "netflix")}, "every entry is new"
    assert read.status.state == "ok" and vault.vault_source(rt) is not None
    assert bao.data[PATH]["data"] == {
        "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "password": PASSWORD}  # fmt: skip
    entry = next(e for e in rt.audit.entries() if e["action"] == "subscriptions.vault.connect")
    assert CLIENT_SECRET not in str(entry) and PASSWORD not in str(entry)
    found = await vault.vault_source(rt).find(rt, "household", NETFLIX)
    assert found["username"] == "made-up-value-user-1"


@pytest.mark.parametrize(
    ("data", "error", "code"),
    [(contents(item(1), role=1), None, "wrong_role"),
     (contents(item(1), status=1), None, "not_confirmed"),
     (None, "sign_in_failed", "sign_in_failed"),
     (None, "wrong_password", "wrong_password")],
)  # fmt: skip
async def test_what_cannot_be_trusted_is_not_kept(ready, data, error, code):
    rt, run, bao = ready
    run.data, run.error = data or run.data, error
    with pytest.raises(setup.SetupFailed) as caught:
        await connect(rt)
    assert caught.value.code == code
    assert PATH not in bao.data and vault.vault_source(rt) is None
    assert CLIENT_SECRET not in str(caught.value) and PASSWORD not in str(caught.value)


async def test_an_organisation_that_is_not_there(ready):
    rt, _run, bao = ready
    with pytest.raises(setup.SetupFailed) as caught:
        await connect(rt, organisation="Another")
    assert caught.value.code == "no_organisation" and PATH not in bao.data


@pytest.mark.parametrize("client_id", ["", "admin@lab.test", "organization.1"])
async def test_only_a_personal_api_key(ready, client_id):
    rt, run, _bao = ready
    with pytest.raises(setup.SetupFailed) as caught:
        await connect(rt, client_id=client_id)
    assert caught.value.code == "not_an_api_key" and run.calls == []


async def test_disconnecting_removes_the_sign_in_and_what_was_read(ready):
    rt, _run, bao = ready
    await connect(rt)
    await vault.sync(rt)
    await setup.disconnect(rt, "ada")
    assert PATH not in bao.data and vault.vault_source(rt) is None
    assert rt.store.list("vault_entry") == [] and snapshot.held(rt) is None


async def test_the_organisation_is_pinned_by_its_id(ready):
    rt, run, _bao = ready
    await connect(rt)
    assert setup.connection(rt).organisation_id == ORG
    await vault.sync(rt)
    assert run.calls[-1]["stdin"]["organisation"] == ORG


async def test_a_confirmed_organisation_counts_before_an_invitation_of_the_same_name(ready):
    rt, run, _bao = ready
    data = contents(item(1))
    data["organisations"][1].update(name="OpsTend", status=1)
    run.data = data
    assert (await connect(rt)).status.state == "ok"


async def test_two_confirmed_organisations_of_one_name_are_not_guessed(ready):
    rt, run, _bao = ready
    data = contents(item(1))
    data["organisations"][1].update(name="OpsTend")
    run.data = data
    with pytest.raises(setup.SetupFailed) as caught:
        await connect(rt)
    assert caught.value.code == "no_organisation"


async def test_a_backend_that_cannot_run_the_client_is_named(rt, bao):
    await managed(rt)
    run = with_vaultwarden(rt)
    run.raises = Unsupported("made-up: nothing runs there")
    with pytest.raises(SetupFailed) as caught:
        await setup.connect(rt, "OpsTend", CLIENT_ID, CLIENT_SECRET, PASSWORD, "ada")
    assert caught.value.code == "unsupported"
    assert setup.connection(rt) is None


async def test_a_password_manager_moved_to_such_a_backend_is_said_as_that(rt, bao):
    await managed(rt)
    run = with_vaultwarden(rt)
    await setup.connect(rt, "OpsTend", CLIENT_ID, CLIENT_SECRET, PASSWORD, "ada")
    run.raises = Unsupported("made-up: nothing runs there")
    result = await vault.sync(rt)
    assert result.status.state == "unsupported" and result.changed == set()
    with pytest.raises(VaultUnavailable):
        await vault.find(rt, "household", services.load()["netflix"])
