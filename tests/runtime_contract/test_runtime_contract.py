"""One series of tests for every runtime: what the contract of the runtime backends
(`workloads.backends.Backend`) promises, tried on a small application.

Each case runs against all four runtimes. Here they are stand-ins (`contract_stands`):
that shows that a backend and its root command do the right thing in the right order, not
that Podman, Proxmox VE or libvirt answer as the stand-in does. The same cases run

- against real Podman in CI, and
- against real Podman, Proxmox VE and libvirt in a lab: `scripts/lab/runtime-contract.sh`.

What a runtime cannot do stands in `GAPS` with the reason, what it does wrong in `WRONG`
with its issue. Either fails here once it is no longer so, until its entry is gone.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import contract_application as app
import contract_real
import contract_stands
import pytest

from opstend.workloads import backends, relocate_job
from opstend.workloads.backends import Kind, UnitState, Unsupported
from opstend.workloads.backends.podman import INTERACTIVE
from opstend.workloads.move import Side

CONTAINERS_ONLY = "OpsTend runs commands inside a Proxmox container, not beside it (run_one_off)"
GAPS: dict[tuple[str, str], str] = {
    ("proxmox-lxc", "test_a_command_beside_the_service_sees_its_data"): CONTAINERS_ONLY,
    ("proxmox-lxc", "test_the_published_ports_can_be_listed"): (
        "not needed: asked only to tell an application's own ports on the server from those "
        "of others, and a Proxmox container opens none there"
    ),
    ("proxmox-lxc", "test_a_volume_says_whose_it_is"): (
        "not needed: volume_exists finds a volume by OpsTend's own record of the container, "
        "which names the application"
    ),
    ("proxmox-lxc", "test_the_exit_code_of_a_stopped_unit_is_known"): "LXC does not keep it",
    # Only the warning before a lower memory limit asks; without it, it names the
    # adapter's suggestion alone. (VMs run Podman inside and can say it.)
    ("proxmox-lxc", "test_what_a_unit_holds_is_said_in_mb"): "memory_used is missing",
}
# What a runtime does wrong today: the case, and where that is written down.
WRONG: dict[tuple[str, str], str] = {}
REAL = os.environ.get("OPSTEND_CONTRACT", "").split(",")


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "stand" not in metafunc.fixturenames:
        return
    case, params = metafunc.function.__name__, []
    for real in (False, True):
        for runtime in backends.RUNTIMES:
            if "machine" in metafunc.fixturenames and runtime not in backends.VM_RUNTIMES:
                continue
            marks = [pytest.mark.entry] if real else []  # works on this very machine
            if reason := GAPS.get((runtime, case)):
                gap = pytest.mark.xfail(
                    reason=reason, raises=(Unsupported, AttributeError), strict=True
                )
                marks.append(gap)
            if reason := WRONG.get((runtime, case)):
                marks.append(pytest.mark.xfail(reason=reason, raises=AssertionError, strict=True))
            name = f"{runtime}-real" if real else runtime
            params.append(pytest.param((runtime, real), marks=marks, id=name))
    metafunc.parametrize("stand", params, indirect=True, scope="module")


@pytest.fixture(scope="module")
def loop() -> Iterator[asyncio.Runner]:
    """One event loop for a stand and all its cases: a connection into a VM lives on it."""
    with asyncio.Runner() as runner:
        yield runner


@pytest.fixture(scope="module")
def stand(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory, loop: Any
) -> Iterator[contract_stands.Stand]:
    runtime, real = request.param
    if real:
        if runtime not in REAL:
            pytest.skip(
                f"changes the machine it runs on; asked for with OPSTEND_CONTRACT={runtime}"
            )
        found = contract_real.STANDS[runtime]()
        try:
            loop.run(found.set_up())
            yield found
        finally:
            loop.run(found.take_down())
        return
    tmp = tmp_path_factory.mktemp(runtime)
    with contract_stands.replaced(tmp):
        found = contract_stands.STANDS[runtime](tmp)
        loop.run(found.set_up())
        yield found
        loop.run(found.take_down())


class Application:
    """The application in one stand, and the calls of the contract on it."""

    def __init__(self, stand: contract_stands.Stand, loop: asyncio.Runner) -> None:
        self.stand, self.do = stand, loop.run
        self.backend, self.runner = stand.backend, stand.runner
        self.w = app.application(stand.runtime)
        self.names = self.backend.units(self.w)

    def deploy(self) -> None:
        plan = self.backend.create_plan(self.w, self.stand.bind, [])
        self.do(self.backend.execute(plan, self.runner, self.stand.vault))
        self.until_it_answers()

    def remove(self, *, data: bool) -> None:
        assert self.do(self.backend.remove(self.w, self.runner, data)) == []
        assert not getattr(self.runner, "old_rules", False), "rules name a network that is gone"

    def running(self) -> dict[str, bool]:
        found = self.do(self.backend.states(self.runner, self.names, strict=True))
        return {name: state.running for name, state in found.items()}

    def page(self, path: str = "/") -> str:
        """What it answers from inside its own network."""
        url = f"http://{app.SERVICE}:{app.PORT}{path}"
        done = self.do(self.backend.probe_http(self.runner, self.w.network_name, url))
        body, _, status = done.stdout.rpartition("\n")
        return body.strip() if status == "200" else f"status {status}"

    def until_it_answers(self) -> None:
        """A machine that is slow today gets two minutes; a stand-in answers at once."""
        real = isinstance(self.stand, contract_real.RealStand)
        for _ in range(240 if real else 3):
            if self.page().startswith("start"):
                return
            self.do(asyncio.sleep(0.5 if real else 0))
        raise AssertionError(f"it does not answer: {self.page()}")


@pytest.fixture
def running(stand: contract_stands.Stand, loop: asyncio.Runner) -> Iterator[Application]:
    a = Application(stand, loop)
    a.deploy()
    try:
        yield a
    finally:
        a.remove(data=True)


@pytest.fixture
def machine(stand: contract_stands.Stand) -> Any:
    return stand.machine


# --- making, starting, stopping ------------------------------------------------------------


def test_every_unit_runs_after_the_plan(running: Application) -> None:
    assert running.running() == dict.fromkeys(running.names, True)
    assert app.UNIT in running.names
    assert set(running.do(running.backend.listed(running.runner, app.ID))) == set(running.names)
    assert running.do(running.backend.exists(running.runner, app.UNIT))


def test_arguments_arrive_as_they_were_written(running: Application) -> None:
    said = running.do(running.backend.log_tail(running.runner, app.UNIT))
    assert f"argument: {app.AWKWARD}" in said


def test_what_is_not_there_is_not_reported(running: Application) -> None:
    assert not running.do(running.backend.exists(running.runner, "contract-other"))
    found = running.do(running.backend.states(running.runner, ["contract-other"]))
    assert found == {}
    assert running.do(running.backend.listed(running.runner, "other")) == []


def test_stopped_units_are_there_and_start_again(running: Application) -> None:
    running.do(running.backend.stop(running.runner, running.names, grace=5))
    assert running.running() == dict.fromkeys(running.names, False)
    network = running.w.network_name
    running.do(running.backend.start_all(running.runner, running.names, network))
    assert running.running() == dict.fromkeys(running.names, True)
    running.until_it_answers()


def ended(running: Application) -> UnitState:
    """The application's own unit after it was stopped."""
    state = running.do(running.backend.states(running.runner, [app.UNIT]))[app.UNIT]
    assert state.exit_code is None and state.out_of_memory is None, "it runs"
    running.do(running.backend.stop(running.runner, running.names, grace=5))
    for _ in range(10):  # a Proxmox container takes a moment until its end is written down
        state = running.do(running.backend.states(running.runner, [app.UNIT]))[app.UNIT]
        if state.out_of_memory is not None:
            break
        running.do(asyncio.sleep(0.5))
    return state


def test_a_stopped_unit_did_not_run_out_of_memory(running: Application) -> None:
    assert ended(running).out_of_memory is False


def test_the_exit_code_of_a_stopped_unit_is_known(running: Application) -> None:
    if ended(running).exit_code is None:
        raise Unsupported("the exit code is not known")


def test_what_a_unit_holds_is_said_in_mb(running: Application) -> None:
    used = running.do(running.backend.memory_used(running.runner, running.w))
    assert set(used) == {s.name for s in running.w.services}
    assert all(0 < mb < 100_000 for mb in used.values()), used


def test_a_restart_starts_the_program_again(running: Application) -> None:
    before = running.page().count("start")
    done = running.do(running.backend.restart(running.runner, running.names))
    assert done.code == 0
    running.until_it_answers()
    assert running.page().count("start") == before + 1


def test_the_same_plan_again_replaces_the_units(running: Application) -> None:
    running.deploy()
    assert running.running() == dict.fromkeys(running.names, True)


def test_images_can_be_fetched_while_it_runs(running: Application) -> None:
    """A backend that does not fetch ahead does nothing; either way it runs on untouched."""
    starts = running.page().count("start")
    running.do(running.backend.fetch_ahead(running.runner, running.w))
    assert running.running() == dict.fromkeys(running.names, True)
    assert running.page().count("start") == starts


def test_what_it_makes_and_what_is_weaker_are_sentences(running: Application) -> None:
    said = running.backend.makes(running.w, "alpha") + running.backend.isolation_notes(running.w)
    assert all(text.rstrip().endswith(".") for text in said)


def test_a_move_can_make_the_units_in_this_runtime(
    stand: contract_stands.Stand, loop: asyncio.Runner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the backend put together as the job of a move does it, not by the stand: it had
    no access to Proxmox there, while every test handed it over by itself."""
    if (access := getattr(stand.backend, "proxmox", None)) is not None:
        monkeypatch.setitem(backends.CONTEXT, "proxmox", access)  # as `Runtime` does
    rt: Any = SimpleNamespace(store=None, runner_for=lambda _node: stand.runner)
    side = Side("linux:a", "node-a", stand.bind, stand.runner)
    moved = Application(stand, loop)
    before = moved.w.model_copy(update={"runtime": "", "host_id": side.host_id})
    target = relocate_job.Relocate(rt)._target(before, stand.runtime, side)
    moved.backend, moved.w = target.backend, target.workload
    try:
        moved.deploy()
        assert moved.running() == dict.fromkeys(moved.names, True)
    finally:
        moved.remove(data=True)


# --- network and ports ---------------------------------------------------------------------


def test_an_open_port_is_told_from_a_closed_one(running: Application) -> None:
    def opens(port: int) -> bool:
        done = running.do(
            running.backend.probe_tcp(running.runner, running.w.network_name, app.SERVICE, port, 2)
        )
        return done.code in (0, 28, 49)  # as `workloads.manager` reads it

    assert opens(app.PORT)
    assert not opens(app.PORT + 1)


def test_the_published_port_answers_from_outside(running: Application) -> None:
    said = running.do(running.stand.outside(running.w))
    assert said is not None and said.startswith("start")
    running.do(running.backend.stop(running.runner, running.names, grace=5))
    assert running.do(running.stand.outside(running.w)) is None


def test_the_published_ports_can_be_listed(running: Application) -> None:
    found = running.do(running.backend.published_ports(running.runner, app.ID))
    assert (app.PORT, "tcp") in {(port, protocol) for _address, port, protocol in found}


# --- data and secrets ----------------------------------------------------------------------


def test_the_data_stays_when_the_units_are_made_again(running: Application) -> None:
    before = running.page().count("start")
    running.remove(data=False)  # nothing was killed: it ends by itself
    assert not running.do(running.backend.exists(running.runner, app.UNIT))
    assert running.do(running.backend.volume_exists(running.runner, app.VOLUME))
    running.deploy()
    assert running.page().count("start") == before + 1


def test_the_data_goes_when_it_is_meant_to(running: Application) -> None:
    running.remove(data=True)
    assert running.do(running.backend.listed(running.runner, app.ID)) == []
    assert not running.do(running.backend.volume_exists(running.runner, app.VOLUME))
    running.deploy()
    assert running.page().count("start") == 1


def test_a_volume_says_whose_it_is(running: Application) -> None:
    found = running.do(running.backend.volume_application(running.runner, app.VOLUME))
    assert found == app.ID


def test_the_secret_reaches_the_program_and_no_plan(running: Application) -> None:
    value = running.stand.vault.value
    assert running.page("/secret") == value
    plan = running.backend.create_plan(running.w, running.stand.bind, [])
    assert value not in str(plan)


# --- looking inside ------------------------------------------------------------------------


def test_the_log_holds_what_the_program_said(running: Application) -> None:
    said = running.do(running.backend.log_tail(running.runner, app.UNIT))
    assert app.STARTED in said


def test_the_check_runs_inside_and_is_remembered(running: Application) -> None:
    done = running.do(running.backend.run_check(running.runner, app.UNIT, timeout=20))
    assert done.code == 0, done.stderr
    code, _output = running.do(running.backend.last_check(running.runner, app.UNIT))
    assert code == 0


def test_a_command_beside_the_service_sees_its_data(running: Application) -> None:
    found = running.w.services[0]
    argv = running.backend.one_off_args(running.w, found, ["cat", "/data/starts"], "contract-once")
    done = running.do(running.runner.run(argv, check=False, timeout=60))
    assert done.code == 0 and done.stdout.strip() == running.page()


def test_a_console_can_be_opened(running: Application) -> None:
    argv = running.do(running.stand.console(app.UNIT))
    assert running.stand.called(app.UNIT) in argv
    assert argv[-2:] == ["-c", INTERACTIVE], "a shell for a person"


def test_the_image_is_known_by_its_digest(running: Application) -> None:
    found = running.do(running.backend.image_digest(running.runner, app.UNIT))
    assert found.startswith("sha256:")


def test_the_user_range_of_a_unit_is_not_the_hosts(running: Application) -> None:
    for entry in running.do(running.backend.id_map(running.runner, app.UNIT)):
        _inside, outside, _size = entry.split(":")
        assert int(outside) > 0


# --- the machine of a VM runtime -----------------------------------------------------------


def test_the_application_comes_back_with_its_machine(running: Application, machine: Any) -> None:
    before = running.page().count("start")
    running.do(running.backend.shutdown(machine))
    assert running.do(running.backend.state(machine)) != "running"
    running.do(running.backend.boot(machine))
    assert running.do(running.backend.state(machine)) == "running"
    running.do(running.stand.back_again())
    running.until_it_answers()
    assert running.page().count("start") == before + 1


def test_a_backup_of_the_machine_has_a_name(running: Application, machine: Any) -> None:
    assert running.do(running.stand.machine_backup())
    running.do(running.stand.back_again())
    running.until_it_answers()


# --- the series itself ---------------------------------------------------------------------


def test_every_runtime_has_its_stands() -> None:
    assert set(contract_stands.STANDS) == set(backends.RUNTIMES)
    assert set(contract_real.STANDS) == set(backends.RUNTIMES)


def test_every_gap_names_a_case_and_a_reason() -> None:
    for (runtime, case), reason in [*GAPS.items(), *WRONG.items()]:
        assert runtime in backends.RUNTIMES and case in globals() and reason


def test_a_vm_runtime_is_the_one_with_a_machine() -> None:
    for name in backends.RUNTIMES:
        is_vm = backends.load(name, {}).kind == Kind.VM
        assert is_vm == (name in backends.VM_RUNTIMES)
