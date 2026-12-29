"""`opstend memory-guard-apply`: what it writes on a host, on a made-up root."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from opstend.memory_guard import apply, inspect, rank

CONFIG = {
    "format": 1,
    "tags": [["opstend-directory", -900]],
    "names": {},
    "prefixes": [["upd-", 800]],
    "services": [["opstend", -950]],
}


def host(root: Path) -> Path:
    for folder in ("etc/systemd/system", "run/systemd/system", "proc"):
        (root / folder).mkdir(parents=True)
    return root


class Commands:
    def __init__(self) -> None:
        self.ran: list[list[str]] = []

    def __call__(self, argv: list[str]) -> str | None:
        self.ran.append(argv)
        return ""


def on(root: Path, run: Commands, config: dict[str, Any] = CONFIG) -> dict[str, Any]:
    return apply.apply({"on": True, "config": config}, root, run)


def follow(classes: dict[str, Any]) -> dict[str, Any]:
    return {"on": True, "config": None, "classes": classes}


def files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def test_switching_on_writes_its_own_files_and_starts_the_timer_last(tmp_path: Path) -> None:
    root, run = host(tmp_path), Commands()
    assert on(root, run)["refused"] == ""
    assert files(root) == [
        "etc/opstend/memory-guard.json",
        "etc/systemd/system/opstend-agent.service.d/50-memory-guard.conf",
        "etc/systemd/system/opstend-memory-rank.service",
        "etc/systemd/system/opstend-memory-rank.timer",
        "etc/systemd/system/opstend.service.d/50-memory-guard.conf",
        "usr/local/lib/opstend-memory-guard/rank.py",
    ]
    assert json.loads((root / "etc/opstend/memory-guard.json").read_text()) == CONFIG
    said = [" ".join(a) for a in run.ran]
    assert said[-1].endswith("rank.py rank")  # ranked once, after the timer is on
    assert any("enable --now opstend-memory-rank.timer" in s for s in said)
    # What it wrote is its own: it is not taken for a guard somebody made by hand.
    found = inspect.inspect(root)
    assert found["ours"] is True and found["writers"] == []


def test_switching_off_leaves_nothing_behind(tmp_path: Path) -> None:
    root, run = host(tmp_path), Commands()
    on(root, run)
    run.ran.clear()
    assert apply.apply({"on": False}, root, run)["refused"] == ""
    assert files(root) == []
    said = [" ".join(a) for a in run.ran]
    assert said[0].endswith("disable --now opstend-memory-rank.timer")
    assert said[1].endswith("rank.py restore")


@pytest.mark.parametrize(
    ("path", "text", "reason"),
    [
        ("etc/systemd/system/p.service", "[Service]\nOOMScoreAdjust=-900\n", "order"),
        ("etc/default/earlyoom", 'EARLYOOM_ARGS="-m 5,2"\n', "earlyoom"),
    ],
)
def test_a_host_with_a_guard_of_its_own_is_left_alone(
    tmp_path: Path, path: str, text: str, reason: str
) -> None:
    root, run = host(tmp_path), Commands()
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text)
    before = files(root)
    assert on(root, run)["refused"] == reason
    assert files(root) == before and run.ran == []


def test_the_package_s_own_earlyoom_settings_are_no_guard_of_one_s_own(tmp_path: Path) -> None:
    root = host(tmp_path)
    (root / "etc/default").mkdir()
    (root / "etc/default/earlyoom").write_text('EARLYOOM_ARGS="-r 3600"\n')
    assert on(root, Commands())["refused"] == ""


def test_a_host_without_systemd_is_refused(tmp_path: Path) -> None:
    (tmp_path / "proc").mkdir()
    assert on(tmp_path, Commands())["refused"] == "systemd"


@pytest.mark.parametrize(
    "bad",
    [
        {"format": 2},
        {"tags": [["x", -1001]]},
        {"tags": [["a b\n", 0]]},
        {"names": {"x": True}},
        {"prefixes": [["", 800]]},
        {"more": 1},
    ],
)
def test_settings_that_are_not_plain_are_refused(tmp_path: Path, bad: dict[str, Any]) -> None:
    root = host(tmp_path)
    with pytest.raises(ValueError):
        on(root, Commands(), {**CONFIG, **bad})
    assert files(root) == []


def test_the_classes_follow_without_anything_else_changing(tmp_path: Path) -> None:
    root, run = host(tmp_path), Commands()
    on(root, run, {**CONFIG, "services": [["opstend", -949]]})
    run.ran.clear()
    later = {**CONFIG, "services": [["opstend", -949]], "names": {"new-web": 400}}
    assert apply.apply(follow(later), root, run)["refused"] == ""
    assert json.loads((root / apply.CONFIG).read_text()) == later
    assert run.ran == []  # the ranker reads it with its next run


@pytest.mark.parametrize(
    "bad",
    [
        {"names": {"new-web": -899}, "tags": [["x", 5]]},  # not one of the fixed classes
        {"services": [["ssh", -949]]},  # which services are named does not change
    ],
)
def test_only_classes_change_that_way(tmp_path: Path, bad: dict[str, Any]) -> None:
    root = host(tmp_path)
    first = {**CONFIG, "services": [["opstend", -949]]}
    on(root, Commands(), first)
    with pytest.raises(ValueError):
        apply.apply(follow({**first, **bad}), root, Commands())
    assert json.loads((root / apply.CONFIG).read_text()) == first


def test_classes_are_not_written_where_the_order_is_off(tmp_path: Path) -> None:
    root = host(tmp_path)
    config = {**CONFIG, "services": [["opstend", -949]]}
    assert apply.apply(follow(config), root, Commands())["refused"] == "off"
    assert files(root) == []


@pytest.mark.parametrize("request_", [{}, {"on": "false"}, {"on": 0}, {"classes_": {}}])
def test_only_a_clear_no_switches_it_off(tmp_path: Path, request_: dict[str, Any]) -> None:
    root = host(tmp_path)
    on(root, Commands())
    with pytest.raises(ValueError):
        apply.apply(request_, root, Commands())
    assert apply.CONFIG in files(root)


def test_the_ranker_on_the_host_follows_opstend(tmp_path: Path) -> None:
    root, run = host(tmp_path), Commands()
    config = {**CONFIG, "services": [["opstend", -949]]}
    on(root, run, config)
    (root / apply.RANKER).write_text("an earlier one")
    answer = apply.apply(follow(config), root, run)
    assert (root / apply.RANKER).read_text() == Path(rank.__file__).read_text()
    assert answer["ranker"] == rank.own_sum()
