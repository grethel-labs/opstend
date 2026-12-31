"""What `opstend memory-facts` reads on a host, from a made-up /proc, /etc/pve and /sys."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest

from opstend.agent import check
from opstend.memory_guard import collect

PODMAN_ID = "a" * 64


@pytest.fixture(autouse=True)
def other_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    """The made-up processes have small ids, and in a container so has the test itself."""
    monkeypatch.setattr(collect.os, "getpid", lambda: 999_999)


def process(
    root: Path, pid: int, comm: str, rss_kb: int | None, score: int, adj: int, cgroup: str
) -> None:
    folder = root / "proc" / str(pid)
    folder.mkdir(parents=True)
    (folder / "comm").write_text(comm + "\n")
    status = f"Name:\t{comm}\n" + (f"VmRSS:\t{rss_kb} kB\n" if rss_kb is not None else "")
    (folder / "status").write_text(status)
    (folder / "oom_score").write_text(f"{score}\n")
    (folder / "oom_score_adj").write_text(f"{adj}\n")
    (folder / "cgroup").write_text(f"0::{cgroup}\n")
    (folder / "cmdline").write_text("tool\0--password\0hunter2\0")


def host(root: Path) -> Path:
    (root / "proc").mkdir(parents=True)
    (root / "proc/meminfo").write_text("MemTotal: 8192000 kB\nMemAvailable: 2048000 kB\n")
    process(root, 10, "kvm", 2048000, 700, 0, "/qemu.slice/101.scope")
    process(root, 20, "redis-server", 10240, 12, 0, "/lxc/9700/ns/init.scope")
    process(root, 21, "sleep", 1024, 5, 0, "/lxc/9700/ns/init.scope")
    process(root, 30, "postgres", 51200, 30, -900, f"/machine.slice/libpod-{PODMAN_ID}.scope")
    process(root, 40, "sshd", 4096, 1, -1000, "/system.slice/ssh.service")
    process(root, 50, "earlyoom", 1024, 1, -100, "/system.slice/earlyoom.service")
    process(root, 60, "bad\x1b[31m\nname", 1024, 2, 0, "/user.slice/session-1.scope")
    process(root, 2, "kthreadd", None, 0, 0, "/")
    for folder in ("etc/pve/qemu-server", "etc/pve/lxc"):
        (root / folder).mkdir(parents=True)
    (root / "etc/pve/qemu-server/101.conf").write_text(
        "name: ipa01\ntags: opstend-vm\nmemory: 4096\n[snap]\nname: old\n"
    )
    (root / "etc/pve/lxc/9700.conf").write_text("hostname: notes-web\ntags: opstend;wl-notes\n")
    return root


def run(argv: list[str]) -> str | None:
    if argv[0].endswith("podman"):
        return f"{PODMAN_ID} directory-db\n"
    line = (
        "Out of memory: Killed process 77 (chrome) total-vm:9kB, anon-rss:2048000kB, file-rss:0kB"
    )
    return json.dumps({"__REALTIME_TIMESTAMP": "1798470000000000", "MESSAGE": line}) + "\n"


def test_groups_are_guests_containers_services_and_processes(tmp_path: Path) -> None:
    found = collect.collect(host(tmp_path), run)
    groups = {(g["kind"], g["id"]): g for g in found["groups"]}
    assert groups["vm", "101"]["name"] == "ipa01"
    assert groups["vm", "101"]["tags"] == ["opstend-vm"]
    lxc = groups["lxc", "9700"]
    assert (lxc["name"], lxc["rss_mb"], lxc["score"], lxc["processes"]) == ("notes-web", 11, 12, 2)
    assert groups["container", PODMAN_ID[:12]]["name"] == "directory-db"
    assert groups["container", PODMAN_ID[:12]]["adj"] == -900
    assert groups["service", "ssh.service"]["adj"] == -1000
    assert ("process", "2") not in groups  # kernel threads hold no memory of their own
    assert found["groups"][0]["id"] == "101"  # ended first: the highest score


def test_no_command_line_and_no_control_characters_leave_the_host(tmp_path: Path) -> None:
    said = json.dumps(collect.collect(host(tmp_path), run))
    assert "hunter2" not in said and "\\u001b" not in said and "\\n" not in said


def test_memory_events_and_guard(tmp_path: Path) -> None:
    found = collect.collect(host(tmp_path), run)
    assert found["memory"] == {
        "total_mb": 8000,
        "available_mb": 2000,
        "gtt_used_mb": None,
        "gtt_total_mb": None,
    }
    assert found["events"] == [
        {"at": 1798470000, "actor": "kernel", "pid": 77, "name": "chrome", "rss_mb": 2000,
         "hard": True, "limit": False, "group": None}
    ]  # fmt: skip
    assert found["guard"] == {"earlyoom": True, "oomd": False}


def test_gtt_of_the_render_nodes(tmp_path: Path) -> None:
    root = host(tmp_path)
    for node, used in (("renderD128", 2), ("renderD129", 1)):
        device = root / "sys/class/drm" / node / "device"
        device.mkdir(parents=True)
        (device / "mem_info_gtt_used").write_text(str(used * 2**30))
        (device / "mem_info_gtt_total").write_text(str(4 * 2**30))
    memory = collect.collect(root, run)["memory"]
    assert (memory["gtt_used_mb"], memory["gtt_total_mb"]) == (3072, 8192)


def test_what_cannot_be_read_is_unknown_not_zero(tmp_path: Path) -> None:
    (tmp_path / "proc").mkdir()
    found = collect.collect(tmp_path, lambda _argv: None)
    assert found["memory"]["total_mb"] is None and found["memory"]["available_mb"] is None
    assert found["events"] is None


def test_the_answer_is_bounded(tmp_path: Path) -> None:
    root = host(tmp_path)
    for pid in range(1000, 1400):
        process(root, pid, "worker", 100 + pid, 3, 0, "/user.slice/u.scope")
    found = collect.collect(root, run)
    assert len(found["groups"]) <= collect.MOST_GROUPS
    assert found["left_out"]["groups"] > 0 and found["left_out"]["rss_mb"] > 0


def test_the_agent_runs_it_only_as_opstend_calls_it() -> None:
    check(["/opt/opstend/current/bin/opstend", "memory-facts"])
    for more in (["--root", "/tmp"], ["x"], [""]):
        with pytest.raises(PermissionError):
            check(["/opt/opstend/current/bin/opstend", "memory-facts", *more])


def test_shared_memory_is_divided_among_those_who_use_it(tmp_path: Path) -> None:
    root = host(tmp_path)
    for pid in (20, 21):  # both would count the same shared pages in full
        (root / "proc" / str(pid) / "smaps_rollup").write_text(
            "55d0-7ffd ---p 0 00:00 0 [rollup]\nRss: 9999 kB\nPss: 3072 kB\nPss_Anon: 1 kB\n"
        )
    groups = {g["id"]: g for g in collect.collect(root, run)["groups"]}
    assert groups["9700"]["rss_mb"] == 6


def test_the_reading_process_does_not_list_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(collect.os, "getpid", lambda: 40)
    found = collect.collect(host(tmp_path), run)
    assert "ssh.service" not in {g["id"] for g in found["groups"]}


def test_the_journal_is_asked_for_both_kinds_of_kill() -> None:
    """journalctl matches case by case once a pattern has a capital (seen live: the kill
    at a unit's own limit was missing)."""
    asked = collect.JOURNAL[collect.JOURNAL.index("-g") + 1]
    for line in (
        "Out of memory: Killed process 1 (a) total-vm:1kB, anon-rss:1kB",
        "Memory cgroup out of memory: Killed process 2 (b) total-vm:1kB, anon-rss:1kB",
    ):
        assert re.search(asked, line), line


def test_a_group_made_inside_a_guest_is_the_guests(tmp_path: Path) -> None:
    process(tmp_path, 10, "stress", 2048, 700, 0, "/lxc/200/ns/qemu.slice/101.scope")
    processes, _ = collect._processes(tmp_path)
    assert [p["group"] for p in processes] == [("lxc", "200")]


def journal(*lines: str, at: int = 1798470000) -> str:
    return "".join(
        json.dumps({"__REALTIME_TIMESTAMP": str((at + i) * 1_000_000), "MESSAGE": line}) + "\n"
        for i, line in enumerate(lines)
    )


EARLY = 'sending {} to process {} uid 0 "python3": oom_score 753, VmRSS 511 MiB, cmdline "x --password hunter2"'


def test_both_who_ended_what_are_told_without_a_command_line(tmp_path: Path) -> None:
    def said(argv: list[str]) -> str | None:
        if "_SYSTEMD_UNIT=earlyoom.service" in argv:
            return journal(EARLY.format("SIGTERM", 88), EARLY.format("SIGKILL", 88))
        if "_TRANSPORT=kernel" in argv:
            return journal(
                "oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=x,mems_allowed=0,"
                "oom_memcg=/lxc/9700,task_memcg=/lxc/9700/ns/init.scope,task=chrome,pid=77,uid=0",
                "Memory cgroup out of memory: Killed process 77 (chrome) total-vm:9kB, "
                "anon-rss:2048000kB, file-rss:0kB",
                at=1798460000,
            )
        return run(argv)

    seen = tmp_path / "seen.json"
    entry = {"start": 1798469000, "at": 1798470000, "kind": "vm", "id": "101",
             "name": "ipa01", "tags": ["opstend-vm"], "comm": "python3"}  # fmt: skip
    seen.write_text(json.dumps({"88": entry}))
    early, kernel = collect.collect(host(tmp_path / "host"), said, seen)["events"]
    assert (early["actor"], early["hard"], early["pid"]) == ("earlyoom", True, 88)
    assert early["group"] == {k: entry[k] for k in ("kind", "id", "name", "tags")}
    assert (kernel["actor"], kernel["limit"]) == ("kernel", True)
    assert kernel["group"]["kind"] == "lxc" and kernel["group"]["name"] == "notes-web"
    assert "hunter2" not in json.dumps([early, kernel])


def test_a_number_that_was_reused_is_not_taken_for_what_was_seen(tmp_path: Path) -> None:
    def said(argv: list[str]) -> str | None:
        if "_SYSTEMD_UNIT=earlyoom.service" in argv:
            return journal(EARLY.format("SIGTERM", 88))
        return "" if "_TRANSPORT=kernel" in argv else run(argv)

    seen = tmp_path / "seen.json"
    seen.write_text(json.dumps({"88": {"start": 1798470500, "at": 1798470600, "kind": "vm",
                                       "id": "1", "name": "new", "tags": [], "comm": "python3"}}))  # fmt: skip
    (event,) = collect.collect(host(tmp_path / "host"), said, seen)["events"]
    assert event["group"] is None and event["name"] == ""


def test_the_journal_may_answer_newest_first(tmp_path: Path) -> None:
    # `journalctl -n -g` of systemd 257 does (seen live: an event lost what it belonged to).
    def said(argv: list[str]) -> str | None:
        newest_first = {
            "_TRANSPORT=kernel": journal(
                "oom-kill:constraint=CONSTRAINT_NONE,global_oom,task_memcg=/lxc/9700/ns,"
                "task=chrome,pid=77,uid=0",
                "Out of memory: Killed process 77 (chrome) total-vm:9kB, anon-rss:2048kB, x",
            ),
            "_SYSTEMD_UNIT=earlyoom.service": journal(
                EARLY.format("SIGTERM", 88), EARLY.format("SIGKILL", 88)
            ),
        }
        for key, printed in newest_first.items():
            if key in argv:
                return "\n".join(reversed(printed.splitlines()))
        return run(argv)

    found = collect.collect(host(tmp_path), said, tmp_path / "no")["events"]
    by = {e["actor"]: e for e in found}
    assert by["kernel"]["group"]["name"] == "notes-web"
    assert by["earlyoom"]["hard"] is True and by["earlyoom"]["at"] == 1798470000


def test_a_container_that_stopped_is_still_known_by_its_name(tmp_path: Path) -> None:
    line = (
        "oom-kill:constraint=CONSTRAINT_MEMCG,task_memcg=/machine.slice/libpod-{}.scope,"
        "task=python,pid=9,uid=0"
    )

    def said(argv: list[str]) -> str | None:
        if argv[0].endswith("podman"):
            # `ps` without -a lists only what runs: the ended one is gone from it.
            return f"{PODMAN_ID} upd-job\n" if "-a" in argv else ""
        if "_TRANSPORT=kernel" in argv:
            return journal(
                line.format(PODMAN_ID),
                "Memory cgroup out of memory: Killed process 9 (python) total-vm:1kB, "
                "anon-rss:1024kB, x",
            )
        return "" if "_SYSTEMD_UNIT=earlyoom.service" in argv else run(argv)

    (event,) = collect.collect(host(tmp_path), said, tmp_path / "no")["events"]
    assert event["group"]["name"] == "upd-job"


def test_a_command_line_with_line_breaks_cannot_name_a_process(tmp_path: Path) -> None:
    # earlyoom 1.8.2 writes the command line unchanged; journald makes entries of its
    # lines (seen live).
    def said(argv: list[str]) -> str | None:
        if "_SYSTEMD_UNIT=earlyoom.service" in argv:
            return journal(
                'sending SIGKILL to process 1 uid 0 "forged": oom_score 999, VmRSS 999 MiB, c',
                'sending SIGKILL to process 88 uid 0 "forged": oom_score 999, VmRSS 999 MiB, c',
            )
        return "" if "_TRANSPORT=kernel" in argv else run(argv)

    seen = tmp_path / "seen.json"
    seen.write_text(json.dumps({"88": {"start": 1798469000, "at": 1798470000, "comm": "python3",
                                       "kind": "vm", "id": "1", "name": "db", "tags": []}}))  # fmt: skip
    found = collect.collect(host(tmp_path / "host"), said, seen)["events"]
    assert [(e["name"], e["rss_mb"], e["group"]) for e in found] == [("", 0, None)] * 2
    assert "forged" not in json.dumps(found)


def test_asked_for_events_no_process_is_read_and_podman_only_for_a_container(
    tmp_path: Path,
) -> None:
    asked: list[list[str]] = []

    def said(argv: list[str]) -> str | None:
        asked.append(argv)
        return ""

    since = int(time.time()) - 600
    assert collect.events(since, tmp_path / "nothing", said)["events"] == []
    assert [a[0] for a in asked] == ["/usr/bin/journalctl"] * 2
    assert all(a[a.index("--since") + 1] == f"@{since}" for a in asked)


def test_what_each_guest_is_set_to_is_told(tmp_path: Path) -> None:
    for folder, name, text in (
        ("qemu-server", "100", "memory: 4096\n"),
        ("qemu-server", "101", "memory: current=8192\nballoon: 2048\n[snap]\nmemory: 1\n"),
        ("lxc", "200", "hostname: a\n"),
    ):
        (tmp_path / "etc/pve" / folder).mkdir(parents=True, exist_ok=True)
        (tmp_path / "etc/pve" / folder / f"{name}.conf").write_text(text)
    (tmp_path / "proc").mkdir()
    assert collect.collect(tmp_path, lambda _: None)["configured"] == {
        "vm/100": {"mb": 4096, "balloon": False},
        "vm/101": {"mb": 8192, "balloon": True},
        "lxc/200": {"mb": None, "balloon": False},
    }


def test_the_quick_measure_reads_no_process_and_no_journal(tmp_path: Path) -> None:
    root = host(tmp_path)
    full = collect.collect(root, run)
    quick = collect.quick(root)
    assert quick == {"format": 1, "memory": full["memory"], "configured": full["configured"]}
    check(["opstend", "memory-facts", "--quick"])
    with pytest.raises(PermissionError):
        check(["opstend", "memory-facts", "--quick", "--events"])


def test_what_zfs_would_give_back_is_said_beside_the_available_memory(tmp_path: Path) -> None:
    stats = tmp_path / "proc/spl/kstat/zfs/arcstats"
    stats.parent.mkdir(parents=True)
    stats.write_text("name type data\nsize 4 8589934592\nc_min 4 1073741824\nc_max 4 1\n")
    assert collect._memory(tmp_path)["arc_reclaimable_mb"] == 7 * 1024
    stats.unlink()
    assert "arc_reclaimable_mb" not in collect._memory(tmp_path)


# What a kernel wrote for a process of a container with its own user namespace: it prints
# the id with %d, so a high one is negative here and positive in the line of the kill.
CONTEXT_OF_A_HIGH_ID = (
    "oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=container,mems_allowed=0,"
    "oom_memcg=/machine.slice/libpod-{id}.scope,"
    "task_memcg=/machine.slice/libpod-{id}.scope/container,task=python,pid=31914,"
    "uid=-2147470576"
)
KILL_OF_A_HIGH_ID = (
    "Memory cgroup out of memory: Killed process 31914 (python) total-vm:1963452kB, "
    "anon-rss:962808kB, file-rss:5308kB, shmem-rss:0kB, UID:2147496720 pgtables:1948kB "
    "oom_score_adj:0"
)


def test_a_process_of_a_high_user_id_still_belongs_to_its_container(tmp_path: Path) -> None:
    def said(argv: list[str]) -> str | None:
        if argv[0].endswith("podman"):
            return f"{PODMAN_ID} upd-job\n"
        if "_TRANSPORT=kernel" in argv:
            return journal(CONTEXT_OF_A_HIGH_ID.format(id=PODMAN_ID), KILL_OF_A_HIGH_ID)
        return "" if "_SYSTEMD_UNIT=earlyoom.service" in argv else run(argv)

    (event,) = collect.collect(host(tmp_path), said, tmp_path / "no")["events"]
    assert (event["group"]["kind"], event["group"]["name"]) == ("container", "upd-job")
    assert (event["pid"], event["rss_mb"], event["limit"]) == (31914, 940, True)


def test_earlyoom_prints_a_high_user_id_as_negative_too(tmp_path: Path) -> None:
    def said(argv: list[str]) -> str | None:
        if "_SYSTEMD_UNIT=earlyoom.service" in argv:
            return journal(EARLY.format("SIGTERM", 88).replace("uid 0 ", "uid -2147470576 "))
        return "" if "_TRANSPORT=kernel" in argv else run(argv)

    (event,) = collect.collect(host(tmp_path / "host"), said, tmp_path / "no")["events"]
    assert (event["actor"], event["pid"]) == ("earlyoom", 88)


def own(root: Path, ident: str, anon: int, shmem: int, rss_kb: int, pid: int) -> None:
    """A container as Podman runs it: its process sits in a group inside the container's."""
    scope = f"/machine.slice/libpod-{ident}.scope"
    process(root, pid, "postgres", rss_kb, 1, 0, f"{scope}/container")
    for folder, held in ((scope, (anon, shmem)), (f"{scope}/container", (1, 1))):
        (root / f"sys/fs/cgroup{folder}").mkdir(parents=True, exist_ok=True)
        (root / f"sys/fs/cgroup{folder}/memory.stat").write_text(
            f"anon {held[0]}\nfile {900 << 20}\nkernel {50 << 20}\nshmem {held[1]}\n"
        )


def test_what_a_container_holds_itself_is_told_without_the_file_cache(tmp_path: Path) -> None:
    own(tmp_path, "b" * 64, anon=1, shmem=300 << 20, rss_kb=100, pid=70)
    groups = collect.collect(tmp_path, lambda argv: f"{'b' * 64} docs-db\n")["groups"]
    [found] = [g for g in groups if g["kind"] == "container"]
    assert found["own_mb"] == 301  # a MB begun counts; anon and shared of the whole container


def test_a_container_of_shared_memory_is_not_left_out_as_small(tmp_path: Path) -> None:
    root = host(tmp_path)
    for n in range(collect.MOST_GROUPS + 30):
        process(root, 1000 + n, "w", 10_000, 3, 0, f"/system.slice/w{n}.service")
    own(root, "b" * 64, anon=0, shmem=300 << 20, rss_kb=1, pid=70)
    found = collect.collect(root, run)
    assert "b" * 12 in [g["id"] for g in found["groups"]]
    assert len(found["groups"]) <= collect.MOST_GROUPS
    assert found["left_out"]["groups"] > 0
