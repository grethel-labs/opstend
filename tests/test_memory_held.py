"""What held the memory before something was ended: the ranker remembers, the event names it."""

from __future__ import annotations

from pathlib import Path

from opstend.memory_guard import collect, rank
from test_memory_rank import CONFIG, host, podman, process

MB = 1 << 20


def stat(root: Path, cgroup: str, anon_mb: int, file_mb: int = 500) -> None:
    folder = root / f"sys/fs/cgroup{cgroup}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "memory.stat").write_text(f"anon {anon_mb * MB}\nfile {file_mb * MB}\nshmem 0\n")


def gpu(root: Path, pid: int, gtt_mb: int, client: int = 7) -> None:
    device = root / "sys/class/drm/renderD128/device"
    device.mkdir(parents=True, exist_ok=True)
    (device / "mem_info_gtt_used").write_text(f"{gtt_mb * MB}\n")
    (root / f"proc/{pid}/fd").mkdir(exist_ok=True)
    (root / f"proc/{pid}/fdinfo").mkdir(exist_ok=True)
    for fd in ("3", "4"):  # one client, opened twice
        (root / f"proc/{pid}/fd/{fd}").symlink_to("/dev/dri/renderD128")
        (root / f"proc/{pid}/fdinfo/{fd}").write_text(
            f"drm-client-id:\t{client}\ndrm-memory-vram:\t2048 KiB\n"
            f"drm-memory-gtt:\t{gtt_mb * 1024} KiB\n"
        )


def run(root: Path, tmp_path: Path, at: int) -> None:
    rank.hold(tmp_path / "held.json", root, at, podman)


def test_the_largest_groups_before_an_event_are_named_with_their_growth(tmp_path: Path) -> None:
    root = host(tmp_path / "host")
    jobs = "/user.slice/user-0.slice/session-3.scope"
    for pid, cgroup in ((40, jobs), (41, "/user.slice/user-0.slice/session-9.scope")):
        process(root, pid, 0, cgroup)
    stat(root, "/qemu.slice/100.scope", 4000)
    stat(root, "/qemu.slice/104.scope", 8000)
    stat(root, jobs, 1000)
    stat(root, "/user.slice/user-0.slice/session-9.scope", 500)
    stat(root, "/system.slice/ssh.service", 10, file_mb=90000)  # its page cache is free
    run(root, tmp_path, 10_000)
    stat(root, jobs, 9000)
    stat(root, "/user.slice/user-0.slice/session-9.scope", 3000)
    run(root, tmp_path, 13_300)
    held = collect.held(tmp_path / "held.json", 13_320)
    assert held is not None
    assert [(h["kind"], h["name"], h["mb"], h["grew_mb"], h["minutes"]) for h in held] == [
        ("other", "session-*.scope", 12000, 10500, 55),
        ("vm", "mail", 8000, 0, 55),
        ("vm", "ipa", 4000, 0, 55),
    ]


def test_graphics_memory_taken_from_the_system_counts(tmp_path: Path) -> None:
    root = host(tmp_path / "host")
    stat(root, "/qemu.slice/104.scope", 8000)
    stat(root, "/system.slice/ssh.service", 100)
    gpu(root, 16, 30_000)
    run(root, tmp_path, 1000)
    held = collect.held(tmp_path / "held.json", 1010)
    assert held is not None
    assert (held[0]["name"], held[0]["mb"], held[0]["vram_mb"]) == ("ssh", 30_100, 2)


def test_without_a_run_just_before_it_nothing_is_claimed(tmp_path: Path) -> None:
    root = host(tmp_path / "host")
    stat(root, "/qemu.slice/104.scope", 8000)
    assert collect.held(tmp_path / "held.json", 1000) is None
    run(root, tmp_path, 1000)
    assert collect.held(tmp_path / "held.json", 1000) is None  # not before it
    assert collect.held(tmp_path / "held.json", 2000) is None  # long before it
    found = collect.held(tmp_path / "held.json", 1030)
    assert found is not None and found[0]["grew_mb"] is None  # nothing to compare with


def test_what_is_remembered_is_bounded(tmp_path: Path) -> None:
    root = host(tmp_path / "host")
    stat(root, "/qemu.slice/104.scope", 8000)
    for at in range(0, 3 * 3600, 30):
        run(root, tmp_path, at)
    runs = rank.held_runs(tmp_path / "held.json")
    assert len(runs) <= 45 and min(r["at"] for r in runs) >= 3 * 3600 - 4600


def test_a_run_of_the_ranker_remembers(tmp_path: Path) -> None:
    root = host(tmp_path / "host")
    stat(root, "/qemu.slice/104.scope", 8000)
    rank.rank(CONFIG, tmp_path / "before.json", root, podman)
    assert rank.held_runs(tmp_path / "held.json")
