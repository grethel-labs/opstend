import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from opstend.api import containers_api
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads.backends import RUNTIMES


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def test_session_and_security_headers(client):
    r = client.get("/api/session")
    assert r.json()["demo"] is True and r.json()["role"] == "admin"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_csrf_required_for_writes(client):
    token = client.headers.pop("x-csrf-token")
    r = client.post("/api/network/explain", json={"src": "a", "dst": "b"})
    assert r.status_code == 403
    client.headers["x-csrf-token"] = token


def test_overview_has_incidents_and_decisions(client):
    data = client.get("/api/overview").json()
    assert data["counts"]["hosts"] == 5
    assert data["decisions"], "demo seeds decisions"
    # Self-management finds the incident in its first round, in the background after the start.
    deadline = time.monotonic() + 15
    while not any(i["title"].startswith("Restart Sensors") for i in data["incidents"]):
        assert time.monotonic() < deadline, data["incidents"]
        time.sleep(0.05)
        data = client.get("/api/overview").json()
    assert data["cluster"]["role"] == "leader"


def test_guest_job_preview_approve_run(client):
    guests = client.get("/api/guests").json()
    photos = next(g for g in guests if g["name"] == "photos")
    assert "snapshot" in photos["capabilities"]
    job = client.post(
        f"/api/guests/{photos['id']}/jobs",
        json={"action": "power", "params": {"action": "shutdown"}},
    ).json()
    assert job["state"] == "awaiting_approval" and "photos" in job["title"]
    client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    for _ in range(50):
        state = client.get(f"/api/jobs/{job['id']}").json()["job"]["state"]
        if state == "succeeded":
            break
        asyncio.run(asyncio.sleep(0.02))
    assert state == "succeeded"
    assert client.get(f"/api/guests/{photos['id']}").json()["guest"]["state"] == "stopped"


def test_network_topology_insights_and_explain(client):
    net = client.get("/api/network").json()
    codes = {i["code"] for i in net["insights"]}
    assert {"vlan-not-carried", "link-downgraded", "poe-budget"} & codes
    topo = client.get("/api/network/topology?layers=physical,network").json()
    assert topo["source"].startswith("@startuml") and "unifi_sw" in topo["hooks"]
    path = client.post(
        "/api/network/explain", json={"src": "client:a4:83:e7:00:00:12", "dst": "pve:home:101"}
    ).json()
    assert path["reachable"] is False  # guest network is isolated


def test_a_path_can_be_asked_by_name(client):
    """Regression: the tool for AI promises "a name or id", but only ids were understood,
    so a model was told "unknown source or target" for machines that exist."""
    graph = client.rt.fleet().graph
    by_id = {"src": "client:a4:83:e7:00:00:12", "dst": "pve:home:101"}
    names = {side: graph.vertices[vid].name for side, vid in by_id.items()}
    expected = client.post("/api/network/explain", json=by_id).json()
    assert client.post("/api/network/explain", json=names).json() == expected
    shouted = {side: name.upper() for side, name in names.items()}
    assert client.post("/api/network/explain", json=shouted).json() == expected
    short = {**by_id, "dst": "101"}  # the last part of an id is enough when it is unique
    assert client.post("/api/network/explain", json=short).json() == expected
    unknown = client.post("/api/network/explain", json={**names, "dst": "no-such-box"}).json()
    assert unknown["reachable"] is False and "no-such-box" in unknown["steps"][0]


def test_updates_plan_and_rollout(client):
    data = client.get("/api/updates").json()
    assert data["waves"] and data["plan_error"] is None
    job = client.post("/api/rollouts", json={}).json()
    assert job["state"] == "awaiting_approval" and len(job["steps"]) >= 3


def test_zorec_rules_answer(client):
    a = client.post(
        "/api/zorec", json={"question": "Which updates are available?", "mode": "edit"}
    ).json()
    assert a["source"] == "rules" and a["actions"][0]["action"] == "rollout.plan"


def test_deploy_analyze_and_validate(client):
    r = client.post(
        "/api/deploy/analyze", json={"repo": "https://github.com/workshop/weather-station"}
    ).json()
    names = [s["name"] for s in r["spec"]["services"]]
    assert names == ["web", "db"]
    db = r["spec"]["services"][1]
    assert any(e["name"] == "POSTGRES_PASSWORD" and e["secret"] for e in db["env"])
    # Building from source is not offered: said plainly, not pretended.
    built = client.post("/api/deploy", json={"spec": r["spec"], "host": r["suggested_host"]})
    assert built.status_code == 422 and "web" in built.json()["detail"]
    # With published images it becomes a drafted adapter, first in a sandbox.
    r["spec"]["services"][0] |= {"image": "docker.io/library/nginx:1.27", "build_context": None}
    secrets = {
        e["name"].lower(): "s3cret-value-long"
        for sv in r["spec"]["services"]
        for e in sv["env"]
        if e["secret"]
    }
    body = {"spec": r["spec"], "host": r["suggested_host"], "secrets": secrets}
    job = client.post("/api/deploy", json=body)
    assert job.status_code == 200, job.text
    assert job.json()["state"] == "awaiting_approval"
    assert job.json()["steps"][0]["action"] == "workload.deploy"
    assert job.json()["target"] == "workload/weather-station-sbx"


def test_policy_requires_admin_and_roundtrips(client):
    p = client.get("/api/policy").json()
    p["kill_switch"] = True
    assert client.put("/api/policy", json=p).json()["kill_switch"] is True


def _wait_job(client, job_id, want="succeeded"):
    for _ in range(100):
        state = client.get(f"/api/jobs/{job_id}").json()["job"]["state"]
        if state in ("succeeded", "failed", "rolled_back"):
            break
        asyncio.run(asyncio.sleep(0.02))
    assert state == want
    return state


def test_workload_sandbox_install_and_promotion(client):
    catalog = client.get("/api/catalog").json()
    assert {a["id"] for a in catalog} >= {"vaultwarden", "jellyfin", "whoami"}
    request = {
        "adapter": "vaultwarden",
        "id": "safe",
        "name": "Safe",
        "secrets": {"admin_token": "correct horse"},
        "environment": "sandbox",
        "network": {"egress": "allowlist", "egress_hosts": ["auth.example.org"]},
    }
    preview = client.post("/api/workloads/preview", json=request).json()
    assert preview["host"] and preview["workload"]["network"]["egress"] == "none"
    assert any("internet" in line["text"].lower() for line in preview["isolation"])
    assert "correct horse" not in str(preview)
    job = client.post("/api/workloads", json=request).json()
    assert job["state"] == "awaiting_approval" and "correct horse" not in str(job)
    client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    _wait_job(client, job["id"])
    wl = client.get("/api/workloads/safe-sbx").json()["workload"]
    assert wl["state"] == "testing" and all(t["ok"] for t in wl["tests"])
    secret_id = wl["secrets"]["ADMIN_TOKEN"]
    assert client.rt.vault.reveal(secret_id) == "correct horse"
    assert "correct horse" not in str(client.rt.store.get("secret", secret_id))
    # A running sandbox has its own data, which is not the production application's data.
    stored = client.rt.store.get("workload", "safe-sbx")
    client.rt.store.put("workload", "safe-sbx", {**stored, "has_data": True})
    promo = client.post("/api/workloads/safe-sbx/actions", json={"action": "promote"}).json()
    assert not client.rt.store.get("workload", "safe")["has_data"]
    assert client.rt.store.get("workload", "safe")["network"]["egress_hosts"] == [
        "auth.example.org"
    ]
    assert "Internet only for:" in promo["reason"]
    assert promo["steps"][0]["params"]["from_sandbox"] == "safe-sbx"
    client.post(f"/api/jobs/{promo['id']}/approve", json={"fingerprint": promo["fingerprint"]})
    _wait_job(client, promo["id"])
    states = {w["id"]: w["state"] for w in client.get("/api/workloads").json()}
    assert states.get("safe") == "running" and "safe-sbx" not in states


def test_device_requests_limit_candidates(client):
    request = {
        "adapter": "home-assistant",
        "id": "ha",
        "name": "Home Assistant",
        "devices": [{"kind": "usb", "selector": "10c4:ea60"}],
        "environment": "production",
    }
    preview = client.post("/api/workloads/preview", json=request).json()
    assert preview["host"] == "linux:host-b"
    rejected = [c for c in preview["candidates"] if not c["fits"]]
    assert any("usb" in " ".join(c["reasons"]) for c in rejected)


def test_a_chosen_host_whose_port_is_taken_is_refused_before_the_job(client):
    """The MQTT broker of the demo runs on pi-sensor and holds port 1883 there."""
    request = {
        "adapter": "mosquitto",
        "id": "second-broker",
        "name": "Second broker",
        "secrets": {"password": "pw-of-the-test"},
        "environment": "production",
    }
    picked = client.post("/api/workloads/preview", json=request).json()
    assert picked["host"] not in (None, "linux:pi-sensor"), "OpsTend avoids it by itself"

    chosen = {**request, "host": "linux:pi-sensor"}
    preview = client.post("/api/workloads/preview", json=chosen).json()
    assert preview["host"] is None
    problem = preview["problems"][0]
    assert "port 1883 is used by MQTT Broker" in problem and "pi-sensor" in problem
    assert "Choose another host" in problem and "fixed address" in problem
    jobs = len(client.get("/api/jobs").json())
    r = client.post("/api/workloads", json=chosen)
    assert r.status_code == 409 and r.json()["detail"] == problem
    assert len(client.get("/api/jobs").json()) == jobs, "no job, nothing stored"
    assert client.rt.store.get("workload", "second-broker") is None

    preview = client.post("/api/workloads/preview", json={**chosen, "address": "192.168.1.50/24"})
    assert preview.json()["host"] == "linux:pi-sensor", "with its own address its ports are its own"


def test_a_chosen_host_without_room_or_devices_is_refused_like_an_automatic_one(client):
    request = {
        "adapter": "home-assistant",
        "id": "ha",
        "name": "Home Assistant",
        "devices": [{"kind": "usb", "selector": "10c4:ea60"}],
        "environment": "production",
        "host": "linux:nuc-c",
    }
    preview = client.post("/api/workloads/preview", json=request).json()
    assert preview["host"] is None and "usb" in preview["problems"][0]
    big = {**request, "devices": [], "resources": {"cpus": 1, "memory_mb": 10_000_000}}
    preview = client.post("/api/workloads/preview", json=big).json()
    assert preview["host"] is None and "memory not yet promised" in preview["problems"][0]
    # nuc-a is a Proxmox server that OpsTend runs on: one machine, whichever id names it.
    proxmox = {**request, "devices": [], "host": "pve:home:node:nuc-a"}
    preview = client.post("/api/workloads/preview", json=proxmox).json()
    assert preview["host"] == "linux:nuc-a", preview


@pytest.mark.parametrize(
    "runtime", [None, "podman", "proxmox-lxc", "proxmox-vm", "libvirt-vm", "later"]
)
@pytest.mark.parametrize("why_not", ["", "The firewall is off."])
def test_the_preview_says_what_is_weaker_than_with_podman(client, monkeypatch, runtime, why_not):
    """Only of what it will run as: by choice, or where nobody chose and it is offered."""
    monkeypatch.setattr(
        containers_api,
        "runtimes_for",
        lambda rt, w, host_id: {**dict.fromkeys(RUNTIMES, ""), "proxmox-lxc": why_not},
    )
    request = {"adapter": "gitea", "id": "git", "name": "Gitea", "environment": "production"}
    if runtime:
        request["runtime"] = runtime
    shown = client.post("/api/workloads/preview", json=request).json()
    weaker = [i["ok"] for i in shown["isolation"] if "no_new_privs" in i["text"]]
    assert weaker == ([False] if runtime in (None, "proxmox-lxc") and not why_not else [])


def test_moving_beside_the_public_entry_is_not_refused_for_port_80(client):
    """ntfy publishes port 80; the public entry on edge-01 listens on it. There ntfy's
    port 80 is published on another port of the host."""
    r = client.post("/api/workloads/push/actions", json={"action": "move", "host": "linux:edge-01"})
    problem = r.json()["detail"]  # edge-01 is too small for it, and says only that
    assert "edge-01" in problem and "CPU" in problem and "port" not in problem


class HostsListening:
    """The `ss` of hosts: sshd on every address of one of them."""

    SSHD = 'tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=801,fd=3))\n'

    def __init__(self, busy: set[str], silent: bool = False):
        self.busy, self.silent, self.asked = busy, silent, []

    def runner(self, host_id):
        from opstend.adapters.runner import Result

        shown = self

        class Host:
            async def run(self, argv, **kw):
                shown.asked.append((host_id, list(argv)))
                if shown.silent:
                    raise ConnectionError("no route to the host")
                out = shown.SSHD if host_id in shown.busy else ""
                return Result(argv, 0, out, "")

        return Host()


def with_listeners(client, monkeypatch, busy, silent=False):
    seen = HostsListening(busy, silent)
    monkeypatch.setattr(client.rt, "host_runner", seen.runner)
    return seen


GITEA = {
    "adapter": "gitea",
    "id": "git",
    "name": "Gitea",
    "address": "192.168.1.50/24",
    "environment": "production",
}


def test_a_port_the_host_already_holds_is_refused_before_a_job_even_with_a_fixed_address(
    client, monkeypatch
):
    """gitea wants 22 for ssh; the host's sshd listens on 0.0.0.0:22."""
    seen = with_listeners(client, monkeypatch, {"linux:nuc-c"})
    chosen = {**GITEA, "host": "linux:nuc-c"}
    preview = client.post("/api/workloads/preview", json=chosen).json()
    assert preview["host"] is None
    problem = preview["problems"][0]
    assert "port 22 is used by sshd" in problem and "nuc-c" in problem
    assert "another port or one address only" in problem and "Choose another host" in problem
    assert ("linux:nuc-c", ["ss", "-Htulnp"]) in seen.asked
    assert {h for h, _ in seen.asked} == {"linux:nuc-c"}, "only the chosen host is asked"
    jobs = len(client.get("/api/jobs").json())
    r = client.post("/api/workloads", json=chosen)
    assert r.status_code == 409 and r.json()["detail"] == problem
    assert len(client.get("/api/jobs").json()) == jobs, "no job, nothing stored"
    assert client.rt.store.get("workload", "git") is None


def test_the_refusal_comes_in_the_readers_language(client, monkeypatch):
    with_listeners(client, monkeypatch, {"linux:nuc-c"})
    ask = {**GITEA, "host": "linux:nuc-c"}
    english = client.post("/api/workloads", json=ask).json()["detail"]
    assert client.put("/api/session/lang", json={"lang": "de"}).status_code == 200
    r = client.post("/api/workloads", json=ask)
    assert r.status_code == 409
    problem = r.json()["detail"]
    assert problem != english and "22" in problem and "sshd" in problem and "nuc-c" in problem
    for word in ("cannot take", "listens on", "another port", "is used by", "Choose"):
        assert word not in problem, word


def test_automatic_choice_goes_to_a_host_where_the_port_is_free(client, monkeypatch):
    with_listeners(client, monkeypatch, {"linux:nuc-c"})
    preview = client.post("/api/workloads/preview", json=GITEA).json()
    assert preview["host"] not in (None, "linux:nuc-c")
    refused = next(c for c in preview["candidates"] if c["host_id"] == "linux:nuc-c")
    assert not refused["fits"] and refused["reasons"] == ["port 22 is used by sshd"]


def test_a_host_that_cannot_be_asked_is_not_refused_for_it(client, monkeypatch):
    with_listeners(client, monkeypatch, set(), silent=True)
    preview = client.post("/api/workloads/preview", json={**GITEA, "host": "linux:nuc-c"})
    assert preview.json()["host"] == "linux:nuc-c"


def test_moving_to_a_host_whose_port_is_held_by_a_program_says_what_to_do(client, monkeypatch):
    """ntfy publishes port 80; a web server on nuc-c listens on every address."""
    seen = with_listeners(client, monkeypatch, {"linux:nuc-c"})
    seen.SSHD = 'tcp LISTEN 0 511 0.0.0.0:80 0.0.0.0:* users:(("nginx",pid=77,fd=6))\n'
    listed = client.get("/api/workloads/push/move-targets").json()["targets"]
    held = next(t for t in listed if t["host_id"] == "linux:nuc-c")
    assert not held["fits"] and "port 80 is used by nginx" in held["reasons"]
    r = client.post("/api/workloads/push/actions", json={"action": "move", "host": "linux:nuc-c"})
    assert r.status_code == 409
    problem = r.json()["detail"]
    assert "port 80 is used by nginx" in problem and "nuc-c" in problem
    assert "Choose another host" in problem and "another port or one address only" in problem
    other = next(t for t in listed if t["host_id"] != "linux:nuc-c" and t["fits"])
    free = client.post(
        "/api/workloads/push/actions", json={"action": "move", "host": other["host_id"]}
    )
    assert free.status_code == 200, free.text


def test_consoles_need_same_origin_and_screens_need_proxmox(client):
    import pytest
    from starlette.websockets import WebSocketDisconnect

    with (
        pytest.raises(WebSocketDisconnect) as exc,
        client.websocket_connect(
            "/api/console?target=host:linux:nuc-c", headers={"origin": "https://evil.example"}
        ) as ws,
    ):
        ws.receive_text()
    assert exc.value.code == 4403
    with client.websocket_connect(
        "/api/console?target=host:linux:nuc-c", headers={"origin": "http://testserver"}
    ) as ws:
        assert b"Demo console" in ws.receive_bytes()
        ws.send_bytes(b"uptime\r")
        out = b""
        for _ in range(40):
            out += ws.receive_bytes()
            if b"load average" in out:
                break
        assert b"load average" in out
    r = client.post("/api/guests/pve:home:101/screen")
    assert r.status_code == 409, r.text


@pytest.mark.parametrize(
    "action",
    ["workload.configure", "workload.recover", "workload.restore", "cluster.remove_node"],
)
def test_actions_with_their_own_checks_cannot_be_created_free_form(client, action):
    """Regression: a free-form job could point an application at any stored secret, or
    "recover" a running application and let fencing remove the original.
    """
    body = {"title": "x", "target": "workload/x", "steps": [{"action": action, "params": {}}]}
    r = client.post("/api/jobs", json=body)
    assert r.status_code == 422 and "own page" in r.json()["detail"], r.text


def test_an_application_never_gets_somebody_elses_secret():
    from opstend import actions
    from opstend.core.jobs import JobError
    from opstend.core.store import Store

    store = Store(":memory:")
    store.put("secret", "mine", {"owner": "workload/wiki"})
    store.put("secret", "vpn-hub-key", {"owner": "vpn/site"})
    actions.own_secrets(store, "wiki", {"password": "mine"})
    for other in ("vpn-hub-key", "nope"):
        with pytest.raises(JobError, match="does not belong"):
            actions.own_secrets(store, "wiki", {"password": other})


def test_a_backup_of_another_application_cannot_hide_behind_a_name():
    from opstend import actions
    from opstend.core.jobs import JobError
    from opstend.core.store import Store

    store = Store(":memory:")
    store.put("backup", "b", {"workload_id": "payroll", "created_at": "2026-11-01T00:00:00Z"})
    describe = actions.descriptions(store)["workload.restore"][1]
    with pytest.raises(JobError, match="another application"):
        describe({"workload": "wiki", "backup": "b"})


@pytest.fixture
def no_jobs_run(monkeypatch):
    """The demo prepares its jobs and runs none. Else its own security patch of edge-01 takes
    the update away about a second after the start, and two readings differ."""

    async def hold(self):
        return None

    monkeypatch.setattr(Runtime, "dispatch", hold)


def test_details_can_be_asked_by_name(no_jobs_run, client):
    """Regression, found in the lab: a model asked for a machine by its name and was told
    it does not exist."""
    hosts = client.get("/api/hosts").json()
    host = next(h for h in hosts if h["id"] == "linux:edge-01")
    by_id = client.get(f"/api/hosts/{host['id']}").json()
    assert by_id["updates"] and by_id["findings"], "something to compare"
    assert client.get(f"/api/hosts/{host['name'].upper()}").json() == by_id
    guest = client.get("/api/guests").json()[0]
    assert client.get(f"/api/guests/{guest['name']}").json()["guest"]["id"] == guest["id"]
    missing = client.get("/api/hosts/no-such-box")
    assert missing.status_code == 404
    twin = {**host, "id": host["id"] + "-twin"}
    client.rt.store.put("host", twin["id"], twin)
    again = client.get(f"/api/hosts/{host['name']}")
    assert again.status_code == 409 and twin["id"] in again.json()["detail"]


def test_a_host_that_cannot_be_reached_is_not_shown_as_healthy(client):
    rt = client.rt
    # edge-01's facts are older than they may be (the demo makes them so): not reachable.
    hosts = {h["id"]: h for h in client.get("/api/hosts").json()}
    assert hosts["linux:edge-01"]["stale"] and hosts["linux:edge-01"]["health"] == "unknown"
    assert hosts["linux:nuc-c"]["health"] == "ok" and not hosts["linux:nuc-c"]["stale"]
    sites = {s["name"]: s for s in client.get("/api/overview").json()["sites"]}
    assert (sites["External"]["ok"], sites["External"]["hosts"]) == (0, 1)
    # A host whose OpsTend node is down, before its facts are old.
    node = next(n for n in rt.fleet().nodes() if n.host_id == "linux:nuc-c")
    rt.store.put("node", node.id, node.model_copy(update={"state": "down"}).model_dump(mode="json"))
    assert client.get("/api/hosts/linux:nuc-c").json()["host"]["health"] == "unknown"
    workshop = {s["name"]: s for s in client.get("/api/overview").json()["sites"]}["Workshop"]
    assert workshop["ok"] == workshop["hosts"] - 1
    # The stored facts are not changed: the health comes back with the node.
    assert next(h for h in rt.fleet().hosts() if h.id == "linux:nuc-c").health == "ok"


def test_a_promotion_keeps_the_machine_the_removed_application_still_has(client):
    """Removed with its data kept, an application in a VM still has that VM: what is taken
    into operation from a sandbox goes there, not into the sandbox's (#900)."""
    from opstend.workloads.catalog import load_builtin
    from opstend.workloads.models import sandbox_from

    app = load_builtin()["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})
    old = {"kind": "libvirt-vm", "server": "node-a", "host": "linux:old", "name": "old"}
    own = {**old, "host": "linux:test", "name": "test"}
    removed = app.model_copy(
        update={"runtime": "libvirt-vm", "guest": old, "host_id": "linux:old",
                "state": "removed", "has_data": True}
    )  # fmt: skip
    sbx = sandbox_from(removed).model_copy(
        update={"guest": own, "host_id": "linux:test", "state": "testing", "tests": []}
    )
    for w in (removed, sbx):
        client.rt.store.put("workload", w.id, w.model_dump(mode="json"))
    promo = client.post(f"/api/workloads/{sbx.id}/actions", json={"action": "promote"})
    assert promo.status_code == 200, promo.text
    stored = client.rt.store.get("workload", "kuma")
    assert stored["guest"] == old and stored["host_id"] == "linux:old" and stored["has_data"]
    assert promo.json()["steps"][0]["params"]["host"] == "linux:old"


@pytest.mark.parametrize(("runtime", "said"), [("proxmox-vm", True), ("libvirt-vm", False)])
def test_taking_a_sandbox_into_operation_says_that_its_address_stays_with_it(client, runtime, said):
    """The application gets a machine of its own, and with it another address (#1241). Behind
    a server's own network it is reached at the server, as before."""
    from opstend.workloads.catalog import load_builtin
    from opstend.workloads.models import sandbox_from

    app = load_builtin()["uptime-kuma"].instantiate("lamp", "Lamp", {}, {})
    own = {"kind": runtime, "server": "node-a", "host": "linux:test", "name": "test",
           "address": "192.0.2.78"}  # fmt: skip
    sbx = sandbox_from(app).model_copy(
        update={"runtime": runtime, "guest": own, "host_id": "linux:test",
                "state": "testing", "tests": []}
    )  # fmt: skip
    client.rt.store.put("workload", sbx.id, sbx.model_dump(mode="json"))
    promo = client.post(f"/api/workloads/{sbx.id}/actions", json={"action": "promote"})
    assert promo.status_code == 200, promo.text
    assert ("than the sandbox (192.0.2.78), by DHCP" in promo.json()["reason"]) is said


def test_a_sandbox_is_never_written_over_another_applications_entry(client):
    """The sandbox's id is cut from the application's and can be somebody else's (#900)."""
    from opstend.workloads.catalog import load_builtin

    adapter = load_builtin()["uptime-kuma"]
    for name, state in (("kuma", "running"), ("kuma-sbx", "running")):
        w = adapter.instantiate(name, name.title(), {}, {}).model_copy(update={"state": state})
        client.rt.store.put("workload", name, w.model_dump(mode="json"))
    before = client.rt.store.get("workload", "kuma-sbx")
    asked = client.post("/api/workloads/kuma/actions", json={"action": "sandbox"})
    assert asked.status_code == 409 and "Kuma-Sbx" in asked.json()["detail"]
    assert client.rt.store.get("workload", "kuma-sbx") == before
