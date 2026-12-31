"""The host port a person chose for an application (#1225)."""

import time

import pytest
from fastapi.testclient import TestClient

from opstend import actions
from opstend.ai_tools import catalog as catalog_tools
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.workloads import catalog, host_forward, porting, relocate_job
from opstend.workloads.backup_ops import restored
from opstend.workloads.backups import Backup
from opstend.workloads.plan import host_ports_on, port_clashes, published
from test_app_memory import installed


def app():
    w, adapter = installed()
    web = next(s for s in w.services if s.ports)
    own = porting.offered(w)[0]
    return w, adapter, web, own["key"], own["default"]


def host():
    from opstend.core.models import Host, Platform

    return Host(id="linux:a", name="a", address="10.0.0.1", platform=Platform.LINUX)


def test_a_chosen_port_is_where_it_is_published_and_reset_goes_back():
    w, _adapter, _web, key, number = app()
    target = porting.chosen(w, porting.changed(w, {key: 9000}))
    assert target.host_port(number) == 9000 and target.chosen_ports == {key: 9000}
    assert porting.offered(target)[0]["current"] == 9000
    assert not w.chosen_ports, "the application itself is not touched"
    back = porting.chosen(target, porting.changed(target, {key: None}))
    assert back.host_port(number) == number and not back.chosen_ports and not back.host_ports


def test_every_placement_keeps_the_choice_and_a_sandbox_takes_none():
    w, _adapter, _web, key, _number = app()
    target = porting.chosen(w, {key: 9000})
    assert host_ports_on(target, host(), []) == {key: 9000}
    sandbox = target.model_copy(update={"environment": "sandbox", "sandbox_of": w.id})
    assert host_ports_on(sandbox, host(), [target]).get(key) != 9000


def test_a_chosen_port_that_is_taken_is_said_and_never_replaced():
    w, _adapter, _web, key, _number = app()
    target = porting.chosen(w, {key: 9000})
    other = porting.chosen(w.model_copy(update={"id": "other", "name": "Other"}), {key: 9000})
    other.host_id = target.host_id = "linux:a"
    other.state = "running"
    assert host_ports_on(target, host(), [other]) == {key: 9000}
    assert [c.port for c in port_clashes(target, host(), [other])] == [9000]
    assert published(target)[0][0] == 9000


@pytest.mark.parametrize(
    ("number", "heard"),
    [(0, "from 1 to 65535"), (70000, "from 1 to 65535"), (22, "is used by")],
)
def test_what_cannot_be_chosen_is_refused(number, heard):
    w, _adapter, _web, key, _number = app()
    with pytest.raises(ValueError, match=heard):
        porting.changed(w, {key: number})


def test_nothing_to_change_and_unknown_ports_are_refused():
    w, _adapter, _web, key, number = app()
    with pytest.raises(ValueError, match="Nothing would change"):
        porting.changed(w, {key: number})
    with pytest.raises(ValueError, match="no port"):
        porting.changed(w, {"1/tcp": 9000})


def test_two_ports_can_swap_in_one_change():
    w, _adapter, web, _key, number = app()
    web.ports.append(web.ports[0].model_copy(update={"container": 8081}))
    keys = [p["key"] for p in porting.offered(w)]
    chosen = porting.changed(w, {keys[0]: 8081, keys[1]: number})
    target = porting.chosen(w, chosen)
    assert [p["current"] for p in porting.offered(target)] == [8081, number]
    with pytest.raises(ValueError, match="same number"):
        porting.changed(w, {keys[0]: 8081})


@pytest.mark.parametrize(
    ("adapter", "why"),
    [("caddy", "public entry"), ("openbao", "cannot be changed yet")],
)
def test_what_others_reach_at_a_fixed_port_says_why_not(adapter, why):
    found = catalog.load_builtin()[adapter]
    w2, plain = installed()
    assert why in porting.fixed(w2, found)
    assert not porting.fixed(w2, plain)
    w2.runtime = "libvirt-vm"
    assert "machine of its own" in porting.fixed(w2, plain)


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        session = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers.update({"x-csrf-token": session["csrf"], "accept-language": "en"})
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def ask(client, app="kuma", **body):
    return client.post(f"/api/workloads/{app}/settings", json=body)


def finish(client, job):
    client.post(f"/api/jobs/{job['id']}/approve", json={})
    for _ in range(200):
        found = client.get(f"/api/jobs/{job['id']}").json()["job"]
        if found["state"] in ("succeeded", "failed", "rolled_back"):
            return found
        time.sleep(0.05)
    raise AssertionError("the job did not finish")


def test_the_page_names_old_and_new_and_the_job_publishes_there(client):
    shown = client.get("/api/workloads/kuma").json()
    [port] = shown["ports"]
    assert shown["ports_fixed"] == "" and port["current"] == port["default"] == 3001
    asked = ask(client, ports={port["key"]: 9000})
    assert asked.status_code == 200, asked.text
    step, follows = asked.json()["steps"]
    assert follows["action"] == "entry.apply"  # the demo publishes it
    assert "(3001/tcp): 3001 → 9000" in step["effect"] and "phones" in step["effect"]
    assert "data is not touched" in asked.json()["reason"]
    assert finish(client, asked.json())["state"] == "succeeded"
    doc = client.rt.store.get("workload", "kuma")
    assert doc["host_ports"] == {port["key"]: 9000} == doc["chosen_ports"]
    back = ask(client, ports={port["key"]: None})
    assert finish(client, back.json())["state"] == "succeeded"
    doc = client.rt.store.get("workload", "kuma")
    assert not doc.get("chosen_ports") and not doc["host_ports"]


def test_applications_that_were_told_the_port_are_connected_in_the_same_job(client):
    other = next(d for d in client.rt.store.list("workload") if d["id"] != "kuma")
    other["wiring"] = [
        {"slot": "ai-model", "url": "http://192.168.1.5:3001", "provider": "kuma", "address": "192.168.1.5",
         "port": 3001, "key_name": "k", "secret_id": "s"}
    ]  # fmt: skip
    other["state"] = "running"
    client.rt.store.put("workload", other["id"], other)
    asked = ask(client, ports={"3001/tcp": 9000})
    assert asked.status_code == 200, asked.text
    steps = asked.json()["steps"]
    assert [s["action"] for s in steps] == ["workload.configure", "entry.apply", "workload.rewire"]
    wired = steps[2]["params"]
    assert (wired["workload"], wired["after_port"]) == (other["id"], "kuma")
    assert other["name"] in steps[2]["effect"]


def test_a_port_the_host_holds_for_another_is_refused(client):
    other = next(d for d in client.rt.store.list("workload") if d["id"] != "kuma")
    other.update(host_id=client.rt.store.get("workload", "kuma")["host_id"], state="running")
    other["services"][0]["ports"] = [{"container": 9000, "protocol": "tcp", "exposure": "lan"}]
    client.rt.store.put("workload", other["id"], other)
    said = ask(client, ports={"3001/tcp": 9000})
    assert said.status_code == 409 and other["name"] in said.text, said.text


def test_an_ai_program_cannot_choose_a_port(client):
    tool = catalog_tools.BY_NAME["prepare_application_settings"]
    assert "ports" not in tool.params


def test_a_move_off_the_host_s_ports_waits_for_the_apps_own_port_again():
    w, _adapter, _web, key, _number = app()
    w.host_id, w.state = "linux:a", "running"
    target = porting.chosen(w, {key: 9000})
    store = Store(":memory:")
    said = relocate_job.refusal(target, "proxmox-vm", {}, None, store)
    assert "back to its default" in said
    assert "back to its default" not in relocate_job.refusal(w, "proxmox-vm", {}, None, store)
    assert "back to its default" in relocate_job.refusal(target, "proxmox-lxc", {}, None, store)


def test_the_job_says_the_ports_beside_other_settings_too():
    w, _adapter, _web, key, number = app()
    store = Store(":memory:")
    store.put("workload", w.id, w.model_dump(mode="json"))
    params = {"workload": w.id, "settings": {"x": "y"}, "secrets": {}, "ports": {key: 9000}}
    for failed in (False, True):
        said = actions._configure_effect(store, {**params, "failed": failed})
        assert f"{number} → 9000" in str(said), said


def test_a_restore_keeps_the_port_chosen_today_and_a_reset_stays_a_reset():
    w, _adapter, _web, key, number = app()
    today = porting.chosen(w, {key: 9000})
    record = Backup(
        id="b" * 12,
        workload_id="docs",
        name="Docs",
        host_id="linux:a",
        stored_on="linux:b",
        node_id="n",
        workload=w.model_dump(),
    )
    assert restored(today, record).host_port(number) == 9000
    back = restored(w, record.model_copy(update={"workload": today.model_dump()}))
    assert not back.chosen_ports and back.host_port(number) == number


def test_a_container_with_an_address_of_its_own_is_reached_at_its_own_port():
    """With the internet it publishes nothing on the host: another number would lead nowhere."""
    w, adapter, *_ = app()
    lxc = w.model_copy(update={"runtime": "proxmox-lxc"})
    assert "on Proxmox" in str(porting.fixed(lxc, adapter))
    assert not porting.fixed(w, adapter)


def test_the_port_of_the_sign_in_is_not_chosen_yet():
    """The entry asks it at that port, and OpsTend and applications hold its address."""
    w, adapter, *_ = app()
    identity = adapter.model_copy(update={"provides": ["identity"]})
    assert "cannot be changed yet" in str(porting.fixed(w, identity))


@pytest.mark.parametrize("number", [47500, 47599])
def test_the_ports_opstend_passes_on_are_its_own(number):
    w, _adapter, _web, key, _number = app()
    with pytest.raises(ValueError, match="used by OpsTend"):
        porting.changed(w, {key: number})
    assert number in host_forward.NODE_PORTS
    assert porting.changed(w, {key: 47600}) and porting.changed(w, {key: 47499})


def test_a_published_application_s_entry_follows_in_the_same_job(client):
    """An entry on another host asks at the old number until it is brought up to date."""
    [port] = client.get("/api/workloads/kuma").json()["ports"]

    def steps():
        asked = ask(client, ports={port["key"]: 9000})
        assert asked.status_code == 200, asked.text
        return [s["action"] for s in asked.json()["steps"]]

    for publication in client.rt.store.list("publication"):
        client.rt.store.delete("publication", publication["id"])
    assert steps() == ["workload.configure"]
    entry = {
        **client.rt.store.get("workload", "kuma"),
        "id": "gate",
        "adapter": "caddy-public-entry",
    }
    client.rt.store.put("workload", "gate", {**entry, "state": "running", "wiring": []})
    client.rt.store.put(
        "publication",
        "p",
        {"id": "p", "workload_id": "kuma", "state": "live", "hostname": "kuma.example.org"},
    )
    assert steps() == ["workload.configure", "entry.apply"]
