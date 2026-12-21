"""The view of everything an application is given (docs/design-app-config.md): every
adapter of today shows up complete, without a change to it, and never with a secret's
value."""

import json

import pytest
import yaml

from opstend.workloads import catalog, config_view
from opstend.workloads.catalog import Adapter

BAO = {"path": "opstend/apps/w1/", "state": "ready"}

BASE = """
id: notes
name: Notes
version: "1.0.0"
description: Keeps notes.
services:
  - name: web
    image: docker.io/traefik/whoami:v1.11
    ports: [{container: 80, exposure: lan}]
  - name: db
    image: docker.io/library/postgres:17
network: {egress: none}
tests:
  - {name: Answers, service: web, port: 80}
files:
  - {service: web, path: /etc/notes.ini, content: "title={title}\\n"}
actions:
  - id: set-language
    label: Set the language
    service: web
    command: [set-language]
    input: {type: object, properties: {value: {type: string}}}
settings:
  - {name: title, label: Title, default: Notes}
  - {name: pages, label: Pages, type: number, default: 10, env: PAGES}
  - {name: public, label: Public, type: boolean, default: false, env: PUBLIC, service: web}
  - {name: language, label: Language, type: select, options: [de, en], default: en,
     apply: {action: set-language}}
  - {name: admin_password, label: Admin password, type: secret, env: ADMIN_PASSWORD,
     required: true}
  - {name: db_password, label: Database password, type: secret, generate: true,
     env: DB_PASSWORD, also: [{env: POSTGRES_PASSWORD, service: db}]}
  - {name: db_url, label: Database URL, type: secret, env: DATABASE_URL, service: web,
     template: "postgres://notes:{db_password}@db/notes"}
"""

PLAIN = "s3cr3t-typed-value"


def notes(**more):
    return Adapter.model_validate({**yaml.safe_load(BASE), **more})


def installed(adapter, values=None, secret_ids=None):
    w = adapter.instantiate("w1", "notes", values or {}, secret_ids or {})
    w.adapter_version = adapter.version
    return w


def items(found, kind):
    block = next((b for b in found["blocks"] if b["kind"] == kind), {"items": []})
    return {i["name"]: i for i in block["items"]}


def look(w, adapter, catalog_adapter=None, **more):
    return config_view.view(
        w,
        adapter,
        catalog_adapter,
        secrets=more.get("secrets", {}),
        services=more.get("services", []),
        history=more.get("history", []),
        openbao=BAO,
    )


IDS = {"admin_password": "sec-a", "db_password": "sec-d", "db_url": "sec-u"}


def test_the_blocks_and_origins():
    adapter = notes()
    w = installed(adapter, {"pages": 20, "public": True}, IDS)
    held = {"sec-a": {"updated_at": "2026-12-20T10:00:00Z"}, "sec-d": {}, "sec-u": {}}
    found = look(w, adapter, secrets=held)
    settings, secrets = items(found, "settings"), items(found, "secrets")
    assert list(settings) == ["title", "pages", "public", "language"]
    assert settings["pages"]["value"] == 20
    assert settings["pages"]["origin"] == "person"
    assert settings["public"]["value"] is True
    assert settings["title"]["origin"] == "default"
    assert settings["title"]["value"] == "Notes"
    assert secrets["admin_password"]["origin"] == "person"
    assert secrets["admin_password"]["changed_at"] == "2026-12-20T10:00:00Z"
    assert secrets["db_password"]["origin"] == "generated"
    assert secrets["db_password"]["revealable"] is True
    assert secrets["db_password"]["editable"] is False
    assert secrets["db_password"]["why_not"]
    assert secrets["db_url"]["origin"] == "composed"
    assert secrets["db_url"]["revealable"] is False
    assert found["openbao"] == BAO
    assert found["needs"] == []


def test_a_value_set_by_a_person_is_theirs_unless_it_is_the_default():
    adapter = notes()
    # A job wrote language=de: it differs from the default en, so a person set it.
    found = look(installed(adapter, {"language": "de"}, IDS), adapter)
    assert items(found, "settings")["language"]["origin"] == "person"
    # Setting it back to en leaves nothing that differs: it reads as the default.
    found = look(installed(adapter, {"language": "en"}, IDS), adapter)
    assert items(found, "settings")["language"]["origin"] == "default"


def test_a_secret_value_is_always_null():
    adapter = notes()
    w = installed(adapter, {}, IDS)
    found = look(w, adapter, secrets={i: {} for i in IDS.values()})
    for item in items(found, "secrets").values():
        assert item["value"] is None
        assert item["set"] is True
    assert PLAIN not in json.dumps(found)


def test_a_required_secret_that_is_missing_needs_a_person():
    adapter = notes()
    # Its stored secret was lost (a restore without it).
    w = installed(adapter, {}, IDS)
    found = look(w, adapter, secrets={"sec-d": {}, "sec-u": {}})
    assert [(n["name"], n["kind"]) for n in found["needs"]] == [("admin_password", "missing")]
    assert found["needs"][0]["text"]
    assert items(found, "secrets")["admin_password"]["set"] is False


def test_where_each_value_goes():
    adapter = notes()
    found = look(installed(adapter, {}, IDS), adapter)
    settings, secrets = items(found, "settings"), items(found, "secrets")
    assert settings["title"]["targets"] == [
        {"kind": "file", "name": "/etc/notes.ini", "service": "web"}
    ]
    assert settings["public"]["targets"] == [{"kind": "env", "name": "PUBLIC", "service": "web"}]
    assert settings["language"]["targets"] == [
        {"kind": "action", "name": "set-language", "service": "web"}
    ]
    assert secrets["db_password"]["targets"] == [
        {"kind": "env", "name": "DB_PASSWORD", "service": None},
        {"kind": "env", "name": "POSTGRES_PASSWORD", "service": "db"},
    ]


def test_a_setting_of_a_newer_version_is_shown_greyed():
    running = notes()
    newer = notes(version="1.1.0")
    newer.settings.append(catalog.Setting(name="motto", label="Motto", required=True, default=None))
    w = installed(running, {}, IDS)
    found = look(w, running, newer, secrets={i: {} for i in IDS.values()})
    motto = items(found, "settings")["motto"]
    assert motto["editable"] is False
    assert "1.1.0" in motto["why_not"]
    assert [n["kind"] for n in found["needs"]] == ["newer"]


def test_an_application_whose_adapter_is_gone_still_shows_what_it_holds():
    adapter = notes()
    w = installed(adapter, {"pages": 20}, IDS)
    found = look(w, None)
    assert items(found, "settings")["pages"]["value"] == 20
    assert set(items(found, "secrets")) >= {"ADMIN_PASSWORD", "DB_PASSWORD"}
    assert all(not i["editable"] for b in found["blocks"] for i in b["items"])


def test_connected_services():
    from opstend.workloads import uses
    from opstend.workloads.models import Use, Wired

    adapter = notes()
    w = installed(adapter, {}, IDS)
    w.uses = [Use(slot="vulnerability-data"), Use(slot="ai-model")]
    w = uses.apply(w, [Wired(slot="vulnerability-data", url="https://10.0.0.5:8444",
                             provider="advisories", address="10.0.0.5", port=8444,
                             key_name="opstend-w1", secret_id="sec-key")])  # fmt: skip
    status = [
        {"service": "vulnerability-data", "title": "Vulnerability data", "required": False,
         "connected": True, "url": "https://10.0.0.5:8444", "scope": None, "may": ""},
        {"service": "ai-model", "title": "AI models", "required": False, "connected": False,
         "url": None, "scope": None, "may": "", "text": "There is no AI model service yet."},
    ]  # fmt: skip
    found = config_view.view(
        w, adapter, None, secrets={}, services=status, history=[], openbao=BAO,
        providers={"advisories": "Advisories"},
    )  # fmt: skip
    connected, missing = items(found, "services").values()
    assert connected["origin"] == "service" and connected["editable"] is False
    assert connected["set"] is True
    assert connected["value"] == "Advisories (https://10.0.0.5:8444)"
    assert {t["name"] for t in connected["targets"]} == {
        "OPSTEND_VULNERABILITY_DATA_URL",
        "OPSTEND_VULNERABILITY_DATA_TOKEN",
    }
    assert missing["set"] is False and missing["value"] is None
    assert missing["help"] == "There is no AI model service yet."
    # The key it was given is no secret of the adapter's: it is not listed as one.
    assert "OPSTEND_VULNERABILITY_DATA_TOKEN" not in items(found, "secrets")


@pytest.mark.parametrize("found", sorted(catalog.load_builtin().values(), key=lambda a: a.id),
                         ids=lambda a: a.id)  # fmt: skip
def test_every_catalog_adapter_shows_up_complete(found):
    values = {s.name: s.options[0] if s.options else "x" for s in found.settings
              if s.type != "secret" and s.type != "boolean" and s.type != "number"}  # fmt: skip
    ids = {s.name: f"sec-{s.name}" for s in found.settings if s.type == "secret"}
    w = installed(found, values, ids)
    view = look(w, found)
    shown = [i["name"] for b in view["blocks"] if b["kind"] != "services" for i in b["items"]]
    assert sorted(shown) == sorted(s.name for s in found.settings)
    json.dumps(view)  # it is an answer of the API


def test_history_names_without_values():
    jobs = [
        {"id": "j1", "state": "succeeded", "requested_by": "anna",
         "updated_at": "2026-12-20T10:00:00Z",
         "steps": [{"action": "workload.configure",
                    "params": {"workload": "w1", "settings": {"title": "Mine"},
                               "secrets": {"admin_password": "sec-new"}}}]},
        {"id": "j2", "state": "rolled_back", "requested_by": "ben",
         "updated_at": "2026-12-21T10:00:00Z",
         "steps": [{"action": "workload.configure",
                    "params": {"workload": "w1", "settings": {"pages": "5"}, "secrets": {}}}]},
        {"id": "j3", "state": "running", "requested_by": "ben",
         "steps": [{"action": "workload.configure", "params": {"workload": "w1"}}]},
        {"id": "j4", "state": "failed", "requested_by": "ben",
         "steps": [{"action": "workload.configure", "params": {"workload": "other"}}]},
    ]  # fmt: skip
    found = config_view.history_of(jobs, "w1")
    assert [(e["job"], e["state"], e["by"]) for e in found] == [
        ("j2", "taken_back", "ben"),
        ("j1", "done", "anna"),
    ]
    assert found[1]["settings"] == ["title"]
    assert found[1]["secrets"] == ["admin_password"]
    assert "Mine" not in json.dumps(found)
    assert "sec-new" not in json.dumps(found)
    adapter = notes()
    view = look(installed(adapter, {}, IDS), adapter, history=found)
    assert items(view, "settings")["title"]["changed_at"] == "2026-12-20T10:00:00Z"
