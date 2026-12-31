"""Installing again under the name of an installation that failed: only where the runtime
does so is the machine it left unfinished replaced, and stopped ones are named."""

from __future__ import annotations

from typing import Any

import pytest

from opstend.api import containers_api
from opstend.workloads.models import Workload
from test_kept_data import ask, demo  # noqa: F401  (`demo` is a fixture)

UNFINISHED, STOPPED = 105, 106


class Api:
    """The Proxmox VE API of a server with machines of the name `vm-safe`."""

    def __init__(self, *numbers: int) -> None:
        self.numbers, self.asked = numbers, []  # type: ignore[var-annotated]

    async def get(self, path: str, **_: Any) -> Any:
        self.asked.append(path)
        if path.startswith("/cluster/resources"):
            row = {"name": "vm-safe", "node": None, "status": "stopped", "tags": "opstend-vm"}
            return [{**row, "vmid": n} for n in self.numbers]
        return {"cicustom": "user=x"} if f"/{UNFINISHED}/" in path else {}


@pytest.fixture
def install(demo, monkeypatch):  # noqa: F811
    async def nothing_lost(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr("opstend.workloads.lost.find", nothing_lost)

    def run(before: str | None, now: str, *numbers: int) -> tuple[Any, Api]:
        """The application whose installation into `before` failed is installed into `now`."""
        host = demo.rt.store.list("host")[0]["id"]
        api = Api(*numbers)
        monkeypatch.setattr(demo.rt, "proxmox_adapter_for", lambda _host: api)
        monkeypatch.setattr(containers_api, "chosen_runtime", lambda *_: now)
        if before is not None:
            w = Workload(id="safe", name="Safe", runtime=before, host_id=host, state="failed")
            doc = {**w.model_dump(mode="json"), "never_held_data": True}
            demo.rt.store.put("workload", "safe", doc)
        return ask(demo), api

    return run


def replaced(answer: Any) -> int | None:
    assert answer.status_code == 200, answer.text
    return answer.json()["steps"][0]["params"].get("replaces_vm")


def test_on_proxmox_the_unfinished_one_is_replaced_and_a_stopped_one_named(install):
    answer, _ = install("proxmox-vm", "proxmox-vm", UNFINISHED, STOPPED)
    assert replaced(answer) == UNFINISHED
    assert f"number {STOPPED}" in answer.json()["reason"]
    assert f"number {UNFINISHED}" not in answer.json()["reason"]


def test_a_finished_one_is_never_replaced(install):
    answer, _ = install("proxmox-vm", "proxmox-vm", STOPPED)
    assert answer.status_code == 409 and "Remove that machine there" in answer.text


@pytest.mark.parametrize("now", ["", "proxmox-lxc", "libvirt-vm"])
def test_an_installation_that_goes_elsewhere_replaces_nothing(install, now):
    answer, _ = install("proxmox-vm", now, UNFINISHED)
    assert answer.status_code == 409 and "Remove that machine there" in answer.text
    answer, _ = install("proxmox-vm", now)
    assert replaced(answer) is None


@pytest.mark.parametrize("before", ["", "proxmox-lxc", "libvirt-vm", "later"])
def test_elsewhere_a_failed_installation_is_discarded_first(install, before):
    answer, _ = install(before, "proxmox-vm", UNFINISHED)
    assert answer.status_code == 409 and "already used" in answer.text


@pytest.mark.parametrize("now", ["", "proxmox-lxc", "libvirt-vm", "proxmox-vm"])
def test_only_on_proxmox_the_server_is_asked_for_stopped_ones(install, now):
    answer, api = install(None, now, STOPPED)
    assert replaced(answer) is None
    asked = any(path.startswith("/cluster/resources") for path in api.asked)
    named = f"number {STOPPED}" in answer.json()["reason"]
    assert asked is named is (now == "proxmox-vm")
