"""Start a crashed container again where Podman does not (containers/podman#29925).

A container with user IDs of its own (`--userns=auto`, `--uidmap`) is not started again by
Podman although its restart policy says so: the process that cleans up after it takes
AppArmor for disabled and gives up. Its events then read `died`, `restart`, and no
`start`. The host's agent watches for that and runs `podman start`. Where Podman starts it
itself, a `start` follows and nothing is done here: once every supported Podman does, this
module can go.

A crash is the only reason to start: after `podman stop` or `kill` there is no `restart`
event. A stop of a container that has already crashed leaves no trace in Podman, so the
agent says which commands it runs (`saw`) and what they stop or remove stays down.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

# Fixed commands: only the ID of a container Podman named is ever put behind them.
EVENTS = [
    "podman", "events", "--format", "json", "--filter", "type=container",
    "--filter", "event=restart", "--filter", "event=start",
]  # fmt: skip
# Only containers OpsTend made. Podman's own label filter wants a value, so it is here.
LABEL = "opstend.workload"
SHOWN = "{{.Id}}\t{{.State.Status}}\t{{.HostConfig.RestartPolicy.Name}}\t{{.State.ExitCode}}"
# The last column of the state query: podman prints it as it is, the agent fills it in.
COLUMN = "opstend-recovered"
ENDED = ("exited", "stopped")
STOPS = ("stop", "kill", "rm", "pause")
STARTS = ("start", "restart", "unpause", "run")
STABLE = 300.0  # running this long after a start: the next crash is the first again
LONGEST = 60.0  # the pause grows 1, 2, 4 … to this
TRIES = 5  # starts that fail, then it is left to the health checks
_ID = re.compile(r"^[0-9a-f]{64}$")

Run = Callable[[list[str]], Awaitable[Any]]


@dataclass
class _Done:
    total: int = 0
    exit_code: int = 0
    at: int = 0  # when it was last started here, seconds since 1970
    started: float = 0.0  # the same, on the clock that only goes forward
    in_a_row: int = 0


class Restarts:
    def __init__(
        self,
        run: Run,
        writes: Callable[[str], Awaitable[bool]],
        *,
        now: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.run, self.writes = run, writes
        self.now, self.wall, self.sleep = now, wall, sleep
        self._held: dict[str, float] = {}  # name, ID or "*" -> since when
        self._waiting: dict[str, tuple[str, asyncio.Task[None]]] = {}  # by ID
        self._starting: dict[str, asyncio.Event] = {}  # by ID, while `podman start` runs
        self._done: dict[str, _Done] = {}  # by name
        self._names: dict[str, str] = {}  # ID -> name, as events named them

    # --- what the agent runs -----------------------------------------------------------

    async def saw(self, argv: list[str]) -> None:
        """Before the agent runs a command. Returns once no start of ours is under way for
        what the command stops."""
        if len(argv) < 3 or os.path.basename(argv[0]) != "podman":
            return
        words = argv[2:] if argv[1] == "container" else argv[1:]
        verb, rest = words[0], words[1:]
        if verb not in (*STOPS, *STARTS):
            return
        if verb == "run":
            named = {rest[i + 1] for i, w in enumerate(rest[:-1]) if w == "--name"}
        else:
            named = {w for w in rest if not w.startswith("-")}
        if "--all" in rest or "-a" in rest:
            named.add("*")
        for ident, (name, task) in list(self._waiting.items()):
            if not _meant(named, ident, name):
                continue
            if running := self._starting.get(ident):
                await running.wait()
            else:
                task.cancel()
                del self._waiting[ident]
        if verb in STOPS:
            self._held.update(dict.fromkeys(named, self.wall()))
        else:
            self._release(named)

    def _release(self, named: set[str]) -> None:
        """What is started again is no longer held, however it was named when stopped."""
        also = {i: n for i, n in self._names.items() if _meant(named, i, n)}
        for held in list(self._held):
            if held == "*" or held in named or any(_meant({held}, *x) for x in also.items()):
                del self._held[held]

    def answer(self, argv: list[str], stdout: str) -> str:
        """The state query's last column: how often each container was started here, with
        which exit code and when last, and whether it keeps crashing."""
        asked = argv[:3] == ["podman", "inspect", "--format"] and len(argv) > 3
        if not asked or not argv[3].endswith("\t" + COLUMN):
            return stdout
        out = []
        for line in stdout.split("\n"):
            head, sep, last = line.rpartition("\t")
            if sep and last == COLUMN:
                done = self._done.get(head.partition("\t")[0].lstrip("/"))
                said = ""
                if done:
                    loops = done.in_a_row > 1 and self.now() - done.started < STABLE
                    said = f"{done.total},{done.exit_code},{done.at},{int(loops)}"
                line = f"{head}\t{said}"
            out.append(line)
        return "\n".join(out)

    # --- what Podman says --------------------------------------------------------------

    def happened(self, line: str) -> None:
        """One line of `podman events`."""
        try:
            event = json.loads(line)
            ident, name, status = event["ID"], event["Name"], event["Status"]
            at = int(event.get("timeNano") or 0) / 1e9
            ours = LABEL in event["Attributes"]
        except (ValueError, KeyError, TypeError):
            return
        if not ours or not _ID.match(str(ident)):
            return
        self._names[ident] = name
        if status == "start":
            waiting = self._waiting.get(ident)
            if waiting and ident not in self._starting:
                waiting[1].cancel()  # Podman or somebody else was quicker
                del self._waiting[ident]
            for held, since in list(self._held.items()):
                if at > since and _meant({held}, ident, name):
                    del self._held[held]
        elif status == "restart" and ident not in self._waiting:
            if not _meant(set(self._held), ident, name):
                task = asyncio.create_task(self._bring_back(ident, name))
                self._waiting[ident] = (name, task)

    async def _bring_back(self, ident: str, name: str) -> None:
        done = self._done.setdefault(name, _Done())
        if not done.started or self.now() - done.started >= STABLE:
            done.in_a_row = 0
        try:
            for failed in range(TRIES):
                await self.sleep(min(2.0 ** (done.in_a_row + failed), LONGEST))
                if await self.writes(name):
                    log.warning("%s crashed; not started while a copy writes its data", name)
                    return
                seen = await self.run(["podman", "inspect", "--format", SHOWN, ident])
                fields = seen.stdout.strip().split("\t")
                if seen.code != 0 or len(fields) != 4:
                    return  # gone or replaced
                if fields[0] != ident or fields[1] not in ENDED or fields[2] != "always":
                    return
                if _meant(set(self._held), ident, name):
                    return
                running = self._starting[ident] = asyncio.Event()
                try:
                    started = await self.run(["podman", "start", ident])
                finally:
                    del self._starting[ident]
                    running.set()
                if started.code == 0:
                    done.total += 1
                    done.in_a_row += 1
                    done.exit_code = int(fields[3]) if fields[3].isdigit() else 0
                    done.at, done.started = int(self.wall()), self.now()
                    log.warning(
                        "%s ended with exit code %s and was started again", name, done.exit_code
                    )
                    return
                log.warning("%s could not be started: %s", name, started.stderr.strip()[-300:])
        except Exception:  # the health checks still see it
            log.exception("%s was not started again", name)
        finally:
            if self._waiting.get(ident, ("", None))[1] is asyncio.current_task():
                del self._waiting[ident]

    async def watch(self, again: float = 5.0) -> None:
        """Follow Podman's events for as long as the agent runs. What crashes while this
        does not listen is left to the health checks."""
        pause = again
        while True:
            began = self.now()
            try:
                process = await asyncio.create_subprocess_exec(
                    *EVENTS, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
                )
            except FileNotFoundError:
                return  # no Podman on this computer
            try:
                assert process.stdout is not None  # noqa: S101 - asked for above
                while line := await process.stdout.readline():
                    self.happened(line.decode(errors="replace"))
            except ValueError:  # a line too long to be an event of ours
                pass
            finally:
                if process.returncode is None:
                    process.kill()
                await process.wait()
            pause = again if self.now() - began > STABLE else min(pause * 2, STABLE)
            await self.sleep(pause)


def _meant(named: set[str], ident: str, name: str) -> bool:
    return bool(named & {"*", name}) or any(len(w) >= 12 and ident.startswith(w) for w in named)
