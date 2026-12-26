"""What the message after turning a firewall on says about who was seen (#886). Seen live:
it asked a person to open SSH "from" the node's own address, and named a network as silent
that had connected every few seconds, always closing again."""

from __future__ import annotations

from opstend.adapters.runner import Result
from opstend.proxmox.firewall_write import Change
from test_proxmox_firewall_job import CLUSTER, world

MEMBER = "192.0.2.2/32"  # the Proxmox node itself
PERSON = "198.51.100.7/32"


async def watched(tmp_path, connections):
    """Turn the firewall on; `connections`: what `ss` with its flags lists while watched."""
    from test_proxmox_firewall_access import prepare

    _fake, agent, rt, action = world(tmp_path)
    found = {MEMBER: "connected to a management port", "10.80.0.0/16": "signed in to OpsTend"}
    step, ctx = await prepare(
        rt, action, Change(scope="cluster", options={"enable": 1}, confirm="opstend"), found
    )
    real, asked = agent.run, []

    async def run(argv, **kw):
        if argv[0] == "ss" and argv[1].startswith("-Htn"):
            asked.append(argv)
            return Result(argv, 0, connections(argv[1]) if len(asked) > 1 else "", "")
        return await real(argv, **kw)

    agent.run = run  # type: ignore[method-assign]
    result = await action.run(step.params, ctx)
    return result["watch"], action.success_notice(step.params, result)


async def test_a_node_s_own_address_is_nobody_to_wait_for(tmp_path):
    watch, (title, detail) = await watched(tmp_path, lambda _flags: "")
    assert CLUSTER in title
    assert watch["unseen"] == ["10.80.0.0/16", PERSON]
    assert MEMBER not in detail


async def test_a_connection_that_closed_again_is_seen(tmp_path):
    """`ss -a` lists what is closed a moment ago too (TIME-WAIT)."""

    def listed(flags: str) -> str:
        return f"TIME-WAIT 0 0 192.0.2.2:8006 {PERSON[:-3]}:5000\n" if "a" in flags else ""

    watch, _notice = await watched(tmp_path, listed)
    assert PERSON not in watch["unseen"]


async def test_the_message_says_only_what_opstend_saw(tmp_path):
    _watch, (_title, detail) = await watched(tmp_path, lambda _flags: "")
    assert "OpsTend saw no new connection from 10.80.0.0/16" in detail


async def test_a_half_open_connection_is_nobody_who_got_in(tmp_path):
    """SYN-RECV: the answer may never have reached them."""

    def listed(flags: str) -> str:
        return f"SYN-RECV 0 0 192.0.2.2:8006 {PERSON[:-3]}:5000\n"

    watch, _notice = await watched(tmp_path, listed)
    assert PERSON in watch["unseen"]
