"""Going back to an earlier version of an application (a restore, the way back after a move)
brings back its data and software, never more access than it has today."""

from __future__ import annotations

from typing import Any

from opstend.deploy.spec import Exposure
from opstend.workloads import redefine, uses
from opstend.workloads.models import Workload

# What a person decided about who reaches the application, and whether it runs at all.
TODAY = ("network", "connections", "closed_off", "listen_all", "emergency", "opens", "keep_stopped")

_WIDTH = {Exposure.INTERNAL: 0, Exposure.LAN: 1, Exposure.PUBLIC: 2}


def keep(then: Workload, today: Workload) -> Workload:
    """`then`, an earlier state of the application, with the access of `today`."""
    out = then.model_copy(deep=True)
    current = today.model_copy(deep=True)
    for name in TODAY:
        setattr(out, name, getattr(current, name))
    _ports(out, current, redefine.new_install_exposures(then))
    return _services_it_uses(out, current)


def _ports(out: Workload, today: Workload, defaults: dict[tuple[str, int, str], Any]) -> None:
    now = {(s.name, p.container, p.protocol): p for s in today.services for p in s.ports}
    # Names of today that the earlier version does not have: where a port's service went.
    renamed = {name for name, _, _ in now} - {s.name for s in out.services}
    for service in out.services:
        for port in service.ports:
            key = (service.name, port.container, port.protocol)
            if found := now.get(key):
                port.exposure, port.hostname = found.exposure, found.hostname
                continue
            # A port that is not there today: at most as a new installation would have it,
            # and where its service was renamed, at most as the same port is today.
            widest = defaults.get(key, Exposure.INTERNAL)
            same = [
                p for (name, *rest), p in now.items() if name in renamed and rest == list(key[1:])
            ]
            if narrowest := min(same, key=lambda p: _WIDTH[p.exposure], default=None):
                widest = narrowest.exposure
            if _WIDTH[port.exposure] > _WIDTH[widest]:
                port.exposure, port.hostname = widest, None
            if narrowest and port.exposure == Exposure.PUBLIC:
                port.hostname = narrowest.hostname
            if port.exposure != Exposure.PUBLIC:
                port.hostname = None
            if out.closed_off is not None:
                entry = f"{port.container}/{port.protocol}"
                out.closed_off.setdefault(service.name, {})[entry] = {
                    "exposure": str(port.exposure),
                    "hostname": port.hostname,
                }
                port.exposure, port.hostname = Exposure.INTERNAL, None


def _services_it_uses(out: Workload, today: Workload) -> Workload:
    """The keys are those of today: one of an earlier time may have been switched off."""
    now = {u.slot: u for u in today.uses}
    out.uses = [now.get(u.slot, u) for u in out.uses]
    slots = {u.slot for u in out.uses}
    return uses.apply(out, [w for w in today.wiring if w.slot in slots])


def differs(then: Workload, now: Workload) -> bool:
    """Whether containers made from `then` would give other access than `now`."""
    was = uses.apply(then, then.wiring)
    same = ("network", "connections", "closed_off", "listen_all")
    return (
        any(getattr(was, name) != getattr(now, name) for name in same)
        or was.wiring != now.wiring
        or [s.ports for s in was.services] != [s.ports for s in now.services]
    )
