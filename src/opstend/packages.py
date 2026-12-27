"""Package runs that outlive the agent, and a computer left half installed.

A run that changes packages must not end with the process that asked for it: a restart of
the agent would cut apt off in the middle and leave the computer unable to install anything
(#970). Such a run is a systemd unit of its own (on a computer without systemd: a session
of its own) that writes what it says and how it ended into a folder, where whoever asks
later finds it.

The caller has checked the command (`agent_rules`) and passes the whole environment: a run
here can do no more than one the agent runs itself.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from opstend.i18n import tr

RUNS = Path("/run/opstend/runs")
UNIT = "opstend-pkg-"
# An id is made here or by the leader and becomes a path and a unit name.
ID = re.compile(r"[0-9a-f]{32}")
MAX_OUTPUT = 8 * 1024 * 1024
KEPT_FOR = 24 * 3600  # seconds the result of a run nobody fetched stays
# apt asked to stop finishes the package it is at; only after this it is killed.
GENTLE_FOR = 300
DPKG_LOCKS = (Path("/var/lib/dpkg/lock-frontend"), Path("/var/lib/dpkg/lock"))

_APT_VERBS = frozenset({"install", "upgrade", "full-upgrade", "dist-upgrade", "remove",
                        "purge", "autoremove"})  # fmt: skip
_VERBS = {
    "apt-get": _APT_VERBS,
    "apt": _APT_VERBS,
    "dnf": frozenset({"install", "upgrade", "update", "remove"}),
    "zypper": frozenset({"install", "update", "up", "patch", "dup", "dist-upgrade", "remove"}),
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


def _folder(run_id: str, runs: Path) -> Path:
    if not ID.fullmatch(run_id):
        raise ValueError("not the id of a package run")
    return runs / run_id


def _private(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


def unit_command(
    run_id: str, argv: Sequence[str], env: Mapping[str, str], limit: float, folder: Path
) -> list[str]:
    """`systemd-run` for one run. The unit is not the agent's: its restart leaves it be."""
    ended = f'echo "$EXIT_CODE $EXIT_STATUS" > {shlex.quote(str(folder / "ended"))}'
    properties = (
        f"StandardOutput=file:{folder / 'out'}",
        f"StandardError=file:{folder / 'err'}",
        "UMask=0022",  # what a package installs is readable as if apt ran from a shell
        f"RuntimeMaxSec={int(limit)}",
        # Past its limit: apt is asked to stop after the package at hand, not cut off.
        "KillSignal=SIGINT",
        "KillMode=mixed",
        f"TimeoutStopSec={GENTLE_FOR}",
        f"ExecStopPost=/bin/sh -c '{ended.replace('$', '$$')}'",
    )
    return [
        "systemd-run",
        f"--unit={UNIT}{run_id}",
        "--collect",
        "--quiet",
        *(f"--property={p}" for p in properties),
        *(f"--setenv={name}={value}" for name, value in sorted(env.items())),
        "--",
        # systemd reads `$NAME` in a command as a variable: it gets every word as it is.
        *(word.replace("$", "$$") for word in argv),
    ]


def start(
    run_id: str,
    argv: Sequence[str],
    env: Mapping[str, str],
    limit: float,
    runs: Path = RUNS,
    *,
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
        (folder / "run").write_text(json.dumps({"argv": list(argv), "since": time.time()}))
        if systemd:
            command = unit_command(run_id, [program, *argv[1:]], env, limit, folder)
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
    script = (
        'ended="$1"; shift; "$@" & pid=$!; '
        f"(sleep {int(limit)}; kill -INT $pid; sleep {GENTLE_FOR}; kill -KILL $pid) "
        "> /dev/null 2>&1 & guard=$!; "
        'wait $pid; code=$?; kill $guard 2>/dev/null; echo "exited $code" > "$ended"'
    )
    with (folder / "out").open("wb") as out, (folder / "err").open("wb") as err:
        subprocess.Popen(
            ["/bin/sh", "-c", script, "sh", str(folder / "ended"), *argv],
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )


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
    # Killed by a signal: systemd names it, a shell would say 128 and more.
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


def _active(run_id: str) -> bool:
    done = subprocess.run(
        [
            shutil.which("systemctl") or "/usr/bin/systemctl",
            "is-active",
            "--quiet",
            f"{UNIT}{run_id}.service",
        ],
        timeout=30,
        check=False,
    )
    return done.returncode == 0


def running(runs: Path = RUNS, *, active: Callable[[str], bool] = _active) -> list[Running]:
    """The runs that have not ended. One whose unit is gone without a word is not counted."""
    found = []
    for folder in sorted(runs.glob("*")) if runs.is_dir() else []:
        if not ID.fullmatch(folder.name) or (folder / "ended").exists():
            continue
        try:
            said = json.loads((folder / "run").read_text())
            if active(folder.name):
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


def lock_held(locks: Sequence[Path] = DPKG_LOCKS) -> bool:
    """Whether anybody works on dpkg right now: a run of ours, unattended-upgrades or a
    person at a shell."""
    for path in locks:
        try:
            with path.open("rb+") as f:
                fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.lockf(f, fcntl.LOCK_UN)
        except FileNotFoundError:
            continue
        except OSError:
            return True
    return False


class NotRepaired(RuntimeError):
    pass


def repair(
    manager: str,
    *,
    call: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    held: Callable[[], bool] = lock_held,
) -> str | None:
    """Before a run: finish what an earlier one was cut off in. Returns what to tell in the
    job's result, None when nothing was to do. Raises `NotRepaired` with what a person can
    do. Never while somebody else works on the packages."""
    env = {**os.environ, "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive"}

    def run(argv: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
        return call(argv, env=env, capture_output=True, timeout=timeout, check=False)

    if manager not in ("apt-get", "apt", "dpkg") or held():
        return None
    audit = run(["dpkg", "--audit"], 60)
    if audit.returncode or not audit.stdout.strip():
        return None
    argv = ["dpkg", "--force-confold", "--configure", "-a"]
    if run(argv, 1800).returncode:
        raise NotRepaired(
            tr(
                "Packages on this computer were left half installed, and OpsTend could not "
                "finish them. Run “{command}” on it, then try again.",
                command=shlex.join(argv),
            )
        )
    return tr("Packages on this computer were left half installed. OpsTend finished them first.")
