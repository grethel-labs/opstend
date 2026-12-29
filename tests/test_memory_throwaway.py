"""One ceiling for what OpsTend itself starts and throws away again (#568)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from opstend.agent import check
from opstend.core.store import Store as Memory
from opstend.memory_guard import apply, collect, job, rank, throwaway
from opstend.security import isolated
from opstend.workloads import backups
from opstend.workloads.move import Side

FLAG = "--cgroup-parent=opstend-throwaway.slice"


@pytest.mark.parametrize(
    ("total", "ceiling"),
    [(4096, 2048), (8192, 4096), (16384, 8192), (32768, 8192), (65536, 16384), (131072, 32768)],
)
def test_the_ceiling_that_is_set_without_a_word(total: int, ceiling: int) -> None:
    assert throwaway.default_mb(total) == ceiling


class Recording:
    ceiling_mb = 8192

    def __init__(self, refuses: bool = False) -> None:
        self.asked: list[list[str]] = []
        self.refuses = refuses

    async def run(self, argv: list[str], **_: Any) -> Any:
        self.asked.append(argv)
        if self.refuses and FLAG in argv:
            raise PermissionError("podman run --cgroup-parent is not allowed through the agent")
        return SimpleNamespace(code=0, stdout="", stderr="")


@pytest.mark.parametrize(
    ("argv", "at"),
    [(["podman", "run", "--rm", "x"], 2), (["podman", "create", "x"], 2),
     (["podman", "build", "."], 2), (["podman", "--module", "opstend-nested.conf", "run", "x"], 4)],
)  # fmt: skip
def test_what_starts_a_container_starts_it_in_the_group(argv: list[str], at: int) -> None:
    runner = Recording()
    asyncio.run(throwaway.grouped(runner).run(argv))
    assert runner.asked == [[*argv[:at], FLAG, *argv[at:]]]


def test_every_other_command_is_as_it_was() -> None:
    runner = Recording()
    asyncio.run(throwaway.grouped(runner).run(["podman", "rm", "x"]))
    assert runner.asked == [["podman", "rm", "x"]]


def test_an_older_agent_starts_it_as_before() -> None:
    runner = Recording(refuses=True)
    asyncio.run(throwaway.grouped(runner).run(["podman", "run", "x"]))
    assert runner.asked == [["podman", "run", FLAG, "x"], ["podman", "run", "x"]]


@pytest.mark.parametrize(("ceiling", "need"), [(0, 0), (8192, 4097)])
def test_no_ceiling_and_what_is_large_stay_outside(ceiling: int, need: int) -> None:
    runner = Recording()
    runner.ceiling_mb = ceiling
    assert throwaway.grouped(runner, need) is runner


def host(root: Path, total_mb: int = 16384) -> Path:
    (root / "run/systemd/system").mkdir(parents=True)
    (root / "proc").mkdir()
    (root / "proc/meminfo").write_text(f"MemTotal: {total_mb * 1024} kB\n")
    return root


CONFIG = {"format": 1, "tags": [], "names": {}, "prefixes": [], "services": []}
SLICE = "etc/systemd/system/opstend-throwaway.slice"


def switched_on(root: Path, manager: str = "systemd", **more: Any) -> Any:
    def run(argv: list[str]) -> str | None:
        return f"{manager}\n" if argv[:2] == ["/usr/bin/podman", "info"] else ""

    return apply.apply({"on": True, "config": CONFIG, **more}, root=root, run=run)


@pytest.mark.parametrize(
    ("more", "mb"), [({}, 8192), ({"ceiling_mb": 3000}, 3000), ({"ceiling_mb": None}, 8192)]
)
def test_switching_on_writes_the_ceiling(tmp_path: Path, more: dict[str, Any], mb: int) -> None:
    assert switched_on(host(tmp_path), **more) == {"refused": "", "ceiling_mb": mb}
    written = (tmp_path / SLICE).read_text()
    assert f"MemoryMax={mb}M\n" in written and "MemorySwapMax=0\n" in written


@pytest.mark.parametrize(("manager", "more"), [("cgroupfs", {}), ("systemd", {"ceiling_mb": 0})])
def test_without_a_ceiling_nothing_of_it_stays(
    tmp_path: Path, manager: str, more: dict[str, Any]
) -> None:
    root = host(tmp_path)
    switched_on(root)
    assert switched_on(root, manager, **more) == {"refused": "", "ceiling_mb": 0}
    assert not (root / SLICE).exists()


@pytest.mark.parametrize("value", [-1, 1.5, "8", True, 2**40])
def test_a_ceiling_that_is_no_amount_is_refused(tmp_path: Path, value: object) -> None:
    with pytest.raises(ValueError):
        switched_on(host(tmp_path), ceiling_mb=value)


def test_switching_off_takes_the_ceiling_away(tmp_path: Path) -> None:
    root = host(tmp_path)
    switched_on(root)
    apply.apply({"on": False}, root=root, run=lambda _: "")
    assert not (root / SLICE).exists()


def test_a_container_in_the_group_is_still_a_container() -> None:
    ident = "a" * 64
    for parent in ("/machine.slice", "/opstend.slice/opstend-throwaway.slice"):
        assert rank._group(f"{parent}/libpod-{ident}.scope/container") == ("container", ident)
    # A container can make groups inside its own: the name counts from the start only.
    assert rank._group(f"/lxc/101/opstend.slice/opstend-throwaway.slice/libpod-{ident}.scope") == (
        "lxc",
        "101",
    )


def test_the_agent_lets_only_this_group_be_named() -> None:
    run = ["podman", "run", "--detach", "--cap-drop=ALL", "--userns=auto",
           "--security-opt=no-new-privileges"]  # fmt: skip
    check([*run, FLAG, "docker.io/library/nginx:1"])
    for other in ("system.slice", "opstend.slice", "/", ""):
        with pytest.raises(PermissionError):
            check([*run, f"--cgroup-parent={other}", "docker.io/library/nginx:1"])


def test_an_end_at_the_shared_ceiling_is_told_apart_from_a_container_s_own(tmp_path: Path) -> None:
    scope = f"{throwaway.CGROUP}/libpod-{'a' * 64}.scope/container"

    def ended(limit_of: str, pid: int) -> list[str]:
        return [
            "oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=x,mems_allowed=0,"
            f"oom_memcg={limit_of},task_memcg={scope},task=cc1,pid={pid},uid=0",
            f"Memory cgroup out of memory: Killed process {pid} (cc1) total-vm:9kB, "
            "anon-rss:2048kB, file-rss:0kB",
        ]

    printed = "".join(
        json.dumps({"__REALTIME_TIMESTAMP": str((1798470000 + i) * 1_000_000), "MESSAGE": line})
        + "\n"
        for i, line in enumerate([*ended(throwaway.CGROUP, 7), *ended(scope, 8)])
    )
    first, second = collect._kernel(printed, tmp_path, {})
    assert (first["limit"], first.get("ceiling")) == (True, True)
    assert (second["limit"], second.get("ceiling")) == (True, None)


def test_a_check_of_an_image_runs_in_the_group() -> None:
    runner = Recording()
    asyncio.run(isolated._scan_run(runner, lambda name: ["podman", "run", f"--name={name}", "x"]))
    assert runner.asked[0][:3] == ["podman", "run", FLAG]
    pinned = "docker.io/aquasec/trivy:1.2.3@sha256:" + "a" * 64
    real = isolated.scan_command(pinned, isolated.SBOM, image_id="b" * 64)
    check(throwaway.command(real) or [])


def copy_of(*memory_mb: int) -> Any:
    return SimpleNamespace(services=[SimpleNamespace(memory_mb=m) for m in memory_mb])


@pytest.mark.parametrize(
    ("memory", "free", "grouped", "said"),
    [((1024, 1024), 100_000, True, False), ((6000,), 100_000, False, False),
     ((6000,), 2000, False, True)],
)  # fmt: skip
def test_a_copy_that_needs_much_runs_outside_and_says_when_it_does_not_fit(
    memory: tuple[int, ...], free: int, grouped: bool, said: bool
) -> None:
    class Host(Recording):
        async def run(self, argv: list[str], **_: Any) -> Any:
            report = {"memory": {"available_mb": free}, "configured": {}}
            return SimpleNamespace(code=0, stdout=json.dumps(report))

    side = Side("linux:a", "a", "10.0.0.1", Host())
    told: list[str] = []

    async def say(what: str, _: float | None) -> None:
        told.append(what)

    used, note = asyncio.run(backups.throwaway_side(copy_of(*memory), side, say))
    assert (used.runner is not side.runner) == grouped
    assert bool(note) == said and told == ([note] if said else [])


def answering(sent: list[Any]) -> Any:
    async def run(_argv: list[str], **kwargs: Any) -> Any:
        sent.append(json.loads(kwargs["input_data"]))
        said = {"refused": "", "ceiling_mb": 6144, "ranker": rank.own_sum()}
        return SimpleNamespace(code=0, stdout=json.dumps(said))

    return SimpleNamespace(run=run)


@pytest.mark.parametrize(("chosen", "asked"), [(None, None), (-1, None), (0, 0), (6144, 6144)])
def test_the_job_sends_what_a_person_chose_and_keeps_what_the_host_has(
    chosen: int | None, asked: int | None
) -> None:
    sent: list[Any] = []
    ceiling = {} if chosen is None else {"ceiling_set": chosen}
    store = SimpleNamespace(list=lambda _kind: [])
    asyncio.run(job.switch(answering(sent), store, True, "pve", ceiling=ceiling))
    assert sent[0].get("ceiling_mb") == asked
    assert ceiling["ceiling_mb"] == 6144


@pytest.mark.parametrize("on", [True, False])
def test_every_leader_learns_the_ceiling_of_each_host(on: bool) -> None:
    store = Memory()
    doc = job.switched("linux:a", on, job.settings(store) if on else None,
                       ceiling={"ceiling_mb": 6144, "ceiling_set": 6144})["data"]  # fmt: skip
    store.put(job.SWITCHED, "linux:a", doc)
    runner = answering([])

    async def write(_: dict[str, Any]) -> None: ...

    asyncio.run(job.keep(store, {"linux:a": runner}, lambda *a, **k: None, write))
    assert throwaway.ceiling_of(runner) == (6144 if on else 0)


def test_what_already_runs_in_the_group_follows_the_ceiling(tmp_path: Path) -> None:
    # systemd 257 takes the new value and leaves the group of a running slice as it was.
    root = host(tmp_path)
    group = root / f"sys/fs/cgroup{throwaway.CGROUP}"
    group.mkdir(parents=True)

    def limits() -> tuple[str, str]:
        return (group / "memory.max").read_text(), (group / "memory.swap.max").read_text()

    switched_on(root, ceiling_mb=300)
    assert limits() == ("314572800", "0")
    switched_on(root, ceiling_mb=0)
    assert limits() == ("max", "max")
    switched_on(root, ceiling_mb=400)
    apply.apply({"on": False}, root=root, run=lambda _: "")
    assert limits() == ("max", "max")
