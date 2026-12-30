"""An entry that moved is brought up to date by the move itself, and a host that is gone
does not keep the entries from being loaded."""

import json
from types import SimpleNamespace

import pytest

from opstend.entry import service
from opstend.workloads import relocate_job
from opstend.workloads.models import Workload
from test_entry_service import CATALOG, EDGE, HOME, World, app, entry

OTHER = "linux:other"


async def moving() -> tuple[World, SimpleNamespace, Workload]:
    """A published name whose entry is stored in another place by now."""
    w = World(
        entry(),
        app("media", HOME),
        hosts=((EDGE, "192.168.1.20"), (HOME, "192.168.1.21"), (OTHER, "192.168.1.22")),
    )
    await w.publish()
    doc = w.stored()
    w.store.put("publication", doc["id"], doc | {"status": {"serving": True}})
    w.store.put("workload", "entry", entry(host_id=OTHER))
    w.hosts.calls.clear()
    rt = SimpleNamespace(store=w.store, adapters=lambda: CATALOG, entry_ctx=lambda: w.ctx)
    return w, rt, Workload.model_validate(w.store.get("workload", "entry"))


async def test_the_move_of_the_entry_gives_its_new_place_rules_and_configuration():
    w, rt, there = await moving()
    assert service.stale(w.store, CATALOG)
    assert await relocate_job._point_entry(rt, there) == ""
    told = {host for host, argv, _ in w.hosts.calls if argv[-1] == "entry-apply"}
    assert OTHER in told
    assert any(host == OTHER and "reload" in argv for host, argv, _ in w.hosts.calls)
    assert not service.stale(w.store, CATALOG)


async def test_the_move_says_which_names_do_not_answer(monkeypatch):
    w, rt, there = await moving()
    w.hosts.unreached = {"media.example.org"}
    looked = service.moved
    monkeypatch.setattr(service, "moved", lambda ctx, which: looked(ctx, which, wait=0))
    said = await relocate_job._point_entry(rt, there)
    assert "do not answer yet: media.example.org" in said and "keeps trying" in said
    assert w.stored()["status"]["error"], "its publication says so too, not minutes later"


@pytest.mark.parametrize(
    ("target", "silent"),
    [
        ({"ok": None, "why": "unreachable", "detail": "Connection refused"}, True),
        ({"ok": None, "why": "no_tls", "detail": "UNEXPECTED_EOF_WHILE_READING"}, True),
        ({"ok": None, "why": "no_tls", "detail": "TLSV1_ALERT_INTERNAL_ERROR"}, False),
        ({"ok": False, "detail": "unable to get local issuer certificate"}, False),
    ],
    ids=["closed", "a forwarder with nothing behind it", "the entry", "another authority"],
)
async def test_the_port_of_the_server_is_asked_too(target, silent):
    """In a machine behind its server the entry may answer while nobody outside gets there."""
    w, _rt, there = await moving()
    guest = {"kind": "libvirt-vm", "forwarded": {"way": "host", "host": EDGE}}
    w.store.put("workload", "entry", there.model_dump(mode="json") | {"guest": guest})
    w.hosts.target = target
    out = await service.moved(w.ctx, "entry", wait=0)
    assert out == ({"media.example.org": "Nothing answers at 192.168.1.20:443."} if silent else {})
    asked = [(host, ask["port"], ask["trust"]["name"]) for host, ask in w.hosts.looked]
    assert asked == [(EDGE, 443, "media.example.org")]


async def test_a_name_that_did_not_answer_before_is_no_result_of_the_move():
    w, _rt, _there = await moving()
    w.hosts.unreached = {"media.example.org"}
    doc = w.stored()
    w.store.put("publication", doc["id"], doc | {"status": {"serving": False}})
    assert await service.moved(w.ctx, "entry", wait=0) == {}


async def test_an_entry_that_cannot_be_loaded_there_is_said_too():
    w, rt, there = await moving()
    w.hosts.refuse = "reload"
    assert "could not be brought up to date" in await relocate_job._point_entry(rt, there)


@pytest.mark.parametrize("gone", [True, False])
async def test_a_host_that_cannot_be_told_does_not_stop_the_entry(gone):
    """Seen live: the machine an entry had moved out of was removed with it, and every
    attempt to bring the entry up to date ended there."""
    w, _rt, _there = await moving()
    on = w.hosts.on

    def runner(host_id):
        if host_id == EDGE:
            raise ConnectionError(f"OpsTend does not manage {host_id}")
        return on(host_id)

    w.ctx.runner = runner
    if not gone:
        # Only away: its rules may still be open there, so it stays noted and is named,
        # but the entry in its new place is loaded.
        result = await service.run(w.ctx, "entry.apply", {})
        assert OTHER in w.hosts.per_host and EDGE in service.applied(w.store)["hosts"]
        with pytest.raises(service.EntryError, match="on edge"):
            await service.verify(w.ctx, "entry.apply", {}, result)
        assert service.stale(w.store, CATALOG)
        return
    w.store.delete("host", EDGE)
    result = await service.run(w.ctx, "entry.apply", {})
    assert await service.verify(w.ctx, "entry.apply", {}, result)
    assert EDGE not in json.dumps(service.applied(w.store)) and EDGE not in service.guarded(w.store)
    assert not service.stale(w.store, CATALOG)
