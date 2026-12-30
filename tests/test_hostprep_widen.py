"""A too small range of user ids for application containers is widened (opstend#1015):
its start stays, and no range of another user is reached into."""

from __future__ import annotations

import pytest

from opstend.workloads import hostprep
from opstend.workloads.hostprep import widen, widenings

WHOLE = "         0          0 4294967295\n"
SMALL = "containers:100000:2000\n"


def test_a_small_range_keeps_its_start_and_gets_room():
    found = widenings(SMALL, SMALL, WHOLE, WHOLE)
    assert found == {"subuid": [100000, 2000, 1048576], "subgid": [100000, 2000, 1048576]}


def test_the_range_opstend_writes_itself_is_completed_to_its_full_size():
    short = "containers:2147483647:100\n"
    assert widenings(short, short, WHOLE, WHOLE)["subuid"] == [2147483647, 100, 2147483648]


def test_a_range_of_65536_or_more_stays():
    enough = "containers:100000:65536\n"
    assert widenings(enough, enough, WHOLE, WHOLE) == {}


def test_only_the_file_that_is_too_small_is_widened():
    assert list(widenings(SMALL, "containers:100000:65536\n", WHOLE, WHOLE)) == ["subuid"]


@pytest.mark.parametrize("where", ["subuid", "subgid"])
def test_it_stops_before_the_range_of_another_user_in_either_file(where):
    files = {"subuid": SMALL, "subgid": SMALL}
    files[where] += "alice:200000:65536\n"
    found = widenings(files["subuid"], files["subgid"], WHOLE, WHOLE)
    assert found == {"subuid": [100000, 2000, 100000], "subgid": [100000, 2000, 100000]}


def test_without_room_for_65536_nothing_is_offered():
    crowded = SMALL + "alice:165535:65536\n"
    assert widenings(crowded, SMALL, WHOLE, WHOLE) == {}


@pytest.mark.parametrize(
    "extra",
    [
        "alice:50000:65536\n",  # already reaches into the range
        "alice:something\n",  # cannot be read: its ids are unknown
        "containers:500000:10\n",  # several lines: the order says which id is which
    ],
)
def test_nothing_is_offered_where_the_ids_are_not_clear(extra):
    assert widenings(SMALL + extra, SMALL, WHOLE, WHOLE) == {}


@pytest.mark.parametrize("text", ["", "containers:abc:10\n", "root:100000:65536\n"])
def test_nothing_is_offered_without_a_start_to_keep(text):
    assert widenings(text, text, WHOLE, WHOLE) == {}


def test_a_machine_with_only_some_ids_stays_inside_them():
    lxc = "0 100000 200000\n"
    assert widenings(SMALL, SMALL, lxc, lxc)["subuid"] == [100000, 2000, 100000]
    assert widenings(SMALL, SMALL, "0 100000 65536\n", lxc) == {}


def _etc(tmp_path, subuid=SMALL, subgid=SMALL):
    (tmp_path / "subuid").write_text("# comment\n" + subuid + "bob:2000000:65536\n")
    (tmp_path / "subgid").write_text(subgid)
    for name in ("uid_map", "gid_map"):
        (tmp_path / name).write_text(WHOLE)
    return tmp_path


def _widen(etc, expected, accounts=()):
    return widen(expected, etc=etc, proc=etc, accounts=lambda: list(accounts))


def test_the_approved_change_is_written_and_nothing_else(tmp_path):
    etc = _etc(tmp_path)
    expected = {"subuid": [100000, 2000, 1048576]}
    _widen(etc, expected)
    assert (etc / "subuid").read_text() == (
        "# comment\ncontainers:100000:1048576\nbob:2000000:65536\n"
    )
    assert (etc / "subgid").read_text() == SMALL
    assert (etc / "subuid").stat().st_mode & 0o777 == 0o644
    _widen(etc, expected)  # again: already so


def test_a_change_other_than_the_approved_one_is_refused(tmp_path):
    etc = _etc(tmp_path)
    with pytest.raises(hostprep.RangeChanged):
        _widen(etc, {"subuid": [100000, 2000, 2000000]})
    assert "containers:100000:2000\n" in (etc / "subuid").read_text()


def test_the_ids_of_an_account_are_never_given_to_containers(tmp_path):
    etc = _etc(tmp_path)
    with pytest.raises(hostprep.RangeChanged):
        _widen(etc, {"subuid": [100000, 2000, 1048576]}, accounts=[0, 1000, 150000])
    assert "containers:100000:2000\n" in (etc / "subuid").read_text()


def _small_host():
    from opstend.core.models import Facts
    from test_ports import host

    return host(facts=Facts(id_widening={"subuid": [100000, 2000, 1048576]}))


SAID = (
    "Widen the user ids for application containers in /etc/subuid on solo from "
    "100000–101999 to 100000–1148575"
)


def test_the_preview_names_the_old_and_the_new_range():
    from opstend.workloads import manager
    from test_ports import CATALOG, gitea, host

    shown = manager.preview(gitea(), CATALOG["gitea"], [_small_host()], [], {})
    assert shown["steps"][0] == SAID
    plain = manager.preview(gitea(), CATALOG["gitea"], [host()], [], {})
    assert not any("Widen" in step for step in plain["steps"])


async def test_the_installation_widens_before_it_starts_anything():
    import json

    from opstend.adapters.runner import Result
    from opstend.workloads.plan import OPSTEND
    from test_ports import Machine, backend_with, web_app

    class Answers(Machine):
        async def run(self, argv, **kw):
            if argv[1:3] == ["run", "--rm"]:  # its own check, from inside its network
                return Result(argv, 0, "Hostname: media-web\n200", "")
            return await super().run(argv, **kw)

    w = web_app("media", host_id="linux:solo", state="draft")
    machine = Answers(listening="")
    backend, store = backend_with(machine, w)
    doc = store.get("host", "linux:solo")
    doc["facts"] = {"id_widening": {"subuid": [100000, 2000, 70000]}}
    store.put("host", "linux:solo", doc)
    await backend.call(
        "workload.deploy", {"workload": "media", "host": "linux:solo", "fresh": True}
    )
    commands = [c for c in machine.calls if c[0] == OPSTEND]
    assert commands.index([OPSTEND, "id-range-widen"]) < commands.index(
        [OPSTEND, "prepare-containers"]
    )
    [sent] = [kw for c, kw in machine.inputs if c[-1] == "id-range-widen"]
    assert json.loads(sent) == {"subuid": [100000, 2000, 70000]}


async def test_the_machine_facts_say_what_would_be_widened():
    from opstend.adapters.linux import Linux
    from opstend.adapters.runner import Result

    files = {"/etc/subuid": SMALL, "/etc/subgid": "containers:100000:65536\n"}

    class Reads:
        async def run(self, argv, **kw):
            text = files.get(argv[1], WHOLE)
            return Result(argv, 0, text, "")

    ranges = await Linux("linux:solo", "solo", Reads())._id_ranges()
    assert ranges == (True, {"subuid": [100000, 2000, 1048576]})


def test_the_agent_may_run_it():
    from opstend.agent import OPSTEND_COMMANDS

    assert "id-range-widen" in OPSTEND_COMMANDS


def test_the_job_to_approve_names_the_widening():
    from opstend import actions
    from test_ports import Machine, backend_with, fresh_gitea

    _, store = backend_with(Machine(), fresh_gitea())
    params = {"workload": "git", "host": "linux:solo"}
    assert "Widen" not in str(actions._and_passed_on(store, params, "Deploy."))
    doc = store.get("host", "linux:solo")
    doc["facts"] = {"id_widening": {"subuid": [100000, 2000, 1048576]}}
    store.put("host", "linux:solo", doc)
    assert SAID in str(actions._and_passed_on(store, params, "Deploy."))


async def test_an_older_opstend_on_the_host_is_updated_first_not_asked_to_widen():
    from opstend.adapters.linux import Linux
    from opstend.adapters.runner import Result

    class Reads:
        async def run(self, argv, **kw):
            return Result(argv, 0, SMALL if "sub" in argv[1] else WHOLE, "")

    machine = Linux("linux:solo", "solo", Reads())
    machine.can_widen = False
    assert await machine._id_ranges() == (True, None)
    assert machine.id_widening_waits


def test_the_preview_says_to_update_opstend_first():
    from opstend.core.models import Facts
    from opstend.workloads import manager
    from test_ports import CATALOG, gitea, host

    shown = manager.preview(
        gitea(), CATALOG["gitea"], [host(facts=Facts(id_widening_waits=True))], [], {}
    )
    assert not any("Widen" in step for step in shown["steps"])
    assert any("Update OpsTend on solo first" in str(x["text"]) for x in shown["isolation"])


async def test_a_second_job_that_named_the_widening_is_previewed_anew():
    """Two jobs waited, the first one ran: the second still names a change that is made."""
    from opstend import actions
    from opstend.core.jobs import ActionRegistry, Engine, Job, Refused, Step
    from test_ports import Machine, backend_with, fresh_gitea

    _, store = backend_with(Machine(), fresh_gitea())
    registry = ActionRegistry()
    actions.register(registry, store, actions.DemoBackend(store, delay=0))
    from opstend.core.audit import AuditLog

    engine = Engine(store, AuditLog(), registry)
    host = store.get("host", "linux:solo")
    host["facts"] = {"id_widening": {"subuid": [100000, 2000, 1048576]}}
    store.put("host", "linux:solo", host)
    params = {"workload": "git", "host": "linux:solo"}
    second = await engine.preview(
        Job(
            title="t",
            category="deploy",
            target="workload/git",
            steps=[Step(action="workload.deploy", params=params)],
            requested_by="a",
        )
    )
    assert SAID in second.steps[0].effect
    host["facts"] = {}
    store.put("host", "linux:solo", host)
    with pytest.raises(Refused, match="Create a new preview"):
        await engine.approve(second.id, "a", in_person=True)
