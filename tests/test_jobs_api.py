"""Jobs asked for through the API and through Zorec: a wrong value answers with a sentence
(#840), Zorec offers a model without tools only what `POST /api/jobs` takes (#757), and a job
a person prepares with Zorec's button says so (#760)."""

from __future__ import annotations

import re
from typing import Any

import pytest

import settings_jobs
from opstend import actions
from opstend.zorec.assistant import Mode
from opstend.zorec.providers import Reply
from test_zorec import Fake, cfg

client = settings_jobs.client

# Values no parameter knows, of every kind JSON has.
WRONG: list[Any] = ["x", 5, {}, [], None]


def post(client: Any, action: str, params: dict[str, Any]) -> Any:
    step = {"action": action, "params": params}
    return client.post("/api/jobs", json={"title": "t", "target": "x", "steps": [step]})


@pytest.mark.parametrize("wrong", WRONG, ids=repr)
@pytest.mark.parametrize("action", sorted(actions.FREEFORM))
def test_a_wrong_value_is_never_a_server_error(client: Any, action: str, wrong: Any) -> None:
    """Fill in one reported parameter after the other with a value that does not fit."""
    real = {"workload": "openbao", "host": client.rt.store.list("host")[0]["id"]}
    params: dict[str, Any] = {}
    for _ in range(14):
        r = post(client, action, params)
        assert r.status_code < 500, r.text
        if r.status_code != 422 or "is missing" not in r.text:
            return
        name = r.json()["detail"].split("“")[1].split("”")[0]
        assert name not in params
        params[name] = real.get(name, wrong)
    raise AssertionError(f"still missing after {params}")


def test_an_unknown_value_says_what_the_parameter_may_be(client: Any) -> None:
    r = post(client, "workload.power", {"workload": "openbao", "action": "x"})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == (
        "The parameter “action” of workload.power must be one of: restart, start, stop."
    )
    r = post(client, "guest.power", {"guest": "x", "action": "x"})
    assert "must be one of: " in r.json()["detail"] and "reboot" in r.json()["detail"]


def test_a_name_that_is_no_text_is_refused(client: Any) -> None:
    r = post(client, "publication.remove", {"publication": ["a"]})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == "The parameter “publication” of publication.remove must be text."


class Recording(Fake):
    """A model that calls no tools and keeps the system prompt it was given."""

    system = ""

    async def complete(self, system: str, messages: Any, max_tokens: Any = None) -> Reply:
        self.system = system
        return Reply("OK", self.model, seconds=1.0)


async def test_a_model_without_tools_is_offered_only_what_the_api_takes(client: Any) -> None:
    model = Recording(cfg(model="small", context_tokens=8192), ["small"])
    zorec = client.rt.zorec()
    zorec.provider, zorec.capabilities = model, zorec.capabilities | {"propose", "chat"}
    await zorec.ask("Please stop an application for me", mode=Mode.EDIT)
    found = re.search(r'"action": "<one of ([^>]*)>"', model.system)
    assert found, model.system[-600:]
    offered = found[1].split(", ")
    assert "workload.power" in offered
    for action in offered:
        if action in ("deploy.analyze", "rollout.plan"):  # the app itself opens their page
            continue
        r = post(client, action, {})
        said = r.text
        assert "own page" not in said and "adds by itself" not in said, f"{action}: {said}"
        assert "unknown action" not in said, f"{action}: {said}"


def test_a_job_from_zorecs_button_says_that_zorec_drafted_it(client: Any) -> None:
    guest = client.rt.store.list("guest")[0]["id"]
    arguments = {"id": guest, "action": "power", "params": {"action": "reboot"}}
    tool = "prepare_vm_or_container_action"
    r = client.post("/api/zorec/prepare", json={"tool": tool, "arguments": arguments})
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["drafted_by"] == "zorec", job
    entry = next(
        e
        for e in client.rt.audit.entries(limit=20)
        if e["action"] == "job.preview" and e["job_id"] == job["id"]
    )
    assert entry["detail"]["drafted_by"] == "zorec", entry


def test_a_job_a_person_asks_for_themselves_does_not_claim_it(client: Any) -> None:
    step = {"action": "workload.power", "params": {"workload": "openbao", "action": "restart"}}
    body = {"title": "t", "target": "x", "drafted_by": "zorec", "steps": [step]}
    job = client.post("/api/jobs", json=body).json()
    assert job["drafted_by"] == "", job


def test_a_job_from_zorecs_older_button_says_it_too(client: Any) -> None:
    """The button for a free action has no typed tool behind it; it says so the same way."""
    step = {"action": "workload.power", "params": {"workload": "openbao", "action": "restart"}}
    offer = {"job": {"title": "t", "target": "openbao", "steps": [step]}}
    r = client.post("/api/zorec/prepare", json=offer)
    assert r.status_code == 200, r.text
    assert r.json()["drafted_by"] == "zorec", r.json()
    nothing = client.post("/api/zorec/prepare", json={})
    assert nothing.status_code == 422, nothing.text
