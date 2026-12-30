"""Whether anything gets out of the applications of a computer (#1239).

An application can run, answer and look healthy while nothing it sends arrives anywhere.
Nothing is sent to the outside to find out: each computer looks at what its own kernel
says (does it pass packets on, is there a default route) and at what its outbound proxies
already wrote down. Only what lasts is said: a router that restarts is not a fault here.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from pathlib import Path

KIND = "way_out"  # id: the host
HOLD_S = 600.0  # what passes within this is not said
LOG_EVERY_S = 300.0
STALE_S = 900.0  # nobody asked anything for this long: nothing is known
_UP = 0x0001  # RTF_UP


def ip_forward(path: Path = Path("/proc/sys/net/ipv4/ip_forward")) -> bool:
    """False only where the kernel says it passes nothing on."""
    try:
        return path.read_text().strip() != "0"
    except OSError:
        return True


def default_route(
    four: Path = Path("/proc/net/route"), six: Path = Path("/proc/net/ipv6_route")
) -> bool:
    """Whether there is a default route, of either family. True where it cannot be read."""
    try:
        for line in four.read_text().splitlines()[1:]:
            f = line.split()
            if len(f) > 7 and f[1] == f[7] == "00000000" and int(f[3], 16) & _UP:
                return True
        for line in six.read_text().splitlines():
            f = line.split()
            # The kernel's own "unreachable" entry for ::/0 hangs on the loopback.
            if len(f) > 9 and f[0] == "0" * 32 and f[1] == "00" and f[9] != "lo":
                return True
    except (OSError, ValueError):
        return True
    return False


def nothing_reached(logs: Sequence[str], now: float) -> bool:
    """Whether the outbound proxies (Squid's access log) have failed to reach anything for
    ten minutes: several destinations, nothing answered since, and somebody still asking.
    What the allowlist refuses says nothing about the way out."""
    failed: list[tuple[float, str]] = []
    reached = 0.0
    for text in logs:
        for line in text.splitlines():
            f = line.split()
            if len(f) < 7 or "/" not in f[3] or "DENIED" in f[3]:
                continue
            try:
                at, status = float(f[0]), int(f[3].rsplit("/", 1)[1])
            except ValueError:
                continue
            if status == 503:  # no name, no connection
                failed.append((at, f[6].rsplit(":", 1)[0]))
            elif 0 < status < 500:
                reached = max(reached, at)
    since = [(at, host) for at, host in failed if at > reached]
    if len({host for _, host in since}) < 2:
        return False
    times = [at for at, _ in since]
    return max(times) - min(times) >= HOLD_S and now - max(times) <= STALE_S


class Watch:
    """What a computer remembers of itself between rounds."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.since: dict[str, float] = {}
        self.read_at: float | None = None  # the proxies' logs
        self.proxies_silent = False

    def held(self, what: str, wrong: bool) -> bool:
        """Whether something has been wrong for `HOLD_S` without a break."""
        if not wrong:
            self.since.pop(what, None)
            return False
        return self.clock() - self.since.setdefault(what, self.clock()) >= HOLD_S

    def read_due(self) -> bool:
        return self.read_at is None or self.clock() - self.read_at >= LOG_EVERY_S
