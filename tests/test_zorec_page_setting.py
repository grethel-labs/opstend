"""Whether Zorec's model may read what is typed: off, for administrators, and changed by a
job that a person approves; nothing else can switch it."""

from __future__ import annotations

import zorec_page
from opstend.zorec.settings import SHARE_TYPED
from zorec_page import TYPED, Model, ask, entry, page

client = zorec_page.client

RAW = page(entry("t", "field", "Host", value=TYPED), entry("s", "secret", "Key", value=TYPED + "s"))


def reaches(client) -> bool:
    model = client.use(Model())
    ask(client, RAW)
    assert TYPED + "s" not in model.sent()  # a secret never, whatever the setting says
    return TYPED in model.sent()


def test_it_is_off_and_only_an_approved_job_switches_it(client):
    assert client.get("/api/zorec/status").json()["share_typed"] is False
    assert client.get("/api/zorec/settings").json()["share_typed"] is False
    assert not reaches(client)
    for on in (True, False):
        job = client.post("/api/zorec/share-typed", json={"on": on}).json()
        assert job["state"] in ("previewed", "awaiting_approval")
        assert job["steps"][0]["action"] == "zorec.share_typed"
        assert client.get("/api/zorec/status").json()["share_typed"] is not on
        assert reaches(client) is not on
        r = client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
        assert r.status_code == 200, r.text
        for _ in range(200):
            if client.get(f"/api/jobs/{job['id']}").json()["job"]["state"] == "succeeded":
                break
        assert client.get("/api/zorec/status").json()["share_typed"] is on
        assert reaches(client) is on


def test_the_old_way_to_save_the_settings_refuses_it_with_a_sentence(client):
    settings = client.get("/api/zorec/settings").json()["settings"]
    r = client.put("/api/zorec/settings", json={"settings": {**settings, "share_typed": True}})
    assert r.status_code == 422
    assert "by a job" in r.json()["detail"]
    assert client.rt.store.meta(SHARE_TYPED) is None


def test_the_job_is_not_free_form(client):
    body = {
        "title": "x", "target": "zorec", "reason": "",
        "steps": [{"action": "zorec.share_typed", "params": {"on": True}}],
    }  # fmt: skip
    assert client.post("/api/jobs", json=body).status_code == 422
