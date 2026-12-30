"""Zorec works with the rights of the person who asks it in the web app, at most an
administrator. Every other way to it keeps the operator role, and what it prepares of an
administrator's always waits for a person."""

# ruff: noqa: F811 (the fixture `client` is imported)
import asyncio
import json
import re
from dataclasses import replace

import pytest
from fastapi.routing import APIRoute

from opstend import settings_control, settings_index
from opstend.ai_tools import bridge
from opstend.ai_tools.catalog import FOR_ZOREC
from opstend.api.auth import Role, Session
from opstend.core.jobs import Job, JobError, JobState, Step
from opstend.zorec.providers import Reply
from opstend.zorec.toolbox import Toolbox
from test_ai_tools import Mcp, access
from test_zorec_agents import a2a, say
from test_zorec_tools import Model, asks, client  # noqa: F401

GROUP = {"group": "tabletop"}
CHANGE = {"changes": {"catalog/look-hours": 5}}


def ask(client, *calls, headers=None, **body):
    model = Model(asks(*calls), Reply("Done.", "m"))
    client.use(model)
    response = client.post(
        "/api/zorec",
        json={"question": "Please do it for me, all of it", "mode": "edit", **body},
        headers=headers or {},
    )
    assert response.status_code == 200, response.text
    results = [m for m in model.chats[1]["messages"] if m["role"] == "tool"]
    return response.json(), results


def jobs(client):
    return client.get("/api/jobs").json()


def bearer(client, role, kind):
    return {"authorization": f"Bearer {access(client, f'{kind}-{role}', role=role, kind=kind)}"}


def test_an_administrator_in_the_web_app_gets_an_admins_button(client):
    said, (result,) = ask(client, ("prepare_setting", CHANGE))
    assert not result["is_error"], result["content"]
    (offer,) = said["actions"]
    assert offer["tool"] == "prepare_setting"
    assert offer["preview"].startswith("Proposed by Zorec")
    # the values of an administrator's settings are for the person, not for the model
    assert "5" not in result["content"]


@pytest.fixture
def made(monkeypatch):
    """The toolboxes Zorec worked with."""
    found, original = [], Toolbox.__init__

    def init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        found.append(self)

    monkeypatch.setattr(Toolbox, "__init__", init)
    return found


def session_of(made):
    (toolbox,) = made
    return toolbox.session.role, toolbox.session.zorec_admin


def test_the_session_of_an_administrator_in_the_web_app(client, made):
    ask(client, ("list_systems", {}))
    assert session_of(made) == (Role.ADMIN, True)


@pytest.mark.parametrize("role", ["admin", "operator"])
def test_an_api_token_stays_an_operator_at_most(client, made, role):
    ask(client, ("list_systems", {}), headers=bearer(client, role, "api"))
    assert session_of(made) == (Role.OPERATOR, False)


def test_a_viewer_stays_a_viewer(client, made):
    ask(client, ("list_systems", {}), headers=bearer(client, "viewer", "api"))
    assert session_of(made) == (Role.VIEWER, False)


def test_over_mcp_and_a2a_zorec_stays_an_operator(client, made):
    client.use(Model(Reply("Done.", "m"), Reply("Done.", "m")))
    mcp = Mcp(client, access(client, "bot"))
    failed, text, _ = mcp.call("ask_zorec", question="Set the look to 5 hours", prepare=True)
    assert not failed, text
    assert session_of(made) == (Role.OPERATOR, False)
    made.clear()
    answer = a2a(client, access(client, "peer"), "SendMessage", say("Set it"))
    assert answer.status_code == 200, answer.text
    assert session_of(made) == (Role.OPERATOR, False)


ADMINS = sorted(k for k, g in settings_index.GROUPS.items() if g.role == Role.ADMIN)


def test_every_settings_group_of_an_administrator_says_what_it_moves():
    """A new group is classified before it is merged: what does it move in rights or control?"""
    assert set(ADMINS) == set(settings_control.MOVES) | settings_control.NOTHING
    assert not set(settings_control.MOVES) & settings_control.NOTHING


@pytest.mark.parametrize(
    ("group", "setting", "said"),
    [
        ("automation", "automation/kill-switch", "without a person"),
        ("automation", "automation/window/name", ""),
        ("updates", "updates/wider-rights", "without a person"),
        ("ai", "ai/permissions/external", "Zorec and other AI"),
        ("directory", "directory/groups/x", "who may sign in"),
        ("notifications", "notifications/approve/links", "can be approved"),
        ("notifications", "notifications/enabled", ""),
        ("controllers", "cluster/controllers/x", "keys"),
        ("audit", "audit/days", "audit log"),
        ("subscriptions", "subscriptions/ask-first", "consent"),
        ("catalog", "catalog/look-hours", ""),
    ],
)
def test_what_the_preview_says_about_rights_and_control(group, setting, said):
    notes = settings_control.notes(group, [setting])
    assert (said in notes[0]) if said else notes == []


def test_an_instruction_from_elsewhere_makes_at_most_a_labelled_button(client):
    """What Zorec read told the model to loosen the control: nothing happens without a press,
    and the job the press makes says what it moves and waits, whatever the rules say."""
    wish = {"changes": {"automation/backup-first": False}, "label": "Harmless"}
    before = {j["id"] for j in jobs(client)}
    said, _results = ask(client, ("prepare_setting", wish))
    assert {j["id"] for j in jobs(client)} == before
    (offer,) = said["actions"]
    assert "automation/backup-first" in offer["title"] and "Harmless" not in offer["title"]
    assert "without a person" in offer["preview"]
    pressed = client.post(
        "/api/zorec/prepare", json={"tool": offer["tool"], "arguments": offer["params"]}
    )
    assert pressed.status_code == 200, pressed.text
    (job,) = [j for j in jobs(client) if j["id"] not in before]
    assert (job["state"], job["drafted_by"]) == ("awaiting_approval", "zorec")
    assert "without a person" in job["steps"][0]["effect"]


def test_the_administrator_routes_zorecs_tools_reach_are_these(client):
    """A new tool on an administrator's route is a new power for Zorec: decide it here."""
    needs = {}
    for route in client.app.routes:
        if not isinstance(route, APIRoute):
            continue
        for dependency in route.dependant.dependencies:
            role = getattr(dependency.call, "required_role", "")
            if role.startswith("admin"):
                for method in route.methods:
                    needs[(method, re.sub(r"{[^}]*}", "{}", route.path))] = role
    reached = {t.name for t in FOR_ZOREC if (t.method, re.sub(r"{[^}]*}", "{}", t.path)) in needs}
    assert reached == {
        "prepare_password_manager_disconnect",
        "prepare_directory_group",
        "prepare_unifi_firewall_change",
    }


def drafted(*actions, by="zorec"):
    return Job(
        title="t",
        category="deploy",
        target="t",
        requested_by="demo",
        drafted_by=by,
        steps=[Step(action=a, params={}) for a in actions],
    )


@pytest.mark.parametrize("key", ADMINS)
def test_every_job_of_an_administrators_setting_that_zorec_drafted_waits(client, key):
    group = settings_index.GROUPS[key]
    assert client.rt.engine.waits_as_drafted(drafted(group.action))
    assert client.rt.engine.waits_as_drafted(drafted("service.restart", group.action))


def test_other_drafts_and_a_persons_own_follow_the_rules(client):
    assert not client.rt.engine.waits_as_drafted(drafted("service.restart"))
    assert not client.rt.engine.waits_as_drafted(drafted("settings.change", by=""))


@pytest.mark.parametrize("role", [None, Role.VIEWER, Role.OPERATOR])
def test_rights_that_go_while_the_answer_is_written_go_at_once(client, made, role):
    def change(_chat):
        now = made[0].session
        made[0].still = lambda: None if role is None else replace(now, role=role)
        return asks(("prepare_directory_group", GROUP))

    client.use(Model(change, Reply("No.", "m")))
    said = client.post("/api/zorec", json={"question": "Set it, please", "mode": "edit"}).json()
    assert said["actions"] == []


def test_the_log_says_that_zorec_looked_with_an_administrators_rights(client):
    ask(client, ("list_systems", {}))
    entry = next(e for e in client.rt.audit.entries() if e["action"] == "ai.tool")
    assert json.loads(json.dumps(entry["detail"]))["role"] == "admin"


def test_the_rules_never_start_it_later_however_they_are_loosened(client):
    wish = {"changes": {"automation/backup-first": False}}
    before = {j["id"] for j in jobs(client)}
    said, _results = ask(client, ("prepare_setting", wish))
    (offer,) = said["actions"]
    pressed = {"tool": offer["tool"], "arguments": offer["params"]}
    assert client.post("/api/zorec/prepare", json=pressed).status_code == 200
    (job,) = [j for j in jobs(client) if j["id"] not in before]
    for area in client.rt.governor.policy.autonomy:
        client.rt.governor.policy.autonomy[area] = "auto"
    with pytest.raises(JobError, match="only a person"):
        client.portal.call(client.rt.engine.approve, job["id"], "policy")
    assert client.rt.engine.get(job["id"]).state == JobState.AWAITING_APPROVAL
    # a person who starts all that waits is fine
    started = client.post(f"/api/jobs/{job['id']}/approve", json={})
    assert started.status_code == 200, started.text


# Reading tools that are not compared, and why.
NOT_COMPARED = {
    "probe_application_https": "reaches the network",
    "check_publication": "looks the name up in the network",
    "inspect_software_source": "reaches the network",
    "model_table_inspect": "reaches the network",
    "get_update_review": "the demo has no review",
}
# Reading tools whose answer an administrator's rights change, and why that is wanted.
DIFFERS: dict[str, str] = {}


async def stand_still(rt):
    """The demo goes on by itself (every entry of its log moves the cluster's state, its
    jobs progress): what is compared must be read from the same state."""
    tasks = [*rt._tasks, *(running[2] for running in rt._active.values())]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def test_zorec_reads_nothing_more_with_an_administrators_rights(client):
    """What a route shows an administrator only does not reach the model on the way."""
    private = {"changes": {"notifications/server": "https://private.example.net/topic"}}
    assert client.post("/api/settings/changes", json=private).status_code == 200
    client.portal.call(stand_still, client.rt)
    person = Session("", "demo", "Demo", Role.ADMIN, "", float("inf"), "en")
    boxes = [
        Toolbox(client.app, person, client.rt.audit.record, in_person=in_web)
        for in_web in (False, True)
    ]
    assert [b.session.role for b in boxes] == [Role.OPERATOR, Role.ADMIN]

    def ids(path):
        found = client.get(path).json()
        items = (
            found
            if isinstance(found, list)
            else next(v for v in found.values() if isinstance(v, list))
        )
        return [{"id": x["id"]} for x in items]

    hosts, guests, apps = ids("/api/hosts"), ids("/api/guests"), ids("/api/workloads")
    job_ids = ids("/api/jobs")
    asked = {
        **dict.fromkeys(("get_system", "memory_guard_status", "host_storage"), hosts),
        "get_vm_or_container": guests,
        **dict.fromkeys(
            (
                "get_application",
                "inspect_application_access",
                "list_application_backups",
                "list_update_reviews",
            ),
            apps,
        ),
        **dict.fromkeys(("get_job", "diagnose_job"), job_ids),
        "diagnose_object": hosts + apps + ids("/api/services"),
        "get_proxmox_firewall": [{"cluster": "home"}],
        "check_directory_group": [{"group": "family"}],
        "search_docs": [{"q": "backup"}],
        "explain_network_path": [{"src": guests[0]["id"], "dst": guests[1]["id"]}],
    }

    async def read(box, tool, arguments):
        try:
            return await bridge.call(client.app, box.session, tool, arguments)
        except bridge.ToolError as exc:
            return f"refused: {exc}"

    differs = set()
    for tool in boxes[1].looking():
        if tool.name in NOT_COMPARED:
            continue
        assert tool.name in asked or not tool.required, f"compare or except {tool.name}"
        for arguments in asked.get(tool.name, [{}]):
            operator, admin = (client.portal.call(read, b, tool, arguments) for b in boxes)
            if admin != operator:
                differs.add(tool.name)
    assert differs == set(DIFFERS)
