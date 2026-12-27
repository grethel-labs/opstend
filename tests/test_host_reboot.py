"""Rebooting a machine as a job: once, only with enough controllers left, and done when
it is back.
"""

import asyncio
from types import SimpleNamespace

import pytest

from opstend import hostpower, packages
from opstend.core.store import Store


def nodes(store, *specs):
    for node_id, host, state in specs:
        store.put("node", node_id, {"id": node_id, "host_id": host, "state": state})


def test_a_reboot_that_leaves_too_few_controllers_is_refused():
    store = Store()
    voters = ["a", "b", "c"]
    nodes(store, ("a", "linux:a", "healthy"), ("b", "linux:b", "healthy"), ("c", "linux:c", "down"))
    with pytest.raises(hostpower.RebootRefused, match="1 of 2"):
        hostpower.check_quorum(store, "linux:a", voters)
    store.put("node", "c", {"id": "c", "host_id": "linux:c", "state": "healthy"})
    hostpower.check_quorum(store, "linux:a", voters)  # two are left
    hostpower.check_quorum(store, "linux:other", voters)  # no controller on it
    hostpower.check_quorum(store, "linux:a", ["a"])  # a single controller just pauses


def test_with_two_controllers_the_half_vote_decides_nothing_alone():
    store = Store()
    nodes(store, ("old", "linux:old", "healthy"), ("new", "linux:new", "healthy"))
    doc = store.get("node", "new")
    store.put("node", "new", {**doc, "voter": True, "half_vote": True})
    voters = ["old", "new"]
    hostpower.check_quorum(store, "linux:new", voters)  # the older one decides alone
    hostpower.check_quorum(store, "linux:old", voters)  # nobody decides without it: a pause
    store.put("node", "old", {**store.get("node", "old"), "state": "down"})
    with pytest.raises(hostpower.RebootRefused, match="0 of 1"):
        hostpower.check_quorum(store, "linux:new", voters)


def test_it_reboots_once_even_when_the_job_is_carried_on_by_another_leader():
    store = Store()
    sent = []

    async def write(change):
        store.apply(change)

    async def before():
        return "boot-1"

    async def command():
        sent.append("reboot")

    async def run():
        first = await hostpower.start(store, write, "linux:a", "job-1", before, command)
        again = await hostpower.start(store, write, "linux:a", "job-1", before, command)
        other = await hostpower.start(store, write, "linux:a", "job-2", before, command)
        return first, again, other

    first, again, other = asyncio.run(run())
    assert first == again == {"host": "linux:a", "before": "boot-1"}
    assert sent == ["reboot", "reboot"]  # job-1 once, job-2 once
    assert other["before"] == "boot-1"


def test_it_waits_for_another_boot_and_a_healthy_node():
    answers = iter([OSError("down"), None, "boot-1", "boot-2", "boot-2"])
    healthy = iter([False, True])

    async def now():
        value = next(answers)
        if isinstance(value, Exception):
            raise value
        return value

    done = asyncio.run(hostpower.wait_until_back(now, "boot-1", lambda: next(healthy), 5, 0.001))
    assert done


def test_it_gives_up_when_the_machine_does_not_return():
    async def now():
        raise OSError("down")

    assert not asyncio.run(hostpower.wait_until_back(now, "boot-1", lambda: True, 0.05, 0.01))


def test_systemd_and_openrc_get_their_own_command():
    assert hostpower.reboot_command("systemd") == ["systemctl", "--no-block", "reboot"]
    assert hostpower.reboot_command("openrc") == ["reboot"]
    forced = ["systemctl", "--no-block", "-i", "reboot"]
    assert hostpower.reboot_command("systemd", anyway=True) == forced
    assert hostpower.reboot_command("openrc", anyway=True) == ["reboot"]


def test_a_needed_reboot_is_proposed_and_waits_for_a_person():
    from opstend.core.models import Host
    from opstend.core.policy import Governor, Policy
    from opstend.selfmanage.reconciler import Observations, Reconciler

    engine = type("E", (), {"list": lambda *a, **k: []})()
    host = Host(id="linux:a", name="a", platform="linux", address="1", needs_reboot=True)
    found = [
        p
        for p in Reconciler(Governor(Policy()), engine).propose(Observations(hosts=[host]))
        if p.key == "reboot:linux:a"
    ]
    assert found and found[0].category == "power" and found[0].steps[0].action == "host.reboot"
    assert Governor(Policy()).decide(found[0].category, found[0].target).verdict == "wait_approval"


def test_a_new_leader_carries_on_without_touching_the_machine_that_is_down():
    """Seen in the lab: the leader rebooted its own machine, the next leader took the
    job over and first asked that machine about itself, which failed.
    """
    from opstend.actions import LiveBackend

    store = Store()
    store.put(
        hostpower.KIND, "linux:a", {"id": "linux:a", "job": "j1", "before": "boot-1", "at": 1}
    )
    store.put("host", "linux:a", {"id": "linux:a", "platform": "linux"})

    class Down(dict):
        def __getitem__(self, key):
            raise AssertionError("the machine must not be asked")

    backend = LiveBackend(store, {}, {}, Down())
    result = asyncio.run(backend._reboot({"host": "linux:a", "job": "j1"}))
    assert result == {"host": "linux:a", "before": "boot-1"}


def test_the_preview_says_when_a_reboot_would_be_refused():
    store = Store()
    for node_id, state in (("a", "healthy"), ("b", "healthy"), ("c", "down")):
        store.put(
            "node",
            node_id,
            {"id": node_id, "host_id": f"linux:{node_id}", "state": state, "voter": True},
        )
    assert "Not possible now" in hostpower.describe(store, "linux:a", "a")
    assert "Not possible now" not in hostpower.describe(store, "linux:c", "c")


async def test_who_holds_up_a_restart_is_read_from_the_table_of_systemd():
    table = (
        "WHO            UID USER PID  COMM            WHAT     WHY                 MODE \n"
        "Backup tool    0   root 77   backup          shutdown a backup is running block\n"
        "ModemManager   0   root 80   ModemManager    sleep    modems need it      delay\n"
    )

    class Machine:
        async def run(self, argv, **kwargs):
            return SimpleNamespace(code=0, stdout=table)

    assert await hostpower.holders(Machine()) == "Backup tool: a backup is running"
    said = packages.busy_note({"holder": "Backup tool: a backup is running"})
    assert "holding up restarts" in said and "Backup tool" in said
    assert "holding up restarts" in packages.busy_note({"holder": ""})
