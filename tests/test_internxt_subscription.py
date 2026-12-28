"""Internxt WebDAV takes its account from a subscription (#524): the first application of
the catalog with `subscription` settings. Every value here is made up."""

from __future__ import annotations

import json

import pytest

from opstend.subscriptions import lookup, services, store
from opstend.workloads import holdback
from opstend.workloads.catalog import SUBSCRIPTION_FEATURE, check_subscriptions, load_builtin
from opstend.workloads.models import Workload
from test_subscribed import approve, client, follow  # noqa: F401 - the fixture

MAIL = "house@example.invalid"
PASSWORD = "made-up-password-not-real"
NEXT_PASSWORD = "made-up-next-password-not-real"
KEY = "JBSWY3DPEHPK3PXP"  # the example key of the TOTP documentation


def entry():
    return load_builtin()["internxt-webdav"]


def test_the_three_account_settings_come_from_the_internxt_entry():
    adapter = entry()
    by_name = {s.name: s.subscription for s in adapter.settings if s.subscription}
    assert {n: (b.service, b.field) for n, b in by_name.items()} == {
        "account": ("internxt", "username"),
        "account_password": ("internxt", "password"),
        "otp_token": ("internxt", "totp"),
    }
    check_subscriptions(adapter, services.load())


def test_the_list_knows_internxt():
    found = services.load()["internxt"]
    assert found.domains == ("internxt.com",)
    assert found.fields == ("username", "password", "totp")


def test_the_adapter_is_held_back_until_every_node_reads_subscriptions():
    data = entry().model_dump(mode="json")
    waits = [feature for needed, feature, _ in holdback._kept() if needed(data)]
    assert SUBSCRIPTION_FEATURE in waits


def test_the_two_factor_secret_stays_optional_and_the_help_says_who_holds_what():
    setting = next(s for s in entry().settings if s.name == "otp_token")
    assert setting.required is False
    assert "both factors" in setting.help and "entry" in setting.help


def bind(client, subscriptions=None, **entries):  # noqa: F811
    for holder, fields in entries.items():
        where = store.HOUSEHOLD if holder == "household" else f"person:{holder}"
        client.portal.call(store.put, client.rt, where, "internxt", fields, "demo")
    body = {
        "adapter": "internxt-webdav",
        "id": "drive",
        "name": "Drive",
        "subscriptions": subscriptions or {"internxt": "household"},
    }
    return client.post("/api/workloads", json=body)


def app(client) -> Workload:  # noqa: F811
    return Workload.model_validate(client.rt.store.get("workload", "drive-sbx"))


def value(client, env: str) -> str | None:  # noqa: F811
    held = app(client).secrets.get(env)
    return client.rt.vault.reveal(held) if held else None


def account(client) -> str:  # noqa: F811
    return value(client, "INXT_USER") or str(app(client).settings.get("account", ""))


@pytest.mark.parametrize("holder", ["household", "demo"])
def test_an_installation_takes_the_entry_of_the_household_or_of_a_person(client, holder):  # noqa: F811
    bound = "household" if holder == "household" else f"person:{holder}"
    fields = {"username": MAIL, "password": PASSWORD, "totp": KEY}
    r = bind(client, {"internxt": bound}, **{holder: fields})
    assert r.status_code == 200, r.text
    assert PASSWORD not in r.text and KEY not in r.text
    assert account(client) == MAIL
    assert value(client, "INXT_PASSWORD") == PASSWORD
    assert value(client, "INXT_OTPTOKEN") == KEY
    # The user name is a secret like the rest, of the household's entry too (#888).
    assert "INXT_USER" in app(client).secrets and "account" not in app(client).settings


def test_an_entry_without_a_two_factor_key_is_enough(client):  # noqa: F811
    r = bind(client, household={"username": MAIL, "password": PASSWORD})
    assert r.status_code == 200, r.text
    assert value(client, "INXT_PASSWORD") == PASSWORD
    assert "INXT_OTPTOKEN" not in app(client).secrets


def test_an_entry_without_a_password_is_refused_without_naming_what_it_holds(client):  # noqa: F811
    r = bind(client, household={"username": MAIL, "totp": KEY})
    assert r.status_code == 422 and "Nothing is stored for Internxt" in r.text
    assert KEY not in r.text and MAIL not in r.text


@pytest.mark.parametrize(
    "held",
    [
        "JBSW Y3DP EHPK 3PXP",
        f"otpauth://totp/Internxt:{MAIL}?secret={KEY}&issuer=Internxt",
    ],
)
def test_the_server_gets_the_bare_key_however_the_entry_holds_it(client, held):  # noqa: F811
    r = bind(client, household={"username": MAIL, "password": PASSWORD, "totp": held})
    assert r.status_code == 200, r.text
    assert value(client, "INXT_OTPTOKEN") == KEY


def test_typed_stays_possible(client):  # noqa: F811
    body = {
        "adapter": "internxt-webdav",
        "id": "drive",
        "name": "Drive",
        "subscriptions": {"internxt": "typed"},
        "settings": {"account": MAIL},
        "secrets": {"account_password": PASSWORD},
    }
    r = client.post("/api/workloads", json=body)
    assert r.status_code == 200, r.text
    assert account(client) == MAIL and value(client, "INXT_PASSWORD") == PASSWORD


def running(client, **entries):  # noqa: F811
    """The application in operation, bound, as `follow` and the tab change it."""
    assert bind(client, **entries).status_code == 200
    doc = {**client.rt.store.get("workload", "drive-sbx"), "environment": "production",
           "state": "running"}  # fmt: skip
    put = {"op": "put", "kind": "workload", "id": "drive-sbx", "data": doc}
    client.portal.call(client.rt.write, put)


def follow_drive(client):  # noqa: F811
    from opstend.workloads import configure

    return client.portal.call(configure.follow_source, client.rt, "drive-sbx", "system", "test")


def test_a_changed_entry_makes_one_job_that_shows_no_value(client):  # noqa: F811
    running(client, household={"username": MAIL, "password": PASSWORD, "totp": KEY})
    assert follow_drive(client) is None
    client.portal.call(
        store.put, client.rt, "household", "internxt", {"password": NEXT_PASSWORD}, "demo"
    )
    job_id = follow_drive(client)
    assert job_id
    job = client.get(f"/api/jobs/{job_id}").json()["job"]
    assert job["state"] == "awaiting_approval"
    assert job["steps"][0]["action"] == "workload.configure"
    for secret in (PASSWORD, NEXT_PASSWORD, KEY):
        assert secret not in json.dumps(job)
    assert approve(client, job) == "succeeded"
    assert value(client, "INXT_PASSWORD") == NEXT_PASSWORD
    assert value(client, "INXT_OTPTOKEN") == KEY


def test_a_removed_entry_is_said_and_shows_no_secret(client):  # noqa: F811
    running(client, household={"username": MAIL, "password": PASSWORD, "totp": KEY})
    client.portal.call(store.remove, client.rt, "household", "internxt", "demo")
    assert follow_drive(client) is None
    r = client.get("/api/workloads/drive-sbx/config")
    items = {i["name"]: i for b in r.json()["blocks"] for i in b["items"]}
    assert items["account_password"]["subscription"]["state"] == "gone"
    assert "Source gone" in items["account_password"]["subscription"]["note"]
    assert PASSWORD not in r.text and KEY not in r.text
    assert value(client, "INXT_PASSWORD") == PASSWORD


def test_a_two_factor_key_added_later_is_taken_over(client):  # noqa: F811
    running(client, household={"username": MAIL, "password": PASSWORD})
    client.portal.call(store.put, client.rt, "household", "internxt", {"totp": KEY}, "demo")
    job = client.get(f"/api/jobs/{follow_drive(client)}").json()["job"]
    assert approve(client, job) == "succeeded"
    assert value(client, "INXT_OTPTOKEN") == KEY


def test_binding_another_entry_leaves_no_key_of_the_former_one(client):  # noqa: F811
    running(
        client,
        subscriptions={"internxt": "person:demo"},
        demo={"username": MAIL, "password": PASSWORD, "totp": KEY},
    )
    client.portal.call(
        store.put, client.rt, "household", "internxt",
        {"username": "other@example.invalid", "password": NEXT_PASSWORD}, "demo",
    )  # fmt: skip
    r = client.post("/api/workloads/drive-sbx/settings",
                    json={"subscriptions": {"internxt": "household"}})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["steps"][0]["params"].get("removed") == ["otp_token"], r.json()["steps"]
    assert approve(client, r.json()) == "succeeded"
    assert value(client, "INXT_PASSWORD") == NEXT_PASSWORD
    assert "INXT_OTPTOKEN" not in app(client).secrets
    env = [e.name for s in app(client).services for e in s.env]
    assert "INXT_OTPTOKEN" not in env


async def test_the_lookup_takes_an_optional_field_only_from_the_entry_it_uses(monkeypatch):
    held = {"household": {"username": "h", "password": "p", "totp": KEY},
            "person:anna": {"username": "a", "password": "p"}}  # fmt: skip

    async def read(rt, holder, service):
        return held.get(holder)

    monkeypatch.setattr(store, "read", read)
    monkeypatch.setattr(store, "service_of", lambda rt, service: services.load()[service])
    monkeypatch.setattr(lookup, "vault_source", lambda rt: None)
    got = await lookup.resolve(
        None, "internxt", "person:anna", ["username", "password"], also=["totp"]
    )
    assert got.fields == {"username": "a", "password": "p"}  # never the household's key


def test_a_two_factor_key_taken_out_of_the_entry_is_taken_out_of_the_application(client):  # noqa: F811
    running(client, household={"username": MAIL, "password": PASSWORD, "totp": KEY})
    # The page sets fields; taking one out is removing the entry and setting it anew.
    client.portal.call(store.remove, client.rt, "household", "internxt", "demo")
    left = {"username": MAIL, "password": PASSWORD}
    client.portal.call(store.put, client.rt, "household", "internxt", left, "demo")
    job = client.get(f"/api/jobs/{follow_drive(client)}").json()["job"]
    assert job["state"] == "awaiting_approval"
    assert job["steps"][0]["params"]["removed"] == ["otp_token"]
    effect = job["steps"][0]["effect"]
    assert "Taken out" in effect and "Two-factor secret of the account" in effect
    assert "no longer holds" in job["reason"]
    assert KEY not in json.dumps(job)
    assert approve(client, job) == "succeeded"
    assert "INXT_OTPTOKEN" not in app(client).secrets
    assert "INXT_OTPTOKEN" not in [e.name for s in app(client).services for e in s.env]
    assert value(client, "INXT_PASSWORD") == PASSWORD
    assert follow_drive(client) is None


@pytest.mark.parametrize("source", ["openbao", "vault"])
def test_a_source_that_cannot_be_read_takes_nothing_out(client, monkeypatch, source):  # noqa: F811
    running(client, household={"username": MAIL, "password": PASSWORD, "totp": KEY})

    async def resolve(*args, **kwargs):
        raise lookup.SourceUnavailable(source, "away")

    monkeypatch.setattr(lookup, "resolve", resolve)
    assert follow_drive(client) is None
    assert value(client, "INXT_OTPTOKEN") == KEY


BAD = "not a key: made-up-bad-key-1!"


def test_an_unreadable_key_is_said_without_it_and_nothing_is_half_taken(client, caplog):  # noqa: F811
    r = bind(client, household={"username": MAIL, "password": PASSWORD, "totp": BAD})
    assert r.status_code == 422 and "one-time codes" in r.text
    assert BAD not in r.text and "made-up-bad-key" not in r.text + caplog.text
    assert client.rt.store.get("workload", "drive-sbx") is None


def test_a_key_that_becomes_unreadable_changes_nothing_and_the_tab_says_why(client, caplog):  # noqa: F811
    running(client, household={"username": MAIL, "password": PASSWORD, "totp": KEY})
    client.portal.call(
        store.put, client.rt, "household", "internxt",
        {"password": NEXT_PASSWORD, "totp": BAD}, "demo",
    )  # fmt: skip
    assert follow_drive(client) is None
    assert value(client, "INXT_PASSWORD") == PASSWORD and value(client, "INXT_OTPTOKEN") == KEY
    r = client.get("/api/workloads/drive-sbx/config")
    items = {i["name"]: i for b in r.json()["blocks"] for i in b["items"]}
    assert items["otp_token"]["subscription"]["state"] == "unreadable"
    assert "one-time codes" in items["otp_token"]["subscription"]["note"]
    assert "made-up-bad-key" not in r.text + caplog.text and NEXT_PASSWORD not in r.text


@pytest.mark.parametrize(
    ("held", "key"),
    [
        (KEY, KEY),
        (f"  {KEY.lower()} ", KEY),
        ("jbsw y3dp ehpk 3pxp", KEY),
        (f"otpauth://totp/a?issuer=b&secret={KEY.lower()}", KEY),
        ("otpauth://totp/a?issuer=b", None),
        ("steam://ABCDEF", None),
        ("12345", None),
        ("A", None),
        ("", None),
    ],
)
def test_the_key_is_read_from_what_password_managers_keep(held, key):
    assert lookup.bare_key(held) == key


@pytest.mark.parametrize("required", [True, False])
async def test_an_adapter_without_a_mix_asks_as_before(client, monkeypatch, required):  # noqa: F811
    """Settings of one service that are all required, or all optional, need every field."""
    from opstend.workloads import subscribed

    asked = []

    async def resolve(rt, service, holder, need=None):
        asked.append((service, need))
        return lookup.Found({f: "demo-value" for f in need}, "openbao-household")

    monkeypatch.setattr(lookup, "resolve", resolve)
    base = client.rt.adapters()["internxt-webdav"]
    settings = [
        s.model_copy(update={"required": required}) for s in base.settings if s.subscription
    ]
    adapter = base.model_copy(update={"settings": settings})
    await subscribed.take(client.rt, adapter, {"internxt": "household"}, "app")
    assert asked == [("internxt", ["username", "password", "totp"])]


@pytest.mark.parametrize("holder", ["household", "demo"])
def test_a_job_names_only_the_values_that_differ(client, holder):  # noqa: F811
    bound = "household" if holder == "household" else f"person:{holder}"
    where = "household" if holder == "household" else f"person:{holder}"
    running(
        client,
        subscriptions={"internxt": bound},
        **{holder: {"username": MAIL, "password": PASSWORD}},
    )
    client.portal.call(store.put, client.rt, where, "internxt", {"totp": KEY}, "demo")
    job = client.get(f"/api/jobs/{follow_drive(client)}").json()["job"]
    params = job["steps"][0]["params"]
    assert list(params["secrets"]) == ["otp_token"] and params["settings"] == {}
    assert "Internxt account" not in job["title"]
    assert "Two-factor secret of the account" in job["title"]
    assert approve(client, job) == "succeeded"
    assert value(client, "INXT_PASSWORD") == PASSWORD and value(client, "INXT_OTPTOKEN") == KEY
    assert account(client) == MAIL
    assert follow_drive(client) is None


def test_a_node_of_an_earlier_version_takes_the_value_out_too(client):  # noqa: F811
    """The job says a removal as an emptied setting, which every version carries out: the
    arguments an earlier `reconfigured` knows are enough."""
    from opstend.actions import running_adapter
    from opstend.workloads import configure

    running(client, household={"username": MAIL, "password": PASSWORD, "totp": KEY})
    client.portal.call(store.remove, client.rt, "household", "internxt", "demo")
    left = {"username": MAIL, "password": PASSWORD}
    client.portal.call(store.put, client.rt, "household", "internxt", left, "demo")
    job = client.get(f"/api/jobs/{follow_drive(client)}").json()["job"]
    params = job["steps"][0]["params"]
    assert params["settings"] == {"otp_token": ""}
    current = app(client)
    target = configure.reconfigured(
        current, running_adapter(client.rt.store, current.id), params["settings"],
        params["secrets"], params.get("subscriptions"),
    )  # fmt: skip
    assert "INXT_OTPTOKEN" not in target.secrets
    assert "INXT_OTPTOKEN" not in [e.name for s in target.services for e in s.env]
