"""A check that gets no answer yet waits for a service that is still starting: running,
never restarted. Software that prepares its database on the first start (authentik
takes minutes) passes; a service that crashes or answers wrongly fails as before."""

import pytest

from opstend.adapters.runner import Result, Runner
from opstend.workloads import manager
from opstend.workloads.catalog import load_builtin


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    async def now(*_a):
        return None

    monkeypatch.setattr(manager.asyncio, "sleep", now)


def whoami():
    w = load_builtin()["whoami"].instantiate("who", "Who", {}, {})
    assert w.tests and not w.through_proxy()
    return w


class Starting(Runner):
    """`waiting` (no answer: 000) for `silent` probes, then `status`; the container is
    `states[i]`."""

    def __init__(
        self, silent: int, status: str = "200", states=("running|0",), waiting: str = "000"
    ):
        self.silent, self.status, self.states, self.waiting = silent, status, list(states), waiting
        self.probes = 0
        self.inspected = 0

    async def run(self, argv, **kw):
        if argv[:2] == ["podman", "inspect"]:
            state = self.states[min(self.inspected, len(self.states) - 1)]
            self.inspected += 1
            status, _, restarts = state.partition("|")
            running = "true" if status == "running" else "false"
            # The backend's one inspect format (backends.podman.STATES), for each name.
            lines = "".join(f"{n}\t{running}\t{status}\t{restarts}\t{{}}\t\n" for n in argv[4:])
            return Result(argv, 0, lines, "")
        self.probes += 1
        if self.probes <= self.silent:
            if self.waiting == "000":
                return Result(argv, 7, "\n000", "curl: (7) Failed to connect")
            return Result(argv, 0, f"Service Unavailable\n{self.waiting}", "")
        return Result(argv, 0, f"Hostname: who\n{self.status}", "")


async def test_a_service_that_is_still_starting_is_waited_for():
    runner = Starting(silent=manager.ATTEMPTS * 3)
    [result] = await manager.smoke_tests(whoami(), runner)
    assert result["ok"], result
    assert runner.probes == manager.ATTEMPTS * 3 + 1


async def test_the_wait_has_a_limit():
    runner = Starting(silent=10_000)
    [result] = await manager.smoke_tests(whoami(), runner)
    assert not result["ok"]
    assert runner.probes == manager.ATTEMPTS + manager.STARTING_ATTEMPTS


async def test_a_service_that_restarted_is_not_waited_for():
    runner = Starting(silent=10_000, states=("running|0", "running|1"))
    [result] = await manager.smoke_tests(whoami(), runner)
    assert not result["ok"]
    assert runner.probes <= manager.ATTEMPTS + 2


async def test_a_stopped_service_is_not_waited_for():
    runner = Starting(silent=10_000, states=("exited|0",))
    [result] = await manager.smoke_tests(whoami(), runner)
    assert not result["ok"] and runner.probes == manager.ATTEMPTS


async def test_a_wrong_answer_is_not_waited_for():
    runner = Starting(silent=0, status="500")
    [result] = await manager.smoke_tests(whoami(), runner)
    assert not result["ok"] and runner.probes == manager.ATTEMPTS and runner.inspected == 0


@pytest.mark.parametrize("code", ["502", "503", "504"])
async def test_not_ready_yet_answers_are_waited_for_like_silence(code):
    # authentik's server answers 503 until its first start (database, blueprints) is done.
    runner = Starting(silent=manager.ATTEMPTS * 3, waiting=code)
    [result] = await manager.smoke_tests(whoami(), runner)
    assert result["ok"], result
    assert runner.probes == manager.ATTEMPTS * 3 + 1


async def test_not_ready_yet_waits_have_the_same_limit():
    runner = Starting(silent=10_000, waiting="503")
    [result] = await manager.smoke_tests(whoami(), runner)
    assert not result["ok"] and result["detail"] == "503"
    assert runner.probes == manager.ATTEMPTS + manager.STARTING_ATTEMPTS
