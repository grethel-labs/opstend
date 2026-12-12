"""People and groups of the Directory, from OpsTend.

The System services page lists the Directory's people (user name, name, locked or not,
groups) and groups, read live through OpsTend's own account. Adding a person, locking
and unlocking, and adding to or removing from a group are jobs with a preview, a
readback and a way back. A new person has no password: a signed-in administrator asks
for a first one, which is shown once in the answer and kept nowhere; the Directory makes
the person choose their own at the first sign-in.

OpsTend's own account and the Directory's `admin` are not changed from here: locking
either would lock OpsTend or every administrator out.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from opstend import directory
from opstend.adapters import freeipa
from opstend.core.jobs import Context, Job, JobError, Step
from opstend.core.store import Store
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "directory.people"
TARGET = "system/directory-people"
PROTECTED = frozenset({freeipa.ACCOUNT, "admin"})
LOGIN = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")
# FreeIPA's own groups may hold spaces ("trust admins"); values only go into JSON-RPC.
GROUP = re.compile(r"^[a-z0-9_][a-z0-9_. -]{0,253}[a-z0-9_.-]$|^[a-z0-9_]$")
LIMIT = 2000  # people and groups read at most


class Change(BaseModel):
    """One change to a person, as the web app asks for it."""

    model_config = ConfigDict(extra="forbid")

    op: Literal["add", "lock", "unlock", "join", "leave"]
    user: str = Field(max_length=32)
    first: str = Field(default="", max_length=64)
    last: str = Field(default="", max_length=64)
    group: str = Field(default="", max_length=255)

    @field_validator("user")
    @classmethod
    def _user(cls, v: str) -> str:
        if not LOGIN.fullmatch(v):
            raise ValueError(
                "a user name is lowercase letters, digits, dots, dashes and underscores"
            )
        return v

    @field_validator("first", "last")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if any(not c.isprintable() for c in v):
            raise ValueError("a name has only printable characters")
        return v

    @field_validator("group")
    @classmethod
    def _group(cls, v: str) -> str:
        if v and not GROUP.fullmatch(v):
            raise ValueError("not a group name")
        return v

    def checked(self) -> Change:
        if self.user in PROTECTED:
            raise ValueError(tr("OpsTend does not change {user} from here.", user=self.user))
        if self.op == "add" and not (self.first and self.last):
            raise ValueError(tr("A new person needs a first and a last name."))
        if self.op in ("join", "leave") and not self.group:
            raise ValueError(tr("Choose a group."))
        return self


def _ipa(rt: Runtime) -> freeipa.FreeIPA:
    connection = directory._connection(rt)
    login = directory.account_login(rt)
    if connection is None or login is None:
        raise JobError(tr("OpsTend has no account in the Directory yet."))
    return freeipa.FreeIPA(connection.config(), ca_pem=connection.ca_pem, login=login)


def _first(value: Any) -> str:
    if isinstance(value, list):
        return str(value[0]) if value else ""
    return "" if value is None else str(value)


def _locked(entry: dict[str, Any]) -> bool:
    value = entry.get("nsaccountlock")
    if isinstance(value, list):
        value = value[0] if value else False
    return value is True or str(value).upper() == "TRUE"


async def listing(rt: Runtime) -> dict[str, Any]:
    """The Directory's people and groups, read now."""
    async with _ipa(rt).signed_in() as call:
        users = (await call("user_find", [], {"sizelimit": LIMIT})) or {}
        groups = (await call("group_find", [], {"sizelimit": LIMIT, "no_members": False})) or {}
    members: dict[str, list[str]] = {}
    out_groups = []
    for g in groups.get("result") or []:
        name = _first(g.get("cn"))
        for uid in g.get("member_user") or []:
            members.setdefault(str(uid), []).append(name)
        out_groups.append({
            "name": name, "description": _first(g.get("description")),
            "members": sorted(str(u) for u in g.get("member_user") or []),
        })  # fmt: skip
    people = []
    for u in users.get("result") or []:
        uid = _first(u.get("uid"))
        people.append({
            "user": uid,
            "name": " ".join(p for p in (_first(u.get("givenname")), _first(u.get("sn"))) if p),
            "locked": _locked(u),
            "groups": sorted(members.get(uid, [])),
            "protected": uid in PROTECTED,
        })  # fmt: skip
    return {
        "people": sorted(people, key=lambda p: p["user"]),
        "groups": sorted(out_groups, key=lambda g: g["name"]),
        "truncated": bool(users.get("truncated") or groups.get("truncated")),
    }


def describe(params: dict[str, Any]) -> str:
    user, group = params["user"], params.get("group", "")
    if params["op"] == "add":
        return tr(
            "Add {first} {last} to the Directory as {user}, without a password; ask for a "
            "first one afterwards.",
            first=params["first"],
            last=params["last"],
            user=user,
        )
    if params["op"] == "lock":
        return tr("Lock {user}: no more sign-ins with this account.", user=user)
    if params["op"] == "unlock":
        return tr("Unlock {user}: sign-ins with this account work again.", user=user)
    if params["op"] == "join":
        return tr("Add {user} to the group {group}.", user=user, group=group)
    return tr("Remove {user} from the group {group}.", user=user, group=group)


def job(change: Change, requested_by: str) -> Job:
    step = Step(action=ACTION, params=change.checked().model_dump())
    return Job(title="", category="system", target=f"{TARGET}/{change.user}", steps=[step],
               requested_by=requested_by)  # fmt: skip


async def _user(call: freeipa.Call, uid: str) -> dict[str, Any] | None:
    try:
        found = await call("user_show", [uid], {})
    except freeipa.Unavailable as exc:
        if freeipa.not_found(exc):
            return None
        raise
    return dict(((found or {}).get("result")) or {})


async def _in_group(call: freeipa.Call, group: str, uid: str) -> bool:
    found = await call("group_show", [group], {"no_members": False})
    return uid in (((found or {}).get("result") or {}).get("member_user") or [])


async def _members(call: freeipa.Call, method: str, group: str, uid: str) -> None:
    """group_add_member / group_remove_member report refusals in `failed`, not as an
    error; a member that is already (not) there counts as done."""
    result = (await call(method, [group], {"user": [uid]})) or {}
    failed = ((result.get("failed") or {}).get("member") or {}).get("user") or []
    for _who, why in failed:
        text = str(why)
        if "already a member" in text or "not a member" in text:
            continue
        raise JobError(tr("The Directory refused a change: {reason}", reason=text[:200]))


async def _apply(call: freeipa.Call, params: dict[str, Any], undo: bool = False) -> None:
    op, uid = params["op"], params["user"]
    if undo:
        op = {"add": "remove", "lock": "unlock", "unlock": "lock", "join": "leave",
              "leave": "join"}[op]  # fmt: skip
    try:
        if op == "add":
            await call("user_add", [uid], {"givenname": params["first"], "sn": params["last"]})
        elif op == "remove":
            await call("user_del", [uid], {})
        elif op == "lock":
            await call("user_disable", [uid], {})
        elif op == "unlock":
            await call("user_enable", [uid], {})
        elif op == "join":
            await _members(call, "group_add_member", params["group"], uid)
        else:
            await _members(call, "group_remove_member", params["group"], uid)
    except freeipa.Unavailable as exc:
        text = str(exc)
        # Already as wanted: done.
        if "AlreadyActive" in text or "AlreadyInactive" in text:
            return
        if ": DuplicateEntry:" in text:
            raise JobError(tr("{user} already exists in the Directory.", user=uid)) from exc
        raise JobError(tr("The Directory refused a change: {reason}", reason=text)) from exc


async def _state(call: freeipa.Call, params: dict[str, Any]) -> bool:
    """Whether the Directory shows the change as done."""
    found = await _user(call, params["user"])
    if params["op"] == "add":
        return found is not None
    if found is None:
        return False
    if params["op"] in ("lock", "unlock"):
        return _locked(found) == (params["op"] == "lock")
    joined = await _in_group(call, params["group"], params["user"])
    return joined == (params["op"] == "join")


class People:
    name = ACTION
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(directory.KIND, directory.SETTINGS)]

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        try:
            Change.model_validate(params).checked()
        except ValueError as exc:
            raise JobError(str(exc)) from exc
        if directory.account(self.rt) is None:
            raise JobError(tr("OpsTend has no account in the Directory yet."))
        return describe(params)

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        try:
            async with _ipa(self.rt).signed_in() as call:
                found = await _user(call, params["user"])
                if params["op"] == "add" and found is not None:
                    raise JobError(
                        tr("{user} already exists in the Directory.", user=params["user"])
                    )
                if params["op"] != "add" and found is None:
                    raise JobError(tr("{user} is not in the Directory.", user=params["user"]))
                before = await _state(call, params)
                if not before:
                    await _apply(call, params)
                    if not await _state(call, params):
                        # The engine does not undo the step that failed: put it back here.
                        await _apply(call, params, undo=True)
                        raise JobError(tr("The Directory did not confirm the change."))
        except freeipa.Unavailable as exc:
            raise JobError(tr("The Directory refused a change: {reason}", reason=str(exc))) from exc
        return {"changed": not before}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        async with _ipa(self.rt).signed_in() as call:
            return await _state(call, params)

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        if result.get("changed"):
            async with _ipa(self.rt).signed_in() as call:
                await _apply(call, params, undo=True)


async def first_password(rt: Runtime, uid: str) -> str:
    """A first password for a person, for the administrator who asked, once. The
    Directory makes the person replace it at the first sign-in. Kept nowhere."""
    if not LOGIN.fullmatch(uid) or uid in PROTECTED:
        raise ValueError(tr("OpsTend does not change {user} from here.", user=uid))
    async with _ipa(rt).signed_in() as call:
        if await _user(call, uid) is None:
            raise ValueError(tr("{user} is not in the Directory.", user=uid))
        made = (await call("user_mod", [uid], {"random": True})) or {}
    password = (made.get("result") or {}).get("randompassword")
    if not isinstance(password, str) or not password:
        raise freeipa.Unavailable("the Directory gave no password")
    return password
