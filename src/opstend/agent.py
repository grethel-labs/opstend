"""Privileged host agent.

The web app, API and automation run as the unprivileged `opstend` user. Only
this small agent runs as root. It listens on a Unix socket that only the
`opstend` user may use (checked with SO_PEERCRED), accepts argument lists,
checks them against the command allowlist and a short deny list, runs them
without a shell and returns the result. Every request is logged.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import json
import logging
import os
import pwd
import re
import shutil
import signal
import socket
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from opstend import agent_places, agent_rules, distro_profiles, packages
from opstend.adapters.runner import ALLOWED, CommandError, Result, Runner
from opstend.agent_commands import Registry, TrackedRunner, remove_folders
from opstend.core import inflight
from opstend.core.inflight import counted
from opstend.workloads.backends.podman_restart import Restarts, start_command


class _Copying(Exception):
    """A start on data that a copy is writing into."""


class _NotAttached(Exception):
    """There is no package run to wait for."""


log = logging.getLogger("opstend.agent")

LISTEN = Path("/run/opstend/agent.sock")  # where the agent listens, always
# Where the service finds the agent. The cluster tests point it at a stand-in agent that
# answers like Podman; the agent itself never reads it.
SOCKET = Path(os.environ.get("OPSTEND_AGENT_SOCKET") or LISTEN)
MAX_REQUEST = 1024 * 1024
MAX_ANSWER = 64 * 1024 * 1024
IMPORT_LINGER = 10.0  # seconds a failed import waits for its sender to stop
# Fixed `opstend` subcommands that run as root; their input is validated there.
OPSTEND_COMMANDS = (
    "prepare-containers",
    "id-range-widen",  # JSON on stdin, worked out again and compared there
    "ssh-keys-only",
    "proxmox-repositories",
    "vpn-apply",
    "vpn-status",
    "vpn-keygen",
    "service-address",
    "isolate",
    "container-dns",
    "container-dns-check",
    "router-apply",
    "entry-apply",
    "entry-forward-apply",
    "uses-apply",
    "reach-probe",
    "ingress-probe",
    "entry-requests",
    "entry-certificate",
    "backup-delete",
    "backup-store",
    "volume-room",
    "volume-aside",  # JSON on stdin, checked there
    "storage-mounts",  # reads only: are the disks of the volumes mounted
    "volume-owner",
    "offsite",
    "build-source",
    "host-zfs-boot",
    "proxmox-token",
    "proxmox-firewall",
    "resolver-apply",
    "directory-vm",
    "core-guest",
    "guest-vm",
    "libvirt-vm",
    "guest-forward",
    "config-address",
    "lxc-guest",
    "directory-serve",
    "realm-apply",
    "openbao-rights",
    "memory-facts",  # reads only: who holds the memory of the host
    "memory-guard-apply",  # JSON on stdin, checked there
    "storage-facts",  # reads only: how the disks of the host are divided
)

# OpsTend's Proxmox API token names (onboarding.proxmox.TOKEN_NAMES; the agent stays free
# of the onboarding code).
PROXMOX_TOKEN_NAME = re.compile(r"opstend(-[0-9]{14})?")


async def _discard(reader: asyncio.StreamReader, seconds: float) -> None:
    """Read and drop what still arrives, until the sender closes or `seconds` passed."""
    try:
        async with asyncio.timeout(seconds):
            while await reader.read(256 * 1024):
                pass
    except (TimeoutError, OSError):
        pass


def _restarts(argv: object) -> bool:
    """Whether the command restarts or turns off the computer."""
    if not isinstance(argv, list) or not argv:
        return False
    if argv[0] in ("reboot", "poweroff", "halt", "shutdown"):
        return True
    return argv[0] == "systemctl" and bool({"reboot", "poweroff", "halt"} & set(argv[1:]))


def _insists(argv: object) -> bool:
    return isinstance(argv, list) and argv[1:] == agent_rules.RESTART_ANYWAY


def _left(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
    """Whether who asked has closed the connection."""
    return reader.at_eof() or writer.is_closing()


def check(argv: list[str]) -> None:
    """Refuse what would let the service user do more as root than OpsTend does; the
    rules per program are in `agent_rules`.
    """
    if not argv or not all(isinstance(a, str) for a in argv):
        raise PermissionError("argv must be a list of strings")
    # Programs are named and found on root's search path. A path could name a file the
    # service user wrote; only OpsTend's own command, which belongs to root, is given so.
    if "/" in argv[0] and argv[0] != agent_rules.OWN_COMMAND:
        raise PermissionError("programs are named, not given as a path")
    prog = os.path.basename(argv[0])
    if prog == "opstend" and argv[1:2] == ["self-update"]:
        rest = argv[2:]
        if rest[-1:] == ["--background"]:
            rest = rest[:-1]
        if rest and not (
            len(rest) == 2
            and rest[0] == "--version"
            and re.fullmatch(r"[0-9][0-9a-z.-]{0,31}", rest[1])
        ):
            raise PermissionError("self-update accepts only --version <version> [--background]")
        return
    if prog == "opstend" and len(argv) == 2 and argv[1] in OPSTEND_COMMANDS:
        return
    if prog == "opstend" and argv[1:] in (
        ["memory-guard-apply", "--inspect"],  # both read only
        ["memory-facts", "--events"],
        ["memory-facts", "--quick"],
    ):
        return
    if prog == "opstend" and argv[1:3] == ["proxmox-token", "--prune"]:
        # The one input: which of OpsTend's own token names to keep (`proxmox.hostside`).
        if len(argv) == 4 and PROXMOX_TOKEN_NAME.fullmatch(argv[3]):
            return
        raise PermissionError("proxmox-token accepts only --prune <one of OpsTend's token names>")
    if prog not in ALLOWED or prog == "opstend":
        raise PermissionError(f"{prog} is not allowed through the agent")
    agent_rules.check(prog, argv[1:])


NEEDRESTART = Path("/etc/needrestart/conf.d/opstend.conf")
KEEP_RUNNING = """# Written by OpsTend. needrestart (Ubuntu, Debian) restarts services right after
# a package update, while apt is still running. Restarting OpsTend then cuts off the
# update it is carrying out; restarting its agent would stop apt halfway.
$nrconf{override_rc}{qr(^opstend(-agent)?\\.service$)} = 0;
"""


def keep_running_through_updates(path: Path = NEEDRESTART) -> None:
    """Also before needrestart is installed: the update that brings it counts too."""
    if path == NEEDRESTART and not shutil.which("apt-get"):
        return
    try:
        if path.exists() and path.read_text() == KEEP_RUNNING:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(KEEP_RUNNING)
        path.chmod(0o644)
    except OSError as exc:
        log.warning("could not tell needrestart to leave OpsTend running: %s", exc)


def complete_distro_profiles() -> None:
    """Let the distribution's own tools do their work under its AppArmor profiles
    (`distro_profiles`); a failure never stops the agent."""
    try:
        for line in distro_profiles.complete_profiles():
            log.info("%s", line)
    except Exception as exc:  # the agent must start regardless
        log.warning("could not complete the distribution's AppArmor profiles: %s", exc)


def peer_uid(sock: socket.socket) -> int:
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", creds)
    return int(uid)


@dataclass
class Agent:
    user: str = "opstend"
    path: Path = LISTEN
    runner: Runner | None = None
    # Interactive root consoles for administrators. Set `agent: {consoles: false}` in
    # /etc/opstend/opstend.yaml (owned by root) to forbid them on this host.
    consoles: bool = True
    _registry: Registry | None = None
    # By volume: the key of the job writing into it now, and the task that does. Held only
    # while an import runs; a restart of the agent ends its writing processes too.
    imports: dict[str, tuple[str, asyncio.Task[Any]]] = field(default_factory=dict)
    # Starts crashed containers again where Podman does not; made by `serve`.
    restarts: Restarts | None = None
    # None: found out. False: there is no systemd (as in the tests).
    systemd: bool | None = None
    # So that two requests never both find nothing running and start side by side.
    starting: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def runs(self) -> Path:
        """What package runs leave; an agent on a socket of its own (tests) keeps them
        beside it."""
        return packages.RUNS if self.path == LISTEN else self.path.parent / "runs"

    @property
    def registry(self) -> Registry:
        """Beside the socket, in a folder only root writes to."""
        if self._registry is None:
            self._registry = Registry(self.path.parent / "commands.json")
        return self._registry

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        sock = writer.get_extra_info("socket")
        fetched = ""  # a package run whose answer goes out here
        try:
            uid = peer_uid(sock)
            allowed = {0, pwd.getpwnam(self.user).pw_uid}
            if uid not in allowed:
                raise PermissionError(f"uid {uid} may not use the agent")
            line = await reader.readline()
            if len(line) > MAX_REQUEST:
                raise ValueError("request too large")
            req = json.loads(line)
            if req.get("op") == "shell":
                if not self.consoles:
                    raise PermissionError("consoles are turned off on this host (agent.consoles)")
                from opstend.console import run_shell

                log.info("agent shell on %s: %s", req.get("target"), str(req.get("command"))[:200])
                shell_out = await run_shell(
                    str(req.get("target", "")),
                    str(req.get("command", "")),
                    float(req.get("timeout") or 60),
                )
                writer.write(json.dumps(shell_out).encode() + b"\n")
                await writer.drain()
                writer.close()
                return
            if req.get("op") == "pty":
                if not self.consoles:
                    raise PermissionError("consoles are turned off on this host (agent.consoles)")
                from opstend.console import serve_pty

                log.info("agent console %s opened", req.get("target"))
                await serve_pty(req, reader, writer)
                log.info("agent console %s closed", req.get("target"))
                writer.close()
                return
            if req.get("op") == "commands":
                wanted = req.get("key")
                if not isinstance(wanted, str) or not wanted:
                    raise ValueError("a key is needed")
                if req.get("seal") is True:  # first: nothing new starts from here on
                    self.registry.seal(wanted)
                if req.get("stop") is True:
                    left = await self.registry.stop(wanted)
                else:
                    left = self.registry.running(wanted)
                starting = [False] * self.registry.starting(wanted)
                found: dict[str, Any] = {"commands": [e.stoppable for e in left] + starting}
                if req.get("seal") is True:
                    found["sealed"] = True
                writer.write(json.dumps(found).encode() + b"\n")
                await writer.drain()
                writer.close()
                return
            if req.get("op") == "volume":
                # A copy writes data: refused for a sealed job, and counted as under way
                # until it is over.
                key = req.get("key")
                with (
                    self.registry.accepting(key)
                    if isinstance(key, str) and key
                    else contextlib.nullcontext()
                ):
                    await self._volume(req, reader, writer)
                writer.close()
                return
            if req.get("op") == "attach":
                # Who lost the connection while waiting asks for the run it asked for,
                # never for a new one. No `argv`: an agent of an earlier version, which
                # does not know this, refuses it instead of running it.
                command = list(req["command"])
                check(command)
                key = str(req.get("key") or "")
                run_id = packages.find(command, key, self.runs)
                if run_id is None:
                    raise _NotAttached
                answer = await self._answer(run_id, command)
                writer.write(json.dumps(answer).encode() + b"\n")
                await writer.drain()
                if not _left(reader, writer):
                    packages.delivered(run_id, self.runs)
                writer.close()
                return
            key = req.get("key")
            if req.get("anyway") is not True and _insists(req.get("argv")):
                no = {"error": "only a restart a person insists on passes inhibitor locks"}
                writer.write(json.dumps(no).encode() + b"\n")
                await writer.drain()
                writer.close()
                return
            if _restarts(req.get("argv")) and req.get("anyway") is not True:
                if held := await asyncio.to_thread(packages.busy, self.runs):
                    log.warning("agent refused a restart: packages are worked on")
                    text = "packages are being worked on; not restarted"
                    refused = {"code": 1, "stdout": "", "stderr": text, "about": {"busy": held}}
                    writer.write(json.dumps(refused).encode() + b"\n")
                    await writer.drain()
                    writer.close()
                    return
            accepted = (
                self.registry.accepting(key)
                if isinstance(key, str) and key
                else contextlib.nullcontext(None)
            )
            with accepted as noted:
                argv = req["argv"]
                check(argv)
                env = agent_rules.allowed_env(req.get("env") or {})
                env.update(agent_rules.build_environment(argv))
                runner = self.runner or Runner()
                # A container takes volumes only from one that has no folders of the host.
                for source in agent_rules.volume_sources(argv):
                    seen = await runner.run(
                        [argv[0], "container", "inspect", "--format", "{{json .Mounts}}", source],
                        check=False,
                        timeout=30,
                    )
                    agent_rules.check_volume_source(source, seen.code, seen.stdout)
                if name := agent_rules.renamed(argv):
                    seen = await runner.run(
                        [
                            argv[0],
                            "container",
                            "inspect",
                            "--format",
                            "{{json .Config.Labels}}",
                            name,
                        ],
                        check=False,
                        timeout=30,
                    )
                    agent_rules.check_renamed(name, seen.code, seen.stdout)
                stdin = base64.b64decode(req["stdin"]) if req.get("stdin") else None
                if self.imports and await self._starts_on_a_copy(argv, stdin, runner):
                    raise _Copying
                if self.runner is None and isinstance(req.get("key"), str) and req["key"]:
                    runner = TrackedRunner(
                        registry=self.registry,
                        key=req["key"],
                        stoppable=req.get("stoppable") is True,
                        noted=noted,
                    )
                limit = float(req.get("timeout") or 120)
                out: dict[str, Any] | None = None
                if self.runner is None and stdin is None and packages.changes_packages(argv):
                    job = key if isinstance(key, str) else ""
                    gone = functools.partial(_left, reader, writer)
                    out = await self._package_run(argv, env, limit, job, noted, gone)
                    fetched = out.pop("run", "") if out else ""
                if self.restarts:
                    await self.restarts.saw(argv)
                if out is None:
                    with agent_places.ready(argv) as command:
                        result = await runner.run(
                            command, check=False, timeout=limit, env=env, input_data=stdin
                        )
                    stdout = result.stdout
                    if self.restarts:
                        stdout = self.restarts.answer(argv, stdout)
                    out = {"code": result.code, "stdout": stdout, "stderr": result.stderr}
                    if result.stopped:
                        out["stopped"] = True
                log.info("agent ran %s -> %s", argv[:3], out["code"])
        except FileNotFoundError as exc:
            # Like a shell: a program that is not installed exits with 127.
            out = {"code": 127, "stdout": "", "stderr": f"{exc.filename}: not installed"}
        except (TimeoutError, CommandError):
            out = {"code": 124, "stdout": "", "stderr": "timed out"}
        except _NotAttached:
            out = {"error": "no package run to wait for", "unknown_run": True}
        except _Copying:
            log.warning("agent refused a start: a copy writes into its data")
            out = {"error": inflight.copying_here(), "busy": True}
        except (PermissionError, ValueError, KeyError) as exc:
            log.warning("agent refused request: %s", exc)
            out = {"error": str(exc)}
        except Exception as exc:  # never leave the client without an answer
            log.exception("agent failed")
            out = {"code": 1, "stdout": "", "stderr": f"agent error: {type(exc).__name__}"}
        writer.write(json.dumps(out).encode() + b"\n")
        await writer.drain()
        # Whoever is gone by now asks again: the result stays for that (`attach`).
        if fetched and not _left(reader, writer):
            packages.delivered(fetched, self.runs)
        writer.close()

    async def _package_run(
        self,
        argv: list[str],
        env: dict[str, str],
        limit: float,
        key: str,
        noted: Callable[[], None] | None,
        gone: Callable[[], bool],
    ) -> dict[str, Any] | None:
        """A command that changes packages, run so that a restart of this agent does not
        cut it off. None where that cannot be: then it runs like every other."""
        env = {"PATH": os.environ.get("PATH", "/usr/sbin:/usr/bin:/sbin:/bin"), **env}
        async with self.starting:
            run_id = await asyncio.to_thread(packages.find, argv, key, self.runs)
            if run_id is not None:
                log.info("agent takes the run of %s that is there", argv[:3])
            elif gone():  # nothing starts that nobody waits for
                raise ConnectionError("who asked is gone")
            else:
                packages.sweep(self.runs)
                run_id = packages.new_id()
                start = functools.partial(
                    packages.start,
                    run_id,
                    argv,
                    env,
                    limit,
                    self.runs,
                    key=key,
                    systemd=self.systemd,
                )
                if not await asyncio.to_thread(start):
                    log.warning("no run of its own for %s: run like any command", argv[:3])
                    return None
        out = await self._answer(run_id, argv, key=key, limit=limit, noted=noted)
        return out | {"run": run_id}

    async def _answer(
        self,
        run_id: str,
        argv: list[str],
        *,
        key: str = "",
        limit: float = 0,
        noted: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """How a package run ended. For a job (`key`) it counts as its command while it
        runs, also for an agent started anew."""
        ident = ""
        if key and (pid := await asyncio.to_thread(packages.main_pid, run_id, self.runs)):
            ident = self.registry.add(key, pid, False, limit + packages.GENTLE_FOR)
        if noted is not None:
            noted()
        try:
            done = await packages.await_end(run_id, self.runs)
        finally:
            if ident:
                self.registry.remove(ident)
        out: dict[str, Any] = {"code": done.code, "stdout": done.stdout, "stderr": done.stderr}
        return out | ({"about": done.about} if done.about else {})

    def volume_command(self, direction: str, volume: str) -> list[str]:
        from opstend.workloads.plan import OPSTEND

        return [OPSTEND, f"volume-{direction}", volume]

    async def _starts_on_a_copy(self, argv: list[str], stdin: bytes | None, runner: Runner) -> bool:
        """Whether the command would start a container on data a copy is writing. Where
        that cannot be said, it counts as if it would."""
        if os.path.basename(argv[0]) == "opstend" and argv[1:] == ["lxc-guest"]:
            return self._starts_a_guest_on_a_copy(stdin or b"")
        found = agent_rules.starts(argv)
        if found is None:
            return False
        containers, words = found
        if "*" in containers or set(self.imports) & set(words):
            return True
        mounted: set[str] = set()
        look = "{{range .Mounts}}{{.Name}} {{end}}"
        for name in containers:
            seen = await runner.run(
                [argv[0], "container", "inspect", "--format", look, name],
                check=False,
                timeout=30,
            )
            if seen.code == 0:
                mounted |= set(seen.stdout.split())
            elif not agent_rules.no_such_container(seen.stderr):
                return bool(self.imports)
        return bool(set(self.imports) & mounted)  # the copies under way now, not before

    def _starts_a_guest_on_a_copy(self, stdin: bytes) -> bool:
        """The same for the containers of Proxmox, which `opstend lxc-guest` starts. A
        copy names the one it writes into (`lxc:<container>/<volume>`)."""
        from opstend.workloads.transfer import LXC_VOLUME

        held = {m[1] for volume in self.imports if (m := LXC_VOLUME.fullmatch(volume))}
        starts = agent_rules.lxc_starts(stdin)
        return bool(held) and ("*" in starts or bool(held & starts))

    async def _take_volume(self, volume: str, key: str) -> bool:
        """One import writes a volume at a time. The same job asking again (its connection
        to this node broke off) replaces its own: that one is ended, and its writing
        process is gone before the new one begins. Anybody else is turned away."""
        while held := self.imports.get(volume):
            if not key or held[0] != key:
                return False
            if not held[1].cancelling():
                held[1].cancel()
            await asyncio.wait([held[1]])
        task = asyncio.current_task()
        assert task is not None  # noqa: S101 - we are in one
        self.imports[volume] = (key, task)  # no await since it was seen free
        return True

    async def _volume(
        self,
        req: dict[str, Any],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Stream a workload volume out of or into this host (`opstend volume-*`)."""
        from opstend.builder.hostside import IMAGE
        from opstend.workloads.transfer import BACKUP, LXC_VOLUME, VOLUME

        direction, volume = req.get("direction"), str(req.get("volume", ""))
        size = int(req.get("options", 0))
        known = (
            VOLUME.fullmatch(volume)
            or BACKUP.fullmatch(volume)
            or LXC_VOLUME.fullmatch(volume)
            or IMAGE.fullmatch(volume)
        )
        if direction not in ("export", "import") or not known:
            raise PermissionError("invalid volume copy request")
        if not 0 < size <= MAX_ANSWER:
            raise ValueError("invalid options size")
        options = await reader.readexactly(size)
        if direction == "export":
            await self._copy(direction, volume, options, reader, writer)
            return
        if not await self._take_volume(volume, str(req.get("key") or "")):
            log.warning("agent volume import %s refused: one is under way", volume)
            reply = {"error": inflight.copying_here(), "busy": True}
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()
            await _discard(reader, IMPORT_LINGER)
            return
        try:
            await self._copy(direction, volume, options, reader, writer)
        except asyncio.CancelledError:
            writer.close()  # whoever sent it is answered by the end of the connection
            raise
        finally:
            # After the writing process is gone: `_copy` waits for it in any case. A
            # restart of the agent ends it as well: systemd stops the whole group; under
            # OpenRC its input ends, and without the manifest it deletes nothing
            # (`transfer.receive`). What it had read already it still writes.
            if self.imports.get(volume, ("", None))[1] is asyncio.current_task():
                del self.imports[volume]

    async def _copy(
        self,
        direction: str,
        volume: str,
        options: bytes,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        from opstend.workloads import transfer

        log.info("agent volume %s %s started", direction, volume)
        proc = await asyncio.create_subprocess_exec(
            *self.volume_command(direction, volume),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,  # so that what it starts can be ended with it
        )
        if proc.stdin is None or proc.stdout is None or proc.stderr is None:
            raise RuntimeError("no pipes to the volume process")
        errors = asyncio.create_task(proc.stderr.read())
        try:
            proc.stdin.write(options)
            if direction == "export":
                proc.stdin.close()
                while chunk := await proc.stdout.read(256 * 1024):
                    writer.write(chunk)
                    await writer.drain()
                code = await proc.wait()
                if code:  # the stream has no manifest then, so the receiver rejects it
                    log.warning(
                        "volume export failed: %s", (await errors).decode()[-transfer.ERROR_SIZE :]
                    )
            else:
                answer = asyncio.create_task(proc.stdout.read())
                try:
                    while chunk := await reader.read(256 * 1024):
                        proc.stdin.write(chunk)
                        await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the import stopped, or its sender did; the answer says which
                proc.stdin.close()
                code = await proc.wait()
                if code:
                    text = (await errors).decode(errors="replace").strip().splitlines()
                    reply = {
                        "error": (text[-1] if text else f"import exited with {code}")[
                            : transfer.PASSED_ON
                        ]
                    }
                else:
                    reply = json.loads(await answer)
                writer.write(json.dumps(reply).encode() + b"\n")
                await writer.drain()
                if code:
                    # The sender may still be sending: it reads the answer and stops. Closed
                    # at once, its connection would be reset before it could read why.
                    await _discard(reader, IMPORT_LINGER)
        finally:
            if proc.returncode is None:
                # With all it started: that would write on, and holds the pipes, which
                # Python 3.12 waits for before it says the process is gone.
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                if direction == "export":
                    # Stopped by its reader: what the process still wrote is read to the
                    # end, or Python 3.12 waits for the pipe and never reaps it.
                    with contextlib.suppress(Exception):
                        await proc.stdout.read()
                await proc.wait()
        log.info("agent volume %s %s -> %s", direction, volume, proc.returncode)

    async def serve(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.path.unlink()
        # The socket is made under another name and moved into place once it is the
        # service's: nobody ever finds one it may not open yet.
        made = self.path.with_name(f".{self.path.name}.new")
        made.unlink(missing_ok=True)
        # Before anybody can start a command, which would make a folder of its own.
        stale = self.registry.stale() if os.geteuid() == 0 else []
        server = await asyncio.start_unix_server(
            self.handle, path=str(made), limit=MAX_REQUEST + 1024
        )
        service = pwd.getpwnam(self.user)
        # The socket belongs to the service user and nobody else may open it. The
        # directory stays root's, so the service cannot replace the socket. Its mode
        # (the service's group may pass through) is set by systemd or OpenRC.
        if os.geteuid() == 0:
            os.chown(self.path.parent, 0, service.pw_gid)
            os.chown(made, service.pw_uid, service.pw_gid)
        os.chmod(made, 0o600)
        os.replace(made, self.path)
        if os.geteuid() == 0:
            keep_running_through_updates()
            await asyncio.to_thread(remove_folders, stale)
            await asyncio.to_thread(complete_distro_profiles)
            await asyncio.to_thread(release_container_mounts)
        log.info("agent listening on %s", self.path)
        watchers = (
            [
                asyncio.create_task(w())
                for w in (self._vpn_watchdog, self._isolation_watchdog, self._forwarder_health)
            ]
            if os.geteuid() == 0
            else []
        )
        if os.geteuid() == 0:
            self.restarts = self._restarter()
            watchers.append(asyncio.create_task(self.restarts.watch()))
        async with server:
            try:
                await server.serve_forever()
            finally:
                for watcher in watchers:
                    watcher.cancel()

    def _restarter(self) -> Restarts:
        """What the watcher of crashed containers runs: its own fixed commands, not a
        request's. A start on data a copy writes into is refused as everybody else's is."""
        runner = self.runner or Runner()

        async def run(argv: list[str]) -> Result:
            return await runner.run(argv, check=False, timeout=120)

        async def writes(name: str) -> bool:
            if not self.imports:
                return False
            return await self._starts_on_a_copy(start_command(name), None, runner)

        return Restarts(run, writes)

    async def _isolation_watchdog(self, every: float = 30.0) -> None:
        """Build the workload firewall anew once the agent runs, then put it back if
        something removed it (a reload, a flush).

        The agent starts after every reboot, after every update to a new release (the
        update restarts it last) and after a restart of its own. A table that is there
        may still be stale: an earlier release built it, or it misses what changed since.
        So the first round always rebuilds it from what is there now, and tries again
        every round until that worked once.
        """
        from opstend.workloads import forwarding, isolation

        bridges = forwarding.Forwarding()
        rebuilt = False
        while True:
            try:
                if not rebuilt:
                    done = await asyncio.to_thread(isolation.apply)
                    rebuilt = True
                    log.info("workload firewall rebuilt at start: %s", done)
                elif await asyncio.to_thread(isolation.repair):
                    log.warning("the workload firewall was missing and is restored")
            except Exception:
                log.exception("could not check the workload firewall")
            try:
                await asyncio.to_thread(bridges.check)
            except Exception:
                log.exception("could not check the bridges of the application networks")
            await asyncio.sleep(every)

    async def _forwarder_health(self) -> None:
        """Once at start (after every update): forwarders made by earlier versions get
        their health checked now and then, like new ones (see ingress)."""
        from opstend.workloads import ingress

        try:
            changed = await asyncio.to_thread(ingress.schedule_health_checks)
        except Exception:
            log.exception("could not check the health check of the forwarders")
            return
        if changed:
            log.info("forwarders now checked every %s: %s", ingress.HEALTH_EVERY, changed)

    async def _vpn_watchdog(self) -> None:
        """On external hosts: keep the VPN pointed at a live endpoint (see vpn.system)."""
        import time

        from opstend.vpn.system import Watchdog

        dog = Watchdog()
        while True:
            await asyncio.sleep(5)
            try:
                reset = await asyncio.to_thread(dog.check, time.monotonic())
                if reset:
                    log.info("VPN quiet: reset the endpoint of %d peer(s)", len(reset))
            except Exception:
                log.exception("VPN watchdog failed")


class AgentRunner(Runner):
    """Runner used by the unprivileged service: forwards commands to the agent."""

    patience = 10.0  # seconds to wait for an agent that is restarting
    # Seconds to get back to a package run after the agent went while it was waited for.
    rejoin = 180.0
    # A node passing a command on for the leader: what is said about the run goes back
    # as it is (`packages.heard`).
    relay = False

    def __init__(self, path: Path = SOCKET, timeout: float = 120.0) -> None:
        super().__init__(timeout=timeout)
        self.path = path

    async def _connect(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Open the agent's socket. While it restarts, as during an update, it is not
        there for a moment; nothing has been sent yet, so trying again is safe.
        """
        loop = asyncio.get_running_loop()
        until = loop.time() + self.patience
        while True:
            try:
                # Answers carry whole command outputs (up to the runner's limit,
                # JSON-escaped).
                return await asyncio.open_unix_connection(str(self.path), limit=MAX_ANSWER)
            except (FileNotFoundError, ConnectionRefusedError, PermissionError):
                if loop.time() >= until:
                    raise
            await asyncio.sleep(0.2)

    @property
    def machine(self) -> str | None:
        return "local"

    async def commands(self, key: str, stop: bool = False, seal: bool = False) -> list[bool] | None:
        # An agent that does not answer must not hold up who asks.
        async with asyncio.timeout(40 if stop else 5):
            reader, writer = await self._connect()
            try:
                request = {"op": "commands", "key": key, "stop": stop, "seal": seal}
                writer.write(json.dumps(request).encode() + b"\n")
                await writer.drain()
                data = json.loads(await reader.readline() or b"{}")
            finally:
                writer.close()
        found = data.get("commands")  # an agent of an earlier version has no such answer
        if seal and data.get("sealed") is not True:  # nor does it seal
            return None
        return [bool(x) for x in found] if isinstance(found, list) else None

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
        request = {
            "argv": argv,
            "env": env or {},
            "timeout": timeout or self.timeout,
            "stdin": base64.b64encode(input_data).decode() if input_data else None,
        }
        if key := inflight.key():
            request |= {"key": key, "stoppable": inflight.is_stoppable()}
        if inflight.is_anyway():
            request["anyway"] = True
        try:
            data = await self._ask(request)
        except (ConnectionError, OSError) as exc:
            if not packages.changes_packages(argv):
                raise
            data = await self.attach(argv, exc)
        if data.get("busy"):
            raise PermissionError(inflight.copying_here())
        if "error" in data:
            raise PermissionError(data["error"])
        result = Result(
            argv, int(data["code"]), data["stdout"], data["stderr"], bool(data.get("stopped"))
        )
        result.about = data.get("about")
        if not self.relay:
            packages.heard(result.about)
        if check and result.code != 0 and not result.stopped:
            raise CommandError(argv, result.code, result.stderr)
        return result

    async def _ask(self, request: dict[str, Any]) -> dict[str, Any]:
        reader, writer = await self._connect()
        try:
            writer.write(json.dumps(request).encode() + b"\n")
            await writer.drain()
            line = await reader.readline()
        finally:
            writer.close()
        if not line:
            raise ConnectionError("the agent closed the connection without an answer")
        data: dict[str, Any] = json.loads(line)
        return data

    async def attach(self, argv: list[str], lost: Exception) -> dict[str, Any]:
        """The agent went while a package run was waited for; the run goes on. Get back
        to it, or raise what happened."""
        loop = asyncio.get_running_loop()
        until = loop.time() + self.rejoin
        request = {"op": "attach", "command": argv, "key": inflight.key()}
        while True:
            try:
                data = await self._ask(request)
            except (ConnectionError, OSError):
                if loop.time() >= until:
                    raise lost from None
                await asyncio.sleep(1)
                continue
            if "error" in data:  # no such run, or an agent that cannot say
                raise lost
            return data


def release_container_mounts(pve: Path = Path("/etc/pve")) -> None:
    """A copy of a container's data that was ended with the agent leaves the container
    mounted and locked: it could not be started. A trial that ran leaves its containers."""
    if not pve.is_dir():
        return
    from opstend.proxmox import lxc_guest

    try:
        for vmid in lxc_guest.release_mounts(lxc_guest.real_ctx()):
            log.warning("container %s was left mounted by an ended copy; let go", vmid)
    except Exception as exc:  # the agent serves anyway
        log.warning("mounts of containers not checked: %s", exc)
    try:  # a trial that was running ended with the agent
        lxc_guest.clear_trials(lxc_guest.real_ctx())
    except Exception as exc:
        log.warning("containers of ended trials not removed: %s", exc)
    try:
        # Here, so that it is mended before the server is next restarted.
        if given := lxc_guest.restore_ranges(lxc_guest.real_ctx()):
            log.warning("%d ID ranges of containers were missing; given back", len(given))
    except Exception as exc:
        log.warning("ID ranges of containers not checked: %s", exc)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if os.geteuid() != 0:
        log.error("the agent must run as root")
        return 1
    consoles = True
    try:
        from opstend.config import Config

        consoles = Config.load("/etc/opstend/opstend.yaml").agent.consoles
    except Exception:
        log.warning("could not read /etc/opstend/opstend.yaml; consoles stay on")
    from opstend.updates import selfupdate

    try:
        selfupdate.install_scripts(Path("/opt/opstend/current"))
    except OSError:
        log.warning("could not bring the service scripts up to date", exc_info=True)
    asyncio.run(Agent(consoles=consoles).serve())
    return 0
