"""A Proxmox server that is not ready for containers: what is suggested, and the job that sets
it (#1006)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from opstend import actions
from opstend.api import containers_api
from opstend.core.store import Store
from opstend.proxmox import lxc_guest as g
from opstend.workloads.backends import proxmox_lxc
from settings_jobs import client  # noqa: F401  (a fixture)

HOST = {"id": "h", "name": "pve1", "address": "10.0.0.5", "facts": {"proxmox": {"version": "9"}}}
SETTINGS = {
    "net": {
        "bridge": "vmbr0",
        "prefix": 24,
        "gateway": "192.0.2.1",
        "first": "192.0.2.235",
        "last": "192.0.2.254",
        "nameservers": ["192.0.2.1"],
    },
    "storage": "local-lvm",
}


class Server:
    """A Proxmox VE server as far as the suggestion sees it."""

    def __init__(self, tmp: Path, *, taken: tuple[str, ...] = (), free_gb: int = 50) -> None:
        self.taken, self.free_gb, self.calls = taken, free_gb, []  # type: ignore[var-annotated]
        (tmp / "etc").mkdir()
        (tmp / "etc" / "resolv.conf").write_text("nameserver 127.0.0.1\nnameserver 192.0.2.53\n")
        self.ctx = g.Ctx(
            run=self.run, pve=tmp / "pve", state=tmp, settings_file=tmp / "none.json",
            audit=tmp / "audit.log", now=lambda: 0.0, sleep=lambda _s: None,
            connect=lambda *_: True, http=lambda *_: (200, "ok"), node="pve1", arch="amd64",
            etc=tmp / "etc",
            resolved=tmp / "resolved",
        )  # fmt: skip

    def run(
        self, argv: list[str], *, stdin: bytes | None = None, check: bool = True, timeout: float = 0
    ) -> g.Out:
        self.calls.append(argv)
        line = " ".join(argv)
        if argv[0] == "pvesh":
            return g.Out(0, json.dumps([
                {"storage": "local", "content": "vztmpl,iso", "active": 1,
                 "avail": self.free_gb << 30},
                {"storage": "big", "content": "rootdir", "active": 1, "avail": 900 << 30},
                {"storage": "local-lvm", "content": "rootdir", "active": 1,
                 "avail": self.free_gb << 30},
            ]))  # fmt: skip
        if "route show default" in line:
            return g.Out(0, '[{"gateway": "192.0.2.1", "dev": "vmbr0"}]')
        if "addr show" in line:
            return g.Out(0, json.dumps([{"addr_info": [
                {"family": "inet", "scope": "global", "local": "192.0.2.2", "prefixlen": 24}
            ]}]))  # fmt: skip
        if "link show" in line:
            return g.Out(0, '[{"linkinfo": {"info_kind": "bridge"}}]')
        if argv[0] == "ping":
            return g.Out(0, "1 received") if argv[-1] in self.taken else g.Out(1)
        if "neigh" in argv:
            return g.Out(0, "[]")
        return g.Out(1, "", f"unexpected {argv}")


def test_the_suggestion_is_the_upper_end_of_the_network_and_nothing_is_changed(
    tmp_path: Path,
) -> None:
    server = Server(tmp_path)
    found = g.handle(g.Request(action="suggest"), server.ctx)
    net = found["settings"]["net"]
    assert (net["bridge"], net["gateway"], net["prefix"]) == ("vmbr0", "192.0.2.1", 24)
    assert (net["first"], net["last"]) == ("192.0.2.235", "192.0.2.254")
    assert net["nameservers"] == ["192.0.2.53"], "the server's own stub is no use to a container"
    assert found["settings"]["storage"] == "local-lvm"
    assert found["settings"]["template_storage"] == "local"
    assert found["settings"]["host_address"] == "192.0.2.2" and found["missing"] == []
    assert not server.ctx.settings_file.exists()


def test_behind_the_stub_of_systemd_resolved_containers_get_its_servers(tmp_path: Path) -> None:
    server = Server(tmp_path)
    (tmp_path / "etc" / "resolv.conf").write_text("nameserver 127.0.0.53\n")
    (tmp_path / "resolved").write_text("nameserver 192.0.2.54\n")
    found = g.handle(g.Request(action="suggest"), server.ctx)
    assert found["settings"]["net"]["nameservers"] == ["192.0.2.54"]


def test_an_address_somebody_has_is_not_suggested(tmp_path: Path) -> None:
    found = g.handle(g.Request(action="suggest"), Server(tmp_path, taken=("192.0.2.250",)).ctx)
    net = found["settings"]["net"]
    assert (net["first"], net["last"]) == ("192.0.2.230", "192.0.2.249")


def test_what_keeps_a_suggestion_from_being_made_is_named(tmp_path: Path) -> None:
    full = tuple(f"192.0.2.{n}" for n in range(1, 255, 4))
    server = Server(tmp_path, taken=full, free_gb=1)
    found = g.handle(g.Request(action="suggest"), server.ctx)
    # "big" has room for disks; nothing has room for images
    assert found == {"settings": None, "missing": ["image_storage", "addresses"]}


def rt_with(probe: dict[str, Any] | None) -> Any:
    store = Store()
    store.put("integration", "pve1", {"type": "proxmox", "urls": ["https://10.0.0.5:8006"]})
    store.put("host", "h", HOST)
    if probe is not None:
        store.put(proxmox_lxc.HOST_KIND, "h", {"probe": probe})
    return SimpleNamespace(store=store)


@pytest.mark.parametrize(
    ("probe", "lacks"),
    [
        (None, None),
        ({"settings": {}, "firewall": {"datacenter": True}}, None),
        ({"settings": None, "firewall": {"datacenter": True}},
         {"settings": True, "firewall": False}),
        ({"settings": {}, "firewall": {"datacenter": False}},
         {"settings": False, "firewall": True}),
    ],
)  # fmt: skip
def test_the_installation_is_told_what_can_be_set_up(
    probe: dict[str, Any] | None, lacks: dict[str, bool] | None
) -> None:
    found = containers_api.setup_of(rt_with(probe), "h")
    assert found == (lacks and {"runtime": "proxmox-lxc", **lacks})


def test_the_settings_are_set_by_a_job_a_person_approves(client: TestClient) -> None:  # noqa: F811
    client.rt.store.put("host", "h", HOST)  # type: ignore[attr-defined]
    r = client.post("/api/hosts/h/containers/jobs", json=SETTINGS)
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["state"] == "awaiting_approval"
    assert [s["action"] for s in job["steps"]] == ["containers.configure"]
    for part in ("vmbr0", "192.0.2.235", "192.0.2.254", "192.0.2.1", "local-lvm", "pve1"):
        assert part in job["title"]
    wrong = {**SETTINGS, "net": {**SETTINGS["net"], "first": "10.9.9.9"}}
    assert client.post("/api/hosts/h/containers/jobs", json=wrong).status_code == 422
    assert client.post("/api/hosts/nothere/containers/jobs", json=SETTINGS).status_code == 409
    client.rt.store.put("lxc_host", "h", {"probe": {"settings": {}}})  # type: ignore[attr-defined]
    own = client.post("/api/hosts/h/containers/jobs", json=SETTINGS)
    assert own.status_code == 409 and "left as they are" in own.json()["detail"]


@pytest.mark.parametrize("there", [None, {"storage": "mine"}])
async def test_settings_made_in_the_meantime_are_not_overwritten(
    monkeypatch: pytest.MonkeyPatch, there: dict[str, str] | None
) -> None:
    written: list[Any] = []

    class Backend:
        async def probe(self, _runner: Any) -> dict[str, Any]:
            return {"settings": there}

        async def configure(self, _runner: Any, settings: dict[str, Any]) -> None:
            written.append(settings)

    monkeypatch.setattr(proxmox_lxc, "backend", lambda _cfg: Backend())
    stored: list[dict[str, Any]] = []

    async def write(op: dict[str, Any]) -> None:
        stored.append(op)

    live: Any = SimpleNamespace(linux={"h": SimpleNamespace(runner=None)}, write=write)
    job = actions.LiveBackend._containers_configure(live, {"host": "h", "settings": SETTINGS})
    if there is None:
        await job
    else:
        with pytest.raises(RuntimeError, match="left as they are"):
            await job
    assert written == ([SETTINGS] if there is None else [])
    # what the server says afterwards is kept at once, not after the next look
    assert [op["kind"] for op in stored] == ([proxmox_lxc.HOST_KIND] if there is None else [])


def test_an_address_that_is_on_no_bridge_is_said_to_be_no_network(tmp_path: Path) -> None:
    server = Server(tmp_path)
    run = server.ctx.run

    def plain_nic(argv: list[str], **kwargs: Any) -> g.Out:
        if "link" in argv and "show" in argv:
            return g.Out(0, "[{}]")
        return run(argv, **kwargs)

    server.ctx.run = plain_nic
    assert g.handle(g.Request(action="suggest"), server.ctx) == {
        "settings": None,
        "missing": ["network"],
    }
