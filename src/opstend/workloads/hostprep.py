"""Prepare a Linux host for isolated containers (run as root by the agent).

Idempotent: installs Podman when it is missing, creates the unprivileged
``containers`` system user and gives it a subordinate ID range, so every
container runs in its own user namespace (``--userns=auto``) and root inside a
container is an unprivileged user on the host.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

USER = "containers"
# 2^31 .. 2^32-1: far above regular users; --userns=auto carves per-container slices from it.
RANGE = (2147483647, 2147483648)

INSTALL = [
    ("apt-get", ["apt-get", "install", "-y", "--no-install-recommends", "podman"]),
    ("dnf", ["dnf", "install", "-y", "podman"]),
    ("zypper", ["zypper", "--non-interactive", "install", "podman"]),
    ("apk", ["apk", "add", "--no-cache", "podman"]),
    ("pacman", ["pacman", "-S", "--noconfirm", "--needed", "podman"]),
]


def _run(argv: list[str]) -> None:
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C"}
    subprocess.run(argv, check=True, env=env, stdout=subprocess.DEVNULL)


def ensure_podman() -> str:
    if shutil.which("podman"):
        return "podman present"
    for tool, argv in INSTALL:
        if shutil.which(tool):
            if tool == "apt-get":
                _run(["apt-get", "update", "-q"])
            _run(argv)
            return "podman installed"
    raise RuntimeError("no supported package manager found to install podman")


def ensure_user() -> str:
    try:
        import pwd

        pwd.getpwnam(USER)
        return "user present"
    except KeyError:
        pass
    if shutil.which("useradd"):
        _run(["useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin", USER])
    else:  # busybox (Alpine)
        _run(["adduser", "-S", "-D", "-H", "-s", "/sbin/nologin", USER])
    return "user created"


def ensure_range(path: Path) -> str:
    lines = path.read_text().splitlines() if path.exists() else []
    if any(line.split(":", 1)[0] == USER for line in lines):
        return f"{path.name} present"
    with path.open("a") as fh:
        fh.write(f"{USER}:{RANGE[0]}:{RANGE[1]}\n")
    path.chmod(0o644)
    return f"{path.name} added"


def ensure_restart() -> str:
    """Start containers with --restart=always again after a reboot."""
    if shutil.which("systemctl") and Path("/run/systemd/system").exists():
        subprocess.run(
            ["systemctl", "enable", "podman-restart.service"],  # noqa: S607
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return "restart after boot via podman-restart.service"
    if shutil.which("rc-update"):
        subprocess.run(
            ["rc-update", "add", "podman", "default"],  # noqa: S607
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return "restart after boot via OpenRC"
    return "no init system to restart containers after boot"


def prepare() -> list[str]:
    if os.geteuid() != 0:
        raise PermissionError("must run as root")
    return [
        ensure_podman(),
        ensure_user(),
        ensure_range(Path("/etc/subuid")),
        ensure_range(Path("/etc/subgid")),
        ensure_restart(),
    ]
