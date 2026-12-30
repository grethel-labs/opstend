"""The ranker of the memory guard, on a made-up /proc: it writes only what it was told."""

from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path

from opstend.memory_guard import rank

ID = "b" * 64
CONFIG = {
    "format": 1,
    "tags": [["opstend-directory", -900], ["wl-notes", -600], ["workstation", -300]],
    "names": {"directory-db": -900},
    "prefixes": [["upd-", 800]],
    "services": [["opstend", -949]],
}


def process(root: Path, pid: int, adj: int, cgroup: str, start: int = 111) -> None:
    folder = root / "proc" / str(pid)
    folder.mkdir(parents=True)
    (folder / "cgroup").write_text(f"0::{cgroup}\n")
    (folder / "oom_score_adj").write_text(f"{adj}\n")
    # field 22 of stat is when the process started; the name may hold spaces and brackets
    (folder / "stat").write_text(f"{pid} (a b) c) S " + "0 " * 18 + f"{start} 0\n")


def adj(root: Path, pid: int) -> int:
    return int((root / "proc" / str(pid) / "oom_score_adj").read_text())


def host(root: Path) -> Path:
    for folder in ("etc/pve/qemu-server", "etc/pve/lxc"):
        (root / folder).mkdir(parents=True)
    (root / "etc/pve/qemu-server/100.conf").write_text("name: ipa\ntags: opstend-directory\n")
    (root / "etc/pve/qemu-server/104.conf").write_text("name: mail\n")
    (root / "etc/pve/lxc/200.conf").write_text("hostname: upd-notes\ntags: opstend;wl-notes\n")
    process(root, 10, 0, "/qemu.slice/100.scope")
    process(root, 11, 0, "/qemu.slice/104.scope")
    process(root, 12, 0, "/lxc/200/ns/init.scope")
    process(root, 13, 0, f"/machine.slice/libpod-{ID}.scope")
    process(root, 14, 0, "/system.slice/opstend.service")
    process(root, 15, -1000, "/system.slice/opstend-agent.service")
    process(root, 16, 0, "/system.slice/ssh.service")
    return root


def podman(_argv: list[str]) -> str:
    return f"{ID} directory-db\n"


def test_only_what_the_settings_name_is_written(tmp_path: Path) -> None:
    root = host(tmp_path)
    before = tmp_path / "before.json"
    changed = rank.rank(CONFIG, before, root, podman)
    assert [adj(root, p) for p in (10, 11, 12, 13, 14, 15, 16)] == [
        -900,  # the Directory's VM
        0,  # unknown: never written
        800,  # a throwaway name wins over the tag of its application
        -900,
        -949,
        -1000,  # never ended today: left so
        0,
    ]
    assert changed == 4
    assert rank.rank(CONFIG, before, root, podman) == 0  # nothing left to do


def test_restoring_gives_back_what_was_there(tmp_path: Path) -> None:
    root = host(tmp_path)
    before = tmp_path / "before.json"
    rank.rank(CONFIG, before, root, podman)
    # another process took the number of one that ended: it is left alone
    (root / "proc/12/stat").write_text("12 (x) S " + "0 " * 18 + "999 0\n")
    (root / "proc/12/cgroup").write_text("0::/user.slice/session-9.scope\n")
    rank.restore(before, root)
    assert [adj(root, p) for p in (10, 12, 13, 14)] == [0, 800, 0, 0]
    assert not before.exists()


def test_the_ranker_needs_nothing_of_opstend() -> None:
    """It keeps working when OpsTend is removed: it is copied out and run alone."""
    source = Path(rank.__file__).read_text()
    assert "from opstend" not in source and "import opstend" not in source


def test_an_application_made_later_counts_by_the_tag_of_its_kind(tmp_path: Path) -> None:
    root = host(tmp_path)
    (root / "etc/pve/qemu-server/104.conf").write_text("name: new\ntags: opstend;wl-later\n")
    config = {**CONFIG, "tags": [*CONFIG["tags"], ["wl-", -600]]}
    rank.rank(config, tmp_path / "before.json", root, podman)
    assert adj(root, 11) == -600


GIB = 1 << 30


def unit(root: Path, name: str, where: str = "usr/lib/systemd/system") -> None:
    (root / where).mkdir(parents=True, exist_ok=True)
    (root / where / name).write_text("[Service]\n")


def service(root: Path, pid: int, name: str, held: int = 0, adj_now: int = 0) -> None:
    path = f"/system.slice/{name}"
    process(root, pid, adj_now, path)
    folder = root / f"sys/fs/cgroup{path}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "memory.stat").write_text(f"anon {held}\nfile {64 * GIB}\nshmem 0\n")
    (folder / "cgroup.procs").write_text(f"{pid}\n")


def basics(root: Path) -> Path:
    (root / "proc").mkdir(parents=True)
    (root / "proc/meminfo").write_text(f"MemTotal: {32 * GIB // 1024} kB\n")
    for name in ("pvedaemon.service", "systemd-journald.service", "dbus.service", "getty@.service"):
        unit(root, name)
    unit(root, "mine.service", "etc/systemd/system")
    unit(root, "cron.service")
    unit(root, "cron.service", "etc/systemd/system")  # replaced by hand
    service(root, 20, "pvedaemon.service")
    service(root, 21, "systemd-journald.service", adj_now=-250)
    service(root, 22, "dbus.service", adj_now=-900)
    service(root, 23, "mine.service")
    service(root, 24, "cron.service")
    service(root, 25, "system-getty.slice/getty@tty1.service")
    process(root, 26, 0, "/user.slice/user-1000.slice/session-1.scope")
    return root


def test_the_basic_services_of_the_host_are_the_small_ones_from_a_package(tmp_path: Path) -> None:
    root = basics(tmp_path)
    rank.rank(CONFIG, tmp_path / "before.json", root, podman)
    assert [adj(root, p) for p in range(20, 27)] == [
        -899,
        -899,
        -900,  # already better protected: only ever lowered
        0,  # a unit somebody wrote
        0,  # a package's unit somebody replaced
        -899,  # from a template
        0,  # a person's session
    ]


def test_a_basic_service_that_holds_much_is_given_back_and_protected_again(tmp_path: Path) -> None:
    root = basics(tmp_path)
    before = tmp_path / "before.json"
    rank.rank(CONFIG, before, root, podman)
    stat = root / "sys/fs/cgroup/system.slice/systemd-journald.service/memory.stat"
    stat.write_text(f"anon {GIB}\nshmem {GIB}\n")  # over 5 % of 32 GiB
    rank.rank(CONFIG, before, root, podman)
    assert adj(root, 21) == -250
    stat.write_text("anon 1000\nshmem 0\n")
    rank.rank(CONFIG, before, root, podman)
    assert adj(root, 21) == -899


def test_on_a_small_host_a_service_is_big_only_from_512_mib(tmp_path: Path) -> None:
    root = basics(tmp_path)
    (root / "proc/meminfo").write_text(f"MemTotal: {2 * GIB // 1024} kB\n")
    (root / "sys/fs/cgroup/system.slice/pvedaemon.service/memory.stat").write_text(
        f"anon {GIB // 3}\n"
    )
    rank.rank(CONFIG, tmp_path / "before.json", root, podman)
    assert adj(root, 20) == -899


def test_a_service_that_uses_the_graphics_card_is_not_basic(tmp_path: Path) -> None:
    root = basics(tmp_path)
    (root / "proc/20/fd").mkdir()
    (root / "proc/20/fd/3").symlink_to("/dev/dri/renderD128")
    rank.rank(CONFIG, tmp_path / "before.json", root, podman)
    assert adj(root, 20) == 0


def test_what_only_inherited_the_protection_loses_it(tmp_path: Path) -> None:
    root = basics(tmp_path)
    process(root, 30, -899, "/user.slice/user-0.slice/session-2.scope")  # a cron job
    process(root, 31, -949, f"/machine.slice/libpod-{'c' * 64}.scope")  # started by the agent
    process(root, 32, -949, "/lxc/200/ns/init.scope")
    before = tmp_path / "before.json"
    (root / "etc/pve/lxc").mkdir(parents=True)
    (root / "etc/pve/lxc/200.conf").write_text("hostname: upd-x\ntags: opstend;wl-upd-x\n")
    rank.rank(CONFIG, before, root, podman)
    assert [adj(root, p) for p in (30, 31, 32)] == [0, 0, 800]
    rank.restore(before, root)
    assert adj(root, 32) == 0  # not the inherited value


def test_switching_off_reaches_children_started_since(tmp_path: Path) -> None:
    root = host(tmp_path)
    before = tmp_path / "before.json"
    rank.rank(CONFIG, before, root, podman)
    process(root, 40, -900, "/qemu.slice/100.scope")  # forked by a ranked guest
    process(root, 41, -899, "/user.slice/user-0.slice/session-3.scope")
    rank.restore(before, root)
    assert [adj(root, p) for p in (10, 40, 41)] == [0, 0, 0]


def test_a_run_that_waited_for_switching_off_writes_nothing(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    config = tmp_path / "memory-guard.json"
    config.write_text(json.dumps(CONFIG))
    before = tmp_path / "before.json"
    ran: list[int] = []
    monkeypatch.setattr(rank, "CONFIG", config)
    monkeypatch.setattr(rank, "BEFORE", before)
    monkeypatch.setattr(rank, "_rank", lambda *_: ran.append(1) or 0)
    with rank._alone(before):  # switching off holds it
        waiting = threading.Thread(target=rank.main, args=(["rank"],))
        waiting.start()
        waiting.join(0.3)
        assert waiting.is_alive()
        config.unlink()
    waiting.join(10)
    assert not ran


def test_the_outermost_group_counts(tmp_path: Path) -> None:
    """A guest or container can make groups inside its own with any name."""
    root = host(tmp_path)
    inside = [
        "/lxc/200/ns/qemu.slice/100.scope",
        f"/machine.slice/libpod-{ID}.scope/container/qemu.slice/100.scope",
        f"/machine.slice/libpod-{ID}.scope/container/lxc/104",
        "/user.slice/user-1000.slice/user@1000.service/qemu.slice/100.scope",
        f"/user.slice/user-1000.slice/user@1000.service/libpod-{ID}.scope",
        "/lxc/200/ns/system.slice/opstend.service",
    ]
    for pid, path in enumerate(inside, start=50):
        process(root, pid, 0, path)
    rank.rank(CONFIG, tmp_path / "before.json", root, podman)
    # the LXC guest is `upd-notes` (800), the container is the Directory's database (-900)
    assert [adj(root, p) for p in range(50, 56)] == [800, -900, -900, 0, 0, 800]


def test_a_machine_somebody_named_so_is_no_throwaway(tmp_path: Path) -> None:
    root = host(tmp_path)
    (root / "etc/pve/qemu-server/104.conf").write_text("name: upd-server\n")
    (root / "etc/pve/lxc/200.conf").write_text("hostname: opstend-scan-mine\n")
    rank.rank(CONFIG, tmp_path / "before.json", root, podman)
    assert [adj(root, p) for p in (11, 12)] == [0, 0]


def test_what_could_be_ended_is_kept_for_a_while_to_say_what_it_was(tmp_path: Path) -> None:
    root, before = host(tmp_path), tmp_path / "before.json"
    (root / "proc/stat").write_text("cpu 1\nbtime 1000000\n")
    for folder in (root / "proc").iterdir():
        if folder.name.isdigit():
            (folder / "oom_score").write_text("5\n")
    rank.rank(CONFIG, before, root, podman)
    seen = json.loads((tmp_path / "seen.json").read_text())
    assert seen and all(e["start"] == 1000001 and e["kind"] for e in seen.values())
    assert (tmp_path / "seen.json").stat().st_mode & 0o777 == 0o600
    gone = next(iter(seen))
    shutil.rmtree(root / "proc" / gone)
    rank.rank(CONFIG, before, root, podman)
    assert gone in json.loads((tmp_path / "seen.json").read_text())


def test_a_running_podman_of_opstend_is_not_given_opstends_own_value(tmp_path: Path) -> None:
    # What it starts inherits it: a container would be kept like OpsTend itself.
    root = host(tmp_path)
    process(root, 17, 0, "/system.slice/opstend-agent.service")
    (root / "proc/17/comm").write_text("podman\n")
    rank.rank(CONFIG, tmp_path / "before.json", root, podman)
    assert adj(root, 17) == 0 and adj(root, 14) == -949


def test_a_line_of_a_guests_configuration_ends_at_a_newline_only(tmp_path: Path) -> None:
    folder = tmp_path / "etc/pve/lxc"
    folder.mkdir(parents=True)
    (folder / "200.conf").write_text(
        "#a note\x0btags: other\u2028hostname: other\nhostname: notes\n"
    )
    assert rank._guest(tmp_path, "ct", "200") == ("notes", {""})
