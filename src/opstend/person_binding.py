"""A person's entries stay with the sign-in they were made with.

Everything a person keeps in OpsTend lies under their user name at the provider: the
subscription entries, the AI keys, which applications may use them. The OpsTend account
is the provider's issuer and subject. A name counts for an account only while the two
belong together:

* by the binding recorded for the name, else
* by the account that made what the name holds, else (nobody known made it: an entry in
  the password manager, an application that uses the name) by there being one account
  of that name.

A name that holds nothing belongs to whoever carries it: signing in first takes nothing
from anybody. A name moves to another account by a release: at once
with the recovery code, else after `DELAY`, in which the old account can decline.
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend.ai_keys import person_of as account_name
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

FEATURE = "person-binding"
KIND = "person_binding"  # id: the name; uid, since, how
RELEASE = "person_release"  # id: the name; uid, fresh, by, asked_at, due_at
DECLINED = "person_declined"  # id: the name; at. It is not asked again soon, for any account.
ENFORCED = "person.binding.enforced"  # store meta: since when the rule counts
COOLDOWN = timedelta(days=7)
MISMATCH = "person_mismatch"  # id: name:uid; name, uid, at
# Not a setting: the wait is what protects the account that has the name.
DELAY = timedelta(hours=72)
# Why an account does not get its name.
OTHER, SEVERAL = "other", "several"

log = logging.getLogger("opstend.person_binding")


def _makers(rt: Runtime, name: str) -> set[str]:
    """The accounts that made what the name holds, or answered for it."""
    from opstend import ai_keys
    from opstend.subscriptions import store
    from opstend.workloads import agreements

    found = {d.get("by") for d in store.entries(rt, f"person:{name}")}
    found |= {d.get("created_by") for d in rt.store.list(ai_keys.KIND) if d.get("person") == name}
    for doc in rt.store.list(agreements.KIND):
        if doc.get("person") == name:
            found.add(doc.get("answered_by"))
            found.add(doc.get("by") if doc.get("how") == "own" else None)
    return {str(uid) for uid in found if str(uid or "").startswith("oidc-")}


def _holds(rt: Runtime, name: str) -> bool:
    from opstend import ai_keys
    from opstend.subscriptions import store, vault
    from opstend.workloads import agreements

    holder = f"person:{name}"
    return (
        bool(store.entries(rt, holder))
        or any(d.get("person") == name for d in rt.store.list(ai_keys.KIND))
        or any(who == holder for who, _ in vault.holdings(rt))
        # A question somebody else asked is nothing of the person's; an answer is.
        or any(
            d.get("person") == name and d.get("state") != agreements.ASKED
            for d in rt.store.list(agreements.KIND)
        )
        or any(
            holder in (w.get("subscriptions") or {}).values()
            for w in rt.store.list("workload")
            if w.get("state") != "removed"
        )
    )


def owner(rt: Runtime, name: str) -> tuple[str | None, str]:
    """(the account the name belongs to, or None: whoever carries it; SEVERAL when what
    the name holds points at more than one account, else empty)."""
    record = rt.store.get(KIND, name)
    # A release counts also while the name holds nothing: who was given it keeps it.
    if record and record["how"] == "released":
        return str(record["uid"]), ""
    if not _holds(rt, name):
        return None, ""
    if record:
        return str(record["uid"]), ""
    makers = _makers(rt, name)
    if not makers:
        makers = {str(u["id"]) for u in rt.store.list("user") if account_name(u) == name}
    if len(makers) == 1:
        return makers.pop(), ""
    return None, SEVERAL if makers else ""


def why(rt: Runtime, user: dict[str, Any] | None) -> str:
    """Why this account does not get what its name holds; empty when it does."""
    name = account_name(user)
    if name is None or user is None:
        return ""
    uid, several = owner(rt, name)
    if several:
        return SEVERAL
    return OTHER if uid not in (None, user.get("id")) else ""


def blocked(rt: Runtime, user: dict[str, Any] | None) -> bool:
    return bool(why(rt, user))


def enforced(rt: Runtime) -> bool:
    """Once every controller runs a version that knows: an earlier one asks nothing, so
    until then a difference is only recorded. Once it has counted it stays so: a
    controller of an earlier version that joins later does not open anything."""
    return bool(rt.store.meta(ENFORCED)) or _all_know(rt)


def _all_know(rt: Runtime) -> bool:
    nodes = (rt.store.get("node", voter) for voter in rt.raft.voters)
    return all(FEATURE in (node.get("features") or []) for node in nodes if node)


def person_of(rt: Runtime, user: dict[str, Any] | None) -> str | None:
    """The person an account is: its user name at the provider, if what the name holds
    belongs to this account."""
    name = account_name(user)
    return None if name is None or (blocked(rt, user) and enforced(rt)) else name


def refusal(rt: Runtime, user: dict[str, Any] | None, otherwise: str) -> str:
    """What to say to an account that is no person here: that its name is closed to it,
    else `otherwise`."""
    name = account_name(user)
    if name is None or not (why(rt, user) and enforced(rt)):
        return otherwise
    return tr(
        "This sign-in is called {name}, but the entries and API keys of that name belong to "
        "another sign-in. An administrator can hand the name over under Settings, Accounts.",
        name=name,
    )


async def _bind(rt: Runtime, name: str, uid: str, how: str) -> None:
    record = {"id": name, "uid": uid, "since": datetime.now(UTC).isoformat(), "how": how}
    await rt.write({"op": "put", "kind": KIND, "id": name, "data": record})


async def note(rt: Runtime, user: dict[str, Any]) -> None:
    """At a sign-in: record that this account does not get what its name holds."""
    name, reason = account_name(user), why(rt, user)
    if name is None:
        return
    ident = f"{name}:{user['id']}"
    if not reason:
        if rt.store.get(MISMATCH, ident):
            await rt.write({"op": "delete", "kind": MISMATCH, "id": ident})
        return
    if rt.store.get(MISMATCH, ident):
        return
    record = {"id": ident, "name": name, "uid": user["id"], "at": datetime.now(UTC).isoformat()}
    await rt.write({"op": "put", "kind": MISMATCH, "id": ident, "data": record})
    rt.audit.record(str(user["id"]), "person.binding.mismatch", f"person/{name}",
                    outcome="refused", detail={"reason": reason})  # fmt: skip


def waiting(rt: Runtime) -> list[dict[str, Any]]:
    """The accounts that do not get what their name holds."""
    found = []
    for user in sorted(rt.store.list("user"), key=lambda u: str(u["id"])):
        name, reason = account_name(user), why(rt, user)
        if name is None or not reason:
            continue
        asked = rt.store.get(RELEASE, name) or {}
        found.append({
            "name": name, "uid": user["id"], "reason": reason,
            "email": user.get("email") or "", "issuer": user.get("issuer") or "",
            "due_at": asked.get("due_at") if asked.get("uid") == user["id"] else None,
        })  # fmt: skip
    return sorted(found, key=lambda w: (w["name"], w["uid"]))


def releases(rt: Runtime) -> list[dict[str, Any]]:
    """The names asked for, each with the account that has it now."""
    return [{**r, "owner": owner(rt, r["id"])[0]} for r in rt.store.list(RELEASE)]


def about(rt: Runtime, user: dict[str, Any] | None) -> dict[str, Any]:
    """What an account is told about its own name."""
    name = account_name(user)
    asked = rt.store.get(RELEASE, name) if name else None
    yours = bool(asked and user and owner(rt, str(name))[0] == user.get("id"))
    return {
        "name": name,
        "blocked": why(rt, user) if enforced(rt) else "",
        "asked_away": asked["due_at"] if asked and yours else None,
    }


def has_code(rt: Runtime) -> bool:
    from opstend.disaster import copies

    return bool(copies.kit(rt).get("public"))


def code_fits(rt: Runtime, code: str) -> bool:
    """Whether this is the fleet's recovery code. It is used here only, never kept."""
    from opstend.disaster import archive, copies

    public = str(copies.kit(rt).get("public") or "")
    try:
        return bool(public) and secrets.compare_digest(archive.public_of(code), public)
    except archive.ArchiveError:
        return False


async def release(
    rt: Runtime, names: list[str], to: dict[str, str], *, by: str, fresh: bool
) -> None:
    """Give each name to the account `to[name]`. `fresh`: the name is now somebody
    else's person, so what the name held is thrown away unread."""
    for name in names:
        previous = owner(rt, name)[0]
        if fresh:
            await _discard(rt, name, by)
        await _bind(rt, name, to[name], "released")
        for kind, ident in ((RELEASE, name), (MISMATCH, f"{name}:{to[name]}")):
            if rt.store.get(kind, ident):
                await rt.write({"op": "delete", "kind": kind, "id": ident})
        rt.audit.record(by, "person.binding.release", f"person/{name}",
                        detail={"account": to[name], "previous": previous, "fresh": fresh})  # fmt: skip


async def _discard(rt: Runtime, name: str, by: str) -> None:
    from opstend import ai_keys
    from opstend.subscriptions import store
    from opstend.workloads import agreements

    for doc in list(rt.store.list(agreements.KIND)):
        if doc.get("person") == name:
            await rt.write({"op": "delete", "kind": agreements.KIND, "id": doc["id"]})
    holder = f"person:{name}"
    for doc in list(store.entries(rt, holder)):
        await store.remove(rt, holder, str(doc["service"]), by)
    if ai_keys.gateway(rt) is not None:
        await ai_keys.revoke_person(rt, name, by, "name released")


class Declined(ValueError):
    """The account that has the name said no lately; `again`: from when to ask anew."""

    def __init__(self, again: datetime) -> None:
        super().__init__(again.date().isoformat())
        self.again = again


def asked_again_from(rt: Runtime, name: str) -> datetime | None:
    said = rt.store.get(DECLINED, name)
    return datetime.fromisoformat(said["at"]) + COOLDOWN if said else None


async def ask(
    rt: Runtime, name: str, uid: str, *, by: str, fresh: bool, now: datetime | None = None
) -> dict[str, Any]:
    """A release without the recovery code: it takes effect after `DELAY`. `Declined`
    while a no to the same is fresh."""
    now = now or datetime.now(UTC)
    if (again := asked_again_from(rt, name)) and now < again:
        raise Declined(again)
    record = {
        "id": name,
        "uid": uid,
        "fresh": fresh,
        "by": by,
        "asked_at": now.isoformat(),
        "due_at": (now + DELAY).isoformat(),
    }
    await rt.write({"op": "put", "kind": RELEASE, "id": name, "data": record})
    rt.audit.record(by, "person.binding.ask", f"person/{name}",
                    detail={"account": uid, "fresh": fresh, "due_at": record["due_at"]})  # fmt: skip
    return record


async def decline(rt: Runtime, name: str, user: dict[str, Any]) -> None:
    """The account the name belongs to says no. KeyError: nothing is asked."""
    asked = rt.store.get(RELEASE, name)
    if not asked:
        raise KeyError(name)
    if owner(rt, name)[0] != user.get("id"):
        raise PermissionError(name)
    said = {"id": name, "at": datetime.now(UTC).isoformat()}
    await rt.write({"op": "put", "kind": DECLINED, "id": name, "data": said})
    await rt.write({"op": "delete", "kind": RELEASE, "id": name})
    rt.audit.record(str(user["id"]), "person.binding.decline", f"person/{name}")


async def keep(rt: Runtime, now: datetime | None = None) -> None:
    """The leader's round: releases whose time has come, and the bindings that can be
    recorded, so they outlast what they were read from."""
    now = now or datetime.now(UTC)
    voters = [rt.store.get("node", voter) for voter in rt.raft.voters]
    if not rt.store.meta(ENFORCED) and voters and all(voters) and _all_know(rt):
        await rt.write({"op": "meta", "key": ENFORCED, "value": now.isoformat()})
    for doc in list(rt.store.list(RELEASE)):
        if datetime.fromisoformat(doc["due_at"]) <= now:
            if account_name(rt.store.get("user", doc["uid"])) != doc["id"]:
                # The account is gone or carries another name since it was asked.
                await rt.write({"op": "delete", "kind": RELEASE, "id": doc["id"]})
                rt.audit.record("opstend", "person.binding.drop", f"person/{doc['id']}",
                                detail={"account": doc["uid"]})  # fmt: skip
                continue
            await release(rt, [doc["id"]], {doc["id"]: doc["uid"]}, by=doc["by"],
                          fresh=bool(doc["fresh"]))  # fmt: skip
    for name in sorted({n for u in rt.store.list("user") if (n := account_name(u))}):
        uid = owner(rt, name)[0]
        if uid is not None and not rt.store.get(KIND, name):
            await _bind(rt, name, uid, "kept")
