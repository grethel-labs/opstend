"""Who keeps access to the Proxmox hosts, said by a person: named before the first
enabling, added and taken out while the firewall is on.

The first enabling on a real fleet (2026-12-21) cut its owner off. OpsTend finds most
networks since, but not one nobody came from lately: a second trusted network, or the one
a router hands out to phones that dial in (#713)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from opstend.api import proxmox_api
from opstend.core.jobs import Context, JobError
from opstend.proxmox import firewall, firewall_job, firewall_reach
from opstend.proxmox.firewall import Place
from opstend.proxmox.firewall_safe import IPSET
from opstend.proxmox.firewall_write import Change, ChangeError
from test_proxmox_firewall_job import CLUSTER, world

ME = "198.51.100.7"
TRUSTED = "10.80.0.0/16"
DIAL_IN = "10.50.0.0/24"
FOUND = {TRUSTED: "trusted: signed in to OpsTend"}


def enable(**more: Any) -> Change:
    # Who confirms is not what these tests are about (test_proxmox_firewall_confirm.py).
    return Change(scope="cluster", options={"enable": 1}, confirm="opstend", **more)


def listed(*add: str, remove: tuple[str, ...] = ()) -> Change:
    return Change(scope="cluster", management=list(add), management_remove=list(remove))


async def prepare(rt, action, change: Change, reach=None, me: str = ME, person: str = "anna"):
    found = FOUND if reach is None else reach
    job = firewall_job.build(rt, CLUSTER, change, "anna", [me], found, person)
    step = job.steps[0]
    ctx = Context(job=job, store=rt.store, log=lambda m: None)
    step.effect = await action.preview(step.params, ctx)
    return step, ctx


async def make(rt, action, change: Change, **more: Any) -> dict[str, Any]:
    step, ctx = await prepare(rt, action, change, **more)
    result = await action.run(step.params, ctx)
    assert await action.verify(step.params, ctx, result)
    return result


async def holds(fake) -> set[str]:
    level = await firewall.read_level(fake.client(), Place("cluster"))
    return {m["cidr"] for m in level.ipsets.get(IPSET, [])}


# -- before the first enabling --------------------------------------------------------------


async def test_a_network_a_person_names_is_in_the_preview_and_in_the_list(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    step, ctx = await prepare(rt, action, enable(management=[DIAL_IN]))
    assert f"  {DIAL_IN}: named by anna" in step.effect.splitlines()
    assert f"  {TRUSTED}: trusted: signed in to OpsTend" in step.effect.splitlines()
    await action.run(step.params, ctx)
    assert {DIAL_IN, TRUSTED, ME} <= await holds(fake)


async def test_without_naming_it_the_network_is_not_in_the_list(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable())
    assert DIAL_IN not in await holds(fake) and TRUSTED in await holds(fake)


async def test_a_named_network_is_kept_although_the_rules_there_let_it_in_already(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    fake.level("/cluster/firewall").rules.append({"type": "in", "action": "ACCEPT"})
    await make(rt, action, enable(management=[DIAL_IN]))
    assert DIAL_IN in await holds(fake)


async def test_only_a_person_is_called_the_one_who_named_it(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    step, _ = await prepare(rt, action, enable(management=[DIAL_IN]), person="")
    assert f"  {DIAL_IN}: named in this job" in step.effect.splitlines()
    assert "named by" not in step.effect


@pytest.mark.parametrize("typed", ["10.0.0.999", "10.0.0.1-10.0.0.9", "trusted", "10.0.0.0/33", ""])
def test_what_is_no_network_is_refused_not_left_out_in_silence(tmp_path, typed):
    """`10.0.0.999` and a range passed the check before and were then left out."""
    _fake, _agent, rt, _action = world(tmp_path)
    for change in (enable(management=[typed]), listed(remove=(typed,))):
        with pytest.raises(ChangeError, match="is not an address or network"):
            firewall_job.build(rt, CLUSTER, change, "anna", [ME], {})


def test_every_address_there_is_cannot_be_named(tmp_path):
    _fake, _agent, rt, _action = world(tmp_path)
    with pytest.raises(ChangeError, match="every address"):
        firewall_job.build(rt, CLUSTER, enable(management=["0.0.0.0/0"]), "anna", [ME], {})


async def test_a_named_public_address_gets_in_and_the_preview_says_what_that_means(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    step, ctx = await prepare(rt, action, enable(management=["8.8.4.4"]))
    assert "On the internet: 8.8.4.4/32. Whoever has such an address" in step.effect
    await action.run(step.params, ctx)
    assert "8.8.4.4" in await holds(fake)


async def test_turning_it_on_again_says_who_is_in_the_list_from_before(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable(management=[DIAL_IN]))
    await make(rt, action, Change(scope="cluster", options={"enable": 0}))
    step, _ = await prepare(rt, action, enable())
    today = datetime.now(UTC).date().isoformat()
    assert f"  {DIAL_IN}: named by anna on {today}" in step.effect.splitlines()


# -- while it is on -------------------------------------------------------------------------


async def test_a_network_is_added_and_taken_out_while_the_firewall_is_on(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable())
    before = await holds(fake)
    rules = [dict(r) for r in fake.level("/cluster/firewall").rules]

    step, ctx = await prepare(rt, action, listed(DIAL_IN))
    assert "These networks get management access (SSH, web interface):" in step.effect
    assert f"  {DIAL_IN}: named by anna" in step.effect.splitlines()
    assert "This turns the firewall on" not in step.effect
    await action.run(step.params, ctx)
    assert await holds(fake) == before | {DIAL_IN}

    step, ctx = await prepare(rt, action, listed(remove=(DIAL_IN,)))
    assert "These networks lose management access (SSH, web interface):" in step.effect
    await action.run(step.params, ctx)
    assert await holds(fake) == before
    assert fake.level("/cluster/firewall").rules == rules  # only the list changed


async def test_a_network_somebody_came_from_can_be_taken_out_and_stays_out(tmp_path):
    """The proof put every network it found back into the list, so none could be taken
    out, and the next change would have brought it back."""
    fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable())
    await make(rt, action, listed(remove=(TRUSTED,)))
    assert TRUSTED not in await holds(fake)
    step, ctx = await prepare(
        rt, action,
        Change(scope="cluster", add_rules=[
            {"type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "9100"}
        ]),
    )  # fmt: skip
    assert TRUSTED not in step.effect
    await action.run(step.params, ctx)
    assert TRUSTED not in await holds(fake)


async def test_a_single_address_somebody_came_from_goes_with_its_network(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    reach = {"10.70.4.4/32": "signed in over SSH", "10.70.0.0/16": "guest: a second reason"}
    await make(rt, action, enable(), reach=reach)
    await make(rt, action, listed(remove=("10.70.0.0/16", "10.70.4.4/32")), reach=reach)
    assert not [n for n in await holds(fake) if n.startswith("10.70.")]


async def test_a_change_still_does_not_cut_off_who_gets_in_today(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable())
    rule = {"type": "in", "action": "DROP", "source": TRUSTED, "first": True}
    with pytest.raises(JobError, match=r"cut off .* 10\.80\.0\.0/16"):
        await prepare(rt, action, Change(scope="cluster", add_rules=[rule]))


@pytest.mark.parametrize(
    ("me", "taken", "why"),
    [
        ("10.80.1.5", TRUSTED, r"You work from 10\.80\.1\.5 now\. Without 10\.80\.0\.0/16"),
        (ME, ME, r"You work from 198\.51\.100\.7 now"),
        (ME, "192.0.2.9", r"OpsTend reaches the hosts from 192\.0\.2\.9"),
        (ME, "192.0.2.2", r"OpsTend reaches the hosts from 192\.0\.2\.2"),
    ],
)
async def test_the_network_somebody_works_from_stays(tmp_path, me, taken, why):
    fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable())
    before, writes = await holds(fake), len(fake.writes)
    with pytest.raises(JobError, match=why):
        await prepare(rt, action, listed(remove=(taken,)), me=me)
    assert await holds(fake) == before and len(fake.writes) == writes


async def test_a_public_address_a_person_works_from_and_named_stays_too(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable(management=["9.9.9.9"]))
    with pytest.raises(JobError, match=r"You work from 9\.9\.9\.9 now"):
        await prepare(rt, action, listed(remove=("9.9.9.9",)), me="9.9.9.9")


async def test_what_is_not_in_the_list_cannot_be_taken_out(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable())
    with pytest.raises(JobError, match=r"10\.50\.0\.0/24 is not in the list"):
        await prepare(rt, action, listed(remove=(DIAL_IN,)))


async def test_a_network_that_gets_in_another_way_is_said_so(tmp_path):
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable(management=["10.80.3.0/24"]))
    step, _ = await prepare(rt, action, listed(remove=("10.80.3.0/24",)))
    assert "10.80.3.0/24 is taken out of the list, but still gets in: 10.80.0.0/16" in step.effect
    assert "lose management access" not in step.effect


async def test_losing_a_machine_after_taking_a_network_out_puts_it_back(tmp_path):
    fake, agent, rt, action = world(tmp_path)
    await make(rt, action, enable(management=[DIAL_IN]))
    before = await holds(fake)
    step, ctx = await prepare(rt, action, listed(remove=(DIAL_IN,)))
    real, asked = agent.run, []

    async def run(argv, **kw):
        if argv == ["cat", "/proc/loadavg"]:
            asked.append(argv)
            if len(asked) > 1:  # after the change
                raise OSError("no route to host")
        return await real(argv, **kw)

    agent.run = run  # type: ignore[method-assign]
    with pytest.raises(JobError, match="lost contact"):
        await action.run(step.params, ctx)
    assert await holds(fake) == before


async def test_taking_the_change_back_brings_the_list_back(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable())
    before = await holds(fake)
    step, ctx = await prepare(rt, action, listed(DIAL_IN))
    result = await action.run(step.params, ctx)
    await action.rollback(step.params, ctx, result)
    assert await holds(fake) == before


async def test_what_somebody_added_after_the_preview_stays_in_the_list(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable(management=[DIAL_IN]))
    step, ctx = await prepare(rt, action, listed(remove=(DIAL_IN,)))
    fake.level("/cluster/firewall").ipsets[IPSET].append({"cidr": "10.60.0.0/16"})
    await action.run(step.params, ctx)
    assert "10.60.0.0/16" in await holds(fake) and DIAL_IN not in await holds(fake)


async def test_with_the_firewall_off_the_list_is_kept_for_later(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    step, ctx = await prepare(rt, action, listed(DIAL_IN))
    assert "The datacenter firewall is off: this counts once it is on." in step.effect
    await action.run(step.params, ctx)
    assert await holds(fake) == {DIAL_IN}
    assert fake.level("/cluster/firewall").rules == []


# -- a node ---------------------------------------------------------------------------------


async def test_a_node_says_that_its_access_comes_from_the_datacenter(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    fake.level("/nodes/cn-1/firewall").options["enable"] = "0"
    await make(rt, action, enable(management=[DIAL_IN]))
    node = Change(scope="node", name="cn-1", options={"enable": 1})
    step, _ = await prepare(rt, action, node)
    line = next(x for x in step.effect.splitlines() if "datacenter's set" in x)
    assert IPSET in line and DIAL_IN in line and TRUSTED in line
    with pytest.raises(JobError, match="add them there first"):
        await prepare(rt, action, node.model_copy(update={"management": ["10.60.0.0/16"]}))


async def test_a_network_named_where_no_list_is_kept_is_refused(tmp_path):
    fake, _agent, rt, action = world(tmp_path)
    fake.level("/nodes/cn-1/firewall").options["enable"] = "1"
    await make(rt, action, enable(management=[DIAL_IN]))
    # Nothing else changes at the node: "holds this already" would pass over the network.
    await prepare(rt, action, Change(scope="node", name="cn-1", management=[DIAL_IN]))
    for change in (
        Change(scope="node", name="cn-1", management=["10.60.0.0/16"]),
        Change(scope="node", name="cn-1", management_remove=[DIAL_IN]),
        Change(scope="guest", name="pve:home:9740", management=[DIAL_IN]),
    ):
        with pytest.raises((ChangeError, JobError), match="decided for the datacenter"):
            await prepare(rt, action, change)


# -- what the page shows --------------------------------------------------------------------

NETWORKS = [
    {"id": "t", "name": "trusted", "subnet": "10.80.255.254/16", "source_id": "unifi-1"},
    {"id": "i", "name": "cameras", "subnet": "10.30.0.1/24", "source_id": "unifi-1",
     "isolated": True},
    {"id": "x", "name": "no subnet", "subnet": None},
]  # fmt: skip
TUNNELS = [{"id": "s", "name": "Parents", "networks": ["192.168.77.0/24"], "source_id": "unifi-1"}]
SOURCES = [{"id": "unifi-1", "name": "Console"}]


def client(rt, reach: list[firewall_reach.Reach], monkeypatch, session=None) -> TestClient:
    async def reaching(_rt, _cluster):
        return reach, ["node-b"]

    kinds = {"network": NETWORKS, "tunnel": TUNNELS, "network_source": SOURCES}
    hosts = rt.store.list
    rt.store.list = lambda kind: kinds.get(kind) or hosts(kind)
    monkeypatch.setattr(firewall_job, "reaching", reaching)
    monkeypatch.setattr(firewall_job, "cluster_of", lambda _rt, name: name)
    app = FastAPI()
    who = session or SimpleNamespace(user="anna", ai=False)
    proxmox_api.routes(app, rt, lambda: who, lambda: who, lambda: who, lambda x: x)
    return TestClient(app, client=(ME, 50000))


REACH = [
    firewall_reach.Reach(TRUSTED, "trusted: signed in to OpsTend", "2026-12-20T10:00:00+00:00"),
    firewall_reach.Reach("8.8.4.4/32", "signed in to OpsTend"),
    firewall_reach.Reach("10.95.0.0/24", "a network of the host"),
]


def check(web: TestClient, change: Change, **more: Any) -> dict[str, Any]:
    body = change.model_dump(mode="json", exclude_defaults=True)
    answer = web.post(f"/api/proxmox/firewall/{CLUSTER}/check", json=body, **more)
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_the_page_learns_who_keeps_access_and_what_may_be_added(tmp_path, monkeypatch):
    _fake, _agent, rt, _action = world(tmp_path)
    web = client(rt, REACH, monkeypatch)
    access = check(web, enable(management=[DIAL_IN]))["access"]
    by = {n["network"]: n for n in access["networks"]}
    assert by[TRUSTED]["why"] == "trusted: signed in to OpsTend"
    assert access["unheard"] == ["node-b"]
    assert "signed in to OpsTend on node-b" in check(web, enable())["effect"]
    assert by[DIAL_IN]["why"] == "named by anna" and by[DIAL_IN]["named"]
    assert by[f"{ME}/32"]["yours"] and by[f"{ME}/32"]["why"] == "where you work from now"
    assert by["10.95.0.0/24"]["kind"] == "host" and by["192.0.2.9/32"]["kind"] == "opstend"
    assert access["left_out"] == ["8.8.4.4/32"]
    # What a source knows and is not there yet, with the source's name; not `trusted`.
    assert [(o["name"], o["network"], o["source"], o["isolated"]) for o in access["offers"]] == [
        ("cameras", "10.30.0.0/24", "Console", True),
        ("Parents", "192.168.77.0/24", "Console", False),
    ]


async def test_a_public_address_in_the_list_is_not_said_to_have_no_access(tmp_path, monkeypatch):
    """Seen live (2026-12-23): named in an earlier job, it stood in the list and below it
    among those that get no access."""
    fake, _agent, rt, action = world(tmp_path)
    web = client(rt, REACH, monkeypatch)
    assert check(web, enable())["access"]["left_out"] == ["8.8.4.4/32"]
    assert "8.8.4.4/32. Who opens OpsTend" in check(web, enable())["effect"]
    await make(rt, action, enable(management=["8.8.4.4/32"]))
    access = check(web, Change(scope="cluster"))["access"]
    assert "8.8.4.4/32" in [n["network"] for n in access["networks"]]
    assert access["left_out"] == []
    gone = check(web, Change(scope="cluster", management_remove=["8.8.4.4/32"]))["access"]
    assert "8.8.4.4/32" not in [n["network"] for n in gone["networks"]]
    # Turned off and on again, the list still holds it.
    fake.level("/cluster/firewall").options["enable"] = "0"
    again = check(web, enable())
    assert again["access"]["left_out"] == [] and "Who opens OpsTend" not in again["effect"]


async def test_a_network_without_access_is_offered_with_the_reason(tmp_path, monkeypatch):
    _fake, _agent, rt, action = world(tmp_path)
    await make(rt, action, enable())
    await make(rt, action, listed(remove=(TRUSTED,)))
    access = check(client(rt, REACH, monkeypatch), Change(scope="cluster"))["access"]
    assert access["on"] and TRUSTED not in {n["network"] for n in access["networks"]}
    offer = next(o for o in access["offers"] if o["network"] == TRUSTED)
    assert offer["why"] == "trusted: signed in to OpsTend"
    assert offer["seen"] == "2026-12-20T10:00:00+00:00" and offer["name"] == "trusted"
    assert "8.8.4.4/32" not in {o["network"] for o in access["offers"]}


def test_a_wrong_network_is_answered_with_a_sentence(tmp_path, monkeypatch):
    _fake, _agent, rt, _action = world(tmp_path)
    web = client(rt, [], monkeypatch)
    for path in ("check", "jobs"):
        answer = web.post(
            f"/api/proxmox/firewall/{CLUSTER}/{path}",
            json={"scope": "cluster", "management": ["10.0.0.999"]},
        )
        assert answer.status_code == 422
        assert answer.json()["detail"] == "10.0.0.999 is not an address or network."


@pytest.mark.parametrize("asks", ["token", "ai"])
def test_a_token_or_an_ai_is_not_called_a_person(tmp_path, monkeypatch, asks):
    _fake, _agent, rt, _action = world(tmp_path)
    who = SimpleNamespace(user="anna", ai=asks == "ai")
    web = client(rt, [], monkeypatch, who)
    headers = {"authorization": "Bearer x"} if asks == "token" else {}
    effect = check(web, enable(management=[DIAL_IN]), headers=headers)["effect"]
    assert f"{DIAL_IN}: named in this job" in effect and "named by" not in effect
