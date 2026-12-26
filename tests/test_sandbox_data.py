"""A sandbox copy of an application with data gets volumes of its own (#801): the check
that data must still be there is for the application itself, which stays as strict."""

import pytest

from opstend.adapters.runner import Result
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import sandbox_from
from opstend.workloads.plan import OPSTEND
from test_ports import Machine, backend_with


class Fresh(Machine):
    """A host that has none of the volumes asked about."""

    async def run(self, argv, **kw):
        if argv[:3] == ["podman", "volume", "exists"]:
            return Result(argv, 1, "", "")
        return await super().run(argv, **kw)


def deployed():
    w = load_builtin()["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})
    w.host_id = "linux:solo"
    w.has_data = True
    return w


async def test_a_sandbox_of_an_application_with_data_starts_with_its_own_volumes():
    machine = Fresh(stop_at_start=True)
    sbx = sandbox_from(deployed())
    sbx.host_id = "linux:solo"
    backend, _ = backend_with(machine, sbx, others=(deployed(),))
    with pytest.raises(Exception) as failed:  # stops at the first container's start
        await backend.call("workload.deploy", {"workload": sbx.id, "host": "linux:solo"})
    assert "not on its host" not in str(failed.value)
    assert any(c[:2] in (["podman", "run"], ["podman", "start"]) for c in machine.calls)


async def test_the_application_itself_is_never_started_with_empty_data():
    machine = Fresh()
    w = deployed()
    backend, _ = backend_with(machine, w)
    with pytest.raises(RuntimeError, match="not on its host any more"):
        await backend.call("workload.deploy", {"workload": w.id, "host": "linux:solo"})
    assert not any(c[:2] in (["podman", "run"], ["podman", "start"]) for c in machine.calls)


async def test_removing_a_sandbox_with_its_data_names_nothing_of_the_application():
    """Containers, volumes, networks and secrets of the sandbox only, and no folder of
    the host; its machine is its own (test_sandbox_machine)."""
    app = deployed()
    sbx = sandbox_from(app)
    sbx.host_id = "linux:solo"
    machine = Machine()
    backend, store = backend_with(machine, sbx, others=(app,))

    class Purged:
        async def purge(self, w):
            assert w.id == sbx.id
            return {}

    backend.backup_ops = lambda: Purged()
    await backend.call("workload.remove", {"workload": sbx.id, "purge": True})
    words = [word for call in machine.calls for word in call]
    assert any(word.startswith(f"opstend-{sbx.id}-") for word in words)
    for word in words:
        assert "kuma" not in word or "kuma-sbx" in word, word
        assert not word.startswith("/") or word == OPSTEND, word  # no folder of the host
    assert store.get("workload", app.id) == app.model_dump(mode="json")
