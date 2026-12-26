"""One described list of all settings (`GET /api/settings/index`): complete, honest about
who may change what, and never with the value of a secret."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import BaseModel

import settings_jobs
from opstend import notify, settings_index
from opstend.core.policy import Policy
from opstend.workloads.models import BackupPolicy, UpdateOptions
from opstend.zorec.settings import AISettings
from settings_jobs import SECRET, approve, index, saved
from test_access_matrix import accounts as accounts
from test_users import ADMIN_PW, PW, add, signed_in

client = settings_jobs.client
TYPES = {"text", "number", "yes-no", "choice", "list", "secret"}


def app_id(client: Any) -> str:
    return next(w["id"] for w in client.get("/api/workloads").json() if w["state"] == "running")


def test_every_entry_says_what_it_is(client: Any) -> None:
    for found in (index(client), index(client, app=app_id(client))):
        assert found
        for key, entry in found.items():
            assert entry["type"] in TYPES, key
            assert entry["name"] and entry["role"] in ("operator", "admin"), key
            assert {"help", "limits", "set", "source", "page", "by", "at_once"} <= entry.keys(), key
            assert entry["source"] in ("default", "person", "generated", "composed",
                                       "service", "subscription"), key  # fmt: skip
            if entry["type"] == "choice" and entry["value"] is not None:
                assert entry["value"] in [o["value"] for o in entry["limits"]["options"]], key


def leaves(model: type[BaseModel], data: Any, at: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    """Every single value a stored model holds."""
    out = []
    for key, value in data.items():
        if isinstance(value, dict):
            out += leaves(model, value, (*at, key))
        else:
            out.append((*at, key))
    return out


@pytest.mark.parametrize(
    ("group", "model"),
    [("automation", Policy), ("ai", AISettings), ("notifications", notify.Channel)],
)
def test_no_value_of_a_stored_model_is_missing_in_the_list(client: Any, group: str, model: Any):
    """A `PUT` is turned into the settings it changes: one the list does not hold would be
    lost without a word."""
    found = settings_index.GROUPS[group]
    described = [s.at for s in found.settings(client.rt, "", found.read(client.rt, "")) if s.at]
    assert len(described) == len(set(described))
    assert set(described) == set(leaves(model, model().model_dump(mode="json")))


def test_the_rules_of_an_application_are_all_in_its_list(client: Any) -> None:
    found = index(client, app=app_id(client))
    ids = {k.split("/", 2)[2] for k in found}
    assert {"updates/rule", "recovery/when-host-is-gone"} <= ids
    assert len([i for i in ids if i.startswith("updates/")]) == 1 + len(UpdateOptions.model_fields)
    assert len([i for i in ids if i.startswith("backup/")]) == len(BackupPolicy.model_fields)
    config = client.get(f"/api/workloads/{app_id(client)}/config").json()
    typed = [x["name"] for b in config["blocks"] if b["kind"] != "services" for x in b["items"]]
    assert {i.removeprefix("config/") for i in ids if i.startswith("config/")} == set(typed)


def test_no_secret_reaches_the_list(client: Any) -> None:
    channel = client.get("/api/notifications").json()
    channel = {k: v for k, v in channel.items() if k != "has_token"}
    saved(client, client.put("/api/notifications", json={**channel, "token": SECRET}))
    every = [index(client)] + [
        index(client, app=w["id"]) for w in client.get("/api/workloads").json()
    ]
    assert SECRET not in json.dumps(every)
    assert every[0]["notifications/token"]["set"] is True
    for found in every:
        for key, entry in found.items():
            if entry["type"] == "secret":
                assert entry["value"] is None and entry["by"] == "person", key
    assert "secret_id" not in json.dumps(every)


def test_who_may_not_see_a_page_sees_no_values_of_it(accounts: Any) -> None:
    app, _ = accounts
    boss = signed_in(app, "boss", ADMIN_PW)
    add(boss, "looker", "viewer")
    looker = index(signed_in(app, "looker", PW, "10.1.0.4"))
    assert looker.keys() == index(boss).keys()
    assert looker["automation/kill-switch"]["value"] is False  # GET /api/policy is for viewers
    hidden = looker["notifications/topic"]
    assert hidden["hidden"] is True and hidden["value"] is None and hidden["set"] is None


def test_what_only_a_person_changes_says_so(client: Any) -> None:
    found = index(client)
    for key in ("api/token-rights", "ai/share-typed", "secrets/unsealing"):
        assert found[key]["by"] == "person", key
        r = client.post("/api/settings/changes", json={"changes": {key: True}})
        assert r.status_code == 403, key
    assert found["automation/kill-switch"]["at_once"] == [True]


def test_several_settings_change_in_one_job(client: Any) -> None:
    changes = {"automation/window/duration": 120, "catalog/look-hours": 12, "ai/enabled": True}
    before = index(client)
    r = client.post("/api/settings/changes", json={"changes": changes})
    assert r.status_code == 200, r.text
    job = r.json()
    assert len(job["steps"]) == 3
    text = " ".join(s["effect"] for s in job["steps"])
    assert "180 → 120" in text and "6 → 12" in text and "no → yes" in text
    assert {k: index(client)[k]["value"] for k in changes} == {
        k: before[k]["value"] for k in changes
    }
    assert approve(client, job)["state"] == "succeeded"
    after = index(client)
    assert {k: after[k]["value"] for k in changes} == changes
    assert after["catalog/look-hours"]["source"] == "person"


def test_the_update_rule_and_router_of_a_machine_change_in_one_job(client: Any) -> None:
    rt = client.rt
    host = next(h for h in rt.store.list("host") if h["platform"] == "linux")
    rt.machines = {host["id"]: object()}  # managed
    ids = [f"hosts/{host['id']}/updates", f"hosts/{host['id']}/router"]
    r = client.post("/api/settings/changes", json={"changes": {ids[0]: "manual", ids[1]: True}})
    assert r.status_code == 200, r.text
    (step,) = r.json()["steps"]  # one machine: one step that names both
    assert "manual" in step["effect"].lower() or "Only when I start them" in step["effect"]
    assert "yes" in step["effect"]


@pytest.mark.parametrize(
    ("changes", "says"),
    [
        ({"automation/no-such": 1}, "automation/no-such"),
        ({"automation/window/duration": 1}, "Duration"),
        ({"automation/window/duration": "soon"}, "Duration"),
        ({"automation/security/timing": "never"}, "When security updates install"),
        ({"catalog/look-hours": 99}, "24"),
        ({"ai/active": "nobody"}, "nobody"),
        ({}, ""),
    ],
)
def test_what_cannot_be_is_refused_with_a_reason(client: Any, changes: Any, says: str) -> None:
    r = client.post("/api/settings/changes", json={"changes": changes})
    assert r.status_code in (404, 409, 422), r.text
    assert says in str(r.json()["detail"])
    assert client.get("/api/settings/index").json()
    assert not [j for j in client.rt.engine.list() if j.steps[0].action == "settings.change"]


def test_what_is_so_already_makes_no_job(client: Any) -> None:
    r = client.post("/api/settings/changes", json={"changes": {"automation/kill-switch": False}})
    assert r.status_code == 409


def test_secrets_are_typed_by_a_person_and_wait_sealed(client: Any) -> None:
    refused = client.post("/api/settings/changes", json={"changes": {"notifications/token": "x"}})
    assert refused.status_code == 403
    r = client.post("/api/settings/changes", json={"secrets": {"notifications/token": SECRET}})
    assert r.status_code == 200, r.text
    assert SECRET not in r.text
    assert SECRET not in json.dumps(client.rt.store.dump(), default=str)
    assert index(client)["notifications/token"]["set"] is False
    assert approve(client, r.json())["state"] == "succeeded"
    assert index(client)["notifications/token"]["set"] is True
    assert client.rt.notification_token() == SECRET
    assert client.rt.store.list("settings_waiting") == []


def test_a_rejected_job_leaves_no_secret_behind(client: Any) -> None:
    r = client.post("/api/settings/changes", json={"secrets": {"notifications/token": SECRET}})
    assert len(client.rt.store.list("settings_waiting")) == 1
    client.post(f"/api/jobs/{r.json()['id']}/reject", json={"reason": ""})
    assert client.rt.store.list("settings_waiting") == []
    assert index(client)["notifications/token"]["set"] is False


def test_a_setting_of_an_application_is_tried_on_a_copy_as_before(client: Any) -> None:
    for w in client.get("/api/workloads").json():
        for key, entry in index(client, app=w["id"]).items():
            if "/config/" in key and entry["type"] == "text" and not entry["why_not"]:
                r = client.post("/api/settings/changes", json={"changes": {key: "changed-here"}})
                if r.status_code == 200:
                    assert r.json()["steps"][0]["action"] == "workload.configure"
                    return
    raise AssertionError("the demo has no such setting")


def test_a_newer_request_takes_the_place_of_the_one_that_waits(client: Any) -> None:
    ask = lambda n: client.post(  # noqa: E731
        "/api/settings/changes", json={"changes": {"catalog/look-hours": n}}
    ).json()
    first, second = ask(3), ask(4)
    assert client.get(f"/api/jobs/{first['id']}").json()["job"]["state"] == "cancelled"
    assert client.get(f"/api/jobs/{second['id']}").json()["job"]["state"] == "awaiting_approval"


def test_changed_meanwhile_means_a_new_preview(client: Any) -> None:
    job = client.post("/api/settings/changes", json={"changes": {"catalog/look-hours": 3}}).json()
    client.rt.store.set_meta("catalog.look", '{"interval_hours": 9}')
    r = client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert r.status_code == 409


# -- a choice among what the same change sets ------------------------------------------


def sources(client: Any) -> list[dict[str, Any]]:
    return list(index(client)["ai/providers"]["value"])


NEW = {"id": "attic", "label": "Attic", "kind": "ollama", "url": "http://10.0.0.9:11434"}
USES = [
    ("ai/active", "attic"),
    ("ai/fallback", "attic"),
    ("ai/search/sources", ["attic"]),
]


@pytest.mark.parametrize(("key", "value"), USES)
def test_a_new_model_source_is_used_by_the_change_that_adds_it(
    client: Any, key: str, value: Any
) -> None:
    changes = {"ai/providers": [*sources(client), NEW], key: value}
    r = client.post("/api/settings/changes", json={"changes": changes})
    assert r.status_code == 200, r.text
    assert "Attic" in r.json()["steps"][0]["effect"]
    assert approve(client, r.json())["state"] == "succeeded"
    assert index(client)[key]["value"] == value


@pytest.mark.parametrize(("key", "value"), USES)
def test_zorec_prepares_a_new_model_source_and_its_use_in_one_job(
    client: Any, key: str, value: Any
) -> None:
    body = {"changes": {"ai/providers": [*sources(client), NEW], key: value}}
    assert client.post("/api/settings/changes/check", json=body).status_code == 200
    offer = {"tool": "prepare_setting", "arguments": body}
    r = client.post("/api/zorec/prepare", json=offer)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize(
    ("key", "value"),
    [("ai/active", "cellar"), ("ai/fallback", "cellar"), ("ai/search/sources", ["cellar"])],
)
def test_a_source_the_same_change_removes_cannot_be_used(client: Any, key: str, value: Any) -> None:
    assert "cellar" in [s["id"] for s in sources(client)]
    changes = {"ai/providers": [NEW], "ai/active": None, "ai/fallback": None, key: value}
    r = client.post("/api/settings/changes", json={"changes": changes})
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert "cellar" in detail and ("possible" in detail), detail
    assert not client.rt.engine.list(open_only=True) or all(
        j.steps[0].action != "settings.change" for j in client.rt.engine.list(open_only=True)
    )


@pytest.mark.parametrize("key", ["ai/active", "ai/fallback", "ai/search/sources"])
def test_an_unknown_source_stays_refused_beside_a_new_one(client: Any, key: str) -> None:
    value: Any = ["nobody"] if key.endswith("sources") else "nobody"
    changes = {"ai/providers": [*sources(client), NEW], key: value}
    r = client.post("/api/settings/changes", json={"changes": changes})
    assert r.status_code == 422, r.text
    assert "nobody" in r.json()["detail"]


def test_model_sources_that_are_none_are_refused_with_a_reason(client: Any) -> None:
    for wrong in (["x"], [{"label": "no id"}], "x", [None]):
        changes = {"ai/providers": wrong, "ai/active": "attic"}
        r = client.post("/api/settings/changes", json={"changes": changes})
        assert r.status_code == 422, (wrong, r.text)


# -- no value of a wrong shape breaks the server --------------------------------------

NONSENSE: list[Any] = [{"a": {"b": []}}, [[1]], [{}], [None]]
# Of each kind, what no setting of it takes.
WRONG: dict[str, list[Any]] = {
    "yes-no": ["x", 1, None, [], *NONSENSE],
    "number": ["x", True, [], *NONSENSE],
    "text": [None, [], *NONSENSE],
    "choice": ["no-such-choice", 12345, [], *NONSENSE],
    "list": ["x", 5, True, None, *NONSENSE],
}
NOT_OBJECTS: list[Any] = [
    ["x"], [5], [[]], [{"label": "no id"}], [{"id": []}], [{"id": {}, "label": []}],
    [{"id": "a", "label": {"b": 1}, "kind": []}],
]  # fmt: skip
SENTENCE = {"yes-no": "Yes or no (true or false) is needed.", "number": "A number is needed."}


def test_no_setting_answers_a_value_of_a_wrong_shape_with_a_server_error(client: Any) -> None:
    listed = index(client)
    for w in client.get("/api/workloads").json():
        listed |= index(client, app=w["id"])
    assert {e["type"] for e in listed.values()} == {*WRONG, "secret"}
    wrong: list[str] = []
    for key, entry in listed.items():
        kind, limits = entry["type"], entry["limits"]
        values = list(WRONG.get(kind, ["x", {}]))  # a secret is never taken this way
        if limits.get("items") == "object":
            values += NOT_OBJECTS
        for value in values:
            if value is None and limits.get("empty"):
                continue
            for path in ("/api/settings/changes", "/api/settings/changes/check"):
                try:
                    r = client.post(path, json={"changes": {key: value}})
                except Exception as exc:  # what a running server answers with 500
                    wrong.append(f"{key}={value!r} {path}: {type(exc).__name__}: {exc}")
                    continue
                # 409: it is so already, or cannot be changed now.
                if r.status_code not in (403, 409, 422):
                    wrong.append(f"{key}={value!r} {path}: {r.status_code} {r.text[:200]}")
                elif (
                    r.status_code == 422
                    and kind in SENTENCE
                    and not isinstance(r.json()["detail"], list)
                ):
                    if SENTENCE[kind] not in r.json()["detail"]:
                        wrong.append(f"{key}={value!r}: {r.json()['detail']}")
    assert not wrong, f"{len(wrong)}:\n" + "\n".join(wrong[:60])


# -- the settings of an application are held to their adapter's kinds (#807) ----------
def test_a_setting_of_an_application_takes_only_its_kind(client: Any) -> None:
    app = "media-library"
    number = f"apps/{app}/config/max_streams"
    for path in ("/api/settings/changes", "/api/settings/changes/check"):
        r = client.post(path, json={"changes": {number: {"a": []}}})
        assert r.status_code == 422, r.text
        assert "A number is needed." in r.json()["detail"]
    for name, value in (("max_streams", "many"), ("guests", "maybe"), ("guests", None)):
        r = client.post(f"/api/workloads/{app}/settings", json={"settings": {name: value}})
        assert r.status_code == 422, (name, value, r.text)
    # What the pages send stays possible: a number as text, yes or no as true or false.
    r = client.post(f"/api/workloads/{app}/settings", json={"settings": {"max_streams": "7"}})
    assert r.status_code == 200, r.text
    # Yes or no as text is read whatever its case, so it is taken in any case too.
    r = client.post(f"/api/workloads/{app}/settings", json={"settings": {"guests": "True"}})
    assert r.status_code == 200, r.text


def test_checking_an_applications_secret_refuses_as_the_change_does(client: Any) -> None:
    key = "apps/media-library/config/mail_password"
    r = client.post("/api/settings/changes/check", json={"changes": {key: "x"}})
    assert r.status_code == 403, r.text


def test_a_waiting_job_with_a_value_of_the_wrong_shape_fails_and_changes_nothing(
    client: Any,
) -> None:
    app = "media-library"
    r = client.post(f"/api/workloads/{app}/settings", json={"settings": {"max_streams": 7}})
    assert r.status_code == 200, r.text
    rt = client.rt
    # A job as an earlier version made it: nothing looked at the shape then.
    job = rt.engine.get(r.json()["id"])
    job.steps[0].params["settings"] = {"max_streams": {"a": []}}
    job.fingerprint = rt.engine._fingerprint(job)  # previewed with that value
    client.portal.call(rt.engine._save, job)
    before = rt.store.get("workload", app)["settings"]
    done = approve(client, client.get(f"/api/jobs/{job.id}").json()["job"])
    assert done["state"] == "failed", done
    assert "A number is needed." in str(done)
    assert rt.store.get("workload", app)["settings"] == before


# -- the same at installation (#830) -------------------------------------------


@pytest.mark.parametrize("path", ["/api/workloads", "/api/workloads/preview"])
def test_an_installation_takes_only_values_of_their_kind(client: Any, path: str) -> None:
    adapter = client.rt.store.get("workload", "media-library")["adapter"]
    request = {"adapter": adapter, "id": "second", "name": "Second", "host": ""}
    for name, value, sentence in (
        ("max_streams", "many", "A number is needed."),
        ("guests", "maybe", "Yes or no (true or false) is needed."),
    ):
        r = client.post(path, json={**request, "settings": {name: value}})
        assert r.status_code == 422, (name, r.text)
        assert sentence in r.json()["detail"]
    assert client.rt.store.get("workload", "second") is None


def test_a_stored_value_of_the_wrong_kind_does_not_hold_up_another_change(client: Any) -> None:
    """Only values given now are judged: what an earlier version stored stays."""
    rt = client.rt
    doc = rt.store.get("workload", "media-library")
    rt.store.put(
        "workload", "media-library", {**doc, "settings": {**doc["settings"], "guests": "maybe"}}
    )
    r = client.post(
        "/api/workloads/media-library/settings", json={"settings": {"max_streams": "7"}}
    )
    assert r.status_code == 200, r.text
    assert approve(client, r.json())["state"] == "succeeded"
