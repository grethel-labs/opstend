"""Storage locations and backup rules: where copies of backups go, kept as data.

Locations live in the replicated store, the rules in meta `storage_rules`; credentials are
sealed like every secret and only referred to by id. The repository password is shared by
all locations (meta `storage_password` holds its secret id) unless a location has its own.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import Field

from opstend.core.models import Model, utcnow
from opstend.core.store import Store
from opstend.secrets import Vault

KIND = "storage_location"
RULES = "storage_rules"  # meta key: {"backup": {"targets": [{"location", "keep"}]}}
SHARED = "storage_password"  # meta key: the secret id of the shared repository password
OLD = "offsite"  # meta key of the single storage before locations
# A location a person must sign in to again (Internxt asks for a two-factor code, or the
# password changed): {"id": location id, "at": …}; gone once an operation works there.
SIGN_IN = "storage_sign_in"
# Operations that went to the single storage before locations: a job made then has no
# `location` and means the first backup target.
OLD_ACTIONS = ("workload.offsite_push", "workload.offsite_fetch")
KINDS = ("s3", "sftp", "webdav", "rclone", "internxt", "rest")
EXCLUSIVE_KINDS = {"internxt"}
RCLONE_KINDS = {"webdav", "rclone", "internxt"}


class Keep(Model):
    daily: int = Field(default=7, ge=0, le=366)
    weekly: int = Field(default=4, ge=0, le=520)
    monthly: int = Field(default=6, ge=0, le=240)


class Location(Model):
    id: str
    name: str = Field(min_length=1, max_length=80)
    kind: str = Field(pattern="^(" + "|".join(KINDS) + ")$")
    target: dict[str, Any] = Field(default_factory=dict)  # settings without secrets
    secrets: dict[str, str] = Field(default_factory=dict)  # name -> secret id
    use: Literal["backup", "data"] = "backup"
    append_only: bool = False
    # {ok, at, reachable_from: [node ids], free_bytes?, total_bytes?, error?}
    checked: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utcnow)


class BackupTarget(Model):
    location: str
    keep: Keep = Field(default_factory=Keep)


class Rules(Model):
    backup_targets: list[BackupTarget] = Field(default_factory=list)


def exclusive(loc: Location) -> bool:
    """Only one operation at a time across the fleet."""
    return loc.kind in EXCLUSIVE_KINDS


def secret_id(location_id: str, name: str) -> str:
    return f"storage:{location_id}:{name}"


def list_locations(store: Store) -> list[Location]:
    return [Location.model_validate(doc) for doc in store.list(KIND)]


def get(store: Store, location_id: str) -> Location | None:
    doc = store.get(KIND, location_id)
    return Location.model_validate(doc) if doc else None


def rules(store: Store) -> Rules:
    raw = store.meta(RULES)
    if not raw:
        return Rules()
    found = (json.loads(raw).get("backup") or {}).get("targets") or []
    return Rules(backup_targets=[BackupTarget.model_validate(t) for t in found])


def targets(store: Store) -> list[tuple[Location, Keep]]:
    """The locations backups go to, in the order of the rules; unknown ids are skipped."""
    found = []
    for target in rules(store).backup_targets:
        loc = get(store, target.location)
        if loc is not None:
            found.append((loc, target.keep))
    return found


def chosen(store: Store, location_id: str | None) -> Location | None:
    """The location an operation names, or without a name the first backup target."""
    if location_id:
        return get(store, location_id)
    found = targets(store)
    return found[0][0] if found else None


def lane(store: Store, action: str, params: dict[str, Any]) -> str | None:
    """`storage:<id>` for an operation on an exclusive location: the controller runs one
    such operation at a time. Any action whose params name a `location` gets it."""
    location = params.get("location")
    if not isinstance(location, str) or not location:
        if action not in OLD_ACTIONS:
            return None
        location = None
    loc = chosen(store, location)
    return f"storage:{loc.id}" if loc is not None and exclusive(loc) else None


def node_target(loc: Location) -> dict[str, Any]:
    """The target as `opstend offsite` reads it: the settings and the kind."""
    return {**loc.target, "kind": loc.kind}


def describe_target(target: dict[str, Any]) -> str:
    """The description of an s3 or sftp target, as copies recorded it before locations."""
    if target.get("kind") == "s3":
        folder = str(target.get("prefix") or "").strip("/")
        base = f"{target.get('endpoint')}/{target.get('bucket')}"
        return f"{base}/{folder}" if folder else base
    return f"{target.get('user')}@{target.get('host')}:{target.get('path')}"


def _joined(url: Any, path: Any) -> str:
    folder = str(path or "").strip("/")
    base = str(url or "").rstrip("/")
    return f"{base}/{folder}" if folder else base


def describe(loc: Location) -> str:
    """A short text naming where the location is; also how old copy records match it."""
    target = loc.target
    if loc.kind in ("s3", "sftp"):
        return describe_target({**target, "kind": loc.kind})
    if loc.kind == "rclone":
        return f"rclone:{target.get('type', '')}:{target.get('path', '')}"
    if loc.kind == "internxt":
        return f"internxt:{target.get('email', '')}:{target.get('path', '')}"
    return _joined(target.get("url"), target.get("path"))


def secrets_for(vault: Vault, store: Store, loc: Location) -> dict[str, str]:
    """The values a node needs: the shared password unless the location has its own,
    and the location's own secrets.
    """
    values: dict[str, str] = {}
    shared = store.meta(SHARED)
    if "password" not in loc.secrets and shared:
        values["password"] = vault.reveal(shared)
    for name, sid in loc.secrets.items():
        values[name] = vault.reveal(sid)
    return values


def _name_of(target: dict[str, Any]) -> str:
    if target.get("kind") == "s3":
        name = urlsplit(str(target.get("endpoint") or "")).hostname or ""
    else:
        name = str(target.get("host") or "")
    return (name or "Storage")[:80]


def migration(store: Store) -> list[dict[str, Any]]:
    """Write operations that turn the single storage (meta `offsite`) into one location
    and rules with one target. The id comes from the old target, so a retry after a
    partial write puts the same document again. Nothing when rules exist or there is no old storage; meta
    `offsite` stays as it is for nodes of an earlier version.
    """
    if store.meta(RULES):
        return []
    old = store.meta(OLD)
    if not old:
        return []
    found = json.loads(old)
    target = dict(found.get("target") or {})
    kind = str(target.get("kind") or "")
    if kind not in KINDS:
        return []
    ids = dict(found.get("secrets") or {})
    shared = ids.pop("password", None)
    loc = Location(
        id=hashlib.sha256(json.dumps(target, sort_keys=True).encode()).hexdigest()[:8],
        name=_name_of(target),
        kind=kind,
        target=target,
        secrets=ids,
    )
    keep = Keep.model_validate(found.get("keep") or {})
    ops: list[dict[str, Any]] = [
        {"op": "put", "kind": KIND, "id": loc.id, "data": loc.model_dump(mode="json")}
    ]
    if shared:
        ops.append({"op": "meta", "key": SHARED, "value": shared})
    value = {"backup": {"targets": [{"location": loc.id, "keep": keep.model_dump()}]}}
    ops.append({"op": "meta", "key": RULES, "value": json.dumps(value)})
    return ops


def describes(loc: Location, to: Any) -> bool:
    """Whether a value recorded before locations (`"to"`) names this location."""
    return isinstance(to, str) and bool(to) and describe(loc) == to


def by_description(store: Store, to: Any) -> str | None:
    """The id of the location a value recorded before locations names, or None."""
    return next((loc.id for loc in list_locations(store) if describes(loc, to)), None)


def legacy(store: Store) -> tuple[str, str] | None:
    """The id and description of the location the single storage became, if there still
    is a location that describes it."""
    old = store.meta(OLD)
    if not old:
        return None
    described = describe_target(dict(json.loads(old).get("target") or {}))
    found = by_description(store, described)
    return (found, described) if found else None


def copy_state(record: dict[str, Any], loc: Location) -> dict[str, Any]:
    """The copy state of a backup in one location. The old shape (`{"to": …}`) belongs
    to the location it describes.
    """
    return copy_state_of(record, loc.id, describe(loc))


def copy_state_of(
    record: dict[str, Any], location_id: str, described: str | None
) -> dict[str, Any]:
    """`copy_state` for a location known by its id and, if it is the one the single
    storage became, its description (`describe`)."""
    found = dict(record.get("outside") or {})
    own = found.get(location_id)
    if isinstance(own, dict):
        return dict(own)
    if described and found.get("to") == described:
        return found
    return {}


def reaches(loc: Location, node_id: str) -> bool:
    """Whether a node can reach the location. As long as it was not checked from the
    nodes (no `reachable_from`), every node counts: nothing is held back for it."""
    seen = loc.checked.get("reachable_from")
    return not isinstance(seen, list) or node_id in seen


def wanted(found: list[tuple[Location, Keep]], outside: str | list[str]) -> list[Location]:
    """The backup targets an application's policy (`BackupPolicy.outside`) asks for."""
    if outside == "none":
        return []
    return [loc for loc, _keep in found if outside == "all" or loc.id in outside]


CHECK_EVERY = timedelta(days=1)
LOW_SPACE = 0.10  # less than this much of a location free is worth saying


def check_due(loc: Location, nodes: set[str], now: datetime) -> bool:
    """Whether a location is tested again: it never was, the last test is a day old, or a
    node that may copy has joined since (it is in neither `reachable_from` nor `errors`).
    """
    at = loc.checked.get("at")
    if not isinstance(at, str):
        return True
    seen = set(loc.checked.get("reachable_from") or []) | set(loc.checked.get("errors") or {})
    return bool(nodes - seen) or now - datetime.fromisoformat(at) >= CHECK_EVERY


def free_share(loc: Location) -> float | None:
    """The part of the location that is free, when the last test could tell."""
    free, total = loc.checked.get("free_bytes"), loc.checked.get("total_bytes")
    if not isinstance(free, int) or not isinstance(total, int) or total <= 0:
        return None
    return max(free, 0) / total
