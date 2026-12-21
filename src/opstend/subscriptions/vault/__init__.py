"""The password manager as a source of subscription credentials
(docs/design-subscriptions.md). What the lookup and the API use."""

from __future__ import annotations

from typing import TYPE_CHECKING

from opstend.subscriptions.services import Service
from opstend.subscriptions.vault import matching, setup, snapshot
from opstend.subscriptions.vault.errors import VaultUnavailable
from opstend.subscriptions.vault.snapshot import SyncResult, VaultStatus

if TYPE_CHECKING:
    from opstend.runtime import Runtime

__all__ = [
    "Source",
    "SyncResult",
    "VaultStatus",
    "VaultUnavailable",
    "find",
    "status",
    "sync",
    "vault_source",
]


async def find(rt: Runtime, holder: str, service: Service) -> dict[str, str] | None:
    """The fields of the one entry for the service in the holder's collection ("household"
    or "person:<name>"), or None when the collection has none, several, or is not there
    once. Raises `VaultUnavailable` when OpsTend cannot know, ValueError for a holder
    that is neither."""
    collection = snapshot.collection_of(holder)
    found = await snapshot.current(rt)
    those = found.entries.get((collection, service.id), [])
    if len(those) != 1:
        return None
    return matching.values(those[0], service) or None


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
