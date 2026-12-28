"""The public entry through the API: every change is a job a person approves, each
role does what it may, and what the pages show follows what is published.
"""

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend import actions, vulndata
from opstend.adapters.linux import Linux
from opstend.ai_tools.bridge import _As
from opstend.api.app import build_app
from opstend.api.auth import Role, Session
from opstend.config import Config
from opstend.core.jobs import Job, Step
from opstend.core.models import Finding
from opstend.core.policy import Governor, Policy
from opstend.core.store import Store
from opstend.entry import service
from opstend.runtime import Runtime
from opstend.security import fleet, images
from opstend.selfmanage.reconciler import Observations, Reconciler
from opstend.workloads.models import Workload
from settings_jobs import settled
from test_access_matrix import accounts, required  # noqa: F401
from test_users import ADMIN_PW, PW, add, signed_in
from test_vulnerability_data import FakeAdvisories, Machine, connect

KUMA = {"workload": "kuma", "service": "app", "port": 3001, "hostname": "kuma.workshop.example"}
STATUS = "pub-status-workshop-example"


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def finish(c, response, expect="succeeded"):
    assert response.status_code == 200, response.text
    job = response.json()
    assert job["state"] == "awaiting_approval", "nothing happens before a person agrees"
    done = c.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert done.status_code == 200, done.text
    for _ in range(200):
        job = c.get(f"/api/jobs/{job['id']}").json()["job"]
        if job["state"] in ("succeeded", "failed", "rolled_back"):
            break
        time.sleep(0.02)
    assert job["state"] == expect, [(s["effect"], s["state"], s.get("error")) for s in job["steps"]]
    return job


def names(c):
    return {p["hostname"]: p for p in c.get("/api/publications").json()}


# --- reading ------------------------------------------------------------------------------


def test_the_slot_shows_what_fills_it_and_every_public_entry_with_its_state(client):
    state = client.get("/api/public-entry").json()
    assert state["provider"] == "managed" and state["can_add"] and not state["stale"]
    [entry] = state["entries"]
    assert entry["host"] == "linux:edge-01" and entry["lets_encrypt"]
    assert entry["public_addresses"] == ["203.0.113.10"]
    assert "linux:edge-01" not in [h["id"] for h in state["hosts"]], "one entry per host"
    assert "status_path" not in str(state), "the counters' path is nobody's business"
    listed = names(client)
    status, push = listed["status.workshop.example"], listed["push.workshop.example"]
    assert status["public"] and status["state"] == "live" and status["workload_name"]
    assert status["status"]["dns_ok"] and status["status"]["certificate_until"]
    assert not push["public"] and push["access"] and push["certificate"] == "internal"
    slot = next(s for s in client.get("/api/system-services").json() if s["slot"] == "public-entry")
    assert slot["link"] == "/settings?tab=entry" and "2" in slot["detail"]


def test_an_application_shows_its_entries_its_ports_and_how_it_is_reached(client):
    kuma = client.get("/api/workloads/kuma/publications").json()
    assert kuma["provider"] == "managed" and not kuma["is_entry"]
    assert [p["hostname"] for p in kuma["publications"]] == ["status.workshop.example"]
    assert {k: kuma["ports"][0][k] for k in ("service", "port")} == {"service": "app", "port": 3001}
    itself = client.get("/api/workloads/entry/publications").json()
    assert itself["is_entry"] and itself["ports"] == []
    lines = " ".join(x["text"] for x in client.get("/api/workloads/kuma").json()["isolation"])
    assert "status.workshop.example" in lines
    door = " ".join(x["text"] for x in client.get("/api/workloads/entry").json()["isolation"])
    assert "This is the public entry" in door and "80 and 443" in door
    assert client.get("/api/workloads/nothing/publications").status_code == 404


# --- the checks before publishing -------------------------------------------------------


def test_the_preflight_names_what_is_wrong_and_what_to_do(client):
    good = client.post("/api/publications/preflight", json={"hostname": "New.Workshop.Example"})
    assert good.json()["ok"] and good.json()["hostname"] == "new.workshop.example"
    assert {c["id"] for c in good.json()["checks"]} >= {"name", "dns"}
    wild = client.post("/api/publications/preflight", json={"hostname": "*.workshop.example"})
    assert not wild.json()["ok"] and "many names" in wild.json()["checks"][0]["text"]
    used = client.post("/api/publications/preflight", json={"hostname": "status.workshop.example"})
    check = next(c for c in used.json()["checks"] if c["id"] == "unique")
    assert not check["ok"] and check["todo"]


@pytest.mark.parametrize(
    ("change", "code", "text"),
    [
        ({"hostname": "*.workshop.example"}, 422, "many names"),
        ({"hostname": "status.workshop.example"}, 422, "already leads to"),
        ({"port": 9}, 422, "does not offer this port"),
        ({"access": ["the office"]}, 422, "not an address range"),
        ({"workload": "nothing"}, 404, "not found"),
        ({"workload": "entry", "service": "server", "port": 443}, 422, "itself"),
        ({"certificate": "self-signed"}, 422, ""),
        ({"forward_auth": True}, 422, ""),
    ],
)
def test_what_cannot_be_published_is_refused_with_the_reason(client, change, code, text):
    before = names(client)
    r = client.post("/api/publications", json={**KUMA, **change})
    assert r.status_code == code and text in r.text
    assert names(client) == before


# --- publishing, withdrawing, removing ----------------------------------------------------


GUEST = {
    "kind": "guest",
    "guest": "pve:home:101",
    "port": 8096,
    "hostname": "media.workshop.example",
}


def test_targets_lists_guests_and_hosts(client):
    found = client.get("/api/publications/targets").json()
    media = next(g for g in found["guests"] if g["id"] == "pve:home:101")
    assert media["address"] == "10.20.20.21" and media["kind"] == "vm" and media["host_name"]
    assert all(not g["id"].startswith("linux:") for g in found["guests"]), "apps are apps"
    assert "pve:home:9000" not in [g["id"] for g in found["guests"]], "no templates"
    assert {"id": "linux:nuc-c", "name": "nuc-c", "address": "10.20.10.13"} in found["hosts"]
    kuma = next(w for w in found["workloads"] if w["id"] == "kuma")
    assert {"service": "app", "port": 3001, "protocol": "tcp"} in kuma["ports"]
    assert "entry" not in [w["id"] for w in found["workloads"]]


def test_publish_a_guest_port(client):
    r = client.post("/api/publications", json=GUEST)
    assert r.status_code == 200, r.text
    assert r.json()["target"] == "guest/pve:home:101"
    assert r.json()["title"] == "Publish media (VM 101), port 8096 under media.workshop.example"
    finish(client, r)
    made = names(client)["media.workshop.example"]
    assert made["endpoint"] == {
        "kind": "guest", "port": 8096, "guest": "pve:home:101", "workload": None,
        "service": None, "host": None, "address": None, "via": None,
    }  # fmt: skip
    assert made["target"] == "10.20.20.21:8096" and made["workload_id"] is None
    assert made["target_name"] == "media (VM 101), port 8096"
    assert made["protocol"] == "http" and made["sign_in"] == {"mode": "none", "groups": []}
    # Withdrawn and removed like any other.
    finish(client, client.post(f"/api/publications/{made['id']}/withdraw"))
    finish(client, client.delete(f"/api/publications/{made['id']}"))
    assert "media.workshop.example" not in names(client)


@pytest.mark.parametrize(
    ("change", "text"),
    [
        ({"guest": "pve:home:9000"}, "not running"),
        ({"guest": None}, "fields of its kind"),
        ({"kind": "address", "address": "198.51.100.5"}, "not a private address"),
        ({"kind": "address", "address": "203.0.113.10"}, "not a private address"),
        ({"kind": "host", "host": "linux:gone"}, "gone"),
    ],
)
def test_a_target_that_leads_nowhere_is_refused(client, change, text):
    r = client.post("/api/publications", json={**GUEST, **change})
    assert r.status_code == 422 and text in r.text, r.text


def test_admin_ports_without_sign_in_need_a_choice(client):
    for port in (8006, 22):
        r = client.post("/api/publications", json={**GUEST, "port": port})
        assert r.status_code == 422 and "administer" in r.text
    # Limited to address ranges, or chosen knowingly: then it is a job like any other.
    limited = {**GUEST, "port": 8006, "access": ["10.20.0.0/16"], "upstream_https": True}
    assert client.post("/api/publications", json=limited).status_code == 200
    chosen = {**GUEST, "port": 8006, "admin_port_ok": True}
    assert client.post("/api/publications", json=chosen).status_code == 200


def test_a_layer4_publication_needs_ranges_or_an_explicit_open_choice(client):
    game = {**GUEST, "hostname": "game.workshop.example", "port": 25565, "protocol": "tcp",
            "public_port": 25565}  # fmt: skip
    r = client.post("/api/publications", json=game)
    assert r.status_code == 422 and "address ranges" in r.text
    for reserved in (443, 22):
        r = client.post("/api/publications", json={**game, "public_port": reserved,
                                                   "open_to_everyone": True})  # fmt: skip
        assert r.status_code == 422 and str(reserved) in r.text
    r = client.post("/api/publications", json={**game, "open_to_everyone": True})
    assert r.status_code == 200, r.text
    assert r.json()["title"] == (
        "Forward TCP port 25565 under game.workshop.example to media (VM 101), port 25565"
    )
    finish(client, r)
    made = names(client)["game.workshop.example"]
    assert made["protocol"] == "tcp" and made["public_port"] == 25565 and made["url"] == ""
    assert made["status"]["serving"] is True
    # The same public port again is refused; the same number over UDP is another port.
    again = client.post("/api/publications", json={**game, "open_to_everyone": True})
    assert again.status_code == 422 and "25565" in again.text
    udp = {**game, "protocol": "udp", "access": ["198.51.100.0/24"]}
    assert client.post("/api/publications", json=udp).status_code == 200


def test_publishing_is_a_job_that_says_who_can_open_the_name(client):
    r = client.post("/api/publications", json=KUMA)
    job = r.json()
    assert job["category"] == "network" and job["target"] == "workload/kuma"
    assert job["title"] == "Publish Uptime Kuma under kuma.workshop.example"
    assert "open to everyone who knows the name" in job["steps"][0]["effect"]
    assert "kuma.workshop.example" not in names(client), "a preview changes nothing"
    finish(client, r)
    made = names(client)["kuma.workshop.example"]
    assert made["state"] == "live" and made["public"] and made["proxy_host"] == "linux:edge-01"
    assert made["target"].endswith(":3001") and made["status"]["serving"]
    limited = client.post(
        "/api/publications",
        json={**KUMA, "hostname": "inside.workshop.example", "access": ["192.168.1.7/24"],
              "certificate": "internal"},
    )  # fmt: skip
    assert "only for 192.168.1.0/24" in limited.json()["steps"][0]["effect"]
    finish(client, limited)
    inside = names(client)["inside.workshop.example"]
    assert not inside["public"] and inside["access"] == ["192.168.1.0/24"]


def test_withdrawing_runs_live_keeps_the_entry_and_can_be_published_again(client):
    assert "publication.withdraw" not in actions.NOT_YET_LIVE
    job = finish(client, client.post(f"/api/publications/{STATUS}/withdraw"))
    assert "status.workshop.example" in job["steps"][0]["effect"]
    assert names(client)["status.workshop.example"]["state"] == "withdrawn"
    lines = " ".join(x["text"] for x in client.get("/api/workloads/kuma").json()["isolation"])
    assert "status.workshop.example" not in lines
    assert client.post(f"/api/publications/{STATUS}/withdraw").status_code == 409
    finish(client, client.post(f"/api/publications/{STATUS}/restore"))
    assert names(client)["status.workshop.example"]["state"] == "live"
    assert client.post(f"/api/publications/{STATUS}/restore").status_code == 409
    finish(client, client.delete(f"/api/publications/{STATUS}"))
    assert "status.workshop.example" not in names(client)
    assert client.delete(f"/api/publications/{STATUS}").status_code == 404


def test_a_name_that_does_not_answer_afterwards_is_taken_back(client, monkeypatch):
    async def silent(ctx, hostname, want, wait):
        return (not want), "no valid A records found"

    monkeypatch.setattr(service, "_serving", silent)
    job = finish(client, client.post("/api/publications", json=KUMA), expect="failed")
    assert "no valid A records" in job["steps"][0]["error"]
    assert "was taken back" in job["steps"][0]["error"]
    assert "kuma.workshop.example" not in names(client), "nothing half done stays"
    # Publishing a withdrawn name again that does not answer: withdrawn as it was.
    monkeypatch.undo()
    finish(client, client.post(f"/api/publications/{STATUS}/withdraw"))
    monkeypatch.setattr(service, "_serving", silent)
    finish(client, client.post(f"/api/publications/{STATUS}/restore"), expect="failed")
    assert names(client)["status.workshop.example"]["state"] == "withdrawn"


def test_a_withdrawal_that_did_not_take_fails_and_stays_withdrawn_in_what_is_stored(
    client, monkeypatch
):
    async def still_there(ctx, hostname, want, wait):
        return want, ""

    monkeypatch.setattr(service, "_serving", still_there)
    job = finish(client, client.post(f"/api/publications/{STATUS}/withdraw"), expect="failed")
    assert "still answers through the entry" in job["steps"][0]["error"]
    assert names(client)["status.workshop.example"]["state"] == "withdrawn"


def test_a_later_step_that_fails_takes_the_publication_back(client):
    """The way back the job engine uses: every completed step of a job is undone."""
    rt = client.rt
    doc = service.document(
        rt.store, Workload.model_validate(rt.store.get("workload", "kuma")), service="app",
        port=3001, hostname="kuma.workshop.example", access=[], certificate="acme",
        max_upload_mb=1024, user="anna",
    )  # fmt: skip
    steps = [
        Step(action="publication.publish", params={"publication": doc["id"], "document": doc}),
        Step(action="publication.withdraw", params={"publication": STATUS}),
        Step(action="publication.remove", params={"publication": "pub-nothing"}),
    ]

    async def prepared():
        return await rt.engine.preview(
            Job(title="t", category="network", target="workload/kuma", steps=steps,
                requested_by="anna")
        )  # fmt: skip

    job = client.portal.call(prepared) if hasattr(client, "portal") else None
    assert job is not None
    r = client.post(f"/api/jobs/{job.id}/approve", json={"fingerprint": job.fingerprint})
    assert r.status_code == 200, r.text
    for _ in range(200):
        state = client.get(f"/api/jobs/{job.id}").json()["job"]
        if state["state"] in ("succeeded", "failed", "rolled_back"):
            break
        time.sleep(0.02)
    assert state["state"] == "rolled_back", [(s["state"], s.get("error")) for s in state["steps"]]
    assert "kuma.workshop.example" not in names(client)
    assert names(client)["status.workshop.example"]["state"] == "live"


# --- the slot -------------------------------------------------------------------------------


def test_removing_the_entry_is_one_job_and_then_nothing_is_published(client):
    r = client.delete("/api/public-entry/entry")
    assert [s["action"] for s in r.json()["steps"]] == ["entry.release", "workload.remove"]
    assert "stop answering" in r.json()["reason"]
    finish(client, r)
    state = client.get("/api/public-entry").json()
    assert state["provider"] == "none" and state["entries"] == []
    assert client.post("/api/publications", json=KUMA).status_code == 409
    assert client.post("/api/public-entry/apply").status_code == 409
    assert client.delete("/api/public-entry/entry").status_code == 404
    # Without an entry nothing is reached from the internet through one.
    kuma = client.get("/api/workloads/kuma/publications").json()
    assert kuma["provider"] == "none" and kuma["publications"], "the list is kept"
    slot = next(s for s in client.get("/api/system-services").json() if s["slot"] == "public-entry")
    assert "local network only" in slot["detail"]


def test_setting_up_an_entry_is_one_job_with_its_ports_and_its_authority(client):
    finish(client, client.delete("/api/public-entry/entry"))
    host = client.get("/api/public-entry").json()["hosts"][0]["id"]
    body = {
        "host": host, "acme_directory": "https://ca.workshop.example/acme/acme/directory",
        "acme_root": "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----",
        "acme_email": "ops@workshop.example", "public_addresses": ["203.0.113.7"],
    }  # fmt: skip
    assert client.post("/api/public-entry", json={**body, "acme_root": "MIIB"}).status_code == 422
    bad = client.post("/api/public-entry", json={**body, "public_addresses": ["router"]})
    assert bad.status_code == 422 and "not an IPv4 address" in bad.text
    assert client.post("/api/public-entry", json={**body, "host": "linux:none"}).status_code == 404
    r = client.post("/api/public-entry", json=body)
    assert r.json()["steps"][-1]["action"] == "entry.apply", "the names are loaded at the end"
    assert "80 and 443" in r.json()["reason"]
    finish(client, r)
    state = client.get("/api/public-entry").json()
    [entry] = state["entries"]
    assert entry["host"] == host and not entry["lets_encrypt"] and entry["own_root"]
    assert entry["acme_directory"] == body["acme_directory"]
    assert client.post("/api/public-entry", json=body).status_code == 409, "one per host"
    # A second entry takes the authority of the first, whatever is sent. Not on host-b:
    # applications there publish port 80, which the entry would need.
    offered = client.get("/api/public-entry").json()["hosts"]
    other = next(h["id"] for h in offered if h["id"] != "linux:host-b")
    finish(client, client.post("/api/public-entry", json={"host": other}))
    second = client.get("/api/public-entry").json()
    assert [e["acme_directory"] for e in second["entries"]] == [body["acme_directory"]] * 2
    assert not second["can_add"]
    third = second["hosts"][0]["id"] if second["hosts"] else "linux:host-b"
    assert client.post("/api/public-entry", json={"host": third}).status_code == 409


OWN = "registry.workshop.example/ops/caddy@sha256:" + "5e" * 32


def test_the_entry_shows_the_image_it_runs_and_caddys_version(client):
    state = client.get("/api/public-entry").json()
    [entry] = state["entries"]
    assert entry["image"] == state["default_image"] == "docker.io/library/caddy:2.11.9-alpine"
    assert not entry["own_image"] and entry["caddy_version"] == "2.11.9"


def test_an_entry_is_set_up_with_an_image_of_your_own_named_by_its_digest(client):
    finish(client, client.delete("/api/public-entry/entry"))
    host = client.get("/api/public-entry").json()["hosts"][0]["id"]
    for reference, word in (
        ("registry.workshop.example/ops/caddy:2.11.9", "digest"),
        ("caddy@sha256:" + "5e" * 32, "full image name"),
        ("registry.workshop.example/ops/caddy@sha256:5e5e", "full image name"),
    ):
        refused = client.post("/api/public-entry", json={"host": host, "image": reference})
        assert refused.status_code == 422 and word in refused.json()["detail"], reference
    assert client.rt.store.get("workload", "entry")["state"] == "removed", "nothing was prepared"
    finish(client, client.post("/api/public-entry", json={"host": host, "image": OWN}))
    [entry] = client.get("/api/public-entry").json()["entries"]
    assert entry["image"] == OWN and entry["own_image"] and entry["caddy_version"] == "2.11.9"
    assert client.rt.store.get("workload", "entry")["services"][0]["image"] == OWN
    # A second entry runs the same Caddy unless another image is named. Not on host-b:
    # applications there publish port 80, which the entry would need.
    offered = client.get("/api/public-entry").json()["hosts"]
    other = next(h["id"] for h in offered if h["id"] != "linux:host-b")
    finish(client, client.post("/api/public-entry", json={"host": other}))
    assert [e["image"] for e in client.get("/api/public-entry").json()["entries"]] == [OWN, OWN]
    # OpsTend offers no update for it.
    assert client.get("/api/workloads/entry/updates").json()["items"] == []


def test_an_image_the_host_refuses_stops_before_anything_is_stored(client, monkeypatch):
    from opstend.entry import image as own_image

    finish(client, client.delete("/api/public-entry/entry"))
    host = client.get("/api/public-entry").json()["hosts"][0]["id"]
    seen = []

    async def refuse(ctx, entry, reference):
        seen.append((entry.id, entry.host_id, entry.services[0].image, reference))
        raise own_image.Refused("This image contains Caddy 1.0.5. OpsTend writes for Caddy 2.")

    monkeypatch.setattr(service, "check_image", refuse)
    jobs = len(client.get("/api/jobs").json())
    refused = client.post("/api/public-entry", json={"host": host, "image": OWN})
    assert refused.status_code == 422 and "Caddy 1.0.5" in refused.json()["detail"]
    assert seen == [("entry", host, OWN, OWN)], "checked as the entry it would be, on its host"
    assert len(client.get("/api/jobs").json()) == jobs
    assert client.rt.store.get("workload", "entry")["state"] == "removed"
    # The same for an entry that runs: nothing is prepared.
    monkeypatch.undo()
    finish(client, client.post("/api/public-entry", json={"host": host}))
    monkeypatch.setattr(service, "check_image", refuse)
    refused = client.put("/api/public-entry/entry/image", json={"image": OWN})
    assert refused.status_code == 422 and "Caddy 1.0.5" in refused.json()["detail"]
    assert not client.get("/api/public-entry").json()["entries"][0]["own_image"]


def test_a_running_entry_is_switched_to_an_own_image_and_back_as_jobs(client):
    assert client.put("/api/public-entry/kuma/image", json={"image": OWN}).status_code == 404
    refused = client.put("/api/public-entry/entry/image", json={"image": "caddy:2"})
    assert refused.status_code == 422 and "digest" in refused.json()["detail"]
    assert client.put("/api/public-entry/entry/image", json={"image": ""}).status_code == 409
    r = client.put("/api/public-entry/entry/image", json={"image": OWN})
    job = r.json()
    assert [s["action"] for s in job["steps"]] == ["entry.image", "entry.apply"]
    assert OWN in job["title"] and "Caddy 2.11.9" in job["title"]
    assert "copy of its data" in job["title"] and "no updates" in job["reason"]
    finish(client, r)
    [entry] = client.get("/api/public-entry").json()["entries"]
    assert entry["image"] == OWN and entry["own_image"]
    assert client.put("/api/public-entry/entry/image", json={"image": OWN}).status_code == 409
    assert names(client)["status.workshop.example"]["state"] == "live", "what it serves stays"
    # Back to the image OpsTend provides and keeps up to date.
    back = client.put("/api/public-entry/entry/image", json={"image": ""})
    assert "OpsTend provides" in back.json()["title"]
    finish(client, back)
    assert not client.get("/api/public-entry").json()["entries"][0]["own_image"]


def test_a_switch_whose_configuration_does_not_load_goes_back_to_the_previous_image(
    client, monkeypatch
):
    real = service.run

    async def run(ctx, action, p):
        if action == "entry.apply":
            raise service.EntryError("Caddy refused the new configuration")
        return await real(ctx, action, p)

    monkeypatch.setattr(service, "run", run)
    finish(client, client.put("/api/public-entry/entry/image", json={"image": OWN}), "rolled_back")
    [entry] = client.get("/api/public-entry").json()["entries"]
    assert not entry["own_image"] and entry["image"] == "docker.io/library/caddy:2.11.9-alpine"


def test_the_image_of_an_entry_is_never_chosen_through_a_free_job_or_the_catalog(client):
    step = {"action": "entry.image", "params": {"workload": "entry", "image": OWN}}
    free = client.post("/api/jobs", json={"title": "x", "steps": [step]})
    assert free.status_code in (400, 403, 409, 422), free.text
    finish(client, client.delete("/api/public-entry/entry"))
    for path in ("/api/workloads", "/api/workloads/preview"):
        generic = client.post(path, json={"adapter": "caddy", "id": "entry-x", "name": "Entry",
                                          "environment": "production"})  # fmt: skip
        assert generic.status_code == 409 and "Public access" in generic.json()["detail"], path
    assert client.rt.store.get("workload", "entry-x") is None


def test_a_proxy_of_your_own_reads_the_list_in_a_fixed_form(client):
    finish(client, client.delete("/api/public-entry/entry"))
    settled(client, client.put("/api/public-entry/external", json={"enabled": True}))
    listed = client.get("/api/public-entry/routes").json()
    assert listed["format"] == 1 and listed["provider"] == "external"
    by_name = {r["hostname"]: r for r in listed["routes"]}
    assert set(by_name) == {"status.workshop.example", "push.workshop.example"}
    status = by_name["status.workshop.example"]
    assert set(status) == {"hostname", "upstream", "scheme", "application", "access",
                           "max_upload_mb", "blocked_paths"}  # fmt: skip
    assert status["scheme"] == "http" and status["access"] == []
    host, _, port = status["upstream"].rpartition(":")
    assert host.count(".") == 3 and port.isdigit()
    assert by_name["push.workshop.example"]["access"], "who may open it is the proxy's to enforce"
    # Withdrawn: gone from the list, which is how the proxy learns to stop serving it.
    finish(client, client.post(f"/api/publications/{STATUS}/withdraw"))
    assert "status.workshop.example" not in str(client.get("/api/public-entry/routes").json())


def test_a_reverse_proxy_of_your_own_only_gets_the_list(client):
    refused = client.put("/api/public-entry/external", json={"enabled": True})
    assert refused.status_code == 409 and "Remove it first" in refused.text
    finish(client, client.delete("/api/public-entry/entry"))
    settled(client, client.put("/api/public-entry/external", json={"enabled": True}))
    state = client.get("/api/public-entry").json()
    assert state["provider"] == "external"
    finish(client, client.post("/api/publications", json=KUMA))
    made = names(client)["kuma.workshop.example"]
    assert made["state"] == "live" and made["target"].endswith(":3001")
    # OpsTend counts the application as reached from the internet all the same.
    live = [p for p in client.rt.store.list("publication") if p["workload_id"] == "kuma"]
    reached = images.reached_from_the_internet(client.rt.store.list("workload"), [], live)
    assert "workload/kuma" in reached
    slot = next(s for s in client.get("/api/system-services").json() if s["slot"] == "public-entry")
    assert "reverse proxy" in slot["detail"]
    settled(client, client.put("/api/public-entry/external", json={"enabled": False}))
    assert client.get("/api/public-entry").json()["provider"] == "none"


def test_loading_again_is_a_job_too(client):
    job = finish(client, client.post("/api/public-entry/apply"))
    assert (
        job["steps"][0]["action"] == "entry.apply" and "requests in progress finish" in job["title"]
    )


# --- an application installed with a port for the public -------------------------------


def test_the_install_preview_says_what_happens_with_and_without_an_entry(client):
    rt = client.rt
    adapter = rt.adapters()["whoami"].model_dump(mode="json")
    adapter["id"] = "hello"
    adapter["services"][0]["ports"][0].update(exposure="public", hostname="hello.workshop.example")
    rt.store.put("adapter", "hello", adapter)
    ask = {"adapter": "hello", "id": "hello", "name": "Hello", "host": "linux:nuc-c",
           "settings": {}}  # fmt: skip
    tried = client.post("/api/workloads/preview", json=ask).json()["isolation"]
    assert "hello.workshop.example" not in str(tried), "a sandbox is never published"
    ask["environment"] = "production"
    shown = client.post("/api/workloads/preview", json=ask)
    assert shown.status_code == 200, shown.text
    lines = " ".join(x["text"] for x in shown.json()["isolation"])
    assert "hello.workshop.example is published: open to everyone" in lines
    job = client.post("/api/workloads", json=ask).json()
    assert job["steps"][-1]["action"] == "publication.publish"
    finish(client, client.delete("/api/public-entry/entry"))
    ask["id"] = "hello-2"
    shown = client.post("/api/workloads/preview", json=ask)
    lines = " ".join(x["text"] for x in shown.json()["isolation"])
    assert "There is no public entry: hello.workshop.example is not published" in lines
    assert "local network only" in lines
    job = client.post("/api/workloads", json=ask).json()
    assert "publication.publish" not in [s["action"] for s in job["steps"]]


# --- who may do what ----------------------------------------------------------------------

ROLES = {
    ("GET", "/api/public-entry"): "viewer",
    ("POST", "/api/public-entry"): "admin",
    ("DELETE", "/api/public-entry/{workload_id}"): "admin",
    ("PUT", "/api/public-entry/external"): "admin",
    ("GET", "/api/public-entry/routes"): "viewer",
    ("PUT", "/api/public-entry/{workload_id}/image"): "admin",
    ("POST", "/api/public-entry/apply"): "operator",
    ("GET", "/api/publications"): "viewer",
    ("GET", "/api/publications/targets"): "viewer",
    ("GET", "/api/workloads/{workload_id}/publications"): "viewer",
    ("POST", "/api/publications/preflight"): "operator",
    ("POST", "/api/publications"): "operator",
    ("POST", "/api/publications/{pub_id}/withdraw"): "operator",
    ("POST", "/api/publications/{pub_id}/restore"): "operator",
    ("DELETE", "/api/publications/{pub_id}"): "operator",
    ("PUT", "/api/publications/{pub_id}/sign-in"): "operator",
    ("PUT", "/api/publications/{pub_id}/access"): "operator",
    ("PUT", "/api/publications/{pub_id}/paths"): "operator",
    ("PUT", "/api/publications/{pub_id}/target-certificate"): "operator",
    ("GET", "/api/publications/sign-in-groups"): "viewer",
    ("GET", "/api/publications/sign-in-source"): "viewer",
    ("POST", "/api/publications/protected-application"): "operator",
    ("POST", "/api/publications/jobs/{job_id}/retry"): "operator",
}


def test_every_route_of_the_entry_declares_who_may_call_it(accounts):  # noqa: F811
    app, _ = accounts
    found = {
        (method, route.path): required(route)
        for route in app.routes
        if hasattr(route, "dependant")
        and (route.path.startswith(("/api/public-entry", "/api/publications"))
             or route.path.endswith("/publications"))
        for method in route.methods - {"HEAD", "OPTIONS"}
    }  # fmt: skip
    assert found.keys() == ROLES.keys()
    assert {k: sorted(v)[0].split()[0] for k, v in found.items()} == ROLES


@pytest.fixture
def no_checks(monkeypatch):
    """The checks of a name ask the DNS of the real world; these tests are about roles."""

    async def nothing(ctx, hostname, certificate="acme", exclude=None, protocol="http"):
        return []

    monkeypatch.setattr(service, "checks", nothing)


def test_roles_hold_on_every_route_of_the_entry(accounts, no_checks):  # noqa: F811
    app, rt = accounts
    boss = signed_in(app, "boss", ADMIN_PW)
    add(boss, "vera", "viewer")
    add(boss, "otto", "operator")
    vera, otto = signed_in(app, "vera", PW, "10.1.0.4"), signed_in(app, "otto", PW, "10.1.0.5")
    stranger = TestClient(app, client=("10.1.0.9", 4000))
    for (method, path), role in ROLES.items():
        url = path.replace("{workload_id}", "kuma").replace("{pub_id}", STATUS)
        assert stranger.request(method, url, json={}).status_code in (401, 403), (method, path)
        if role != "viewer":
            assert vera.request(method, url, json={}).status_code == 403, (method, path)
        if role == "admin":
            assert otto.request(method, url, json={}).status_code == 403, (method, path)
    assert vera.get("/api/publications").status_code == 200
    assert vera.get("/api/workloads/kuma/publications").status_code == 200
    # An operator prepares a public entry; that is a job like any other.
    made = otto.post("/api/publications", json=KUMA)
    assert made.status_code == 200 and made.json()["state"] == "awaiting_approval"
    assert all(d["hostname"] != KUMA["hostname"] for d in rt.store.list("publication"))


def test_a_model_prepares_a_public_entry_but_never_approves_or_sets_the_slot_up(
    accounts,  # noqa: F811
    no_checks,
):
    app, rt = accounts
    session = Session("t", "boss", "Boss", Role.ADMIN, "c", float("inf"), ai=True)
    model = TestClient(_As(app, session), client=("10.1.0.6", 4000))
    for method, url in (
        ("POST", "/api/public-entry"),
        ("DELETE", "/api/public-entry/entry"),
        ("PUT", "/api/public-entry/external"),
        ("PUT", "/api/public-entry/entry/image"),
    ):
        body = {"host": "linux:host-b", "enabled": True}
        assert model.request(method, url, json=body).status_code in (403, 422), url
    assert service.provider(rt.store, dict(rt.adapters())) == "managed"
    made = model.post("/api/publications", json=KUMA)
    assert made.status_code == 200, made.text
    job = made.json()
    decided = model.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert decided.status_code == 403
    withdrawn = model.post(f"/api/publications/{STATUS}/withdraw").json()
    assert (
        model.post(
            f"/api/jobs/{withdrawn['id']}/approve", json={"fingerprint": withdrawn["fingerprint"]}
        ).status_code
        == 403
    )
    assert {d["hostname"]: d["state"] for d in rt.store.list("publication")}[
        "status.workshop.example"
    ] == "live"


# --- what OpsTend proposes by itself ------------------------------------------------------


def propose(**seen):
    engine = type("E", (), {"list": lambda *a, **k: []})()
    return Reconciler(Governor(Policy()), engine).propose(Observations(**seen))


def test_an_exploited_flaw_behind_a_public_entry_withdraws_the_entry_not_the_application():
    flaw = Finding(id="f1", kind="vulnerability", target="workload/kuma", title="t",
                   severity="critical", cve="CVE-2024-1", kev=True, exposed=True)  # fmt: skip
    found = propose(findings=[flaw], public_entries={"kuma": ["pub-a", "pub-b"]},
                    names={"kuma": "Uptime Kuma"})  # fmt: skip
    [p] = [p for p in found if p.category == "quarantine"]
    assert p.urgent and p.target == "workload/kuma"
    assert p.steps == [
        Step(action="publication.withdraw", params={"publication": "pub-a"}),
        Step(action="publication.withdraw", params={"publication": "pub-b"}),
    ]
    assert "Uptime Kuma" in p.title and "CVE-2024-1" in str(p.reason)
    # Without an entry the application itself is closed off, as before.
    [other] = [p for p in propose(findings=[flaw]) if p.category == "quarantine"]
    assert other.steps[0].action == "workload.close"


def test_an_entry_that_is_out_of_date_is_brought_up_to_date():
    [p] = [p for p in propose(entry_stale=True) if p.key == "entry:apply"]
    assert p.steps == [Step(action="entry.apply", params={})] and not p.urgent
    assert not [p for p in propose() if p.key == "entry:apply"]


def test_the_runtime_tells_the_reconciler_what_is_published(client):
    rt = client.rt
    ctx = rt.entry_ctx()
    assert service.live_by_workload(rt.store) == {
        "kuma": [STATUS],
        "push": ["pub-push-workshop-example"],
    }
    # What the scan counts as reached from the internet follows the entries.
    nodes = [n.model_dump(mode="json") for n in rt.fleet().nodes()]
    live = rt.store.list("publication")
    entries = {e.id for e in service.entries(rt.store, ctx.adapters())}
    reached = images.reached_from_the_internet(rt.store.list("workload"), nodes, live, entries)
    assert {"workload/kuma", "workload/entry"} <= reached
    assert "workload/push" not in reached, "limited to private ranges"


def test_withdrawing_is_described_and_reversible_like_every_live_action():
    described = actions.descriptions(Store())
    for action in ("publication.publish", "publication.withdraw", "publication.remove",
                   "entry.apply", "entry.release", "entry.image"):  # fmt: skip
        assert action in described and action not in actions.NOT_YET_LIVE
    assert {"publication.publish", "publication.withdraw", "publication.remove",
            "entry.image"} <= set(actions.ENTRY_REVERSIBLE)  # fmt: skip
    assert "entry.image" in actions.OWN_ENDPOINT, "only its own route, which checks the image"


# --- the security scan ranks by what the internet reaches ---------------------------------


def test_the_scan_counts_what_is_published_now_and_where_the_entry_runs(client):
    rt = client.rt
    reached = fleet.exposure(rt).public
    assert {"service/wl-kuma", "workload/kuma", "workload/entry", "linux:edge-01"} <= reached
    assert not {"service/wl-push", "workload/push"} & reached, "limited to private ranges"
    assert "linux:nuc-c" not in reached, "the application's host is behind the entry"
    # Withdrawn: the application is no longer reached, the entry and its host still are.
    finish(client, client.post(f"/api/publications/{STATUS}/withdraw"))
    reached = fleet.exposure(rt).public
    assert not {"service/wl-kuma", "workload/kuma"} & reached
    assert {"workload/entry", "linux:edge-01"} <= reached


def test_without_an_entry_nothing_is_served_and_nothing_counts_as_reached(client):
    """Found in the lab: after the entry was removed, its public entries stayed in what
    is stored, and the scan went on counting their applications as reached."""
    finish(client, client.delete("/api/public-entry/entry"))
    assert names(client)["status.workshop.example"]["state"] == "live", "kept for a new entry"
    reached = fleet.exposure(client.rt).public
    assert not {"service/wl-kuma", "workload/kuma", "workload/entry", "linux:edge-01"} & reached
    listed = client.get("/api/public-entry/routes").json()
    assert listed["provider"] == "none" and listed["routes"] == []


def test_with_a_reverse_proxy_of_your_own_the_scan_names_no_host(client):
    finish(client, client.delete("/api/public-entry/entry"))
    settled(client, client.put("/api/public-entry/external", json={"enabled": True}))
    finish(client, client.post("/api/publications", json=KUMA))
    reached = fleet.exposure(client.rt).public
    assert {"service/wl-kuma", "workload/kuma"} <= reached
    assert not [x for x in reached if x.startswith("linux:")], "OpsTend does not know the proxy"
    assert "workload/entry" not in reached


async def test_a_flaw_on_the_host_of_the_entry_ranks_above_the_same_flaw_elsewhere(
    tmp_path, monkeypatch
):
    """The whole path of the scan (`security.fleet.run`): the same exploited flaw on
    two hosts is critical only where the internet arrives."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)

    async def write(command):
        rt.store.apply(command)

    rt.write = write
    rt.demo = False
    rt.data_dir = tmp_path
    for doc in rt.store.list("finding"):
        rt.store.delete("finding", doc["id"])
    rt.machines = {
        host: Linux(host, address, Machine())
        for host, address in (("linux:edge-01", "10.0.0.8"), ("linux:host-b", "10.0.0.9"))
    }
    rt.integrations.local = {"linux:edge-01"}
    service = FakeAdvisories()
    service.kev = {"CVE-2026-1000"}
    monkeypatch.setattr(vulndata, "transport", httpx.MockTransport(service))
    await connect(rt)
    await fleet.run(rt)
    found = {f.target: f for f in rt.fleet().findings() if f.cve == "CVE-2026-1000"}
    at_the_entry, inside = found["linux:edge-01"], found["linux:host-b"]
    assert at_the_entry.kev and inside.kev
    assert at_the_entry.exposed and at_the_entry.severity == "critical"
    assert "reachable from the internet" in at_the_entry.recommendation
    assert not inside.exposed and inside.severity == "high"


def test_the_preview_names_what_is_forwarded_and_for_whom(client):
    game = {**GUEST, "hostname": "game.workshop.example", "port": 25565, "protocol": "udp",
            "public_port": 34197, "access": ["198.51.100.0/24"]}  # fmt: skip
    step = client.post("/api/publications", json=game).json()["steps"][0]
    assert step["effect"] == (
        "Forward UDP port 34197 of the entry to media (VM 101), port 25565 - only for "
        "198.51.100.0/24"
    )


# --- sign-in in front of a published name -------------------------------------------------


def with_identity(c):
    from test_entry_guard import identity_app

    host = c.rt.store.get("workload", "kuma")["host_id"]
    found = identity_app(c.rt.store, host=host)
    # As the reconciler found it last: the service protects no name yet.
    c.rt.store.set_meta(service.guard.SEEN, json.dumps({"provider": found.id, "guards": {}}))
    return found


def test_public_web_publications_ask_for_sign_in_by_default(client):
    with_identity(client)
    r = client.post("/api/publications", json=KUMA)
    assert "people sign in first" in r.json()["steps"][0]["effect"]
    finish(client, r)
    made = names(client)["kuma.workshop.example"]
    assert made["sign_in"] == {"mode": "required", "groups": []}
    assert service.guard.seen(client.rt.store)["guards"] == {"kuma.workshop.example": []}
    # Limited to address ranges, or chosen explicitly: no sign-in in front.
    inside = {**KUMA, "hostname": "inside.workshop.example", "access": ["192.168.1.0/24"]}
    finish(client, client.post("/api/publications", json=inside))
    assert names(client)["inside.workshop.example"]["sign_in"]["mode"] == "none"
    bare = {**KUMA, "hostname": "bare.workshop.example", "sign_in": {"mode": "none"}}
    r = client.post("/api/publications", json=bare)
    assert "open to everyone who knows the name" in r.json()["steps"][0]["effect"]
    # The place where people sign in is never put behind itself.
    door = {"workload": "sign-in", "service": "server", "port": 9000,
            "hostname": "login.workshop.example"}  # fmt: skip
    finish(client, client.post("/api/publications", json=door))
    assert names(client)["login.workshop.example"]["sign_in"]["mode"] == "none"
    # An administration port behind a sign-in needs no extra choice.
    admin = {**GUEST, "port": 8006, "hostname": "pve.workshop.example",
             "sign_in": {"mode": "required", "groups": ["ops"]}}  # fmt: skip
    r = client.post("/api/publications", json=admin)
    assert r.status_code == 200, r.text
    assert "members of ops" in r.json()["steps"][0]["effect"]


def test_sign_in_without_identity_explains_what_is_needed(client):
    asked = {**KUMA, "sign_in": {"mode": "required"}}
    r = client.post("/api/publications", json=asked)
    assert r.status_code == 422 and "Users and sign-in" in r.text
    # Without one, a public name stays as before: open to everyone who knows it.
    r = client.post("/api/publications", json=KUMA)
    assert "open to everyone who knows the name" in r.json()["steps"][0]["effect"]
    with_identity(client)
    bad = {**asked, "sign_in": {"mode": "required", "groups": ["Ops Team"]}}
    r = client.post("/api/publications", json=bad)
    assert r.status_code == 422 and "lowercase" in r.text
    tcp = {**asked, "protocol": "tcp", "public_port": 3001, "open_to_everyone": True}
    r = client.post("/api/publications", json=tcp)
    assert r.status_code == 422 and "TCP or UDP" in r.text


def test_protected_application_job_cannot_publish_without_a_group(client):
    with_identity(client)
    path = "/api/publications/protected-application"
    assert client.post(path, json={**KUMA, "groups": []}).status_code == 422
    r = client.post(path, json={**KUMA, "groups": ["ops"], "access": ["192.168.1.0/24"]})
    assert r.status_code == 200, r.text
    assert "kuma.workshop.example" not in names(client)
    original = r.json()
    retry = f"/api/publications/jobs/{original['id']}/retry"
    assert client.post(retry).status_code == 409
    before = client.rt.store.get("job", original["id"])
    client.rt.store.put("job", original["id"], {**before, "state": "failed"})
    r = client.post(retry)
    assert r.status_code == 200, r.text
    assert r.json()["id"] != original["id"]
    finish(client, r)
    published = names(client)["kuma.workshop.example"]
    assert published["sign_in"] == {"mode": "required", "groups": ["ops"]}
    assert published["access"] == ["192.168.1.0/24"]
    assert client.post(retry).status_code == 409


def test_changing_sign_in_is_a_job(client):
    url = f"/api/publications/{STATUS}/sign-in"
    r = client.put(url, json={"mode": "required", "groups": ["family"]})
    assert r.status_code == 422 and "Users and sign-in" in r.text
    with_identity(client)
    r = client.put(url, json={"mode": "required", "groups": ["family"]})
    assert r.json()["steps"][0]["action"] == "publication.sign_in"
    assert names(client)["status.workshop.example"]["sign_in"]["mode"] == "none"
    finish(client, r)
    assert names(client)["status.workshop.example"]["sign_in"]["groups"] == ["family"]
    assert service.guard.seen(client.rt.store)["guards"] == {"status.workshop.example": ["family"]}
    again = client.put(url, json={"mode": "required", "groups": ["family"]})
    assert again.status_code == 409
    finish(client, client.put(url, json={"mode": "none"}))
    assert service.guard.seen(client.rt.store)["guards"] == {}
    assert client.put("/api/publications/nothing/sign-in", json={"mode": "none"}).status_code == 404
    # Groups are typed by name unless the sign-in service can list them.
    groups = client.get("/api/publications/sign-in-groups").json()
    assert groups == {"listed": False, "groups": [], "provider": "Sign-in"}
    doc = client.rt.store.get("workload", "sign-in")
    doc["definition"]["actions"].append(
        {"id": "groups-list", "label": "Groups", "service": "glue", "command": ["glue", "groups"],
         "read": True}
    )  # fmt: skip
    client.rt.store.put("workload", "sign-in", doc)
    groups = client.get("/api/publications/sign-in-groups").json()
    assert groups["listed"] and groups["groups"] == ["family", "friends", "ops"]


def test_the_gateway_port_for_api_keys_opens_without_sign_in_and_nothing_else_does(
    client, monkeypatch
):
    from opstend import ai_keys

    rt = client.rt
    doc = rt.store.get("workload", "kuma")
    doc["services"][0]["ports"].append({"container": 9447, "exposure": "public"})
    rt.store.put("workload", "kuma", doc)
    monkeypatch.setattr(ai_keys, "gateway", lambda _rt: "kuma")
    api = {**KUMA, "port": 9447, "hostname": "ai.workshop.example", "upstream_https": True}
    r = client.post("/api/publications", json=api)
    assert r.status_code == 200, r.text
    assert r.json()["steps"][0]["params"]["document"]["sign_in"]["mode"] == "none"
    refused = client.post("/api/publications", json={**api, "sign_in": {"mode": "required"}})
    assert refused.status_code == 422 and "cannot sign in" in refused.json()["detail"]
    management = {**KUMA, "hostname": "gw.workshop.example", "sign_in": {"mode": "none"}}
    refused = client.post("/api/publications", json=management)
    assert refused.status_code == 422 and "only the port for API keys" in refused.json()["detail"]


# --- who may open a published name ----------------------------------------------------------


def test_changing_who_may_open_a_publication_is_a_job_with_before_and_after(client):
    url = "/api/publications/pub-push-workshop-example/access"
    before = names(client)["push.workshop.example"]["access"]
    assert before, "the demo's push name is limited"
    r = client.put(url, json={"access": []})
    assert r.status_code == 200, r.text
    [step] = r.json()["steps"]
    assert step["action"] == "publication.access" and step["params"]["access"] == []
    assert step["effect"] == (
        f"Change who may open push.workshop.example: before only {', '.join(before)}, "
        "after everyone"
    )
    assert names(client)["push.workshop.example"]["access"] == before, "only after approval"
    finish(client, r)
    opened = names(client)["push.workshop.example"]
    assert opened["access"] == [] and opened["public"]
    assert client.put(url, json={"access": []}).status_code == 409
    r = client.put(url, json={"access": ["10.8.0.5", "192.168.1.0/24"]})
    assert (
        "before everyone, after only 10.8.0.5/32, 192.168.1.0/24" in r.json()["steps"][0]["effect"]
    )
    finish(client, r)
    assert names(client)["push.workshop.example"]["access"] == ["10.8.0.5/32", "192.168.1.0/24"]
    # The same order or form of the same ranges is no change.
    same = client.put(url, json={"access": ["192.168.1.0/24", "10.8.0.5/32"]})
    assert same.status_code == 409
    bad = client.put(url, json={"access": ["everyone"]})
    assert bad.status_code == 422 and "not an address range" in bad.text
    assert client.put("/api/publications/nothing/access", json={"access": []}).status_code == 404


def test_opening_a_publication_asks_the_same_as_publishing_it(client, monkeypatch):
    from opstend import ai_keys

    # A TCP port: IPv4 ranges only, and open to everyone only when chosen.
    game = {**GUEST, "hostname": "game.workshop.example", "port": 25565, "protocol": "tcp",
            "public_port": 25565, "access": ["198.51.100.0/24"]}  # fmt: skip
    finish(client, client.post("/api/publications", json=game))
    url = "/api/publications/pub-game-workshop-example/access"
    r = client.put(url, json={"access": ["2001:db8::/32"]})
    assert r.status_code == 422 and "IPv4" in r.text
    r = client.put(url, json={"access": []})
    assert r.status_code == 422 and "address ranges" in r.text
    r = client.put(url, json={"access": [], "open_to_everyone": True})
    assert r.status_code == 200 and "after everyone" in r.json()["steps"][0]["effect"]
    # An administration port open to everyone without sign-in: chosen knowingly.
    pve = {**GUEST, "hostname": "pve.workshop.example", "port": 8006,
           "access": ["10.20.0.0/16"], "upstream_https": True}  # fmt: skip
    finish(client, client.post("/api/publications", json=pve))
    url = "/api/publications/pub-pve-workshop-example/access"
    r = client.put(url, json={"access": []})
    assert r.status_code == 422 and "administer" in r.text
    assert client.put(url, json={"access": [], "admin_port_ok": True}).status_code == 200
    # Of the AI gateway only the port for API keys opens to everyone without sign-in.
    doc = client.rt.store.get("workload", "kuma")
    doc["services"][0]["ports"].append({"container": 9447, "exposure": "public"})
    client.rt.store.put("workload", "kuma", doc)
    monkeypatch.setattr(ai_keys, "gateway", lambda _rt: "kuma")
    keys = {**KUMA, "port": 9447, "hostname": "ai.workshop.example", "upstream_https": True,
            "access": ["192.168.1.0/24"]}  # fmt: skip
    finish(client, client.post("/api/publications", json=keys))
    r = client.put("/api/publications/pub-ai-workshop-example/access", json={"access": []})
    assert r.status_code == 200, r.text
    management = {**KUMA, "hostname": "gw.workshop.example", "access": ["192.168.1.0/24"]}
    finish(client, client.post("/api/publications", json=management))
    r = client.put("/api/publications/pub-gw-workshop-example/access", json={"access": []})
    assert r.status_code == 422 and "only the port for API keys" in r.text


def test_the_job_for_network_rules_says_what_is_published(client):
    published = names(client)["status.workshop.example"]["workload_id"]
    shown = client.get(f"/api/workloads/{published}").json()["workload"]
    response = client.put(
        f"/api/workloads/{published}/network",
        json={"network": shown["network"], "connections": shown["connections"]},
    )
    assert response.status_code == 200, response.text
    reason = response.json()["reason"]
    assert "status.workshop.example" in reason and "nothing is published" not in reason


def test_a_stopped_application_is_not_published_at_a_name_nothing_would_answer(client):
    def stopped(workload_id):
        doc = client.rt.store.get("workload", workload_id)
        doc["state"] = "stopped"
        client.rt.store.put("workload", workload_id, doc)

    finish(client, client.post(f"/api/publications/{STATUS}/withdraw"))
    stopped("kuma")
    for r in (
        client.post("/api/publications", json=KUMA),
        client.post(f"/api/publications/{STATUS}/restore"),
    ):
        assert r.status_code == 409 and "is stopped" in r.text, r.text
    # A forwarded port needs no answer to be given out.
    tcp = {**KUMA, "protocol": "tcp", "public_port": 2222, "access": ["192.0.2.0/24"]}
    r = client.post("/api/publications", json={**tcp, "hostname": "raw.workshop.example"})
    assert r.status_code == 200, r.text
