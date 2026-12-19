"""When a waiting job starts, as a person chooses it: now, in the next maintenance window
("tonight") or at a set time in the owner's time zone."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from opstend.core.windows import Window
from opstend.i18n import tr

Choice = Literal["now", "window", "at"]


class BadStart(ValueError):
    """The chosen time cannot be used (unreadable, or already past)."""


def resolve(
    choice: Choice, at: str | None, window: Window, now: datetime | None = None
) -> datetime | None:
    """The `not_before` for a choice, in UTC. None: start now.

    "window" is the next open of the maintenance window (now, when it is open). "at" reads
    a date and time: without an offset it is local time in the window's time zone; a time
    in the past is refused."""
    now = now or datetime.now(UTC)
    if choice == "now":
        return None
    if choice == "window":
        start = window.next_open(now)[0]
        return None if start <= now else start.astimezone(UTC)
    if choice == "at":
        try:
            when = datetime.fromisoformat((at or "").strip())
        except ValueError as exc:
            raise BadStart(tr("The start time cannot be read.")) from exc
        if when.tzinfo is None:
            when = when.replace(tzinfo=ZoneInfo(window.timezone))
        when = when.astimezone(UTC)
        if when <= now:
            raise BadStart(tr("The start time is in the past."))
        return when
    raise BadStart(tr("Choose now, the next maintenance window or a time."))
