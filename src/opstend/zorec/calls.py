"""The tool calls of one question: how many may run, for how long, which run together,
and that the same call runs once."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable, Sequence

from opstend.zorec.answering import WORDS, Left
from opstend.zorec.providers import ToolCall

CALLS = 24  # tool calls one question may run
SECONDS = 180  # how long it may go on looking things up
THOROUGH_SECONDS = 600  # when the person asked for a thorough look
monotonic = time.monotonic

NOT_RUN = (
    "Not run: the limit for one question is reached. Answer with what you have and say in "
    "one sentence what is still open."
)


_THOROUGH = re.compile("|".join(p for words in WORDS["thorough"].values() for p in words), re.I)


def seconds_for(question: str) -> float:
    return THOROUGH_SECONDS if _THOROUGH.search(question) else SECONDS


class Calls:
    """Runs the calls a model asks for.

    Calls that only read run together. A call that changes or prepares something runs
    alone, after those before it, and what was read before it is read again after it.
    """

    def __init__(
        self,
        run: Callable[[ToolCall], Awaitable[tuple[str, bool]]],
        reads: Callable[[str], bool],
        seconds: float,
        room: int,
    ) -> None:
        self._run, self._reads = run, reads
        self.deadline = monotonic() + seconds
        self.left = room  # characters of results the model's window still takes
        self.count = 0
        self.not_run: list[str] = []  # names of the calls the limit left out
        # What was asked before: the call's name and arguments, and its result.
        self._done: dict[str, asyncio.Future[tuple[str, bool]]] = {}

    def over(self) -> bool:
        return self.count >= CALLS or self.left <= 0 or monotonic() >= self.deadline

    async def step(
        self,
        calls: Sequence[ToolCall],
        first: bool,
        gone: Callable[[], Awaitable[bool]] | None,
    ) -> list[tuple[str, bool]]:
        """The result of each call, in order. `first`: the
        model has seen no result yet, so the time limit does not keep it from looking.
        Raises `Left` before a call once nobody waits; a call that began always ends."""
        results: list[tuple[str, bool]] = []
        start = 0
        while start < len(calls):
            if gone and await gone():
                raise Left
            end = start + 1
            if self._reads(calls[start].name):
                while end < len(calls) and self._reads(calls[end].name):
                    end += 1
            waited = [self._begin(call, first) for call in calls[start:end]]
            for call, future in zip(calls[start:end], waited, strict=True):
                text, failed = await future
                results.append((text, failed))
                if failed:
                    self._done.pop(_key(call), None)  # it may work when asked again
            if not self._reads(calls[start].name):
                # Something may have changed: what was read before is read anew.
                self._done = {
                    key: future
                    for key, future in self._done.items()
                    if not self._reads(key.partition(" ")[0])
                }
            start = end
        return results

    def _begin(self, call: ToolCall, first: bool) -> asyncio.Future[tuple[str, bool]]:
        if call.broken:
            return _ready(call.broken, True)
        key = _key(call)
        if (done := self._done.get(key)) is not None:
            return done
        late = not first and monotonic() >= self.deadline
        if self.count >= CALLS or self.left <= 0 or late:
            self.not_run.append(call.name)
            return _ready(NOT_RUN, True)
        self.count += 1
        future = self._done[key] = asyncio.ensure_future(self._counted(call))
        return future

    async def _counted(self, call: ToolCall) -> tuple[str, bool]:
        text, failed = await self._run(call)
        self.left -= len(text)
        return text, failed


def _key(call: ToolCall) -> str:
    return f"{call.name} {json.dumps(call.arguments, sort_keys=True, default=str)}"


def _ready(text: str, failed: bool) -> asyncio.Future[tuple[str, bool]]:
    future: asyncio.Future[tuple[str, bool]] = asyncio.get_running_loop().create_future()
    future.set_result((text, failed))
    return future
