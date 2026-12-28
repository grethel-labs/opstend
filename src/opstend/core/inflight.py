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

from opstend.i18n import tr

log = logging.getLogger("opstend.inflight")

MAJORITY_PAUSE = 0.2  # seconds between looks while the majority is not heard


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
    # Sets what the running job says it is doing (`tell`).
    say: Callable[[str], Awaitable[None]] | None = None
    # Whether this node still leads in the term the job runs in (`core.jobs.Engine`), and
    # whether no other node can be leading without it knowing. None: not a job's task.
    leads: Callable[[], bool] | None = None
    heard: Callable[[], bool] | None = None
    job: str = ""
    # What a command had to say that belongs in the job's result (`note`).
    notes: list[str] = field(default_factory=list)
    # What the journal was told once: shared with the way back.
    told: set[str] = field(default_factory=set)

    def _tell(self, what: str, said: str) -> None:
        if what not in self.told:
            self.told.add(what)
            log.warning("job %s: %s", self.job or "(none)", said)

    def deposed(self) -> bool:
        """A later leader has the job now: this task touches nothing any more."""
        return self.leads is not None and not self.leads()

    async def ours(self) -> None:
        """Before anything is done on a machine. A task that was taken over is cancelled
        here: what was begun is brought back by the leader (`workloads.comeback`), and
        putting it back from here could remove or start what runs elsewhere by now. A
        node that may have been taken over without knowing waits until it hears.
        """
        while True:
            if self.deposed():
                self._tell(
                    "deposed", "another node leads by now; nothing more is done or taken back here"
                )
                raise asyncio.CancelledError
            if self.heard is None or self.heard():
                return
            if self.stop:
                raise asyncio.CancelledError
            self._tell("waiting", "another node may lead by now; waiting to hear before going on")
            await asyncio.sleep(MAJORITY_PAUSE)

    def longest(self) -> float:
        """Seconds until the last running command is over at the latest; 0 if none runs."""
        if not self.until:
            return 0.0
        return max(0.0, max(self.until.values()) - asyncio.get_running_loop().time())


CURRENT: ContextVar[Commands | None] = ContextVar("job_commands", default=None)
# What a leader does outside a job, held to its term like a job's task (`led`).
_LED: ContextVar[Commands | None] = ContextVar("led_commands", default=None)


def _held() -> Commands | None:
    return CURRENT.get() or _LED.get()


def deposed() -> bool:
    """Whether what runs here is another leader's by now."""
    held = _held()
    return held is not None and held.deposed()


async def ours() -> None:
    """Wait until it is known that this is still this node's to do (`Commands.ours`)."""
    if held := _held():
        await held.ours()


@contextlib.contextmanager
def led(leads: Callable[[], bool], heard: Callable[[], bool]) -> Iterator[None]:
    """What runs inside, outside of any job, is done as the leader of one term."""
    token = _LED.set(Commands(leads=leads, heard=heard))
    try:
        yield
    except asyncio.CancelledError:
        task = asyncio.current_task()
        if not deposed() or (task is not None and task.cancelling()):
            raise  # the service stops
        log.info("another node leads now: what was under way here is left to it")
    finally:
        _LED.reset(token)


_KEY: ContextVar[str] = ContextVar("command_key", default="")
_STOPPABLE: ContextVar[bool] = ContextVar("command_stoppable", default=False)
_KEEP: ContextVar[bool] = ContextVar("command_keep_result", default=False)
_ANYWAY: ContextVar[bool] = ContextVar("command_anyway", default=False)


def copying_here() -> str:
    """Said where an application's data is being written by a copy, to whoever asks for a
    second one or wants to start it meanwhile (`agent`)."""
    return tr(
        "The data of this application is being copied here right now. Try again once the "
        "copy is done."
    )


def job_id() -> str:
    """The job this command is part of; empty outside a job."""
    commands = CURRENT.get()
    return commands.job if commands else ""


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


async def tell(sentence: str) -> None:
    """What the running job waits for right now, on its page; "" takes it back."""
    commands = CURRENT.get()
    if commands is not None and commands.say is not None:
        await commands.say(sentence)


def note(sentence: str) -> None:
    """Something a command did on the way that the job says when it is done."""
    commands = CURRENT.get()
    if commands is not None and sentence not in commands.notes:
        commands.notes.append(sentence)


def is_anyway() -> bool:
    """A person said to go ahead although the computer would refuse (`anyway`)."""
    return _ANYWAY.get()


@contextlib.contextmanager
def anyway(flag: bool = True) -> Iterator[None]:
    """For a restart a person approved knowing what it cuts off."""
    token = _ANYWAY.set(flag)
    try:
        yield
    finally:
        _ANYWAY.reset(token)


def ended() -> bool:
    """Whether the job this runs in is being ended by a person."""
    commands = CURRENT.get()
    return commands is not None and commands.stop


async def to_the_end[T](way: Coroutine[Any, Any, T]) -> T:
    """Put back what a change stopped or took away. It runs apart from the job's end, so
    that the job being ended does not cut it off: not the end that led here and not one
    asked meanwhile. That one takes hold once the way back is done.

    It stays the job's in everything else: its commands carry the job's key, so that the
    machines a later leader sealed refuse them, and a task taken over puts nothing back.
    """
    commands = CURRENT.get()
    if commands is not None:
        try:
            await commands.ours()
        except asyncio.CancelledError:
            way.close()
            raise
        commands = Commands(
            key=commands.key,
            note=commands.note,
            say=commands.say,
            leads=commands.leads,
            heard=commands.heard,
            job=commands.job,
            told=commands.told,
        )
    token = CURRENT.set(commands)
    try:
        task = asyncio.ensure_future(way)  # which keeps this context
    finally:
        CURRENT.reset(token)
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
        if not ended() or deposed():
            raise  # the service stops, or the job is another leader's now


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
        if commands is not None and commands.stop:
            raise asyncio.CancelledError
        await ours()
        if commands is None:
            return await run(self, *args, **kwargs)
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
