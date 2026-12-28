"""A virtual machine OpsTend keeps switched off holds nothing back (#1059)."""

from __future__ import annotations

import contextlib

import pytest

from opstend.entry import paths, trust
from opstend.workloads import holdback, kept
from test_kept_data import demo as kept_demo
from test_kept_data import node, removed_with_data
from test_vm_deploy import live

demo = kept_demo
MACHINE = {"kind": "proxmox-vm", "name": "vm-safe", "host": "linux:vm-safe"}


def on_the_fleet(demo, monkeypatch, **machine):
    removed_with_data(demo, guest=MACHINE)
    node(demo, "vm-safe", "linux:vm-safe", **machine)
    monkeypatch.setattr(demo.rt, "demo", False)


@pytest.mark.parametrize(
    ("voter", "state", "held"),
    [(False, "suspect", False), (False, "down", False),
     (False, "healthy", True), (True, "down", True)],
)  # fmt: skip
def test_no_check_counts_the_machine_of_kept_data_while_it_is_off(
    demo,
    monkeypatch,
    voter,
    state,
    held,
):
    on_the_fleet(demo, monkeypatch, voter=voter, state=state)
    assert ("vm-safe" in holdback.old_nodes(demo.rt, "no-node-has-this")) is held
    assert ("vm-safe" in paths.old_nodes(demo.rt.store)) is held
    assert ("vm-safe" in trust.old_nodes(demo.rt.store)) is held


def test_a_node_that_is_off_and_holds_nothing_may_also_be_removed(demo, monkeypatch):
    on_the_fleet(demo, monkeypatch)
    node(demo, "gone", "linux:gone", state="down")
    w = kept.revived(kept.find(demo.rt.store, "safe"), None)
    said = " ".join(kept.missing(demo.rt, w))
    assert "Update OpsTend on these nodes first" in said
    assert "removed from the fleet instead: gone." in said


def old_machine(store):
    store.put("node", "vm", {"id": "vm", "name": "vm-adminer", "host_id": "host-vm",
                             "state": "healthy", "version": "0.0.1"})  # fmt: skip


async def take_up(backend):
    with contextlib.suppress(Exception):  # the stand-in machines may not satisfy every check
        await backend._workload(
            "workload.deploy", {"workload": "adminer", "host": "host-vm", "kept": True}
        )


async def test_taking_up_brings_the_machine_up_to_date_and_goes_on_without_it(monkeypatch):
    import opstend

    backend, store, log = live(monkeypatch, guest={"kind": "proxmox-vm", "host": "host-vm"})
    old_machine(store)

    async def update(node_id, version, job_id=None):
        log.append(f"update {node_id} {version}")
        raise RuntimeError("no such release")

    backend._self_update = update
    await take_up(backend)
    assert log[:2] == ["guests boot", f"update vm {opstend.__version__}"]
    assert any(line.startswith("vm:") for line in log[2:]), "the application goes on"


async def test_a_machine_that_is_up_to_date_is_not_updated(monkeypatch):
    import opstend

    backend, store, log = live(monkeypatch, guest={"kind": "proxmox-vm", "host": "host-vm"})
    old_machine(store)
    store.put("node", "vm", {**store.get("node", "vm"), "version": opstend.__version__})

    async def update(node_id, version, job_id=None):
        log.append("update")

    backend._self_update = update
    await take_up(backend)
    assert "update" not in log


def test_the_job_says_that_the_machine_is_brought_up_to_date(demo):
    from opstend import actions, i18n

    removed_with_data(demo, guest=MACHINE)
    node(demo, "vm-safe", "linux:vm-safe")
    said = actions.descriptions(demo.rt.store)["workload.deploy"][1](
        {"workload": "safe", "host": "linux:vm-safe", "kept": True}
    )
    assert "brought up to date first" in i18n.render(said.meta(), "en")
    assert "zuerst" in i18n.render(said.meta(), "de").lower()
