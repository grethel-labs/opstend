"""The pause before a service that keeps failing to start ends, so that systemd and OpenRC
start it again less and less often (#778).

The pause comes after the failed start, never before one: whatever starts the service from
outside (an update, its way back, a person) starts it at once. The first `FREE` failures
in a row are retried as quickly as before, which covers the time an update and the
installer wait for an answer; then the pause grows up to `LONGEST` seconds, and it never
gives up. A restart for an update (status 75) is no failure. Errors at import and a
process ended by a signal are not seen here.

The count belongs to one version and lives beside the data. Where it cannot be read or
written, nothing waits.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from opstend import __version__

FILE = "start-failures.json"
FREE = 10
FIRST = 10
LONGEST = 300


@dataclass(frozen=True)
class Failure:
    pause: int
    known: bool  # the same error as the time before


def _read(data: Path) -> dict[str, object]:
    try:
        found = json.loads((data / FILE).read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def failed(data: Path, error: str, *, version: str = __version__) -> Failure:
    """Count a failed start; how long to wait before it ends."""
    before = _read(data)
    if before.get("version") != version:
        before = {}
    count = before.get("count")
    count = count + 1 if isinstance(count, int) else 1
    pause = 0 if count <= FREE else min(LONGEST, FIRST * 2 ** min(count - FREE - 1, 10))
    record = {"version": version, "count": count, "error": error, "until": time.time() + pause}
    try:
        part = data / (FILE + ".part")
        part.write_text(json.dumps(record))
        part.replace(data / FILE)
    except OSError:
        return Failure(0, False)
    return Failure(pause, before.get("error") == error)


def started(data: Path) -> None:
    """The service runs: the next failure is the first one."""
    with contextlib.suppress(OSError):
        (data / FILE).unlink(missing_ok=True)


def pausing(data: Path) -> bool:
    """Whether the service waits after a failed start: systemd calls it active then."""
    until = _read(data).get("until")
    return isinstance(until, int | float) and until > time.time()


class _LastError(logging.Filter):
    """What the web server's traceback ends with; a known one is not told again."""

    def __init__(self, data: Path) -> None:
        super().__init__()
        self.error = ""
        known = _read(data)
        self.known = str(known.get("error") or "") if known.get("version") == __version__ else ""

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        if not text.startswith("Traceback"):
            return True
        self.error = text.rstrip().rsplit("\n", 1)[-1][:300]
        return self.error != self.known


def run(data: Path, serve: Callable[[], int]) -> int:
    """`serve`, and after a failed start the pause. The pause is a new, empty program in
    this process: every port and lock of the failed one is free meanwhile, and a stop or
    restart ends it at once."""
    seen = _LastError(data)
    web = logging.getLogger("uvicorn.error")
    web.addFilter(seen)
    try:
        return serve()
    except (Exception, SystemExit) as exc:
        if isinstance(exc, SystemExit) and exc.code in (0, None):
            raise
        code = exc.code if isinstance(exc, SystemExit) else 1
        status = code if isinstance(code, int) else 1
        error = seen.error or f"{type(exc).__name__}: {exc}"[:300]
        found = failed(data, error)
        if not found.pause and not found.known:
            raise  # as ever: the whole story, and again soon
        if not found.known and not isinstance(exc, SystemExit):
            traceback.print_exc()
        when = f"Next try in {found.pause} seconds." if found.pause else "It is tried again."
        print(f"OpsTend could not start: {error}. {when}", file=sys.stderr, flush=True)
        if found.pause:
            sys.stdout.flush()
            wait = "import sys, time; time.sleep(float(sys.argv[1])); sys.exit(int(sys.argv[2]))"
            os.execv(sys.executable,  # noqa: S606
                     [sys.executable, "-I", "-c", wait, str(found.pause), str(status)])  # fmt: skip
        return status
    finally:
        web.removeFilter(seen)
