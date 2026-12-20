"""What is not stored yet because a node of an earlier version could not keep it.

Nodes of an earlier version read a stored adapter strictly and would refuse one with a
key they do not know, which breaks everything that node does with adapters; and they
would not do what the key asks for. So such an adapter waits until every node knows it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from opstend.core.models import NodeState
from opstend.i18n import tr
from opstend.workloads import engines, pending, requirements, uses

if TYPE_CHECKING:
    from opstend.runtime import Runtime


class HeldBack(RuntimeError):
    """An adapter that waits; its message is a sentence written for people."""


def _requires(data: dict[str, Any]) -> bool:
    parts = [data, *(data.get("services") or [])]
    if any(p.get("requires") or p.get("prefers") for p in parts):
        return True
    return any(
        d.get("vendor") or d.get("api") or d.get("memory_mb") or d.get("service")
        for d in data.get("devices") or []
    )


def _engine(data: dict[str, Any]) -> bool:
    return engines.SLOT in (data.get("provides") or []) or any(
        u.get("slot") == engines.SLOT for u in data.get("uses") or []
    )


def _kept() -> list[tuple[Callable[[dict[str, Any]], bool], str, Callable[[str], Any]]]:
    """(whether the adapter says it, the node feature it needs, why not yet)."""
    from opstend.entry import guard
    from opstend.workloads.catalog import PROGRAMS_FEATURE

    return [
        (
            lambda data: bool(data.get("program")),
            PROGRAMS_FEATURE,
            lambda names: tr(
                "Update OpsTend on these nodes first: {names}. An older version could not "
                "read an adapter that names its program.",
                names=names,
            ),
        ),
        (
            lambda data: bool(data.get("forward_auth")),
            guard.FEATURE,
            lambda names: tr(
                "Update OpsTend on these nodes first: {names}. An older version could not "
                "read an adapter that checks sign-in for published names.",
                names=names,
            ),
        ),
        (
            lambda data: any(
                isinstance(u, dict) and u.get("slot") == uses.DIRECTORY
                for u in data.get("uses") or []
            ),
            uses.DIRECTORY_FEATURE,
            lambda names: tr(
                "Update OpsTend on these nodes first: {names}. An older version could not "
                "give an application the Directory.",
                names=names,
            ),
        ),
        (
            _engine,
            engines.FEATURE,
            lambda names: tr(
                "Update OpsTend on these nodes first: {names}. An older version would leave the "
                "port of an AI engine open to the local network.",
                names=names,
            ),
        ),
        (
            lambda data: bool(data.get("uses")),
            uses.FEATURE,
            lambda names: tr(
                "Update OpsTend on these nodes first: {names}. An older version would not keep "
                "an application connected to the services it uses.",
                names=names,
            ),
        ),
        (
            _requires,
            requirements.FEATURE,
            lambda names: tr(
                "Update OpsTend on these nodes first: {names}. An older version would not "
                "check what this application requires of a host.",
                names=names,
            ),
        ),
    ]


def old_nodes(rt: Runtime, feature: str) -> list[str]:
    """Nodes that do not know `feature`. Empty in the demo."""
    if rt.demo:
        return []
    return sorted(
        n.name
        for n in rt.fleet().nodes()
        if NodeState(n.state) != NodeState.LEFT and feature not in n.features
    )


def hold_back(rt: Runtime, command: dict[str, Any]) -> None:
    """Refuse to store an adapter that a node of the fleet could not keep (`Runtime.write`)."""
    data = command.get("data")
    # A new version that waits beside an approved adapter is held back the same way.
    kind = command.get("kind")
    if (
        kind not in ("adapter", pending.KIND)
        or command.get("op") != "put"
        or not isinstance(data, dict)
    ):
        return
    for says, feature, why in _kept():
        if says(data) and (old := old_nodes(rt, feature)):
            raise HeldBack(why(", ".join(old)))
