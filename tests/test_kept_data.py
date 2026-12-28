"""An application removed with its data kept finds that data again (#955). Nothing that
happens to a new installation under its name loses the way back to it."""

import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import TERMINAL
from opstend.runtime import Runtime
from test_remove_vm_app import World


@pytest.fixture
def demo():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        client.rt = rt  # type: ignore[attr-defined]
        yield client


def ask(demo, **more):
    request = {"adapter": "vaultwarden", "id": "safe", "name": "safe",
               "secrets": {"admin_token": "x"}, "environment": "production", **more}  # fmt: skip
    return demo.post("/api/workloads", json=request)


def put(demo, kind, doc_id, data):
    demo.portal.call(demo.rt.write, {"op": "put", "kind": kind, "id": doc_id, "data": data})


def wait(demo, job_id):
    for _ in range(500):
        if demo.rt.engine.get(job_id).state in TERMINAL:
            return
        time.sleep(0.02)
    raise AssertionError(demo.rt.engine.get(job_id).state)


def removed_with_data(demo, **more):
    """`safe` as a removal that keeps its data leaves it."""
    job = ask(demo).json()
    demo.portal.call(demo.rt.engine.withdraw, job["id"], "test")
    doc = demo.rt.store.get("workload", "safe")
    doc.update(state="removed", has_data=True, **more)
    put(demo, "workload", "safe", doc)
    return demo.rt.store.get("workload", "safe")


def secrets_of(demo):
    return {s["id"] for s in demo.rt.store.list("secret") if s.get("owner") == "workload/safe"}


def test_a_rejected_installation_leaves_the_removed_application_and_its_data_findable(demo):
    before = removed_with_data(demo)
    sealed = secrets_of(demo)
    job = again(demo).json()
    assert demo.post(f"/api/jobs/{job['id']}/reject", json={}).status_code == 200
    assert demo.rt.store.get("workload", "safe") == before
    assert secrets_of(demo) == sealed


def test_a_discarded_installation_leaves_the_removed_application_and_its_data_findable(demo):
    before = removed_with_data(demo)
    sealed = secrets_of(demo)
    job = again(demo).json()
    demo.portal.call(demo.rt.engine.withdraw, job["id"], "test")
    assert demo.post("/api/workloads/safe/discard").status_code == 200
    assert demo.rt.store.get("workload", "safe") == before
    assert secrets_of(demo) == sealed


def test_a_second_refused_job_under_the_name_changes_nothing_either(demo):
    before = removed_with_data(demo)
    for _ in range(2):
        job = again(demo).json()
        demo.post(f"/api/jobs/{job['id']}/reject", json={})
    assert demo.rt.store.get("workload", "safe") == before


def test_the_note_carries_no_secret_value(demo):
    removed_with_data(demo)
    again(demo)
    note = demo.rt.store.get("kept-data", "safe")
    assert note["record"]["secrets"] and "sealed" not in str(note) and "'x'" not in str(note)


def again(demo, **more):
    """What a person sends who installs under the name of a removed application."""
    request = {"adapter": "vaultwarden", "id": "safe", "name": "safe",
               "environment": "production", **more}  # fmt: skip
    return demo.post("/api/workloads", json=request)


def test_installing_again_takes_the_old_data(demo):
    before = removed_with_data(demo)
    sealed = secrets_of(demo)
    job = again(demo)
    assert job.status_code == 200, job.text
    now = demo.rt.store.get("workload", "safe")
    for field in ("secrets", "host_id", "guest", "adapter_version", "services", "has_data"):
        assert now.get(field) == before.get(field), field
    assert now["state"] == "draft" and secrets_of(demo) == sealed
    step = next(s for s in job.json()["steps"] if s["action"] == "workload.deploy")
    assert step["params"]["kept"] is True and "fresh" not in step["params"]
    assert "old data" in job.json()["reason"]


def test_the_application_runs_again_and_nothing_is_noted_apart_any_more(demo):
    removed_with_data(demo)
    job = again(demo).json()
    assert demo.post(f"/api/jobs/{job['id']}/approve", json={}).status_code == 200
    wait(demo, job["id"])
    assert demo.rt.store.get("workload", "safe")["state"] == "running"
    assert demo.rt.store.get("kept-data", "safe") is None


def test_refusing_to_take_the_old_data_leaves_it(demo):
    before = removed_with_data(demo)
    sealed = secrets_of(demo)
    job = again(demo).json()
    demo.post(f"/api/jobs/{job['id']}/reject", json={})
    assert demo.rt.store.get("workload", "safe") == before and secrets_of(demo) == sealed


@pytest.mark.parametrize(
    ("given", "named"),
    [
        ({"secrets": {"admin_token": "another"}}, "admin_token"),
        ({"host": "host-that-is-not-its-own"}, "safe"),
        ({"adapter": "whoami"}, "safe"),
    ],
)
def test_what_does_not_fit_the_old_data_is_refused_and_changes_nothing(demo, given, named):
    before = removed_with_data(demo)
    refused = again(demo, **given)
    assert refused.status_code == 409, refused.text
    assert named in refused.json()["detail"]
    assert demo.rt.store.get("workload", "safe") == before


def test_old_data_without_one_of_its_passwords_is_not_started(demo):
    removed_with_data(demo)
    for secret_id in secrets_of(demo):
        demo.portal.call(demo.rt.write, {"op": "delete", "kind": "secret", "id": secret_id})
    refused = again(demo)
    assert refused.status_code == 409 and "admin_token" in refused.json()["detail"].lower()


def test_old_data_whose_computer_is_gone_is_refused(demo):
    before = removed_with_data(demo)
    demo.portal.call(demo.rt.write, {"op": "delete", "kind": "host", "id": before["host_id"]})
    assert again(demo).status_code == 409


def test_the_preview_says_that_the_old_data_is_taken(demo):
    removed_with_data(demo)
    request = {"adapter": "vaultwarden", "id": "safe", "name": "safe",
               "environment": "production"}  # fmt: skip
    seen = demo.post("/api/workloads/preview", json=request).json()
    assert seen["kept"]["version"] and seen["problems"] == []
    assert seen["host"] == demo.rt.store.get("workload", "safe")["host_id"]


def test_while_a_node_is_older_the_old_data_is_left_alone(demo, monkeypatch):
    """An older leader that refuses such a job would delete the old passwords."""
    from opstend.workloads import holdback

    before = removed_with_data(demo)
    monkeypatch.setattr(holdback, "old_nodes", lambda *a, **k: ["node-b"])
    refused = again(demo)
    assert refused.status_code == 409 and "node-b" in refused.json()["detail"]
    assert demo.rt.store.get("workload", "safe") == before


def node(demo, name, host_id, *, voter=False, state="suspect"):
    doc = next(iter(demo.rt.store.list("node")))
    doc = {**doc, "id": name, "name": name, "host_id": host_id, "voter": voter}
    put(demo, "node", name, {**doc, "state": state, "features": []})


@pytest.mark.parametrize(
    ("voter", "state", "held"),
    [(False, "suspect", False), (False, "down", False),
     (False, "healthy", True), (True, "down", True)],
)  # fmt: skip
def test_the_switched_off_machine_of_kept_data_holds_nothing_back(
    demo, monkeypatch, voter, state, held
):
    """It is off because OpsTend keeps it, so it cannot be updated before it is taken up."""
    from opstend.workloads import holdback, kept

    machine = {"kind": "proxmox-vm", "name": "vm-safe", "host": "linux:vm-safe"}
    removed_with_data(demo, guest=machine)
    node(demo, "vm-safe", "linux:vm-safe", voter=voter, state=state)
    monkeypatch.setattr(holdback, "old_nodes", lambda *a, **k: ["vm-safe"])
    assert kept.old_nodes(demo.rt) == (["vm-safe"] if held else [])


def test_a_new_application_is_not_placed_on_the_machine_of_kept_data(demo):
    machine = {"kind": "proxmox-vm", "name": "vm-safe", "host": "linux:edge-01"}
    removed_with_data(demo, guest=machine)
    request = {"adapter": "whoami", "id": "other", "name": "other", "environment": "production"}
    seen = demo.post("/api/workloads/preview", json=request).json()
    assert machine["host"] not in {c["host_id"] for c in seen["candidates"]}


# -- what a removal on a real fleet notes ------------------------------------------------


@pytest.mark.parametrize("runtime", ["proxmox-vm", "libvirt-vm"])
async def test_a_removal_notes_what_it_keeps_and_a_purge_forgets_it(monkeypatch, runtime):
    world = World(monkeypatch, runtime)
    await world.remove(purge=False)
    note = world.store.get("kept-data", "mqtt")
    assert note["record"]["guest"] == world.guest and note["at"]
    await world.remove(purge=True)
    assert world.store.get("kept-data", "mqtt") is None


# -- the list of kept data, and deleting it ------------------------------------------------


def test_kept_data_is_listed_with_where_it_is(demo):
    removed_with_data(demo)
    entry = next(x for x in demo.get("/api/kept-data").json() if x["id"] == "safe")
    assert entry["name"] == "safe" and entry["host_name"] == "nuc-a" and entry["version"]
    assert "safe" not in {w["id"] for w in demo.get("/api/workloads").json()}


def test_nothing_kept_is_an_empty_list(demo):
    assert demo.get("/api/kept-data").json() == []


def test_deleting_kept_data_says_what_goes_and_leaves_the_backups_unless_asked(demo):
    removed_with_data(demo)
    put(demo, "backup", "b1", {"id": "b1", "workload_id": "safe", "name": "safe",
                              "state": "complete", "host_id": "linux:nuc-a",
                              "stored_on": "linux:nuc-a", "node_id": "n"})  # fmt: skip
    job = demo.post("/api/workloads/safe/actions",
                    json={"action": "remove", "purge": True, "backups": False}).json()  # fmt: skip
    step = job["steps"][0]
    assert step["params"] == {"workload": "safe", "purge": True, "backups": False}
    said = step["effect"]
    assert "data" in said and "1 backup of it stays" in said and "passwords" in said
    assert "delete its data, its secrets and its backups" not in said


def test_removing_with_data_names_what_goes(demo):
    doc = removed_with_data(demo)
    job = demo.post("/api/workloads/safe/actions", json={"action": "remove", "purge": True}).json()
    said = job["steps"][0]["effect"]
    assert doc["services"][0]["volumes"][0]["name"] in said
    assert "1 password or key" in said


def test_removing_and_keeping_the_data_says_how_to_get_back(demo):
    removed_with_data(demo)
    job = demo.post("/api/workloads/safe/actions", json={"action": "remove"}).json()
    assert "Kept data" in job["steps"][0]["effect"]


async def test_deleting_data_but_not_backups_leaves_the_backups_and_the_passwords(monkeypatch):
    world = World(monkeypatch)
    out = await world.backend._workload(
        "workload.remove", {"workload": "mqtt", "purge": True, "backups": False}
    )
    assert "purge" not in world.log and world.vm is None
    assert "backups" in out["note"]


def test_data_whose_record_an_older_leader_dropped_can_still_be_deleted(demo):
    removed_with_data(demo)
    job = again(demo).json()
    demo.post(f"/api/jobs/{job['id']}/reject", json={})
    demo.portal.call(demo.rt.write, {"op": "delete", "kind": "workload", "id": "safe"})
    assert [x["id"] for x in demo.get("/api/kept-data").json()] == ["safe"]
    asked = demo.post("/api/workloads/safe/actions", json={"action": "remove", "purge": True})
    assert asked.status_code == 200, asked.text


def test_an_application_called_kept_is_not_hidden_by_the_list(demo):
    job = ask(demo, id="kept", name="kept").json()
    assert job["state"] == "awaiting_approval"
    assert demo.get("/api/workloads/kept").json()["workload"]["id"] == "kept"


def test_another_display_name_is_taken_the_data_stays(demo):
    removed_with_data(demo)
    assert again(demo, name="Passwords").status_code == 200
    assert demo.rt.store.get("workload", "safe")["name"] == "Passwords"


def test_taking_up_a_lost_machine_waits_for_a_person_whatever_the_policy(demo, monkeypatch):
    from opstend.api import containers_api
    from opstend.core.jobs import NeedsAPerson
    from opstend.workloads import lost

    async def found(rt, w, names, ask, fleet):
        guest = {"kind": "libvirt-vm", "host": w.host_id, "name": "vm-safe", "server": "n"}
        old = {"admin_token": "safe-admin_token-00000000"}
        return lost.Found(name="vm-safe", text="there", guest=guest, secrets=old)

    monkeypatch.setattr(lost, "find", found)
    monkeypatch.setattr(containers_api, "chosen_runtime", lambda *a: "libvirt-vm")
    made = demo.post("/api/tokens", json={"name": "script", "role": "admin", "days": 1}).json()
    job = again(demo, secrets={"admin_token": "x"}, machine="vm-safe")
    assert job.status_code == 200, job.text
    step = job.json()["steps"][0]
    assert step["params"]["approved_by_a_person"] is True and step["params"]["kept"] is True
    by_script = demo.post(
        f"/api/jobs/{job.json()['id']}/approve",
        json={"fingerprint": job.json()["fingerprint"]},
        headers={"authorization": f"Bearer {made['token']}"},
    )
    assert by_script.status_code in (403, 409), by_script.text
    with pytest.raises(NeedsAPerson):
        demo.portal.call(
            demo.rt.engine.approve, job.json()["id"], "policy", job.json()["fingerprint"]
        )
    assert demo.rt.engine.get(job.json()["id"]).state == "awaiting_approval"


async def test_a_deployment_with_old_data_that_fails_clears_nothing_away(monkeypatch):
    from test_vm_deploy import live

    backend, store, log = live(monkeypatch, guest={"kind": "proxmox-vm", "vmid": 9700})
    old = store.get("workload", "adminer") | {"has_data": True}
    store.put("workload", "adminer", old)
    store.put("kept-data", "adminer", {"id": "adminer", "record": old | {"state": "removed"}})

    async def cannot(op, params):
        log.append(f"guests {op}")
        raise RuntimeError("the machine does not start")

    backend.guests = cannot
    with pytest.raises(RuntimeError, match="does not start"):
        await backend._workload(
            "workload.deploy", {"workload": "adminer", "host": "host-vm", "kept": True}
        )
    assert log == ["guests boot"]  # nothing was removed, stopped or unmade
    assert store.get("kept-data", "adminer") and store.get("workload", "adminer")["guest"]


@pytest.mark.parametrize("lang,shown", [("de", "27.12.2026"), ("en", "2026-12-27")])
def test_the_day_of_the_removal_is_written_as_the_language_writes_days(demo, lang, shown):
    removed_with_data(demo)
    put(demo, "kept-data", "safe", {"id": "safe", "at": "2026-12-27T14:43:01+00:00",
                                    "record": demo.rt.store.get("workload", "safe")})  # fmt: skip
    request = {"adapter": "vaultwarden", "id": "safe", "name": "safe", "environment": "production"}
    assert demo.put("/api/session/lang", json={"lang": lang}).status_code == 200
    job = demo.post("/api/workloads", json=request).json()
    assert shown in demo.get(f"/api/jobs/{job['id']}").json()["job"]["reason"]


def test_keeping_the_data_also_says_that_backups_and_passwords_stay(demo):
    removed_with_data(demo)
    put(demo, "backup", "b1", {"id": "b1", "workload_id": "safe"})
    job = demo.post("/api/workloads/safe/actions", json={"action": "remove"}).json()
    said = job["steps"][0]["effect"]
    assert "1 backup of it stays" in said and "Its passwords and keys stay." in said


def test_an_application_already_removed_has_no_firewall_rules_left_to_take_away(demo):
    removed_with_data(demo)
    said = demo.post(
        "/api/workloads/safe/actions", json={"action": "remove", "purge": True, "backups": False}
    ).json()["steps"][0]["effect"]
    assert "firewall rules" not in said


async def test_a_kept_machine_on_libvirt_is_reached_over_its_server_as_before(demo, monkeypatch):
    from opstend.workloads import guest_reach
    from opstend.workloads.models import Workload

    doc = removed_with_data(demo)
    server = demo.rt.store.get("host", doc["host_id"])
    node = {"id": "node-a", "name": "a", "host_id": server["id"]}
    put(demo, "node", "node-a", node)
    w = Workload.model_validate(doc)
    w.runtime, w.host_id = "libvirt-vm", "linux:vm-vdb"
    w.guest = {"server": "node-a", "kind": "libvirt-vm"}
    monkeypatch.setattr(guest_reach, "through_host", lambda _w: True)
    said = " ".join(await guest_reach.notes(demo.rt, w, w.host_id))
    assert f"of {server['name']} leads" in said and "vm-vdb" not in said


def purged_keeping_backups(demo):
    """`safe` removed, its data deleted, a backup of it kept."""
    removed_with_data(demo)
    old = secrets_of(demo)
    put(demo, "backup", "b1", {"id": "b1", "workload_id": "safe"})
    body = {"action": "remove", "purge": True, "backups": False}
    job = demo.post("/api/workloads/safe/actions", json=body).json()
    assert "install an application named safe again" in job["steps"][0]["effect"]
    demo.post(f"/api/jobs/{job['id']}/approve", json={})
    wait(demo, job["id"])
    return old


def generated(demo, ids):
    adapter = demo.rt.adapters()["vaultwarden"]
    names = {s.name for s in adapter.settings if s.generate}
    return {i for i in ids if i.rpartition("-")[0].removeprefix("safe-") in names}


def test_backups_that_were_kept_are_noted_and_stay(demo):
    old = purged_keeping_backups(demo)
    assert demo.rt.store.get("backup", "b1") and secrets_of(demo) == old
    assert set(demo.rt.store.get("kept-backups", "safe")["secrets"]) == old


def test_deleting_everything_drops_the_note_about_kept_backups(demo):
    purged_keeping_backups(demo)
    job = demo.post("/api/workloads/safe/actions", json={"action": "remove", "purge": True}).json()
    demo.post(f"/api/jobs/{job['id']}/approve", json={})
    wait(demo, job["id"])
    assert demo.rt.store.get("kept-backups", "safe") is None


def test_only_backups_kept_are_listed_and_can_be_deleted(demo):
    purged_keeping_backups(demo)
    (row,) = demo.get("/api/kept-data").json()
    assert row["only_backups"] is True and row["backups"] == 1 and row["id"] == "safe"
    body = {"action": "remove", "purge": True, "backups": True}
    job = demo.post("/api/workloads/safe/actions", json=body).json()
    demo.post(f"/api/jobs/{job['id']}/approve", json={})
    wait(demo, job["id"])
    assert demo.get("/api/kept-data").json() == []


def with_generated_password(demo, **more):
    request = {"adapter": "quality-guard", "id": "guard", "name": "guard",
               "environment": "production",
               "settings": {"public_url": "https://guard.example"}, **more}  # fmt: skip
    return demo.post("/api/workloads", json=request)


def run(demo, job):
    assert "id" in job, job
    demo.post(f"/api/jobs/{job['id']}/approve", json={})
    wait(demo, job["id"])


def test_installing_again_takes_the_passwords_the_kept_backups_were_made_with(demo):
    run(demo, with_generated_password(demo).json())
    old = demo.rt.store.get("workload", "guard")["secrets"]
    put(demo, "backup", "b1", {"id": "b1", "workload_id": "guard"})
    body = {"action": "remove", "purge": True, "backups": False}
    run(demo, demo.post("/api/workloads/guard/actions", json=body).json())
    refused = with_generated_password(demo).json()
    assert "Backups of an earlier guard were kept" in refused["reason"]
    assert demo.rt.store.get("workload", "guard")["secrets"] == old
    demo.post(f"/api/jobs/{refused['id']}/reject", json={})
    kept_record = demo.rt.store.get("workload", "guard")
    assert kept_record["state"] == "removed" and kept_record["secrets"] == old
    assert all(demo.rt.store.get("secret", i) for i in old.values())
    run(demo, with_generated_password(demo).json())
    assert demo.rt.store.get("workload", "guard")["secrets"] == old
    assert demo.get("/api/kept-data").json() == []


def test_a_restore_warns_of_another_password_than_the_backup_was_made_with(demo):
    from opstend import actions

    old = {"env": "safe-admin_token-1"}
    store = demo.rt.store
    put(demo, "kept-backups", "safe", {"id": "safe", "secrets": ["safe-admin_token-1"],
                                       "backups": ["b1"]})  # fmt: skip
    put(demo, "workload", "safe", {"id": "safe", "secrets": old})
    assert actions._with_other_passwords(store, {"workload": "safe", "backup": "b1"}, "x") == "x"
    put(demo, "workload", "safe", {"id": "safe", "secrets": {"env": "safe-admin_token-2"}})
    said = actions._with_other_passwords(store, {"workload": "safe", "backup": "b1"}, "x")
    assert "another password for: admin_token" in said
    assert actions._with_other_passwords(store, {"workload": "safe", "backup": "b2"}, "x") == "x"


async def test_the_retention_rule_leaves_the_backups_a_person_kept(monkeypatch):
    from types import SimpleNamespace

    from opstend.workloads import backup_ops
    from opstend.workloads.backups import Backup

    old = datetime(2026, 1, 1, tzinfo=UTC)
    records = [
        Backup(id=f"b{i}", workload_id="mqtt", name="x", kind="scheduled", state="complete",
               created_at=old + timedelta(days=i), host_id="h", stored_on="h", node_id="n")
        for i in range(5)
    ]  # fmt: skip
    gone: list[str] = []
    ops = object.__new__(backup_ops.BackupOps)
    ops.store = SimpleNamespace(get=lambda kind, _i: {"backups": ["b0"]})
    ops.records = lambda _w: records

    async def discard(backup_id: str) -> None:
        gone.append(backup_id)

    ops.discard = discard
    await ops.prune(SimpleNamespace(id="mqtt", backup=SimpleNamespace(keep=3)))
    assert gone == ["b1"]


@pytest.mark.parametrize("runtime,word", [("proxmox-vm", "virtual machine"),
                                          ("proxmox-lxc", "system container")])  # fmt: skip
def test_the_job_says_that_a_machine_is_made_and_where(runtime, word):
    from types import SimpleNamespace

    from opstend.api.workloads import made_on

    w = SimpleNamespace(name="Notes", runtime=runtime, guest=None)
    (said,) = made_on(w, "pve1")
    assert word in said and "pve1" in said
    w.guest = {"name": "vm-notes"}
    assert made_on(w, "pve1") == []
    w.runtime, w.guest = "podman", None
    assert made_on(w, "pve1") == []


def test_another_application_under_the_name_of_kept_data_is_refused(demo):
    removed_with_data(demo)
    before = demo.rt.store.get("workload", "safe")
    request = {"adapter": "whoami", "id": "safe", "name": "safe", "environment": "production"}
    said = demo.post("/api/workloads", json=request)
    assert said.status_code == 409 and "another application" in said.json()["detail"]
    assert demo.rt.store.get("workload", "safe") == before
