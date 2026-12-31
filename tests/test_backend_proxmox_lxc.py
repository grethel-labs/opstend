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

BACKEND = proxmox_lxc.backend({})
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
    store.put("integration", "pve1", {"type": "proxmox", "urls": ["https://10.0.0.5:8006"]})
    if probe is not None:
        store.put("lxc_host", "h", {"probe": probe})
    return store


HOST = {"id": "h", "address": "10.0.0.5", "facts": {"proxmox": {"version": "9"}}}


def test_a_host_that_is_not_proxmox_is_refused() -> None:
    reasons = proxmox_lxc.unavailable_reasons(
        workload(), {"id": "h", "facts": {}}, store_with(GOOD)
    )
    assert reasons and "Proxmox" in reasons[0]


def test_a_host_not_looked_at_yet_is_refused() -> None:
    assert proxmox_lxc.unavailable_reasons(workload(), HOST, store_with(None))


def test_every_missing_piece_is_named() -> None:
    probe = {"settings": None, "skopeo": False, "firewall": {"datacenter": False}, "starter": False}
    store = store_with(probe)
    store.delete("integration", "pve1")
    reasons = proxmox_lxc.unavailable_reasons(workload(), HOST, store)
    text = " ".join(reasons)
    assert "skopeo" in text and "firewall" in text and "starter" in text and "API" in text
    assert len(reasons) == 5


def test_a_ready_host_offers_it() -> None:
    assert BACKEND.unavailable(workload(), HOST, store_with(GOOD)) == ""
    assert backends.offered(workload(), HOST, store_with(GOOD))["proxmox-lxc"] == ""


def test_what_containers_cannot_do_yet_is_refused() -> None:
    w = workload()
    w.address = "10.0.0.9"
    assert "fixed address" in BACKEND.unavailable(w, HOST, store_with(GOOD))
    assert BACKEND.why_not(backends.Can.FIXED_ADDRESS, w.name), "and it says so when asked"
    w = workload()
    w.services[0].nested_containers = True
    assert "containers of its own" in BACKEND.unavailable(w, HOST, store_with(GOOD))
    w = workload()
    w.services[0].image_id = "sha256:abc"
    assert "built on a host" in BACKEND.unavailable(w, HOST, store_with(GOOD))


def test_the_plan_holds_no_secret_value() -> None:
    plan = BACKEND.create_plan(workload(), "", [], None)
    assert [c.argv[-1] for c in plan] == ["lxc-guest", "lxc-guest"]
    requests = [json.loads(c.stdin_text or "{}") for c in plan]
    assert [r["action"] for r in requests] == ["fetch", "deploy"] and requests[1]["units"]
    assert plan[0].fetches and not plan[1].fetches
    for command, request in zip(plan, requests, strict=True):
        assert "stored-key" in (command.stdin_text or "")  # only as the id of a stored secret
        assert all(
            str(v).startswith(proxmox_lxc.STORED_PREFIX)
            for u in request["units"]
            for v in u.get("secret_env", {}).values()
        )


class Recorder(Runner):
    def __init__(self, answer: str = "{}") -> None:
        self.sent: list[tuple[list[str], dict[str, Any]]] = []
        self.answer = answer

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
        return Result(argv, 0, self.answer, "")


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


def test_no_command_runs_beside_a_container() -> None:
    w = workload()
    with pytest.raises(Unsupported):
        BACKEND.one_off_args(w, w.services[0], ["x"], "n")


def test_removal_asks_for_the_purge_only_when_wanted() -> None:
    kept = [json.loads(c.stdin_text or "{}") for c in BACKEND.removal_plan(workload(), False)]
    gone = [json.loads(c.stdin_text or "{}") for c in BACKEND.removal_plan(workload(), True)]
    assert [r["action"] for r in kept] == ["remember", "destroy"] and kept[1]["purge"] is False
    assert [r["action"] for r in gone] == ["destroy"] and gone[0]["purge"] is True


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


FACTS = {
    "address": "192.0.2.30",
    "peers": ["192.0.2.31"],
    "host_addresses": ["192.0.2.2"],
    "proxy": "192.0.2.32",
    "proxy_port": 3128,
    "internet": False,
    "ports": [{"port": 80, "protocol": "tcp"}],
    "direct": [["192.0.2.9", 636]],
}


def test_the_rules_of_a_guest_let_the_application_talk_only_to_itself() -> None:
    change = proxmox_lxc.guest_change("lab", 9700, FACTS)
    assert change.name == "pve:lab:9700" and change.scope == "guest"
    assert change.options["policy_out"] == "DROP" and change.options["policy_in"] == "DROP"
    assert change.options["macfilter"] == 1 and change.options["ipfilter"] == 1
    rules = change.rules or []

    def has(**want: str) -> bool:
        return any(all(r.get(k) == v for k, v in want.items()) for r in rules)

    assert has(type="out", dest="192.0.2.32", proto="tcp", dport="3128")  # the proxy
    assert has(type="out", dest="192.0.2.31")  # its application
    assert has(type="out", dest="192.0.2.9", dport="636")  # a way it was given
    assert has(type="in", source="192.0.2.2")  # the server's checks
    assert has(type="in", proto="tcp", dport="80")  # a published port
    assert change.ipsets == {"ipfilter-net0": ["192.0.2.30"]}
    assert not has(type="out", dest="0.0.0.0/32")


def test_the_guest_with_the_way_out_may_send_anywhere() -> None:
    change = proxmox_lxc.guest_change(
        "lab", 9701, {**FACTS, "proxy": None, "internet": True, "peers": [], "direct": []}
    )
    assert change.options["policy_out"] == "ACCEPT"
    assert not any(r["type"] == "out" for r in change.rules or [])


class Pve:
    """Enough of the Proxmox API for the firewall write layer."""

    cluster = "lab"

    def __init__(self) -> None:
        self.levels: dict[str, Any] = {}
        self.written: list[tuple[str, str, dict[str, Any]]] = []

    async def get(self, path: str, **_: Any) -> Any:
        if path == "/cluster/resources":
            return [{"type": "lxc", "vmid": 9700, "node": "pve1"}]
        if path.endswith("/rules") or path.endswith("/ipset") or path.endswith("/aliases"):
            return []
        if path.endswith("/options"):
            return {}
        raise AssertionError(path)

    async def post(self, path: str, **data: Any) -> Any:
        self.written.append(("post", path, data))

    async def put(self, path: str, **data: Any) -> Any:
        self.written.append(("put", path, data))

    async def delete(self, path: str, **data: Any) -> Any:
        self.written.append(("delete", path, data))


def test_the_rules_are_made_through_the_proxmox_api_after_a_deploy() -> None:
    pve = Pve()
    backend = proxmox_lxc.backend({"proxmox": lambda: [pve]})
    answer = json.dumps(
        {"node": "pve1", "units": {"adv-server": {"vmid": 9700, "firewall": FACTS}}}
    )
    asyncio.run(backend.make_firewalls(answer))
    paths = [p for _, p, _ in pve.written]
    assert any(p.endswith("/lxc/9700/firewall/rules") for p in paths)
    assert any(p.endswith("/lxc/9700/firewall/options") for p in paths)


def test_without_the_proxmox_api_the_rules_cannot_be_made() -> None:
    answer = json.dumps({"node": "pve1", "units": {"a": {"vmid": 9700, "firewall": FACTS}}})
    with pytest.raises(proxmox_lxc.LxcError, match="Proxmox API"):
        asyncio.run(proxmox_lxc.backend({}).make_firewalls(answer))


def test_a_deploy_ends_with_the_rules_of_its_containers() -> None:
    pve = Pve()
    backend = proxmox_lxc.backend({"proxmox": lambda: [pve]})
    answer = json.dumps(
        {"node": "pve1", "units": {"adv-server": {"vmid": 9700, "firewall": FACTS}}}
    )
    plan = backend.create_plan(workload(), "", [], None)
    asyncio.run(backend.execute(plan, Recorder(answer), Vault()))
    assert pve.written


class Slow:
    """A container whose service answers only on the third try."""

    publishes_on_host = False

    def __init__(self) -> None:
        self.tries = 0

    async def probe_tcp(
        self, runner: Any, network: str, service: str, port: int, **kw: Any
    ) -> Result:
        self.tries += 1
        return Result(["x"], 0 if self.tries >= 3 else 7, "", "refused")


def test_the_checks_after_a_start_wait_for_a_container_that_is_still_starting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from opstend.workloads import manager

    slow = Slow()
    monkeypatch.setattr(manager, "backend_for", lambda *_a, **_k: slow)
    monkeypatch.setattr(manager, "PAUSE", 0)
    w = workload()
    w.tests = [{"service": "server", "port": 8444, "path": "tcp", "name": "up"}]
    w.runtime = "proxmox-lxc"
    found = asyncio.run(manager.smoke_tests(w, Recorder()))
    assert found[0]["ok"] is True and slow.tries >= 3  # the proxy check asks too


class Earlier(Runner):
    """A node whose agent does not know the question about kept guests."""

    def __init__(self, said: str) -> None:
        self.said = said
        self.asked: list[dict[str, Any]] = []

    async def run(self, argv, **kw):
        self.asked.append(json.loads(kw["input_data"]))
        return Result(argv, 2, "", self.said)


@pytest.mark.parametrize(
    "said, raised",
    [("invalid request: kept\n", "Update OpsTend on this node first"), ("pct: boom", "boom")],
)
async def test_a_node_of_an_earlier_version_is_told_to_update(said: str, raised: str) -> None:
    runner = Earlier(said)
    with pytest.raises(proxmox_lxc.LxcError, match=raised):
        await proxmox_lxc.ProxmoxLxcBackend().volume_exists(runner, "opstend-app-data")
    assert [q["action"] for q in runner.asked] == ["state"]  # nothing is changed


class DoesNotStart(Runner):
    """A server on which a container does not start; `gone`: it is not there at all."""

    def __init__(self, gone: bool = False) -> None:
        self.gone = gone

    async def run(self, argv: list[str], **kwargs: Any) -> Result:
        asked = json.loads(kwargs["input_data"])
        if asked["action"] == "power":
            return Result(argv, 1, "", "unable to get PID for CT 9000")
        units = [] if self.gone else [{"unit": n, "status": "stopped", "address": ""}
                                      for n in asked["names"]]  # fmt: skip
        return Result(argv, 0, json.dumps({"units": units}), "")


def test_a_restart_that_fails_is_not_reported_as_done() -> None:
    backend = BACKEND
    with pytest.raises(proxmox_lxc.LxcError, match=r"notes-db.*unable to get PID"):
        asyncio.run(backend.restart(DoesNotStart(), ["notes-db"], check=False))
    found = asyncio.run(backend.restart(DoesNotStart(gone=True), ["notes-db"], check=False))
    assert found.code != 0, "a container that is gone is made again, as with Podman"


class Missing(Recorder):
    """A server that says the secret files of these containers are gone."""

    def __init__(self, gone: list[str]) -> None:
        super().__init__()
        self.gone = gone

    async def run(
        self,
        argv: list[str],
        *,
        check: bool = True,
        input_data: bytes | None = None,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
    ) -> Result:
        request = json.loads(input_data or b"{}")
        self.sent.append((argv, request))
        said = {"units": [{"unit": n, "secrets_missing": True} for n in self.gone]}
        return Result(argv, 0, json.dumps(said if request["action"] == "state" else {}), "")


def test_secret_files_the_server_misses_are_sent_again() -> None:
    runner = Missing(["adv-server"])
    w = workload()
    assert asyncio.run(BACKEND.mend_secrets(w, runner, Vault())) == ["adv-server"]
    _, sent = runner.sent[-1]
    assert sent["action"] == "secrets" and [u["name"] for u in sent["units"]] == ["adv-server"]
    assert "value-of-stored-key" in sent["units"][0]["secret_env"].values()


def test_nothing_is_sent_where_no_file_is_missing() -> None:
    runner = Missing([])
    assert asyncio.run(BACKEND.mend_secrets(workload(), runner, Vault())) == []
    assert [request["action"] for _, request in runner.sent] == ["state"]


def test_a_panel_command_that_ran_out_of_time_is_a_time_out() -> None:
    runner = Recorder('{"code": -9, "stdout": "", "stderr": "", "timed_out": true}')
    with pytest.raises(TimeoutError):
        asyncio.run(BACKEND.run_one_off(runner, "notes-web", ["tool"], mode="panel", timeout=5))


def test_a_panel_command_sends_its_variables() -> None:
    runner = Recorder('{"code": 0, "stdout": "{}", "stderr": ""}')
    env = {"OPSTEND_PREVIEW": "1"}
    asyncio.run(BACKEND.run_one_off(runner, "notes-web", ["tool"], mode="panel", env=env))
    assert runner.sent[0][1]["env"] == env
    asyncio.run(BACKEND.run_one_off(runner, "notes-web", ["tool"]))
    assert "env" not in runner.sent[1][1]  # an older host reads no unknown field


async def test_why_a_container_has_no_proxmox_api_is_told_apart():
    class Api:
        def __init__(self, listed=None):
            self.listed = listed

        async def get(self, _path):
            if self.listed is None:
                raise OSError("connection refused")
            return self.listed

    async def why(*clients):
        backend = proxmox_lxc.ProxmoxLxcBackend(lambda: list(clients))
        with pytest.raises(proxmox_lxc.LxcError) as failed:
            await backend.pve_of("pve1", 104)
        return str(failed.value)

    other = [{"type": "lxc", "vmid": 100, "node": "pve1"}]
    assert "no access" in await why()
    assert "did not answer (connection refused)" in await why(Api(), Api(other))
    assert "does not list container 104 on pve1" in await why(Api(other))
    mine = Api([{"type": "lxc", "vmid": 104, "node": "pve1"}])
    found = await proxmox_lxc.ProxmoxLxcBackend(lambda: [Api(), mine]).pve_of("pve1", 104)
    assert found is mine
