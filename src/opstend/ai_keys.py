"""API keys of people for the fleet's AI models (docs/design-ai-api-keys.md).

Who may have one is decided in the Directory: members of the group `ai`, of the groups
mapped to OpsTend's role `ai`, or of those mapped to its administrators. Each person makes
their own keys in OpsTend; the keys are *person keys* of the AI gateway, made through
its management API (`/admin/v1/person-keys`). The gateway keeps only a slow hash of each
key; OpsTend keeps the key's id, its name, whose it is, when and by whom it was made,
never the key itself. The gateway answers person keys only on its public port, and only
with local models.

A key lives only as long as its owner's membership: the leader asks the Directory about
every key owner at least every few minutes (`CHECK_EVERY`), and at once when OpsTend
learns of a change itself (a change through an application that manages people, an
OpsTend account removed). Who is no longer allowed, locked or gone loses every key at
once, with a line in the audit log. Revoking is not a job: like ending a session, it
only takes access away, and it must not wait for an approval or a maintenance window.
While the Directory cannot be asked, keys stay as they are and an incident says so.
"""

from __future__ import annotations

import asyncio
import logging
import re
import ssl
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx

from opstend import directory
from opstend.adapters import freeipa
from opstend.core.models import Severity
from opstend.i18n import tr
from opstend.refusals import ForReader
from opstend.selfmanage.reconciler import Incident
from opstend.workloads import emergency

if TYPE_CHECKING:
    from opstend.runtime import Runtime

KIND = "ai_key"  # what OpsTend keeps of a key: id, person, name, created, gateway, by
STATE = ("ai_keys", "check")  # kind, id: the last check of the memberships
CHECK_NOW = "ai_keys.check_now"  # store meta: a check is wanted at once
CHECK_EVERY = timedelta(minutes=4)  # well within the promised five minutes
UNCHECKED_AFTER = timedelta(minutes=15)  # then an incident
TARGET = "system/ai-keys"
# FreeIPA's user names (its default pattern, without the `$` of machine accounts), as
# long as the gateway takes a person (64).
PERSON = re.compile(r"[a-zA-Z0-9_.][a-zA-Z0-9_.-]{0,63}")
# What the gateway takes as the name of a key.
NAME = re.compile(r"[A-Za-z0-9 ._-]{1,60}")

log = logging.getLogger("opstend.ai_keys")


class Failed(ForReader, RuntimeError):
    """Why something could not be done, for the person."""


# -- who ------------------------------------------------------------------------------------


def person_of(user: dict[str, Any] | None) -> str | None:
    """The Directory user name of an OpsTend account, or None: only people who signed in
    through the identity provider have one; local accounts are not in the Directory.
    Whether the account may use what the name holds: `person_binding.person_of`."""
    if not user or user.get("source") != "oidc":
        return None
    name = str(user.get("directory_name") or "")
    return name if PERSON.fullmatch(name) else None


def allowed_groups(rt: Runtime) -> set[str]:
    from opstend.identity import oidc

    settings = oidc.load(rt.store)
    return {freeipa.AI_GROUP, *settings.ai, *settings.admins}


async def member(rt: Runtime, person: str) -> bool | None:
    """Whether the person may have keys now: in the Directory, not locked, and in an
    allowed group (directly or through another group). None: the Directory could not
    be asked."""
    if rt.demo:
        return True
    if not PERSON.fullmatch(person):
        return False
    try:
        async with asyncio.timeout(30), directory._apps_ipa(rt).signed_in() as call:
            found = await call("user_show", [person], {"all": True})
    except freeipa.Unavailable as exc:
        return False if freeipa.not_found(exc) else None
    except (TimeoutError, httpx.HTTPError, OSError, RuntimeError):
        return None
    found = (found or {}).get("result") or {}
    locked = found.get("nsaccountlock")
    if locked is True or (isinstance(locked, list) and True in locked):
        return False
    groups = set(found.get("memberof_group") or []) | set(found.get("memberofindirect_group") or [])
    return bool(groups & allowed_groups(rt))


# -- the gateway ------------------------------------------------------------------------------


def gateway(rt: Runtime) -> str | None:
    """The AI gateway whose person keys OpsTend manages: the one the model service runs."""
    from opstend import model_service

    managed = model_service.load(rt)
    if managed is None:
        return None
    doc = rt.store.get("workload", managed.workload) or {}
    if doc.get("state") in (None, "removed", "draft", "expired"):
        return None
    return managed.workload


async def _call(rt: Runtime, method: str, path: str, body: Any = None) -> Any:
    """One request to the gateway's management API under `/admin/v1/person-keys`."""
    gw = gateway(rt)
    if gw is None:
        raise Failed(tr("There is no AI gateway. Set up the AI model service first."))
    try:
        url, ca_pem = emergency._endpoint(rt, gw)
    except emergency.Failed as exc:
        raise Failed(exc.reason) from exc
    doc = rt.store.get("workload", gw) or {}
    name = str(doc.get("name") or gw)
    secret_id = (doc.get("secrets") or {}).get(emergency.ADMIN_ENV)
    if not secret_id:
        raise Failed(tr("OpsTend does not hold the management password of {name}.", name=name))
    password = await asyncio.to_thread(rt.vault.reveal, secret_id)
    context: ssl.SSLContext | bool = ssl.create_default_context(cadata=ca_pem) if ca_pem else True
    try:
        async with httpx.AsyncClient(
            verify=context,
            transport=emergency.transport,
            timeout=30.0,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            answer = await client.request(
                method,
                f"{url}/admin/v1/person-keys{path}",
                json=body,
                headers={"Authorization": f"Bearer {password}"},
            )
        found = answer.json() if answer.content else {}
    except (httpx.HTTPError, ssl.SSLError, OSError, ValueError) as exc:
        raise Failed(tr("{name} does not answer.", name=name)) from exc
    if answer.status_code == 404 and method == "GET":
        raise Failed(tr("This version of {name} has no person keys. Update it first.", name=name))
    if answer.status_code >= 400:
        error = (found.get("error") or {}) if isinstance(found, dict) else {}
        said = " ".join(str(error.get("message") or answer.status_code).split())[:200]
        if answer.status_code >= 500:
            # Its own failure, not a refusal: what it says then was not written for people.
            log.warning("%s failed on person keys: %s %s", gw, answer.status_code, said)
            said = str(answer.status_code)
        raise Failed(tr("{name} refused: {reason}", name=name, reason=said))
    return found


PUBLIC_ENV = "GATEWAY_PUBLIC_PORT"  # the gateway's port for person keys (the contract)


def public_port(rt: Runtime, workload_id: str | None = None) -> tuple[str, str, int] | None:
    """(workload, service, port) of the gateway's port for person keys: the one port it
    declares for the public. None for a gateway without one (an older version), and for
    any other application (`workload_id`)."""
    wid = gateway(rt)
    if wid is None or workload_id not in (None, wid):
        return None
    doc = rt.store.get("workload", wid or "") or {}
    for service in doc.get("services") or []:
        for port in service.get("ports") or []:
            if port.get("exposure") == "public" and port.get("protocol", "tcp") == "tcp":
                return str(wid), str(service.get("name")), int(port["container"])
    return None


def publications(rt: Runtime) -> list[dict[str, Any]]:
    """Where the port for person keys is published, as the entry keeps it."""
    from opstend.core.models import Publication

    found = public_port(rt)
    if found is None:
        return []
    wid, service, port = found
    out = []
    for doc in rt.store.list("publication"):
        pub = Publication.model_validate(doc)
        e = pub.endpoint
        if (e.kind, e.workload, e.service, e.port) == ("workload", wid, service, port):
            out.append({"id": pub.id, "hostname": pub.hostname, "state": str(pub.state),
                        "sign_in": pub.sign_in.mode, "access": pub.access})  # fmt: skip
    return out


def public_address(rt: Runtime) -> str | None:
    """The address clients use with a person key, once it is published."""
    live = [p for p in publications(rt) if p["state"] == "live"]
    return f"https://{live[0]['hostname']}/v1" if live else None


def publication(rt: Runtime) -> dict[str, Any]:
    found = public_port(rt)
    return {
        "gateway": gateway(rt),
        "workload": found[0] if found else None,
        "service": found[1] if found else None,
        "port": found[2] if found else None,
        "publications": publications(rt),
    }


def kept(rt: Runtime) -> dict[str, dict[str, Any]]:
    return {str(d["id"]): d for d in rt.store.list(KIND)}


async def keys(rt: Runtime, person: str | None = None) -> list[dict[str, Any]]:
    """The keys at the gateway (one person's, or everybody's), with their use today."""
    query = f"?person={quote(person, safe='')}" if person is not None else ""
    found = await _call(rt, "GET", query)
    out = []
    mine = kept(rt)
    for key in found.get("keys") or [] if isinstance(found, dict) else []:
        if not isinstance(key, dict) or "id" not in key:
            continue
        if person is not None and key.get("person") != person:
            continue
        shown = {k: key.get(k) for k in ("id", "person", "name", "created", "last_used",
                                          "requests_today", "tokens_today")}  # fmt: skip
        shown["created_by"] = (mine.get(str(key["id"])) or {}).get("created_by")
        out.append(shown)
    return sorted(out, key=lambda k: (str(k["person"]), str(k["created"] or "")))


async def create(rt: Runtime, person: str, name: str, by: str) -> dict[str, Any]:
    """Make a key for the person. The answer holds the key, which nothing keeps."""
    name = " ".join(name.split())
    if not NAME.fullmatch(name):
        raise Failed(
            tr(
                "Give the key a name of 1 to 60 letters, digits, spaces, dots, dashes or "
                "underscores (no umlauts)."
            )
        )
    allowed = await member(rt, person)
    if allowed is None:
        raise Failed(tr("The Directory cannot be asked now. Try again in a few minutes."))
    if not allowed:
        raise Failed(
            tr(
                "{person} is not in a group that may use the AI models (such as ai).",
                person=person,
            )
        )
    made = await _call(rt, "POST", "", {"person": person, "name": name})
    if not isinstance(made, dict) or not str(made.get("key", "")).startswith("gwp_"):
        raise Failed(tr("The AI gateway did not answer as agreed."))
    record = {
        "id": str(made["id"]),
        "person": person,
        "name": name,
        "created": str(made.get("created") or datetime.now(UTC).isoformat()),
        "gateway": gateway(rt),
        "created_by": by,
    }
    await rt.write({"op": "put", "kind": KIND, "id": record["id"], "data": record})
    rt.audit.record(by, "ai_key.create", f"ai-key/{record['id']}",
                    detail={"person": person, "name": name})  # fmt: skip
    return {**record, "key": made["key"]}


async def revoke(rt: Runtime, key_id: str, by: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", key_id):
        raise Failed(tr("No such key."))
    await _call(rt, "DELETE", f"/{key_id}")
    record = rt.store.get(KIND, key_id) or {}
    await rt.write({"op": "delete", "kind": KIND, "id": key_id})
    rt.audit.record(by, "ai_key.revoke", f"ai-key/{key_id}",
                    detail={"person": record.get("person")})  # fmt: skip


async def revoke_person(rt: Runtime, person: str, by: str, reason: str) -> int:
    """Revoke every key of a person at the gateway; how many there were."""
    found = await _call(rt, "DELETE", f"?person={quote(person, safe='')}")
    count = int(found.get("revoked", 0)) if isinstance(found, dict) else 0
    for record in list(rt.store.list(KIND)):
        if record.get("person") == person:
            await rt.write({"op": "delete", "kind": KIND, "id": record["id"]})
    rt.audit.record(by, "ai_key.revoke_person", f"ai-key-person/{person}",
                    detail={"person": person, "revoked": count, "reason": reason})  # fmt: skip
    return count


# -- keeping memberships true ---------------------------------------------------------------


async def request_check(rt: Runtime) -> None:
    """Ask the leader to check every key owner at once (after a change OpsTend made)."""
    await rt.write({"op": "meta", "key": CHECK_NOW, "value": datetime.now(UTC).isoformat()})


async def forget_account(rt: Runtime, user: dict[str, Any] | None, by: str) -> None:
    """An OpsTend account is removed: its person's keys go with it, at once."""
    from opstend import person_binding

    person = person_binding.person_of(rt, user)
    if person is None or gateway(rt) is None:
        return
    try:
        await revoke_person(rt, person, by, "account removed")
    except Failed:
        await request_check(rt)  # the gateway is away; the next check tries again


async def check(rt: Runtime) -> dict[str, Any]:
    """Ask the Directory about every person with a key; revoke where it says no."""
    everyone = await keys(rt)
    persons = sorted({str(k["person"]) for k in everyone if k.get("person")})
    revoked: dict[str, int] = {}
    unknown: list[str] = []
    for person in persons:
        allowed = await member(rt, person)
        if allowed is None:
            unknown.append(person)
        elif not allowed:
            revoked[person] = await revoke_person(rt, person, "opstend", "not allowed")
    return {"persons": len(persons), "revoked": revoked, "unknown": unknown}


async def keep(rt: Runtime, now: datetime | None = None) -> None:
    """The leader's loop: check when it is due or was asked for."""
    if rt.demo or gateway(rt) is None:
        return
    now = now or datetime.now(UTC)
    state = rt.store.get(*STATE) or {}
    asked = rt.store.meta(CHECK_NOW) or ""
    last = state.get("checked_at")
    due = not last or now - datetime.fromisoformat(last) >= CHECK_EVERY
    if not due and not (asked and asked > str(last or "")):
        return
    try:
        result = await check(rt)
        ok = not result["unknown"]
    except Failed:
        ok = False
    data = dict(state)
    data["checked_at"] = now.isoformat()
    if ok:
        data["failing_since"] = None
        data["verified_at"] = now.isoformat()
    else:
        data["failing_since"] = state.get("failing_since") or now.isoformat()
    await rt.write({"op": "put", "kind": STATE[0], "id": STATE[1], "data": data})


def incident(rt: Runtime, now: datetime | None = None) -> Incident | None:
    """While the memberships cannot be checked for a while, keys may outlive them."""
    since = (rt.store.get(*STATE) or {}).get("failing_since")
    if not since or gateway(rt) is None:
        return None
    started = datetime.fromisoformat(since)
    if (now or datetime.now(UTC)) - started < UNCHECKED_AFTER:
        return None
    return Incident(
        "ai-keys-unchecked",
        TARGET,
        tr("Memberships of AI key owners cannot be checked"),
        tr(
            "Since {time} OpsTend could not ask the Directory or the AI gateway whether the "
            "owners of API keys are still allowed. Their keys keep working until it can; "
            "someone removed from the group meanwhile still has a working key.",
            time=started.strftime("%Y-%m-%d %H:%M UTC"),
        ),
        Severity.HIGH,
        "needs_operator",
        since=started,
    )
