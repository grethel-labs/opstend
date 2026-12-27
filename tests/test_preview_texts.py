"""What a person reads before approving: the preview's sentences say what happens, in
words, in the reader's language (#686, #701, #741, #789, #819)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

import settings_jobs
from opstend import actions, settings_change
from opstend.api import containers_api
from opstend.i18n import translate
from opstend.workloads import backends
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import Egress
from opstend.workloads.plan import isolation_summary
from settings_jobs import approve, waits
from test_api_storage import PW as STORAGE_PW
from test_api_storage import S3
from test_api_storage import add as add_storage
from test_api_storage import api as api

client = settings_jobs.client


def test_an_empty_allowlist_says_that_nothing_on_the_internet_is_reached() -> None:
    w = load_builtin()["vaultwarden"].instantiate("v", "Vaultwarden", {}, {"admin_token": "s"})
    w.network.egress, w.network.egress_hosts = Egress.ALLOWLIST, []
    texts = [x for x in isolation_summary(w) if "internet" in x["text"].lower()]
    assert [(x["ok"], str(x["text"])) for x in texts] == [
        (True, "No host on the internet can be reached until one is allowed.")
    ]


@pytest.mark.parametrize("action", sorted(actions.FREEFORM))
def test_a_job_that_lacks_a_parameter_names_it(client: Any, action: str) -> None:
    """Fill in one reported parameter after the other: none ends in a server error."""
    params: dict[str, Any] = {}
    for _ in range(12):
        r = client.post(
            "/api/jobs",
            json={"title": "t", "target": "x", "steps": [{"action": action, "params": params}]},
        )
        assert r.status_code < 500, r.text
        if r.status_code != 422 or "is missing" not in r.text:
            return
        name = r.json()["detail"].split("“")[1].split("”")[0]
        assert name not in params
        params[name] = "start" if name == "action" else "x"
    raise AssertionError(f"still missing after {params}")


def test_the_missing_parameter_is_named(client: Any) -> None:
    step = {"action": "workload.power", "params": {"workload": "openbao"}}
    r = client.post("/api/jobs", json={"title": "t", "target": "x", "steps": [step]})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == "The parameter “action” is missing for workload.power."


def test_a_change_of_settings_is_titled_with_their_labels(client: Any) -> None:
    german = TestClient(client.app, headers={"accept-language": "de"})
    german.headers["x-csrf-token"] = german.get("/api/session").json()["csrf"]
    r = german.post(
        "/api/workloads/entry/settings", json={"settings": {"acme_email": "somebody@example.org"}}
    )
    assert r.status_code == 200, r.text
    job = r.json()
    label = "Contact e-mail for the certificate authority"
    assert translate(label, "de") != label
    assert translate(label, "de") in job["steps"][0]["effect"], job
    assert "acme_email" not in job["title"]
    english = client.get(f"/api/jobs/{job['id']}").json()["job"]
    assert "Contact e-mail for the certificate authority" in english["title"], english


def ask(client: Any, changes: dict[str, Any]) -> str:
    r = client.post("/api/settings/changes", json={"changes": changes, "secrets": {}})
    assert r.status_code == 200, r.text
    return str(r.json()["steps"][0]["effect"])


def test_switching_notifications_on_names_the_server_that_stays(client: Any) -> None:
    said = ask(client, {"notifications/enabled": True, "notifications/topic": "a-long-topic"})
    assert "Messages are sent by ntfy (app for Android and iOS) through https://ntfy.sh" in said


def test_a_server_that_changes_is_said_once(client: Any) -> None:
    said = ask(
        client,
        {
            "notifications/enabled": True,
            "notifications/topic": "a-long-topic",
            "notifications/server": "https://ntfy.example.org",
        },
    )
    assert said.count("https://ntfy.example.org") == 1, said
    assert "Messages are sent" not in said


def test_the_mail_server_is_named_when_mail_is_switched_on_again(client: Any) -> None:
    mail = {
        "notifications/way": "email",
        "notifications/mail/server": "smtp.example.org",
        "notifications/mail/sender": "ops@example.org",
        "notifications/mail/recipients": "somebody@example.org",
    }
    r = client.post("/api/settings/changes", json={"changes": mail, "secrets": {}})
    assert approve(client, r.json())["state"] == "succeeded"
    said = ask(client, {"notifications/enabled": True})
    assert "Messages are sent by E-mail through smtp.example.org" in said, said


def test_the_retention_of_backup_targets_is_said_in_words(api: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(settings_change, "old_nodes", lambda *_a, **_k: [])
    one = add_storage(api).json()["id"]
    two = add_storage(api, "Offsite", target={**S3, "bucket": "other"}).json()["id"]
    keep = {"daily": 3, "weekly": 4, "monthly": 6}
    targets = {"backup_targets": [{"location": one}, {"location": two, "keep": keep}]}
    body = {**targets, "your_password": STORAGE_PW}
    job = waits(api, api.put("/api/storage/rules", json=body))
    said = job["steps"][0]["effect"]
    assert "Offsite changes (daily copies: 7 → 3)" in said, said
    assert "{" not in said


@pytest.mark.parametrize("runtime", ["podman", "proxmox-lxc", "proxmox-vm", "libvirt-vm"])
def test_only_a_proxmox_container_gets_the_note_about_proxmox(
    client: Any, monkeypatch: pytest.MonkeyPatch, runtime: str
) -> None:
    """What the preview says about isolation is about the chosen way of running (#948)."""
    every = dict.fromkeys(backends.RUNTIMES, "")
    monkeypatch.setattr(containers_api, "runtimes_for", lambda *_: every)
    request = {"adapter": "whoami", "id": "noted", "name": "Noted", "runtime": runtime}
    r = client.post("/api/workloads/preview", json=request)
    assert r.status_code == 200, r.text
    said = [x["text"] for x in r.json()["isolation"] if "no_new_privs" in x["text"]]
    assert len(said) == (1 if runtime == "proxmox-lxc" else 0), r.json()["isolation"]
