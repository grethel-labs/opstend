"""Switching over and back, interrupted at every step: exactly one of the two acts."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest

from opstend.memory_guard import apply, rank, takeover, takeover_apply
from test_memory_takeover import host

OWN = rank.OWN_TIMER
THEIRS = "priorities.timer"
GUEST = "proc/11/oom_score_adj"  # their script gives this one 300, OpsTend's settings 400
CONFIG = {
    "format": 1,
    "tags": [],
    "names": {},
    "prefixes": [],
    "services": [["opstend", -949]],
    "guests": {"vm/104": 400},
    "kept": [],
}


class Crash(BaseException):
    """The power goes, or the program is killed."""


class Machine:
    def __init__(self, root: Path) -> None:
        self.root = host(root)
        self.on = {THEIRS}
        self.left = 10_000  # steps until the crash
        self.fails: str = ""
        self.values = 300  # what their script writes

    def step(self) -> None:
        self.left -= 1
        if self.left < 0:
            raise Crash

    def adj(self) -> int:
        return int((self.root / GUEST).read_text())

    def set(self, value: int) -> None:
        (self.root / GUEST).write_text(f"{value}\n")

    def run(self, argv: list[str]) -> str | None:
        self.step()
        if argv[0].endswith("python3"):
            if argv[-1] == "rank":
                self.ranker()
            return None if self.fails == argv[-1] else ""
        if argv[0].endswith("podman"):
            return ""
        verb, name = argv[1], argv[-1]
        if verb == self.fails:
            return None
        if self.fails == "service" and verb == "start" and name.endswith(".service"):
            return None
        if verb in ("is-active", "is-enabled"):
            return "yes\n" if name in self.on else None
        if verb == "show":
            return "inactive\n"
        if verb == "disable":
            self.on.discard(name)
        if verb == "enable" or (verb == "start" and name.endswith(".timer")):
            self.on.add(name)
        if verb == "start" and name.endswith(".service"):
            self.set(self.values)  # their script
        return ""

    def write(self, path: Path, text: str) -> None:
        self.step()
        apply._write(path, text)

    def ranker(self) -> None:
        config = self.root / apply.CONFIG
        if config.is_file():
            before = self.root / takeover_apply.BEFORE
            with rank._alone(before):
                rank.cycle(
                    json.loads(config.read_text()), before,
                    self.root / takeover_apply.STATE, self.root, self.run, 10**10,
                )  # fmt: skip

    def sum(self) -> str:
        found = takeover.look(self.root, ["/etc/systemd/system/priorities.service"])
        return str(found["sum"])

    def on_(self, request: dict[str, Any] | None = None) -> dict[str, Any]:
        return takeover_apply.on(
            self.root, self.run, request or {"sum": self.sum()}, json.dumps(CONFIG),
            {apply.RANKER: "ranker", **apply.FILES}, self.write,
            lambda: apply._remove(self.root),
        )  # fmt: skip

    def off(self, even_without: bool = False) -> dict[str, Any]:
        return takeover_apply.off(
            self.root, self.run, even_without, lambda: apply._remove(self.root)
        )

    def who(self) -> list[str]:
        """Who still writes, once both timers had their turns."""
        self.left, self.fails = 10_000, ""
        for _ in range(3):
            if OWN in self.on:
                self.ranker()
        acting = ["theirs"] if THEIRS in self.on else []
        self.set(0)
        if OWN in self.on:
            self.ranker()
            if self.adj() == 400:
                acting.append("ours")
        return acting


def test_switching_over_and_back(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    before = (machine.root / "etc/priorities.conf").read_bytes()
    assert machine.on_() == {"refused": ""}
    assert machine.on == {OWN} and machine.adj() == 400 and machine.who() == ["ours"]
    assert (machine.root / takeover_apply.BACKUP / "etc/priorities.conf").read_bytes() == before
    assert machine.off() == {"refused": ""}
    assert machine.on == {THEIRS} and machine.adj() == 300
    assert (machine.root / "etc/priorities.conf").read_bytes() == before
    assert not (machine.root / takeover_apply.STATE).exists()
    assert not (machine.root / apply.CONFIG).exists()


@pytest.mark.parametrize("steps", range(40))
def test_interrupted_while_switching_over(tmp_path: Path, steps: int) -> None:
    machine = Machine(tmp_path)
    request = {"sum": machine.sum()}
    machine.left = steps
    with contextlib.suppress(Crash):
        machine.on_(request)
    assert len(machine.who()) == 1, machine.on


@pytest.mark.parametrize("steps", range(30))
def test_interrupted_while_switching_back(tmp_path: Path, steps: int) -> None:
    machine = Machine(tmp_path)
    machine.on_()
    machine.left = steps
    with contextlib.suppress(Crash):
        machine.off()
    assert machine.who() in (["ours"], ["theirs"]), machine.on


def test_a_setup_changed_since_the_preview_changes_nothing(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    request = {"sum": machine.sum()}
    (machine.root / "etc/priorities.conf").write_text("ADJ_OTHER_VM=500\n")
    assert machine.on_(request) == {"refused": "changed"}
    assert machine.on == {THEIRS} and not (machine.root / takeover_apply.STATE).exists()


@pytest.mark.parametrize("fails", ["check", "rank", "disable"])
def test_what_fails_while_switching_over_leaves_theirs(tmp_path: Path, fails: str) -> None:
    machine = Machine(tmp_path)
    request = {"sum": machine.sum()}
    machine.fails = fails
    assert machine.on_(request)["refused"] == "failed"
    assert machine.who() == ["theirs"]


def test_with_their_files_gone_it_refuses_unless_told_to(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.on_()
    (machine.root / "usr/local/sbin/priorities").unlink()
    assert machine.off() == {"refused": "gone"} and machine.on == {OWN}
    assert machine.off(even_without=True)["refused"] == "" and OWN not in machine.on


def test_their_files_changed_since_are_switched_on_all_the_same(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.on_()
    (machine.root / "etc/priorities.conf").write_text("changed by a package\n")
    assert machine.off() == {"refused": ""} and machine.on == {THEIRS}


def test_a_value_their_script_also_wants_is_not_taken_back(tmp_path: Path) -> None:
    # Seen live: at the switch a process was new (0), ours and theirs want the same, and
    # the way back ended with 0.
    machine = Machine(tmp_path)
    machine.set(0)
    machine.values = 400
    machine.on_()
    assert machine.off() == {"refused": ""} and machine.adj() == 400


def test_their_service_failing_on_the_way_back_leaves_ours_at_work(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.on_()
    machine.fails = "service"
    assert machine.off() == {"refused": "theirs"}
    assert machine.on == {OWN}
    machine.set(0)
    machine.ranker()
    assert machine.adj() == 400
    assert takeover_apply.standing(machine.root) == {
        "gone": False, "phase": "ours", "returned": False, "failed": False,
    }  # fmt: skip
    machine.fails = ""
    assert machine.off() == {"refused": ""} and machine.on == {THEIRS}


def test_after_our_ranker_failed_the_way_back_stays_open(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.on_()
    (machine.root / takeover_apply.RESCUED).write_text("")
    machine.fails = "service"
    assert machine.off() == {"refused": "neither"}
    assert (takeover_apply.standing(machine.root) or {})["phase"] == "restoring"
    assert THEIRS in machine.on


def test_a_switch_that_fails_with_their_service_failing_says_so(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    request = {"sum": machine.sum()}

    def run(argv: list[str]) -> str | None:
        if argv[-1] == "rank" or (argv[1:2] == ["start"] and argv[-1].endswith(".service")):
            return None
        return machine.run(argv)

    answer = takeover_apply.on(
        machine.root, run, request, json.dumps(CONFIG), {apply.RANKER: "ranker", **apply.FILES},
        machine.write, lambda: apply._remove(machine.root),
    )  # fmt: skip
    assert answer == {"refused": "neither"}
