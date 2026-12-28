"""The ranker of the memory guard, on a made-up /proc: it writes only what it was told."""

from __future__ import annotations

from pathlib import Path

from opstend.memory_guard import rank

ID = "b" * 64
CONFIG = {
    "format": 1,
    "tags": [["opstend-directory", -900], ["wl-notes", -600], ["workstation", -300]],
    "names": {"directory-db": -900},
    "prefixes": [["upd-", 800]],
    "services": [["opstend", -950]],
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
        -950,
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
