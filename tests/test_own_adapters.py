"""Adapters people write themselves: same rules as a model's drafts, sandbox first."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.api.workloads import TEMPLATE
from opstend.builder import draft
from opstend.config import Config
from opstend.runtime import Runtime


@pytest.fixture
def web():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get(
            "/api/session", headers={"accept-language": "en"}
        ).json()["csrf"]
        client.rt = rt
        yield client


def imported(web, text):
    return web.post("/api/catalog/import", json={"adapter_yaml": text})


def test_the_template_is_valid_and_becomes_a_sandbox_only_draft(web):
    template = web.get("/api/catalog-template").json()["adapter_yaml"]
    assert template == TEMPLATE.read_text()
    answer = imported(web, template)
    assert answer.json() == {"saved": "my-notes", "problems": [], "pending": None}, answer.text
    stored = web.rt.store.get("adapter", "my-notes")
    assert stored["status"] == "draft" and stored["origin"] == "written by demo"
    production = {
        "adapter": "my-notes",
        "id": "notes",
        "name": "Notes",
        "environment": "production",
    }
    refused = web.post("/api/workloads", json=production)
    assert refused.status_code == 409, "not before its checks passed and an admin approved it"
    assert web.post("/api/catalog/my-notes/approve", json={}).status_code == 409
    assert (
        web.post("/api/workloads", json={**production, "environment": "sandbox"}).status_code == 200
    )


def test_writing_it_yourself_does_not_lift_any_safety_rule(web):
    base = TEMPLATE.read_text()
    for change, word in (
        (base.replace("egress: none", "egress: internet"), "allow"),
        (base.replace("exposure: lan", "exposure: public"), "publish"),
        (base.replace(":1.27-alpine", ":latest"), "latest"),
        (base.replace("docker.io/library/nginx", "192.168.1.5/nginx"), "public registry"),
        (base.replace("generate: true", "default: hunter2"), ""),
        ("id: x\nname: [", "YAML"),
        ("a: &a [1]\nb: *a", "YAML"),
    ):
        found = imported(web, change).json()
        assert found["saved"] is None and found["problems"], change[:200]
        assert word.lower() in " ".join(found["problems"]).lower(), found["problems"]
    assert web.rt.store.get("adapter", "my-notes") is None


def test_built_in_and_approved_adapters_cannot_be_overwritten(web):
    base = TEMPLATE.read_text()
    assert imported(web, base.replace("id: my-notes", "id: whoami")).status_code == 409
    assert imported(web, base).json()["saved"] == "my-notes"
    assert imported(web, base).json()["saved"] == "my-notes", "a draft may be rewritten"
    stored = {**web.rt.store.get("adapter", "my-notes"), "status": "approved"}
    web.rt.store.put("adapter", "my-notes", stored)
    assert imported(web, base).status_code == 409


def test_every_adapter_can_be_exported_and_read_back(web):
    for entry in web.get("/api/catalog").json():
        text = web.get(f"/api/catalog/{entry['id']}/yaml").json()["adapter_yaml"]
        assert text.startswith(f"id: {entry['id']}\n"), entry["id"]
        assert "status:" not in text.split("\n")[0]
    own = web.get("/api/catalog/whoami/yaml").json()["adapter_yaml"]
    copy = own.replace("id: whoami", "id: whoami-copy")
    assert imported(web, copy).json() == {"saved": "whoami-copy", "problems": [], "pending": None}


def test_only_a_person_can_call_software_a_system_service():
    text = TEMPLATE.read_text() + "\nprovides: [notifications]\n"
    reply = f"```yaml\n{text}```"
    by_model = draft.check(reply, text, set(), "my-notes", None)
    assert by_model.adapter is not None and by_model.adapter.provides == []
    by_person = draft.check(text, text, set(), "my-notes", None, by_person=True)
    assert by_person.adapter is not None and by_person.adapter.provides == ["notifications"]


def test_a_passed_build_can_be_corrected_with_a_hint_and_the_old_draft_loses_its_pass(web):
    import time

    made = web.post(
        "/api/adapter-builds",
        json={"repo": None, "notes": "docker run -p 80:80 nginx:1.27-alpine", "name": "Probe"},
    ).json()
    job, build = made["job"], made["build"]
    approve = {"fingerprint": job["fingerprint"]}
    assert web.post(f"/api/jobs/{job['id']}/approve", json=approve).status_code == 200
    for _ in range(300):
        found = web.get(f"/api/adapter-builds/{build}").json()
        if found["state"] == "passed":
            break
        time.sleep(0.05)
    assert found["state"] == "passed" and found["adapter_status"] == "tested", found["state"]
    nothing = web.post(f"/api/adapter-builds/{build}/continue", json={"hint": " "})
    assert nothing.status_code == 409
    again = web.post(f"/api/adapter-builds/{build}/continue", json={"hint": "ask for a password"})
    assert again.status_code == 200, again.text
    stored = web.rt.store.get("adapter", found["adapter_id"])
    assert stored["status"] == "draft"
    assert web.post(f"/api/catalog/{stored['id']}/approve", json={}).status_code == 409


def test_reading_a_reply_stays_fast_for_hostile_text():
    """Patterns that backtrack crawl on such text; reading it must grow only with its
    length, and stay well under a second (CPU time, see growth). The largest input of the
    growth measurement stays within the processor's cache: beyond it, neighbours that run
    tests too make the large inputs slower per byte, which looks like growth.
    """
    from growth import LINEAR_AT_MOST, cpu_seconds, exponent

    def hostile(n):
        return "<think>" * 1_250 * n + "```yaml\n" * 312 * n + "id:" + " " * 2_500 * n

    assert exponent(draft.split_reply, hostile, 1) < LINEAR_AT_MOST
    assert cpu_seconds(lambda: draft.split_reply(hostile(16)), repeat=3) < 0.5


def test_a_reply_is_split_as_before():
    reply = "<think>secret plan\n```yaml\nid: no\n```</think>Here it is.\n```yaml\nid: a\n```"
    assert draft.split_reply(reply) == ("Here it is.", "id: a\n")
    longest = "```\nx: 1\n```\nand\n```yml\nid: b\nname: b\n```"
    assert draft.split_reply(longest)[1] == "id: b\nname: b\n"
    assert draft.split_reply("Sure.\nid: c\nname: c")[1] == "id: c\nname: c"
    assert draft.split_reply("<think>never ends id: d") == ("<think>never ends id: d", "")


VENDORED = Path(__file__).parent / "data" / "vendored"


@pytest.mark.parametrize("name", ["identity-adapter.yaml"])
def test_a_service_s_own_adapter_can_be_written_in(web, name):
    """A person who writes an adapter sees what it asks for, as with a published one: the
    limits that keep a model's draft small do not apply, every safety rule does."""
    found = imported(web, (VENDORED / name).read_text()).json()
    assert found["problems"] == [] and found["saved"], found
    assert web.rt.store.get("adapter", found["saved"])["status"] == "draft"


def test_written_in_adapters_keep_the_limits_of_published_ones(web):
    base = TEMPLATE.read_text()
    head, rest = base.split("\nactions:", 1)
    line, rest = rest.split("\n", 1)
    extra = "".join(
        f'  - {{id: a{i}, label: A{i}, service: web, command: ["true"]}}\n' for i in range(21)
    )
    many = f"{head}\nactions:{line}\n{extra}{rest}"
    found = imported(web, many).json()
    assert found["saved"] is None and "20" in " ".join(found["problems"]), found
