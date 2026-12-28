"""The sealed sandbox for trial containers on Proxmox VE: no network card, a namespace of its
own, a proof before and after each start, and nothing left behind (#997)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from opstend.proxmox import lxc_guest as g
from opstend.proxmox import lxc_seal
from test_lxc_guest import Host, unit

TRIAL = "vfy-abc"
NS = lxc_seal.netns(TRIAL)


class Sealed(Host):
    """A server with the commands the seal uses. What they answer can be spoilt."""

    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        self.netns: set[str] = set()
        self.seal_links = "1: lo: <UP>\n2: br0: <UP>\n"
        self.routes = "10.255.77.0/24 dev br0 proto kernel scope link src 10.255.77.1\n"
        self.forward = "0\n"
        self.inside = "1: lo: <UP>\n2: eth0@if7: <UP>\n"
        self.available_kb = 8 * 1024 * 1024
        self.storage_free_kb = 50 * 1024 * 1024
        self.probed: list[list[str]] = []
        self.ctx.meminfo = tmp / "meminfo"
        self.say_memory()

    def say_memory(self) -> None:
        self.ctx.meminfo.write_text(
            f"MemTotal: 16000000 kB\nMemAvailable: {self.available_kb} kB\n"
        )

    def run(
        self, argv: list[str], *, stdin: bytes | None = None, check: bool = True, timeout: float = 0
    ) -> g.Out:
        text = " ".join(argv)
        if argv[:3] == ["ip", "netns", "add"]:
            self.netns.add(argv[3])
        elif argv[:3] == ["ip", "netns", "del"]:
            self.netns.discard(argv[3])
        elif argv[0] == "nsenter":
            self.calls.append(argv)
            if "-c" in argv:
                self.probed.append(argv)
                return g.Out(0, json.dumps({"open": True, "status": 200, "body": "ok"}))
            if argv[1] == "-t":
                return g.Out(0, self.inside)
            if "link show" in text:
                running = "".join(f"9: ots{v}@if2: <UP>\n" for v in sorted(self.running))
                return g.Out(0, self.seal_links + running)
            if "route show" in text:
                return g.Out(0, self.routes)
            if "sysctl -n" in text:
                return g.Out(0, self.forward)
            return g.Out(0)
        elif argv[0] == "lxc-info":
            return g.Out(0, "4711\n")
        elif argv[0] == "pvesm":
            free = self.storage_free_kb
            return g.Out(0, f"Name Type Status Total Used Available %\nlocal-lvm lvmthin active "
                            f"{100 * 1024 * 1024} 1 {free} 1%\n")  # fmt: skip
        else:
            return super().run(argv, stdin=stdin, check=check, timeout=timeout)
        self.calls.append(argv)
        return g.Out(0)


@pytest.fixture
def host(tmp_path: Path) -> Sealed:
    return Sealed(tmp_path)


def copy_unit(**kw: Any) -> g.Unit:
    return unit(name=f"{TRIAL}-server", **kw)


def try_deploy(host: Sealed, *units: g.Unit, **kw: Any) -> dict[str, Any]:
    req = g.Request(
        action="deploy", workload=TRIAL, units=list(units) or [copy_unit()], start=False,
        sealed=True, **kw,
    )  # fmt: skip
    return g.handle(req, host.ctx)


def start(host: Sealed) -> None:
    g.handle(g.Request(action="power", verb="start", names=[f"{TRIAL}-server"]), host.ctx)


def test_a_trial_container_has_no_network_card_and_no_firewall(host: Sealed):
    found = try_deploy(host)["units"][f"{TRIAL}-server"]
    vmid = found["vmid"]
    conf = host.conf(vmid)
    assert "net0" not in conf and "lxc.include: " in conf and "onboot: 0" in conf
    assert found["firewall"] is None and not host.ctx.fw(vmid).exists()
    assert found["address"].startswith("10.255.77.")
    assert NS in host.netns
    folder = g.seal_folder(host.ctx)
    include = (folder / f"{vmid}.conf").read_text()
    assert include.startswith("lxc.net.0.type = empty\n") and str(folder / f"{vmid}.sh") in include
    hook = (folder / f"{vmid}.sh").read_text()
    assert f"netns {NS}" in hook and found["address"] in hook
    assert (folder / f"{vmid}.sh").stat().st_mode & 0o777 == 0o700


def test_nothing_of_an_adapter_reaches_the_hook(host: Sealed):
    spiteful = copy_unit(env={"A": "$(reboot)"}, command=["serve", "; reboot"])
    vmid = try_deploy(host, spiteful)["units"][f"{TRIAL}-server"]["vmid"]
    assert "reboot" not in (g.seal_folder(host.ctx) / f"{vmid}.sh").read_text()


def test_a_trial_has_numbers_and_an_id_range_of_its_own(host: Sealed):
    req = g.Request(action="deploy", workload="app", units=[unit()], start=False)
    real = g.handle(req, host.ctx)["units"]["app-server"]
    found = try_deploy(host, of="app")["units"][f"{TRIAL}-server"]
    assert found["vmid"] != real["vmid"] and found["address"] != real["address"]
    bases = {m["vmid"]: m["base"] for m in g.all_meta(host.ctx)}
    assert abs(bases[found["vmid"]] - bases[real["vmid"]]) >= g.ID_RANGE


def test_only_who_asks_for_a_trial_sees_it(host: Sealed):
    try_deploy(host)

    def listed(**kw: Any) -> list[str]:
        return [u["unit"] for u in g.handle(g.Request(action="state", **kw), host.ctx)["units"]]

    assert listed() == [] and listed(kept=True) == []
    assert listed(names=[f"{TRIAL}-server"]) == [f"{TRIAL}-server"]
    assert listed(workload=TRIAL) == [f"{TRIAL}-server"]


def test_one_trial_at_a_time_on_a_server(host: Sealed):
    try_deploy(host)
    req = g.Request(
        action="deploy", workload="vfy-second", sealed=True, start=False,
        units=[unit(name="vfy-second-server")],
    )  # fmt: skip
    with pytest.raises(g.Refused, match="another trial"):
        g.handle(req, host.ctx)


@pytest.mark.parametrize("short", ["memory", "storage"])
def test_a_trial_that_would_leave_the_server_short_is_not_made(host: Sealed, short: str):
    if short == "memory":
        host.available_kb = 1024 * 1024
        host.say_memory()
    else:
        host.storage_free_kb = 5 * 1024 * 1024
    with pytest.raises(g.Refused, match="not enough"):
        try_deploy(host)
    assert not host.netns and not g.all_meta(host.ctx)


def test_the_start_is_proven_and_probed_from_inside(host: Sealed):
    try_deploy(host)
    start(host)
    assert host.running
    name = f"{TRIAL}-server"
    ask = g.Request(action="probe_http", names=[name], port=8444, path="/")
    assert g.handle(ask, host.ctx)["status"] == 200
    assert host.probed and host.probed[0][1] == f"--net=/run/netns/{NS}"


@pytest.mark.parametrize(
    "spoil",
    [
        "a card",
        "another interface",
        "a way out",
        "forwarding",
        "a changed setting",
    ],
)
def test_nothing_starts_where_the_seal_cannot_be_shown(host: Sealed, spoil: str):
    vmid = try_deploy(host)["units"][f"{TRIAL}-server"]["vmid"]
    if spoil == "a card":
        conf = host.tmp / "pve" / "lxc" / f"{vmid}.conf"
        conf.write_text(conf.read_text() + "net0: name=eth0,bridge=vmbr0\n")
    elif spoil == "another interface":
        host.seal_links += "3: eno1: <UP>\n"
    elif spoil == "a way out":
        host.routes += "default via 10.255.77.254 dev br0\n"
    elif spoil == "forwarding":
        host.forward = "1\n"
    else:
        (g.seal_folder(host.ctx) / f"{vmid}.conf").write_text("lxc.net.0.type = veth\n")
    with pytest.raises(g.Refused, match=lxc_seal.NOT_SHOWN):
        start(host)
    assert not host.running


def test_a_running_trial_container_with_more_than_its_cable_is_stopped(host: Sealed):
    try_deploy(host)
    host.inside += "3: eth1: <UP>\n"
    with pytest.raises(g.Refused, match=lxc_seal.NOT_SHOWN):
        start(host)
    assert not host.running


def test_removing_a_trial_leaves_nothing(host: Sealed):
    try_deploy(host)
    done = g.handle(g.Request(action="destroy", workload=TRIAL, purge=False), host.ctx)
    assert done == {"removed": [f"{TRIAL}-server"]}
    assert not host.netns and not g.all_meta(host.ctx)
    assert not list(g.seal_folder(host.ctx).iterdir())
    assert not list(g.trial_records(host.ctx).iterdir())


def test_volumes_of_the_application_that_changed_meanwhile_are_named(host: Sealed):
    req = g.Request(action="deploy", workload="app", units=[unit()], start=False)
    real = g.handle(req, host.ctx)["units"]["app-server"]["vmid"]
    try_deploy(host, of="app")
    conf = host.tmp / "pve" / "lxc" / f"{real}.conf"
    conf.write_text("".join(x for x in conf.read_text().splitlines(True) if not x.startswith("mp")))
    done = g.handle(g.Request(action="destroy", workload=TRIAL, purge=True), host.ctx)
    assert done["changed"] == [str(real)]


def test_a_trial_that_was_left_behind_is_removed_when_the_agent_starts(host: Sealed):
    req = g.Request(action="deploy", workload="app", units=[unit()], start=False)
    real = g.handle(req, host.ctx)["units"]["app-server"]["vmid"]
    left = try_deploy(host, of="app")["units"][f"{TRIAL}-server"]["vmid"]
    assert g.clear_trials(host.ctx) == [left]
    assert [m["vmid"] for m in g.all_meta(host.ctx)] == [real] and not host.netns


def test_a_trial_that_is_still_young_is_not_taken_for_a_leftover(host: Sealed):
    try_deploy(host)
    assert g.clear_trials(host.ctx, older_than=g.TRIAL_MAX_AGE) == []
    assert g.all_meta(host.ctx)


def test_the_server_says_that_it_can_seal(host: Sealed):
    assert "lxc-seal" in g.handle(g.Request(action="probe"), host.ctx)["features"]
