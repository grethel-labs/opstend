"""The way back of the first enabling, on the host: armed with a timer, confirmed, taken
back by the timer or at once, and nothing else it accepts."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from opstend.agent import OPSTEND_COMMANDS, check
from opstend.agent_rules import OWN_COMMAND
from opstend.proxmox import firewall_guard as guard

ID = "0123456789ab"


class Host:
    """systemd-run, systemctl and pvesh of a Proxmox host, recorded."""

    def __init__(self, fail: tuple[str, ...] = ()):
        self.calls: list[list[str]] = []
        self.fail = fail

    def __call__(self, argv: list[str]) -> str:
        self.calls.append(argv)
        if argv[0] in self.fail:
            raise subprocess.CalledProcessError(1, argv, stderr="no")
        return ""


def make(tmp_path: Path, host: Host | None = None) -> tuple[guard.Guard, Host]:
    host = host or Host()
    return guard.Guard(host, tmp_path / "guard", lambda: "/opt/opstend/current/bin/opstend",
                       now=lambda: 1000.0), host  # fmt: skip


def arm(g: guard.Guard, seconds=300, kind="cluster", **where) -> dict:
    return g.handle(
        guard.Request.model_validate(
            {
                "op": "arm",
                "id": ID,
                "seconds": seconds,
                "where": {"kind": kind, **where},
                "restore": {"enable": None, "policy_in": "ACCEPT"},
            }
        )
    )


def test_arming_writes_what_to_restore_and_starts_a_timer_on_the_host(tmp_path):
    g, host = make(tmp_path)
    assert arm(g) == {"state": "armed", "seconds": 300}
    run = host.calls[0]
    assert run[0] == "systemd-run" and f"--unit=opstend-firewall-guard-{ID}" in run
    assert "--on-active=300s" in run
    assert run[-3:] == ["proxmox-firewall", "--rollback", ID]
    saved = json.loads((tmp_path / "guard" / f"{ID}.armed").read_text())
    assert saved["restore"] == {"enable": None, "policy_in": "ACCEPT"} and saved["until"] == 1300
    assert oct((tmp_path / "guard").stat().st_mode & 0o777) == "0o700"
    assert g.status(ID) == "armed"


def test_a_timer_that_cannot_be_started_leaves_nothing_armed(tmp_path):
    g, _ = make(tmp_path, Host(fail=("systemd-run",)))
    with pytest.raises(subprocess.CalledProcessError):
        arm(g)
    assert g.status(ID) == "unknown"


def test_confirming_stops_the_timer_and_a_late_timer_does_nothing(tmp_path):
    g, host = make(tmp_path)
    arm(g)
    assert g.confirm(ID) == "confirmed"
    assert ["systemctl", "stop", f"opstend-firewall-guard-{ID}.timer"] in host.calls
    host.calls.clear()
    # The timer fires anyway (stopped too late): nothing is restored.
    assert g.rollback(ID) == "confirmed"
    assert host.calls == []


def test_without_a_confirmation_the_timer_puts_the_options_back_by_itself(tmp_path):
    g, host = make(tmp_path)
    arm(g, kind="guest", node="pve1", vmid=9740, guest_type="lxc")
    host.calls.clear()
    assert g.rollback(ID) == "rolled_back"
    assert [
        "pvesh", "set", "/nodes/pve1/lxc/9740/firewall/options",
        "--policy_in", "ACCEPT", "--delete", "enable",
    ] in host.calls  # fmt: skip
    # Confirming afterwards says the host was faster; nothing more is run.
    host.calls.clear()
    assert g.confirm(ID) == "rolled_back"
    assert g.rollback(ID) == "rolled_back"
    assert host.calls == []


def test_a_datacenter_that_cannot_be_restored_has_its_firewall_stopped_instead(tmp_path):
    g, host = make(tmp_path, Host(fail=("pvesh",)))
    arm(g)
    assert g.rollback(ID) == "stopped"
    assert ["systemctl", "stop", "pve-firewall"] in host.calls


def test_a_guest_that_cannot_be_restored_is_an_error_not_a_stop_of_the_host_firewall(tmp_path):
    g, host = make(tmp_path, Host(fail=("pvesh",)))
    arm(g, kind="guest", node="pve1", vmid=9740, guest_type="lxc")
    with pytest.raises(subprocess.CalledProcessError):
        g.rollback(ID)
    assert ["systemctl", "stop", "pve-firewall"] not in host.calls


def test_restoring_at_once_is_a_rollback_that_does_not_wait_for_the_timer(tmp_path):
    g, host = make(tmp_path)
    arm(g)
    assert g.handle(guard.Request(op="restore", id=ID)) == {"state": "restored"}
    assert any(c[:2] == ["pvesh", "set"] for c in host.calls)


@pytest.mark.parametrize(
    "body",
    [
        {"op": "arm", "id": "short", "where": {"kind": "cluster"}, "restore": {"enable": "0"}},
        {"op": "arm", "id": ID, "where": {"kind": "cluster"}, "restore": {}},
        {"op": "arm", "id": ID, "restore": {"enable": "0"}},
        {"op": "arm", "id": ID, "where": {"kind": "node"}, "restore": {"enable": "0"}},
        {"op": "arm", "id": ID, "where": {"kind": "cluster"}, "restore": {"nosmurfs": "0"}},
        {"op": "arm", "id": ID, "where": {"kind": "cluster"}, "restore": {"enable": "9"}},
        {"op": "arm", "id": ID, "where": {"kind": "cluster"}, "restore": {"enable": "0"},
         "seconds": 5},
        {"op": "arm", "id": ID, "where": {"kind": "cluster"}, "restore": {"enable": "0"},
         "command": "rm -rf /"},
        {"op": "arm", "id": ID, "where": {"kind": "node", "node": "a; reboot"},
         "restore": {"enable": "0"}},
        {"op": "rollback", "id": ID},
    ],
)  # fmt: skip
def test_only_a_fixed_request_is_accepted(body, tmp_path):
    g, host = make(tmp_path)
    code = guard.cli(guard=g, is_pve=lambda: True, read=lambda n: json.dumps(body))
    assert code == 2 and host.calls == []


def test_the_command_reads_one_request_from_standard_input_and_answers_in_json(tmp_path, capsys):
    g, _ = make(tmp_path)
    body = {"op": "status", "id": ID}
    assert guard.cli(guard=g, is_pve=lambda: True, read=lambda n: json.dumps(body)) == 0
    assert json.loads(capsys.readouterr().out) == {"state": "unknown"}
    assert guard.cli(guard=g, is_pve=lambda: False) == 2  # not a Proxmox server


def test_the_timer_runs_the_rollback_by_id_only(tmp_path, capsys):
    g, _ = make(tmp_path)
    arm(g)
    assert guard.cli(rollback=ID, guard=g, is_pve=lambda: True) == 0
    assert json.loads(capsys.readouterr().out) == {"state": "rolled_back"}
    assert guard.cli(rollback="../etc", guard=g, is_pve=lambda: True) == 2


def test_the_agent_runs_the_command_bare_and_never_the_rollback_flag():
    assert "proxmox-firewall" in OPSTEND_COMMANDS
    check([OWN_COMMAND, "proxmox-firewall"])
    for argv in (
        [OWN_COMMAND, "proxmox-firewall", "--rollback", ID],
        [OWN_COMMAND, "proxmox-firewall", "--help"],
        ["pvesh", "set", "/cluster/firewall/options", "--enable", "0"],
        ["systemd-run", "x"],
    ):
        with pytest.raises(PermissionError):
            check(argv)


def test_the_command_started_by_the_timer_is_the_installed_one_unless_run_from_a_copy(
    tmp_path, monkeypatch
):
    copy = tmp_path / "opstend"
    copy.write_text("")
    monkeypatch.setattr("sys.argv", [str(copy), "proxmox-firewall"])
    assert guard.own_command() == str(copy)
    monkeypatch.setattr("sys.argv", ["/usr/bin/python3", "-c", "x"])
    assert guard.own_command() == guard.OWN
