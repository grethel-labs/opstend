"""Subscription credentials in OpenBao (docs/design-subscriptions.md).

An entry belongs to the household (`subscriptions/household/<service>`) or to one
Directory person (`subscriptions/people/<person>/<service>`), below OpsTend's KV mount,
with the service's fields as keys. Only OpsTend reads there: no node's policy reaches
it (`secretstore.CLOSED_AREAS`). OpsTend keeps a record per entry in its state - holder,
service, the names of the fields filled, who changed it when - never a value. In the
demo the values live in memory.
"""

from __future__ import annotations

import asyncio
import time
import weakref
from typing import TYPE_CHECKING, Any

from opstend import openbao, secretstore
from opstend.ai_keys import PERSON
from opstend.i18n import tr
from opstend.subscriptions import services

if TYPE_CHECKING:
    from opstend.runtime import Runtime

AREA = "subscriptions/"  # below OpsTend's KV mount; closed to nodes
HOUSEHOLD = "household"
ENTRY = "subscription_entry"  # store: one record per entry, never a value
LONGEST = 4096  # characters of one value
TARGET = "subscription/{holder}/{service}"

_demo: weakref.WeakKeyDictionary[Any, dict[str, dict[str, str]]] = weakref.WeakKeyDictionary()


def person_of(holder: str) -> str | None:
    """The person a holder names, None for the household; ValueError for anything else."""
    if holder == HOUSEHOLD:
        return None
    name = holder.removeprefix("person:")
    if name == holder or not PERSON.fullmatch(name):
        raise ValueError(
            tr("Credentials belong to the household or to a person from the Directory.")
        )
    return name


def path(holder: str, service: str) -> str:
    """Where an entry lies, below OpsTend's KV mount."""
    if not services.ID.fullmatch(service):
        raise ValueError(tr("There is no service {service}.", service=service))
    person = person_of(holder)
    return f"{AREA}household/{service}" if person is None else f"{AREA}people/{person}/{service}"


def _id(holder: str, service: str) -> str:
    return f"{holder}:{service}"


def service_of(rt: Runtime, sid: str) -> services.Service:
    found = services.known(rt.store).get(sid)
    if found is None:
        raise ValueError(tr("There is no service {service}.", service=sid))
    return found


def _client(rt: Runtime) -> openbao.Client | None:
    settings = secretstore.load(rt)
    bao = secretstore.client(rt, settings)
    return bao if bao is not None and settings.active else None


def entries(rt: Runtime, holder: str | None = None) -> list[dict[str, Any]]:
    """The records of the entries (of one holder): which fields are filled, by whom,
    when. Never a value."""
    found = [d for d in rt.store.list(ENTRY) if holder is None or d.get("holder") == holder]
    return sorted(found, key=lambda d: (d.get("service", ""), d.get("holder", "")))


async def read(rt: Runtime, holder: str, service: str) -> dict[str, str] | None:
    """The fields of an entry, None when there is none or OpenBao is not set up.
    Raises openbao.Unavailable when OpenBao is sealed or cannot be reached."""
    where = path(holder, service)
    if rt.demo:
        held = _demo.get(rt, {}).get(where)
        if held is None:
            # What the demo starts with has a record and no value: it shows a stand-in.
            record = rt.store.get(ENTRY, _id(holder, service))
            return {f: "demo-value" for f in record.get("fields", [])} if record else None
        return dict(held)
    bao = _client(rt)
    if bao is None:
        return None
    try:
        return (await asyncio.to_thread(bao.fields, where))[0]
    except KeyError:
        return None


async def put(
    rt: Runtime, holder: str, service: str, fields: dict[str, Any], user: str
) -> dict[str, Any]:
    """Set fields of an entry; the fields not named stay. Answers the record."""
    where = path(holder, service)
    known = service_of(rt, service)
    if not fields:
        raise ValueError(tr("Give at least one field."))
    for name, value in fields.items():
        if name not in known.fields:
            raise ValueError(tr("{service} has no field {field}.", service=known.name, field=name))
        if not isinstance(value, str) or not value or len(value) > LONGEST:
            raise ValueError(tr("A value is not empty and has at most 4096 characters."))
    if rt.demo:
        held = _demo.setdefault(rt, {}).setdefault(where, {})
        held.update(fields)
        filled = set(held)
    else:
        bao = _client(rt)
        if bao is None:
            raise openbao.Unavailable(
                tr("OpenBao is not set up. Set it up under Settings, Secrets.")
            )
        client = bao

        def write() -> set[str]:
            try:
                data, version = client.fields(where)
            except KeyError:
                data, version = {}, 0
            data = {**data, **fields}
            client.write_fields(where, data, cas=version)
            return {k for k, v in data.items() if v}

        filled = await asyncio.to_thread(write)
    doc = {
        "id": _id(holder, service), "holder": holder, "service": service,
        "fields": sorted(filled & set(known.fields)), "by": user, "at": time.time(),
    }  # fmt: skip
    await rt.write({"op": "put", "kind": ENTRY, "id": doc["id"], "data": doc})
    rt.audit.record(user, "subscription.put", TARGET.format(holder=holder, service=service),
                    detail={"fields": sorted(fields)})  # fmt: skip
    return doc


async def remove(rt: Runtime, holder: str, service: str, user: str) -> bool:
    """Delete an entry with every version of it; False when there was none."""
    where = path(holder, service)
    had = rt.store.get(ENTRY, _id(holder, service)) is not None
    if rt.demo:
        had = _demo.get(rt, {}).pop(where, None) is not None or had
    else:
        bao = _client(rt)
        if bao is None:
            raise openbao.Unavailable(
                tr("OpenBao is not set up. Set it up under Settings, Secrets.")
            )
        client = bao

        def delete() -> bool:
            there = client.exists(where)
            client.delete(where)
            return there

        had = await asyncio.to_thread(delete) or had
    if not had:
        return False
    await rt.write({"op": "delete", "kind": ENTRY, "id": _id(holder, service)})
    rt.audit.record(user, "subscription.remove", TARGET.format(holder=holder, service=service))
    return True
