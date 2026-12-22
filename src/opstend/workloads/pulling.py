"""Downloading an image, tried again where the failure may pass.

A registry that answers with a server error, too slowly or not to the end, or asks for
patience (`toomanyrequests`), is asked again. A real answer (a sign-in is needed, the
image or version is unknown, the data does not match its digest) and anything not known
to pass fails at once. The line follows `scripts/ci/pull-image.sh`; two of Podman's own
wordings are known here too: a connection closed without an answer (`…: EOF` at the end of
the error) and a 429 without a text.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable

from opstend.adapters.runner import CommandError, Result
from opstend.core import journal
from opstend.i18n import tr

# Pauses before the second, third and fourth attempt. No attempt starts later than
# `WINDOW` seconds after the first failure.
PAUSES = (5, 20, 60)
WINDOW = 120
REASON = 300  # characters of Podman's message kept in an attempt's line
sleep = asyncio.sleep
clock = time.monotonic

_REAL = re.compile(
    r"unauthorized|authentication required|denied| 40[134]\b|manifest unknown|not found"
    r"|no such|digest (did not|does not) match",
    re.I,
)
_PASSING = re.compile(
    r"status(?: ?code)?:? 5\d\d|bad gateway|service unavailable|gateway time-?out"
    r"|internal server error|timeout|timed out|connection reset|connection refused"
    r"|broken pipe|unexpected eof|tls handshake|temporary failure|toomanyrequests"
    r"|too many requests|status ?code: 429\b"
    r"|^error: .*: eof$",
    re.I | re.M,
)


def passing(output: str) -> bool:
    """Whether Podman's failure may pass by itself."""
    return not _REAL.search(output) and bool(_PASSING.search(output))


def _reason(result: Result) -> str:
    lines = (result.stderr or result.stdout).strip().splitlines()
    if not lines:
        return "–"
    said = lines[-1].strip().removeprefix("Error: ")
    if len(said) <= REASON:
        return said
    # The end says what went wrong; cut before it, between two words.
    return "…" + said[-REASON:].partition(" ")[2]


async def retried(image: str, argv: list[str], once: Callable[[], Awaitable[Result]]) -> Result:
    """`once` (one `podman pull` of `image`) until it works, a real answer says no, or the
    attempts are used up. Every failed attempt is noted for the job's record. A command
    that ran out of time is a result like any other (code 124), with the caller's `argv`."""
    name = image.split("@")[0]
    total = len(PAUSES) + 1
    first_failure: float | None = None
    for attempt, pause in enumerate((*PAUSES, None), 1):
        try:
            result = await once()
        except (TimeoutError, CommandError) as exc:
            result = Result(argv, 124, "", str(exc) or "it timed out")
        if result.code == 0:
            if attempt > 1:
                journal.note(
                    tr(
                        "{image} was downloaded at attempt {n} of {total}.",
                        image=name,
                        n=attempt,
                        total=total,
                    )
                )
            return result
        again = passing(result.stderr or result.stdout)
        if first_failure is None:
            if not again:
                return result  # a real answer, told by the caller
            first_failure = clock()
        if not again or pause is None or clock() - first_failure + pause > WINDOW:
            break
        journal.note(
            tr(
                "Downloading {image} failed (attempt {n} of {total}): {reason}. Trying again "
                "after a pause (seconds: {seconds}).",
                image=name,
                n=attempt,
                total=total,
                reason=_reason(result),
                seconds=pause,
            )
        )
        await sleep(pause)
    journal.note(
        tr(
            "Downloading {image} failed (attempt {n} of {total}): {reason}. Not trying again.",
            image=name,
            n=attempt,
            total=total,
            reason=_reason(result),
        )
    )
    return result
