"""Clearer reasons for applications in Proxmox containers and VMs (#1014)."""

from types import SimpleNamespace

import pytest

from opstend import actions
from opstend.cluster import reports
from opstend.cluster.consensus import NotLeader
from opstend.config import Config
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.workloads import backups, guest_reach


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


HOST = "linux:carrier"


def carried(rt, host=HOST, state="running"):
    """A virtual machine's application whose forwarders `host` carries."""
    doc = {"id": "notes", "name": "Notes", "runtime": "vm", "state": state, "host_id": "linux:guest",
           "guest": {"forwarded": {"host": host}}}  # fmt: skip
    rt.store.put("workload", "notes", doc)
    return SimpleNamespace(id="notes", guest=doc["guest"])


def fleet(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    written = []

    async def write(command, patience=10.0):
        written.append(command)
        if command["op"] == "put":
            rt.store.put(command["kind"], command["id"], command["data"])
        else:
            rt.store.delete(command["kind"], command["id"])

    monkeypatch.setattr(rt, "write", write)
    return rt, written


def give_up(rt):
    for _ in range(3):
        rt._forwarders.made("notes", 0.0)


async def test_the_node_that_sees_forwarders_fail_tells_the_one_that_reports(monkeypatch):
    rt, written = fleet(monkeypatch)
    w = carried(rt)
    await rt._note_forwarders("notes", HOST)
    assert not written and not rt._forwarders_given_up(w)
    give_up(rt)
    await rt._note_forwarders("notes", HOST)
    await rt._note_forwarders("notes", HOST)
    assert len(written) == 1
    rt._forwarders = type(rt._forwarders)()  # as the node inside the machine knows nothing
    assert rt._forwarders_given_up(w)
    await rt._note_forwarders("notes", HOST)
    assert not rt._forwarders_given_up(w)


async def test_a_note_that_cannot_be_written_stops_nothing_and_is_not_tried_at_once(monkeypatch):
    rt, _ = fleet(monkeypatch)
    carried(rt)
    give_up(rt)
    tried = []

    async def write(command, patience=10.0):
        tried.append(command)
        raise NotLeader(None)

    monkeypatch.setattr(rt, "write", write)
    await rt._note_forwarders("notes", HOST)
    await rt._note_forwarders("notes", HOST)
    assert len(tried) == 1


@pytest.mark.parametrize("state, host", [("removed", HOST), ("running", "linux:elsewhere")])
async def test_the_note_of_an_application_that_left_goes(monkeypatch, state, host):
    rt, written = fleet(monkeypatch)
    w = carried(rt)
    give_up(rt)
    await rt._note_forwarders("notes", HOST)
    rt._forwarders = type(rt._forwarders)()
    moved = carried(rt, host, state)
    if host != HOST:
        assert not rt._forwarders_given_up(moved) and w  # another server's forwarders now
    written.clear()
    await rt._forget_forwarder_notes()
    assert rt.store.list(guest_reach.GIVEN_UP) == []
    assert [c["op"] for c in written] == ["delete"]


def test_a_node_without_a_vote_notes_only_forwarders_it_carries(monkeypatch):
    rt, _ = fleet(monkeypatch)
    carried(rt)
    note = {"op": "put", "kind": guest_reach.GIVEN_UP, "id": "notes",
            "data": {"id": "notes", "host": HOST}}  # fmt: skip
    reports.check(rt.store, HOST, note)
    for other in (
        {**note, "data": {"id": "notes", "host": HOST, "more": "x"}},
        {**note, "id": "nothing", "data": {"id": "nothing", "host": HOST}},
    ):
        with pytest.raises(reports.Refused):
            reports.check(rt.store, HOST, other)
    with pytest.raises(reports.Refused):
        reports.check(rt.store, "linux:elsewhere", note)
    with pytest.raises(reports.Refused):
        reports.check(
            rt.store,
            "linux:elsewhere",
            {**note, "data": {"id": "notes", "host": "linux:elsewhere"}},
        )
    rt.store.put(guest_reach.GIVEN_UP, "notes", note["data"])
    gone = {"op": "delete", "kind": guest_reach.GIVEN_UP, "id": "notes"}
    reports.check(rt.store, HOST, gone)
    with pytest.raises(reports.Refused):
        reports.check(rt.store, "linux:elsewhere", gone)
