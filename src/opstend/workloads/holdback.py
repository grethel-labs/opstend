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
from opstend.workloads import (
    engines,
    ingress,
    panel,
    pending,
    requirements,
    stored_adapters,
    uses,
)

if TYPE_CHECKING:
    from opstend.core.store import Store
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


def _setting_says(data: dict[str, Any], key: str) -> bool:
    return any(isinstance(s, dict) and s.get(key) for s in data.get("settings") or [])


def _panel_1_1(data: dict[str, Any]) -> bool:
    pages = (data.get("panel") or {}).get("pages") or []
    return any(s.get("id") or s.get("draw") for p in pages for s in p.get("sections") or [])


def _says_proxy(data: dict[str, Any]) -> bool:
    return any(
        p.get("proxy_protocol") for s in data.get("services") or [] for p in s.get("ports") or []
    )


def proxy_wait(names: str) -> str:
    return tr(
        "Update OpsTend on these nodes first: {names}. An older version could not read an "
        "application whose port passes on the client's address.",
        names=names,
    )


def _kept() -> list[tuple[Callable[[dict[str, Any]], bool], str, Callable[[str], Any]]]:
    """(whether the adapter says it, the node feature it needs, why not yet)."""
    from opstend.entry import guard, paths
    from opstend.workloads.catalog import (
        APPLY_FEATURE,
        HASH_FEATURE,
        PROGRAMS_FEATURE,
        SUBSCRIPTION_FEATURE,
        WEB_FEATURE,
    )

    return [
        (
            lambda data: _setting_says(data, "hash"),
            HASH_FEATURE,
            lambda names: tr(
                "Update OpsTend on these nodes first: {names}. An older version would hand "
                "an application a password in the clear instead of its hash.",
                names=names,
            ),
        ),
        (
            lambda data: bool(data.get("closed_paths")),
            paths.FEATURE,
            lambda names: tr(
                "Update OpsTend on these nodes first: {names}. An older version could not "
                "read an adapter that closes paths of a published name.",
                names=names,
            ),
        ),
        (
            lambda data: _setting_says(data, "apply"),
            APPLY_FEATURE,
            lambda names: tr(
                "Update OpsTend on these nodes first: {names}. An older version would not pass "
                "a setting on to the application through its action.",
                names=names,
            ),
        ),
        (
            lambda data: _setting_says(data, "subscription"),
            SUBSCRIPTION_FEATURE,
            lambda names: tr(
                "Update OpsTend on these nodes first: {names}. An older version could not "
                "read an adapter with subscription credentials.",
                names=names,
            ),
        ),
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
            lambda data: bool(data.get("web")),
            WEB_FEATURE,
            lambda names: tr(
                "Update OpsTend on these nodes first: {names}. An older version could not "
                "read an adapter that names its web pages.",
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
            _panel_1_1,
            panel.FEATURE,
            lambda names: tr(
                "Update OpsTend on these nodes first: {names}. An older version could not "
                "read an adapter whose pages name their parts or draw a table.",
                names=names,
            ),
        ),
        (_says_proxy, ingress.PROXY_FEATURE, proxy_wait),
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


def silent_hosts(rt: Runtime) -> set[str]:
    """Hosts whose nodes are all down."""
    by_host: dict[str, list[str]] = {}
    for n in rt.fleet().nodes():
        if n.host_id:
            by_host.setdefault(n.host_id, []).append(n.state)
    return {h for h, states in by_host.items() if all(s == NodeState.DOWN for s in states)}


# A node that does not answer. One that is joining is on its way and counts again.
SILENT = (NodeState.SUSPECT, NodeState.DOWN)


def asleep(store: Store) -> set[str]:
    """The names of the nodes that are machines OpsTend keeps switched off with their data.
    They cannot be updated before the data is taken up, and without a vote they decide
    nothing: they hold nothing back."""
    from opstend.workloads import kept

    return {
        str(n.get("name"))
        for n in kept.off(store)
        if not n.get("voter") and n.get("state") in SILENT
    }


def old_nodes(rt: Runtime, feature: str, *, up_only: bool = False) -> list[str]:
    """Nodes that do not know `feature`. Empty in the demo. `up_only` leaves out those that
    are down: for what only the leader carries out."""
    if rt.demo:
        return []
    behind = [
        n
        for n in rt.fleet().nodes()
        if NodeState(n.state) != NodeState.LEFT
        and not (up_only and NodeState(n.state) == NodeState.DOWN)
        and feature not in n.features
    ]
    resting: set[str] = set()
    if any(NodeState(n.state) in SILENT and not n.voter for n in behind):
        resting = asleep(rt.store)
    return sorted(n.name for n in behind if n.name not in resting)


def _check_services(rt: Runtime, data: dict[str, Any]) -> None:
    """A setting bound to a subscription names a service of the list, or one the fleet
    added, and one of its fields (`opstend.subscriptions.services`)."""
    from opstend.subscriptions import services
    from opstend.workloads.catalog import Adapter, check_subscriptions

    try:
        check_subscriptions(Adapter.model_validate(data, extra="ignore"), services.known(rt.store))
    except ValueError as exc:
        raise HeldBack(str(exc)) from None


def _setting_keys() -> list[tuple[str, str]]:
    """(key of a setting, the node feature it needs). An installed application keeps the
    keys in its definition (`Workload.definition`); a node that does not know them could
    not read it, nor do what they ask."""
    from opstend.workloads.catalog import APPLY_FEATURE, HASH_FEATURE, SUBSCRIPTION_FEATURE

    return [
        ("apply", APPLY_FEATURE),
        ("subscription", SUBSCRIPTION_FEATURE),
        ("hash", HASH_FEATURE),
    ]


def _stamped(command: dict[str, Any]) -> dict[str, Any]:
    """Every adapter that is stored carries OpsTend's own list of what an older version
    may pass over (`stored_adapters`)."""
    data, kind = command.get("data"), command.get("kind")
    if command.get("op") != "put" or not isinstance(data, dict):
        return command
    if kind in ("adapter", pending.KIND):
        return {**command, "data": stored_adapters.stamped(data)}
    if kind == "workload" and data.get("definition"):
        definition = stored_adapters.stamped(data["definition"])
        return {**command, "data": {**data, "definition": definition}}
    return command


def trimmed(rt: Runtime, command: dict[str, Any]) -> dict[str, Any]:
    """The command as every node can keep it. A copy of a catalog adapter (one that
    followed its project's release) is stored without `web` while a node does not know
    the key: nothing is lost, the list of services to open reads the catalog."""
    from opstend.workloads.catalog import WEB_FEATURE

    command = _stamped(command)
    data = command.get("data")
    if command.get("op") != "put" or command.get("kind") not in ("adapter", pending.KIND):
        return command
    if not isinstance(data, dict) or not data.get("web"):
        return command
    shipped = rt.catalog.get(str(data.get("id")))
    if (
        shipped is None
        or shipped.web is None
        or data["web"] != shipped.web.model_dump(mode="json")
        or not old_nodes(rt, WEB_FEATURE)
    ):
        return command
    return {**command, "data": {k: v for k, v in data.items() if k != "web"}}


def hold_back(rt: Runtime, command: dict[str, Any]) -> None:
    """Refuse to store an adapter that a node of the fleet could not keep (`Runtime.write`),
    and an application whose definition says a key such a node does not know."""
    data = command.get("data")
    # A new version that waits beside an approved adapter is held back the same way.
    kind = command.get("kind")
    if command.get("op") != "put" or not isinstance(data, dict):
        return
    if kind == "workload":
        from opstend.workloads.subscribed import BINDING_FEATURE

        stored = rt.store.get("workload", str(command.get("id"))) or {}
        if (
            data.get("subscriptions")
            and not stored.get("subscriptions")
            and (old := old_nodes(rt, BINDING_FEATURE))
        ):
            raise HeldBack(
                tr(
                    "Update OpsTend on these nodes first: {names}. An older version could "
                    "not run this application as its adapter describes it.",
                    names=", ".join(old),
                )
            )
        if (
            _says_proxy(data)
            and not _says_proxy(stored)
            and (old := old_nodes(rt, ingress.PROXY_FEATURE))
        ):
            raise HeldBack(proxy_wait(", ".join(old)))
        definition = data.get("definition")
        if not isinstance(definition, dict):
            return
        # Only where it comes in (installation, update, a new definition): the writes of an
        # application that already says it (its state, its checks) must go on.
        before = stored.get("definition")
        for key, feature in _setting_keys():
            if (
                _setting_says(definition, key)
                and not (isinstance(before, dict) and _setting_says(before, key))
                and (old := old_nodes(rt, feature))
            ):
                raise HeldBack(
                    tr(
                        "Update OpsTend on these nodes first: {names}. An older version could "
                        "not run this application as its adapter describes it.",
                        names=", ".join(old),
                    )
                )
        return
    if kind == "publication":
        from opstend.entry import paths, trust

        # A node that does not know the rules would serve the name without them.
        before = (rt.store.get(kind, str(command.get("id"))) or {}).get("paths")
        if data.get("paths") and not before and (old := old_nodes(rt, paths.FEATURE)):
            raise HeldBack(paths.wait_text(old))
        known = (rt.store.get(kind, str(command.get("id"))) or {}).get("upstream_trust")
        checked = (data.get("upstream_trust") or {}).get("check", "none") != "none"
        if checked and not known and (old := old_nodes(rt, trust.FEATURE)):
            raise HeldBack(trust.wait_text(old))
        return
    if kind not in ("adapter", pending.KIND):
        return
    if _setting_says(data, "subscription"):
        _check_services(rt, data)
    for says, feature, why in _kept():
        if says(data) and (old := old_nodes(rt, feature)):
            raise HeldBack(why(", ".join(old)))
