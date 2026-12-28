"""A package run outlives who asked for it, and a half installed computer is repaired
(#970). The runs here are real processes without systemd."""

import asyncio
import json
import os
import ssl
import subprocess
import sys
import time
from types import SimpleNamespace

import httpx
import pytest

from opstend import hostpower, packages
from opstend.agent import AgentRunner
from opstend.cluster.remote import ClusterRunner
from opstend.core import inflight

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
    def run(argv):
        ran.append(argv)
        return (0, audit) if "--audit" in argv else (configure, b"")

    return run


def test_a_half_installed_computer_is_repaired_and_says_so():
    ran: list = []
    assert packages.repair("apt-get", dpkg(b"half configured", 0, ran), held=lambda: False)
    assert ran[-1][-2:] == ["--configure", "-a"]
    assert not packages.repair("apt-get", dpkg(b"", 0, ran), held=lambda: False)
    assert "half installed" in str(packages.repaired_note())


def test_a_repair_that_fails_names_the_command():
    with pytest.raises(packages.NotRepaired, match="--configure -a") as raised:
        packages.repair("apt-get", dpkg(b"broken", 1, []), held=lambda: False)
    assert str(raised.value) in str(packages.not_repaired(str(raised.value)))


def test_nothing_is_repaired_while_somebody_else_works_on_the_packages():
    ran: list = []
    assert not packages.repair("apt-get", dpkg(b"half", 0, ran), held=lambda: True)
    assert ran == []


def test_the_same_command_is_waited_for_and_not_started_twice(tmp_path):
    runs, run_id = tmp_path / "runs", packages.new_id()
    argv = [sys.executable, "-c", "import time; time.sleep(1); print('once')"]
    assert packages.start(run_id, argv, ENV, 60, runs, key="job", systemd=False)
    # Whoever asks for the same command while it runs gets this one.
    assert packages.find(argv, "another job", runs) == run_id
    assert packages.find([*argv, "x"], "job", runs) is None
    assert packages.wait(run_id, runs, pause=0.05).stdout.strip() == "once"
    # Ended and not fetched: only its own job is given it.
    assert packages.find(argv, "job", runs) == run_id  # its answer never arrived
    assert packages.find(argv, "another job", runs) is None
    assert packages.find(argv, "", runs) is None


def test_a_run_that_vanished_has_failed(tmp_path):
    run_id = packages.new_id()
    (tmp_path / run_id).mkdir()
    (tmp_path / run_id / "run").write_text("{}")
    (tmp_path / run_id / "pid").write_text("999999999 1")
    assert packages.wait(run_id, tmp_path, pause=0.01).code == 1


# -- through the agent: a real socket, a real agent process, a package manager that is a
# script -----------------------------------------------------------------------------------

AGENT = """
import asyncio, getpass, sys
from pathlib import Path
from opstend.agent import Agent
asyncio.run(Agent(path=Path(sys.argv[1]), user=getpass.getuser(), systemd=False).serve())
"""


@pytest.fixture
def apk(tmp_path):
    """An `apk` that writes down when it began and ended, and takes a while."""
    log = tmp_path / "apk.log"
    script = tmp_path / "bin" / "apk"
    script.parent.mkdir(exist_ok=True)
    script.write_text(
        f'#!/bin/sh\necho "start $2" >> {log}\nsleep 2\necho "end $2" >> {log}\necho "added $2"\n'
    )
    script.chmod(0o755)
    return log


@pytest.fixture
def agent(tmp_path, apk):
    path = tmp_path / "agent.sock"
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    started: list[subprocess.Popen] = []

    def start():
        if started:
            started[-1].kill()
            started[-1].wait()
        path.unlink(missing_ok=True)
        started.append(subprocess.Popen([sys.executable, "-c", AGENT, str(path)], env=env))
        return path

    yield start
    for process in started:
        process.kill()
        process.wait()


async def until(seen, within=20.0):
    end = time.monotonic() + within
    while not seen():
        assert time.monotonic() < end
        await asyncio.sleep(0.05)


def lines(log):
    return log.read_text().split("\n")[:-1] if log.exists() else []


async def test_a_restart_of_the_agent_does_not_cut_a_package_run_off(tmp_path, apk, agent):
    runner = AgentRunner(agent())
    asked = asyncio.create_task(runner.run(["apk", "add", "one"]))
    await until(lambda: lines(apk) == ["start one"])
    agent()  # killed and started anew while the run goes on
    done = await asked
    assert (done.code, done.stdout) == (0, "added one\n")
    assert lines(apk) == ["start one", "end one"]  # once, and to its end
    await until(lambda: not list((tmp_path / "runs").iterdir()))  # nothing is kept


async def test_the_same_run_is_not_started_beside_itself_and_another_waits(apk, agent):
    runner = AgentRunner(agent())
    first = asyncio.create_task(runner.run(["apk", "add", "one"]))
    await until(lambda: lines(apk) == ["start one"])
    again = asyncio.create_task(runner.run(["apk", "add", "one"]))
    other = asyncio.create_task(runner.run(["apk", "add", "two"]))
    assert [d.stdout for d in await asyncio.gather(first, again, other)] == [
        "added one\n", "added one\n", "added two\n",
    ]  # fmt: skip
    assert lines(apk) == ["start one", "end one", "start two", "end two"]


async def test_there_is_no_attaching_to_what_never_ran(apk, agent):
    runner = AgentRunner(agent())
    lost = ConnectionError("lost")
    with pytest.raises(ConnectionError, match="lost"):
        await runner.attach(["apk", "add", "never"], lost)
    assert lines(apk) == []


def test_what_the_agent_says_about_a_run_reaches_the_job():
    commands = inflight.Commands()
    token = inflight.CURRENT.set(commands)
    try:
        packages.heard({"repaired": True})
        packages.heard(None)
        assert [str(n) for n in commands.notes] == [str(packages.repaired_note())]
        with pytest.raises(RuntimeError, match="dpkg --configure -a"):
            packages.heard({"unrepaired": "dpkg --configure -a"})
    finally:
        inflight.CURRENT.reset(token)


def node(monkeypatch, answer):
    """A leader's runner for a node that answers with `answer(request)`."""
    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(answer), timeout=kw["timeout"]),
    )
    return ClusterRunner(lambda: "https://node-b", ssl.create_default_context, "node-b")


@pytest.mark.parametrize("earlier", [False, True])
async def test_a_node_that_restarts_is_asked_for_its_run_never_to_run_again(monkeypatch, earlier):
    asked = []

    def answer(request):
        asked.append(request.url.path)
        if request.url.path == "/cluster/exec":
            raise httpx.ReadError("the node's service restarts", request=request)
        if earlier:  # no such path: nothing is run a second time
            return httpx.Response(404)
        return httpx.Response(200, json={"code": 0, "stdout": "upgraded", "stderr": ""})

    runner = node(monkeypatch, answer)
    if earlier:
        with pytest.raises(httpx.ReadError):
            await runner.run(["apk", "upgrade"])
    else:
        assert (await runner.run(["apk", "upgrade"])).stdout == "upgraded"
    assert asked == ["/cluster/exec", "/cluster/exec/attach"]
    # Anything that does not change packages fails as before.
    with pytest.raises(httpx.ReadError):
        await runner.run(["uname"])
    assert asked[-1] == "/cluster/exec"


def test_repairing_and_waiting_count_against_the_runs_limit(tmp_path, monkeypatch):
    """What comes before the command takes from the same time: past it, the command is
    not started at all."""
    began = tmp_path / "began"
    monkeypatch.setattr(packages, "changes_packages", lambda argv: "apt-get")
    monkeypatch.setattr(packages, "lock_held", lambda: True)
    folder = tmp_path / packages.new_id()
    folder.mkdir()
    packages.watch([str(folder), "1", "1", "touch", str(began)])
    assert (folder / "ended").read_text() == "timeout 124"
    assert not began.exists()


def test_what_the_repair_said_is_part_of_the_result(tmp_path, monkeypatch):
    # Whether other runs are under way is asked of systemd: a stand-in answers.
    (tmp_path / "systemctl").write_text("#!/bin/sh\necho inactive\n")
    (tmp_path / "systemctl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr(packages, "changes_packages", lambda argv: "apt-get")
    monkeypatch.setattr(packages, "lock_held", lambda: False)
    monkeypatch.setattr(packages, "repair", lambda manager, run: True)
    run_id = packages.new_id()
    folder = tmp_path / run_id
    folder.mkdir()
    (folder / "run").write_text("{}")
    packages.watch([str(folder), "30", "1", "true"])
    done = packages.result(run_id, tmp_path)
    assert done and (done.code, done.about) == (0, {"repaired": True})


async def test_a_result_nobody_received_stays_for_attaching(tmp_path, apk, agent):
    """The one who asked goes just before the run ends: the result is there afterwards."""
    path = agent()
    await until(path.exists)
    _reader, writer = await asyncio.open_unix_connection(str(path))
    request = {"argv": ["apk", "add", "one"], "key": "job", "timeout": 60}
    writer.write(json.dumps(request).encode() + b"\n")
    await writer.drain()
    await until(lambda: lines(apk) == ["start one"])
    writer.close()
    await until(lambda: list((tmp_path / "runs").glob("*/ended")))
    await asyncio.sleep(1)
    with inflight.tagged("job", False):
        data = await AgentRunner(path).attach(["apk", "add", "one"], ConnectionError("lost"))
    assert data["stdout"] == "added one\n"
    assert lines(apk) == ["start one", "end one"]


# -- a computer checks itself before a restart (#981) -----------------------------------------


@pytest.fixture
def reboot(tmp_path):
    """A `reboot` that only writes down that it was asked."""
    log = tmp_path / "reboot.log"
    script = tmp_path / "bin" / "reboot"
    script.parent.mkdir(exist_ok=True)
    script.write_text(f"#!/bin/sh\necho rebooted >> {log}\n")
    script.chmod(0o755)
    return log


async def test_a_computer_refuses_a_restart_while_packages_run(apk, reboot, agent):
    runner = AgentRunner(agent())
    running = asyncio.create_task(runner.run(["apk", "add", "one"]))
    await until(lambda: lines(apk) == ["start one"])
    with pytest.raises(packages.Busy, match="apk add one"):
        await runner.run(["reboot"])
    assert not reboot.exists()
    with inflight.anyway():  # a person said so, knowing what it cuts off
        assert (await runner.run(["reboot"])).code == 0
    assert lines(reboot) == ["rebooted"]
    await running
    await runner.run(["reboot"])  # nothing is in the way any more
    assert lines(reboot) == ["rebooted", "rebooted"]


async def test_a_refused_restart_is_not_taken_for_one_that_happened():
    written = []

    async def write(op):
        written.append(op["op"])

    async def before():
        return "boot-1"

    async def refused():
        packages.heard({"busy": {"command": "", "since": 0}})

    store = SimpleNamespace(get=lambda kind, ident: None)
    with pytest.raises(packages.Busy, match="installing or updating"):
        await hostpower.start(store, write, "host", "job", before, refused)
    assert written == ["put", "delete"]


@pytest.mark.parametrize("comes_back", ["boot-2", "boot-1"])
async def test_a_node_back_under_another_boot_is_not_waited_for(monkeypatch, comes_back):
    """A computer that lost power closes no connection: its new boot id says that the
    command is over. Under the same one it is waited for as before."""
    boots = iter(["boot-1", None])
    released = asyncio.Event()

    async def answer(request):
        body = json.loads(request.content)
        if body["argv"][0] == "cat":
            now = next(boots, comes_back)
            if now is None:  # off
                raise httpx.ConnectTimeout("off", request=request)
            return httpx.Response(200, json={"code": 0, "stdout": now + "\n", "stderr": ""})
        await released.wait()
        return httpx.Response(200, json={"code": 0, "stdout": "done", "stderr": ""})

    runner = node(monkeypatch, answer)
    runner.look = 0.02
    asked = asyncio.create_task(runner.run(["apk", "upgrade"], timeout=3600))
    if comes_back == "boot-2":
        with pytest.raises(ConnectionError, match="restarted while"):
            await asyncio.wait_for(asked, 5)
    else:
        await asyncio.sleep(0.2)
        assert not asked.done()
        released.set()
        assert (await asked).stdout == "done"


async def test_passing_inhibitor_locks_takes_a_person_who_insists(agent):
    runner = AgentRunner(agent())
    with pytest.raises(PermissionError, match="insists"):
        await runner.run(["systemctl", "--no-block", "-i", "reboot"])
