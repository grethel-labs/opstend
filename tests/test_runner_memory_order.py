"""A container OpsTend starts does not inherit the value OpsTend itself is kept with."""

from __future__ import annotations

from pathlib import Path

import pytest

from opstend.adapters import runner


def host(tmp_path: Path, own: int, order: bool = True) -> tuple[Path, Path]:
    proc = tmp_path / "proc"
    for name, value in (("self", own), ("42", own)):
        (proc / name).mkdir(parents=True)
        (proc / name / "oom_score_adj").write_text(f"{value}\n")
    marker = tmp_path / "memory-guard.json"
    if order:
        marker.write_text("{}")
    return marker, proc


@pytest.mark.parametrize(
    ("own", "order", "left"),
    [(-949, True, 0), (-949, False, -949), (0, True, 0), (300, True, 300)],
)
def test_only_with_the_order_on_and_only_a_kept_value_is_given_up(
    tmp_path: Path, own: int, order: bool, left: int
) -> None:
    marker, proc = host(tmp_path, own, order)
    runner._not_inherited(42, marker, proc)
    assert int((proc / "42/oom_score_adj").read_text()) == left
    assert int((proc / "self/oom_score_adj").read_text()) == own


@pytest.mark.parametrize(("program", "given_up"), [("podman", True), ("uname", False)])
async def test_the_runner_does_it_for_podman_only(
    monkeypatch: pytest.MonkeyPatch, program: str, given_up: bool
) -> None:
    seen: list[int] = []
    monkeypatch.setattr(runner, "_not_inherited", seen.append)
    monkeypatch.setattr(runner.shutil, "which", lambda _: None, raising=False)

    class Done:
        pid, returncode = 42, 0

        async def communicate(self, _: bytes | None) -> tuple[bytes, bytes]:
            return b"", b""

    async def spawn(*_: object, **__: object) -> Done:
        return Done()

    monkeypatch.setattr(runner.asyncio, "create_subprocess_exec", spawn)
    await runner.Runner().run([program, "--version"])
    assert seen == ([42] if given_up else [])
