"""The commands the agent has running, so that the service can ask for them and stop them.

A job gives each of its commands the same random key. The agent keeps only the key's hash
and only for processes it started itself: nobody can name a process here. A command is
stopped only if its caller said it may be cut off (`core.inflight.stoppable`). Such a
command runs in a process group of its own, and the whole group is stopped.

The list is also written to a file only root may read, so that a restarted agent still
knows what it started. A number the system has given to another process since is never
signalled: the start time of the process and the boot it ran in must match.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import hashlib
import json
import logging
import os
import secrets
import shutil
import signal
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from opstend.adapters.runner import Result, Runner
from opstend.agent_rules import scan_container, scanner_name, scanner_removal

log = logging.getLogger("opstend.agent")

FILE = Path("/run/opstend/commands.json")
GRACE = 10.0  # seconds a command has to end after being asked, before it is killed
# On disk, not in memory: an image being downloaded can be large. Only root's.
SCRATCH = Path("/var/cache/opstend-commands")
PREFIX = "opstend-command-"
# A sealed key is refused for good: longer than any command of its job may run, and than a
# node that was cut off goes on believing that it leads.
SEAL_KEPT = 30 * 86400.0
SEALS_KEPT = 1000


@dataclass
class Entry:
    key: str  # the hash of the job's key
    pid: int
    start: int  # when the process started, in the kernel's clock ticks
    boot: str
    stoppable: bool
    until: float  # wall clock: over at the latest
    live: bool = True  # started by this agent process, not read from the file
    stopped: bool = False
    folder: str = ""  # the temporary folder of a command that may be cut off
    container: str = ""  # the scanner it runs, to be removed when stopped


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _stat(pid: int) -> tuple[str, int, int] | None:
    """State, process group and start time of a process; None if there is none."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
        # The name in parentheses may hold spaces: the fields count from after it.
        fields = text.rsplit(")", 1)[1].split()
        return fields[0], int(fields[2]), int(fields[19])
    except (OSError, IndexError, ValueError):
        return None


def _group_alive(group: int) -> bool:
    for found in Path("/proc").iterdir():
        if found.name.isdigit():
            stat = _stat(int(found.name))
            if stat and stat[1] == group and stat[0] not in "ZX":
                return True
    return False


def _boot() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def _write_private(path: Path, data: object) -> None:
    part = path.with_name(f".{path.name}.new")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(data, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, path)
    folder = os.open(path.parent, os.O_RDONLY)  # the new name has to last as well
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


class Registry:
    def __init__(self, path: Path = FILE, grace: float = GRACE) -> None:
        self.path = path
        self.grace = grace
        self.boot = _boot()
        self.entries: dict[str, Entry] = {}
        # Commands accepted and not yet noted as running, by the hash of their key.
        self.pending: collections.Counter[str] = collections.Counter()
        self.seals = self._load_seals()
        self._load()

    def _load_seals(self) -> dict[str, float] | None:
        """None: there is a list and it cannot be read. Which jobs were taken over is then
        not known, so no command of a job starts (`accepting`)."""
        path = self.path.with_name("sealed.json")
        try:
            found = json.loads(path.read_text())
            return {str(k): float(v) for k, v in found.items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, AttributeError, TypeError):
            log.error("%s cannot be read: no command of a job is carried out", path)
            return None

    def sealed(self, key: str) -> bool:
        return self.seals is not None and _digest(key) in self.seals

    def seal(self, key: str) -> None:
        """No command of this key starts here any more. Raises OSError when it cannot be
        kept: then nothing may be taken as proven."""
        if self.seals is None:
            raise OSError(f"{self.path.with_name('sealed.json')} cannot be read")
        now = time.time()
        self.seals[_digest(key)] = now
        kept = sorted(self.seals.items(), key=lambda item: item[1])[-SEALS_KEPT:]
        self.seals = {k: at for k, at in kept if at > now - SEAL_KEPT}
        _write_private(self.path.with_name("sealed.json"), self.seals)

    @contextlib.contextmanager
    def accepting(self, key: str) -> Iterator[Callable[[], None]]:
        """Around one command of a job: refused if its key is sealed, and counted as
        under way from here until it is noted as running (the yielded function) or given
        up. The check and the count happen without a pause between them, and so does a
        seal (one event loop)."""
        if self.seals is None:
            raise PermissionError(
                f"{self.path.with_name('sealed.json')} cannot be read, so it is not known "
                "which jobs were taken over. Remove it once no earlier job runs any more."
            )
        if self.sealed(key):
            raise PermissionError("the job of this command was taken over: it is sealed")
        ident = _digest(key)
        self.pending[ident] += 1
        counted = True

        def noted() -> None:
            nonlocal counted
            if counted:
                counted = False
                self.pending[ident] -= 1

        try:
            yield noted
        finally:
            noted()

    def starting(self, key: str) -> int:
        """Accepted commands of this key that are not noted as running yet."""
        return self.pending[_digest(key)]

    def _load(self) -> None:
        try:
            found = json.loads(self.path.read_text())
            items = list(found.items())
        except (OSError, ValueError, AttributeError):
            return
        for ident, raw in items:
            # An entry that is not exactly ours is dropped: it never leads to a signal.
            with contextlib.suppress(TypeError, KeyError):
                kinds = {
                    "key": str,
                    "pid": int,
                    "start": int,
                    "boot": str,
                    "stoppable": bool,
                }
                if all(type(raw[name]) is kind for name, kind in kinds.items()) and raw["pid"] > 1:
                    self.entries[ident] = Entry(
                        **{name: raw[name] for name in kinds},
                        until=float(raw["until"]),
                        folder=str(raw.get("folder", "")),
                        container=scanner_name(str(raw.get("container", ""))),
                        live=False,
                    )

    def _save(self) -> None:
        kept = {
            ident: {k: v for k, v in asdict(e).items() if k not in ("live", "stopped")}
            for ident, e in self.entries.items()
        }
        try:
            _write_private(self.path, kept)
        except OSError as exc:
            log.warning("could not note the commands under way: %s", exc)

    def alive(self, entry: Entry) -> bool:
        """An unmarked command counts as long as the process the agent started runs, not
        what it left behind (a helper of Podman may stay for good). A stoppable one
        counts as long as anything of its group runs."""
        if entry.boot != self.boot or entry.until <= time.time():
            return False
        stat = _stat(entry.pid)
        if stat and stat[2] != entry.start:
            return False  # the number belongs to another process now
        if not entry.stoppable:
            return stat is not None and stat[0] not in "ZX"
        if stat is None and not entry.live:
            return False  # nothing left to tell that the group is still ours
        return _group_alive(entry.pid)

    def stale(self) -> list[Path]:
        """The folders of commands that no longer run: an agent that was killed left
        them, and a half downloaded image can be large. Asked before the agent listens,
        so that a new command's folder is never among them."""
        kept = {e.folder for e in self.entries.values() if self.alive(e)}
        return [f for f in SCRATCH.glob(f"{PREFIX}*") if str(f) not in kept]

    def add(
        self,
        key: str,
        pid: int,
        stoppable: bool,
        limit: float,
        folder: str = "",
        container: str = "",
    ) -> str:
        ident = secrets.token_hex(8)
        stat = _stat(pid)
        self.entries[ident] = Entry(
            key=_digest(key),
            pid=pid,
            start=stat[2] if stat else 0,
            boot=self.boot,
            stoppable=stoppable,
            until=time.time() + limit + self.grace,
            folder=folder,
            container=container,
        )
        self._save()
        return ident

    def remove(self, ident: str) -> None:
        """Forget a command, unless it still runs (the agent itself is being stopped)."""
        entry = self.entries.get(ident)
        if entry is None or (self.alive(entry) and _stat(entry.pid) is not None):
            return
        del self.entries[ident]
        self._save()

    def running(self, key: str) -> list[Entry]:
        dead = [ident for ident, e in self.entries.items() if not self.alive(e)]
        for ident in dead:
            del self.entries[ident]
        if dead:
            self._save()
        wanted = _digest(key)
        return [e for e in self.entries.values() if e.key == wanted]

    def signal(self, entry: Entry, sig: int) -> None:
        # Looked at again right before: it may have ended by itself in between.
        if self.alive(entry):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(entry.pid, sig)

    async def stop(self, key: str) -> list[Entry]:
        """Stop the stoppable commands of this key that run now, gently first. What still
        runs afterwards is returned; commands that start later are not touched."""
        asked = [e for e in self.running(key) if e.stoppable]
        containers = [e.container for e in asked if e.container]
        # A container is not ended by ending the command that started it.
        await self._remove_containers(containers)
        for entry in asked:
            entry.stopped = True
            self.signal(entry, signal.SIGTERM)
        for sig in (signal.SIGKILL, None):
            until = time.monotonic() + self.grace
            while time.monotonic() < until and any(self.alive(e) for e in asked):
                await asyncio.sleep(0.1)
            if sig is not None:
                for entry in asked:
                    self.signal(entry, sig)
        # Again: a command ended before its container existed may have made it since.
        await self._remove_containers(containers)
        return self.running(key)

    async def _remove_containers(self, names: list[str]) -> None:
        """Exactly these, each a name the rules judged; one that is gone is no error."""
        for name in names:
            try:
                done = await Runner().run(scanner_removal(name), check=False, timeout=60)
            except Exception as exc:  # the command is ended all the same
                log.warning("could not remove %s: %s", name, exc)
                continue
            if done.code:
                log.warning("could not remove %s: %s", name, done.stderr[-200:])


def remove_folders(folders: list[Path]) -> None:
    for folder in folders:
        log.info("removing what a command left in %s", folder)
        shutil.rmtree(folder, ignore_errors=True)


@dataclass
class TrackedRunner(Runner):
    """Runs one command of a job and keeps it in the registry while it runs."""

    registry: Registry | None = None
    key: str = ""
    stoppable: bool = False
    _ident: str = ""
    _folder: str = ""
    _container: str = ""
    # Told when the command is noted as running (`Registry.accepting`).
    noted: Callable[[], None] | None = None
    # Kept here too: the registry drops an entry as soon as its command is gone.
    _entry: Entry | None = None

    async def run(self, argv: list[str], **kw: Any) -> Result:
        self._container = scan_container(argv)
        return await super().run(argv, **kw)

    def _own_group(self) -> bool:
        return self.stoppable

    def _environment(self) -> dict[str, str]:
        """A command that may be cut off gets a folder of its own for what it keeps for a
        while: Podman leaves half a download there when it is stopped."""
        if not self.stoppable:
            return {}
        try:
            SCRATCH.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._folder = tempfile.mkdtemp(prefix=PREFIX, dir=SCRATCH)
        except OSError as exc:  # the command runs all the same, where it always did
            log.warning("no temporary folder for a command: %s", exc)
            return {}
        return {"TMPDIR": self._folder}

    def _started(self, proc: asyncio.subprocess.Process, limit: float) -> None:
        if self.registry is not None:
            self._ident = self.registry.add(
                self.key, proc.pid, self.stoppable, limit, self._folder, self._container
            )
            self._entry = self.registry.entries[self._ident]
            if self.noted is not None:
                self.noted()

    def _kill(self, proc: asyncio.subprocess.Process) -> None:
        if not self.stoppable:
            super()._kill(proc)
            return
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)

    async def _finished(self, proc: asyncio.subprocess.Process) -> bool:
        """Whether the command was stopped on request; then nothing of it runs any more."""
        try:
            return await self._waited()
        finally:
            if self._folder:
                shutil.rmtree(self._folder, ignore_errors=True)

    async def _waited(self) -> bool:
        if self.registry is None:
            return False
        entry = self._entry
        while entry is not None and entry.stopped and self.registry.alive(entry):
            await asyncio.sleep(0.1)
        self.registry.remove(self._ident)
        return entry is not None and entry.stopped
