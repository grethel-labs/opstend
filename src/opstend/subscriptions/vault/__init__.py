"""The password manager as a source of subscription credentials
(docs/design-subscriptions.md). What the lookup and the API use."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from opstend.subscriptions import services
from opstend.subscriptions.services import Service
from opstend.subscriptions.vault import matching, setup, snapshot
from opstend.subscriptions.vault.errors import CollectionLost, VaultUnavailable
from opstend.subscriptions.vault.snapshot import SyncResult, VaultStatus

if TYPE_CHECKING:
    from opstend.runtime import Runtime

__all__ = [
    "CollectionLost",
    "Holding",
    "Source",
    "SyncResult",
    "VaultStatus",
    "VaultUnavailable",
    "find",
    "holdings",
    "status",
    "sync",
    "vault_source",
]


async def find(rt: Runtime, holder: str, service: Service) -> dict[str, str] | None:
    """The fields of the one entry for the service in the holder's collection ("household"
    or "person:<name>"), or None when the collection has none, several, or is not there
    once. Raises `VaultUnavailable` when OpsTend cannot know (`CollectionLost` when the
    entry was there and its collection is now gone), ValueError for a holder that is
    neither."""
    collection = snapshot.collection_of(holder)
    found = await snapshot.current(rt)
    if (collection, service.id) in found.lost:
        raise CollectionLost(collection)
    those = found.entries.get((collection, service.id), [])
    if len(those) != 1:
        return None
    return matching.values(those[0], service) or None


@dataclass(frozen=True)
class Holding:
    """That there is an entry, and what of it is filled. Never a value."""

    fields: tuple[str, ...]  # names, sorted
    changed_at: str  # the entry's revision date


def holdings(rt: Runtime) -> dict[tuple[str, str], Holding]:
    """(holder, service id) of every entry `find` would answer, from what was read last;
    no run is started. Empty while nothing is connected or read, or the organisation
    lacks something."""
    found = snapshot.held(rt)
    if found is None or not found.complete or setup.connection(rt) is None:
        return {}
    known = services.known(rt.store)
    out = {}
    for (collection, service), those in found.entries.items():
        if len(those) == 1 and (values := matching.values(those[0], known[service])):
            key = snapshot.holder_of(collection), service
            out[key] = Holding(tuple(sorted(values)), those[0].revision)
    return out


class Source:
    """The lookup's `VaultSource`."""

    async def find(self, rt: Runtime, holder: str, service: Service) -> dict[str, str] | None:
        return await find(rt, holder, service)


def vault_source(rt: Runtime) -> Source | None:
    """None while no password manager is connected: the lookup then skips it."""
    return Source() if setup.connection(rt) is not None else None


async def status(rt: Runtime) -> VaultStatus:
    return snapshot.status(rt)


async def sync(rt: Runtime) -> SyncResult:
    return await snapshot.sync(rt)
