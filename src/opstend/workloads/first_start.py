"""A first start that takes long, and how OpsTend waits for it.

Some software prepares much before it answers: the model service downloads a model of
gigabytes first. Its checks would fail long before it is ready, so the wait is sized
and followed instead of the usual minute of checks.

How long it may take (`allowance`) follows one rule: what the first start downloads,
at `MIN_RATE` (1 MB/s), plus `BASE_PATIENCE` (half an hour) for the image, loading and
a first answer; `OPEN_PATIENCE` (two hours) when the size is not known. What it
downloads is

* the chosen model's size, for an adapter whose model table ships with OpsTend (the
  model service of grethel-labs and its AI gateway, see `opstend.model_service`),
* otherwise what the adapter declares in `first_start.download_gb`; an adapter that
  declares `first_start` without a size gets the two hours.

An adapter that declares neither starts as usual.

How far it is (`follow`): every `POLL` seconds the container's state and log. It is
done when the port of its first check opens, or, for a service whose log OpsTend reads
(the model service of grethel-labs), when the log says it serves; that log also says
how far the download is and why it failed, and a download that does not move for
`STALL` has failed. A container that keeps stopping fails at once.

Where it is used:

* installing: `workload.deploy` with `later`, then `workload.first_start` (Zorec's model
  service has its own `model_service.start`, which follows the same way);
* trying a change on a copy of the data, and restore tests (`backups.try_out`).
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from opstend.adapters.runner import Runner
from opstend.i18n import tr, trn
from opstend.workloads.backends import backend_for
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import Environment, Workload

MIN_RATE = 1_000_000  # bytes per second the first start is given at least
BASE_PATIENCE = 1800.0  # for pulling the image, loading and the first answer
OPEN_PATIENCE = 7200.0  # a first start that takes long, of unknown size
STALL = 1800.0  # a download that does not move for this long has failed
STOPPED = 4  # polls in a row its container does not run: it has stopped
POLL = 15.0

# (what to say, how far in percent or None)
Say = Callable[[Any, float | None], Awaitable[None]]


def patience(size: int) -> float:
    """How long a first start that downloads `size` bytes may take; two hours when the
    size is not known.
    """
    return BASE_PATIENCE + size / MIN_RATE if size else OPEN_PATIENCE


def waiting_time(seconds: float) -> str:
    minutes = math.ceil(seconds / 60)
    if minutes < 120:
        return trn("{minutes} minute", "{minutes} minutes", minutes=minutes, by="minutes")
    return trn("{hours} hour", "{hours} hours", hours=math.ceil(minutes / 60), by="hours")


@dataclass
class Watch:
    """What a long first start is followed by."""

    workload: str  # the application's name, for the texts
    service: str  # whose port and log
    port: int
    allowed: float  # seconds
    reads_log: bool = False  # its log says how far it is (the model service's format)
    model: str = ""  # what it downloads, by name
    size: int = 0  # bytes, when known


def _model(w: Workload, adapter: Adapter) -> tuple[bool, dict[str, Any] | None]:
    """Whether OpsTend ships a model table for the adapter, and the chosen model in it."""
    from opstend import model_service as ms

    setting = ms.model_setting(adapter)
    if setting is None or not ms.table(adapter.id):
        return False, None
    return True, ms.entry(str(w.settings.get(setting.name) or ""), adapter.id)


def in_trial_mode(w: Workload) -> bool:
    """Whether `w` is a sealed copy that runs in its software's trial mode: its adapter
    gives a value for trials (`EnvVar.trial`) and leaves its downloads empty."""
    return (
        w.environment == Environment.SANDBOX
        and any(
            env.trial is not None and env.value == env.trial for s in w.services for env in s.env
        )
        and any(v.trial == "empty" for s in w.services for v in s.volumes)
    )


def allowance(w: Workload, adapter: Adapter | None) -> float | None:
    """How long the first start of `w` may take, or None for an ordinary start."""
    if adapter is None:
        return None
    if in_trial_mode(w) and (_model(w, adapter)[0] or adapter.first_start is not None):
        # A copy in the software's own trial mode downloads nothing (`VolumeSpec.trial`).
        return BASE_PATIENCE
    tabled, known = _model(w, adapter)
    if tabled:
        return patience(int((known or {}).get("size") or 0))
    if adapter.first_start is not None:
        return patience(int((adapter.first_start.download_gb or 0) * 1e9))
    return None


def watch(w: Workload, adapter: Adapter | None) -> Watch | None:
    """How to follow the first start of `w`, or None when it starts as usual."""
    from opstend import model_service as ms

    allowed = allowance(w, adapter)
    check = next(
        (t for t in w.tests if t.get("service") != "egress" and t.get("port")),
        None,
    )
    if allowed is None or adapter is None or check is None:
        return None
    _tabled, known = _model(w, adapter)
    return Watch(
        workload=w.name,
        service=str(check["service"]),
        port=int(check["port"]),
        allowed=allowed,
        reads_log=adapter.id in ms.LOG_FORMAT,
        model=str((known or {}).get("name") or ""),
        size=int((known or {}).get("size") or 0),
    )


async def container_log(
    w: Workload, runner: Runner, container: str
) -> tuple[bool | None, str]:
    """(running, the last lines of its log); running is None when it does not exist."""
    backend = backend_for(w)
    state = (await backend.states(runner, [container])).get(container)
    if state is None:
        return None, ""
    return state.running, await backend.log_tail(runner, container, 60)


async def port_open(w: Workload, runner: Runner, service: str, port: int) -> bool:
    """One attempt to open a port from inside the application's network, as its TCP
    checks do (curl's telnet scheme ends with a timeout once connected).
    """
    found = await backend_for(w).probe_tcp(runner, w.network_name, service, port)
    return bool(found.code in (0, 28, 49))


def waiting_text(workload: str, port: int, minutes: int) -> Any:
    return trn(
        "Waiting for {workload} to answer on port {port} ({minutes} minute so far)",
        "Waiting for {workload} to answer on port {port} ({minutes} minutes so far)",
        workload=workload,
        port=port,
        minutes=minutes,
        by="minutes",
    )


async def follow(
    w: Workload,
    runner: Runner,
    seen_by: Watch,
    say: Say | None = None,
    *,
    poll: float | None = None,
    stall: float | None = None,
    late: Callable[[str], str] | None = None,
) -> int:
    """Wait until the first start of `w` is done; returns the seconds it took. Raises
    RuntimeError, in plain words, when the container is gone or keeps stopping, when
    the service says it failed or its download stands still, or when it takes longer
    than allowed (`late` words that last one; it gets the time allowed).
    """
    from opstend import model_service as ms

    poll = POLL if poll is None else poll
    stall = STALL if stall is None else stall
    started = time.monotonic()
    container = w.container(seen_by.service)
    moved_at, last_done, stopped = started, -1.0, 0
    name = seen_by.model or seen_by.workload
    while True:
        waited = time.monotonic() - started
        running, log = await container_log(w, runner, container)
        if running is None:
            raise RuntimeError(
                tr(
                    "The container of {workload} is gone; deploy it again.",
                    workload=seen_by.workload,
                )
            )
        text: Any
        share: float | None = None
        if seen_by.reads_log:
            seen = ms.read_log(log)
            if seen.phase == "failed":
                raise RuntimeError(
                    tr("The model service did not start: {reason}", reason=seen.reason)
                )
            if seen.phase == "serving" and running:
                break
            if seen.done_gb is not None and seen.done_gb > last_done:
                moved_at, last_done = time.monotonic(), seen.done_gb
            if seen.phase == "downloading" and time.monotonic() - moved_at > stall:
                raise RuntimeError(
                    trn(
                        "The download of {model} has not moved for {minutes} minute. Check that "
                        "the host reaches huggingface.co; the application stays installed, and "
                        "its next start goes on from what is there.",
                        "The download of {model} has not moved for {minutes} minutes. Check "
                        "that the host reaches huggingface.co; the application stays "
                        "installed, and its next start goes on from what is there.",
                        model=name,
                        minutes=int(stall // 60),
                        by="minutes",
                    )
                )
            text, share = ms.progress_text(seen, name, int(waited // 60)), seen.share
        else:
            stopped = 0 if running else stopped + 1
            if stopped >= STOPPED:
                last = next((x.strip() for x in reversed(log.splitlines()) if x.strip()), "")
                raise RuntimeError(
                    tr(
                        "{workload} stopped before its API answered. Its log ends with: {line}",
                        workload=seen_by.workload,
                        line=last[-300:] or "–",
                    )
                )
            if running and await port_open(w, runner, seen_by.service, seen_by.port):
                break
            text = waiting_text(seen_by.workload, seen_by.port, int(waited // 60))
        if waited > seen_by.allowed:
            allowed = waiting_time(seen_by.allowed)
            raise RuntimeError(
                late(allowed)
                if late
                else tr(
                    "{workload} did not finish its first start within {time}.",
                    workload=seen_by.workload,
                    time=allowed,
                )
            )
        if say is not None:
            await say(text, share)
        await asyncio.sleep(poll)
    return int(time.monotonic() - started)
