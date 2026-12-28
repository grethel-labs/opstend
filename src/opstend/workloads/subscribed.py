"""Subscription credentials an application uses (docs/design-subscriptions.md, "From the
lookup to the application").

A setting with the adapter key `subscription` takes its value from an entry of the
household or of one person, found by `subscriptions.lookup`. The application binds each
service it uses to a holder (`Workload.subscriptions`: service -> "household",
"person:<name>" or "typed"). The value is looked up at installation and when the
binding changes, then stored like every secret of the application, marked with its
source; a start, a move or an update only uses what is stored. A setting that is not
required is filled when the entry has its field, and taken out again when an entry that
can be read no longer has it. When the source changes
later, `follow` makes one ordinary job; an entry that is gone changes nothing.

No value leaves this module except into the application's own stored secrets.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import secrets as secrets_module
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from opstend import i18n
from opstend.ai_keys import person_of as directory_name
from opstend.deploy.spec import EnvVar
from opstend.i18n import tr
from opstend.subscriptions import lookup, store
from opstend.workloads import agreements, holdback, redefine
from opstend.workloads.catalog import Adapter, Setting, SettingType, sealed, written_to_a_file
from opstend.workloads.models import Environment, Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.core.store import Store
    from opstend.runtime import Runtime

log = logging.getLogger(__name__)
TYPED = "typed"  # the binding of a value a person types instead
# A node that knows `Workload.subscriptions`: an older one would drop it when it writes
# the application.
BINDING_FEATURE = "workload-subscriptions"
# A node that knows that the household's user name is a secret too: only when every node
# does, the names earlier versions stored in the clear move (`seal_names`).
HIDDEN_NAMES_FEATURE = "workload-hidden-names"
HIDDEN = "[secret]"


def bound(adapter: Adapter) -> dict[str, list[Setting]]:
    """The settings of each service the adapter takes from a subscription."""
    out: dict[str, list[Setting]] = {}
    for setting in adapter.settings:
        if setting.subscription is not None:
            out.setdefault(setting.subscription.service, []).append(setting)
    return out


def people(rt: Runtime) -> set[str]:
    """The Directory names of the fleet's accounts (`ai_keys.person_of`)."""
    names = {directory_name(doc) for doc in rt.store.list("user")}
    if rt.demo:
        names.add("demo")  # the demo's own account (`api.subscriptions_api.person_of`)
    return {n for n in names if n}


@dataclass(frozen=True)
class Binder:
    """Who asks to bind: an administrator, and the caller's own Directory name, if any."""

    admin: bool
    person: str | None


def check(
    rt: Runtime,
    adapter: Adapter,
    chosen: Mapping[str, str],
    who: Binder,
    before: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """`chosen` if every service is one the adapter uses and every holder exists:
    "typed", the household or a person in the Directory. ValueError says what is wrong.

    A person's entry is bound only by an administrator or by that person: PermissionError
    otherwise, before anything is read. `before` is the application's binding so far; a
    binding it has already is no new one."""
    uses = bound(adapter)
    for service, holder in chosen.items():
        if holder in (TYPED, store.HOUSEHOLD) or (before or {}).get(service) == holder:
            continue
        person = store.person_of(holder)
        if person is not None and not who.admin and person != who.person:
            raise PermissionError(
                tr(
                    "Only an administrator or {person} can let an application use {person}'s "
                    "entry.",
                    person=person,
                )
            )
    for service, holder in chosen.items():
        if service not in uses:
            raise ValueError(tr("This application takes nothing from {service}.", service=service))
        if holder == TYPED or (before or {}).get(service) == holder:
            continue  # one it has already stays, also of a person who left the Directory
        person = store.person_of(holder)
        if person is not None and person not in people(rt):
            raise ValueError(tr("{person} is not in the Directory.", person=person))
        for setting in uses[service] if person is not None else []:
            if setting.type != SettingType.SECRET and written_to_a_file(adapter, setting):
                raise ValueError(
                    tr("{setting} goes into a configuration file that everyone who may see the "
                       "application can read, so it cannot come from a person's entry. Use the "
                       "household's entry or type it instead.", setting=setting.label)
                )  # fmt: skip
    return dict(chosen)


def stand_ins(adapter: Adapter, chosen: Mapping[str, str]) -> dict[str, str]:
    """For a preview, which reads no entry: a stand-in for each plain setting that takes its
    value from one, so that a required one is not said to be missing."""
    return {
        s.name: f"preview-{s.name}"
        for s in sealed(adapter, chosen).settings
        if s.type != SettingType.SECRET and s.subscription is not None
        and chosen.get(s.subscription.service, TYPED) != TYPED
    }  # fmt: skip


def typed_although_bound(
    adapter: Adapter, binding: Mapping[str, str], names: list[str]
) -> list[str]:
    """The names among `names` whose value comes from a subscription, not from a person."""
    by_name = {s.name: s for s in adapter.settings}
    out = []
    for name in names:
        setting = by_name.get(name)
        if setting is not None and setting.subscription is not None:
            if binding.get(setting.subscription.service, TYPED) != TYPED:
                out.append(name)
    return out


@dataclass
class Taken:
    """Values found for the settings of an application, by setting name."""

    plain: dict[str, str] = field(default_factory=dict)
    secrets: dict[str, str] = field(default_factory=dict, repr=False)
    # Per setting: {service, field, holder, found_in}, kept with the stored secret.
    sources: dict[str, dict[str, str]] = field(default_factory=dict)
    # Per service whose values `follow` takes over: {holder, found_in}. A job made of them
    # is approved against the state of these entries (`source_facts`).
    followed: dict[str, dict[str, str]] = field(default_factory=dict)
    # Per followed service: the state of its entry, short (`tried`); never a value.
    seen: dict[str, str] = field(default_factory=dict)
    # Optional settings the application holds a value for that its entry no longer has.
    removed: list[str] = field(default_factory=list)
    # Per name in `removed`: (service, the setting's label), for the job's sentences.
    gone: dict[str, tuple[str, str]] = field(default_factory=dict)


async def _find(
    rt: Runtime, service: str, holder: str, settings: list[Setting]
) -> lookup.Found | None:
    """The entry for the settings of one service: it must have the fields of the required
    ones; those of the others come along when it has them. With no required setting
    every field counts."""
    fields = {s.subscription.field: s.required for s in settings if s.subscription}
    need = [f for f, required in fields.items() if required] or list(fields)
    also = [f for f in fields if f not in need]
    if also:
        return await lookup.resolve(rt, service, holder, need, also)
    return await lookup.resolve(rt, service, holder, need)


def _not_agreed(holder: str) -> str:
    return tr(
        "{person} has not agreed that this application uses their entry.",
        person=holder.removeprefix("person:"),
    )


def _holds(w: Workload, setting: Setting) -> bool:
    return bool(_held_id(w, setting)) or setting.name in w.settings


def dropped(adapter: Adapter, w: Workload, chosen: Mapping[str, str], taken: Taken) -> list[str]:
    """The optional settings of the services bound anew whose value the new entry does not
    have: what the application holds for them came from elsewhere and is taken out."""
    return [
        s.name
        for service, settings in bound(sealed(adapter, chosen, w.secrets)).items()
        if chosen.get(service, TYPED) != TYPED
        for s in settings
        if not s.required and s.name not in {*taken.plain, *taken.secrets} and _holds(w, s)
    ]


async def take(rt: Runtime, adapter: Adapter, chosen: Mapping[str, str], application: str) -> Taken:
    """The values of every service bound to a holder, from the lookup. ValueError when
    nothing is stored for one; `lookup.SourceUnavailable` when a place cannot be read.
    The user name of a person's entry is among the secrets (`catalog.sealed`)."""
    out = Taken()
    uses = bound(sealed(adapter, chosen))
    for service, holder in chosen.items():
        if holder == TYPED:
            continue
        settings = uses[service]
        if not agreements.allowed(rt.store, application, adapter.id, service, holder):
            raise agreements.Waiting(_not_agreed(holder))
        try:
            found = await _find(rt, service, holder, settings)
        except lookup.UnreadableKey as exc:
            raise ValueError(str(exc)) from exc
        if found is None:
            raise ValueError(
                tr(
                    "Nothing is stored for {service} ({holder}). Add it under Subscriptions "
                    "or type the value instead.",
                    service=store.service_of(rt, service).name,
                    holder=holder,
                )
            )
        for setting in settings:
            if setting.subscription is None:  # `bound` chose only settings with one
                continue
            value = found.fields.get(setting.subscription.field)
            if value is None:
                continue  # optional, and the entry has none
            if setting.type == SettingType.SECRET:
                out.secrets[setting.name] = value
                out.sources[setting.name] = {
                    "service": service,
                    "field": setting.subscription.field,
                    "holder": holder,
                    "found_in": found.found_in,
                }
            else:
                out.plain[setting.name] = value
    return out


def _held_id(w: Workload, setting: Setting) -> str | None:
    return next((w.secrets[n] for n in setting.held_as() if n in w.secrets), None)


def in_the_clear(w: Workload, adapter: Adapter) -> dict[str, str]:
    """The user names of subscriptions' entries an earlier version of OpsTend stored as
    plain settings, by setting name (`seal_names` moves them among the secrets)."""
    return {
        s.name: str(w.settings[s.name])
        for s in sealed(adapter, w.subscriptions, w.secrets).settings
        if s.type == SettingType.SECRET and s.subscription is not None and s.name in w.settings
    }


async def _seal(
    vault: Any,
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    w: Workload,
    name: str,
    secret_id: str,
    value: str,
    source: dict[str, str] | None = None,
) -> None:
    """Store `value` as a secret of the application."""
    doc = await asyncio.to_thread(
        vault.seal, secret_id, value, label=f"{w.name}: {name}", owner=f"workload/{w.id}"
    )
    if source:
        doc["source"] = source
    await write({"op": "put", "kind": "secret", "id": secret_id, "data": doc})


def _in_the_way(rt: Runtime, workload_id: str) -> tuple[bool, list[str]]:
    """Whether a job of the application keeps its record as it is: it was approved, or will
    be, against it, and may write it. Not one that only is an offer of OpsTend's own which
    it proposes now and so makes again once withdrawn: those are named instead."""
    from opstend.core.jobs import JobState

    offers = []
    for job in rt.engine.list(open_only=True):
        if job.target != f"workload/{workload_id}" and not any(
            step.params.get("workload") == workload_id for step in job.steps
        ):
            continue
        key = job.idempotency_key or ""
        if (
            job.state != JobState.AWAITING_APPROVAL
            or job.requested_by != "system"
            or key.startswith(FOLLOWED)  # made by a subscription's change, not offered again
            or key not in rt.reconciler.offered
        ):
            return True, []
        offers.append(job.id)
    return False, offers


def _moved(w: Workload, adapter: Adapter, secret_ids: Mapping[str, str]) -> Workload:
    """`w` with these settings held as the secrets named, and nothing else different."""
    out = w.model_copy(deep=True)
    for setting in adapter.settings:
        secret_id = secret_ids.get(setting.name)
        if secret_id is None:
            continue
        out.settings.pop(setting.name, None)
        for held in setting.held_as():
            out.secrets[held] = secret_id
        for target in setting.targets():
            for service in out.services:
                if target.service in (None, service.name):
                    service.env = [
                        EnvVar(name=e.name, secret=True, required=True)
                        if e.name == target.env
                        else e
                        for e in service.env
                    ]
    return Workload.model_validate(out.model_dump())


async def seal_names(rt: Runtime) -> None:
    """Move the account names applications hold in the clear among their secrets (#888).
    The application is given the same value and nothing restarts: only the record changes,
    in one write, once the secret is stored. Left for a later round: while a node does not
    know this, while the secret cannot be stored (OpenBao away), and while a job of the
    application runs, is approved or was prepared by a person. An offer of OpsTend's own
    that waits for approval is withdrawn first; the reconciler makes it again."""
    if holdback.old_nodes(rt, HIDDEN_NAMES_FEATURE):
        return
    for doc in rt.store.list("workload"):
        if not doc.get("settings") or not doc.get("subscriptions"):
            continue
        w = Workload.model_validate(doc)
        adapter = redefine.definition(w, rt.adapters().get(w.adapter or ""))
        if w.state == WorkloadState.REMOVED or adapter is None:
            continue
        clear = in_the_clear(w, adapter)
        if not clear or _in_the_way(rt, w.id)[0]:
            continue
        by_name = {s.name: s for s in adapter.settings}
        secret_ids = {name: f"{w.id}-{name}-account" for name in clear}
        try:
            for name, value in clear.items():
                found = by_name[name].subscription
                if found is None:  # `in_the_clear` chose only settings with one
                    continue
                service = found.service
                where = next(
                    (
                        mark["found_in"]
                        for other in adapter.settings
                        if other.subscription is not None and other.subscription.service == service
                        and (mark := _source_of(rt, w, other))
                    ),
                    None,
                )  # fmt: skip
                holder = w.subscriptions.get(service, TYPED)
                source = None
                if where and holder != TYPED:
                    source = {"service": service, "field": found.field, "holder": holder,
                              "found_in": str(where)}  # fmt: skip
                await _seal(rt.vault, rt.write, w, name, secret_ids[name], value, source)
        except Exception as exc:  # tried again with the next round
            if rt.names_held_back.get(w.id) != str(exc):
                rt.names_held_back[w.id] = i18n.said(exc)
                log.warning("the account names of %s stay in the clear for now: %s", w.id, exc)
            continue
        rt.names_held_back.pop(w.id, None)
        now = rt.store.get("workload", w.id)
        blocked, offers = _in_the_way(rt, w.id)
        if now != doc or blocked:
            continue  # changed meanwhile: looked at again with the next round
        for job_id in offers:  # the reconciler offers it again, against the new record
            # Looked at right before: one approved meanwhile is not withdrawn.
            if job_id not in _in_the_way(rt, w.id)[1]:
                break
            await rt.engine.withdraw(
                job_id,
                tr("The account name of {application} is now kept as a secret. This offer is "
                   "made again.", application=w.name),
            )  # fmt: skip
        # Withdrawing waits: looked at once more, with nothing awaited before the write.
        blocked, left = _in_the_way(rt, w.id)
        if blocked or left or rt.store.get("workload", w.id) != doc:
            continue
        moved = _moved(w, adapter, secret_ids)
        await rt.write(
            {"op": "put", "kind": "workload", "id": w.id, "data": moved.model_dump(mode="json")}
        )


async def seal_waiting(
    vault: Any,
    write: Callable[[dict[str, Any]], Awaitable[Any]],
    w: Workload,
    adapter: Adapter,
    params: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """The settings and secrets of a `workload.configure` step as they are carried out. A
    job prepared by an earlier version of OpsTend may hold an account name as a plain
    setting: it is stored as the secret it is. The job itself stays as it was approved."""
    binding = {**w.subscriptions, **params.get("subscriptions", {})}
    settings, secrets = dict(params["settings"]), dict(params["secrets"])
    hidden = {
        s.name
        for s in sealed(adapter, binding, w.secrets).settings
        if s.type == SettingType.SECRET and s.subscription is not None
    }
    for name in sorted(hidden & settings.keys()):
        if settings[name] in (None, ""):
            continue  # taken out
        value = str(settings.pop(name))
        if name not in secrets:
            secrets[name] = f"{w.id}-{name}-{secrets_module.token_hex(4)}"
            await _seal(vault, write, w, name, secrets[name], value)
    return settings, secrets


def shower(rt: Runtime) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """How jobs are shown in one request: an account name that a `workload.configure` step
    of an earlier version of OpsTend holds as a plain setting is hidden. The stored job
    stays as it is. A long list costs one look at each application, and at the catalog."""
    catalog = functools.cache(rt.adapters)
    seen: dict[tuple[str, str], set[str] | None] = {}

    def names(params: Mapping[str, Any]) -> set[str] | None:
        chosen = params.get("subscriptions") or {}
        key = (str(params.get("workload")), json.dumps(chosen, sort_keys=True))
        if key not in seen:
            seen[key] = _names_among(rt, key[0], chosen, catalog)
        return seen[key]

    def shown(job: dict[str, Any]) -> dict[str, Any]:
        for step in job.get("steps") or []:
            params = step.get("params") or {}
            settings = params.get("settings")
            if step.get("action") != "workload.configure" or not settings:
                continue
            hidden = names(params)
            if hidden is None:  # nothing says what they are: all of a job with subscriptions
                of_one = any(params.get(k) for k in ("sources", "subscriptions", "seen"))
                hidden = set(settings) if of_one else set()
            params["settings"] = {
                k: HIDDEN if k in hidden and v not in (None, "") else v for k, v in settings.items()
            }
        return job

    return shown


def _names_among(
    rt: Runtime,
    workload_id: str,
    chosen: Mapping[str, str],
    catalog: Callable[[], Mapping[str, Adapter]],
) -> set[str] | None:
    """Which settings of an application are account names of a subscription; None when
    nothing says any more what its settings are."""
    doc = rt.store.get("workload", workload_id)
    if doc is None:
        return None
    w = Workload.model_validate(doc)
    binding = {**w.subscriptions, **chosen}
    bound_now = w.model_copy(update={"subscriptions": binding})
    adapter = redefine.definition(
        bound_now, None if w.definition else catalog().get(w.adapter or "")
    )
    if adapter is None:
        return None
    return {
        s.name
        for s in adapter.settings
        if s.type == SettingType.SECRET and s.subscription is not None
    }


async def own_names(rt: Runtime, w: Workload, adapter: Adapter, person: str) -> dict[str, str]:
    """The user names `person` sees on the application's tab: those of their own entry.
    One that cannot be read now is left out."""
    out = in_the_clear(w, adapter)
    for setting in sealed(adapter, w.subscriptions, w.secrets).settings:
        found = setting.subscription
        if found is None or found.field != "username":
            continue
        if w.subscriptions.get(found.service) != f"person:{person}":
            out.pop(setting.name, None)
        elif setting.name not in out and (held := _held_id(w, setting)):
            try:
                out[setting.name] = await asyncio.to_thread(rt.vault.reveal, held)
            except Exception:  # noqa: S112 - sealed or away: the tab shows it as set
                continue
    return out


def bindings_said(rt: Runtime, application: str, chosen: Mapping[str, str]) -> list[str]:
    """Whose entry goes into which application, a sentence per service, for whoever decides
    about the job and for the button of Zorec."""
    out = []
    for service, holder in sorted(chosen.items()):
        name = store.service_of(rt, service).name
        person = None if holder == TYPED else store.person_of(holder)
        if person is not None:
            out.append(tr("{application} gets {service} from {person}'s entry.",
                          application=application, service=name, person=person))  # fmt: skip
        elif holder == store.HOUSEHOLD:
            out.append(tr("{application} gets {service} from the household's entry.",
                          application=application, service=name))  # fmt: skip
        else:
            out.append(tr("{application} keeps the value for {service} that a person typed.",
                          application=application, service=name))  # fmt: skip
    return out


def said(rt: Runtime, taken: Taken) -> list[str]:
    """Where the values a job takes over come from, a sentence per service: the entry that
    changed need not be the one the lookup finds now."""
    out = []
    for service, where in sorted(taken.followed.items()):
        name = store.service_of(rt, service).name
        place, _, whose = where["found_in"].partition("-")
        person = store.person_of(where["holder"]) if whose == "person" else None
        if place == "vault" and person is not None:
            out.append(tr("The new value for {service} comes from the password manager, "
                          "{person}'s entry.", service=name, person=person))  # fmt: skip
        elif place == "vault":
            out.append(tr("The new value for {service} comes from the password manager, "
                          "the household's entry.", service=name))  # fmt: skip
        elif person is not None:
            out.append(tr("The new value for {service} comes from OpenBao, {person}'s entry.",
                          service=name, person=person))  # fmt: skip
        else:
            out.append(tr("The new value for {service} comes from OpenBao, the household's "
                          "entry.", service=name))  # fmt: skip
    for service, label in sorted(taken.gone.values()):
        name = store.service_of(rt, service).name
        out.append(tr("The entry for {service} no longer holds {label}, so the application "
                      "no longer gets it.", service=name, label=label))  # fmt: skip
    return out


async def _outdated(rt: Runtime, w: Workload, setting: Setting, found: lookup.Found) -> bool:
    """Whether the application holds something else for `setting` than the entry found:
    another value, or one the entry no longer has."""
    if setting.subscription is None:
        return False
    value = found.fields.get(setting.subscription.field)
    if value is None:
        return _holds(w, setting)
    return await _differs(rt, w, setting, value)


async def _differs(rt: Runtime, w: Workload, setting: Setting, value: str) -> bool:
    """Whether the application holds another value for `setting` (compared here, in
    memory; neither value leaves this function)."""
    if setting.type != SettingType.SECRET or setting.name in w.settings:  # `in_the_clear`
        return str(w.settings.get(setting.name, "")) != value
    held = _held_id(w, setting)
    if not held or rt.store.get("secret", held) is None:
        return True
    return bool(await asyncio.to_thread(rt.vault.reveal, held) != value)


def _source_of(rt: Runtime, w: Workload, setting: Setting) -> dict[str, Any] | None:
    held = _held_id(w, setting)
    doc = rt.store.get("secret", held) if held else None
    source = (doc or {}).get("source")
    return source if isinstance(source, dict) else None


async def state(rt: Runtime, w: Workload, adapter: Adapter) -> dict[str, dict[str, Any]]:
    """Per service: where the lookup finds it now (`found_in` of the contract) and a
    sentence when the application should know more ("the source has changed", "source
    gone", or what the lookup waits for). Never a value."""
    out: dict[str, dict[str, Any]] = {}
    for service, settings in bound(adapter).items():
        note: str | None
        holder = w.subscriptions.get(service, TYPED)
        if holder == TYPED:
            out[service] = {"bound_to": TYPED, "found_in": TYPED, "state": None, "note": None}
            continue
        marks = [m for s in settings if (m := _source_of(rt, w, s))]
        held_in = str(marks[0]["found_in"]) if marks else "nowhere"
        holds = any(_holds(w, s) for s in settings)
        if not agreements.allowed(rt.store, w.id, adapter.id, service, holder):
            out[service] = {"bound_to": holder, "found_in": held_in, "state": "waits",
                            "note": _not_agreed(holder)}  # fmt: skip
            continue
        try:
            found = await _find(rt, service, holder, settings)
        except lookup.UnreadableKey as exc:
            out[service] = {"bound_to": holder, "found_in": held_in, "state": "unreadable",
                            "note": str(exc)}  # fmt: skip
            continue
        except lookup.CollectionLost as exc:
            note = tr("OpsTend can no longer see the collection {collection} in the password "
                      "manager; the application keeps the value it has.",
                      collection=exc.collection)  # fmt: skip
            out[service] = {"bound_to": holder, "found_in": held_in, "state": "unreadable",
                            "note": note}  # fmt: skip
            continue
        except lookup.SourceUnavailable as exc:
            waits = "waits" if exc.source == "openbao" else "unreadable"
            if exc.source == "openbao":
                note = tr("Waits for OpenBao; the application keeps the value it has.")
            else:
                note = (
                    tr(
                        "OpsTend reads nothing from the password manager until its set-up is "
                        "put in order; the application keeps the value it has. An "
                        "administrator sees under Subscriptions what is missing."
                    )
                    if exc.needs_you
                    else tr(
                        "The password manager cannot be read now; the application keeps the "
                        "value it has."
                    )
                )
            out[service] = {"bound_to": holder, "found_in": held_in, "state": waits, "note": note}
            continue
        if found is None:
            out[service] = {
                "bound_to": holder,
                "found_in": "gone" if holds else "nowhere",
                "state": "gone" if holds else None,
                "note": tr("Source gone: the entry is no longer there; the application keeps "
                           "its value.") if holds else None,
            }  # fmt: skip
            continue
        changed = False
        for setting in settings:
            if setting.subscription is None:  # `bound` chose only settings with one
                continue
            if await _outdated(rt, w, setting, found):
                changed = True
                break
        note = None
        take = False  # whether a person may ask for the job: none waits
        if changed and w.environment == Environment.SANDBOX:
            note = tr("The entry has changed; a sandbox keeps the values it was made with.")
        elif changed and waits_for_a_job(rt, w.id):
            note = tr("The entry has changed; a job takes the new value over once it is approved.")
        elif changed:
            take = True
            note = _old_value(rt, w.id, service)
        out[service] = {
            "bound_to": holder,
            "found_in": found.found_in,
            "state": "changed" if changed else None,
            "note": note,
            "take": take,
        }
    return out


async def follow(rt: Runtime, w: Workload, adapter: Adapter) -> Taken | None:
    """The values to take over because the source changed, or None when nothing differs
    or the entries are gone (the application keeps its value). `lookup.SourceUnavailable`
    when a place of the lookup cannot be read: then nothing is known."""
    out = Taken()
    for service, settings in bound(adapter).items():
        holder = w.subscriptions.get(service, TYPED)
        if holder == TYPED:
            continue
        if not agreements.allowed(rt.store, w.id, adapter.id, service, holder):
            continue  # not agreed: nothing is read, and the application keeps its value
        found = await _find(rt, service, holder, settings)
        if found is None:
            continue  # source gone: nothing changes
        # Only what differs: the job's title and preview name no value that stays.
        clear = in_the_clear(w, adapter)  # these move among the secrets with any change
        outdated = [s for s in settings if await _outdated(rt, w, s, found)]
        if not outdated:
            continue
        out.followed[service] = {"holder": holder, "found_in": found.found_in}
        out.seen[service] = _seen(rt.store, service, out.followed[service])
        for setting in [s for s in settings if s in outdated or s.name in clear]:
            if setting.subscription is None:  # `bound` chose only settings with one
                continue
            value = found.fields.get(setting.subscription.field)
            if value is None:
                if _holds(w, setting):
                    out.removed.append(setting.name)
                    out.gone[setting.name] = (service, setting.label)
            elif setting.type == SettingType.SECRET:
                out.secrets[setting.name] = value
                out.sources[setting.name] = {
                    "service": service,
                    "field": setting.subscription.field,
                    "holder": holder,
                    "found_in": found.found_in,
                }
            elif str(w.settings.get(setting.name, "")) != value:
                out.plain[setting.name] = value
    return out if (out.plain or out.secrets or out.removed) else None


def source_facts(db: Store, followed: Mapping[str, Any]) -> list[Any]:
    """What a job of `follow` was made from, as the store notes it (never a value): per
    service the password manager's connection and its record of the entry, or OpenBao's
    record of it. Part of the job's fingerprint: once the password manager is
    disconnected, or the entry is gone or changed again, its approval is refused."""
    from opstend.subscriptions import store as entries
    from opstend.subscriptions.vault import setup, snapshot

    out: list[Any] = []
    for service, where in sorted(followed.items()):
        holder, found_in = str(where.get("holder", "")), str(where.get("found_in", ""))
        place, _, whose = found_in.partition("-")
        owner = holder if whose == "person" else entries.HOUSEHOLD
        if place == "vault":
            connected = json.loads(db.meta(setup.META) or "{}").get("organisation_id")
            try:
                key = f"{snapshot.collection_of(owner)}/{service}"
            except ValueError:
                key = ""
            out.append([service, found_in, connected, db.get(snapshot.KIND, key)])
        else:
            out.append([service, found_in, db.get(entries.ENTRY, f"{owner}:{service}")])
    return out


FOLLOWED = "subscriptions:"  # `Job.idempotency_key` of the jobs `follow` makes, + workload id


def followed_key(workload_id: str) -> str:
    return f"{FOLLOWED}{workload_id}"


def _seen(db: Store, service: str, where: Mapping[str, str]) -> str:
    """The state of an entry a job was made from, short: a digest of `source_facts`, which
    holds the entry's revision marks (the password manager's ids and revision dates, or
    OpenBao's record of who set which field when) and no value, so none can be guessed
    from it."""
    facts = json.dumps(source_facts(db, {service: where}), sort_keys=True, default=str)
    return hashlib.sha256(facts.encode()).hexdigest()[:16]


def tried(rt: Runtime, workload_id: str, seen: Mapping[str, str]) -> bool:
    """Whether every entry in `seen` (`Taken.seen`), as it is now, already had its job and that ended
    without taking the value over (refused, withdrawn, failed, taken back). Then it is not
    made again by itself; the tab offers it."""
    from opstend.core.jobs import TERMINAL, JobState

    ended: set[tuple[str, str]] = set()
    refused: set[str] = set()  # of a job made before "seen" was noted
    for job in rt.engine.list():
        if job.idempotency_key != followed_key(workload_id):
            continue
        if job.state not in TERMINAL or job.state == JobState.SUCCEEDED:
            continue
        for step in job.steps:
            noted = step.params.get("seen")
            if noted is not None:
                ended.update((service, str(state)) for service, state in noted.items())
            elif job.state == JobState.REJECTED:
                refused.update(step.params.get("sources") or {})
    return all((service, state) in ended or service in refused for service, state in seen.items())


def _last_ended(rt: Runtime, workload_id: str, service: str) -> str | None:
    """How the newest job of `follow` for the application's `service` ended."""
    key = followed_key(workload_id)
    jobs = [j for j in rt.engine.list() if j.idempotency_key == key
            and any(service in (s.params.get("sources") or {}) for s in j.steps)]  # fmt: skip
    return str(max(jobs, key=lambda j: j.created_at).state) if jobs else None


def _old_value(rt: Runtime, workload_id: str, service: str) -> str:
    """What the tab says of a changed entry no job waits for: what really happened."""
    ended = _last_ended(rt, workload_id, service)
    if ended == "rejected":
        return tr("The entry has changed; its job was refused, so the application still has "
                  "the old value.")  # fmt: skip
    if ended in ("failed", "rolled_back"):
        return tr("The entry has changed; the job for it did not succeed, so the application "
                  "still has the old value.")  # fmt: skip
    return tr("The entry has changed; the application still has the old value.")


def waits_for_a_job(rt: Runtime, workload_id: str) -> bool:
    """Whether a job of `follow` for the application has not ended."""
    key = followed_key(workload_id)
    return any(j.idempotency_key == key for j in rt.engine.list(open_only=True))


async def left_behind(rt: Runtime, job: Any) -> None:
    """The secrets stored for a change of settings (`workload.configure`) that ended
    without them: rejected, withdrawn, taken back or failed. Removed, unless the
    application uses them (a change that failed after the switch may keep them) or another
    job that is still open names them. Made for a job of `follow` or by a person on the
    tab alike. A failed change is never run again (`jobs.TRIALS`): a new job stores its
    own."""
    from opstend.core.jobs import TERMINAL, JobState

    ended = (JobState.REJECTED, JobState.CANCELLED, JobState.ROLLED_BACK, JobState.FAILED)
    if job.state not in ended:
        return
    named = {
        (str(step.params.get("workload", "")), str(secret_id))
        for step in job.steps
        if step.action == "workload.configure"
        for secret_id in (step.params.get("secrets") or {}).values()
    }
    if not named:
        return
    still = {
        str(secret_id)
        for other in rt.engine.list()
        if other.id != job.id and other.state not in TERMINAL
        for step in other.steps
        for secret_id in (step.params.get("secrets") or {}).values()
    }
    for workload_id, secret_id in sorted(named):
        used = set(((rt.store.get("workload", workload_id) or {}).get("secrets") or {}).values())
        doc = rt.store.get("secret", secret_id)
        if doc is None or secret_id in used or secret_id in still:
            continue
        if doc.get("owner") != f"workload/{workload_id}":
            continue
        await rt.write({"op": "delete", "kind": "secret", "id": secret_id})
