"""The adapter keys `apply` and `subscription` on a setting (docs/design-app-config.md,
docs/design-subscriptions.md). Older nodes refuse unknown keys, so an adapter or an
application that says one waits for the node feature; one that says neither is written
exactly as before."""

from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError

from opstend import runtime
from opstend.core.models import Node
from opstend.workloads import catalog, holdback, pending
from opstend.workloads.catalog import Adapter, SettingType

BASE = """
id: notes
name: Notes
version: "1.0.0"
description: Keeps notes.
services:
  - name: web
    image: docker.io/traefik/whoami:v1.11
    ports: [{container: 80, exposure: lan}]
network: {egress: none}
tests:
  - {name: Answers, service: web, port: 80}
actions:
  - id: set-language
    label: Set the language
    service: web
    command: [set-language]
    input: {type: object, properties: {value: {type: string}}, required: [value]}
  - id: reindex
    label: Rebuild the index
    service: web
    command: [reindex]
"""

SPOTIFY = SimpleNamespace(id="spotify", name="Spotify", fields=["username", "password"])
TMDB = SimpleNamespace(id="tmdb", name="TMDB", fields=["api_key"])
SERVICES = {"spotify": SPOTIFY, "tmdb": TMDB}


def adapter(*settings):
    data = yaml.safe_load(BASE)
    data["settings"] = list(settings)
    return Adapter.model_validate(data)


LANGUAGE = {
    "name": "language",
    "label": "Language",
    "type": "select",
    "options": ["de", "en"],
    "apply": {"action": "set-language"},
}


def test_apply_is_read():
    found = adapter(LANGUAGE).settings[0]
    assert found.apply is not None
    assert found.apply.action == "set-language"


def test_apply_may_stand_beside_env():
    adapter({**LANGUAGE, "env": "LANG"})


def test_apply_on_a_composed_secret_is_refused():
    composed = {
        "name": "url",
        "label": "URL",
        "type": "secret",
        "template": "x{language}",
        "apply": {"action": "set-language"},
    }
    with pytest.raises(ValidationError, match="composed"):
        adapter(LANGUAGE | {"apply": None}, composed)


def test_apply_names_an_action_of_the_adapter():
    with pytest.raises(ValidationError, match="no action set-colour"):
        adapter({**LANGUAGE, "apply": {"action": "set-colour"}})


def test_apply_needs_an_action_that_takes_input():
    with pytest.raises(ValidationError, match="input"):
        adapter({**LANGUAGE, "apply": {"action": "reindex"}})


def user(field="username", **more):
    return {
        "name": f"spotify_{field}",
        "label": f"Spotify {field}",
        "subscription": {"service": "spotify", "field": field},
        **more,
    }


def test_a_subscription_username_stays_what_it_says():
    found = adapter(user()).settings[0]
    assert found.type == SettingType.STRING
    assert found.subscription is not None
    assert found.subscription.service == "spotify"


def test_other_fields_make_the_setting_a_secret():
    found = adapter(user("password", type="string")).settings[0]
    assert found.type == SettingType.SECRET


@pytest.mark.parametrize("more", [{"generate": True}, {"template": "{x}"}])
def test_a_subscription_is_neither_generated_nor_composed(more):
    with pytest.raises(ValidationError, match="subscription"):
        adapter(user("password", type="secret", **more))


def test_known_services_and_fields_pass():
    catalog.check_subscriptions(adapter(user(), user("password")), SERVICES)


def test_an_unknown_service_is_refused():
    bad = user() | {"subscription": {"service": "napster", "field": "username"}}
    with pytest.raises(ValueError, match="napster"):
        catalog.check_subscriptions(adapter(bad), SERVICES)


def test_a_field_the_service_has_not_is_refused():
    bad = user() | {"subscription": {"service": "tmdb", "field": "password"}}
    with pytest.raises(ValueError, match="password"):
        catalog.check_subscriptions(adapter(bad), SERVICES)


def test_an_adapter_without_the_keys_is_written_as_before():
    for found in catalog.load_builtin().values():
        for setting in found.definition()["settings"]:
            assert "apply" not in setting
            assert "subscription" not in setting
    data = adapter({"name": "x", "label": "X"}).model_dump(mode="json")
    assert set(data["settings"][0]) == {
        "name", "label", "type", "default", "required", "help", "options", "env",
        "service", "also", "generate", "template",
    }  # fmt: skip


def test_the_keys_are_kept_where_they_are_said():
    setting = adapter(LANGUAGE, user()).definition()["settings"]
    assert setting[0]["apply"] == {"action": "set-language"}
    assert setting[1]["subscription"] == {"service": "spotify", "field": "username"}


def rt(*features):
    nodes = [Node(id="b", name="node-b", address="10.0.0.2", features=list(features))]
    return SimpleNamespace(
        demo=False,
        fleet=lambda: SimpleNamespace(nodes=lambda: nodes),
        store=SimpleNamespace(get=lambda kind, key: STORED.get((kind, key))),
    )


STORED: dict = {}


@pytest.mark.parametrize(
    ("setting", "feature"),
    [(LANGUAGE, catalog.APPLY_FEATURE), (user(), catalog.SUBSCRIPTION_FEATURE)],
)
@pytest.mark.parametrize("kind", ["adapter", pending.KIND, "workload"])
def test_what_says_a_key_waits_until_every_node_knows_it(setting, feature, kind):
    found = adapter(setting)
    data = (
        found.instantiate("w1", "notes", {"language": "de"}, {}).model_dump(mode="json")
        if kind == "workload"
        else found.model_dump(mode="json")
    )
    put = {"op": "put", "kind": kind, "id": "x", "data": data}
    with pytest.raises(holdback.HeldBack, match="node-b"):
        holdback.hold_back(rt(), put)
    holdback.hold_back(rt(feature), put)
    plain = adapter()
    data = (
        plain.instantiate("w1", "notes", {}, {}).model_dump(mode="json")
        if kind == "workload"
        else plain.model_dump(mode="json")
    )
    holdback.hold_back(rt(), {**put, "data": data})


def test_this_version_knows_subscriptions_but_does_not_apply_yet():
    assert catalog.SUBSCRIPTION_FEATURE == "adapter-setting-subscription"
    assert catalog.APPLY_FEATURE == "adapter-setting-apply"
    assert catalog.SUBSCRIPTION_FEATURE in runtime.FEATURES
    # Announced with the version that calls the action (docs/adapters.md).
    assert catalog.APPLY_FEATURE not in runtime.FEATURES


def test_an_application_that_says_it_already_goes_on_being_written():
    data = adapter(user()).instantiate("w1", "notes", {}, {}).model_dump(mode="json")
    put = {"op": "put", "kind": "workload", "id": "w1", "data": data}
    STORED[("workload", "w1")] = data
    try:
        holdback.hold_back(rt(), put)
    finally:
        STORED.clear()
