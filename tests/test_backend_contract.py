"""The contract between the runtime backends: names, lazy loading, what is offered."""

from __future__ import annotations

import pytest

from opstend.core.store import Store
from opstend.workloads import backends
from opstend.workloads.models import Workload


def workload(runtime: str = "") -> Workload:
    return Workload.model_validate({"id": "demo", "name": "Demo", "runtime": runtime})


def test_empty_runtime_is_podman() -> None:
    assert backends.backend_for(workload()).name == "podman"
    assert backends.backend_for().name == "podman"
    assert backends.backend_for(workload("podman")).name == "podman"


def test_runtime_names_load_their_backend() -> None:
    assert backends.backend_for(workload("proxmox-lxc")).name == "proxmox-lxc"


def test_unknown_runtime_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown runtime"):
        backends.backend_for(workload("nope"))


def test_every_runtime_is_a_module_and_a_factory() -> None:
    for name, target in backends.RUNTIMES.items():
        module, _, attr = target.partition(":")
        assert module.startswith("opstend.workloads.backends.") and attr
        assert backends.load(name, {"anything": 1}).name == name


def test_offered_names_every_runtime() -> None:
    found = backends.offered(workload(), {"id": "h"}, Store())
    assert set(found) == set(backends.RUNTIMES)
    assert found["podman"] == ""


def test_runtime_is_left_out_while_empty() -> None:
    assert "runtime" not in workload().model_dump(mode="json")
    assert workload("proxmox-lxc").model_dump(mode="json")["runtime"] == "proxmox-lxc"
