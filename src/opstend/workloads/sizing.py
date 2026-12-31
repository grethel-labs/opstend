"""The memory limit a person chose for a service of an application (#1225).

The services carry the limit that is in force; `Workload.memory` says which of them a
person chose, so that an update of the adapter or a restore puts the choice back on. The
application's own `resources.memory_mb`, which placing it counts, moves by the difference.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from opstend.i18n import joined, tr
from opstend.workloads.backends import backend_for

if TYPE_CHECKING:
    from opstend.adapters.runner import Runner
    from opstend.workloads.catalog import Adapter
    from opstend.workloads.models import Workload

log = logging.getLogger(__name__)

# In a node's feature list: it keeps a chosen memory limit when it stores an application.
FEATURE = "app-sizes"
MINIMUM_MB = 32
MAXIMUM_MB = 1024 * 1024


def _set(w: Workload, limits: dict[str, int]) -> None:
    for service in w.services:
        if (mb := limits.get(service.name)) is not None:
            w.resources.memory_mb = max(1, w.resources.memory_mb + mb - service.memory_mb)
            service.memory_mb = mb


def changed(w: Workload, adapter: Adapter, wanted: dict[str, int | None]) -> dict[str, int]:
    """What is chosen after `wanted`: a limit in MB per service, None for the adapter's
    own again. Raises what cannot be chosen, and when nothing would change."""
    defaults = {s.name: s.memory_mb for s in adapter.services}
    now = {s.name: s.memory_mb for s in w.services}
    out = dict(w.memory)
    differs = False
    for name, mb in wanted.items():
        if name not in now or name not in defaults:
            raise ValueError(tr("The application has no service “{name}”.", name=name))
        if mb is None:
            out.pop(name, None)
        elif MINIMUM_MB <= mb <= MAXIMUM_MB:
            out[name] = mb
        else:
            raise ValueError(
                tr("A service needs at least {minimum} MB of memory.", minimum=MINIMUM_MB)
            )
        differs = differs or now[name] != (defaults[name] if mb is None else mb)
    if not differs:
        raise ValueError(tr("Nothing would change."))
    return out


def merged(w: Workload, wanted: dict[str, int | None]) -> dict[str, int]:
    """What is chosen once `wanted` is put over what `w` has chosen; a job says only what
    was asked for, so that it does not take back what was chosen since it was prepared."""
    over = {**w.memory, **wanted}
    return {name: mb for name, mb in over.items() if mb is not None}


def sized(w: Workload, adapter: Adapter, chosen: dict[str, int]) -> Workload:
    """A copy of `w` with exactly the limits `chosen`; every other service it chose before
    goes back to the adapter's."""
    out = w.model_copy(deep=True)
    defaults = {s.name: s.memory_mb for s in adapter.services}
    _set(out, {name: defaults[name] for name in w.memory if name in defaults} | chosen)
    out.memory = dict(chosen)
    return out


def said(before: Workload, after: Workload, then: str) -> str:
    """What a finished change says: the new limits first, then `then`."""
    old = {s.name: s.memory_mb for s in before.services}
    new = [
        tr("{service} now has at most {mb} MB.", service=s.name, mb=s.memory_mb)
        for s in after.services
        if old.get(s.name, s.memory_mb) != s.memory_mb
    ]
    return joined([*new, then], " ") if new else then


def suspected(before: Workload, after: Workload) -> str:
    """Why a change that only lowers memory limits most likely failed; "" for any other.
    A process killed inside a container that keeps running is not told by the container."""
    same = (before.settings, before.secrets, before.subscriptions) == (
        after.settings,
        after.secrets,
        after.subscriptions,
    )
    old = {s.name: s.memory_mb for s in before.services}
    lower = [s for s in after.services if s.memory_mb < old.get(s.name, 0)]
    if not same or not lower:
        return ""
    return joined(
        [
            tr("{service} was given at most {mb} MB: it may have run out of memory.",
               service=s.name, mb=s.memory_mb)
            for s in lower
        ],
        " ",
    )  # fmt: skip


def lowers(before: Workload, after: Workload) -> bool:
    old = {s.name: s.memory_mb for s in before.services}
    return any(s.memory_mb < old.get(s.name, 0) for s in after.services)


def unshown(
    before: Workload, after: Workload, suggested: dict[str, int], used: dict[str, int]
) -> str:
    """Why less memory may not be given without a trial, "" where it may: no service gets
    less than it uses now (`used`), or, where that cannot be read, than its adapter
    suggests."""
    old = {s.name: s.memory_mb for s in before.services}
    for service in after.services:
        name, mb = service.name, service.memory_mb
        if mb >= old.get(name, 0):
            continue
        if name in used and used[name] > mb:
            return tr(
                "{service} uses {used} MB now, so it is given less only after a trial.",
                service=name,
                used=used[name],
            )
        if name not in used and mb < suggested.get(name, 0):
            return tr(
                "What {service} uses cannot be read, so it gets less than the suggested "
                "{suggested} MB only after a trial.",
                service=name,
                suggested=suggested[name],
            )
    return ""


async def used_now(runner: Runner, w: Workload) -> dict[str, int]:
    """What each service takes just now in MB; {} where its runtime or host cannot say."""
    ask = getattr(backend_for(w), "memory_used", None)  # not every runtime can
    if ask is None:
        return {}
    try:
        return dict(await asyncio.wait_for(ask(runner, w), 10))  # two commands of the host
    except Exception as exc:  # a host that does not answer, however it fails
        log.info("could not read what %s uses: %s", w.id, exc)
        return {}


def put_on(target: Workload, chosen: dict[str, int]) -> None:
    """The person's choice on an application built anew from its adapter, for the services
    it still has."""
    names = {s.name for s in target.services}
    target.memory = {name: mb for name, mb in chosen.items() if name in names}
    _set(target, target.memory)


def carried(then: Workload, today: Workload) -> Workload:
    """`then`, an earlier state of the application, with the limits chosen today."""
    names = today.memory.keys() | then.memory.keys()
    _set(then, {s.name: s.memory_mb for s in today.services if s.name in names})
    then.memory = dict(today.memory)
    return then
