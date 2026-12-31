"""Publishing an application on another port: no copy, no backup, and back where it fails."""

import pytest

from opstend.core.jobs import TookBack
from opstend.workloads import porting
from test_app_updates import setup


def changed(ops):
    current = ops.running("notes")
    key = porting.offered(current)[0]["key"]
    return current, porting.chosen(current, {key: 9000}), key


async def test_only_the_containers_are_made_anew(monkeypatch):
    log, store, ops = setup(monkeypatch)
    current, target, key = changed(ops)
    await ops.repoint(current, target)
    doc = store.get("workload", "notes")
    assert doc["host_ports"] == {key: 9000} == doc["chosen_ports"] and doc["state"] == "running"
    assert any(":9000:" in x for x in log), "published on the new port"
    assert not any(x.startswith("copy ") for x in log), "the data is not touched"
    assert not store.list("backup")


async def test_a_port_that_does_not_answer_gives_way_to_the_old_one(monkeypatch):
    _log, store, ops = setup(monkeypatch)
    current, target, _key = changed(ops)
    switch = ops._switch

    async def failing(before, after, *, back=False):
        await switch(before, after, back=back)
        if not back:
            raise RuntimeError("port 9000 does not answer")

    monkeypatch.setattr(ops, "_switch", failing)
    with pytest.raises(TookBack, match="published as before"):
        await ops.repoint(current, target)
    doc = store.get("workload", "notes")
    assert not doc.get("chosen_ports") and not doc["host_ports"] and doc["state"] == "running"
