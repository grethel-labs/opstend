"""The early guard (earlyoom): when it acts, what is written, and the way back."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from opstend import actions, i18n
from opstend.memory_guard import apply, early, inspect
from opstend.workloads import hostprep

ORDER = {"format": 1, "tags": [], "names": {}, "prefixes": [], "services": []}
GIB = 1024  # in MiB


def test_it_aims_at_the_designs_levels_of_the_whole_memory() -> None:
    # 128 GiB with little in use: the denominator is nearly all of it
    found = early.plan(128 * GIB, 100 * GIB, 26 * GIB, (1, 8, 2))
    assert (found["soft_pct"], found["hard_pct"]) == (5.1, 2.0)
    assert 6 * GIB <= found["soft_mb"] < 7 * GIB


def test_with_much_graphics_memory_the_percentages_rise_to_their_bounds() -> None:
    found = early.plan(128 * GIB, 8 * GIB, 20 * GIB, (1, 8, 2))
    assert (found["soft_pct"], found["hard_pct"]) == (10.0, 5.0)


def test_an_earlier_earlyoom_counts_against_the_whole_memory() -> None:
    found = early.plan(128 * GIB, 8 * GIB, 20 * GIB, (1, 7, 0))
    assert (found["soft_pct"], found["hard_pct"]) == (5.0, 2.0)


def test_on_a_small_machine_the_floor_is_capped_and_the_hard_level_stays_well_below() -> None:
    found = early.plan(4 * GIB, 2 * GIB, 1 * GIB, (1, 8, 2))
    assert (found["soft_pct"], found["hard_pct"]) == (10.0, 5.0)


class Host:
    """A made-up host: which units run, what was asked of it."""

    def __init__(self, root: Path, installed: bool = False, running: tuple[str, ...] = ()) -> None:
        self.root, self.running, self.ran = root, set(running), list[str]()
        self.enabled = set(running)
        self.started = ""  # a command line that is not the one of the drop-in
        for folder in ("etc/systemd/system", "run/systemd/system", "proc", "usr/bin"):
            (root / folder).mkdir(parents=True, exist_ok=True)
        (root / "proc/meminfo").write_text(
            "MemTotal: 8388608 kB\nMemAvailable: 6291456 kB\nAnonPages: 1048576 kB\n"
        )
        if installed:
            (root / "usr/bin/earlyoom").write_text("")

    def run(self, argv: list[str]) -> str | None:
        self.ran.append(" ".join(argv[1:]))
        if argv[-1] == "-v":
            return "earlyoom v1.8.2"
        verb, unit = argv[1], argv[-1]
        if verb == "show":
            return "77\n"
        if verb == "is-active":
            return "" if unit in self.running else None
        if verb == "is-enabled":
            return "" if unit in self.enabled else None
        if verb == "restart" and (self.root / early.DROP_IN).is_file():
            drop_in = self.root / early.DROP_IN
            line = drop_in.read_text().split("ExecStart=")[-1].split("\n")[0]
            (self.root / "proc/77").mkdir(exist_ok=True)
            started = self.started or "\0".join(line.split()) + "\0"
            (self.root / "proc/77/cmdline").write_text(started)
        if verb in ("enable", "restart"):
            (self.enabled if verb == "enable" else self.running).add(unit)
        if verb in ("disable", "stop"):
            (self.enabled if verb == "disable" else self.running).discard(unit)
        return ""

    def install(self, wanted: list[str]) -> str:
        # The package starts at once: our settings have to be there already.
        assert (self.root / early.DROP_IN).is_file()
        (self.root / "usr/bin/earlyoom").write_text("")
        self.ran.append("install " + wanted[0])
        return ""

    def order(self) -> None:
        apply.apply({"on": True, "config": ORDER}, self.root, lambda _: "")

    def early(
        self, on: bool = True, install: Any = None, levels: list[int] | None = None
    ) -> dict[str, Any]:
        request = {"on": True, "config": None, "early": on, "levels": levels}
        return apply.apply(request, self.root, self.run, install or self.install)


def test_it_is_installed_with_its_settings_written_first(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.order()
    found = host.early()
    assert found["refused"] == "" and found["soft_mb"] > found["hard_mb"] > 0
    drop_in = (tmp_path / early.DROP_IN).read_text()
    assert "ExecStart=\nExecStart=/usr/bin/earlyoom -r 3600 -m " in drop_in
    assert "-s 90,80" in drop_in and "OOMScoreAdjust=-900" in drop_in
    assert "earlyoom.service" in host.running and "earlyoom.service" in host.enabled


def test_switching_it_off_keeps_the_package_and_the_service_as_before(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.order()
    host.early()
    assert host.early(False)["refused"] == ""
    assert not (tmp_path / early.DROP_IN).exists() and not (tmp_path / early.STATE).exists()
    assert (tmp_path / "usr/bin/earlyoom").exists()
    assert not host.running and not host.enabled
    assert (tmp_path / apply.CONFIG).is_file()  # the order stays


def test_a_running_earlyoom_runs_on_after_it_as_before(tmp_path: Path) -> None:
    host = Host(tmp_path, installed=True, running=("earlyoom.service",))
    host.order()
    host.early()
    host.ran.clear()
    apply.apply({"on": False}, tmp_path, host.run)
    assert "earlyoom.service" in host.running and "earlyoom.service" in host.enabled
    assert host.ran.index("restart earlyoom.service") > host.ran.index("daemon-reload")


def test_it_is_refused_beside_another_guard_and_without_the_order(tmp_path: Path) -> None:
    host = Host(tmp_path, running=("systemd-oomd.service",))
    assert host.early()["refused"] == "off"
    host.order()
    assert host.early()["refused"] == "guard"
    assert not (tmp_path / early.DROP_IN).exists()


def test_a_machine_without_the_package_keeps_the_order_and_nothing_else(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.order()

    def fails(_: list[str]) -> str:
        raise hostprep.PackagePreparationError(hostprep.PackageFailure.INSTALL)

    assert host.early(install=fails)["refused"] == "package"
    assert not (tmp_path / early.DROP_IN).exists() and not (tmp_path / early.STATE).exists()
    assert (tmp_path / apply.CONFIG).is_file()


def test_the_version_is_read_where_earlyoom_prints_it(tmp_path: Path) -> None:
    # `earlyoom -v` writes to stderr.
    program = tmp_path / "earlyoom"
    program.write_text("#!/bin/sh\necho 'earlyoom v1.8.2' >&2\n")
    program.chmod(0o755)
    assert "v1.8.2" in (apply._run([str(program), "-v"]) or "")


def test_a_small_machine_is_told_its_levels_in_tenths(tmp_path: Path) -> None:
    # 4 GiB: both levels are far below 1 GB, and must not read as "1".
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc/meminfo").write_text(
        "MemTotal: 4015104 kB\nMemAvailable: 3145728 kB\nAnonPages: 262144 kB\n"
    )
    found = inspect._about(tmp_path)
    assert found is not None and (found["soft"], found["hard"]) == (0.3, 0.2)
    assert found["soft_mb"] > found["hard_mb"] > 100


def test_the_approved_levels_are_the_ones_that_are_set(tmp_path: Path) -> None:
    # Approved days later, with other memory in use: the same GB, not newly computed ones.
    host = Host(tmp_path, installed=True)
    host.order()
    assert host.early(levels=[600, 200])["refused"] == ""
    of = 6144 + 1024
    wanted = f"-m {round(600 * 100 / of, 1)},{round(200 * 100 / of, 1)} "
    assert wanted in (tmp_path / early.DROP_IN).read_text()


def test_levels_that_no_longer_fit_are_refused_and_nothing_changes(tmp_path: Path) -> None:
    host = Host(tmp_path, installed=True)
    host.order()
    assert host.early(levels=[2000, 1000])["refused"] == "changed"
    assert not (tmp_path / early.DROP_IN).exists() and not (tmp_path / early.STATE).exists()


def test_a_job_says_its_levels_in_the_readers_notation() -> None:
    step = {"host": "h", "on": True, "early": True, "soft_mb": 307, "hard_mb": 154}
    token = i18n.current.set("de")
    try:
        said = str(actions._memory_guard_text(step, "nuc"))
    finally:
        i18n.current.reset(token)
    assert "0,3 GB" in said and "0,2 GB" in said
    assert "0.3 GB" in str(actions._memory_guard_text(step, "nuc"))


@pytest.mark.parametrize(
    "path,text",
    [
        ("etc/systemd/system/earlyoom.service.d/override.conf", "[Service]\nExecStart=\n"
         "ExecStart=/usr/bin/earlyoom -r 60\n"),
        ("etc/systemd/system/earlyoom.service", "[Service]\nExecStart=/usr/bin/earlyoom\n"),
        ("etc/systemd/system.control/earlyoom.service.d/a.conf",
         "[Service]\nEnvironment=EARLYOOM_ARGS=-r\n"),
    ],
)  # fmt: skip
def test_an_own_unit_or_drop_in_is_somebodys_own_setup(
    tmp_path: Path, path: str, text: str
) -> None:
    host = Host(tmp_path, installed=True)
    host.order()
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_text(text)
    assert inspect.inspect(tmp_path)["earlyoom"]["own"] == f"/{path}"
    assert host.early()["refused"] == "earlyoom"
    assert not (tmp_path / early.DROP_IN).exists() and not (tmp_path / early.STATE).exists()


def test_levels_that_the_running_program_does_not_have_are_taken_back(tmp_path: Path) -> None:
    host = Host(tmp_path, installed=True)
    host.order()
    host.started = "/usr/bin/earlyoom\0-r\x0060\0"
    assert host.early()["refused"] == "other"
    assert not (tmp_path / early.DROP_IN).exists() and not (tmp_path / early.STATE).exists()
    assert "earlyoom.service" not in host.running


def test_a_full_disk_leaves_no_trace_of_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = Host(tmp_path, installed=True)
    host.order()
    write = early._write

    def full(path: Path, text: str) -> None:
        if path.name == "opstend.conf":
            raise OSError(28, "No space left on device")
        write(path, text)

    monkeypatch.setattr(early, "_write", full)
    assert host.early()["refused"] == "failed"
    assert not (tmp_path / early.STATE).exists()


def test_another_guard_that_runs_is_told(tmp_path: Path) -> None:
    (tmp_path / "sys/fs/cgroup/system.slice/systemd-oomd.service").mkdir(parents=True)
    assert inspect.inspect(tmp_path)["other"] == ["systemd-oomd"]
