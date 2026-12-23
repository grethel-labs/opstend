"""The earlier `PUT`s of settings: each prepares a job that shows what changes, changes
nothing before a person approved it, and then leaves what the `PUT` left before."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

import settings_jobs
from opstend import settings_change
from opstend.ai_tools import bridge, catalog
from opstend.api.auth import Role, Session
from opstend.config import Config
from opstend.core.jobs import PERSON, JobError
from opstend.runtime import Runtime
from opstend.secrets import Vault
from settings_jobs import SECRET, approve, index, saved, waits
from test_access_matrix import accounts as accounts
from test_update_rule import ai_of
from test_users import ADMIN_PW, PW, add, signed_in

client = settings_jobs.client
APP = "/api/workloads/kuma"


def policy(client: Any) -> dict[str, Any]:
    p = client.get("/api/policy").json()
    p["budget"]["max_actions"] += 1
    p["window"]["days"] = ["sat"]
    p["autonomy"]["patch"] = "observe"
    return dict(p)


def zorec(client: Any) -> dict[str, Any]:
    settings = client.get("/api/zorec/settings").json()["settings"]
    settings["execution"]["rounds"] = 7
    settings["selection"]["include"] = ["qwen*"]
    return {"settings": settings}


def linux(client: Any) -> str:
    return str(next(h["id"] for h in client.get("/api/hosts").json() if h["platform"] == "linux"))


CASES: dict[str, tuple[str, Any, Any]] = {
    # path: (what it sends, where the result is read, what must be there)
    "/api/policy": (policy, lambda c: c.get("/api/policy").json(), policy),
    "/api/zorec/settings": (
        zorec, lambda c: c.get("/api/zorec/settings").json()["settings"],
        lambda c: zorec(c)["settings"],
    ),
    "/api/apps/update-default": (
        {"policy": "ask", "options": {"majors": True}},
        lambda c: c.get("/api/apps/update-default").json(),
        {"policy": "ask",
         "options": {"majors": True, "wider_rights": False, "marked_fixes": False}},
    ),
    "/api/catalog/look": (
        {"interval_hours": None}, lambda c: c.get("/api/catalog/look").json(),
        {"interval_hours": None},
    ),
    "/api/relocation/settings": (
        {"hold_days": 3}, lambda c: c.rt.store.get("relocation_settings", "default")
        or c.get("/api/relocation").json()["hold_days"], None,
    ),
    f"{APP}/update-policy": (
        {"updates": "off"}, lambda c: c.rt.store.get("workload", "kuma")["updates"], "off",
    ),
    f"{APP}/recovery-policy": (
        {"recovery": "off"}, lambda c: c.rt.store.get("workload", "kuma")["recovery"], "off",
    ),
    f"{APP}/backup-policy": (
        {"every_hours": 100, "keep": 3, "outside": "none"},
        lambda c: {k: c.rt.store.get("workload", "kuma")["backup"][k]
                   for k in ("every_hours", "keep", "outside")},
        {"every_hours": 100, "keep": 3, "outside": "none"},
    ),
}  # fmt: skip


@pytest.mark.parametrize("path", CASES)
def test_a_put_waits_and_then_does_what_it_did(client: Any, path: str) -> None:
    body, read, wanted = CASES[path]
    body = body(client) if callable(body) else body
    wanted = wanted(client) if callable(wanted) else wanted
    before = read(client)
    answer = client.put(path, json=body)
    job = waits(client, answer)
    assert read(client) == before, "nothing changes before the approval"
    assert all("→" in s["effect"] for s in job["steps"]), job["steps"]
    assert approve(client, job)["state"] == "succeeded"
    if path == "/api/relocation/settings":
        assert client.get("/api/relocation").json()["hold_days"] == 3
    else:
        assert read(client) == wanted
    # The same once more has nothing to do, and answers as before.
    again = client.put(path, json=body)
    assert again.status_code == 200, again.text
    assert "job" not in again.json()


def test_the_put_of_the_host_and_the_entry(client: Any) -> None:
    host = linux(client)
    r = client.put(f"/api/hosts/{host}/update-mode", json={"updates": "manual"})
    assert r.json()["chosen"] == "auto", "the old form, with what still holds"
    saved(client, r)
    assert client.get(f"/api/hosts/{host}").json()["update_mode"]["chosen"] == "manual"
    busy = client.put("/api/public-entry/external", json={"enabled": True})
    assert busy.status_code == 409, "the demo runs an entry of its own"


def test_the_preset_names_every_area_and_zorecs_permission(client: Any) -> None:
    job = waits(client, client.post("/api/policy/preset", json={"preset": "full"}))
    assert [s["params"]["group"] for s in job["steps"]] == ["automation", "ai"]
    assert client.rt.ai.capabilities["run"] is not True
    approve(client, job)
    assert client.rt.ai.capabilities["run"] is True
    assert set(client.get("/api/policy").json()["autonomy"].values()) == {"auto"}


def test_the_kill_switch_goes_on_at_once_and_off_by_a_job(client: Any) -> None:
    p = client.get("/api/policy").json()
    on = client.put("/api/policy", json={**p, "kill_switch": True})
    assert on.status_code == 200 and on.json()["kill_switch"] is True
    assert client.rt.policy.kill_switch is True
    off = client.put("/api/policy", json={**p, "kill_switch": False})
    job = waits(client, off)
    assert off.json()["kill_switch"] is True and client.rt.policy.kill_switch is True
    approve(client, job)
    assert client.rt.policy.kill_switch is False


def test_the_kill_switch_does_not_wait_for_what_is_saved_with_it(client: Any) -> None:
    changed = {**policy(client), "kill_switch": True}
    answer = client.put("/api/policy", json=changed)
    job = waits(client, answer)
    assert client.rt.policy.kill_switch is True and answer.json()["kill_switch"] is True
    assert "automation/kill-switch" not in job["steps"][0]["params"]["set"]
    r = client.post("/api/settings/changes", json={"changes": {"automation/kill-switch": False}})
    approve(client, r.json())
    r = client.post("/api/settings/changes", json={"changes": {"automation/kill-switch": True}})
    assert r.json() == {"applied": ["automation/kill-switch"], "job": None}


def test_a_program_switches_the_kill_switch_by_a_job_both_ways(client: Any) -> None:
    robot = ai_of(client.app)
    robot_admin = client.post("/api/tokens", json={"name": "s", "role": "admin", "days": 1})
    client.put("/api/tokens/settings", json={"connection_codes_and_automation": True})
    head = {"authorization": f"Bearer {robot_admin.json()['token']}"}
    for on in (True, False):
        body = {"changes": {"automation/kill-switch": on}}
        assert robot.post("/api/settings/changes", json=body).status_code == 403, "its role"
        r = client.post("/api/settings/changes", json=body, headers=head)
        assert r.json()["state"] == "awaiting_approval", r.text
        assert client.rt.policy.kill_switch is not on
        approve(client, r.json())
        assert client.rt.policy.kill_switch is on


def test_the_policy_never_approves_a_change_of_settings(client: Any) -> None:
    saved(client, client.post("/api/policy/preset", json={"preset": "full"}))
    waits(client, client.put("/api/catalog/look", json={"interval_hours": 2}))
    waits(client, client.put(f"{APP}/update-policy", json={"updates": "off"}))


def test_loosening_the_rule_for_marked_fixes_waits_for_a_person(client: Any) -> None:
    body = {"updates": "autonomous", "options": {"marked_fixes": True}}
    job = waits(client, client.put(f"{APP}/update-policy", json=body))
    assert job["steps"][0]["params"][PERSON] is True
    key = "apps/kuma/updates/marked-fixes"
    r = ai_of(client.app).post("/api/settings/changes", json={"changes": {key: True}})
    assert r.status_code == 403


def test_roles_stay_as_they_were(accounts: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(settings_change, "old_nodes", lambda *_a, **_k: [])
    app, _ = accounts
    boss = signed_in(app, "boss", ADMIN_PW)
    add(boss, "helper", "operator")
    add(boss, "looker", "viewer")
    helper = signed_in(app, "helper", PW, "10.1.0.4")
    looker = signed_in(app, "looker", PW, "10.1.0.5")
    ask = lambda who, key, v: who.post("/api/settings/changes", json={"changes": {key: v}})  # noqa: E731
    assert ask(looker, "apps/kuma/updates/rule", "off").status_code == 403
    assert ask(helper, "catalog/look-hours", 3).status_code == 403
    assert ask(helper, "apps/kuma/updates/wider-rights", True).status_code == 403
    mine = ask(helper, "apps/kuma/updates/rule", "off")
    assert mine.status_code == 200, mine.text
    # An operator approves what an operator could change; the rest is an administrator's.
    assert approve(helper, mine.json())["state"] == "succeeded"
    job = ask(boss, "catalog/look-hours", 3).json()
    body = {"fingerprint": job["fingerprint"]}
    assert helper.post(f"/api/jobs/{job['id']}/approve", json=body).status_code == 403


def test_a_node_of_an_earlier_version_is_named(client: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(settings_change, "old_nodes", lambda *_a, **_k: ["cellar"])
    r = client.put("/api/catalog/look", json={"interval_hours": 2})
    assert r.status_code == 409 and "cellar" in r.json()["detail"]
    p = client.get("/api/policy").json()
    on = client.put("/api/policy", json={**p, "kill_switch": True})
    assert on.status_code == 200 and client.rt.policy.kill_switch, "stopping never waits"


def test_a_key_of_a_model_source_is_never_shown(client: Any) -> None:
    body = zorec(client)
    body["settings"]["providers"].append(
        {"id": "far", "label": "Far", "kind": "openai", "url": "https://far.example/v1"}
    )
    answer = client.put("/api/zorec/settings", json={**body, "api_keys": {"far": SECRET}})
    job = waits(client, answer)
    assert SECRET not in answer.text + json.dumps(job)
    assert "https://far.example…" in job["steps"][0]["effect"], "where its questions will go"
    assert "https://far.example/v1" not in json.dumps(job), "the rest is for administrators"
    full = client.get(f"/api/settings/changes/{job['id']}").json()["effects"]
    assert "https://far.example/v1" in full[0] and SECRET not in full[0]
    approve(client, job)
    assert client.rt.vault.reveal("zorec-far") == SECRET
    assert index(client)["ai/keys/far"]["set"] is True


def test_what_failed_goes_back(client: Any, monkeypatch: Any) -> None:
    look = settings_change.GROUPS["catalog"]
    before = client.get("/api/catalog/look").json()
    save, first = look.save, []

    async def half(rt: Any, subject: str, old: Any, new: Any, how: Any) -> None:
        await save(rt, subject, old, new if first else {"interval_hours": 5}, how)
        first.append(1)

    monkeypatch.setattr(look, "save", half)
    done = approve(client, waits(client, client.put("/api/catalog/look",
                                                    json={"interval_hours": 2})))  # fmt: skip
    assert done["state"] == "rolled_back", done
    assert client.get("/api/catalog/look").json() == before


async def test_a_secret_no_job_waits_for_is_cleared(client: Any, monkeypatch: Any) -> None:
    doc = {"id": "x", "sealed": "", "updated_at": "2026-12-01T00:00:00+00:00"}
    client.rt.store.put(settings_change.WAITING, "x", doc)
    client.portal.call(settings_change.tick, client.rt)
    assert client.rt.store.list(settings_change.WAITING) == []


def test_zorec_checks_a_change_before_it_offers_it(client: Any) -> None:
    tool = catalog.BY_NAME["prepare_setting"]
    assert tool.check == "/api/settings/changes/check"
    robot = ai_of(client.app)
    check = lambda changes: robot.post(tool.check, json={"changes": changes})  # noqa: E731
    assert "180 → 120" in check({"automation/window/duration": 120}).json()["effect"]
    # A value for administrators is not told, the change can still be offered to one.
    assert check({"catalog/look-hours": 3}).json() == {"effect": ""}
    assert check({"catalog/look-hours": 99}).status_code == 422
    assert check({"no/such": 1}).status_code == 404
    assert check({"secrets/unsealing": "manual"}).status_code == 403
    assert not client.rt.engine.list(open_only=True) or all(
        j.steps[0].action != "settings.change" for j in client.rt.engine.list(open_only=True)
    )


TOPIC, HOOK = "a-topic-nobody-guesses", "https://hooks.example/T0/B0/what-lets-you-in"


def private_change(client: Any) -> dict[str, Any]:
    key = "notifications/"
    r = client.post(
        "/api/settings/changes",
        json={
            "changes": {key + "topic": TOPIC, key + "server": HOOK, key + "mail/user": "ada@ex.org"}
        },
    )
    assert r.status_code == 200, r.text
    return dict(r.json())


def test_who_may_not_see_a_value_does_not_read_it_in_the_job(
    accounts: Any, monkeypatch: Any
) -> None:
    monkeypatch.setattr(settings_change, "old_nodes", lambda *_a, **_k: [])
    app, rt = accounts
    boss = signed_in(app, "boss", ADMIN_PW)
    add(boss, "looker", "viewer")
    looker = signed_in(app, "looker", PW, "10.1.0.5")
    boss.headers["accept-language"] = "en"
    job = private_change(boss)
    done = approve(boss, job)
    assert done["state"] == "succeeded", done
    assert boss.get("/api/notifications").json()["topic"] == TOPIC
    back = boss.post("/api/settings/changes", json={"changes": {"notifications/topic": "other"}})
    for seen in (job["id"], back.json()["id"]):
        r = looker.get(f"/api/jobs/{seen}")
        assert r.status_code == 200
        for value in (TOPIC, HOOK, "what-lets-you-in", "ada@ex.org", "other"):
            assert value not in r.text
    # Who decides about it reads the whole value; an AI and who may not see the page do not.
    whole = f"/api/settings/changes/{back.json()['id']}"
    assert f"{TOPIC} → other" in boss.get(whole).json()["effects"][0]
    assert looker.get(whole).status_code == 403
    ai = Session("", "zorec", "Zorec", Role.ADMIN, "", 0, ai=True)  # even with this role
    assert TestClient(bridge._As(app, ai)).get(whole).status_code == 403
    assert TOPIC not in TestClient(bridge._As(app, ai)).get("/api/jobs/waiting").text
    listed = lambda who: next(  # noqa: E731
        j for j in who.get("/api/jobs/waiting").json()["jobs"] if j["id"] == back.json()["id"]
    )
    assert TOPIC in listed(boss)["effects"][0] and TOPIC not in str(listed(looker))
    boss.post(f"/api/jobs/{back.json()['id']}/reject", json={})
    assert boss.get(whole).status_code == 404
    assert boss.get(f"/api/settings/changes/{job['id']}").status_code == 404
    assert rt.store.list(settings_change.WAITING) == []
    text = looker.get(f"/api/jobs/{job['id']}").json()["job"]["steps"][0]["effect"]
    assert "a-to…" in text and "https://hooks.example…" in text, "enough to recognise it"
    assert TOPIC not in looker.get("/api/jobs").text


def test_a_private_value_goes_back_too_and_leaves_nothing_behind(
    client: Any, monkeypatch: Any
) -> None:
    group, before = settings_change.GROUPS["notifications"], client.get("/api/notifications").json()
    save, first = group.save, []

    async def half(rt: Any, subject: str, old: Any, new: Any, how: Any) -> None:
        if not first:
            new = {**new, "topic": "half-done"}
        first.append(1)
        await save(rt, subject, old, new, how)

    monkeypatch.setattr(group, "save", half)
    done = approve(client, private_change(client))
    assert done["state"] == "rolled_back" and len(first) == 2, done
    assert client.get("/api/notifications").json() == before
    assert client.rt.store.list(settings_change.WAITING) == []


def test_a_private_value_changed_meanwhile_means_a_new_preview(client: Any) -> None:
    ask = lambda v: client.post("/api/settings/changes", json={"changes": v}).json()  # noqa: E731
    # The second asks for less, so the first stays waiting beside it.
    waiting = ask({"notifications/topic": TOPIC, "notifications/server": HOOK})
    assert approve(client, ask({"notifications/topic": "one-in-between"}))["state"] == "succeeded"
    body = {"fingerprint": waiting["fingerprint"]}
    assert client.post(f"/api/jobs/{waiting['id']}/approve", json=body).status_code == 409


def test_another_private_value_is_another_preview(client: Any) -> None:
    ask = lambda v: client.post(  # noqa: E731
        "/api/settings/changes", json={"changes": {"notifications/topic": v}}
    ).json()
    first, second = ask("a-first-topic"), ask("a-second-topic")
    assert first["fingerprint"] != second["fingerprint"]
    body = {"fingerprint": first["fingerprint"]}
    assert client.post(f"/api/jobs/{second['id']}/approve", json=body).status_code == 409


def test_a_leader_of_an_earlier_version_changes_nothing(client: Any) -> None:
    """The job was approved, and before it ran, a node led that does not know its step: a
    node that was down when the job was prepared. That version's engine is the same code
    without the two actions; what it does with such a job is what this one does."""
    rt, before = client.rt, client.get("/api/notifications").json()
    job = private_change(client)
    call, known = client.portal.call, rt.engine.registry._actions
    earlier = {k: v for k, v in known.items() if not k.startswith("settings.")}
    rt.engine.registry._actions = earlier
    try:
        # Not approved yet: it cannot be, and goes on waiting.
        body = {"fingerprint": job["fingerprint"]}
        assert client.post(f"/api/jobs/{job['id']}/approve", json=body).status_code == 409
        assert rt.engine.get(job["id"]).state == "awaiting_approval"
        # Approved already: the run stops before the step, and the leader's round ends it.
        stored = rt.engine.get(job["id"])
        stored.state, stored.approved_by = "scheduled", "admin"
        call(rt.engine._save, stored)
        with pytest.raises(JobError, match="unknown action"):
            call(rt.engine.run, job["id"])
        done = call(rt.engine.adopt, job["id"])
    finally:
        rt.engine.registry._actions = known
    assert done.state == "failed" and done.steps[0].state == "skipped"
    assert client.get("/api/notifications").json() == before


def test_a_waiting_change_keeps_its_fingerprint_on_another_leader(client: Any) -> None:
    """Another node has what the cluster replicates and the cluster's key, nothing else:
    the same holds for this one after a restart."""
    job, rt = private_change(client), client.rt
    other = Runtime(Config(), demo=True)
    other.store.restore(rt.store.dump())
    other.vault = Vault(other.store, rt.vault.key)
    seen = other.engine.get(job["id"])
    assert seen.fingerprint == job["fingerprint"] and other.engine.preview_matches(seen)
    assert TOPIC in str(settings_change.whole(other, seen))
