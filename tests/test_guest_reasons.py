"""Clearer reasons for applications in Proxmox containers and VMs (#1014)."""

from opstend import actions
from opstend.core.store import Store
from opstend.workloads import backups


def test_only_podmans_own_words_count_as_lost_secrets():
    assert backups.secrets_were_lost(
        'podman create: Error: no secret with name or id "opstend-upd-notes-x": no such secret'
    )
    assert not backups.secrets_were_lost("app log: there is no secret with name or id configured")


def test_a_job_on_a_guest_gets_a_short_title():
    store = Store()
    store.put("workload", "notes", {"id": "notes", "name": "Notes", "runtime": "proxmox-lxc"})
    p = {"workload": "notes"}
    assert actions.brief(store, "workload.update", p) == "Update Notes"
    assert actions.brief(store, "workload.configure", p) == "Change the settings of Notes"
    assert actions.brief(store, "workload.egress", p) == "Change which hosts Notes may reach"
    assert actions.brief(store, "workload.rewire", p) == "Connect Notes anew"
    assert actions.brief(store, "workload.remove", p) == ""
    store.put("workload", "notes", {"id": "notes", "name": "Notes"})
    assert actions.brief(store, "workload.update", p) == ""


async def test_the_node_that_sees_forwarders_fail_tells_the_one_that_reports(monkeypatch):
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    written = []

    async def write(command):
        written.append(command)
        if command["op"] == "put":
            rt.store.put(command["kind"], command["id"], command["data"])
        else:
            rt.store.delete(command["kind"], command["id"])

    monkeypatch.setattr(rt, "write", write)
    await rt._note_forwarders("notes")
    assert not written and not rt._forwarders_given_up("notes")
    for _ in range(3):
        rt._forwarders.made("notes", 0.0)
    await rt._note_forwarders("notes")
    await rt._note_forwarders("notes")
    assert len(written) == 1
    rt._forwarders = type(rt._forwarders)()  # as the node inside the machine knows nothing
    assert rt._forwarders_given_up("notes")
    await rt._note_forwarders("notes")
    assert not rt._forwarders_given_up("notes")
