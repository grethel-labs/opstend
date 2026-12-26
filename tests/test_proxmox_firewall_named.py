"""Who named a network that keeps access to the Proxmox hosts, and when, is kept and said
long after the job (#736). What is kept goes when the network leaves the list."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from opstend.proxmox import firewall_job, firewall_named, firewall_reach
from opstend.proxmox.firewall_safe import IPSET
from opstend.proxmox.firewall_write import Change
from test_proxmox_firewall_access import (
    DIAL_IN,
    TRUSTED,
    check,
    client,
    enable,
    holds,
    listed,
    make,
    prepare,
)
from test_proxmox_firewall_job import CLUSTER, world

PUBLIC = "8.8.4.4/32"
UNKNOWN = "reason not known, was there already"


def today() -> str:
    return datetime.now(UTC).date().isoformat()


def why_of(rt, monkeypatch, network: str, reach=()) -> dict:
    web = client(rt, list(reach), monkeypatch)
    by = {n["network"]: n for n in check(web, Change(scope="cluster"))["access"]["networks"]}
    return by[network]


async def test_later_the_list_and_the_preview_say_who_named_a_network(tmp_path, monkeypatch):
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable(management=[DIAL_IN]))
    entry = why_of(rt, monkeypatch, DIAL_IN)
    assert entry["why"] == f"named by anna on {today()}"
    assert entry["job"]
    step, _ = await prepare(rt, action, listed(remove=(DIAL_IN,)))
    assert f"  {DIAL_IN}: named by anna on {today()}" in step.effect.splitlines()


async def test_without_a_person_the_job_is_said(tmp_path, monkeypatch):
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable(management=[DIAL_IN]), person="")
    assert why_of(rt, monkeypatch, DIAL_IN)["why"] == f"named in a job on {today()}"


async def test_a_network_in_the_list_without_a_record_says_so(tmp_path, monkeypatch):
    fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable())
    fake.level("/cluster/firewall").ipsets[IPSET].append({"cidr": "10.60.0.0/16"})
    assert why_of(rt, monkeypatch, "10.60.0.0/16")["why"] == UNKNOWN
    await make(rt, action, Change(scope="cluster", options={"enable": 0}))
    step, _ = await prepare(rt, action, enable())
    assert f"  10.60.0.0/16: {UNKNOWN}" in step.effect.splitlines()


async def test_nothing_is_kept_before_the_job_worked_or_after_it_was_taken_back(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable())
    step, ctx = await prepare(rt, action, listed(DIAL_IN))
    assert not rt.store.list(firewall_named.KIND)
    result = await action.run(step.params, ctx)
    assert not rt.store.list(firewall_named.KIND)  # not before the readback
    assert await action.verify(step.params, ctx, result)
    assert rt.store.list(firewall_named.KIND)
    await action.rollback(step.params, ctx, result)
    assert not rt.store.list(firewall_named.KIND)


async def test_taking_a_network_out_drops_what_was_kept(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable(management=[DIAL_IN]))
    await make(rt, action, listed(remove=(DIAL_IN,)))
    assert not rt.store.list(firewall_named.KIND)


async def test_taking_it_out_in_proxmox_drops_what_was_kept(tmp_path, monkeypatch):
    fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable(management=[DIAL_IN]))
    members = fake.level("/cluster/firewall").ipsets[IPSET]
    named = next(m for m in members if m["cidr"] == DIAL_IN)
    keeper = firewall_named.Keeper(rt, clock=lambda: 0.0)
    await keeper.sweep()
    assert rt.store.list(firewall_named.KIND)  # still in the list
    members.remove(named)
    keeper = firewall_named.Keeper(rt, clock=lambda: 0.0)
    await keeper.sweep()
    assert not rt.store.list(firewall_named.KIND)
    members.append(named)  # added again, by hand: nobody knows why
    assert why_of(rt, monkeypatch, DIAL_IN)["why"] == UNKNOWN


async def test_a_proxmox_that_does_not_answer_drops_nothing(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable(management=[DIAL_IN]))
    rt.proxmox_adapter = lambda _c: None
    await firewall_named.Keeper(rt, clock=lambda: 0.0).sweep()
    assert rt.store.list(firewall_named.KIND)


async def test_the_sign_in_from_a_public_address_stays_the_reason(tmp_path, monkeypatch):
    _fake, _agent, rt, action = world(tmp_path)
    at = "2026-12-20T10:00:00+00:00"
    reach = [firewall_reach.Reach(PUBLIC, "signed in to OpsTend", at, signed=True)]
    job = firewall_job.build(
        rt, CLUSTER, enable(management=[PUBLIC]), "anna", [], {}, "anna",
        signed=firewall_named.sign_ins_of(reach),
    )  # fmt: skip
    step = job.steps[0]
    from opstend.core.jobs import Context

    ctx = Context(job=job, store=rt.store, log=lambda m: None)
    step.effect = await action.preview(step.params, ctx)
    result = await action.run(step.params, ctx)
    assert await action.verify(step.params, ctx, result)
    # Months later nobody has signed in from there for long.
    said = why_of(rt, monkeypatch, PUBLIC)["why"]
    assert re.fullmatch(
        rf"named by anna on {today()}, somebody signed in from there, last on 2026-12-20", said
    ), said


async def test_a_sign_in_over_ssh_counts_and_a_connection_does_not(tmp_path):
    reach = [
        firewall_reach.Reach(PUBLIC, "signed in over SSH", None, signed=True),
        firewall_reach.Reach("1.1.1.1/32", "connected to a management port"),
        firewall_reach.Reach(TRUSTED, "signed in to OpsTend", "x", signed=True),
    ]
    assert firewall_named.sign_ins_of(reach) == {PUBLIC: ""}


async def test_opstends_own_addresses_are_not_said_to_have_no_reason(tmp_path, monkeypatch):
    """Seen live: a node's own address said its reason was not known."""
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable())
    assert why_of(rt, monkeypatch, "192.0.2.9/32")["why"] == ""


async def test_a_note_that_cannot_be_dropped_does_not_stop_taking_the_change_back(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable())
    before = await holds(fake)
    step, ctx = await prepare(rt, action, listed(DIAL_IN))
    result = await action.run(step.params, ctx)
    assert await action.verify(step.params, ctx, result)

    async def no_majority(_op):
        raise TimeoutError("no majority")

    rt.write = no_majority
    await action.rollback(step.params, ctx, result)
    assert await holds(fake) == before


async def test_a_network_nobody_named_links_no_job(tmp_path, monkeypatch):
    _fake, _agent, rt, action = world(tmp_path)
    reach = [firewall_reach.Reach(PUBLIC, "signed in to OpsTend", "2026-12-20", signed=True)]
    await make(rt, action, enable(management=[PUBLIC]))
    await rt.write({"op": "delete", "kind": firewall_named.KIND, "id": f"{CLUSTER}:8.8.4.4"})
    await firewall_named.settle(rt, CLUSTER, "j2", [], "", firewall_named.sign_ins_of(reach))
    entry = why_of(rt, monkeypatch, PUBLIC)
    assert "somebody signed in from there" in entry["why"] and entry["job"] == ""


async def test_what_was_kept_about_a_proxmox_system_that_is_gone_goes_with_it(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable(management=[DIAL_IN]))
    rt.proxmox_adapter = lambda _c: None
    rt.store.hosts.clear()  # removed: its inventory goes with its integration
    await firewall_named.Keeper(rt, clock=lambda: 0.0).sweep()
    assert not rt.store.list(firewall_named.KIND)
