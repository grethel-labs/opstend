"""The commands a job has running on machines just now.

A person can end a running job (`core.jobs.Engine.end`). Cancelling what waits for a
command does not stop the command on its machine, so the job does not end, and its
target stays taken, while one is under way: each command has a time limit of its own,
which bounds that. The runners count their commands here.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, cast


@dataclass
class Commands:
    """Those of one job."""

    # The job is being ended: no new command starts.
    stop: bool = False
    # The job's task was cancelled to end it: any further cancel is the service stopping.
    cancelled: bool = False
    # When each running one is over at the latest (event loop time).
    until: dict[object, float] = field(default_factory=dict)

    def longest(self) -> float:
        """Seconds until the last running command is over at the latest; 0 if none runs."""
        if not self.until:
            return 0.0
        return max(0.0, max(self.until.values()) - asyncio.get_running_loop().time())


CURRENT: ContextVar[Commands | None] = ContextVar("job_commands", default=None)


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
        commands.until[ident] = asyncio.get_running_loop().time() + float(limit)
        try:
            return await run(self, *args, **kwargs)
        finally:
            del commands.until[ident]

    return cast(Run, wrapped)
