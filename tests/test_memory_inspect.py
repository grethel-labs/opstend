"""`opstend memory-guard-apply --inspect`: what already guards a host. It only reads."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from opstend.agent import check
from opstend.memory_guard import inspect


def write(root: Path, path: str, text: str) -> None:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)


def hand_made(root: Path) -> Path:
    write(root, "etc/default/earlyoom", '# x\nEARLYOOM_ARGS="-m 5,2 -s 100"\n')
    write(root, "etc/systemd/system/prios.timer", "[Timer]\nOnUnitActiveSec=60\n")
    write(
        root,
        "etc/systemd/system/prios.service",
        "[Service]\nExecStart=/usr/local/sbin/prios --password hunter2\n",
    )
    write(root, "usr/local/sbin/prios", "#!/bin/sh\necho -900 > /proc/$1/oom_score_adj\n")
    write(root, "etc/systemd/system/ai.slice", "[Slice]\nMemoryHigh=40G\nMemoryMax=48G\n")
    write(root, "etc/systemd/system/opstend.service", "[Service]\nOOMScoreAdjust=-950\n")
    write(root, "etc/systemd/system/db.service", "[Service]\nOOMScoreAdjust=-900\n")
    return root


def test_a_hand_made_guard_is_found(tmp_path: Path) -> None:
    found = inspect.inspect(hand_made(tmp_path))
    assert found["earlyoom"] == {"installed": False, "settings": "-m 5,2 -s 100"}
    assert found["writers"] == [
        "/etc/systemd/system/db.service",
        "/etc/systemd/system/prios.service",
    ]
    assert found["slices"] == [{"name": "ai.slice", "high": "40G", "max": "48G"}]
    assert "hunter2" not in json.dumps(found)


def test_a_host_with_nothing_of_its_own(tmp_path: Path) -> None:
    write(tmp_path, "usr/bin/earlyoom", "")
    found = inspect.inspect(tmp_path)
    assert found == {
        "format": 1,
        "systemd": False,
        "ours": False,
        "early": False,
        "earlyoom": {"installed": True, "settings": None},
        "other": [],
        "writers": [],
        "slices": [],
    }


def test_the_agent_runs_it_only_to_look() -> None:
    opstend = "/opt/opstend/current/bin/opstend"
    check([opstend, "memory-guard-apply", "--inspect"])
    check([opstend, "memory-guard-apply"])  # its input is checked by the command itself
    for more in (["--inspect", "x"], ["--apply"]):
        with pytest.raises(PermissionError):
            check([opstend, "memory-guard-apply", *more])
