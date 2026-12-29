"""The page Subscriptions: credentials of the household and of each person for services
like Spotify or TMDB, which applications of the fleet use (docs/design-subscriptions.md).

Values are never in an answer except the recorded *Reveal* of the entry's owner: the
household's entries by an administrator, a person's entries by that person alone. An
administrator sees on OpsTend's pages that a person's entry exists and which fields it
has, never a value. An administrator can let an application use a person's entry; the
value is then with that application, and who administers it can read it there. *My
subscriptions* shows that person which applications do.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from opstend import openbao, person_binding
from opstend.ai_tools import bridge
from opstend.api.auth import Role, Session
from opstend.core.jobs import JobError
from opstend.i18n import tr
from opstend.subscriptions import changes, services, store, vault
from opstend.subscriptions.vault import job as vault_job
from opstend.subscriptions.vault import snapshot
from opstend.subscriptions.vault.setup import SetupFailed
from opstend.workloads import agreements, configure

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger(__name__)
ORDER = ("vault-person", "vault-household", "openbao-person", "openbao-household")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
MODEL_PAUSE = 60.0  # seconds between two reads a model asks for


def _stamp(text: str) -> str:
    """A time of the password manager in the form of the others (seconds, UTC, Z)."""
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime(STAMP)


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: dict[str, str] = Field(
        description="Fields to set, by name (`username`, `password`, `api_key`, …); the fields "
        "not named stay as they are",
        max_length=len(services.FIELDS),
    )


class Reveal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str = Field(max_length=40, description="The field to show")


class Withdraw(BaseModel):
    remove: bool = False


class Answer(BaseModel):
    agree: bool


class NewService(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(
        max_length=48, description="Lower case letters, digits and dashes; never changes"
    )
    name: str = Field(max_length=80)
    category: str = Field(description="One of the categories of `GET /api/subscriptions`")
    domains: list[str] = Field(default_factory=list, max_length=10,
                               description="Where the service signs in, like example.com")  # fmt: skip
    fields: list[str] = Field(default_factory=lambda: list(services.DEFAULT_FIELDS),
                              max_length=len(services.FIELDS))  # fmt: skip


def person_of(rt: Runtime, s: Session) -> str | None:
    """The Directory person of a session; the demo's own account counts as person `demo`."""
    if rt.demo and s.user == "demo":
        return "demo"
    return person_binding.person_of(rt, rt.store.get("user", s.user))


def person_behind(rt: Runtime, s: Session) -> str | None:
    """Whose question Zorec answers, only to say whether they have an entry of their own
    and where it is used. It gives no right: what may be bound asks `person_of`."""
    if s.ai and s.user.startswith("zorec:"):
        return person_of(rt, replace(s, user=s.user.removeprefix("zorec:")))
    return person_of(rt, s)


def view(
    rt: Runtime,
    vault_state: vault.VaultStatus,
    me: str | None,
    admin: bool = False,
    only_mine: bool = False,
    own: str | None = None,
) -> dict[str, Any]:
    """Every service with who has it and which applications use it, as `me` (the
    caller's holder, `person:<name>`, or None) may see it: the household's and one's own;
    other people's only for an administrator. `only_mine`: one's own alone. `own`: the holder
    `person_behind`, of whom only that there is an entry, and where it is used, is told.
    Never a value."""
    own = own or me
    mine: set[str] = set()

    def visible(holder: str) -> bool:
        if holder == me:
            return True
        if only_mine:
            return False
        return holder == store.HOUSEHOLD or admin

    known = services.known(rt.store)
    held: dict[str, list[dict[str, Any]]] = {}

    def add(holder: str, service: str, where: str, filled: Iterable[str], at: str) -> None:
        found = known.get(service)
        if holder == own:
            mine.add(service)
        if found is None or not visible(holder):
            return
        names = set(filled)
        held.setdefault(service, []).append({
            "holder": holder, "found_in": where,
            "filled": {f: f in names for f in found.fields},
            "changed_at": at, "mine": holder == me,
        })  # fmt: skip

    for (holder, service), holding in vault.holdings(rt).items():
        side = "household" if holder == store.HOUSEHOLD else "person"
        add(holder, service, f"vault-{side}", holding.fields, _stamp(holding.changed_at))
    for doc in store.entries(rt):
        holder = str(doc["holder"])
        side = "household" if holder == store.HOUSEHOLD else "person"
        at = time.strftime(STAMP, time.gmtime(doc.get("at", 0)))
        add(holder, str(doc["service"]), f"openbao-{side}", doc.get("fields", []), at)
    for rows in held.values():  # in the order of the lookup
        rows.sort(key=lambda r: (ORDER.index(r["found_in"]), r["holder"]))
    used: dict[str, list[dict[str, Any]]] = {}
    for w in rt.store.list("workload"):
        if w.get("state") == "removed":
            continue
        for sid, holder in sorted((w.get("subscriptions") or {}).items()):
            if holder == "typed" or not (visible(holder) or holder == own):
                continue
            used.setdefault(sid, []).append(
                {"workload": w["id"], "name": w.get("name", w["id"]), "holder": holder}
            )
    return {
        "services": [
            {
                "id": s.id,
                "name": s.name,
                "category": s.category,
                "domains": list(s.domains),
                "fields": list(s.fields),
                "own": s.own,
                "holders": held.get(s.id, []),
                "own_entry": s.id in mine,
                "used_by": used.get(s.id, []),
            }
            for s in sorted(services.known(rt.store).values(), key=lambda x: x.name.lower())
        ],
        "categories": list(services.CATEGORIES),
        "vault": {
            "connected": vault_state.connected,
            "state": vault_state.state,
            "last_sync": vault_state.last_sync,
        },
    }


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[[Request], Session],
    operator: Callable[[Request], Session],
    admin: Callable[[Request], Session],
    interactive: Callable[[Request], Session],
    person: Callable[[Request], Session],
) -> None:
    """`interactive`: an administrator in the web app; `person`: anyone signed in to the
    web app, whatever their role (never an API token)."""

    def me(s: Session) -> str:
        who = person_of(rt, s)
        if who is None:
            otherwise = tr(
                "Subscriptions of your own are for people from the Directory. Sign in "
                "with your Directory account to keep them here."
            )
            user = rt.store.get("user", s.user)
            raise HTTPException(409, person_binding.refusal(rt, user, otherwise))
        return f"person:{who}"

    braked = [float("-inf")]  # when a model last had the password manager read

    async def guarded(call: Any) -> Any:
        try:
            return await call
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except openbao.Unavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    async def follow(holder: str, service: str, s: Session) -> list[str]:
        reason = tr("The entry for {service} changed on the page Subscriptions.", service=service)
        return await changes.source_changed(rt, holder, service, s.user, reason)

    async def reveal(
        holder: str, service: str, field: str, s: Session, response: Response
    ) -> dict[str, str]:
        values = await guarded(store.read(rt, holder, service))
        value = (values or {}).get(field)
        if not value:
            raise HTTPException(
                404, tr("There is no value {field} at {path}.", field=field, path=service)
            )
        rt.audit.record(s.user, "subscription.reveal", store.TARGET.format(holder=holder, service=service),
                        detail={"field": field})  # fmt: skip
        response.headers["Cache-Control"] = "no-store"
        return {"field": field, "value": value}

    @app.get("/api/subscriptions", tags=["Subscriptions"])
    async def subscriptions(s: Session = Depends(viewer)) -> dict[str, Any]:
        """Every service known (shipped and the fleet's own) with its category, domains and
        fields; per service who has credentials for it (`holders`: the household or
        `person:<name>`, where they were found, which fields are filled, when changed,
        `mine` for your own; a holder can have a row from the password manager and one
        from OpenBao, in the order of the lookup) and which applications use it
        (`used_by`); `own_entry` says whether you have an entry of your own (also to
        Zorec, which sees no more of it); `vault` says whether the password manager is connected, its `state`
        (as in `GET /api/subscriptions/vault`) and when it was read last. Other people's
        entries are shown to administrators only. Never a value. A service without
        domains is one people sign in to with an account of several services (Google,
        Apple, Amazon): its entry in a password manager is found by the custom field
        `opstend` set to the service's id."""
        who = person_of(rt, s)
        me = f"person:{who}" if who else None
        behind = person_behind(rt, s)
        return view(rt, await vault.status(rt), me, admin=s.role == Role.ADMIN and not s.ai,
                    own=f"person:{behind}" if behind else None)  # fmt: skip

    @app.get("/api/subscriptions/mine", tags=["Subscriptions"])
    async def mine(s: Session = Depends(person)) -> dict[str, Any]:
        """The same as `GET /api/subscriptions`, with only your own entries and the
        applications that use them. `person` is empty for an account that is not from
        the Directory: such an account has no subscriptions of its own."""
        who = person_of(rt, s)
        me = f"person:{who}" if who else None
        blocked = who is None and bool(
            person_binding.about(rt, rt.store.get("user", s.user))["blocked"]
        )
        return {
            **view(rt, await vault.status(rt), me, only_mine=True),
            "person": who,
            "blocked": blocked,
            "agreements": [asked(d) for d in agreements.of(rt.store, who)] if who else [],
        }

    def asked(doc: dict[str, Any]) -> dict[str, Any]:
        service = services.known(rt.store).get(doc["service"])
        return {
            **{k: doc[k] for k in ("id", "application", "name", "service", "state", "by_name",
                                   "asked_at", "answered_at", "how")},
            "service_name": service.name if service else doc["service"],
            "can_take_back": doc["state"] == agreements.AGREED and agreements.on(rt.store),
            "removable": bool(removable(doc)),
        }  # fmt: skip

    def removable(doc: dict[str, Any]) -> list[str]:
        holder = f"person:{doc['person']}"
        return configure.removable(rt, doc["application"], doc["service"], holder)

    @app.post("/api/subscriptions/agreements/{ident}", tags=["Subscriptions"])
    async def answer_agreement(
        ident: str, body: Answer, request: Request, s: Session = Depends(person)
    ) -> dict[str, Any]:
        """Say yes or no to an application that is to get your entry. Only the person
        themself, signed in to the web app: never an API token, a link or an AI."""
        who = me(s).removeprefix("person:")
        if s.ai or bridge.SESSION in request.scope:
            raise HTTPException(403, tr("Only you can answer this, on the page Subscriptions."))
        try:
            doc = await agreements.answer(rt, ident, who, s.user, body.agree)
        except KeyError as exc:
            raise HTTPException(404, tr("There is no such question for you.")) from exc
        return asked(doc)

    @app.post("/api/subscriptions/agreements/{ident}/withdraw", tags=["Subscriptions"])
    async def withdraw_agreement(
        ident: str, body: Withdraw, request: Request, s: Session = Depends(person)
    ) -> dict[str, Any]:
        """Take your yes back: no new value of your entry reaches the application. With
        `remove`, also a job that empties the setting, where it may be empty; `job_failed`
        says that it could not be made (see `remove-value`)."""
        who = me(s).removeprefix("person:")
        if s.ai or bridge.SESSION in request.scope:
            raise HTTPException(403, tr("Only you can answer this, on the page Subscriptions."))
        try:
            doc = await agreements.withdraw(rt, ident, who, s.user)
        except KeyError as exc:
            raise HTTPException(404, tr("There is no such question for you.")) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        job, failed = None, False
        try:
            if body.remove and (names := removable(doc)):
                job = await removal(doc, names, s.user)
        except Exception:  # the yes is taken back whatever becomes of the job
            log.warning("no job to remove the value of %s", doc["id"], exc_info=True)
            failed = True
        return {**asked(doc), "job": job, "job_failed": failed}

    async def removal(doc: dict[str, Any], names: list[str], user: str) -> str:
        """The job that empties these settings; one that already waits is not made twice."""
        for waiting in rt.engine.list(open_only=True):
            if waiting.target == f"workload/{doc['application']}" and any(
                step.params.get("withdrawn") == doc["person"]
                and doc["service"] in step.params.get("subscriptions", {})
                for step in waiting.steps
            ):
                return str(waiting.id)
        return await configure.take_value_out(
            rt, doc["application"], doc["service"], names, doc["person"], user
        )

    @app.post("/api/subscriptions/agreements/{ident}/remove-value", tags=["Subscriptions"])
    async def remove_value(
        ident: str, request: Request, s: Session = Depends(person)
    ) -> dict[str, Any]:
        """After your yes was taken back: the job that empties the setting of the
        application that still holds the value. Says why when it cannot be made."""
        who = me(s).removeprefix("person:")
        if s.ai or bridge.SESSION in request.scope:
            raise HTTPException(403, tr("Only you can answer this, on the page Subscriptions."))
        doc = rt.store.get(agreements.KIND, ident)
        if not doc or doc["person"] != who or doc["how"] != "withdrawn":
            raise HTTPException(404, tr("There is no such question for you."))
        if not (names := removable(doc)):
            raise HTTPException(409, tr("This application has no value left that can be removed."))
        try:
            job = await removal(doc, names, s.user)
        except JobError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {**asked(doc), "job": job}

    @app.put("/api/subscriptions/household/{service}", tags=["Subscriptions"])
    async def put_household(
        service: str, body: Fields, s: Session = Depends(admin)
    ) -> dict[str, Any]:
        """Set fields of the household's credentials for a service, in OpenBao (only
        OpsTend reads there). Fields not named stay. Answers which fields are filled, and
        the `jobs` that bring the change to the applications whose values now differ."""
        doc = await guarded(store.put(rt, store.HOUSEHOLD, service, body.fields, s.user))
        return {**doc, "jobs": await follow(store.HOUSEHOLD, service, s)}

    @app.delete("/api/subscriptions/household/{service}", tags=["Subscriptions"])
    async def delete_household(service: str, s: Session = Depends(admin)) -> dict[str, Any]:
        """Remove the household's credentials for a service from OpenBao. Applications
        that use them keep the value they have; `jobs` are those for applications that
        now find another entry (a person's in the password manager, say)."""
        if not await guarded(store.remove(rt, store.HOUSEHOLD, service, s.user)):
            raise HTTPException(404, tr("There are no credentials for this service."))
        return {"removed": True, "jobs": await follow(store.HOUSEHOLD, service, s)}

    @app.post("/api/subscriptions/household/{service}/reveal", tags=["Subscriptions"])
    async def reveal_household(
        service: str, body: Reveal, response: Response, s: Session = Depends(interactive)
    ) -> dict[str, str]:
        """One field of the household's credentials, for an administrator in the web app.
        Each time is recorded."""
        return await reveal(store.HOUSEHOLD, service, body.field, s, response)

    @app.put("/api/subscriptions/mine/{service}", tags=["Subscriptions"])
    async def put_mine(service: str, body: Fields, s: Session = Depends(person)) -> dict[str, Any]:
        """Set fields of your own credentials for a service, in OpenBao. Administrators
        do not see the values on OpsTend's pages. Once an application uses your entry, the
        value is with that application, and who administers it can read it there;
        `GET /api/subscriptions/mine` shows which applications do. `jobs` bring the change
        to those whose values now differ."""
        doc = await guarded(store.put(rt, me(s), service, body.fields, s.user))
        return {**doc, "jobs": await follow(me(s), service, s)}

    @app.delete("/api/subscriptions/mine/{service}", tags=["Subscriptions"])
    async def delete_mine(service: str, s: Session = Depends(person)) -> dict[str, Any]:
        """Remove your own credentials for a service. Applications that use them keep the
        value they have; `jobs` are those for applications that now take the household's
        entry instead."""
        if not await guarded(store.remove(rt, me(s), service, s.user)):
            raise HTTPException(404, tr("There are no credentials for this service."))
        return {"removed": True, "jobs": await follow(me(s), service, s)}

    @app.post("/api/subscriptions/mine/{service}/reveal", tags=["Subscriptions"])
    async def reveal_mine(
        service: str, body: Reveal, response: Response, s: Session = Depends(person)
    ) -> dict[str, str]:
        """One field of your own credentials, in the web app. Each time is recorded."""
        return await reveal(me(s), service, body.field, s, response)

    @app.post("/api/subscriptions/services", tags=["Subscriptions"])
    async def add_service(body: NewService, s: Session = Depends(admin)) -> dict[str, Any]:
        """Add a service of this fleet's own (one the shipped list lacks). Its id never
        changes and must not be taken."""
        try:
            service = services.check(body.model_dump(), own=True)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if service.id in services.known(rt.store):
            raise HTTPException(
                409, tr("There is a service {service} already.", service=service.id)
            )
        doc = {"id": service.id, "name": service.name, "category": service.category,
               "domains": list(service.domains), "fields": list(service.fields)}  # fmt: skip
        await rt.write({"op": "put", "kind": services.KIND, "id": service.id, "data": doc})
        rt.audit.record(s.user, "subscription.service.add", f"subscription_service/{service.id}")
        return {**doc, "own": True}

    @app.get("/api/subscriptions/vault", tags=["Subscriptions"])
    async def vault_status(s: Session = Depends(admin)) -> dict[str, Any]:
        """The password manager as a source: whether it is connected (`connected`), its
        `state` (setup: not connected or something is missing; pending: connected, not
        read yet; ok, sign_in_failed, wrong_role, unreachable, unsupported), the
        organisation, the collections OpsTend sees, when it was read last, and what `needs_you` (a collection missing, a name that fits no person, an
        entry several services could be). Never a value."""
        return asdict(await vault.status(rt))

    @app.put("/api/subscriptions/vault", tags=["Subscriptions"])
    async def vault_connect(
        body: vault_job.Connection, s: Session = Depends(admin)
    ) -> dict[str, str]:
        """Connect the password manager (`connected: true` with the organisation, the
        personal API key of OpsTend's own account - `client_id`, `client_secret` - and its
        master password), or disconnect it (`connected: false`). Answers the job that does
        it, waiting for approval; the sign-in is kept sealed until then and is never
        answered, logged or recorded."""
        try:
            made = await vault_job.request(rt, s.user, body)
        except SetupFailed as failed:
            raise HTTPException(422, vault_job.sentence(failed.code)) from None
        return {"job": made.id}

    @app.post("/api/subscriptions/vault/lost/{collection}/confirm", tags=["Subscriptions"])
    async def confirm_lost(collection: str, s: Session = Depends(interactive)) -> dict[str, Any]:
        """An administrator in the web app says a collection OpsTend can no longer see is
        really gone: its entries count as removed, and `jobs` are those for applications
        that now find another entry."""
        try:
            gone = await snapshot.confirm_lost(rt, collection)
        except LookupError:
            raise HTTPException(
                404, tr("OpsTend is not waiting for an answer about this collection.")
            ) from None
        rt.audit.record(s.user, "subscription.vault.lost", f"subscription_vault/{collection}")
        reason = tr("The collection {collection} was confirmed as removed from the password "
                    "manager.", collection=collection)  # fmt: skip
        jobs = await changes.followed(rt, gone, s.user, lambda _service: reason)
        return {"jobs": jobs}

    @app.post("/api/subscriptions/follow/{workload_id}", tags=["Subscriptions"])
    async def follow_now(
        workload_id: str, request: Request, s: Session = Depends(operator)
    ) -> dict[str, str]:
        """Ask for the job that takes the changed values of an application's subscriptions
        over (also one refused or failed before). It waits for approval like every change;
        answers its id."""
        if rt.store.get("workload", workload_id) is None:
            raise HTTPException(404, tr("There is no application {name}.", name=workload_id))
        # A tool asks too (Zorec's button, another AI): that is not the application's page.
        asked_by_a_tool = s.ai or bridge.SESSION in request.scope
        reason = (tr("Asked for through an AI tool.") if asked_by_a_tool
                  else tr("Asked for on the application's page."))  # fmt: skip
        made = await guarded(configure.follow_source(rt, workload_id, s.user, reason))
        if made is None:
            raise HTTPException(409, tr("There is nothing to take over now."))
        return {"job": made}

    @app.post("/api/subscriptions/sync", tags=["Subscriptions"])
    async def vault_sync(s: Session = Depends(operator)) -> dict[str, Any]:
        """Read the password manager now instead of at its next quarter hour. Answers its
        `state`, when it was read (`last_sync`) and how many entries changed; who has
        which collection stays with `GET /api/subscriptions/vault` (administrators), and
        the `jobs` for the applications whose values now differ."""
        if s.ai:
            # Each read signs in at the password manager: a model in a loop must not get
            # OpsTend's account locked. A person's button always reads.
            if time.monotonic() - braked[0] < MODEL_PAUSE:
                known = await vault.status(rt)
                return {"connected": known.connected, "state": known.state,
                        "last_sync": known.last_sync, "changed": 0, "jobs": []}  # fmt: skip
            braked[0] = time.monotonic()
        found, jobs = await changes.synced(rt, s.user)
        return {"connected": found.status.connected, "state": found.status.state,
                "last_sync": found.status.last_sync, "changed": len(found.changed),
                "jobs": jobs}  # fmt: skip
