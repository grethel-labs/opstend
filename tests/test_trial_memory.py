"""A trial copy is not started where the server has no memory for it just now (#1282)."""

import pytest

from opstend.adapters.runner import Result
from opstend.core.jobs import Untouched
from opstend.workloads.update_ops import NotTried, NoVerdict
from test_app_updates import NEW, Updating, setup


class Tight(Updating):
    """A host that says what is free and what each container holds, in MB."""

    free, held = 8000, 400
    meminfo = True

    async def run(self, argv, **kw):
        if argv[:2] == ["podman", "stats"]:
            names = [a for a in argv if a.startswith("notes-")]
            return Result(argv, 0, "".join(f"{n}\t{self.held}MiB / 4GiB\n" for n in names), "")
        if argv == ["cat", "/proc/meminfo"]:
            said = f"MemTotal: 16000000 kB\nMemAvailable: {self.free * 1024} kB\n"
            return Result(argv, 0 if self.meminfo else 1, said if self.meminfo else "", "")
        return await super().run(argv, **kw)


def tight(monkeypatch, free, **more):
    log, store, ops = setup(monkeypatch)
    host = Tight(log, "a")
    host.free = free
    for name, value in more.items():
        setattr(host, name, value)
    ops.side("linux:a")[0].runner = host
    return log, store, ops


def untouched(log):
    return not any(x.startswith("copy ") or "rm -f" in x for x in log)


async def test_without_room_nothing_is_copied_or_counted_against_the_version(monkeypatch):
    log, store, ops = tight(monkeypatch, free=500)
    before = store.get("app_update", "notes")
    with pytest.raises(NoVerdict) as told:
        await ops.update("notes", {"web": NEW})
    said = str(told.value)
    assert "500 MB" in said and "stop" in said and "nothing was changed" in said
    assert "by itself" not in said, "a job started by hand is not tried again"
    assert untouched(log) and not store.list("backup")
    assert store.get("app_update", "notes") == before, "tried again as if never asked"
    assert store.get("workload", "notes")["state"] == "running"


async def test_a_settings_change_without_room_does_not_say_to_stop_it(monkeypatch):
    log, _store, ops = tight(monkeypatch, free=500)
    current = ops.running("notes")
    with pytest.raises(NotTried) as told:
        await ops.configure(current, current.model_copy(deep=True))
    assert "500 MB" in str(told.value) and "stop " not in str(told.value)
    assert untouched(log) and not ops.store.list("backup")


@pytest.mark.parametrize(
    "more",
    [{}, {"meminfo": False}, {"held": 0}],
    ids=["enough", "free-unknown", "use-unknown"],
)
async def test_room_or_no_reading_goes_on_as_today(monkeypatch, more):
    log, store, ops = tight(monkeypatch, free=1200 if not more else 100, **more)
    assert (await ops.update("notes", {"web": NEW}))["tried"]
    assert any(x.startswith("copy ") for x in log) or store.list("backup")


async def test_limits_beyond_what_is_free_are_only_said(monkeypatch):
    _log, _store, ops = tight(monkeypatch, free=1200)
    said = []

    async def say(text, share):
        said.append(str(text))

    ops.say = say
    current = ops.running("notes")
    current.resources.memory_mb = 4000
    await ops.configure(current, current.model_copy(deep=True))
    assert any("tried all the same" in x for x in said)


async def test_a_yes_to_no_trial_goes_on_with_a_backup(monkeypatch):
    log, store, ops = tight(monkeypatch, free=500)
    done = await ops.update("notes", {"web": NEW}, untried=True)
    assert not done["tried"] and store.list("backup")
    assert not any("vfy-" in x or "upd-" in x for x in log), "no copy ran"


async def test_less_memory_without_proof_still_stops(monkeypatch):
    _log, _store, ops = tight(monkeypatch, free=500)
    current = ops.running("notes")
    with pytest.raises(Untouched, match="not proven"):
        await ops.configure(
            current, current.model_copy(deep=True), untried=True, lowers=True, unshown="not proven"
        )


async def test_with_a_machine_of_its_own_the_copy_takes_nothing_from_it(monkeypatch):
    _log, _store, ops = tight(monkeypatch, free=500)
    current = ops.running("notes")
    current.runtime = "libvirt-vm"
    assert await ops._memory_short(current, stoppable=True) == ""
