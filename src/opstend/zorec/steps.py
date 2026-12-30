"""The lines that say what Zorec is doing while a question runs.

They are made from OpsTend's own templates and the names of objects, never from the
text of a model, and go only to the person who asked. Without a listener nothing is
made of them."""

import contextvars
from collections.abc import Callable
from typing import Any

from opstend.i18n import tr
from opstend.logtext import one_line

LINE = 80


class Steps:
    def __init__(self, tell: Callable[[dict[str, Any]], None], named: Callable[[str], str]) -> None:
        self._tell, self._named = tell, named
        self._count = 0

    def begin(self, text: str) -> tuple[int, str]:
        self._count += 1
        text = text if len(text) <= LINE else text[: LINE - 1] + "…"
        step = (self._count, text)
        self._say(step, "running")
        return step

    def end(self, step: tuple[int, str], failed: bool = False) -> None:
        self._say(step, "failed" if failed else "done")

    def _say(self, step: tuple[int, str], state: str) -> None:
        self._tell({"type": "step", "n": step[0], "state": state, "text": step[1]})


current: contextvars.ContextVar[Steps | None] = contextvars.ContextVar("zorec_steps", default=None)


def begin(text: str) -> tuple[int, str] | None:
    return steps.begin(text) if (steps := current.get()) else None


def end(step: tuple[int, str] | None, failed: bool = False) -> None:
    if step and (steps := current.get()):
        steps.end(step, failed)


def asking(turn: int) -> tuple[int, str] | None:
    return begin(
        tr("Asking the model (round {round})", round=turn + 1) if turn else tr("Asking the model")
    )


def looking(title: str, arguments: dict[str, Any]) -> tuple[int, str] | None:
    """A tool call: its title, and the object it is about where its id is a known one."""
    if not (steps := current.get()):
        return None
    name = one_line(steps._named(str(arguments.get("id") or "")))
    if name:
        return steps.begin(tr("Looking up: {title} ({subject})", title=title, subject=name))
    return steps.begin(tr("Looking up: {title}", title=title))
