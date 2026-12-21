"""`GET /api/workloads/{id}/config` on the demo system: every application answers, a
viewer may read it, and no secret's value is ever part of the answer."""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from opstend import openbao, secretstore
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import config_view
from test_users import PW, add, signed_in


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def values_of_secrets(rt):
    values = [rt.vault.reveal(doc["id"]) for doc in rt.store.list("secret")]
    return [v for v in values if len(v) >= 6]


def test_every_application_answers_without_a_secret_value(client):
    hidden = values_of_secrets(client.rt)
    assert hidden, "the demo holds secrets"
    for doc in client.rt.store.list("workload"):
        r = client.get(f"/api/workloads/{doc['id']}/config")
        assert r.status_code == 200, (doc["id"], r.text)
        found = r.json()
        where = {"path": f"opstend/apps/{doc['id']}/", "state": "ready"}
        if doc["id"] == "openbao":  # its own key cannot lie in it
            where = {"path": "", "state": "none"}
        assert found["openbao"] == where
        text = json.dumps(found)
        for value in hidden:
            assert value not in text, doc["id"]
        for block in found["blocks"]:
            assert block["kind"] in config_view.BLOCKS
            for item in block["items"]:
                if item["type"] == "secret":
                    assert item["value"] is None


def test_a_viewer_may_read_it(client):
    add(client, "vera", "viewer")
    viewer = signed_in(client.app, "vera", PW)
    w = client.rt.store.list("workload")[0]["id"]
    assert viewer.get(f"/api/workloads/{w}/config").status_code == 200
    assert viewer.get("/api/workloads/nope/config").status_code == 404


def test_it_answers_while_openbao_is_down(client, monkeypatch):
    monkeypatch.setattr(config_view, "openbao_state", lambda rt: "down")
    w = client.rt.store.list("workload")[0]["id"]
    found = client.get(f"/api/workloads/{w}/config").json()
    assert found["openbao"]["state"] == "down"
    assert found["blocks"]


def fleet(active=True, demo=False):
    return SimpleNamespace(demo=demo, store=None, active=active)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (openbao.Status(True, False), "ready"),
        (openbao.Status(True, True), "sealed"),
        (openbao.Unavailable("connection refused"), "down"),
    ],
)
def test_the_state_of_openbao(monkeypatch, status, expected):
    def answer():
        if isinstance(status, Exception):
            raise status
        return status

    monkeypatch.setattr(secretstore, "load", lambda rt: secretstore.Settings(active=True))
    monkeypatch.setattr(secretstore, "client", lambda rt, s: SimpleNamespace(status=answer))
    assert config_view.openbao_state(fleet()) == expected


def test_without_openbao_the_state_is_none(monkeypatch):
    monkeypatch.setattr(secretstore, "load", lambda rt: secretstore.Settings())
    assert config_view.openbao_state(fleet()) == "none"


def test_the_demo_shows_every_kind_of_value(client):
    found = client.get("/api/workloads/media-library/config").json()
    kinds = [b["kind"] for b in found["blocks"]]
    assert kinds == ["settings", "secrets", "subscriptions", "services"]
    items = {i["name"]: i for b in found["blocks"] for i in b["items"]}
    assert {items[n]["type"] for n in ("language", "max_streams", "guests")} == {
        "select", "number", "boolean",
    }  # fmt: skip
    assert items["theme"]["editable"] is False and items["theme"]["why_not"]
    assert items["admin_password"]["revealable"] is True
    assert items["database_url"]["origin"] == "composed"
    assert items["tmdb_key"]["origin"] == "subscription"
    # Bound to the household's entry, found there and the same as it holds.
    tmdb = items["tmdb_key"]["subscription"]
    assert (tmdb["service"], tmdb["field"], tmdb["bound_to"]) == ("tmdb", "api_key", "household")
    assert tmdb["found_in"] == "openbao-household"
    assert tmdb["state"] is None and tmdb["note"] is None
    # Connected to the demo's vulnerability data service; the demo fleet has no AI models.
    assert items["vulnerability-data"]["set"] is True
    assert items["vulnerability-data"]["value"].startswith("Advisories (https://")
    assert items["ai-model"]["set"] is False and items["ai-model"]["help"]
    assert [(n["name"], n["kind"]) for n in found["needs"]] == [("mail_password", "missing")]
    assert [h["state"] for h in found["history"]] == ["failed", "taken_back", "done"]
    # The generated one can be revealed in the demo too.
    shown = client.post("/api/workloads/media-library/secrets/admin_password/reveal")
    assert shown.status_code == 200 and shown.json()["value"]


def test_the_overview_lists_every_application_those_that_need_a_person_first(client):
    rows = client.get("/api/secrets/applications").json()["applications"]
    live = [d for d in client.rt.store.list("workload") if d.get("state") != "removed"]
    assert {r["id"] for r in rows} == {d["id"] for d in live}
    assert rows[0]["id"] == "media-library" and rows[0]["state"] == "needs_you"
    assert rows[0]["needs"][0]["name"] == "mail_password"
    # Settings as the tab shows them, with the one the newer version brings. Secrets as
    # they are held: four of its own (the mail password is lost) and the key of the
    # vulnerability data service.
    assert (rows[0]["settings"], rows[0]["secrets"], rows[0]["subscriptions"]) == (6, 5, 1)
    order = [config_view.ORDER[r["state"]] for r in rows]
    assert order == sorted(order)
    # Needing a person is rare and true: only the lost password.
    assert [r["id"] for r in rows if r["state"] == "needs_you"] == ["media-library"]
    assert {r["state"] for r in rows} == {"needs_you", "complete"}


def test_the_overview_counts_what_the_secrets_page_counts(client):
    rows = client.get("/api/secrets/applications").json()["applications"]
    page = client.get("/api/secrets").json()["secrets"]
    # OpenBao's own key is OpsTend's access data: never in OpenBao, nothing to wait for.
    own = next(r for r in rows if r["id"] == "openbao")
    assert (own["path"], own["secrets"]) == ("", 1)
    assert sum(r["secrets"] for r in rows if r["id"] != "openbao") == page["total"]


def test_the_overview_says_what_waits_while_openbao_is_down(client, monkeypatch):
    monkeypatch.setattr(config_view, "openbao_state", lambda rt: "down")
    rows = client.get("/api/secrets/applications").json()["applications"]
    media = next(r for r in rows if r["id"] == "media-library")
    assert media["state"] == "waits"


def test_the_overview_is_for_administrators(client):
    add(client, "olga", "operator")
    operator = signed_in(client.app, "olga", PW)
    assert operator.get("/api/secrets/applications").status_code == 403


def test_the_export_never_holds_a_secret(client):
    found = client.get("/api/workloads/media-library/config/export").json()
    assert found["adapter"] == "media-library" and found["adapter_version"] == "1.2.0"
    assert found["settings"] == {
        "library_name": "Family films", "language": "de", "max_streams": "3",
        "guests": "false", "admin_email": "anna@example.org",
    }  # fmt: skip
    assert found["left_out"] == sorted(
        ["tmdb_key", "mail_password", "admin_password", "db_password", "database_url"]
    )
    text = json.dumps(found)
    for value in values_of_secrets(client.rt):
        assert value not in text


def test_an_export_given_back_changes_nothing(client):
    found = client.get("/api/workloads/media-library/config/export").json()
    again = client.post(
        "/api/workloads/media-library/settings", json={"settings": found["settings"]}
    )
    assert again.status_code == 409 and "Nothing would change" in again.json()["detail"]


def test_a_viewer_may_not_export(client):
    add(client, "vera", "viewer")
    viewer = signed_in(client.app, "vera", PW)
    assert viewer.get("/api/workloads/media-library/config/export").status_code == 403
