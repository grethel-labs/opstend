"""Copies between nodes that outlive a short absence of one of the two.

A node goes away for a moment when OpsTend on it restarts, for its own update above all.
A copy it was delivering or receiving breaks off then, or one that was about to start
finds nobody there. Neither says anything about the data or about what the copy is for,
so the copy is made again from the start: the same volume, from the same node, to the
same node. That is safe: the receiver replaces files and deletes nothing before it has
seen the whole copy (see `transfer.receive`).

How long that goes on depends on who waits. While an application is stopped for a copy,
every minute is a minute it is away: the caller says so with `stopped`, and from the first
try that fails there is one `BRIEF`, enough for a restart, for all copies of that stop.
Where nothing waits, the caller says so with `patiently`: `PATIENT`.

A node that is asked to restart waits for the copies it is part of (`UnderWay`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar

from opstend.i18n import trn

log = logging.getLogger("opstend.copying")

BRIEF = 120.0
PATIENT = 600.0
PAUSE = 5.0  # between two tries; also lets the receiver of the last one finish
# A try that ran at least this long was a copy under way, not a node that is still away:
# the wait begins anew. But a connection that keeps breaking off is given up in the end.
UNDER_WAY = 30.0
MAX_BREAKS = 5
# A copy that arrived incomplete although the connection ended properly: the agent at the
# source stopped, or its disk failed. Which, only the source knows, so few tries.
MAX_INCOMPLETE = 3
# How the receiver says so (`transfer.receive`), also one of an earlier version.
_INCOMPLETE = (
    "the copy is incomplete (no manifest)",
    "tarfile.ReadError",
    "unexpected end of data",
    # The source refused the copy: it restarted and forgot the ticket. A node that
    # received says so as text, the next try asks for a new ticket.
    "/cluster/volume/export",
)

_patience: ContextVar[float] = ContextVar("copy_patience", default=BRIEF)
# While an application is stopped: [when the first try failed, or None].
_stop: ContextVar[list[float | None] | None] = ContextVar("copy_stop", default=None)


class BrokenOff(ConnectionError):
    """One try did not reach the other node, or lost it on the way."""


class Busy(BrokenOff):
    """Another copy still writes into the data on the other node: asked again later."""


# How a node says so to the leader (`/cluster/volume/pull`).
BUSY_HEADER = "x-opstend-busy"


class Incomplete(RuntimeError):
    """One try ended without the whole copy; the message says what is known."""


class Interrupted(ConnectionError):
    """The other node stayed away: the copy was given up. The text is for people. It says
    nothing about what the copy was for."""


def incomplete(message: str) -> bool:
    # What the source itself could not read is no broken line, whatever its file is called.
    if message.removeprefix("ValueError: ").startswith("the source could not read the data: "):
        return False
    return any(mark in message for mark in _INCOMPLETE)


@contextlib.contextmanager
def patiently() -> Iterator[None]:
    """Copies made inside may wait long for a node: nothing is stopped meanwhile."""
    token = _patience.set(PATIENT)
    try:
        yield
    finally:
        _patience.reset(token)


@contextlib.contextmanager
def stopped() -> Iterator[None]:
    """Copies made inside keep an application stopped: all of them together try again for
    `BRIEF` after the first failure and no longer. A try already running is not cut off."""
    token = _stop.set([None])
    try:
        yield
    finally:
        _stop.reset(token)


async def persist[T](
    once: Callable[[], Awaitable[T]],
    gave_up: Callable[[int], str],
    busy: Callable[[int], str] | None = None,
) -> T:
    """`once` until it works, as long as only the connection is at fault. Everything else
    it raises is passed on at once. `gave_up`: what people read after so many minutes,
    `busy` instead where the last try found another copy at work."""
    loop = asyncio.get_running_loop()
    since: float | None = None  # when it broke off first: what people read as the wait
    until: float | None = None
    breaks = short = 0
    stop = _stop.get()

    def limit() -> float | None:
        """While stopped: the end of the one wait, which begins now if it has not."""
        if stop is None:
            return None
        began = stop[0]
        if began is None:
            began = stop[0] = loop.time()
        return began + BRIEF

    while True:
        started = loop.time()
        try:
            return await once()
        except Incomplete as exc:
            short += 1
            end = limit()
            if short > MAX_INCOMPLETE or (end is not None and loop.time() >= end):
                raise
            log.info("a copy between nodes came incomplete, again: %s", exc)
        except BrokenOff as exc:
            now = loop.time()
            since = since if since is not None else now
            if (end := limit()) is not None:
                until = end
                breaks += now - started >= UNDER_WAY or breaks == 0
            elif until is None or now - started >= UNDER_WAY:
                until = now + _patience.get()
                breaks += 1
            if now >= until or breaks > MAX_BREAKS:
                log.warning("gave up on a node that stays away: %s", exc)
                minutes = max(1, round((now - since) / 60))
                told = busy if busy and isinstance(exc, Busy) else gave_up
                raise Interrupted(told(minutes)) from exc
            log.info("a connection between nodes broke off, again: %s", exc)
        await asyncio.sleep(PAUSE)


def not_copied(source: str, target: str, minutes: int) -> str:
    """`source` and `target`: what people call the nodes."""
    return trn(
        "The data could not be copied from {source} to {target}: the connection between the "
        "two broke off, and trying again for {minutes} minute did not help.",
        "The data could not be copied from {source} to {target}: the connection between the "
        "two broke off, and trying again for {minutes} minutes did not help.",
        source=source,
        target=target,
        minutes=minutes,
        by="minutes",
    )


def still_written(source: str, target: str, minutes: int) -> str:
    """Like `not_copied`, where the target stayed busy with another copy."""
    return trn(
        "The data could not be copied from {source} to {target}: another copy still writes "
        "into this data on {target}, and it had not finished after {minutes} minute. Try "
        "again once that copy is done.",
        "The data could not be copied from {source} to {target}: another copy still writes "
        "into this data on {target}, and it had not finished after {minutes} minutes. Try "
        "again once that copy is done.",
        source=source,
        target=target,
        minutes=minutes,
        by="minutes",
    )


class UnderWay:
    """The copies this node delivers or receives now, for the update that wants to restart
    it (`selfupdate.hold`)."""

    def __init__(self) -> None:
        self._now: dict[object, str] = {}

    @contextlib.contextmanager
    def of(self, volume: str) -> Iterator[None]:
        key = object()
        self._now[key] = volume
        try:
            yield
        finally:
            del self._now[key]

    def volumes(self) -> list[str]:
        return sorted(set(self._now.values()))
