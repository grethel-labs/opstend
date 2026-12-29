"""Storage locations and backup rules: where copies of backups go, kept as data.

Locations live in the replicated store, the rules in meta `storage_rules`; credentials are
sealed like every secret and only referred to by id. The repository password is shared by
all locations (meta `storage_password` holds its secret id) unless a location has its own.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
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
# A location a new folder took the place of (`superseded`): read only, never a target.
SUPERSEDED = "storage_superseded"
# Operations that went to the single storage before locations: a job made then has no
# `location` and means the first backup target.
OLD_ACTIONS = ("workload.offsite_push", "workload.offsite_fetch")
# One operation at a time on an exclusive location, across the fleet: a lease per
# location, {"id", "holder", "until"}, taken and given back by compare-and-set
# (`expect_version`) through the cluster's log, so that two controllers can never both
# hold it. Jobs on the leader and requests of the web app on any controller take it the
# same way (`BackupOps.one_at_a_time`); a holder renews it while its operation runs, and
# one that is gone loses it after `LANE_TTL`.
LANE = "storage_lane"
LANE_TTL = timedelta(minutes=5)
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
        if loc is not None and not store.get(SUPERSEDED, loc.id):
            found.append((loc, target.keep))
    return found


def tested(loc: Location) -> bool:
    """Whether copies may go to a location: not while a new one waits for its first
    check (`checked.pending`, written by `save`). A location migrated from the single
    storage was never checked from the nodes and is used as before."""
    return not loc.checked.get("pending")


def ready_targets(store: Store) -> list[tuple[Location, Keep]]:
    """The backup targets copies go to now: `targets` without the ones not `tested`."""
    return [(found, keep) for found, keep in targets(store) if tested(found)]


def push_targets(store: Store, copy_nodes: set[str]) -> list[tuple[str, str, set[str]]]:
    """For the reconciler: each target copies go to now, by id and name, with the
    machines among `copy_nodes` (those that may copy) that reach it."""
    return [
        (found.id, shown_name(store, found), {n for n in copy_nodes if reaches(found, n)})
        for found, _keep in ready_targets(store)
    ]


def shown_name(store: Store, loc: Location) -> str:
    """The name of a location in a sentence: with its address where another place has the
    same name, as two kinds of storage on one machine have by default. What a URL holds
    besides the address (a login, parameters) is never said."""
    address = describe(loc)
    if not any(o.name == loc.name and describe(o) != address for o in list_locations(store)):
        return loc.name
    if "://" in address:
        address = re.sub(r"://[^/]*@", "://", address).split("?")[0].split("#")[0]
    return f"{loc.name} ({address})"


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


class Busy(RuntimeError):
    """Another operation runs on an exclusive location (answered as 409)."""


def _until(doc: dict[str, Any]) -> datetime:
    try:
        return datetime.fromisoformat(str(doc.get("until")))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)


def lane_taken(store: Store, location_id: str, now: datetime | None = None) -> bool:
    """Whether an operation holds the lease of a location right now."""
    doc = store.get(LANE, location_id) or {}
    return bool(doc.get("holder")) and _until(doc) > (now or utcnow())


async def take_lane(
    store: Store,
    write: Any,
    location_id: str,
    holder: str,
    now: datetime | None = None,
    renew: bool = False,
) -> bool:
    """Take the lease of a location for `holder`, or with `renew` extend the one it holds;
    False while another holder has it. The version is read first: if anything wrote the
    lease since, the write is refused and nothing is taken. A renewal never writes a
    lease that is gone (the location was removed, `api.storage.forget`)."""
    version = store.version(LANE, location_id)
    doc = store.get(LANE, location_id) or {}
    now = now or utcnow()
    if renew and doc.get("holder") != holder:
        return False
    if doc.get("holder") not in (None, "", holder) and _until(doc) > now:
        return False
    data = {"id": location_id, "holder": holder, "until": (now + LANE_TTL).isoformat()}
    command = {"op": "put", "kind": LANE, "id": location_id, "data": data}
    return bool(await write(command | {"expect_version": version}))


def holds_lane(store: Store, location_id: str, holder: str) -> bool:
    """Whether `holder` holds the lease of a location, as the store says now."""
    return (store.get(LANE, location_id) or {}).get("holder") == holder


async def give_back_lane(store: Store, write: Any, location_id: str, holder: str) -> bool:
    """Give the lease back, unless it ran out and someone else has it now, or it is gone
    with its location. The document stays (empty), so that its version only grows.
    False when the write was refused while the lease was still this holder's (a renewal
    that came in between): then try again."""
    version = store.version(LANE, location_id)
    if not holds_lane(store, location_id, holder):
        return True
    data = {"id": location_id, "holder": "", "until": ""}
    command = {"op": "put", "kind": LANE, "id": location_id, "data": data}
    return bool(await write(command | {"expect_version": version}))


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


def name_of(target: dict[str, Any]) -> str:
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
        name=name_of(target),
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


# --- saving a location -------------------------------------------------------------------

# The settings a person gives per kind, which of them must be there, and the secrets.
TARGET_KEYS: dict[str, tuple[str, ...]] = {
    "s3": ("endpoint", "bucket", "prefix", "region"),
    "sftp": ("host", "port", "user", "path", "host_key"),
    "webdav": ("url", "vendor", "user", "path"),
    "rest": ("url", "user", "path", "cacert"),
    "rclone": ("path",),
    "internxt": ("email", "path"),
}
TARGET_NEEDS: dict[str, tuple[str, ...]] = {
    "s3": ("endpoint", "bucket"),
    "sftp": ("host", "user", "path", "host_key"),
    "webdav": ("url", "user"),
    "rest": ("url",),
    "rclone": ("path",),
    "internxt": ("email", "path"),
}
SECRET_KEYS: dict[str, tuple[str, ...]] = {
    "s3": ("access_key", "secret_key"),
    "sftp": ("ssh_key",),
    "webdav": ("login",),
    "rest": ("login",),
    "rclone": ("remote",),
    "internxt": ("login", "remote"),
}
SECRET_NEEDS: dict[str, tuple[str, ...]] = {
    "s3": ("access_key", "secret_key"),
    "sftp": ("ssh_key",),
    "webdav": ("login",),
    "rest": (),
    "rclone": ("remote",),
    "internxt": ("login",),
}
SHARED_ID = "storage:password"


class Invalid(ValueError):
    """What was given cannot be a location of this kind (answered as 422)."""


class Conflict(RuntimeError):
    """The location cannot be saved as it stands (answered as 409). `need` names what the
    person has to add (`"code"`: the Internxt two-factor code; `"password"`: the password
    of the repository that is already there)."""

    def __init__(self, message: str, need: str = "") -> None:
        super().__init__(message)
        self.need = need


def clean_target(kind: str, target: dict[str, Any], held: dict[str, Any]) -> dict[str, Any]:
    """The settings of a location of `kind`: only known keys, no empty ones, the needed
    ones present. For rclone the display type comes from the remote (`save`)."""
    from opstend.i18n import tr

    if kind not in KINDS:
        raise Invalid(tr("This kind of storage is not known."))
    unknown = sorted(set(target) - set(TARGET_KEYS[kind]) - {"kind", "type"})
    if unknown:
        raise Invalid(tr("These settings do not belong to this kind of storage: {names}", names=", ".join(unknown)))  # fmt: skip
    found: dict[str, Any] = {}
    for key in TARGET_KEYS[kind]:
        value = target.get(key, held.get(key))
        if isinstance(value, str):
            value = value.strip()
        if value in (None, ""):
            continue
        if not isinstance(value, str | int) or isinstance(value, bool):
            raise Invalid(tr("The setting {name} is not text.", name=key))
        found[key] = value
    for key in TARGET_NEEDS[kind]:
        if key not in found:
            raise Invalid(tr("The setting {name} is needed.", name=key))
    return found


async def _seal(vault: Vault, write: Any, location_id: str, name: str, value: str) -> str:
    sid = SHARED_ID if location_id == "" else secret_id(location_id, name)
    doc = vault.seal(sid, value, label=f"storage: {name}", owner="offsite")
    await write({"op": "put", "kind": "secret", "id": sid, "data": doc})
    return sid


async def sign_in_internxt(runner: Any, target: dict[str, Any], login: str, code: str = "") -> str:
    """Sign in to Internxt from one machine and return the remote rclone kept. A missing
    two-factor code is a `Conflict` that asks for it; a wrong password or code is an error."""
    from opstend.i18n import tr
    from opstend.workloads import outside

    values = {"login": login} | ({"code": code} if code else {})
    body = outside.request("sign-in", {**target, "kind": "internxt"}, values)
    try:
        answer = await outside.call(runner, body)
    except outside.Refused as exc:
        if exc.kind == "code":
            raise Conflict(
                tr("Internxt asks for a two-factor code. Enter it to sign in."), "code"
            ) from exc
        raise
    remote = str(answer.get("remote") or "")
    if not remote:
        raise RuntimeError(tr("Internxt did not keep the sign-in."))
    return remote


async def save(**given: Any) -> dict[str, Any]:
    """`_save`; on a stored exclusive location (Internxt) while holding its lease, since
    the sign-in and the test there rotate its token (`BackupOps.one_at_a_time`)."""
    location_id = given.get("location_id")
    old = get(given["store"], location_id) if location_id else None
    if old is None:
        return await _save(**given)
    async with given["ops"].one_at_a_time(old):
        return await _save(**given)


async def _save(
    *,
    store: Store,
    vault: Vault,
    write: Any,
    ops: Any,
    nodes: dict[str, Any],
    location_id: str | None,
    name: str,
    kind: str,
    target: dict[str, Any],
    append_only: bool,
    given: dict[str, str],
    join_rules: bool = False,
) -> dict[str, Any]:
    """Test a location from every machine and keep it only when one reaches it. A new
    location gets an id; with an id, the stored one is replaced and an empty secret stays
    as it was. The repository password is shared (made once, answered once as `password`)
    unless the location is given its own. Everything written is taken back when the test
    fails. With `join_rules` a new location is appended to the backup targets (default
    `Keep`). The answer says whether the repository had to be created and how many copies
    it holds, as the first machine that reached it saw."""
    from opstend.i18n import tr
    from opstend.workloads import rclone_remote

    old = get(store, location_id) if location_id else None
    if location_id and old is None:
        raise Conflict(tr("This storage location no longer exists."))
    if old is not None and old.kind != kind:
        raise Invalid(
            tr("The kind of a storage location cannot be changed. Add a new one instead.")
        )
    held = dict(old.target) if old and old.kind == kind else {}
    found = clean_target(kind, target, held)
    keep_secrets = dict(old.secrets) if old and old.kind == kind else {}
    values = {k: v for k, v in given.items() if v and k in (*SECRET_KEYS[kind], "password")}
    code = given.get("code", "")
    if kind == "rclone" and values.get("remote"):
        try:
            found["type"] = rclone_remote.parse(values["remote"]).get("type", "")
        except rclone_remote.RemoteError as exc:
            raise Invalid(str(exc)) from exc
    elif kind == "rclone" and "type" in held:
        found["type"] = held["type"]
    lacking = [n for n in SECRET_NEEDS[kind] if n not in values and n not in keep_secrets]
    if lacking:
        raise Invalid(tr("The secret {name} is needed.", name=lacking[0]))
    if kind == "internxt":
        changed = old is None or old.target.get("email") != found["email"]
        if "login" not in values and changed:
            raise Invalid(tr("The secret {name} is needed.", name="login"))
        if "login" in values:
            runner = next((r for r in nodes.values() if r is not None), None)
            if runner is None:
                raise Conflict(tr("None of your machines can be reached right now."))
            values["remote"] = await sign_in_internxt(runner, found, values["login"], code)
    ident = location_id or secrets.token_hex(4)
    loc = Location(
        id=ident,
        name=name,
        kind=kind,
        target=found,
        secrets=keep_secrets,
        append_only=append_only,
        created_at=old.created_at if old else utcnow(),
        # A new location is in the rules during its check (`_join` comes first), but no
        # copy goes there before that check has passed (`tested`).
        checked=old.checked if old else {"pending": True},
    )
    names = {*SECRET_KEYS[kind], "password"}
    before = {sid: store.get("secret", sid) for sid in (secret_id(ident, n) for n in names)}
    made = ""
    shared_new = False
    rules_before = store.meta(RULES)
    try:
        for secret, value in values.items():
            loc.secrets[secret] = await _seal(vault, write, ident, secret, value)
        if "password" not in loc.secrets and not store.meta(SHARED):
            made = secrets.token_urlsafe(32)
            sid = await _seal(vault, write, "", "password", made)
            await write({"op": "meta", "key": SHARED, "value": sid})
            shared_new = True
        await write({"op": "put", "kind": KIND, "id": ident, "data": loc.model_dump(mode="json")})
        # Joined before the check: once the check has made a repository with the shared
        # password, nothing may fail that would take that password back.
        if join_rules and old is None:
            await _join(store, write, ident)
        checked = await ops.check_location(ident, nodes)
        if not checked["ok"]:
            raise _refused(checked, "password" in values or "password" in keep_secrets)
    except BaseException:
        await _undo(store, write, old, ident, before, shared_new, rules_before)
        raise
    # The single storage's secrets stay while meta `offsite` names them: a node of the
    # earlier version still reads them during a rolling update (see `migration`).
    named = set((json.loads(store.meta(OLD) or "{}").get("secrets") or {}).values())
    for sid in set(old.secrets.values() if old else ()) - set(loc.secrets.values()) - named:
        await write({"op": "delete", "kind": "secret", "id": sid})
    return {
        "id": ident,
        "created": bool(checked["created"]),
        "copies": int(checked["copies"]),
        "password": made or None,
    }


async def write_rules(write: Any, found: list[BackupTarget]) -> None:
    """Replace the backup targets of the rules."""
    value = {"backup": {"targets": [t.model_dump() for t in found]}}
    await write({"op": "meta", "key": RULES, "value": json.dumps(value)})


async def _join(store: Store, write: Any, ident: str) -> None:
    """Append a location to the backup targets, unless it is there."""
    current = rules(store).backup_targets
    if not any(t.location == ident for t in current):
        await write_rules(write, [*current, BackupTarget(location=ident)])


def _refused(checked: dict[str, Any], own_password: bool) -> Conflict:
    from opstend.i18n import tr

    if "password" in (checked.get("refused") or {}).values():
        if own_password:
            return Conflict(
                tr(
                    "The repository password is wrong. "
                    "Use the one OpsTend showed when the storage was set up."
                ),
                need="password",
            )
        return Conflict(
            tr("There is a repository already. Enter its password to use it."), need="password"
        )
    said = [str(t) for t in (checked.get("errors") or {}).values()]
    reason = said[0] if said else tr("No machine was asked.")
    return Conflict(tr("No machine of yours reaches this storage: {reason}", reason=reason[:300]))


async def _undo(
    store: Store,
    write: Any,
    old: Location | None,
    ident: str,
    before: dict[str, dict[str, Any] | None],
    shared_new: bool,
    rules_before: str | None,
) -> None:
    """Take back what `save` wrote: the stored location and its secrets as they were."""
    for sid, doc in before.items():
        if doc is None:
            await write({"op": "delete", "kind": "secret", "id": sid})
        else:
            await write({"op": "put", "kind": "secret", "id": sid, "data": doc})
    if old is None:
        await write({"op": "delete", "kind": KIND, "id": ident})
    else:
        await write({"op": "put", "kind": KIND, "id": ident, "data": old.model_dump(mode="json")})
    if store.meta(RULES) != rules_before:
        await write({"op": "meta", "key": RULES, "value": rules_before or ""})
    if shared_new:
        await write({"op": "meta", "key": SHARED, "value": ""})
        await write({"op": "delete", "kind": "secret", "id": SHARED_ID})
