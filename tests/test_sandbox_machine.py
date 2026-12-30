"""A sandbox never gets, stops or deletes the virtual machine of its application (#900)."""

from types import SimpleNamespace

import pytest

from opstend.core.jobs import JobError, Untouched
from opstend.core.store import Store
from opstend.workloads import guests
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import Workload, promote, sandbox_from
from test_ports import Machine, backend_with

MACHINE = {"kind": "libvirt-vm", "server": "node-a", "host": "linux:vm1", "name": "vm1"}


def application(**changes):
    w = load_builtin()["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})
    data = {**w.model_dump(), "runtime": "libvirt-vm", "guest": MACHINE, "has_data": True,
            "host_id": "linux:vm1", "keep_stopped": True, **changes}  # fmt: skip
    return Workload.model_validate(data)


class Fleet:
    def __init__(self, *workloads):
        self.store = Store(":memory:")
        for w in workloads:
            self.store.put("workload", w.id, w.model_dump(mode="json"))


def test_a_sandbox_takes_over_no_machine_and_nothing_of_the_running_application():
    sbx = sandbox_from(application())
    assert sbx.guest is None and sbx.runtime == "libvirt-vm"
    assert not sbx.has_data and not sbx.keep_stopped
    assert promote(sbx).guest is None


@pytest.mark.parametrize("purge", [True, False])
async def test_a_sandbox_saved_with_the_applications_machine_never_touches_it(purge, monkeypatch):
    app = application()
    sbx = sandbox_from(app).model_copy(update={"guest": MACHINE})  # as an earlier version saved it
    touched = []
    # Only what `guests` works on the machine with; what a runtime is like may be asked.
    hands = SimpleNamespace(LibvirtVmBackend=lambda *a, **k: touched.append(a), ServerFleet=str)
    monkeypatch.setattr(guests, "libvirt_vm", hands)
    rt = Fleet(app, sbx)
    done = await guests.action(rt, "unmake", {"workload": sbx.id, "purge": purge})
    assert done == {"shared": ["Kuma"]} and not touched
    with pytest.raises(JobError, match="Kuma"):
        await guests.action(rt, "boot", {"workload": sbx.id})
    assert not touched


DECIDED = {
    "host_ports": {"80/tcp": 20000},
    "listen_all": True,
    "emergency": [{"alias": "a", "chain": ["m"], "gateway": "gw"}],
    "closed_off": {"server": {"80/tcp": {"exposure": "public"}}},
    "network": {"egress": "allowlist", "egress_hosts": ["example.org"]},
    "connections": [
        {"from_service": "server", "to_workload": "other", "to_service": "server", "port": 80}
    ],
}


@pytest.mark.parametrize("field", sorted(DECIDED))
def test_what_was_decided_for_the_application_comes_back_with_the_promotion(field):
    app = application(**{field: DECIDED[field]})
    sbx = sandbox_from(app)
    assert getattr(promote(sbx), field) == getattr(app, field)
    stored = Workload.model_validate(sbx.model_dump(mode="json"))  # as the store has it
    assert getattr(promote(stored), field) == getattr(app, field)


def test_a_sandbox_saved_by_an_earlier_version_promotes_with_the_safe_values():
    doc = sandbox_from(application()).model_dump(mode="json")
    doc["production_network"] = {
        k: doc["production_network"][k] for k in ("network", "connections")
    }
    prod = promote(Workload.model_validate(doc))
    assert not prod.listen_all and not prod.emergency and not prod.host_ports


@pytest.mark.parametrize(("state", "named"), [("testing", ["Kuma (Sandbox)"]), ("removed", [])])
async def test_an_application_names_the_sandbox_entries_on_its_machine(state, named):
    app = application()
    sbx = sandbox_from(app).model_copy(update={"guest": MACHINE, "state": state})
    rt = Fleet(app, sbx)
    assert await guests.action(rt, "shared", {"workload": app.id}) == {"shared": named}
    # A removed sandbox of its own does not keep the machine.
    assert guests.also_on(rt, app, MACHINE) == named


@pytest.mark.parametrize("purge", [True, False])
async def test_an_application_is_not_half_removed_while_a_sandbox_names_its_machine(purge):
    app = application(host_id="linux:solo")
    sbx = sandbox_from(app).model_copy(update={"guest": MACHINE})
    host = Machine()
    backend, store = backend_with(host, app, others=(sbx,))

    async def guest_action(op, params):
        assert op == "shared", "nothing else may be asked of the machine"
        return {"shared": [sbx.name]}

    backend.guests = guest_action
    with pytest.raises(Untouched, match="first"):
        await backend.call("workload.remove", {"workload": app.id, "purge": purge})
    assert not host.calls
    kept = store.get("workload", app.id)
    assert kept["has_data"] and kept["state"] != "removed"


async def test_a_sandbox_whose_machine_is_away_is_said_before_anything_changes():
    app = application(host_id="linux:solo", guest=None)
    sbx = sandbox_from(app).model_copy(update={"host_id": "linux:gone", "state": "testing"})
    host = Machine()
    backend, _ = backend_with(host, sbx, others=(app,))
    with pytest.raises(Untouched, match="not connected"):
        await backend.call(
            "workload.deploy",
            {"workload": app.id, "host": "linux:solo", "from_sandbox": sbx.id},
        )
    assert not host.calls
