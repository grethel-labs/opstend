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
from datetime import datetime
from functools import partial
from typing import Any

from opstend.workloads.backends.crashed import STABLE, Crashed

log = logging.getLogger(__name__)

# Fixed commands: only the ID of a container Podman named is ever put behind them.
EVENTS = [
    "podman", "events", "--format", "json", "--filter", "type=container",
    "--filter", "event=restart", "--filter", "event=start",
]  # fmt: skip
# Only containers OpsTend made. Podman's own label filter wants a value, so it is here.
LABEL = "opstend.workload"
SHOWN = "{{.Id}}\t{{.State.Status}}\t{{.HostConfig.RestartPolicy.Name}}\t{{.State.ExitCode}}"
# Whether there is a container to watch over at all.
HAS = ["podman", "ps", "--all", "--quiet", "--filter", "label=" + LABEL]
# The last column of the state query: podman prints it as it is, the agent fills it in.
COLUMN = "opstend-recovered"
ENDED = ("exited", "stopped")
STOPS = ("stop", "kill", "rm", "pause")
STARTS = ("start", "restart", "unpause", "run")
_ID = re.compile(r"^[0-9a-f]{64}$")

Run = Callable[[list[str]], Awaitable[Any]]


class Restarts:
    """Podman's part: what its events and commands say, and its two commands. The rules
    are `crashed.Crashed`."""

    def __init__(
        self,
        run: Run,
        writes: Callable[[str], Awaitable[bool]],
        *,
        now: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.run, self.now, self.wall, self.sleep = run, now, wall, sleep
        self.rules = Crashed(
            look=self._look, start=self._start, writes=writes, now=now, wall=wall, sleep=sleep
        )
        self._made = asyncio.Event()  # a command may have made a container
        self._removed = asyncio.Event()  # or removed one

    async def saw(self, argv: list[str]) -> None:
        """Before the agent runs a command. Returns once no start of ours is under way for
        what the command stops."""
        verb = _verb(argv)[0]
        if verb in (*STOPS, *STARTS):
            await (self.rules.stopping if verb in STOPS else self.rules.starting)(_named(argv))

    def answer(self, argv: list[str], stdout: str) -> str:
        """After the agent ran a command: fills the state query's last column."""
        verb = _verb(argv)[0]
        if verb in ("create", *STARTS):
            self._made.set()
        elif verb == "rm":
            self.rules.removed(_named(argv))
            self._removed.set()
        asked = argv[:3] == ["podman", "inspect", "--format"] and len(argv) > 3
        if not asked or not argv[3].endswith("\t" + COLUMN):
            return stdout
        out = []
        for line in stdout.split("\n"):
            head, sep, last = line.rpartition("\t")
            if sep and last == COLUMN:
                line = f"{head}\t{self.rules.said(head.partition(chr(9))[0].lstrip('/'))}"
            out.append(line)
        return "\n".join(out)

    def happened(self, line: str) -> None:
        """One line of `podman events`."""
        try:
            event = json.loads(line)
            ident, name, status = event["ID"], event["Name"], event["Status"]
            at = _when(event) or self.wall()
            ours = LABEL in event["Attributes"]
        except (ValueError, KeyError, TypeError):
            return
        if not ours or not _ID.match(str(ident)):
            return
        if status == "start":
            self.rules.started(ident, name, at)
        elif status == "restart":
            self.rules.crashed(ident, name)

    async def _look(self, ident: str) -> int | None:
        seen = await self.run(["podman", "inspect", "--format", SHOWN, ident])
        fields = seen.stdout.strip().split("\t")
        if seen.code != 0 or len(fields) != 4:
            return None  # gone or replaced
        if fields[0] != ident or fields[1] not in ENDED or fields[2] != "always":
            return None
        return int(fields[3]) if fields[3].isdigit() else 0

    async def _start(self, ident: str) -> str:
        done = await self.run(start_command(ident))
        return "" if done.code == 0 else done.stderr.strip() or str(done.code)

    async def applications(self) -> None:
        """Returns once there is a container OpsTend made."""
        while True:
            self._made.clear()
            if await self._any() is True:
                return
            await self._made.wait()

    async def none_left(self) -> None:
        """Returns once a removal left no container OpsTend made."""
        while True:
            await self._removed.wait()
            self._removed.clear()
            if await self._any() is False:
                return

    async def _any(self) -> bool | None:
        """Whether there is such a container; None where Podman cannot say."""
        try:
            found = await self.run(HAS)
        except FileNotFoundError:
            return None  # no Podman (yet)
        return bool(found.stdout.strip()) if found.code == 0 else None

    async def watch(self, again: float = 5.0) -> None:
        """Follow Podman's events for as long as the agent runs. What crashes while this
        does not listen is left to the health checks."""
        pause = again
        while True:
            await self.applications()
            began = self.now()
            process = await asyncio.create_subprocess_exec(
                *EVENTS, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
            )
            left = asyncio.create_task(self.none_left())
            left.add_done_callback(partial(_left_over, process))
            try:
                assert process.stdout is not None  # noqa: S101 - asked for above
                while line := await process.stdout.readline():
                    self.happened(line.decode(errors="replace"))
            except ValueError:  # a line too long to be an event of ours
                pass
            finally:
                asked = left.done()  # nothing is left to watch over
                left.cancel()
                _end(process)
                await process.wait()
            if asked:
                pause = again
                continue
            pause = again if self.now() - began > STABLE else min(pause * 2, STABLE)
            await self.sleep(pause)


def start_command(name: str) -> list[str]:
    """What starting the container of this name or ID again runs."""
    return ["podman", "start", name]


def _when(event: dict[str, Any]) -> float:
    """When the event happened, in seconds since 1970; 0 where it does not say. Podman 4
    writes it as text ("Time"), Podman 5 as numbers ("time", "timeNano")."""
    if number := event.get("timeNano"):
        return int(number) / 1e9
    if number := event.get("time"):
        return float(number)
    text = event.get("Time")
    return datetime.fromisoformat(text).timestamp() if text else 0.0


def _end(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        process.kill()


def _left_over(process: asyncio.subprocess.Process, asked: asyncio.Task[None]) -> None:
    if not asked.cancelled():
        _end(process)


def _named(argv: list[str]) -> set[str]:
    """The containers a Podman command is about, "*" for all of them."""
    verb, rest = _verb(argv)
    if verb == "run":
        named = {rest[i + 1] for i, w in enumerate(rest[:-1]) if w == "--name"}
    else:
        named = {w for w in rest if not w.startswith("-")}
    if "--all" in rest or "-a" in rest:
        named.add("*")
    return named


def _verb(argv: list[str]) -> tuple[str, list[str]]:
    """A Podman command's verb and what follows it, ("", []) for another command."""
    if len(argv) < 3 or os.path.basename(argv[0]) != "podman":
        return "", []
    words = argv[2:] if argv[1] == "container" else argv[1:]
    return words[0], words[1:]
