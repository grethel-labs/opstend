"""The rules of starting a crashed unit again, for a runtime that does not do it itself
(`podman_restart`): the pause between tries, what was stopped on purpose, how often it
happened. A runtime says what crashed, looks whether that still holds, and starts it."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

log = logging.getLogger(__name__)

STABLE = 300.0  # running this long after a start: the next crash is the first again
LONGEST = 60.0  # the pause grows 1, 2, 4 … to this
TRIES = 5  # starts that fail, then it is left to the health checks


@dataclass
class _Done:
    total: int = 0
    exit_code: int = 0
    at: int = 0  # when it was last started here, seconds since 1970
    started: float = 0.0  # the same, on the clock that only goes forward
    in_a_row: int = 0


class Crashed:
    def __init__(
        self,
        *,
        look: Callable[[str], Awaitable[int | None]],
        start: Callable[[str], Awaitable[str]],
        writes: Callable[[str], Awaitable[bool]],
        now: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """`look(ident)` gives the exit code while the unit is still as it crashed and
        is to be started, else None; `start(ident)` gives "" or why it did not;
        `writes(name)` says whether a copy writes into its data."""
        self.look, self.start, self.writes = look, start, writes
        self.now, self.wall, self.sleep = now, wall, sleep
        self._held: dict[str, float] = {}  # name, ID or "*" -> since when
        self._waiting: dict[str, tuple[str, asyncio.Task[None]]] = {}  # by ID
        self._starting: dict[str, asyncio.Event] = {}  # by ID, while it is started
        self._done: dict[str, _Done] = {}  # by name
        self._names: dict[str, str] = {}  # ID -> name, as the runtime named them

    # --- what OpsTend does -------------------------------------------------------------

    async def stopping(self, named: set[str]) -> None:
        """These (names, IDs, "*" for all) are about to be stopped or removed: they stay
        down. Returns once no start of ours is under way for them."""
        await self._drop(named)
        self._held.update(dict.fromkeys(named, self.wall()))

    async def starting(self, named: set[str]) -> None:
        """These are about to be started: that takes the place of ours."""
        await self._drop(named)
        also = {i: n for i, n in self._names.items() if _meant(named, i, n)}
        for held in list(self._held):
            if held == "*" or held in named or any(_meant({held}, *x) for x in also.items()):
                del self._held[held]

    def removed(self, named: set[str]) -> None:
        """These are gone: nothing is kept about them."""
        gone = {i: n for i, n in self._names.items() if _meant(named, i, n)}
        for ident, name in gone.items():
            del self._names[ident]
            self._done.pop(name, None)
        for held in list(self._held):
            if held == "*" or held in named or any(_meant({held}, *x) for x in gone.items()):
                del self._held[held]

    async def _drop(self, named: set[str]) -> None:
        for ident, (name, task) in list(self._waiting.items()):
            if not _meant(named, ident, name):
                continue
            if running := self._starting.get(ident):
                await running.wait()
            else:
                task.cancel()
                del self._waiting[ident]

    # --- what the runtime says ---------------------------------------------------------

    def crashed(self, ident: str, name: str) -> None:
        self._names[ident] = name
        if ident not in self._waiting and not _meant(set(self._held), ident, name):
            self._waiting[ident] = (name, asyncio.create_task(self._bring_back(ident, name)))

    def started(self, ident: str, name: str, at: float) -> None:
        """It runs again without us; `at` is when, in seconds since 1970."""
        self._names[ident] = name
        waiting = self._waiting.get(ident)
        if waiting and ident not in self._starting:
            waiting[1].cancel()
            del self._waiting[ident]
        for held, since in list(self._held.items()):
            if at > since and _meant({held}, ident, name):
                del self._held[held]

    def said(self, name: str) -> str:
        """ "total,exit code,when last,keeps crashing" of what was started here, or ""."""
        done = self._done.get(name)
        if not done or not done.total:
            return ""
        loops = done.in_a_row > 1 and self.now() - done.started < STABLE
        return f"{done.total},{done.exit_code},{done.at},{int(loops)}"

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
                exit_code = await self.look(ident)
                if exit_code is None or _meant(set(self._held), ident, name):
                    return
                running = self._starting[ident] = asyncio.Event()
                try:
                    why = await self.start(ident)
                finally:
                    del self._starting[ident]
                    running.set()
                if not why:
                    done.total += 1
                    done.in_a_row += 1
                    done.exit_code = exit_code
                    done.at, done.started = int(self.wall()), self.now()
                    log.warning("%s ended with exit code %s and was started again", name, exit_code)
                    return
                log.warning("%s could not be started: %s", name, why[-300:])
        except Exception:  # the health checks still see it
            log.exception("%s was not started again", name)
        finally:
            if self._waiting.get(ident, ("", None))[1] is asyncio.current_task():
                del self._waiting[ident]


def _meant(named: set[str], ident: str, name: str) -> bool:
    return bool(named & {"*", name}) or any(len(w) >= 12 and ident.startswith(w) for w in named)
