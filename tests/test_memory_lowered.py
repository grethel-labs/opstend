"""A lowered memory limit is never applied to the running application without proof (#1225).

Seen in the lab: a Proxmox container given 32 MB did not pass on its sealed copy, was
changed all the same because it uses the internet, and was down while OpsTend waited.
"""

from types import SimpleNamespace

import pytest

from opstend.builder import trial
from opstend.workloads import backups, sizing
from opstend.workloads.update_ops import Untouched
from test_app_updates import setup

OFFLINE = trial.Outcome(ok=False, error="1 check failed", impossible="offline", offline="x")
EMPTIED = trial.Outcome(ok=False, error="1 check failed", impossible="empty volumes")
DEAD = trial.Outcome(ok=False, error="the copy did not start")
UNMADE = trial.Outcome(ok=False, impossible="No sealed copy could be made: full", unmade=True)


def tried(monkeypatch, outcome):
    log, store, ops = setup(monkeypatch)
    monkeypatch.setattr(backups, "sealed_copy", lambda _w: True)

    async def rehearse(*_a, **_k):
        return outcome

    monkeypatch.setattr(ops, "rehearse", rehearse)
    monkeypatch.setattr(ops, "_try_without_data", rehearse)
    current = ops.running("notes")
    target = current.model_copy(deep=True)
    target.settings = {**target.settings, "note": "changed"}
    return log, store, ops, current, target


def switched(log):
    return any("rm -f" in x and "notes-web" in x for x in log)


@pytest.mark.parametrize("outcome", [OFFLINE, EMPTIED, DEAD])
async def test_a_lowered_limit_that_does_not_pass_on_the_copy_changes_nothing(monkeypatch, outcome):
    log, _store, ops, current, target = tried(monkeypatch, outcome)
    with pytest.raises(Untouched, match="on a copy"):
        await ops.configure(current, target, untried=True, lowers=True)
    assert not switched(log)


@pytest.mark.parametrize("outcome", [OFFLINE, EMPTIED, DEAD])
async def test_other_changes_go_on_as_before(monkeypatch, outcome):
    log, _store, ops, current, target = tried(monkeypatch, outcome)
    await ops.configure(current, target, untried=True)
    assert switched(log)


@pytest.mark.parametrize("why", ["", "web uses 300 MB now."])
async def test_without_a_copy_a_lowered_limit_needs_the_memory_to_be_safe(monkeypatch, why):
    log, _store, ops, current, target = tried(monkeypatch, UNMADE)
    change = ops.configure(current, target, untried=True, lowers=True, unshown=why)
    if not why:
        await change
        assert switched(log)
        return
    with pytest.raises(Untouched, match="300 MB"):
        await change
    assert not switched(log)


def services(**mb):
    return SimpleNamespace(services=[SimpleNamespace(name=n, memory_mb=v) for n, v in mb.items()])


@pytest.mark.parametrize(
    ("after", "used", "heard"),
    [
        ({"web": 512}, {"web": 300}, ""),
        ({"web": 200}, {"web": 300}, "uses 300 MB now"),
        ({"web": 200}, {"web": 100}, ""),
        ({"web": 200}, {}, "cannot be read"),
        ({"web": 400}, {}, ""),  # not below the suggested
        ({"web": 2048}, {"web": 1500}, ""),  # raised
    ],
)
def test_when_less_memory_may_go_ahead_without_a_trial(after, used, heard):
    before = services(web=1024)
    said = sizing.unshown(before, services(**after), {"web": 384}, used)
    assert (heard in said) if heard else said == ""


@pytest.mark.parametrize("outcome", [OFFLINE, DEAD])
async def test_a_copy_without_the_internet_says_so_and_names_a_way(monkeypatch, outcome):
    _log, _store, ops, current, target = tried(monkeypatch, outcome)
    with pytest.raises(Untouched) as refused:
        await ops.configure(current, target, untried=True, lowers=True)
    assert ("move the application to Podman" in str(refused.value)) is bool(outcome.offline)
