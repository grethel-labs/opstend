"""The host port a person chose for a published port of an application (#1225).

`Workload.chosen_ports` says which of them a person chose ("80/tcp" -> 8080);
`Workload.host_ports` stays what everything reads, and `plan.host_ports_on` puts the choice
there on every placement. It is never replaced by another number: where it is taken, the
preview says so. Inside its containers the application keeps its own port.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from opstend.i18n import tr
from opstend.workloads.backends import traits_of
from opstend.workloads.models import PASSED_ON, TAKEN_PORTS, own_ports

if TYPE_CHECKING:
    from opstend.workloads.catalog import Adapter
    from opstend.workloads.models import Workload

# In a node's feature list: it keeps a chosen port when it stores or places an application.
FEATURE = "app-ports"
# What OpsTend itself, or a fixed setting of another part, reaches at a port it was told once.
# Slots whose application others reach at an address that does not follow by itself. Sign-in:
# the entry asks it about every guarded request, and OpsTend keeps its issuer address.
_HELD_BY_OPSTEND = {"public-entry", "secrets", "vulnerability-data", "ai-engine", "identity"}


def key(port: int, protocol: str) -> str:
    return f"{port}/{protocol}"


def fixed(w: Workload, adapter: Adapter) -> str:
    """Why no port of `w` can be chosen, "" where one can."""
    kind = traits_of(w.runtime)
    if kind.own_machine:
        return tr("{name} has a machine of its own. Its ports cannot be changed yet.", name=w.name)
    if not kind.shares_host_ports:  # a container with its own address publishes nothing
        return tr(
            "{name} has an address of its own and is reached at its own ports, which cannot "
            "be changed yet.",
            name=w.name,
        )
    provides = {str(slot) for slot in adapter.provides}
    if w.listen_all or "public-entry" in provides:
        return tr(
            "{name} is the public entry: browsers expect it at ports 80 and 443.", name=w.name
        )
    if provides & _HELD_BY_OPSTEND:
        return tr(
            "OpsTend and other applications reach {name} at this port. It cannot be changed yet.",
            name=w.name,
        )
    return ""


def offered(w: Workload) -> list[dict[str, Any]]:
    """Every port a person can choose, with its own number and the one in use."""
    own = set(own_ports(w))
    return [
        {
            "key": key(p.container, p.protocol),
            "service": s.name,
            "default": p.container,
            "current": w.host_port(p.container, p.protocol),
            "chosen": w.chosen_ports.get(key(p.container, p.protocol)),
        }
        for s in w.services
        for p in s.ports
        if (p.container, p.protocol) in own
    ]


def changed(w: Workload, wanted: dict[str, int | None]) -> dict[str, int]:
    """What is chosen after `wanted`: a host port per published port, None (or its own
    number) for the application's own again. Raises what cannot be chosen, and when
    nothing would change."""
    own = {key(port, protocol): (port, protocol) for port, protocol in own_ports(w)}
    out = dict(w.chosen_ports)
    for name, number in wanted.items():
        if name not in own:
            raise ValueError(tr("The application publishes no port “{port}”.", port=name))
        port, protocol = own[name]
        if number is None or number == port:
            out.pop(name, None)
            continue
        if not 1 <= number <= 65535:
            raise ValueError(tr("A port is a number from 1 to 65535."))
        holder = TAKEN_PORTS.get((number, protocol))
        if number in PASSED_ON:
            holder = "OpsTend"
        if holder:
            raise ValueError(tr("Port {port} is used by {name}.", port=number, name=holder))
        out[name] = number
    if out == w.chosen_ports:
        raise ValueError(tr("Nothing would change."))
    used = [(out.get(name, port), protocol) for name, (port, protocol) in own.items()]
    if len(set(used)) != len(used):
        raise ValueError(tr("Two ports of the application cannot use the same number."))
    return out


def merged(w: Workload, wanted: dict[str, int | None]) -> dict[str, int]:
    """What is chosen once `wanted` is put over what `w` has chosen; a job says only what
    was asked for, so that it does not take back what was chosen since it was prepared."""
    over = {**w.chosen_ports, **wanted}
    own = {key(port, protocol): port for port, protocol in own_ports(w)}
    return {n: v for n, v in over.items() if v is not None and n in own and v != own[n]}


def chosen(w: Workload, choice: dict[str, int]) -> Workload:
    """A copy of `w` published on exactly the chosen ports; a port that had a choice and
    has none now goes back to the application's own number."""
    out = w.model_copy(deep=True)
    out.host_ports = {n: v for n, v in w.host_ports.items() if n not in w.chosen_ports} | choice
    out.chosen_ports = dict(choice)
    return out
