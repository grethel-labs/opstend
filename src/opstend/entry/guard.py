"""Sign-in in front of published names (contract C2 of docs/design-publishing-and-panels.md).

An application that fills the slot `identity` and whose adapter says `forward_auth` is the
**guard provider**: the public entry asks it about every request to a name that requires
sign-in (see `opstend.entry.caddy`), and OpsTend keeps one guard per such name in it
through three actions of its adapter:

* `guard-add <hostname> <groups>`: the name is protected, only these groups may pass
  (comma-separated; an empty argument: anyone who can sign in). Repeating it replaces the
  groups.
* `guard-remove <hostname>`: the name is no longer protected there.
* `guard-list`: every name it protects, with the groups.

Each prints the panel envelope `{"format": 1, "data": ...}`. OpsTend appends `--` and the
arguments, each checked first: a host name and group names, never free text, never an
option. The guards follow the publications in the jobs that publish, change, withdraw and
remove them; the reconciler compares `guard-list` with the publications and proposes the
job `entry.guards` when they differ. The identity service's own publications are never
guarded: nobody could reach its sign-in page.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend.core.models import Publication, PublicationState
from opstend.entry.endpoint import GROUP
from opstend.i18n import tr
from opstend.system_services import Slot
from opstend.workloads.models import Environment, Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.core.store import Store
    from opstend.workloads.catalog import Adapter, ForwardAuth

ADD = "guard-add"
REMOVE = "guard-remove"
LIST = "guard-list"
GROUPS = "groups-list"  # optional read action: the groups people can choose from
ACTIONS = (ADD, REMOVE, LIST)
FEATURE = "entry-sign-in"  # in a node's feature list: it knows `forward_auth`
SEEN = "entry.guards"  # store meta: what `guard-list` said last, and when
LOOK_EVERY = timedelta(minutes=10)
ACTION = "entry.guards"  # the job that brings the guards in line with the publications
TARGET = "entry/guards"
HOSTNAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
GONE = ("removed", "expired", "draft")


@dataclass(frozen=True)
class GuardProvider:
    """The application that checks sign-in, and how the entry asks it."""

    workload: Workload
    forward_auth: ForwardAuth
    adapter: Adapter


def _adapter(adapters: dict[str, Any], w: Workload) -> Adapter | None:
    from opstend.workloads import redefine

    found = adapters.get(w.adapter or "")
    return redefine.definition(w, found if found is not None else None)


def provider(
    store: Store, adapters: dict[str, Any], *, running: bool = True
) -> GuardProvider | None:
    """The application that fills the identity slot with forward-auth: the oldest one.
    With `running` (to run its actions) only one that runs now; without, also one that is
    stopped for the moment (the entry keeps asking it, and gets no answer: 503)."""
    found: list[GuardProvider] = []
    for doc in store.list("workload"):
        if doc.get("state") in GONE or doc.get("environment", "production") != "production":
            continue
        w = Workload.model_validate(doc)
        if w.environment != Environment.PRODUCTION or not w.host_id:
            continue
        if running and w.state != WorkloadState.RUNNING:
            continue
        adapter = _adapter(adapters, w)
        if adapter is None or adapter.forward_auth is None:
            continue
        if Slot.IDENTITY not in adapter.provides:
            continue
        found.append(GuardProvider(w, adapter.forward_auth, adapter))
    found.sort(key=lambda g: (g.workload.created_at, g.workload.id))
    return found[0] if found else None


def can_guard(adapter: Adapter) -> bool:
    """Whether the adapter has the three guard actions."""
    return {a.id for a in adapter.actions} >= set(ACTIONS)


def is_provider_target(store: Store, adapters: dict[str, Any], pub: Publication) -> bool:
    """Whether a publication leads to the guard provider itself (never guarded: a loop)."""
    if pub.endpoint.kind != "workload":
        return False
    found = provider(store, adapters, running=False)
    return found is not None and pub.endpoint.workload == found.workload.id


def guarded(pub: Publication) -> bool:
    """Whether a publication asks for sign-in (web only)."""
    return pub.protocol == "http" and pub.sign_in.mode == "required"


def needs_guard(pub: Publication) -> bool:
    """Whether the provider must know this name: sign-in in front of all of it, or of
    some of its paths."""
    return guarded(pub) or (pub.protocol == "http" and any(r.mode == "sign_in" for r in pub.paths))


def groups_of(pub: Publication) -> list[str]:
    """The groups the provider lets through for this name."""
    return sorted(set(pub.sign_in.groups if guarded(pub) else pub.path_groups))


# -- what the provider is asked --------------------------------------------------------------


def check_hostname(hostname: str) -> str:
    if not HOSTNAME.fullmatch(hostname) or len(hostname) > 253:
        raise ValueError("a host name is expected")
    return hostname


def check_groups(groups: list[str]) -> list[str]:
    for group in groups:
        if not re.fullmatch(GROUP, group):
            raise ValueError(f"{group[:64]!r} is not a group name")
    return sorted(set(groups))


def argv(action: Any, args: list[str]) -> list[str]:
    """The command of a guard action with its checked arguments after `--`."""
    return [*action.command, *([] if action.command[-1:] == ["--"] else ["--"]), *args]


def arguments(action_id: str, hostname: str = "", groups: list[str] | None = None) -> list[str]:
    """The arguments of a guard action, each checked (C2)."""
    if action_id == LIST:
        return []
    name = check_hostname(hostname)
    if action_id == REMOVE:
        return [name]
    return [name, ",".join(check_groups(groups or []))]


def listed(data: Any) -> dict[str, list[str]]:
    """What `guard-list` said: host name -> groups. Anything else is refused."""
    if not isinstance(data, list):
        raise ValueError("guard-list did not answer with a list")
    out: dict[str, list[str]] = {}
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("hostname"), str):
            raise ValueError("guard-list answered with an item without a host name")
        groups = item.get("groups") or []
        if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
            raise ValueError("guard-list answered with groups that are not a list of names")
        out[item["hostname"].lower()] = sorted(set(groups))
    return out


# -- what should be ------------------------------------------------------------------------


def wanted(store: Store, adapters: dict[str, Any]) -> dict[str, list[str]]:
    """Host name -> groups: every live web publication that requires sign-in, except the
    provider's own."""
    from opstend.entry.service import publications

    out: dict[str, list[str]] = {}
    for pub in publications(store):
        if pub.state != PublicationState.LIVE or not needs_guard(pub):
            continue
        if is_provider_target(store, adapters, pub):
            continue
        out[pub.hostname] = groups_of(pub)
    return out


def seen(store: Store) -> dict[str, Any]:
    """What `guard-list` said last: {"provider", "at", "guards"}; empty when never asked."""
    try:
        found = json.loads(store.meta(SEEN) or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def differences(
    want: dict[str, list[str]], have: dict[str, list[str]]
) -> tuple[dict[str, list[str]], list[str]]:
    """(guards to add or change, host names whose guard goes)."""
    add = {n: g for n, g in sorted(want.items()) if have.get(n) != g}
    remove = sorted(n for n in have if n not in want)
    return add, remove


def due_to_look(store: Store, workload_id: str, now: datetime | None = None) -> bool:
    found = seen(store)
    if found.get("provider") != workload_id:
        return True
    try:
        at = datetime.fromisoformat(str(found.get("at")))
    except ValueError:
        return True
    return (now or datetime.now(UTC)) - at >= LOOK_EVERY


def proposal(store: Store, adapters: dict[str, Any]) -> list[dict[str, Any]]:
    """The job `entry.guards` when the provider's guards differ from the publications
    (as `guard-list` said last), in the form of `selfmanage.system_services`."""
    found = provider(store, adapters)
    if found is None or not can_guard(found.adapter):
        return []
    have = seen(store)
    if have.get("provider") != found.workload.id:
        return []
    add, remove = differences(wanted(store, adapters), dict(have.get("guards") or {}))
    if not add and not remove:
        return []
    return [
        {
            "target": TARGET,
            "key": TARGET,
            "title": tr("Bring the sign-in in front of published names in line"),
            "reason": tr(
                "{name} protects other names than the public entries that require sign-in",
                name=found.workload.name,
            ),
            "steps": [_step(add, remove)],
        }
    ]


def _step(add: dict[str, list[str]], remove: list[str]) -> Any:
    from opstend.core.jobs import Step

    return Step(action=ACTION, params={"add": add, "remove": remove})


def describe(params: dict[str, Any]) -> Any:
    add, remove = dict(params.get("add") or {}), list(params.get("remove") or [])
    if add and remove:
        return tr(
            "Require sign-in for {added}; no longer for {removed}",
            added=", ".join(sorted(add)),
            removed=", ".join(remove),
        )
    if add:
        return tr("Require sign-in for {added}", added=", ".join(sorted(add)))
    return tr("No longer require sign-in for {removed}", removed=", ".join(remove))


# -- asking the provider ---------------------------------------------------------------------


async def ask(rt: Any, action_id: str, args: list[str]) -> Any:
    """Run one of the provider's guard actions (or `groups-list`) in a one-off container
    beside its service and return the `data` of its answer. The demo answers itself."""
    from opstend.workloads import panel_run

    found = provider(rt.store, dict(rt.adapters()))
    if found is None:
        raise RuntimeError(
            tr("No sign-in service runs now. Start it under System services, then try again.")
        )
    action = next((a for a in found.adapter.actions if a.id == action_id), None)
    if action is None:
        raise RuntimeError(
            tr(
                "{name} needs an update before it can protect published names: its adapter "
                "has no action {action}.",
                name=found.workload.name,
                action=action_id,
            )
        )
    if rt.demo:
        return _demo(rt.store, action_id, args)
    try:
        code, out = await rt.backend.backup_ops().exchange(
            found.workload.id, argv(action, args), action.service, b"", {}, panel_run.TIMEOUT
        )
    except TimeoutError:
        raise RuntimeError(str(panel_run.Disagreed().message)) from None
    try:
        return panel_run.read(code, out).data
    except panel_run.PanelError as exc:
        raise RuntimeError(exc.message) from None


def _demo(store: Store, action_id: str, args: list[str]) -> Any:
    if action_id == ADD:
        return {"hostname": args[0], "groups": [g for g in args[1].split(",") if g]}
    if action_id == REMOVE:
        return {"hostname": args[0], "removed": True}
    if action_id == LIST:
        return [{"hostname": n, "groups": g} for n, g in wanted(store, {}).items()]
    return [{"name": "family"}, {"name": "friends"}, {"name": "ops"}]
