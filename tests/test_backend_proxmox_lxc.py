"""The Proxmox container backend: what it offers, what it asks of the host agent."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi import HTTPException

from opstend import secrets
from opstend.adapters.runner import Result, Runner
from opstend.api import containers_api
from opstend.core.store import Store
from opstend.workloads import backends
from opstend.workloads.backends import Unsupported, proxmox_lxc
from opstend.workloads.catalog import load_builtin

BACKEND = proxmox_lxc.PROXMOX_LXC
GOOD = {
    "settings": {"storage": "local-lvm"},
    "skopeo": True,
    "starter": True,
    "firewall": {"datacenter": True},
}


def workload() -> Any:
    w = load_builtin()["advisories"].instantiate(
        "adv",
        "Advisories",
        {"names": "10.0.0.3", "ecosystems": "Alpine", "refresh_interval": "0"},
        {"api_key": "stored-key"},
    )
    w.runtime = "proxmox-lxc"
    return w


def store_with(probe: dict[str, Any] | None) -> Store:
    store = Store()
    if probe is not None:
        store.put("lxc_host", "h", {"probe": probe})
    return store


HOST = {"id": "h", "facts": {"proxmox": {"version": "9"}}}


def test_a_host_that_is_not_proxmox_is_refused() -> None:
    reasons = proxmox_lxc.unavailable_reasons(
        workload(), {"id": "h", "facts": {}}, store_with(GOOD)
    )
    assert reasons and "Proxmox" in reasons[0]


def test_a_host_not_looked_at_yet_is_refused() -> None:
    assert proxmox_lxc.unavailable_reasons(workload(), HOST, store_with(None))


def test_every_missing_piece_is_named() -> None:
    probe = {"settings": None, "skopeo": False, "firewall": {"datacenter": False}, "starter": False}
    reasons = proxmox_lxc.unavailable_reasons(workload(), HOST, store_with(probe))
    text = " ".join(reasons)
    assert "skopeo" in text and "firewall" in text and "starter" in text
    assert len(reasons) == 4


def test_a_ready_host_offers_it() -> None:
    assert BACKEND.unavailable(workload(), HOST, store_with(GOOD)) == ""
    assert backends.offered(workload(), HOST, store_with(GOOD))["proxmox-lxc"] == ""


def test_what_containers_cannot_do_yet_is_refused() -> None:
    w = workload()
    w.address = "10.0.0.9"
    assert "fixed address" in BACKEND.unavailable(w, HOST, store_with(GOOD))
    w = workload()
    w.services[0].nested_containers = True
    assert "containers of its own" in BACKEND.unavailable(w, HOST, store_with(GOOD))
    w = workload()
    w.services[0].image_id = "sha256:abc"
    assert "built on a host" in BACKEND.unavailable(w, HOST, store_with(GOOD))


def test_the_plan_holds_no_secret_value() -> None:
    plan = BACKEND.create_plan(workload(), "", [], None)
    assert len(plan) == 1 and plan[0].argv[-1] == "lxc-guest"
    request = json.loads(plan[0].stdin_text or "{}")
    assert request["action"] == "deploy" and request["units"]
    assert "stored-key" in plan[0].stdin_text  # only as the id of a stored secret
    assert all(
        str(v).startswith(proxmox_lxc.STORED_PREFIX)
        for u in request["units"]
        for v in u.get("secret_env", {}).values()
    )


class Recorder(Runner):
    def __init__(self) -> None:
        self.sent: list[tuple[list[str], dict[str, Any]]] = []

    async def run(
        self,
        argv: list[str],
        *,
        check: bool = True,
        input_data: bytes | None = None,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
    ) -> Result:
        self.sent.append((argv, json.loads(input_data or b"{}")))
        return Result(argv, 0, "{}", "")


class Vault(secrets.Vault):
    def __init__(self) -> None:
        pass

    def reveal(self, secret_id: str) -> str:
        return f"value-of-{secret_id}"


def test_secrets_reach_the_agent_only_on_standard_input() -> None:
    plan = BACKEND.create_plan(workload(), "", [], None)
    runner = Recorder()
    asyncio.run(BACKEND.execute(plan, runner, Vault()))
    argv, sent = runner.sent[0]
    assert "value-of-stored-key" not in " ".join(argv)
    values = [v for u in sent["units"] for v in u.get("secret_env", {}).values()]
    assert values == ["value-of-stored-key"]
    assert "value-of" not in plan[0].stdin_text  # the plan itself stays clean


def test_commands_of_other_backends_are_not_possible() -> None:
    w = workload()
    with pytest.raises(Unsupported):
        BACKEND.one_off_args(w, w.services[0], ["x"], "n")
    with pytest.raises(Unsupported):
        BACKEND.console_argv("n", None)


def test_removal_asks_for_the_purge_only_when_wanted() -> None:
    keep = json.loads(BACKEND.removal_plan(workload(), False)[0].stdin_text or "{}")
    gone = json.loads(BACKEND.removal_plan(workload(), True)[0].stdin_text or "{}")
    assert keep["purge"] is False and gone["purge"] is True


def test_the_container_runtime_is_chosen_for_new_installs_where_offered() -> None:
    assert containers_api.chosen_runtime(None, {"podman": "", "proxmox-lxc": ""}) == "proxmox-lxc"
    assert containers_api.chosen_runtime(None, {"podman": "", "proxmox-lxc": "no"}) == ""
    assert containers_api.chosen_runtime("podman", {"podman": "", "proxmox-lxc": ""}) == ""


def test_a_runtime_that_is_not_offered_is_refused_with_its_reason() -> None:
    with pytest.raises(HTTPException) as err:
        containers_api.chosen_runtime("proxmox-lxc", {"podman": "", "proxmox-lxc": "firewall off"})
    assert err.value.status_code == 409 and err.value.detail == "firewall off"
    with pytest.raises(HTTPException) as err:
        containers_api.chosen_runtime("nope", {})
    assert err.value.status_code == 422
