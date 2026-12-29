"""A plain KVM host has no Podman, but it passes its machine's cluster port on with a
container: it gets Podman before anything of a machine is made."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from opstend.core.jobs import JobError
from opstend.workloads import guests, hostprep
from opstend.workloads.backends import libvirt_vm
from opstend.workloads.models import Workload


class Stop(Exception):
    pass


async def made(monkeypatch: pytest.MonkeyPatch, code: int) -> tuple[list[Any], BaseException]:
    done: list[Any] = []

    async def run(argv: list[str], **_kw: Any) -> Any:
        done.append(argv[1:])
        return SimpleNamespace(code=code, stdout="", stderr="")

    async def provision(*_a: Any, **_kw: Any) -> Any:
        done.append("make the machine")
        raise Stop

    nodes = {"n1": {"id": "n1", "name": "box1", "host_id": "h"}}
    rt = SimpleNamespace(
        store=SimpleNamespace(
            get=lambda _kind, key: nodes.get(key), list=lambda _k: nodes.values()
        ),
        runner_for=lambda _node: SimpleNamespace(run=run),
        identity=None,
    )
    monkeypatch.setattr(libvirt_vm.LibvirtVmBackend, "provision", provision)
    monkeypatch.setattr(guests.lost, "mark_for", lambda *_a: {})
    w = Workload(id="adminer", name="Adminer", runtime="libvirt-vm", host_id="h")
    with pytest.raises((Stop, JobError)) as ended:
        await guests.make(rt, w, "h")  # type: ignore[arg-type]
    return done, ended.value


async def test_the_server_gets_podman_before_the_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    done, ended = await made(monkeypatch, 0)
    assert done == [["prepare-containers"], "make the machine"]
    assert isinstance(ended, Stop)


async def test_where_podman_cannot_be_installed_no_machine_is_begun(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done, ended = await made(monkeypatch, int(next(iter(hostprep.PackageFailure))))
    assert done == [["prepare-containers"]]
    assert isinstance(ended, JobError) and "box1" in str(ended)
