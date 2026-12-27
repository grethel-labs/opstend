"""A package run outlives who asked for it, and a half installed computer is repaired
(#970). The runs here are real processes without systemd."""

import os
import subprocess
import sys
import time

import pytest

from opstend import packages

ENV = {"PATH": os.environ["PATH"], "LC_ALL": "C"}


@pytest.mark.parametrize(
    ("command", "manager"),
    [
        ("apt-get -y -q -o Dpkg::Options::=--force-confold full-upgrade", "apt-get"),
        ("apt-get -o DPkg::Lock::Timeout=600 install -y restic", "apt-get"),
        ("apt-get -s -q full-upgrade", None),
        ("apt-get update -q", None),
        ("dnf -y upgrade", "dnf"),
        ("zypper --non-interactive install nft", "zypper"),
        ("zypper -n in nft", "zypper"),
        ("apk add --no-cache restic", "apk"),
        ("pacman -Syu --noconfirm", "pacman"),
        ("pacman -S --needed restic", "pacman"),
        ("pacman -Ss restic", None),
        ("pacman -Q", None),
        ("dpkg --audit", None),
        ("dpkg --configure -a", "dpkg"),
        ("podman ps", None),
    ],
)
def test_which_commands_change_packages(command, manager):
    assert packages.changes_packages(command.split()) == manager


def ended(run_id, runs, within=10.0):
    end = time.monotonic() + within
    while time.monotonic() < end:
        if (done := packages.result(run_id, runs)) is not None:
            return done
        time.sleep(0.05)
    raise AssertionError("the run did not end")


def test_a_run_goes_on_and_says_how_it_ended(tmp_path):
    runs, run_id = tmp_path / "runs", packages.new_id()
    code = "import sys, time; print('one'); time.sleep(0.5); print('two', file=sys.stderr); sys.exit(3)"
    assert packages.start(run_id, [sys.executable, "-c", code], ENV, 60, runs, systemd=False)
    assert packages.result(run_id, runs) is None
    # Without systemd the process itself is asked, never systemctl.
    assert [r.id for r in packages.running(runs, state=pytest.fail)] == [run_id]
    done = ended(run_id, runs)
    assert (done.code, done.stdout.strip(), done.stderr.strip()) == (3, "one", "two")
    assert runs.stat().st_mode & 0o777 == 0o700
    assert (runs / run_id).stat().st_mode & 0o777 == 0o700
    assert packages.running(runs, state=pytest.fail) == []
    packages.forget(run_id, runs)
    with pytest.raises(KeyError):
        packages.result(run_id, runs)


def test_a_run_past_its_limit_is_asked_to_stop_first(tmp_path):
    runs, run_id = tmp_path / "runs", packages.new_id()
    # No handler of its own: it must not have been started ignoring SIGINT.
    code = (
        "import sys, time\n"
        "try:\n"
        "    time.sleep(60)\n"
        "except KeyboardInterrupt:\n"
        "    print('finished the package'); sys.exit(0)"
    )
    assert packages.start(run_id, [sys.executable, "-c", code], ENV, 1, runs, systemd=False)
    done = ended(run_id, runs)
    assert done.code == 124 and "finished the package" in done.stdout


def alive(pid):
    return packages._started(pid) is not None


@pytest.mark.parametrize("past_limit", [False, True])
def test_what_a_script_left_running(tmp_path, monkeypatch, past_limit):
    """A daemon of a package's script stays. Past the limit, what the run still runs is
    ended, also in a session of its own, as apt runs dpkg."""
    monkeypatch.setattr(packages, "GENTLE_FOR", 1)
    runs, run_id = tmp_path / "runs", packages.new_id()
    pids = tmp_path / "pids"
    code = (
        "import os, signal, subprocess, sys, time\n"
        "quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        # dpkg's part: a session of its own, still a child of the run.
        "a = subprocess.Popen(['sleep', '30'], start_new_session=True, **quiet)\n"
        # A daemon: its parent goes at once.
        "b = subprocess.run([sys.executable, '-c', "
        '\'import subprocess as s; print(s.Popen(["sleep", "30"], start_new_session=True, '
        "stdout=s.DEVNULL, stderr=s.DEVNULL).pid)'], capture_output=True, text=True)\n"
        f"open({str(pids)!r}, 'w').write(f'{{a.pid}} {{b.stdout}}')\n"
        + ("signal.signal(signal.SIGINT, signal.SIG_IGN); time.sleep(30)" if past_limit else "")
    )
    limit = 2 if past_limit else 60
    assert packages.start(run_id, [sys.executable, "-c", code], ENV, limit, runs, systemd=False)
    done = ended(run_id, runs)
    child, daemon = (int(p) for p in pids.read_text().split())
    try:
        time.sleep(0.5)
        assert (done.code, alive(child), alive(daemon)) == (
            (124, False, True) if past_limit else (0, True, True)
        )
    finally:
        for pid in (child, daemon):
            if alive(pid):
                os.kill(pid, 9)


def test_an_id_is_checked(tmp_path):
    for bad in ("../x", "a" * 31, "A" * 32, ""):
        with pytest.raises(ValueError):
            packages.result(bad, tmp_path)


def test_the_unit_stops_gently_and_shows_no_environment(tmp_path):
    run_id = packages.new_id()
    command = packages.unit_command(run_id, ["sh", "-c", "echo $HOME"], 900, tmp_path)
    assert command[:2] == ["systemd-run", f"--unit=opstend-pkg-{run_id}"]
    assert "--property=KillMode=process" in command
    assert "--property=KillSignal=SIGINT" in command and "900" in command
    assert f"--property=EnvironmentFile={tmp_path / 'env'}" in command
    assert not [word for word in command if word.startswith("--setenv")]
    assert command[-1] == "echo $$HOME"


def test_the_environment_reaches_the_unit_through_a_file_of_root(tmp_path):
    run_id = packages.new_id()
    proxy = 'http://me:pa"ss$word\\@proxy'

    def started(argv, **kw):
        assert not [word for word in argv if "pa" in word and "proxy" in word]
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    env = {"http_proxy": proxy, "bad name": "x"}
    assert packages.start(run_id, ["true"], env, 60, tmp_path, systemd=True, call=started)
    file = tmp_path / run_id / "env"
    assert file.stat().st_mode & 0o777 == 0o600
    assert file.read_text() == 'http_proxy="http://me:pa\\"ss\\$word\\\\@proxy"\n'


@pytest.mark.parametrize(
    ("state", "counted"),
    [("active", True), ("activating", True), ("deactivating", True), ("inactive", False),
     ("failed", False)],
)  # fmt: skip
def test_a_unit_being_stopped_still_runs(tmp_path, state, counted):
    run_id = packages.new_id()

    def done(argv, **kw):
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    assert packages.start(run_id, ["true"], ENV, 60, tmp_path, systemd=True, call=done)
    assert bool(packages.running(tmp_path, state=lambda _: state)) is counted


def test_without_a_working_systemd_run_the_caller_runs_it_itself(tmp_path):
    def refused(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, b"", b"no bus")

    run_id = packages.new_id()
    assert not packages.start(run_id, ["true"], ENV, 60, tmp_path, systemd=True, call=refused)
    assert not (tmp_path / run_id).exists()


@pytest.mark.parametrize("take", ["lockf", "flock"])  # dpkg's kind and apk's
def test_a_lock_somebody_holds_is_seen(tmp_path, take):
    lock = tmp_path / "lock"
    lock.touch()
    assert not packages.lock_held([lock, tmp_path / "missing"])
    hold = (
        f"import fcntl,time; f=open({str(lock)!r},'rb+'); "
        f"fcntl.{take}(f, fcntl.LOCK_EX); print(); time.sleep(30)"
    )
    other = subprocess.Popen([sys.executable, "-u", "-c", hold], stdout=subprocess.PIPE)
    try:
        other.stdout.readline()
        assert packages.lock_held([lock])
    finally:
        other.kill()
        other.wait()
    assert not packages.lock_held([lock])


def dpkg(audit: bytes, configure: int, ran: list):
    def call(argv, **kw):
        ran.append(argv)
        if "--audit" in argv:
            return subprocess.CompletedProcess(argv, 0, audit, b"")
        return subprocess.CompletedProcess(argv, configure, b"", b"")

    return call


def test_a_half_installed_computer_is_repaired_and_says_so():
    ran: list = []
    said = packages.repair("apt-get", call=dpkg(b"half configured", 0, ran), held=lambda: False)
    assert "half installed" in said and ran[-1][-2:] == ["--configure", "-a"]
    assert packages.repair("apt-get", call=dpkg(b"", 0, ran), held=lambda: False) is None


def test_a_repair_that_fails_names_the_command():
    with pytest.raises(packages.NotRepaired, match="--configure -a"):
        packages.repair("apt-get", call=dpkg(b"broken", 1, []), held=lambda: False)


def test_nothing_is_repaired_while_somebody_else_works_on_the_packages():
    ran: list = []
    assert packages.repair("apt-get", call=dpkg(b"half", 0, ran), held=lambda: True) is None
    assert ran == []
