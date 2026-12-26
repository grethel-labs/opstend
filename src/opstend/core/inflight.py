"""The commands a job has running on machines just now.

A person can end a running job (`core.jobs.Engine.end`). Cancelling what waits for a
command does not stop the command on its machine, so the job does not end, and its
target stays taken, while one is under way: each command has a time limit of its own,
which bounds that. The runners count their commands here.

A command that may be cut off halfway says so (`stoppable`), and the agent of its
machine then stops it when the job is ended (`agent_commands`). Everything else is
waited for. Each job's commands carry its key, by which the agent knows them.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import logging
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

log = logging.getLogger("opstend.inflight")


@dataclass
class Commands:
    """Those of one job."""

    # The job is being ended: no new command starts.
    stop: bool = False
    # The job's task was cancelled to end it: any further cancel is the service stopping.
    cancelled: bool = False
    # When each running one is over at the latest (event loop time).
    until: dict[object, float] = field(default_factory=dict)
    # Of each running one: whether it may be stopped, and the runner that reaches it.
    under_way: dict[object, tuple[bool, Any]] = field(default_factory=dict)
    key: str = ""
    # Of each command that was waited for after its job was ended: when it was over, and
    # whether without an error (None: nobody knows, such as at its time limit).
    finished: list[tuple[datetime, bool | None]] = field(default_factory=list)
    # Told before a command starts that may outlast the service: where, and how long.
    note: Callable[[str, float], Awaitable[None]] | None = None

    def longest(self) -> float:
        """Seconds until the last running command is over at the latest; 0 if none runs."""
        if not self.until:
            return 0.0
        return max(0.0, max(self.until.values()) - asyncio.get_running_loop().time())


CURRENT: ContextVar[Commands | None] = ContextVar("job_commands", default=None)


_KEY: ContextVar[str] = ContextVar("command_key", default="")
_STOPPABLE: ContextVar[bool] = ContextVar("command_stoppable", default=False)
_KEEP: ContextVar[bool] = ContextVar("command_keep_result", default=False)


def key() -> str:
    """The key to give the agent with a command; empty outside a job."""
    commands = CURRENT.get()
    return commands.key if commands else _KEY.get()


def is_stoppable() -> bool:
    return _STOPPABLE.get()


@contextlib.contextmanager
def stoppable(flag: bool = True, *, keep_result: bool = False) -> Iterator[None]:
    """The commands run inside may be cut off halfway. Only for what leaves nothing
    half done and starts nothing that lives on by itself.

    `keep_result`: a stopped command still answers what it did (a renewed token it must
    not lose); the caller then ends the job itself (`asyncio.CancelledError`)."""
    token, kept = _STOPPABLE.set(flag), _KEEP.set(keep_result)
    try:
        yield
    finally:
        _STOPPABLE.reset(token)
        _KEEP.reset(kept)


@contextlib.contextmanager
def apart() -> Iterator[None]:
    """What runs inside is not part of the job any more: for clearing away after a job
    was ended, when it starts no new command."""
    token = CURRENT.set(None)
    try:
        yield
    finally:
        CURRENT.reset(token)


def ended() -> bool:
    """Whether the job this runs in is being ended by a person."""
    commands = CURRENT.get()
    return commands is not None and commands.stop


async def to_the_end[T](way: Coroutine[Any, Any, T]) -> T:
    """Put back what a change stopped or took away. It runs apart from the job, so that
    the job being ended does not cut it off: not the end that led here and not one asked
    meanwhile. That one takes hold once the way back is done."""
    with apart():
        task = asyncio.ensure_future(way)  # which keeps this context: no job
    cancelled = False
    while not task.done():
        try:
            await asyncio.wait([task])  # does not cancel what it waits for
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        if (failed := task.exception()) is not None:
            log.warning("putting back failed: %s", failed)
        raise asyncio.CancelledError
    return task.result()


async def past_return(way: Coroutine[Any, Any, object]) -> None:
    """The rest of a change that cannot be taken back any more: it is done, and an end of
    the job asked from here on comes too late."""
    try:
        await to_the_end(way)
    except asyncio.CancelledError:
        if not ended():
            raise  # the service stops


@contextlib.contextmanager
def tagged(key: str, flag: bool) -> Iterator[None]:
    """A node runs a command for the leader: with the key and mark the leader gave."""
    token = _KEY.set(key)
    try:
        with stoppable(flag):
            yield
    finally:
        _KEY.reset(token)


def counted[Run: Callable[..., Awaitable[Any]]](run: Run) -> Run:
    """Count a runner's method among the commands of the job that calls it. Nothing else
    changes, and only a number is kept: never the command or what it was given."""
    signature = inspect.signature(run)

    @functools.wraps(run)
    async def wrapped(self: Any, *args: Any, **kwargs: Any) -> Any:
        commands = CURRENT.get()
        if commands is None:
            return await run(self, *args, **kwargs)
        if commands.stop:
            raise asyncio.CancelledError
        ident = object()
        given = signature.bind(self, *args, **kwargs)
        given.apply_defaults()
        limit = given.arguments.get("timeout") or getattr(self, "timeout", 120.0)
        where = getattr(self, "machine", None)
        if where is not None and commands.note is not None:
            await commands.note(where, float(limit))
            if commands.stop:  # ended while that was written
                raise asyncio.CancelledError
        commands.until[ident] = asyncio.get_running_loop().time() + float(limit)
        commands.under_way[ident] = (is_stoppable(), self)
        waited = not is_stoppable()

        def over(without_error: bool | None) -> None:
            if waited and commands.stop:  # ended while it ran: say how it came out
                commands.finished.append((datetime.now(UTC), without_error))

        try:
            result = await run(self, *args, **kwargs)
        except Exception as exc:
            # A code of its own says it failed; a time limit or a lost machine says nothing.
            over(False if getattr(exc, "code", -1) not in (-1, 124) else None)
            raise
        else:
            code = getattr(result, "code", 0)
            over(None if code in (-1, 124) else code == 0)
        finally:
            del commands.until[ident]
            del commands.under_way[ident]
        if getattr(result, "stopped", False) and not _KEEP.get():
            raise asyncio.CancelledError
        return result

    return cast(Run, wrapped)
