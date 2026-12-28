"""Keeps the tests away from the machine they run on: the OpsTend installed there (#747) and
the programs that change or ask the machine itself.

Both set up by conftest.py:

- `redirect` points the paths a test would otherwise reach into a temporary directory:
  the defaults of the configuration, and the module constants the tests touch.
- `watch` notices any other access to the installation's folders. The access answers
  "not there", as on a host without OpsTend, and the test that made it fails. So does the
  start of a program in `PROGRAMS` (or of one in the installation): it is not started,
  the start says it is not there, and the test fails. A program a test wrote itself into a
  temporary folder is started; a link from there to the machine's one is not. Integration
  tests (the marks in `REAL_HOST_MARKS`) may start them.

What `watch` sees: `os.stat`, `os.lstat`, `os.access` (so `Path.exists`, `is_file` and the
like) and, through Python's audit events, opening, listing, creating, changing and removing
files, opening SQLite databases, connecting to sockets and starting programs. It does not
see what a subprocess does (a shell's commands among them), a path relative to a folder (`dir_fd`, or after `chdir`), a symbolic link
that leads into these folders, or files outside `INSTALLATION` (such as systemd units).
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

# Prefixes on purpose: /var/lib/opstend-backups or /run/opstend-isolation.lock count too.
INSTALLATION = ("/etc/opstend", "/var/lib/opstend", "/opt/opstend", "/run/opstend")

# What only the machine's owner starts: they change the machine or tell about it.
PROGRAMS = frozenset(
    [
        "sudo",
        "su",
        "doas",
        "pkexec",
        "opstend",
        "podman",
        "docker",
        "systemctl",
        "systemd-run",
        "loginctl",
        "journalctl",
        "pct",
        "qm",
        "pvesh",
        "pvesm",
        "pveum",
        "pveam",
        "pvecm",
        "pmxcfs",
        "vzdump",
        "qmrestore",
        "virsh",
        "nft",
        "iptables",
        "ip6tables",
        "iptables-restore",
        "ufw",
        "firewall-cmd",
        "ip",
        "wg",
        "wg-quick",
        "mount",
        "umount",
        "zfs",
        "zpool",
        "lvs",
        "lvcreate",
        "lvremove",
        "vgs",
        "pvs",
        "apt",
        "apt-get",
        "dpkg",
        "reboot",
        "shutdown",
        "poweroff",
        "lxc-attach",
        "lxc-info",
        "lxc-start",
        "lxc-stop",
        "crun",
        "runc",
        "ssh",
        "scp",
        "crontab",
        "resolvectl",
        "hostnamectl",
        "timedatectl",
        "useradd",
        "usermod",
        "userdel",
    ]
)
# The integration tests, which work on a real host on purpose.
REAL_HOST_MARKS = ("cluster", "entry", "restic")
# Where a test's own stand-in programs live.
OWN = (tempfile.gettempdir(), str(Path(__file__).resolve().parents[1]))

reached: list[str] = []
real_host = False  # set for an integration test, and only for it
_which = shutil.which  # tests replace it to pretend what is installed
# Folders a test of a real host works with; it sets them for itself and only for itself.
allowed: tuple[str, ...] = ()

_EVENTS = {
    "open",
    "os.chmod",
    "os.chown",
    "os.listdir",
    "os.mkdir",
    "os.remove",
    "os.rename",
    "os.rmdir",
    "os.scandir",
    "shutil.rmtree",
    "socket.connect",
    "sqlite3.connect",
}


def _check(value: object) -> None:
    if isinstance(value, int) or value is None:
        return
    try:
        path = os.fsdecode(os.fspath(value))  # type: ignore[call-overload]
    except TypeError:
        return
    if path.startswith(INSTALLATION) and not any(Path(path).is_relative_to(a) for a in allowed):
        test = os.environ.get("PYTEST_CURRENT_TEST", "while loading the tests")
        reached.append(f"{path} ({test})")
        # Not there, and nothing is read or written.
        raise FileNotFoundError(2, "the tests do not reach the installed OpsTend", path)


def _program(executable: object, env: object) -> None:
    if real_host:
        return
    try:
        name = os.fsdecode(executable)  # type: ignore[call-overload]
        path = env.get("PATH") if env is not None else None  # type: ignore[attr-defined]
    except (TypeError, AttributeError):
        return
    found = name if os.sep in name else _which(name, path=path)
    real = os.path.realpath(found) if found else ""
    # The installation is never a test's own, wherever the link to it lies.
    if not real.startswith(INSTALLATION):
        if {os.path.basename(name), os.path.basename(real)}.isdisjoint(PROGRAMS):
            return
        if any(real and Path(real).is_relative_to(folder) for folder in OWN):
            return
    test = os.environ.get("PYTEST_CURRENT_TEST", "while loading the tests")
    reached.append(f"starts {name} ({test})")
    raise FileNotFoundError(2, "the tests do not start the machine's own programs", name)


def _audit(event: str, args: tuple[object, ...]) -> None:
    if event == "subprocess.Popen":
        _program(args[0], args[3])
    elif event in ("os.exec", "os.posix_spawn"):
        _program(args[0], args[2])
    if event not in _EVENTS:
        return
    if event == "socket.connect":
        _check(args[1] if isinstance(args[1], str) else None)
        return
    for value in args[: 2 if event == "os.rename" else 1]:
        _check(value)


def watch() -> None:
    """Once per process; an audit hook cannot be taken away again."""
    for name in ("stat", "lstat", "access"):
        original = getattr(os, name)

        def checked(path, *args, _original=original, **kwargs):
            _check(path)
            return _original(path, *args, **kwargs)

        setattr(os, name, checked)
    sys.addaudithook(_audit)


def redirect(folder: Path) -> None:
    """Point the installation's paths into `folder`, which nothing creates up front."""
    # The agent's socket is read when `opstend.agent` is imported, and by subprocesses.
    os.environ["OPSTEND_AGENT_SOCKET"] = str(folder / "run" / "agent.sock")

    from opstend import config, directory_serve
    from opstend.security import scanner_trust
    from opstend.updates import selfupdate
    from opstend.workloads import bootgate

    bootgate.WITHHELD = folder / "run" / bootgate.WITHHELD.name
    bootgate.TO_START = folder / "run" / bootgate.TO_START.name
    bootgate.RULES_FAILED = folder / "run" / bootgate.RULES_FAILED.name

    etc, data, opt = folder / "etc", folder / "var", folder / "opt"
    # Inner models first: rebuilding takes over what the inner ones hold at that moment.
    for model, field, value in (
        (config.ClusterConfig, "join_token_file", etc / "secrets" / "join-token"),
        (config.LinuxIntegration, "ssh_key_file", etc / "secrets" / "ssh_ed25519"),
        (config.LinuxIntegration, "known_hosts", etc / "known_hosts"),
        (config.Config, "data_dir", data),
    ):
        model.model_fields[field].default = str(value)
    for model in (
        config.ClusterConfig,
        config.LinuxIntegration,
        config.Integrations,
        config.Config,
    ):
        model.model_rebuild(force=True)
    directory_serve.INSTALLED = etc / directory_serve.INSTALLED.name
    scanner_trust.OPERATOR = etc / scanner_trust.OPERATOR.name
    # Bound when the functions were made, so the default itself is replaced.
    selfupdate.read_result.__defaults__ = (opt,)
    selfupdate.announced.__defaults__ = (opt, *selfupdate.announced.__defaults__[1:])
