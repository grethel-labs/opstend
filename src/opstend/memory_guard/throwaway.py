"""One ceiling for what OpsTend starts and throws away again: builds, checks of images and
trial copies (#568).

Their containers are started inside one systemd slice. The job of the memory guard writes
the slice its ceiling; above it the kernel ends something inside the slice and nothing else.
Without a ceiling, on an agent of an earlier version and for what needs more than half of it,
a container starts as it always did.
"""

from __future__ import annotations

from typing import Any

SLICE = "opstend-throwaway.slice"
FLAG = f"--cgroup-parent={SLICE}"
# Where the containers of the slice are (systemd: `a-b.slice` lies inside `a.slice`).
CGROUP = f"/opstend.slice/{SLICE}"
MOST_MB = 2**31
STARTS = ("run", "create", "build")


def default_mb(total_mb: int) -> int:
    """A quarter of the memory, at least 8 GB, on a small machine at most half."""
    return max(total_mb // 4, min(8192, total_mb // 2))


def command(argv: list[str]) -> list[str] | None:
    """`argv` with the container inside the slice; None where it starts none."""
    at = 3 if argv[1:2] == ["--module"] else 1
    if len(argv) <= at or argv[0] != "podman" or argv[at] not in STARTS:
        return None
    return [*argv[: at + 1], FLAG, *argv[at + 1 :]]


class _Grouped:
    def __init__(self, runner: Any) -> None:
        self._runner = runner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._runner, name)

    async def run(self, argv: list[str], **kwargs: Any) -> Any:
        if (inside := command(argv)) is not None:
            try:
                return await self._runner.run(inside, **kwargs)
            except PermissionError:  # an agent of an earlier version: nothing was started
                pass
        return await self._runner.run(argv, **kwargs)


def ceiling_of(runner: Any) -> int:
    """The ceiling on the runner's host in MB, 0 where there is none (`job.keep`)."""
    value = getattr(runner, "ceiling_mb", 0)
    return value if type(value) is int else 0


def grouped(runner: Any, need_mb: int = 0) -> Any:
    """The runner for throwaway work that needs `need_mb`."""
    ceiling = ceiling_of(runner)
    if not ceiling or need_mb > ceiling // 2:
        return runner
    return _Grouped(runner)
