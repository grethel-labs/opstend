"""Subscription credentials in OpenBao and the lookup (opstend.subscriptions.store, .lookup).

See docs/design-subscriptions.md: entries of the household and of each person below
`opstend/subscriptions/`, which only OpsTend reads; the lookup asks Vaultwarden first
(once there is a client for it) and OpenBao next, the person before the household.
"""

import json

import pytest
from fastapi.testclient import TestClient

from appbao import in_use, install, real_runtime
from opstend import openbao, secretstore
from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.subscriptions import lookup, services, store
from opstend.subscriptions.vault.errors import VaultUnavailable

SECRET = "made-up-lab-password-1"  # a made-up test value, never a real credential


@pytest.fixture
def rt(tmp_path):
    runtime = real_runtime(tmp_path)
    for kind in (store.ENTRY, services.KIND):  # the demo's, which this is not
        for doc in runtime.store.list(kind):
            runtime.store.delete(kind, doc["id"])
    return runtime


@pytest.fixture
def bao(monkeypatch):
    return install(monkeypatch)


# -- holders and paths ---------------------------------------------------------------------


def test_paths_of_the_household_and_of_a_person():
    assert store.path("household", "spotify") == "subscriptions/household/spotify"
    assert store.path("person:anna", "tmdb") == "subscriptions/people/anna/tmdb"
    assert store.person_of("household") is None
    assert store.person_of("person:anna.b") == "anna.b"


@pytest.mark.parametrize(
    "holder",
    ["", "people", "person:", "person:../x", "person:a/b", "person:a b", "Household",
     "person:a\nb", "typed", "person:" + "a" * 65],
)  # fmt: skip
def test_a_holder_that_is_not_one_is_refused(holder):
    with pytest.raises(ValueError):
        store.path(holder, "spotify")


@pytest.mark.parametrize("service", ["", "../x", "Spotify", "a/b"])
def test_a_service_id_that_is_not_one_is_refused(service):
    with pytest.raises(ValueError):
        store.path("household", service)


# -- storing ---------------------------------------------------------------------------


async def test_put_writes_the_fields_and_keeps_only_their_names(rt, bao):
    await in_use(rt, bao)
    doc = await store.put(
        rt, "person:anna", "spotify", {"username": "anna", "password": SECRET}, "anna"
    )
    assert doc["fields"] == ["password", "username"]
    assert bao.data["subscriptions/people/anna/spotify"]["data"] == {
        "username": "anna", "password": SECRET}  # fmt: skip
    kept = json.dumps(rt.store.list(store.ENTRY)) + json.dumps(rt.audit.entries(50), default=str)
    assert SECRET not in kept and SECRET not in json.dumps(doc)
    assert any(e["action"] == "subscription.put" for e in rt.audit.entries(50))
    # A second put keeps the fields it does not name.
    await store.put(rt, "person:anna", "spotify", {"password": "made-up-2"}, "anna")
    assert bao.data["subscriptions/people/anna/spotify"]["data"]["username"] == "anna"
    assert [e["holder"] for e in store.entries(rt)] == ["person:anna"]
    assert store.entries(rt, "household") == []


@pytest.mark.parametrize(
    "fields",
    [{}, {"api_key": "x"}, {"username": ""}, {"password": "x" * 5000}, {"username": 3}],
)
async def test_put_refuses_fields_the_service_does_not_have_or_empty_values(rt, bao, fields):
    await in_use(rt, bao)
    with pytest.raises(ValueError):
        await store.put(rt, "household", "spotify", fields, "ada")
    assert not any(k.startswith("subscriptions/") for k in bao.data)


async def test_put_refuses_an_unknown_service(rt, bao):
    await in_use(rt, bao)
    with pytest.raises(ValueError):
        await store.put(rt, "household", "no-such-service", {"username": "x"}, "ada")


async def test_a_fleets_own_service_can_be_stored(rt, bao):
    await in_use(rt, bao)
    own = {"id": "my-radio", "name": "My radio", "category": "music", "fields": ["token"]}
    rt.store.put(services.KIND, "my-radio", own)
    await store.put(rt, "household", "my-radio", {"token": SECRET}, "ada")
    assert (await lookup.resolve(rt, "my-radio", "household")).fields == {"token": SECRET}


async def test_remove_deletes_the_entry_and_its_record(rt, bao):
    await in_use(rt, bao)
    await store.put(rt, "household", "tmdb", {"api_key": SECRET}, "ada")
    assert await store.remove(rt, "household", "tmdb", "ada")
    assert "subscriptions/household/tmdb" not in bao.data and store.entries(rt) == []
    assert not await store.remove(rt, "household", "tmdb", "ada")


async def test_without_openbao_nothing_can_be_stored(rt, bao):
    with pytest.raises(openbao.Unavailable):
        await store.put(rt, "household", "tmdb", {"api_key": SECRET}, "ada")


# -- the lookup ------------------------------------------------------------------------


async def test_the_persons_entry_comes_before_the_households(rt, bao):
    await in_use(rt, bao)
    await store.put(
        rt, "household", "spotify", {"username": "home", "password": "made-up-h"}, "ada"
    )
    found = await lookup.resolve(rt, "spotify", "person:anna")
    assert found == lookup.Found({"username": "home", "password": "made-up-h"}, "openbao-household")
    await store.put(rt, "person:anna", "spotify", {"username": "anna", "password": SECRET}, "anna")
    found = await lookup.resolve(rt, "spotify", "person:anna")
    assert found.found_in == "openbao-person" and found.fields["password"] == SECRET


async def test_the_household_never_looks_at_a_person(rt, bao):
    await in_use(rt, bao)
    await store.put(rt, "person:anna", "spotify", {"username": "anna", "password": SECRET}, "anna")
    assert await lookup.resolve(rt, "spotify", "household") is None


async def test_an_entry_counts_only_with_every_field_needed(rt, bao):
    await in_use(rt, bao)
    await store.put(rt, "person:anna", "opensubtitles", {"api_key": "made-up-k"}, "anna")
    await store.put(rt, "household", "opensubtitles",
                    {"username": "home", "password": "made-up-p", "api_key": "made-up-hk"}, "ada")  # fmt: skip
    # Every field of the service is needed by default: the person's entry is not enough.
    found = await lookup.resolve(rt, "opensubtitles", "person:anna")
    assert found.found_in == "openbao-household"
    # An application that binds only the key takes the person's, and gets only what it needs.
    found = await lookup.resolve(rt, "opensubtitles", "person:anna", need=["api_key"])
    assert found == lookup.Found({"api_key": "made-up-k"}, "openbao-person")


async def test_an_empty_field_written_elsewhere_does_not_count(rt, bao):
    await in_use(rt, bao)
    bao.data["subscriptions/household/tmdb"] = {"data": {"api_key": ""}, "version": 1}
    assert await lookup.resolve(rt, "tmdb", "household") is None


async def test_nowhere_is_none(rt, bao):
    await in_use(rt, bao)
    assert await lookup.resolve(rt, "tmdb", "person:anna") is None


async def test_sealed_openbao_is_not_nowhere(rt, bao):
    await in_use(rt, bao)
    await store.put(rt, "household", "tmdb", {"api_key": SECRET}, "ada")
    bao.sealed = True
    with pytest.raises(lookup.SourceUnavailable) as caught:
        await lookup.resolve(rt, "tmdb", "household")
    assert caught.value.source == "openbao" and SECRET not in str(caught.value)


async def test_a_need_the_service_does_not_have_is_refused(rt, bao):
    await in_use(rt, bao)
    with pytest.raises(ValueError):
        await lookup.resolve(rt, "tmdb", "household", need=["password"])
    with pytest.raises(ValueError):
        await lookup.resolve(rt, "no-such-service", "household")


class Vault:
    """A stand-in for the Vaultwarden bridge (chat V delivers the real client)."""

    def __init__(self, entries):
        self.entries = entries
        self.asked = []

    async def find(self, rt, holder, service):
        self.asked.append((holder, service.id))
        return self.entries.get((holder, service.id))


async def test_the_vault_is_asked_first_person_then_household(rt, bao, monkeypatch):
    await in_use(rt, bao)
    await store.put(rt, "person:anna", "spotify", {"username": "anna", "password": SECRET}, "anna")
    vault = Vault({("household", "spotify"): {"username": "v-home", "password": "made-up-v"}})
    monkeypatch.setattr(lookup, "vault_source", lambda rt: vault)
    found = await lookup.resolve(rt, "spotify", "person:anna")
    assert found.found_in == "vault-household" and vault.asked == [
        ("person:anna", "spotify"),
        ("household", "spotify"),
    ]
    vault.entries[("person:anna", "spotify")] = {"username": "v-anna", "password": "made-up-va"}
    assert (await lookup.resolve(rt, "spotify", "person:anna")).found_in == "vault-person"
    vault.asked.clear()
    assert (await lookup.resolve(rt, "spotify", "household")).found_in == "vault-household"
    assert vault.asked == [("household", "spotify")]


async def test_an_incomplete_vault_entry_falls_through_to_openbao(rt, bao, monkeypatch):
    await in_use(rt, bao)
    await store.put(rt, "household", "spotify", {"username": "home", "password": SECRET}, "ada")
    vault = Vault({("household", "spotify"): {"username": "v-home", "password": ""}})
    monkeypatch.setattr(lookup, "vault_source", lambda rt: vault)
    assert (await lookup.resolve(rt, "spotify", "household")).found_in == "openbao-household"


class Down(Vault):
    def __init__(self, error):
        super().__init__({})
        self.error = error

    async def find(self, rt, holder, service):
        raise self.error


async def test_a_vault_that_cannot_be_read_stops_the_lookup(rt, bao, monkeypatch):
    await in_use(rt, bao)
    await store.put(rt, "household", "spotify", {"username": "home", "password": SECRET}, "ada")
    error = VaultUnavailable("entry spotify: password " + SECRET)
    monkeypatch.setattr(lookup, "vault_source", lambda rt: Down(error))
    with pytest.raises(lookup.SourceUnavailable) as caught:
        await lookup.resolve(rt, "spotify", "household")
    assert caught.value.source == "vault" and "VaultUnavailable" in str(caught.value)
    assert SECRET not in str(caught.value) and caught.value.__cause__ is None
    assert caught.value.__suppress_context__


async def test_a_fault_of_the_vault_source_is_not_hidden(rt, bao, monkeypatch):
    await in_use(rt, bao)
    monkeypatch.setattr(lookup, "vault_source", lambda rt: Down(KeyError("collectionIds")))
    with pytest.raises(KeyError):
        await lookup.resolve(rt, "spotify", "household")


async def test_without_a_connected_vault_the_lookup_starts_at_openbao(rt):
    assert lookup.vault_source(rt) is None


# -- in the demo -----------------------------------------------------------------------


async def test_the_demo_keeps_values_in_memory_only(tmp_path):
    from opstend.config import Config
    from opstend.runtime import Runtime

    demo = Runtime(Config(data_dir=str(tmp_path)), demo=True, demo_delay=0.0)

    async def write(command):
        demo.store.apply(command)

    demo.write = write
    await store.put(demo, "household", "tmdb", {"api_key": "demo-key"}, "demo")
    assert (await lookup.resolve(demo, "tmdb", "household")).fields == {"api_key": "demo-key"}
    assert "demo-key" not in json.dumps(demo.store.list(store.ENTRY))


# -- nodes never read subscriptions --------------------------------------------------------


async def test_no_node_policy_reaches_subscriptions_even_with_a_grant(rt, bao, monkeypatch):
    await in_use(rt, bao)
    monkeypatch.setattr(secretstore, "cluster_ca", lambda rt: "-----CA-----")
    rt.store.put("node", "node-a", {"id": "node-a", "name": "node-a", "host_id": "linux:a"})
    await store.put(rt, "household", "tmdb", {"api_key": SECRET}, "ada")
    # A grant written before the API refused it, or around it, is left out of the policy.
    for area in ("subscriptions/", "subscriptions/household/"):
        rt.store.put(secretstore.GRANT, f"node-a:{area}",
                     {"id": f"node-a:{area}", "node": "node-a", "area": area,
                      "access": "write", "by": "ada"})  # fmt: skip
    await secretstore.keep_nodes(rt)
    assert "subscriptions" not in secretstore.node_policy(rt, "node-a")
    a = openbao.as_node("https://10.0.0.5:8200", "", "node-a", "c", "k")
    with pytest.raises(openbao.Unavailable, match="403"):
        a.fields("subscriptions/household/tmdb")


@pytest.mark.parametrize(
    "area",
    ["subscriptions", "subscriptions/", "subscriptions/people/anna/", "subscriptions/household",
     "services/password-manager", "services/password-manager/", "services", "services/",
     "services/advisories/", "Services/", "SERVICES/Advisories", "services//advisories",
     "./services/", "services/./x/", "/services/", "services/*", "services/advisories/*",
     "services/password-managers/"],
)  # fmt: skip
async def test_access_per_node_refuses_the_area_of_subscriptions(rt, monkeypatch, area):
    monkeypatch.setattr(rt, "fresh", lambda: False)
    monkeypatch.setattr(secretstore, "keep_nodes", _nothing)
    rt.store.put("node", "node-a", {"id": "node-a", "name": "node-a", "host_id": "linux:a"})
    rt.store.put("user", "boss", {"id": "boss", "name": "Boss", "role": "admin", "lang": "en",
                                  "password": hash_password(PASSWORD)})  # fmt: skip
    client = TestClient(build_app(rt), client=("10.1.0.1", 4000))
    r = client.post("/api/session", json={"username": "Boss", "password": PASSWORD})
    client.headers["x-csrf-token"] = r.json()["csrf"]
    refused = client.post("/api/secrets/grants", json={"node": "node-a", "area": area})
    assert refused.status_code == 422, refused.text
    assert "no node is given it" in refused.text
    assert "opstend/" in refused.text  # and what to do instead
    for near in ("subscriptionsx/", "servicesx/", "shared/services/"):
        r = client.post("/api/secrets/grants", json={"node": "node-a", "area": near})
        assert r.status_code == 200, r.text
    assert sorted(g["area"] for g in rt.store.list(secretstore.GRANT)) == [
        "servicesx/", "shared/services/", "subscriptionsx/"]  # fmt: skip


async def test_an_old_grant_of_services_leaves_the_policy_but_stays_visible(rt, bao, monkeypatch):
    await in_use(rt, bao)
    monkeypatch.setattr(secretstore, "cluster_ca", lambda rt: "-----CA-----")
    rt.store.put("node", "node-a", {"id": "node-a", "name": "node-a", "host_id": "linux:a"})
    bao.data["services/password-manager"] = {"data": {"value": SECRET}, "version": 1}
    bao.kv["services/password-manager"] = SECRET
    bao.kv["services/advisories/key"] = "made-up-other"
    bao.kv["shared/x"] = "open"
    for area in ("services/", "services/advisories/", "shared/"):
        rt.store.put(secretstore.GRANT, f"node-a:{area}",
                     {"id": f"node-a:{area}", "node": "node-a", "area": area,
                      "access": "read", "by": "ada"})  # fmt: skip
    await secretstore.keep_nodes(rt)
    rules = secretstore.node_policy(rt, "node-a")
    assert 'path "opstend/data/services/*" { capabilities = ["deny"] }' in rules
    assert 'path "opstend/data/shared/*" { capabilities = ["read"] }' in rules
    assert 'path "opstend/data/services/advisories/*" { capabilities = ["read"]' not in rules
    a = openbao.as_node("https://10.0.0.5:8200", "", "node-a", "c", "k")
    assert a.read("shared/x") == "open"  # other areas stay as they were
    for path in ("services/advisories/key", "services/password-manager"):
        with pytest.raises(openbao.Unavailable, match="403"):
            a.read(path)
    shown = {g["area"]: g["closed"] for n in secretstore.access(rt) for g in n["grants"]}
    assert shown == {"services/": True, "services/advisories/": True, "shared/": False}


async def _nothing(rt):
    return None


PASSWORD = "admin password long"
