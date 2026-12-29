"""The tool calls of one question: how many may run, for how long, which run together,
and that the same call runs once."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence

from opstend.zorec.answering import WORDS, Left, shares
from opstend.zorec.providers import ToolCall

log = logging.getLogger("opstend.zorec")

CALLS = 24  # tool calls one question may run
AT_ONCE = 6  # reading calls that run beside each other; hosts and the leader answer them
SECONDS = 180  # how long it may go on looking things up
THOROUGH_SECONDS = 600  # when the person asked for a thorough look
monotonic = time.monotonic

NOT_RUN = (
    "Not run: the limit for one question is reached. Answer with what you have and say in "
    "one sentence what is still open."
)
SAME = "Same result as above: you made this very call before."
FAILED = "The tool failed; OpsTend's log has the reason."
CUT = "\n[cut; narrow it with search or limit]"


class _Result:
    """What one call gave, and whether it is still to be fitted into the window."""

    def __init__(self, text: str, failed: bool, fresh: bool = True) -> None:
        self.text, self.failed, self.fresh = text, failed, fresh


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
        self._done: dict[str, asyncio.Future[_Result]] = {}
        self._beside = asyncio.Semaphore(AT_ONCE)

    def over(self) -> bool:
        return self.count >= CALLS or self.left <= 0 or monotonic() >= self.deadline

    async def step(
        self,
        calls: Sequence[ToolCall],
        first: bool,
        gone: Callable[[], Awaitable[bool]] | None,
    ) -> list[tuple[str, bool]]:
        """The result of each call, in order, fitted together into what the window
        still takes. `first`: the model has seen no result yet, so the time limit does
        not keep it from looking. Raises `Left` before a call once nobody waits; a call
        that began always ends."""
        results: list[_Result] = []
        start = 0
        while start < len(calls):
            if gone and await gone():
                raise Left
            end = start + 1
            if self._reads(calls[start].name):
                while end < len(calls) and self._reads(calls[end].name):
                    end += 1
            seen: set[asyncio.Future[_Result]] = set(self._done.values())
            waited = []
            for call in calls[start:end]:
                future = self._begin(call, first, gone)
                waited.append((call, future, future in seen))
                seen.add(future)
            await asyncio.wait([future for _, future, _ in waited])
            # Every one is read, so that none is left unheard when one says `Left`.
            if errors := [e for _, future, _ in waited if (e := future.exception())]:
                raise errors[0]
            for call, future, again in waited:
                result = future.result()
                if result.failed:
                    self._done.pop(_key(call), None)  # it may work when asked again
                    if again:
                        result = _Result(result.text, True, fresh=False)
                elif again:
                    result = _Result(SAME, False, fresh=False)
                results.append(result)
            if not self._reads(calls[start].name):
                # Something may have changed: what was read before is read anew.
                self._done = {
                    key: future
                    for key, future in self._done.items()
                    if not self._reads(key.partition(" ")[0])
                }
            start = end
        return self._fit(results)

    def _fit(self, results: list[_Result]) -> list[tuple[str, bool]]:
        """One step's results in the room that is left: short ones stay whole, long
        ones share the rest and say that they were cut."""
        fresh = [r for r in results if r.fresh]
        room = self.left - len(CUT) * len(fresh)
        for result, share in zip(fresh, shares([len(r.text) for r in fresh], room), strict=True):
            text = result.text
            if len(text) > share:
                text = text[:share] + CUT
            self.left -= len(text)
            result.text, result.fresh = text, False
        return [(r.text, r.failed) for r in results]

    def _begin(
        self,
        call: ToolCall,
        first: bool,
        gone: Callable[[], Awaitable[bool]] | None,
    ) -> asyncio.Future[_Result]:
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
        future = self._done[key] = asyncio.ensure_future(self._one(call, gone))
        return future

    async def _one(self, call: ToolCall, gone: Callable[[], Awaitable[bool]] | None) -> _Result:
        async with self._beside:
            # One that waited for its turn has not begun.
            if gone and await gone():
                raise Left
            try:
                return _Result(*await self._run(call))
            except Exception:
                log.exception("the tool %s failed", call.name)
                return _Result(FAILED, True)


def _key(call: ToolCall) -> str:
    return f"{call.name} {json.dumps(call.arguments, sort_keys=True, default=str)}"


def _ready(text: str, failed: bool) -> asyncio.Future[_Result]:
    future: asyncio.Future[_Result] = asyncio.get_running_loop().create_future()
    future.set_result(_Result(text, failed, fresh=False))
    return future
