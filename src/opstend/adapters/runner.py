"""Run local programs safely.

Commands are argument lists, never shell strings. Only programs on the
allowlist can run, with a timeout and a bounded output size. Remote Linux
hosts use the same runner through SSH with a pinned host key.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from opstend.core.inflight import counted

ALLOWED = {
    # inventory
    "uname",
    "cat",
    "hostnamectl",
    "ip",
    "lsblk",
    "df",
    "find",  # the device files of the host, in one fixed form (agent_rules)
    "nproc",
    "free",
    "lscpu",
    # packages
    "apt-get",
    "apt",
    "dpkg-query",
    "dnf",
    "yum",
    "rpm",
    "zypper",
    "apk",
    "pacman",
    "needs-restarting",
    "checkupdates",
    "snapper",  # the way back of a host update on openSUSE (updates.host_way_back)
    # services and init
    "systemctl",
    "reboot",
    "rc-service",
    "rc-update",
    "journalctl",
    "loginctl",
    "systemd-inhibit",
    # workloads
    "podman",
    "docker",
    "virsh",
    "qemu-img",  # this and the next three: only `--version` (agent_rules)
    "genisoimage",
    "xorriso",
    "mkisofs",
    "qm",
    "pct",
    "pvesh",
    "pvecm",
    # security and backup
    "trivy",
    "restic",
    "proxmox-backup-client",
    "nft",
    "sshd",
    "ss",
    # network
    "wg",
    "udevadm",
    "nvidia-smi",
    "bridge",
    "ethtool",
    "lldpctl",
    "virt-clone",
    "env",
    # self
    "opstend",
}


class CommandError(RuntimeError):
    def __init__(self, argv: list[str], code: int, stderr: str) -> None:
        super().__init__(f"{argv[0]} exited with {code}: {stderr.strip()[:300]}")
        self.argv = argv
        self.code = code
        self.stderr = stderr


@dataclass
class Result:
    argv: list[str]
    code: int
    stdout: str
    stderr: str
    stopped: bool = False  # ended on request, not by itself
    # What the agent says about a package run (`packages.heard`).
    about: dict[str, object] | None = None


@dataclass
class Runner:
    """Local runner. Set `ssh` to run on a remote host instead."""

    ssh: list[str] | None = None
    timeout: float = 120.0
    max_output: int = 8 * 1024 * 1024
    env: dict[str, str] = field(default_factory=lambda: {"LC_ALL": "C", "LANG": "C"})

    def available(self, program: str) -> bool:
        return self.ssh is not None or shutil.which(program) is not None

    @property
    def machine(self) -> str | None:
        """Where a command may go on running after the service stopped: None means it
        ends with it, "ssh" that nobody can ask about it."""
        return "ssh" if self.ssh else None

    async def commands(self, key: str, stop: bool = False, seal: bool = False) -> list[bool] | None:
        """The commands of this key under way, each saying whether it may be stopped;
        with `stop`, those are stopped first. With `seal`, no further command of this key
        starts on the machine from now on. None: this machine cannot say (or seal)."""
        return None

    # What the agent adds to watch a command (`agent_commands.TrackedRunner`).
    def _own_group(self) -> bool:
        return False

    def _environment(self) -> dict[str, str]:
        return {}

    def _started(self, proc: asyncio.subprocess.Process, limit: float) -> None:
        pass

    def _kill(self, proc: asyncio.subprocess.Process) -> None:
        proc.kill()

    async def _finished(self, proc: asyncio.subprocess.Process) -> bool:
        return False

    @counted
    async def run(
        self,
        argv: list[str],
        *,
        check: bool = True,
        input_data: bytes | None = None,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
    ) -> Result:
        if not argv or not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
            raise ValueError("argv must be a non-empty list of strings")
        program = os.path.basename(argv[0])
        if program not in ALLOWED:
            raise PermissionError(f"{program} is not on the command allowlist")
        if any("\x00" in a for a in argv):
            raise ValueError("NUL byte in argument")
        extra = {**self.env, **(env or {}), **self._environment()}
        if self.ssh:
            # ssh hands the command to the remote login shell as one string, so every
            # argument is quoted to keep it a single literal word there.
            remote = ["env", *(f"{k}={v}" for k, v in extra.items()), *argv]
            full = [*self.ssh, "--", shlex.join(remote)]
        else:
            full = argv
        proc = await asyncio.create_subprocess_exec(
            *full,
            stdin=asyncio.subprocess.PIPE if input_data is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={"PATH": os.environ.get("PATH", "/usr/sbin:/usr/bin:/sbin:/bin"), **extra},
            start_new_session=self._own_group(),
        )
        limit = timeout or self.timeout
        if program == "podman" and not self.ssh:
            _not_inherited(proc.pid)
        self._started(proc, limit)
        stopped = False
        try:
            out, err = await asyncio.wait_for(proc.communicate(input_data), limit)
        except TimeoutError:
            self._kill(proc)
            await proc.wait()
            raise CommandError(argv, -1, "timed out") from None
        finally:
            stopped = await self._finished(proc)
        if len(out) > self.max_output:
            out = out[: self.max_output]
        result = Result(
            argv,
            proc.returncode or 0,
            out.decode(errors="replace"),
            err.decode(errors="replace"),
            stopped,
        )
        if check and result.code != 0 and not stopped:
            raise CommandError(argv, result.code, result.stderr)
        return result


def _not_inherited(
    pid: int,
    order: Path = Path("/etc/opstend/memory-guard.json"),
    proc: Path = Path("/proc"),
) -> None:
    """With OpsTend's memory order on, OpsTend is ended late, and a container takes the
    value of the podman that starts it: give that one the kernel's own again. The ranker
    gives the container its class within half a minute."""
    if not order.is_file():
        return
    with contextlib.suppress(OSError, ValueError):  # it ended meanwhile, or no /proc
        if int((proc / "self/oom_score_adj").read_text()) < 0:
            (proc / str(pid) / "oom_score_adj").write_text("0\n")


def ssh_prefix(host: str, user: str, key_path: str, known_hosts: str, port: int = 22) -> list[str]:
    """SSH with a pinned host key. Unknown or changed keys are refused."""
    return [
        "ssh",
        "-p",
        str(port),
        "-i",
        key_path,
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={known_hosts}",
        "-o",
        "ConnectTimeout=10",
        f"{user}@{host}",
    ]
