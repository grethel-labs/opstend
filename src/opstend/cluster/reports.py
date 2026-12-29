"""What a node that only carries out may write: reports about its own machine.

A node at another site is the one most exposed to the outside. It asks the leader for
changes over the same path as everybody else, so the leader checks each of its
requests against the node that sent it. Everything not described here is refused:

* the inventory of its own machine (host, guests, bridges, available updates),
* the health of applications that run on its machine,
* that its machine gave up on the forwarders it carries for an application,
* having removed an old copy of an application that now runs elsewhere.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from opstend.cluster.remote import scoped
from opstend.core.models import Guest, Host, Service, Update
from opstend.core.store import Store
from opstend.selfmanage.workloads import service_id
from opstend.workloads.guest_reach import GIVEN_UP

# What one machine can plausibly report; more is a fault or an attempt to fill the store.
MAX_DOCS = 2000
MAX_TEXT = 4000


class Refused(ValueError):
    """The request is not a report this node may make."""


class _Bridge(BaseModel):
    host_id: str
    name: str
    ports: list[str] = []
    vlan_aware: bool = False
    address: str | None = None
    mac: str | None = None


MODELS: dict[str, type[BaseModel]] = {
    "host": Host,
    "guest": Guest,
    "bridge": _Bridge,
    "update": Update,
}


def check(store: Store, host_id: str | None, command: dict[str, Any]) -> None:
    """Raise `Refused` unless `command` is a report about the machine `host_id`."""
    if not host_id:
        raise Refused("this node has not reported its machine yet")
    handlers: dict[tuple[Any, Any], Callable[[Store, str, dict[str, Any]], None]] = {
        ("put", "service"): _service,
        ("delete", "service"): _service_gone,
        ("put", "workload"): _fenced,
        ("put", GIVEN_UP): _given_up,
        ("delete", GIVEN_UP): _given_up_gone,
    }
    op, kind = command.get("op"), command.get("kind")
    if op == "replace" and kind in MODELS:
        _inventory(host_id, str(kind), command)
    elif (op, kind) in handlers:
        handlers[(op, kind)](store, host_id, command)
    else:
        raise Refused(f"a node at another site may not {op} {kind or ''}".strip())


def _inventory(host_id: str, kind: str, command: dict[str, Any]) -> None:
    docs = command.get("docs")
    if command.get("scope") != [host_id] or command.get("keep") is not None:
        raise Refused("a node replaces the inventory of its own machine only")
    if not isinstance(docs, dict) or len(docs) > MAX_DOCS:
        raise Refused("this is not the inventory of one machine")
    for doc_id, doc in docs.items():
        try:
            found = MODELS[kind].model_validate(doc)
        except ValidationError as exc:
            raise Refused(f"a {kind} entry cannot be read") from exc
        if not scoped(str(doc_id), [host_id]):
            raise Refused(f"{doc_id} belongs to another machine")
        if kind == "bridge":
            consistent = doc_id == f"{host_id}/{doc['name']}" and doc["host_id"] == host_id
        else:
            consistent = getattr(found, "id", None) == doc_id
        if kind == "guest":
            consistent = consistent and doc.get("host_id") == host_id
        if kind == "update":
            consistent = consistent and scoped(str(doc.get("target", "")), [host_id])
        if not consistent:
            raise Refused(f"{doc_id} describes something on another machine")


def _runs_here(store: Store, workload_id: Any, host_id: str) -> bool:
    workload = store.get("workload", str(workload_id))
    return workload is not None and workload.get("host_id") == host_id


def _service(store: Store, host_id: str, command: dict[str, Any]) -> None:
    try:
        service = Service.model_validate(command.get("data"))
    except ValidationError as exc:
        raise Refused("the health report cannot be read") from exc
    if (
        command.get("id") != service.id
        or not service.workload_id
        or service.id != service_id(service.workload_id)
        or service.host_id != host_id
        or not _runs_here(store, service.workload_id, host_id)
        or (service.guest_id is not None and not scoped(service.guest_id, [host_id]))
        # Whether something is part of the core or reachable from outside is not its call.
        or service.core
        or service.exposed
        or service.spec is not None
        or service.endpoints
        or len(str(service.detail)) > MAX_TEXT
    ):
        raise Refused("a node reports the health of its own applications only")


def _service_gone(store: Store, host_id: str, command: dict[str, Any]) -> None:
    current = store.get("service", str(command.get("id")))
    if current is None or current.get("host_id") != host_id or not current.get("workload_id"):
        raise Refused("a node removes its own health reports only")


def _given_up(store: Store, host_id: str, command: dict[str, Any]) -> None:
    ident = command.get("id")
    workload = store.get("workload", str(ident)) or {}
    carrier = ((workload.get("guest") or {}).get("forwarded") or {}).get("host")
    if carrier != host_id or command.get("data") != {"id": ident, "host": host_id}:
        raise Refused("a node reports about forwarders it carries only")


def _given_up_gone(store: Store, host_id: str, command: dict[str, Any]) -> None:
    current = store.get(GIVEN_UP, str(command.get("id")))
    if current is None or current.get("host") != host_id:
        raise Refused("a node removes its own notes only")


def _fenced(store: Store, host_id: str, command: dict[str, Any]) -> None:
    current = store.get("workload", str(command.get("id")))
    data = command.get("data")
    if current is None or not isinstance(data, dict):
        raise Refused("there is no such application")
    waiting = current.get("abandoned_on", [])
    left = [h for h in waiting if h != host_id]
    if host_id not in waiting or data != {**current, "abandoned_on": left}:
        raise Refused("a node only reports that it removed its own old copy")
