"""The ranker while a hand-made order is taken over: exactly one of the two writes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from opstend.memory_guard import rank
from test_memory_rank import CONFIG, adj, host, process

THEIRS = [{"name": "prio.timer", "service": "prio.service", "enabled": True, "active": True}]


class Systemd:
    """Answers as `systemctl` would, for their timer."""

    def __init__(self, on: bool = True, refuses: str = "") -> None:
        self.on, self.enabled, self.refuses = on, on, refuses
        self.asked: list[list[str]] = []

    def __call__(self, argv: list[str]) -> str | None:
        if argv[0].endswith("podman"):
            return ""
        verb = argv[1]
        self.asked.append(argv[1:])
        if verb == self.refuses:
            return None
        if "prio.timer" not in argv:
            return "inactive\n" if verb == "show" else ""
        if verb == "is-active":
            return "active\n" if self.on else None
        if verb == "is-enabled":
            return "enabled\n" if self.enabled else None
        if verb == "disable":
            self.on = self.enabled = False
        if verb == "enable":
            self.enabled = True
        if verb in ("start", "enable") and (verb == "start" or "--now" in argv):
            self.on = True
        return ""


def state(path: Path, phase: str, **more: Any) -> None:
    path.write_text(json.dumps({"phase": phase, "since": 1000, "timers": THEIRS, **more}))


def run(tmp_path: Path, systemd: Systemd, now: int = 1100, config: Any = CONFIG) -> Path:
    root = tmp_path / "host"
    if not root.exists():
        host(root)
    rank.cycle(config, tmp_path / "before.json", tmp_path / "state", root, systemd, now)
    return root


def read(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "state").read_text())


def test_without_a_takeover_it_ranks_as_before(tmp_path: Path) -> None:
    root = run(tmp_path, Systemd())
    assert adj(root, 10) == -900


@pytest.mark.parametrize("content", ['{"phase": "preparing"', '{"phase": "later"}', "[1]"])
def test_a_state_it_cannot_read_stops_both_its_writing_and_its_switching_off(
    tmp_path: Path, content: str
) -> None:
    (tmp_path / "state").write_text(content)
    systemd = Systemd()
    with pytest.raises(rank.Unknown):
        run(tmp_path, systemd)
    assert adj(tmp_path / "host", 10) == 0 and systemd.on


def test_while_preparing_it_writes_nothing_and_gives_up_after_an_hour(tmp_path: Path) -> None:
    state(tmp_path / "state", "preparing")
    systemd = Systemd()
    root = run(tmp_path, systemd)
    assert adj(root, 10) == 0 and systemd.on and not systemd.asked
    run(tmp_path, systemd, now=1000 + rank.PREPARING_FOR + 1)
    assert ["disable", "--now", "opstend-memory-rank.timer"] in systemd.asked and systemd.on


def test_after_the_switch_it_stops_theirs_first_and_then_writes(tmp_path: Path) -> None:
    state(tmp_path / "state", "ours")
    systemd = Systemd()
    root = run(tmp_path, systemd)
    assert not systemd.on and not systemd.enabled and adj(root, 10) == -900
    assert read(tmp_path)["taken"] is True


def test_it_writes_nothing_while_theirs_cannot_be_stopped(tmp_path: Path) -> None:
    state(tmp_path / "state", "ours")
    systemd = Systemd(refuses="disable")
    root = run(tmp_path, systemd)
    assert adj(root, 10) == 0 and systemd.on and read(tmp_path)["phase"] == "ours"


def test_a_write_that_fails_right_after_brings_theirs_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state(tmp_path / "state", "ours")
    monkeypatch.setattr(rank, "_write", lambda *_: False)
    systemd = Systemd()
    run(tmp_path, systemd)
    assert systemd.on and systemd.enabled
    assert read(tmp_path)["phase"] == "restoring" and read(tmp_path)["failed"] is True


def test_a_ranker_that_crashes_right_after_brings_theirs_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state(tmp_path / "state", "ours")

    def crash(*_: object) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(rank, "_rank", crash)
    systemd = Systemd()
    with pytest.raises(RuntimeError):
        run(tmp_path, systemd)
    assert systemd.on and read(tmp_path)["phase"] == "restoring"


def test_theirs_switched_on_again_by_hand_is_not_fought(tmp_path: Path) -> None:
    state(tmp_path / "state", "ours", taken=True)
    systemd = Systemd()
    root = run(tmp_path, systemd)
    assert systemd.on and adj(root, 10) == 0 and read(tmp_path)["returned"] is True
    systemd.asked.clear()
    run(tmp_path, systemd)
    assert not systemd.asked and adj(root, 10) == 0


def test_while_restoring_it_only_sees_that_theirs_is_as_it_was(tmp_path: Path) -> None:
    state(tmp_path / "state", "restoring")
    systemd = Systemd(on=False)
    root = run(tmp_path, systemd)
    assert systemd.on and systemd.enabled and adj(root, 10) == 0


def test_what_is_kept_and_what_is_said_per_guest_wins(tmp_path: Path) -> None:
    root = host(tmp_path / "host")
    for pid, comm in ((30, "tool-shell"), (31, "python3")):
        process(root, pid, 0, "/system.slice/ai.slice/ai@a.service")
        (root / f"proc/{pid}/comm").write_text(comm + "\n")
    config = {
        **CONFIG,
        "guests": {"vm/104": 400},
        "kept": [
            {
                "path": "/system.slice/ai.slice/ai@a.service",
                "adj": 700,
                "except": {"tool-shell": 200},
            }
        ],
    }
    run(tmp_path, Systemd(), config=config)
    assert [adj(root, p) for p in (11, 30, 31)] == [400, 200, 700]


def test_a_kept_value_is_for_that_path_of_the_host_only(tmp_path: Path) -> None:
    root = host(tmp_path / "host")
    ai = "/system.slice/ai.slice/ai@a.service"
    session = "/user.slice/user-0.slice/session-7.scope"
    elsewhere = [
        f"/lxc/104{ai}",
        f"/machine.slice/libpod-{'a' * 64}.scope{ai}",
        "/user.slice/user-1000.slice/user@1000.service/app.slice/ai@a.service",
        "/user.slice/user-1000.slice/session-7.scope",
        f"{session}/inner",
    ]
    for pid, cgroup in enumerate([session, *elsewhere], 30):
        process(root, pid, 0, cgroup)
    kept = [
        {"path": ai, "adj": 700, "except": {}},
        {"path": "/user.slice/user-0.slice/session-*.scope", "adj": 500, "except": {}},
        {"path": f"/lxc/104{ai}", "adj": 700, "except": {}},  # never, also if it is said
    ]
    run(tmp_path, Systemd(), config={**CONFIG, "kept": kept})
    assert adj(root, 30) == 500
    assert [p for p in range(31, 36) if adj(root, p) in (500, 700)] == []


def test_taking_back_leaves_what_someone_wrote_since(tmp_path: Path) -> None:
    root = run(tmp_path, Systemd())
    before = rank.values(root)
    (root / "proc/10/oom_score_adj").write_text("-800\n")  # their script, run again
    rank.restore(tmp_path / "before.json", root, unchanged_from=before)
    assert adj(root, 10) == -800 and adj(root, 12) == 0
