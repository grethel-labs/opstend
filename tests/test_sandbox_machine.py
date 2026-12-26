"""A sandbox never gets, stops or deletes the virtual machine of its application (#900)."""

import pytest

from opstend.core.jobs import JobError
from opstend.core.store import Store
from opstend.workloads import guests
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import Workload, promote, sandbox_from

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
    monkeypatch.setattr(guests.libvirt_vm, "LibvirtVmBackend", lambda *a, **k: touched.append(a))
    rt = Fleet(app, sbx)
    done = await guests.action(rt, "unmake", {"workload": sbx.id, "purge": purge})
    assert done == {"shared": ["Kuma"]} and not touched
    with pytest.raises(JobError, match="Kuma"):
        await guests.action(rt, "boot", {"workload": sbx.id})
    assert not touched
