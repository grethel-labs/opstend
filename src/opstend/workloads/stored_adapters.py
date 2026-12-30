"""Reading an adapter the cluster has stored (#1068).

A node that is behind (during a rolling update, or after it was away) meets adapters a
newer version wrote. Each is read on its own: one this version cannot keep drops out
alone and is named, the others stay.

A key this version does not know is taken to matter: leaving it out could run the
application less strictly than written. It is passed over only where it holds nothing,
or where the version that wrote it marked it as only telling (`may_skip`): a text or an
order for people, at the top of an adapter or in a setting. Whoever adds such a key
declares that at the field (``Field(json_schema_extra=MAY_SKIP)``); OpsTend writes the
list into the stored adapter itself and never takes one from a file or a draft.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from opstend.i18n import tr
from opstend.refusals import ForReader

if TYPE_CHECKING:
    from opstend.core.store import Store
    from opstend.workloads.catalog import Adapter

LIST = "may_skip"
MAY_SKIP: dict[str, Any] = {LIST: True}
# Steps that run an application by its definition: refused where this version cannot read it.
RUNS = frozenset(
    f"workload.{name}"
    for name in (
        "deploy",
        "first_start",
        "update",
        "move",
        "configure",
        "recover",
        "restore",
        "test",
        "verify_backup",  # a test restore starts it in a sandbox
        "run_action",
        "reopen",
        "rewire",
        "network",
        "egress",
        "relocate",
        "relocate_back",
        "relocate_resume",
    )
)
# Steps that stay possible: they stop, close, keep or remove it, or only start again the
# containers that are there. Every step on an application is in one of the two lists
# (tests/test_stored_adapters.py); `workload.power` and an operation an outside app was
# granted depend on what they are asked to do.
ALWAYS = frozenset(
    f"workload.{name}"
    for name in (
        "backup",
        "delete_backup",
        "delete_set_aside",
        "delete_aside",
        "put_back_aside",
        "disk_checked",
        "offsite_push",
        "offsite_verify",
        "offsite_fetch",
        "close",
        "remove",
        "discard_machine",
        "relocate_clean",
        "forwarders",
        "own_data",
    )
)
DEPENDS = frozenset({"workload.power", "workload.scoped_operation"})


class Unreadable(ForReader, ValueError):
    """This version of OpsTend cannot keep the adapter."""


def too_new(name: str) -> str:
    return tr(
        "{name} needs a newer version of OpsTend on this node. Update OpsTend, then try again.",
        name=name,
    )


def _empty(value: Any) -> bool:
    return value is None or value == [] or value == {} or value == ""


def _place(loc: tuple[Any, ...]) -> str:
    """Where a key stands, as `may_skip` names it, or "" where none may be passed over:
    only the top of an adapter and a setting."""
    if len(loc) == 1:
        return str(loc[0])
    if len(loc) == 3 and loc[0] == "settings" and isinstance(loc[1], int):
        return f"settings.{loc[2]}"
    return ""


def read(doc: dict[str, Any]) -> Adapter:
    """The adapter of a stored document, or `Unreadable`."""
    from opstend.workloads.catalog import Adapter

    data = {k: v for k, v in doc.items() if k != LIST}
    refused = Unreadable(too_new(str(doc.get("name") or doc.get("id") or "?")))
    try:
        return Adapter.model_validate(data, extra="forbid")
    except ValidationError as exc:
        unknown = [e for e in exc.errors() if e["type"] == "extra_forbidden"]
    telling = set(doc.get(LIST) or [])
    for e in unknown:
        if not _empty(e.get("input")) and _place(e["loc"]) not in telling:
            raise refused
    try:
        return Adapter.model_validate(data, extra="ignore")
    except ValueError:
        raise refused from None


def _marked() -> list[str]:
    """The places of the fields declared as only telling."""
    from opstend.workloads.catalog import Adapter, Setting

    out = []
    for prefix, model in (("", Adapter), ("settings.", Setting)):
        for name, field in model.model_fields.items():
            extra = field.json_schema_extra
            if isinstance(extra, dict) and extra.get(LIST):
                out.append(prefix + name)
    return out


def stamped(data: dict[str, Any]) -> dict[str, Any]:
    """An adapter's document as it is stored: with OpsTend's own list of what an older
    version may pass over, and none from anywhere else."""
    out = {k: v for k, v in data.items() if k != LIST}
    settings = [s for s in out.get("settings") or [] if isinstance(s, dict)]
    found = [
        place
        for place in _marked()
        if (
            any(not _empty(s.get(place.partition(".")[2])) for s in settings)
            if place.startswith("settings.")
            else not _empty(out.get(place))
        )
    ]
    return {**out, LIST: found} if found else out


def refusal(store: Store, workload_id: str) -> str:
    """Why this version cannot run the application, or ""."""
    doc = store.get("workload", workload_id) or {}
    definition = doc.get("definition") or store.get("adapter", str(doc.get("adapter")))
    if not definition:
        return ""
    try:
        read(definition)
    except Unreadable:
        return too_new(str(doc.get("name") or workload_id))
    return ""


def blocked(store: Store, action: str, params: dict[str, Any]) -> str:
    """Why a step of a job may not run here, or ""."""
    from opstend.workloads import gone_data  # it asks `starts` here

    workload = params.get("workload")
    broken = refusal(store, str(workload)) if starts(action, params) and workload else ""
    return (
        broken or _half_written(store, action, params) or gone_data.blocked(store, action, params)
    )


def _half_written(store: Store, action: str, params: dict[str, Any]) -> str:
    """Why nothing starts it while a cut-off job may have left its data half written."""
    from opstend.workloads import comeback, gone_data

    workload = params.get("workload")
    if action == "service.restart":
        workload = (store.get("service", str(params.get("service"))) or {}).get("workload_id")
    elif action != "workload.own_data" and not starts(action, params):  # own_data starts it again
        return ""
    if action in gone_data.BRINGS_DATA or not comeback.half_written(store, str(workload)):
        return ""
    return comeback.half_said()


def starts(action: str, params: dict[str, Any]) -> bool:
    """Whether a step of this kind runs the application's containers."""
    if action == "workload.power":
        return params.get("action") != "stop"
    if action == "workload.scoped_operation":
        return params.get("operation") not in ("stop", "backup")
    return action in RUNS
