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
                       now=lambda: 1000.0, former=tmp_path / "former"), host  # fmt: skip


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


@pytest.mark.parametrize("op, state", [("confirm", "confirmed"), ("restore", "restored")])
def test_a_way_back_armed_before_the_update_still_counts(tmp_path, op, state):
    g, host = make(tmp_path)
    arm(g)
    (tmp_path / "guard").rename(tmp_path / "former")
    assert g.handle(guard.Request.model_validate({"op": op, "id": ID})) == {"state": state}
    assert not list((tmp_path / "former").iterdir())
    # The timer of the earlier version, a moment too late, finds nothing to do.
    host.calls.clear()
    assert guard.cli(rollback=ID, guard=g, is_pve=lambda: True) == 0
    assert not host.calls


def left_by_an_earlier_version(tmp_path) -> tuple[guard.Guard, Host, Path]:
    g, host = make(tmp_path)
    arm(g)
    (tmp_path / "guard").rename(tmp_path / "former")
    host.calls.clear()
    return g, host, tmp_path / "former" / f"{ID}.armed"


def set_back(g: guard.Guard, host: Host) -> bool:
    guard.cli(rollback=ID, guard=g, is_pve=lambda: True)
    return any(argv[0] == "pvesh" for argv in host.calls)


def test_the_timer_of_an_earlier_version_sets_the_options_back(tmp_path):
    g, host, _ = left_by_an_earlier_version(tmp_path)
    assert set_back(g, host)
    host.calls.clear()
    assert not set_back(g, host)  # once


def test_a_file_of_somebody_else_is_no_state(tmp_path, monkeypatch, caplog):
    g, host, armed = left_by_an_earlier_version(tmp_path)
    monkeypatch.setattr(guard.os, "geteuid", lambda: armed.stat().st_uid + 1)
    assert not set_back(g, host) and armed.exists()
    assert ID in caplog.text and "left out" in caplog.text


def test_a_file_with_a_second_name_is_no_state(tmp_path):
    g, host, armed = left_by_an_earlier_version(tmp_path)
    (tmp_path / "second").hardlink_to(armed)
    assert not set_back(g, host)


def test_what_is_known_here_already_is_not_replaced(tmp_path):
    g, host, armed = left_by_an_earlier_version(tmp_path)
    arm(g)
    armed.rename(armed.with_suffix(".confirmed"))
    host.calls.clear()
    assert set_back(g, host)


@pytest.mark.parametrize("content", [b"no json", b"", b"[1]", b"\xff\xfe"])
def test_an_unreadable_state_does_not_keep_the_way_back_from_working(tmp_path, caplog, content):
    g, host, armed = left_by_an_earlier_version(tmp_path)
    armed.with_suffix(".confirmed").write_bytes(content)
    assert set_back(g, host)  # the sound one counts
    g, host, armed = left_by_an_earlier_version(tmp_path / "other")
    armed.write_bytes(content)
    for op in ("status", "confirm", "restore"):
        assert g.handle(guard.Request.model_validate({"op": op, "id": ID})) == {"state": "unknown"}
    assert "left out" in caplog.text and "no json" not in caplog.text


def test_the_state_is_kept_beside_the_folder_of_the_service():
    assert guard.STATE.parent == Path("/var/lib")


def test_a_link_in_the_place_of_the_state_is_not_followed(tmp_path):
    g, _ = make(tmp_path)
    other = tmp_path / "other"
    other.write_text("as before")
    for folder, name in (("guard", f"{ID}.tmp"), ("former", f"{ID}.armed")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / name).symlink_to(other)
    assert g.handle(guard.Request.model_validate({"op": "status", "id": ID}))["state"] == "unknown"
    with pytest.raises(OSError):
        arm(g)
    assert other.read_text() == "as before"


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


# -- what the firewall dropped (the watch after the first enabling) -----------------------

LOG = "\n".join(
    [
        "0 5 - 21/Dec/2026:05:41:53 +0100 starting pvefw logger",
        "0 6 PVEFW-HOST-IN 21/Dec/2026:05:41:50 +0100 policy DROP: IN=vmbr0 PHYSIN=nic1 "
        "MAC=aa SRC=10.80.1.1 DST=10.10.1.3 LEN=60 TOS=0x00 PREC=0x00 TTL=63 ID=1 DF "
        "PROTO=TCP SPT=57927 DPT=22 SEQ=1 ACK=0 WINDOW=64240 SYN",
        "0 6 PVEFW-HOST-IN 21/Dec/2026:05:42:10 +0100 policy DROP: IN=vmbr0 PHYSIN=nic1 "
        "MAC=aa SRC=10.80.1.1 DST=10.10.1.3 LEN=60 PROTO=TCP SPT=57928 DPT=22 SYN",
        "0 6 PVEFW-HOST-IN 21/Dec/2026:05:42:11 +0100 policy REJECT: IN=vmbr9400 "
        "SRC=10.94.0.86 DST=10.94.0.1 LEN=60 PROTO=UDP SPT=5000 DPT=4048",
        "0 6 PVEFW-HOST-IN 21/Dec/2026:05:42:12 +0100 ACCEPT: IN=vmbr0 SRC=10.80.1.1 "
        "DST=10.10.1.3 PROTO=TCP SPT=1 DPT=8006",
        "0 6 PVEFW-HOST-IN 21/Dec/2026:05:42:13 +0100 policy DROP: IN=vmbr0 SRC=x; DST=y",
        "0 6 PVEFW-HOST-IN 21/Dec/2026:05:42:14 +0100 policy DROP: IN=vmbr0 "
        "SRC=fe80::1 DST=fe80::2 PROTO=ICMPv6",
    ]
)
SINCE = 1797828125.0  # 21/Dec/2026:05:42:05 +0100


def test_the_drops_since_a_moment_are_read_from_the_firewall_log():
    found = guard.parse_drops(LOG, SINCE)
    assert found == [
        {"at": SINCE + 5, "src": "10.80.1.1", "dst": "10.10.1.3", "proto": "tcp",
         "dport": 22, "iface": "vmbr0"},
        {"at": SINCE + 6, "src": "10.94.0.86", "dst": "10.94.0.1", "proto": "udp",
         "dport": 4048, "iface": "vmbr9400"},
        {"at": SINCE + 9, "src": "fe80::1", "dst": "fe80::2", "proto": "icmpv6",
         "dport": 0, "iface": "vmbr0"},
    ]  # fmt: skip
    # An accepted packet, a line that is not well formed, and what came before: none.


def test_the_drops_are_asked_for_with_the_fixed_request(tmp_path):
    log = tmp_path / "pve-firewall.log"
    log.write_text(LOG + "\n")
    g, host = make(tmp_path)
    g.log = log
    answer = g.handle(guard.Request.model_validate({"op": "drops", "id": ID, "since": SINCE}))
    assert [d["dport"] for d in answer["drops"]] == [22, 4048, 0]
    assert host.calls == []  # reading changes nothing
    g.log = tmp_path / "missing.log"
    assert g.handle(guard.Request.model_validate({"op": "drops", "id": ID}))["drops"] == []
