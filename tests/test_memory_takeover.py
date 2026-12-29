"""What taking over a hand-made memory setup would change: read only."""

from __future__ import annotations

import os
from pathlib import Path

from opstend.memory_guard import inspect, takeover

CONF = """# set up by hand
ADJ_SERVER=-900
ADJ_OTHER_VM=300
ADJ_SESSION=200
ADJ_WORK=700   # what sessions start
"""
SCRIPT = """#!/bin/bash
. /etc/priorities.conf
for p in $(pgrep -x kvm); do echo "$ADJ_OTHER_VM" > /proc/$p/oom_score_adj; done
"""


def write(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text)


def process(root: Path, pid: int, comm: str, adj: int, cgroup: str) -> None:
    write(root, f"proc/{pid}/comm", comm + "\n")
    write(root, f"proc/{pid}/cgroup", f"0::{cgroup}\n")
    write(root, f"proc/{pid}/oom_score_adj", f"{adj}\n")


def host(root: Path, script: str = SCRIPT) -> Path:
    write(root, "etc/priorities.conf", CONF)
    write(root, "usr/local/sbin/priorities", script)
    write(root, "etc/systemd/system/priorities.service",
          "[Service]\nType=oneshot\nExecStart=/usr/local/sbin/priorities\n")  # fmt: skip
    write(root, "etc/systemd/system/priorities.timer", "[Timer]\nOnUnitActiveSec=1min\n")
    write(root, "etc/pve/qemu-server/100.conf", "name: ipa\ntags: opstend-directory\n")
    write(root, "etc/pve/qemu-server/104.conf", "name: mail\n")
    write(root, "etc/pve/qemu-server/105.conf", "name: stopped-one\n")
    process(root, 10, "kvm", -900, "/qemu.slice/100.scope")
    process(root, 11, "kvm", 300, "/qemu.slice/104.scope")
    for pid, comm, adj in ((20, "tool-shell", 200), (21, "python3", 700), (22, "node", 700)):
        process(root, pid, comm, adj, "/system.slice/ai.slice/ai@a.service")
    # a value the setup does not name, and one the system sets itself
    process(root, 30, "sshd", -1000, "/system.slice/ssh.service")
    process(root, 31, "journald", -250, "/system.slice/systemd-journald.service")
    # what a unit says about itself, and OpsTend's own services, are not the setup's doing
    write(root, "usr/lib/systemd/system/dbus.service", "[Service]\nOOMScoreAdjust=-900\n")
    process(root, 32, "dbus-daemon", -900, "/system.slice/dbus.service")
    process(root, 33, "opstend", -900, "/system.slice/opstend.service")
    return root


def look(root: Path) -> dict:
    return takeover.look(root, inspect._adjusts(root))


def test_it_tells_what_holds_now_without_reading_the_script_for_meaning(tmp_path: Path) -> None:
    found = look(host(tmp_path))
    assert found["form"] == "ok"
    assert found["units"] == ["priorities.timer", "priorities.service"]
    assert found["extra"] == []
    guests = {g["id"]: (g["name"], g["running"], g["adj"]) for g in found["guests"]}
    assert guests == {
        "100": ("ipa", True, -900),
        "104": ("mail", True, 300),
        "105": ("stopped-one", False, None),
    }
    assert found["kept"] == [
        {
            "path": "/system.slice/ai.slice/ai@a.service",
            "adj": 700,
            "except": [{"name": "tool-shell", "adj": 200}],
        }
    ]


def test_the_checksum_is_of_every_file_of_the_setup(tmp_path: Path) -> None:
    root = host(tmp_path)
    before = look(root)
    assert {f["path"] for f in before["files"]} == {
        "/etc/priorities.conf",
        "/usr/local/sbin/priorities",
        "/etc/systemd/system/priorities.service",
        "/etc/systemd/system/priorities.timer",
    }
    write(root, "etc/priorities.conf", CONF.replace("300", "400"))
    assert look(root)["sum"] != before["sum"]
    assert "ADJ_" not in str(before)  # names and numbers only, never what a file says


def test_more_than_the_order_and_another_form_are_named(tmp_path: Path) -> None:
    more = look(host(tmp_path / "a", SCRIPT + "systemctl stop big\n# rm in a comment\n"))
    assert more["extra"] == ["systemctl"]
    root = host(tmp_path / "b")
    write(root, "etc/systemd/system/priorities.service",
          "[Service]\nExecStart=/usr/local/sbin/priorities\n")  # fmt: skip
    assert look(root)["form"] == "other"


def test_every_file_a_start_line_names_is_part_of_it(tmp_path: Path) -> None:
    root = host(tmp_path, SCRIPT + "systemctl stop big\n")
    write(root, "bin/bash", "not a script of the setup")
    write(root, "etc/priorities.env", "A=1\n")
    write(root, "etc/systemd/system/priorities.service",
          "[Service]\nType=oneshot\nEnvironmentFile=-/etc/priorities.env\n"
          "ExecStart=/bin/bash /usr/local/sbin/priorities\n")  # fmt: skip
    found = look(root)
    paths = {f["path"] for f in found["files"]}
    assert {"/usr/local/sbin/priorities", "/etc/priorities.env"} <= paths
    assert "/bin/bash" not in paths and found["extra"] == ["systemctl"]


def test_a_command_given_as_text_is_another_form(tmp_path: Path) -> None:
    root = host(tmp_path)
    write(root, "etc/systemd/system/priorities.service",
          '[Service]\nType=oneshot\nExecStart=/bin/sh -c "echo 1 > /proc/1/oom_score_adj"\n')  # fmt: skip
    assert look(root)["form"] == "other"


def test_a_link_is_followed_and_its_target_named(tmp_path: Path) -> None:
    root = host(tmp_path)
    write(root, "opt/real", SCRIPT)
    (root / "usr/local/sbin/priorities").unlink()
    (root / "usr/local/sbin/priorities").symlink_to("/opt/real")
    assert "/opt/real" in {f["path"] for f in look(root)["files"]}


def test_only_ordinary_files_of_a_sensible_size_are_read(tmp_path: Path) -> None:
    root = host(tmp_path / "pipe")
    (root / "etc/priorities.conf").unlink()
    os.mkfifo(root / "etc/priorities.conf")
    assert look(root)["form"] == "other"
    root = host(tmp_path / "big", SCRIPT + "#" * takeover.MOST_BYTES)
    assert look(root)["form"] == "other"


def test_what_is_kept_is_a_whole_path_of_the_host(tmp_path: Path) -> None:
    root = host(tmp_path)
    process(root, 40, "node", 700, "/lxc/105/system.slice/inner.service")
    process(root, 41, "node", 700, f"/machine.slice/libpod-{'a' * 64}.scope")
    process(root, 42, "make", 700, "/user.slice/user-0.slice/session-12.scope")
    process(root, 43, "make", 700, "/user.slice/user-0.slice/session-c3.scope")
    assert [k["path"] for k in look(root)["kept"]] == [
        "/system.slice/ai.slice/ai@a.service",
        "/user.slice/user-0.slice/session-*.scope",
    ]


def test_a_file_that_is_not_run_or_read_as_one_is_another_form(tmp_path: Path) -> None:
    root = host(tmp_path)
    write(root, "var/log/priorities.log", "did it\n")
    write(root, "etc/systemd/system/priorities.service",
          "[Service]\nType=oneshot\n"
          "ExecStart=/usr/local/sbin/priorities /var/log/priorities.log\n")  # fmt: skip
    assert look(root)["form"] == "other"
    write(root, "opt/extra.conf", "A=1\n")
    write(root, "opt/helper", "#!/bin/sh\n")
    write(root, "etc/systemd/system/priorities.service",
          "[Service]\nType=oneshot\n"
          "ExecStart=/usr/local/sbin/priorities /opt/extra.conf /opt/helper\n")  # fmt: skip
    assert {"/opt/extra.conf", "/opt/helper"} <= {f["path"] for f in look(root)["files"]}
