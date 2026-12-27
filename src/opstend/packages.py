"""Package runs that outlive the agent, and a computer left half installed.

A run that changes packages must not end with the process that asked for it: a restart of
the agent would cut apt off in the middle and leave the computer unable to install anything
(#970). Such a run is a systemd unit of its own (on a computer without systemd: a session
of its own) that writes what it says and how it ended into a folder, where whoever asks
later finds it.

The caller has checked the command (`agent_rules`) and passes the whole environment: a run
here can do no more than one the agent runs itself. The environment may hold a password (a
proxy), so it reaches the unit through a file only root reads. The command itself is seen
by everybody on the computer, as any command is: it must hold no secret.
"""

from __future__ import annotations

import asyncio
import collections
import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import struct
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from opstend.core import inflight
from opstend.i18n import tr

# Not inside /run/opstend: systemd removes that when the agent stops.
RUNS = Path("/run/opstend-runs")
UNIT = "opstend-pkg-"
# An id is made here or by the leader and becomes a path and a unit name.
ID = re.compile(r"[0-9a-f]{32}")
MAX_OUTPUT = 8 * 1024 * 1024
KEPT_FOR = 24 * 3600  # seconds the result of a run nobody fetched stays
# apt asked to stop finishes the package it is at; only after this it is killed.
GENTLE_FOR = 300
# What dpkg and apk lock while they work.
PACKAGE_LOCKS = (
    Path("/var/lib/dpkg/lock-frontend"),
    Path("/var/lib/dpkg/lock"),
    Path("/lib/apk/db/lock"),
)
# A unit being stopped still works: apt finishes the package it is at.
_BUSY = frozenset({"active", "activating", "deactivating", "reloading", "refreshing"})

_APT_VERBS = frozenset({"install", "upgrade", "full-upgrade", "dist-upgrade", "remove",
                        "purge", "autoremove"})  # fmt: skip
_VERBS = {
    "apt-get": _APT_VERBS,
    "apt": _APT_VERBS,
    "dnf": frozenset({"install", "upgrade", "update", "remove"}),
    "zypper": frozenset(
        {"install", "in", "update", "up", "patch", "dup", "dist-upgrade", "remove"}
    ),
    "apk": frozenset({"add", "upgrade", "del", "fix"}),
}
# Options whose value is a word of its own: it is not the verb.
_TAKES_VALUE = frozenset({"-o", "-t", "-c", "-r", "--repo", "--root", "--setopt"})


def changes_packages(argv: Sequence[str]) -> str | None:
    """The package manager of a command that installs, updates or removes; else None."""
    if not argv:
        return None
    tool, args = Path(argv[0]).name, list(argv[1:])
    if tool == "pacman":
        flags = args[0] if args else ""
        looks = flags.startswith("-S") and set(flags[2:]) & set("silgp")
        return tool if flags[:2] in ("-S", "-U", "-R") and not looks else None
    if tool == "dpkg":
        return tool if {"--configure", "-i", "--install", "-r", "-P"} & set(args) else None
    if tool not in _VERBS or {"-s", "--simulate", "--dry-run"} & set(args):
        return None
    words = iter(args)
    for word in words:
        if word in _TAKES_VALUE:
            next(words, None)
        elif not word.startswith("-"):
            return tool if word in _VERBS[tool] else None
    return None


def new_id() -> str:
    return secrets.token_hex(16)


@dataclass(frozen=True)
class Done:
    code: int
    stdout: str
    stderr: str


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest() if key else ""


def _folder(run_id: str, runs: Path) -> Path:
    if not ID.fullmatch(run_id):
        raise ValueError("not the id of a package run")
    return runs / run_id


def _private(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


def environment_file(env: Mapping[str, str]) -> str:
    """`env` as systemd reads an `EnvironmentFile=`: in quotes, nothing is expanded."""
    return "".join(
        f'{name}="{re.sub(r"""(["\\`$])""", r"\\\1", value)}"\n'
        for name, value in sorted(env.items())
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
    )


# Watches a run: its limit, and how it ended. Not a shell: what a shell starts in the
# background ignores SIGINT. A run past its limit is asked to stop (apt finishes the
# package it is at); then everything it still runs is ended. apt runs dpkg in a session of
# its own, so that is the tree of processes, not a group. A daemon a package's script
# started has left the tree and stays, as does anything after a run in time.
_WATCH = """
import os, signal, subprocess, sys
ended, limit, gentle, *argv = sys.argv[1:]

def tree(root):
    children = {}
    for entry in os.listdir("/proc"):
        try:
            with open(f"/proc/{int(entry)}/stat") as f:
                parent = int(f.read().rsplit(")", 1)[1].split()[1])
        except (ValueError, OSError):
            continue
        children.setdefault(parent, []).append(int(entry))
    found = [root]
    for pid in found:
        found += children.get(pid, [])
    return found

def send(pid, what):
    try:
        os.kill(pid, what)
    except ProcessLookupError:
        pass

child = subprocess.Popen(argv)
# Asked to stop from outside (the computer shuts down): the same to the run.
for asked in (signal.SIGINT, signal.SIGTERM):
    signal.signal(asked, lambda *_: child.send_signal(signal.SIGINT))
late = False
try:
    code = child.wait(float(limit))
except subprocess.TimeoutExpired:
    late = True
    child.send_signal(signal.SIGINT)
    try:
        code = child.wait(float(gentle))
    except subprocess.TimeoutExpired:
        running = tree(child.pid)
        for pid in running:
            send(pid, signal.SIGSTOP)
        for pid in tree(child.pid):
            send(pid, signal.SIGKILL)
        code = child.wait()
how = "timeout" if late else "exited" if code >= 0 else "killed"
with open(ended + ".new", "w") as f:
    f.write(f"{how} {abs(code)}")
os.replace(ended + ".new", ended)
"""


def watched(argv: Sequence[str], limit: float, folder: Path) -> list[str]:
    """`argv` under the watcher, which writes how it ended into `folder`."""
    watch = [sys.executable, "-I", "-c", _WATCH, str(folder / "ended")]
    return [*watch, str(limit), str(GENTLE_FOR), *argv]


def unit_command(run_id: str, argv: Sequence[str], limit: float, folder: Path) -> list[str]:
    """`systemd-run` for one run. The unit is not the agent's: its restart leaves it be."""
    ended = shlex.quote(str(folder / "ended"))
    # The watcher says how the run ended; if it was itself killed, this does.
    stopped = f'[ -e {ended} ] || echo "$EXIT_CODE $EXIT_STATUS" > {ended}'
    properties = (
        f"EnvironmentFile={folder / 'env'}",
        f"StandardOutput=file:{folder / 'out'}",
        f"StandardError=file:{folder / 'err'}",
        "UMask=0022",  # what a package installs is readable as if apt ran from a shell
        # Only the watcher is signalled, and what a package's script started stays when
        # the run ends, as it does when the agent runs it.
        "KillMode=process",
        "KillSignal=SIGINT",
        f"TimeoutStopSec={GENTLE_FOR}",
        f"ExecStopPost=/bin/sh -c '{stopped.replace('$', '$$')}'",
    )
    return [
        "systemd-run",
        f"--unit={UNIT}{run_id}",
        "--collect",
        "--quiet",
        *(f"--property={p}" for p in properties),
        "--",
        # systemd reads `$NAME` in a command as a variable: it gets every word as it is.
        *(word.replace("$", "$$") for word in watched(argv, limit, folder)),
    ]


def start(
    run_id: str,
    argv: Sequence[str],
    env: Mapping[str, str],
    limit: float,
    runs: Path = RUNS,
    *,
    key: str = "",
    systemd: bool | None = None,
    call: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> bool:
    """Start `argv` on its own. False where it cannot be: the caller runs it as before."""
    folder = _folder(run_id, runs)
    if systemd is None:
        systemd = Path("/run/systemd/system").is_dir()
    program = shutil.which(argv[0], path=env.get("PATH")) or argv[0]
    try:
        _private(runs)
        folder.mkdir(mode=0o700)
        said = {"argv": list(argv), "since": time.time(), "key": _digest(key)}
        (folder / "run").write_text(json.dumps(said))
        if systemd:
            with open(os.open(folder / "env", os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
                f.write(environment_file(env))
            command = unit_command(run_id, [program, *argv[1:]], limit, folder)
            done = call(command, capture_output=True, timeout=60, check=False)
            if done.returncode:
                shutil.rmtree(folder, ignore_errors=True)
                return False
        else:
            _session(folder, [program, *argv[1:]], env, limit)
    except (OSError, subprocess.SubprocessError):
        shutil.rmtree(folder, ignore_errors=True)
        return False
    return True


def _session(folder: Path, argv: list[str], env: Mapping[str, str], limit: float) -> None:
    """Without systemd: a session of its own, so that stopping the agent does not reach it
    and nothing it writes goes through a pipe the agent holds."""
    with (folder / "out").open("wb") as out, (folder / "err").open("wb") as err:
        child = subprocess.Popen(
            watched(argv, limit, folder),
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
    # A process id is used again; together with when it started it names one process.
    (folder / "pid").write_text(f"{child.pid} {_started(child.pid)}")


def _started(pid: int) -> str | None:
    """When a process started, as the kernel counts it; None when it runs no more."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return None if fields[0] in ("Z", "X") else fields[19]


def _tail(path: Path) -> str:
    try:
        with path.open("rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - MAX_OUTPUT))
            return f.read(MAX_OUTPUT).decode(errors="replace")
    except OSError:
        return ""


def result(run_id: str, runs: Path = RUNS) -> Done | None:
    """How a run ended; None while it has not. Raises `KeyError` for a run not known."""
    folder = _folder(run_id, runs)
    if not (folder / "run").is_file():
        raise KeyError(run_id)
    try:
        how, status = (folder / "ended").read_text().split()
    except (OSError, ValueError):
        return None
    # Past its limit or killed: no success, whatever it said when asked to stop.
    code = int(status) if how == "exited" and status.isdigit() else 124
    return Done(code, _tail(folder / "out"), _tail(folder / "err"))


def forget(run_id: str, runs: Path = RUNS) -> None:
    """Take what a run left away, once it was fetched."""
    shutil.rmtree(_folder(run_id, runs), ignore_errors=True)


@dataclass(frozen=True)
class Running:
    id: str
    command: str
    since: float  # seconds since the epoch


def _unit_state(run_id: str) -> str:
    systemctl = shutil.which("systemctl") or "/usr/bin/systemctl"
    unit = f"{UNIT}{run_id}.service"
    done = subprocess.run(
        [systemctl, "show", "--property=ActiveState", "--value", unit],
        capture_output=True,
        timeout=30,
        check=False,
    )
    return done.stdout.decode(errors="replace").strip()


def _alive(folder: Path, state: Callable[[str], str]) -> bool:
    try:
        pid, started = (folder / "pid").read_text().split()
    except FileNotFoundError:
        return state(folder.name) in _BUSY
    return _started(int(pid)) == started


def running(runs: Path = RUNS, *, state: Callable[[str], str] = _unit_state) -> list[Running]:
    """The runs that have not ended. One whose process is gone without a word is not
    counted."""
    found = []
    for folder in sorted(runs.glob("*")) if runs.is_dir() else []:
        if not ID.fullmatch(folder.name) or (folder / "ended").exists():
            continue
        try:
            said = json.loads((folder / "run").read_text())
            if _alive(folder, state):
                argv = shlex.join(said["argv"])
                found.append(Running(folder.name, argv, float(said["since"])))
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            continue
    return found


def sweep(runs: Path = RUNS, *, now: float | None = None) -> None:
    """Drop what runs left that nobody fetched."""
    now = time.time() if now is None else now
    for folder in runs.glob("*") if runs.is_dir() else []:
        ended = folder / "ended"
        if ended.exists() and now - ended.stat().st_mtime > KEPT_FOR:
            shutil.rmtree(folder, ignore_errors=True)


def lock_held(locks: Sequence[Path] = PACKAGE_LOCKS) -> bool:
    """Whether anybody works on the packages right now: a run of ours, unattended-upgrades
    or a person at a shell. Only looks: taking the lock, even for a moment, would let
    their command fail."""
    return any(_posix_locked(path) or _listed_locked(path) for path in locks)


def _posix_locked(path: Path) -> bool:
    """A record lock (dpkg): the kernel says whether one of ours would be refused."""
    asked = struct.pack("hhqqi0q", fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0)
    try:
        with path.open("rb") as f:
            answer = fcntl.fcntl(f, fcntl.F_GETLK, asked)
    except OSError:
        return False
    return struct.unpack_from("h", answer)[0] != fcntl.F_UNLCK


def _listed_locked(path: Path) -> bool:
    """A lock of the whole file (apk) is only listed. Some file systems list another device
    number than `stat` says, so the holder's open files settle which file it is."""
    try:
        wanted = path.stat()
        listed = Path("/proc/locks").read_text().splitlines()
    except OSError:
        return False
    for line in listed:
        fields = line.replace("->", " ").split()
        if len(fields) < 6 or fields[5].rpartition(":")[2] != str(wanted.st_ino):
            continue
        for opened in Path(f"/proc/{fields[4]}/fd").glob("*"):
            try:
                if os.path.samestat(opened.stat(), wanted):
                    return True
            except OSError:
                continue
    return False


class NotRepaired(RuntimeError):
    """Its text is the command a person can run."""


def repair(
    manager: str,
    *,
    call: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    held: Callable[[], bool] = lock_held,
) -> bool:
    """Before a run: finish what an earlier one was cut off in. True when something was
    finished. Raises `NotRepaired` when it could not be. Never while somebody else works
    on the packages."""
    env = {**os.environ, "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive"}

    def run(argv: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
        return call(argv, env=env, capture_output=True, timeout=timeout, check=False)

    if manager not in ("apt-get", "apt", "dpkg") or held():
        return False
    audit = run(["dpkg", "--audit"], 60)
    if audit.returncode or not audit.stdout.strip():
        return False
    argv = ["dpkg", "--force-confold", "--configure", "-a"]
    if run(argv, 1800).returncode:
        raise NotRepaired(shlex.join(argv))
    return True


def repaired_note() -> str:
    return tr("Packages on this computer were left half installed. OpsTend finished them first.")


def not_repaired(command: str) -> str:
    return tr(
        "Packages on this computer were left half installed, and OpsTend could not finish "
        "them. Run “{command}” on it, then try again.",
        command=command,
    )


def heard(about: Mapping[str, object] | None) -> None:
    """What an agent said about a run, told to the job that asked: that it repaired the
    computer first goes into the job's result; that it could not ends the step."""
    if not about:
        return
    if command := about.get("unrepaired"):
        raise RuntimeError(not_repaired(str(command)[:200]))
    if about.get("repaired"):
        inflight.note(repaired_note())


# How long a new run waits for somebody else's to be over before it tries all the same.
WAIT_FOR_OTHERS = 300.0
# Of each run: who waits for it here. The last one to have its answer takes it away.
_WAITING: collections.Counter[str] = collections.Counter()


def find(argv: Sequence[str], key: str, runs: Path = RUNS, *, ended: bool = False) -> str | None:
    """A run of exactly this command to wait for instead of starting one beside it: one
    that has not ended, whoever asked for it. With `ended`, for who lost the connection
    while waiting: also one of the same job (`key`) that ended meanwhile."""
    wanted, mine = shlex.join(argv), _digest(key)
    live = {r.id for r in running(runs) if r.command == wanted}
    newest: tuple[float, str] | None = None
    for folder in runs.glob("*") if runs.is_dir() else []:
        try:
            said = json.loads((folder / "run").read_text())
            matches = shlex.join(said["argv"]) == wanted
            theirs = bool(mine) and said.get("key") == mine
            since = float(said["since"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        done = ended and theirs and (folder / "ended").exists()
        if matches and (folder.name in live or done) and (newest is None or since > newest[0]):
            newest = (since, folder.name)
    return newest[1] if newest else None


def main_pid(run_id: str, runs: Path = RUNS) -> int | None:
    """The process that watches a run, while it runs."""
    try:
        return int((_folder(run_id, runs) / "pid").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        pass
    systemctl = shutil.which("systemctl") or "/usr/bin/systemctl"
    unit = f"{UNIT}{run_id}.service"
    done = subprocess.run(
        [systemctl, "show", "--property=MainPID", "--value", unit],
        capture_output=True,
        timeout=30,
        check=False,
    )
    found = done.stdout.decode(errors="replace").strip()
    return int(found) if found.isdigit() and int(found) > 0 else None


_GONE = Done(1, "", "the package run ended without saying how")


def wait(run_id: str, runs: Path = RUNS, *, pause: float = 0.5) -> Done:
    """Until a run ended. A run whose process is gone without a word has failed."""
    folder, gone = _folder(run_id, runs), 0
    while (done := result(run_id, runs)) is None:
        gone = 0 if _alive(folder, _unit_state) else gone + 1
        if gone > 3:
            return _GONE
        time.sleep(pause)
    return done


async def await_end(run_id: str, runs: Path = RUNS, *, pause: float = 0.5) -> Done:
    """`wait`, without holding up the agent; cancelling it leaves the run as it is."""
    folder, gone = _folder(run_id, runs), 0
    _WAITING[run_id] += 1
    try:
        while (done := result(run_id, runs)) is None:
            alive = await asyncio.to_thread(_alive, folder, _unit_state)
            gone = 0 if alive else gone + 1
            if gone > 3:
                return _GONE
            await asyncio.sleep(pause)
        return done
    finally:
        _WAITING[run_id] -= 1


def delivered(run_id: str, runs: Path = RUNS) -> None:
    """Its answer reached who asked: nothing is kept once nobody else waits for it."""
    if not _WAITING[run_id]:
        del _WAITING[run_id]
        forget(run_id, runs)


async def others_done(runs: Path = RUNS, within: float = WAIT_FOR_OTHERS) -> None:
    """Wait while another run, ours or not, works on the packages."""
    until = time.monotonic() + within
    while time.monotonic() < until:
        if not await asyncio.to_thread(lambda: running(runs) or lock_held()):
            return
        await asyncio.sleep(1)


def run_to_end(
    argv: Sequence[str], env: Mapping[str, str], limit: float, runs: Path = RUNS
) -> Done | None:
    """For a command of OpsTend's own that runs as root: the run outlives who started it.
    None where it cannot be: the caller runs it as before."""
    run_id = new_id()
    if not start(run_id, argv, env, limit, runs):
        return None
    done = wait(run_id, runs)
    forget(run_id, runs)
    return done
