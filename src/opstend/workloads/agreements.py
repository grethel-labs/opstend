"""A person agrees before an application gets their subscription entry
(docs/design-subscriptions.md, "The person agrees").

When somebody else binds a person's entry to an application, nothing of the entry is read
until that person agreed, once per application and service, on their own page. A record
keeps who asked, whom, for which application and what was answered, never a value. The
rule is on unless an administrator switched it off for the fleet."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend.ai_keys import person_of
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.subscriptions import store

if TYPE_CHECKING:
    from opstend.runtime import Runtime

KIND = "subscription_agreement"
SWITCH = "subscriptions.ask"  # meta: "no" switches the rule off; anything else is on
SINCE = "subscriptions.agreements-since"  # meta: the bindings from before are recorded
# After a no, the same question is not asked again for this long: nobody is nagged into a yes.
COOLDOWN = timedelta(days=7)
# A yes for an application that was then never installed is forgotten after this long.
UNUSED = timedelta(days=14)

ASKED, AGREED, DECLINED = "asked", "agreed", "declined"


class Waiting(ValueError):
    """The person has not agreed (yet); the message says what happens next."""


def on(db: Store) -> bool:
    return db.meta(SWITCH) != "no"


def _id(person: str, application: str, service: str) -> str:
    return f"{person}:{application}:{service}"


def _record(
    person: str, application: str, adapter: str, service: str, state: str, how: str, **more: Any
) -> dict[str, Any]:
    return {
        "id": _id(person, application, service),
        "person": person,
        "application": application,
        "adapter": adapter,
        "service": service,
        "service_name": service,
        "state": state,
        "how": how,
        "name": "",
        "by": "",  # the account that asked, and by_name what it is called
        "by_name": "",
        "asked_at": datetime.now(UTC).isoformat(),
        "answered_at": "",
        "answered_by": "",  # the account that said yes or no
        "installed": False,
        **more,
    }


def _application(db: Store, ident: str) -> str:
    """The application a workload belongs to: a sandbox (`<id>-sbx`) is a copy of it."""
    doc = db.get("workload", ident)
    return str(doc.get("sandbox_of") or ident) if doc else ident


def _live(db: Store) -> dict[str, list[dict[str, Any]]]:
    """The workloads that exist, by the application they belong to."""
    out: dict[str, list[dict[str, Any]]] = {}
    for doc in db.list("workload"):
        if doc.get("state") != "removed":
            out.setdefault(str(doc.get("sandbox_of") or doc["id"]), []).append(doc)
    return out


def _current(db: Store, person: str, application: str, service: str) -> dict[str, Any] | None:
    """The record that still counts: one of an application that is gone again does not
    pass to a new one under the same id."""
    doc = db.get(KIND, _id(person, application, service))
    if doc and doc["installed"] and application not in _live(db):
        return None
    return doc


def allowed(db: Store, application: str, adapter: str, service: str, holder: str) -> bool:
    """Whether the entry of `holder` may be read for this application. Asked right before
    every such read. Until the bindings from before are recorded, those are let through."""
    if not holder.startswith("person:") or not on(db) or not db.meta(SINCE):
        return True
    application = _application(db, application)
    doc = _current(db, holder.removeprefix("person:"), application, service)
    return doc is not None and doc["state"] == AGREED and doc["adapter"] == adapter


async def _put(rt: Runtime, doc: dict[str, Any]) -> None:
    await rt.write({"op": "put", "kind": KIND, "id": doc["id"], "data": doc})


async def require(
    rt: Runtime,
    *,
    application: str,
    name: str,
    adapter: str,
    chosen: dict[str, str],
    user: str,
    user_name: str,
    person: str | None,
) -> None:
    """Before `user` (Directory person `person`) has the application read the entries
    `chosen`: records the yes that needs no question, asks where one is missing and
    raises `Waiting` then."""
    application = _application(rt.store, application)
    waits: list[str] = []
    for service, holder in sorted(chosen.items()):
        if not holder.startswith("person:"):
            continue
        whose = holder.removeprefix("person:")
        found = _current(rt.store, whose, application, service)
        if found and found["state"] == AGREED and found["adapter"] == adapter:
            continue
        if whose == person or not on(rt.store):
            how = "own" if whose == person else "off"
            await _put(
                rt, _record(whose, application, adapter, service, AGREED, how, name=name, by=user)
            )
            continue
        title = store.service_of(rt, service).name
        if found and found["state"] == DECLINED and found["adapter"] == adapter:
            again = datetime.fromisoformat(found["answered_at"]) + COOLDOWN
            if datetime.now(UTC) < again:
                waits.append(
                    tr(
                        "{person} did not agree that {name} uses their {service} entry. They "
                        "can be asked again from {day}. Choose another entry or type the value.",
                        person=whose,
                        name=name,
                        service=title,
                        day=again.date().isoformat(),
                    )
                )
                continue
        if not (found and found["state"] == ASKED and found["adapter"] == adapter):
            who = {"name": name, "by": user, "by_name": user_name, "service_name": title}
            await _put(rt, _record(whose, application, adapter, service, ASKED, "asked", **who))
            rt.audit.record(
                user,
                "subscription.agreement.ask",
                f"workload/{application}",
                detail={"service": service, "holder": holder},
            )
        waits.append(
            tr(
                "{person} has to agree before {name} gets their {service} entry. They were "
                "asked; you are told when they answered. Then do this again.",
                person=whose,
                name=name,
                service=title,
            )
        )
    if waits:
        raise Waiting(" ".join(waits))


async def answer(rt: Runtime, ident: str, person: str, user: str, agree: bool) -> dict[str, Any]:
    """The person's answer, or their yes again after they took it back. KeyError when
    there is no such question of theirs."""
    doc = rt.store.get(KIND, ident)
    if not doc or doc["person"] != person:
        raise KeyError(ident)
    again = agree and _taken_back(rt.store, doc)
    if doc["state"] != ASKED and not again:
        raise KeyError(ident)
    doc = {
        **doc,
        "state": AGREED if agree else DECLINED,
        "answered_at": datetime.now(UTC).isoformat(),
        "answered_by": user,
        # Nobody asked this time, so nobody is told.
        "how": "again" if again else doc["how"],
    }
    await _put(rt, doc)
    rt.audit.record(
        user,
        "subscription.agreement.yes" if agree else "subscription.agreement.no",
        f"workload/{doc['application']}",
        detail={"service": doc["service"], "holder": f"person:{person}"},
    )
    return doc


async def withdraw(rt: Runtime, ident: str, person: str, user: str) -> dict[str, Any]:
    """The person takes their yes back: nothing of the entry is read for the application
    any more, and a waiting job that would bring a new value goes. What the application
    has stays with it. KeyError when there is no such yes of theirs."""
    from opstend.core.jobs import JobState

    doc = rt.store.get(KIND, ident)
    if not doc or doc["person"] != person or doc["state"] != AGREED:
        raise KeyError(ident)
    if not on(rt.store):
        raise ValueError(
            tr(
                "The question before an application gets an entry is switched off for the "
                "fleet, so there is nothing to take back here."
            )
        )
    doc = {
        **doc,
        "state": DECLINED,
        "how": "withdrawn",
        "answered_at": datetime.now(UTC).isoformat(),
        "answered_by": user,
    }
    await _put(rt, doc)
    rt.audit.record(
        user,
        "subscription.agreement.withdraw",
        f"workload/{doc['application']}",
        detail={"service": doc["service"], "holder": f"person:{person}"},
    )
    holder = f"person:{person}"
    for job in rt.engine.list(open_only=True):
        if job.state not in (JobState.AWAITING_APPROVAL, JobState.SCHEDULED):
            continue
        if any(_brings(rt.store, s.params, doc, holder) for s in job.steps):
            await rt.engine.withdraw(job.id, tr("The agreement for this entry was taken back."))
    return doc


def _brings(db: Store, params: dict[str, Any], doc: dict[str, Any], holder: str) -> bool:
    """Whether a step would hand the application values of `holder`'s entry."""
    if _application(db, str(params.get("workload"))) != doc["application"]:
        return False
    service = doc["service"]
    # A first installation carries the values with the application it is about to make.
    made = db.get("workload", str(params.get("workload"))) or {}
    if made.get("state") == "draft" and (made.get("subscriptions") or {}).get(service) == holder:
        return True
    chosen = params.get("subscriptions") or {}
    followed = (params.get("sources") or {}).get(service) or {}
    return chosen.get(service) == holder or followed.get("holder") == holder


def _taken_back(db: Store, doc: dict[str, Any]) -> bool:
    """A yes that was taken back while the application still uses the entry: the person
    sees it and may give it again at any time."""
    holder = f"person:{doc['person']}"
    return (
        doc["state"] == DECLINED
        and doc["how"] == "withdrawn"
        and any(
            (w.get("subscriptions") or {}).get(doc["service"]) == holder
            for w in _live(db).get(doc["application"], [])
        )
    )


def of(db: Store, person: str) -> list[dict[str, Any]]:
    """The questions that wait for this person, what they agreed to and what they took
    back."""
    return sorted(
        (
            d
            for d in db.list(KIND)
            if d["person"] == person and (d["state"] in (ASKED, AGREED) or _taken_back(db, d))
        ),
        key=lambda d: d["id"],
    )


async def settle(rt: Runtime) -> None:
    """The leader's round: record the bindings from before the rule, mark the records whose
    application exists, and forget those whose application or binding is gone."""
    live = _live(rt.store)
    if not rt.store.meta(SINCE):
        for application, copies in live.items():
            for w in copies:
                for service, holder in (w.get("subscriptions") or {}).items():
                    if not holder.startswith("person:"):
                        continue
                    record = _record(
                        holder.removeprefix("person:"),
                        application,
                        w.get("adapter") or "",
                        service,
                        AGREED,
                        "before",
                        name=w.get("name") or application,
                        installed=True,
                    )
                    await _put(rt, record)
        await rt.write({"op": "meta", "key": SINCE, "value": datetime.now(UTC).isoformat()})
    for doc in list(rt.store.list(KIND)):
        holder = f"person:{doc['person']}"
        if any(
            (w.get("subscriptions") or {}).get(doc["service"]) == holder
            for w in live.get(doc["application"], [])
        ):
            if not doc["installed"]:
                await _put(rt, {**doc, "installed": True})
        elif (
            doc["installed"]
            or datetime.now(UTC) - datetime.fromisoformat(doc["answered_at"] or doc["asked_at"])
            > UNUSED
        ):
            await rt.write({"op": "delete", "kind": KIND, "id": doc["id"]})


def accounts(db: Store, person: str) -> list[str]:
    """The OpsTend accounts of a Directory person."""
    return [d["id"] for d in db.list("user") if person_of(d) == person]
