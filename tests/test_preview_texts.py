"""What a person reads before approving: the preview's sentences say what happens, in
words, in the reader's language (#686, #701, #741, #789, #819)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

import settings_jobs
from opstend import actions
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import Egress
from opstend.workloads.plan import isolation_summary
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
    assert "Kontakt-E-Mail für die Zertifizierungsstelle" in job["steps"][0]["effect"], job
    assert "acme_email" not in job["title"]
    english = client.get(f"/api/jobs/{job['id']}").json()["job"]
    assert "Contact e-mail for the certificate authority" in english["title"], english
