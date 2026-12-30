"""A move into a virtual machine whose leader ended before the machine was finished: what
is left gets a "Clean up", and its connection code ends with the job (#1240)."""

from types import SimpleNamespace

import pytest

from opstend.cluster.node import Identity
from opstend.workloads import comeback, declined, guests, relocate, relocate_job, runtime_resume
from opstend.workloads.backends import vm
from opstend.workloads.models import Workload
from test_key_before_joining import Leader
from test_runtime_resume import VM, change

GUEST = {"kind": "proxmox-vm", "server": "node-a", "pve_node": "a", "vmid": 101,
         "name": "vm-notes", "mac": "bc:24:11:00:00:01", "address": "",
         "node": "node-vm-notes", "host": "linux:vm-notes", "storage": ""}  # fmt: skip


def cut_off(monkeypatch, answer):
    """The move ended before its machine was handed over; the server says `answer`."""
    store, world, found = change(monkeypatch, running={"linux:a"})
    after = {**found.after, "guest": None, "host_id": "linux:a"}
    found = found.model_copy(update={"after": after, "job": "j1"})
    asked = []

    async def ask(op, params):
        asked.append((op, params.get("job"), params.get("host")))
        if isinstance(answer, Exception):
            raise answer
        return {"guest": answer}

    world.guests = ask
    return store, world, found, asked


async def test_the_begun_machine_gets_a_clean_up(monkeypatch):
    store, world, found, asked = cut_off(monkeypatch, GUEST)
    await runtime_resume.settle(world, found)
    assert asked == [("begun", "j1", "linux:a")]  # looked for, and nothing deleted
    assert world.running == {"linux:a"}
    record = store.get(relocate.KIND, "notes")
    assert record["state"] == "left" and record["never_used"] is True
    assert record["guest"] == GUEST and record["to_host"] == "linux:vm-notes"
    message = store.get("workload", "notes")["message"]
    assert "never used" in message and "delete it" not in message
    await comeback.release(world.write, "notes")  # as the leader does once it is settled
    # A new move points there instead of failing at the machine's name.
    w = Workload.model_validate(store.get("workload", "notes"))
    kept = relocate_job.record_of(store, "notes")
    assert "First remove what is left" in relocate_job.refusal(w, VM, {}, kept, store)


@pytest.mark.parametrize("answer", [None, ConnectionError("no answer")])
async def test_without_a_certain_machine_it_says_where_to_look(monkeypatch, answer):
    store, world, found, _asked = cut_off(monkeypatch, answer)
    await runtime_resume.settle(world, found)
    assert world.running == {"linux:a"} and store.get(relocate.KIND, "notes") is None
    assert "Check there and delete it" in store.get("workload", "notes")["message"]


@pytest.mark.parametrize(
    ("joined", "removed"),
    [
        ({"id": "node-vm-notes", "labels": {"role": "guest-vm"}}, "node-vm-notes"),
        ({"id": "node-vm-notes", "labels": {}}, ""),  # somebody's computer of that name
        (None, ""),
    ],
)
async def test_cleaning_up_takes_the_machine_and_a_late_node(monkeypatch, joined, removed):
    store, world, found, _asked = cut_off(monkeypatch, GUEST)
    await runtime_resume.settle(world, found)
    await comeback.release(world.write, "notes")
    if joined:
        store.put("node", joined["id"], joined)
    gone = []

    async def unmake(rt, w, guest, *, purge):
        gone.append((guest["vmid"], guest["node"], purge))

    async def nothing(*_):
        return None

    monkeypatch.setattr(guests, "unmake", unmake)
    monkeypatch.setattr(relocate, "keep_reach", nothing)
    monkeypatch.setattr(relocate_job, "side_of", lambda rt, host: (None, None))
    rt = SimpleNamespace(store=store, write=world.write)
    job = relocate_job.Clean(rt)
    said = await job.preview({"workload": "notes"}, None)
    assert "cannot be brought back" not in said  # the application was never in it
    await job.run({"workload": "notes"}, None)
    assert gone == [(101, removed, True)]
    assert store.get(relocate.KIND, "notes")["state"] == "back"


def machine(**kw):
    said = {"ref": 101, "ours": True, "job": "j1", "mac": GUEST["mac"]}
    return vm.Machine(**{**said, **kw})


@pytest.mark.parametrize(
    ("found", "certain"),
    [
        ([machine()], True),
        ([machine(), machine(ref=102, job="earlier")], True),
        ([machine(job="other")], False),
        ([machine(job="")], False),  # an older server notes no job
        ([machine(ours=False)], False),
        ([machine(here=False)], False),
        ([machine(mac="")], False),
        ([machine(), machine(ref=102)], False),
        ([], False),
        (None, False),  # the server did not answer
    ],
)
async def test_only_the_machine_this_job_made_counts(monkeypatch, found, certain):
    async def machines(*_):
        return found

    monkeypatch.setattr(declined, "machines", machines)
    monkeypatch.setattr(guests, "backend_of", lambda rt, w: SimpleNamespace(numbered=True))
    monkeypatch.setattr(guests, "_server_node", lambda rt, host: "node-a")
    monkeypatch.setattr(guests, "proxmox_place", lambda rt, host: {"pve_node": "a"})
    w = Workload(id="notes", name="Notes", runtime="proxmox-vm")
    got = await guests.begun_by(SimpleNamespace(), w, "linux:a", "j1")
    assert got == (GUEST if certain else None)


@pytest.mark.parametrize(
    ("job", "state", "joins"),
    [
        ("j1", "running", True),  # also while the next leader has not looked at it yet
        ("j1", "verifying", True),
        ("j1", "failed", False),
        ("j1", "cancelled", False),
        ("j1", None, False),
        ("", None, True),  # made by a person, or by a leader of an earlier version
    ],
)
async def test_a_connection_code_ends_with_its_job(tmp_path, monkeypatch, job, state, joins):
    rt = Leader(tmp_path / "leader", monkeypatch).rt
    code = await rt.issue_join_token(job=job)
    if state:
        rt.store.put("job", "j1", {"id": "j1", "state": state})
    new = Identity(tmp_path / "new")
    if joins:
        await new.join(code, "node-vm-notes", rt.node_info("vm-notes"))
    else:
        with pytest.raises(Exception, match="expired"):
            await new.join(code, "node-vm-notes", rt.node_info("vm-notes"))
    assert (rt.store.get("node", "node-vm-notes") is not None) == joins
