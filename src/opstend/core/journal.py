"""What happened on the way through a step, for the job's record.

Code deep below a step (a download that had to be tried again) says it here without
knowing about jobs; the engine keeps it in the step's output, failed or not.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar

from opstend import i18n

_lines: ContextVar[list[str] | None] = ContextVar("opstend_journal", default=None)


@contextlib.contextmanager
def collect() -> Iterator[list[str]]:
    """Gather what is noted inside; an outer collection gets it too."""
    outer = _lines.get()
    lines: list[str] = []
    token = _lines.set(lines)
    try:
        yield lines
    finally:
        _lines.reset(token)
        if outer is not None:
            outer.extend(lines)


def note(line: str) -> None:
    """Say something for the record; outside any collection nobody listens."""
    if (lines := _lines.get()) is not None:
        lines.append(line)


def stored(lines: list[str]) -> list[dict[str, object]]:
    """The lines as they are kept, each to be told in the reader's language."""
    return [i18n.with_text({}, "text", line) for line in lines]
