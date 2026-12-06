"""Onboarding tasks: visible progress without persisting credentials.

Jobs are replicated and persisted, so they must never carry passwords. Adding a
host runs as an in-memory task on the node that received the request: the web app
polls its steps, and the credentials disappear with the task.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from opstend import i18n
from opstend.core.models import Localized
from opstend.i18n import tr, trn

log = logging.getLogger("opstend.onboarding")
KEEP = 50


class StepState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class TaskStep(Localized):
    title: str
    state: StepState = StepState.PENDING
    detail: str = ""


class Task(Localized):
    id: str
    kind: str
    title: str
    state: StepState = StepState.RUNNING
    steps: list[TaskStep] = []
    error: str = ""
    result: dict[str, Any] = {}
    started_at: datetime = datetime.now(UTC)


def message(exc: BaseException) -> str:
    """The error text, keeping its translation template when it has one."""
    first = exc.args[0] if exc.args else None
    if isinstance(first, i18n.I18nStr):
        return first
    return str(exc)[:600]


def _set(obj: Localized, field: str, value: str) -> None:
    setattr(obj, field, value)
    obj.i18n.pop(field, None)
    obj.remember_texts(field)


class Progress:
    """Handed to a task's coroutine: declare steps, then run them one by one."""

    def __init__(self, task: Task, publish: Callable[[Task], None]) -> None:
        self.task = task
        self.publish = publish

    def plan(self, *titles: str) -> None:
        self.task.steps = [TaskStep(title=t) for t in titles]
        self.publish(self.task)

    async def step(self, index: int, fn: Callable[[], Awaitable[str | None]]) -> None:
        step = self.task.steps[index]
        step.state = StepState.RUNNING
        self.publish(self.task)
        try:
            detail = await fn()
        except Exception as exc:
            step.state = StepState.FAILED
            _set(step, "detail", message(exc))
            raise
        step.state = StepState.DONE
        if detail:
            _set(step, "detail", detail)
        self.publish(self.task)

    def note(self, index: int, detail: str) -> None:
        _set(self.task.steps[index], "detail", detail)
        self.publish(self.task)

    def skip(self, index: int, detail: str = "") -> None:
        self.task.steps[index].state = StepState.SKIPPED
        _set(self.task.steps[index], "detail", detail)
        self.publish(self.task)


class Tasks:
    def __init__(self, publish: Callable[[dict[str, Any]], None]) -> None:
        self._publish = publish
        self.items: dict[str, Task] = {}
        self._running: dict[str, asyncio.Task[None]] = {}

    def start(
        self, kind: str, title: str, work: Callable[[Progress], Awaitable[dict[str, Any] | None]]
    ) -> Task:
        task = Task(id=secrets.token_hex(8), kind=kind, title=title, started_at=datetime.now(UTC))
        self.items[task.id] = task
        for old in list(self.items)[:-KEEP]:
            if old not in self._running:
                del self.items[old]
        progress = Progress(task, lambda t: self._publish({"type": "onboarding", "id": t.id}))

        async def runner() -> None:
            i18n.current.set(i18n.DEFAULT)  # stored English templates, translated on read
            try:
                task.result = await work(progress) or {}
                task.state = StepState.DONE
            except asyncio.CancelledError:
                task.state = StepState.FAILED
                raise
            except Exception as exc:
                log.warning("onboarding task %s (%s) failed: %s", task.id, kind, exc)
                task.state = StepState.FAILED
                _set(task, "error", message(exc))
            finally:
                self._running.pop(task.id, None)
                self._publish({"type": "onboarding", "id": task.id})

        self._running[task.id] = asyncio.create_task(runner())
        return task

    def get(self, task_id: str) -> Task | None:
        return self.items.get(task_id)

    async def wait(self, task_id: str) -> None:
        handle = self._running.get(task_id)
        if handle:
            await asyncio.gather(handle, return_exceptions=True)


def inventory_summary(hosts: int, guests: int) -> str:
    """What a connection found: "2 hosts, 5 VMs and containers"."""
    return tr(
        "{hosts}, {guests}",
        hosts=trn("{hosts} host", "{hosts} hosts", hosts=hosts, by="hosts"),
        guests=trn(
            "{guests} VM or container", "{guests} VMs and containers", guests=guests, by="guests"
        ),
    )
