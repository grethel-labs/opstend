"""A new version of an adapter that a person wrote and an administrator approved.

An approved adapter is in use: changing it in place would change what applications get
without anyone noticing. A new version therefore waits beside it, in a document of its
own (`KIND`, one per adapter id), and goes the way the first version went:

* it is imported with every rule of a person's adapter, and must have a higher version
  number than the approved one (`higher`);
* it runs in sandboxes only (`/api/workloads` with `pending`), and a sandbox whose checks
  pass marks it tested (`passed`), but only if the sandbox ran exactly this version: a
  waiting version may be replaced by another import, which starts again as a draft;
* an administrator approves it; then it becomes the catalog's adapter, and applications
  that run the older version are offered the update (`workloads.redefine`).

Until then the approved version stays as it is, for new installations too.
"""

from __future__ import annotations

from typing import Any

from opstend.core.store import Store
from opstend.i18n import tr
from opstend.workloads import stored_adapters
from opstend.workloads.catalog import Adapter, AdapterStatus
from opstend.workloads.registry import adapted, parse_version

KIND = "adapter_pending"


def higher(version: str, than: str, unnumbered: bool = False) -> bool:
    """Whether `version` is a strictly higher version number than `than`. An approved
    version without a number (a name) can only be followed by a numbered one;
    `unnumbered`: any other version follows a version without a number, and one without
    a number follows any other (as `redefine.is_newer` offers them).

    A version Zorec adapted (`1.4.0+zorec.2`) follows the version it was adapted from and
    lower adaptations of it; a higher version of the source follows it."""
    (there_base, there_n), (here_base, here_n) = adapted(version), adapted(than)
    if there_base == here_base:
        return there_n > here_n
    there, here = parse_version(there_base), parse_version(here_base)
    if unnumbered and (here is None or there is None):
        return True
    if there is None:
        return False
    if here is None:
        return True
    # Only the numbers count, as for the updates offered (`redefine.is_newer`).
    return there[0] > here[0]


def waiting(store: Store, adapter_id: str) -> Adapter | None:
    """The version that waits beside the approved adapter, or None. One that is not higher
    than the approved version (left over when an approval was cut short) waits no more."""
    doc = store.get(KIND, adapter_id)
    current = store.get("adapter", adapter_id)
    if doc is None or current is None or current.get("status") != AdapterStatus.APPROVED:
        return None
    try:
        found = stored_adapters.read(doc)
    except stored_adapters.Unreadable:
        return None
    return found if higher(found.version, str(current.get("version", ""))) else None


def summary(store: Store, adapter_id: str) -> dict[str, str] | None:
    """The waiting version and its state (draft or tested), as the catalog shows it."""
    found = waiting(store, adapter_id)
    return {"version": found.version, "status": str(found.status)} if found else None


# What building images from source changes in the adapter after the sandbox took its copy.
_BUILT = ("image", "image_id")


def _comparable(definition: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in definition.items() if k not in ("status", "architectures")}
    out["services"] = [
        {k: v for k, v in s.items() if k not in _BUILT} for s in definition.get("services", [])
    ]
    return out


def passed(store: Store, workload: dict[str, Any]) -> dict[str, Any] | None:
    """The waiting version, marked tested, when this sandbox ran exactly it and all its
    checks passed; else None."""
    adapter_id = str(workload.get("adapter") or "")
    found = waiting(store, adapter_id) if adapter_id else None
    tests = workload.get("tests") or []
    if (
        found is None
        or found.status != AdapterStatus.DRAFT
        or workload.get("environment") != "sandbox"
        or workload.get("state") != "testing"
        or not tests
        or not all(t.get("ok") for t in tests)
        or workload.get("adapter_version") != found.version
        or _comparable(workload.get("definition") or {}) != _comparable(found.definition())
    ):
        return None
    doc = store.get(KIND, adapter_id) or {}
    return {**doc, "status": AdapterStatus.TESTED}


def place(store: Store, adapter: Adapter) -> str:
    """The kind of document a person's adapter is kept in: `adapter` while no version of
    it is approved (a draft may be rewritten), else `KIND`, to wait beside the approved
    one. Raises ValueError when it cannot be kept: not higher than the approved version.
    """
    current = store.get("adapter", adapter.id)
    if current is None or current.get("status") != AdapterStatus.APPROVED:
        return "adapter"
    approved = str(current.get("version", ""))
    if not higher(adapter.version, approved):
        raise ValueError(
            tr(
                "{id} {version} is approved and in use. A changed adapter needs a higher version than {version}, so that nothing changes unnoticed.",
                id=adapter.id,
                version=approved,
            )
        )
    return KIND
