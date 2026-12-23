"""The preview of a firewall job is made in one person's language and compared when the job
runs, which may be in another one (#720): the words differ, what they say does not."""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from opstend import i18n
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import PERSON, Job, JobState, Step
from opstend.proxmox import firewall_job, firewall_left
from opstend.proxmox.firewall import Place
from opstend.runtime import Runtime
from pve_firewall_fake import FakePve
from test_proxmox_firewall_confirm import House, turn_on
from test_proxmox_firewall_job import CLUSTER, guest_enable
from test_proxmox_firewall_left import cleaned, left_behind, proposed

BOTH_WAYS = [("de", "en"), ("en", "de")]


class speaking:
    def __init__(self, lang: str) -> None:
        self.lang = lang

    def __enter__(self) -> None:
        self.token = i18n.current.set(self.lang)

    def __exit__(self, *_: object) -> None:
        i18n.current.reset(self.token)


@pytest.mark.parametrize("asked, run", BOTH_WAYS)
async def test_turning_on_runs_in_another_language_than_it_was_asked_in(tmp_path, asked, run):
    house = House(tmp_path)
    with speaking(asked):
        job = await house.approved(turn_on(confirm="opstend"), person="")
    with speaking(run):
        done = await house.run(job)
    assert done.state == JobState.SUCCEEDED, done.steps[0].error


@pytest.mark.parametrize("asked, run", BOTH_WAYS)
async def test_the_cleanup_runs_in_another_language_than_its_preview(
    tmp_path, monkeypatch, asked, run
):
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    with speaking(asked):
        made = await proposed(house, job)
    with speaking(run):
        done = await cleaned(house, made)
    assert done.state == JobState.SUCCEEDED, done.steps[0].error


async def test_a_real_change_stops_it_in_any_language(tmp_path):
    house = House(tmp_path)
    with speaking("de"):
        job = await house.approved(turn_on(confirm="opstend"), person="")
    house.fake.level("/cluster/firewall").rules.append(
        {"type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "8006", "enable": 1}
    )
    house.fake.level("/cluster/firewall").options["policy_in"] = "ACCEPT"
    done = await house.run(job)
    assert done.state == JobState.FAILED and "changed after the preview" in done.steps[0].error


# -- the way a person takes: the web API -------------------------------------------------------


@pytest.fixture
def web(monkeypatch) -> Iterator[tuple[TestClient, Runtime, FakePve]]:
    fake = FakePve()
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        session = client.get("/api/session", headers={"accept-language": "en"}).json()
        client.headers["x-csrf-token"] = session["csrf"]
        monkeypatch.setattr(rt, "proxmox_adapter", lambda _cluster: fake.client())
        monkeypatch.setattr(firewall_job, "cluster_of", lambda _rt, name: name)
        yield client, rt, fake


def ended(client: TestClient, job: str) -> dict:
    deadline = time.monotonic() + 15
    while True:
        found = client.get(f"/api/jobs/{job}").json()["job"]
        if found["state"] in ("succeeded", "failed", "rolled_back"):
            return found
        assert time.monotonic() < deadline, found["state"]
        time.sleep(0.05)


def reads(client: TestClient, lang: str) -> None:
    """The person chooses the language of the web app: it wins over the browser's."""
    assert client.put("/api/session/lang", json={"lang": lang}).status_code == 200


def approve(client: TestClient, job: dict, lang: str) -> dict:
    reads(client, lang)
    answer = client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert answer.status_code == 200, answer.text
    return ended(client, job["id"])


@pytest.mark.parametrize("asked, approved", BOTH_WAYS)
def test_a_change_asked_for_in_one_language_and_approved_in_another(
    web, monkeypatch, asked, approved
):
    client, rt, fake = web
    reads(client, asked)
    change = guest_enable().model_dump(mode="json", exclude_defaults=True)
    who = client.get("/api/session").json()
    account = {"name": who["name"], "role": "admin", "epoch": 0, "lang": asked}
    client.portal.call(rt.write, {"op": "put", "kind": "user", "id": "demo", "data": account})
    with monkeypatch.context() as patch:  # the demo refuses Proxmox firewall calls
        patch.setattr(rt, "demo", False)
        made = client.post(f"/api/proxmox/firewall/{CLUSTER}/jobs", json=change)
    assert made.status_code == 200, made.text
    done = approve(client, made.json(), approved)
    assert done["state"] == "succeeded", done["steps"][0]["error"]
    assert fake.level("/nodes/cn-1/lxc/9740/firewall").options["enable"] == "1"


def test_the_automations_cleanup_approved_by_a_person_who_reads_german(web):
    client, rt, fake = web
    place = Place("cluster")
    rule = {"type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "8006", "enable": 1}
    fake.level("/cluster/firewall").rules.append(dict(rule))
    note = {
        "id": "gone",
        "cluster": CLUSTER,
        "where": {"kind": "cluster", "node": "", "vmid": 0, "guest_type": ""},
        "before": {"options": {}, "rules": [], "aliases": {}, "ipsets": {}, "groups": {}},
        "written": {"options": {}, "rules": [rule], "aliases": {}, "ipsets": {}, "groups": {}},
    }
    assert Place(**note["where"]) == place

    async def propose() -> Job:
        await rt.write({"op": "put", "kind": firewall_left.KIND, "id": "gone", "data": note})
        step = Step(action=firewall_left.ACTION, params={"note": "gone", PERSON: True})
        return await rt.engine.preview(
            Job(title="x", category="network", target=f"pve:{CLUSTER}", steps=[step])
        )

    made = client.portal.call(propose)
    done = approve(client, {"id": made.id, "fingerprint": made.fingerprint}, "de")
    assert done["state"] == "succeeded", done["steps"][0]["error"]
    assert fake.level("/cluster/firewall").rules == []
