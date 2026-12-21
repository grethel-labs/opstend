"""Subscription credentials of the demo (page Subscriptions): records only. Their values
are stand-ins the demo makes when one is revealed (opstend.subscriptions.store.read)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from opstend.subscriptions import services, store

if TYPE_CHECKING:
    from opstend.core.store import Store

HOUR = 3600.0
# holder, service, fields filled, by, hours ago. `person:demo` is the demo's own account.
ENTRIES: list[tuple[str, str, list[str], str, int]] = [
    ("household", "netflix", ["username", "password"], "demo", 30),
    ("household", "spotify", ["username", "password"], "demo", 200),
    ("household", "tmdb", ["api_key"], "demo", 700),
    ("household", "crunchyroll", ["username"], "demo", 5),  # incomplete: needs a password
    ("household", "opensubtitles", ["username", "password", "api_key"], "demo", 90),
    ("person:demo", "spotify", ["username", "password"], "demo", 2),
    ("person:demo", "audible", ["username", "password"], "demo", 48),
    ("person:anna", "spotify", ["username", "password"], "anna", 20),
    ("person:anna", "disney-plus", ["username", "password"], "anna", 400),
    ("person:ben", "steam", ["username", "password"], "ben", 1000),
]
OWN: dict[str, Any] = {"id": "radio-paradise", "name": "Radio Paradise", "category": "music",
       "domains": ["radioparadise.com"], "fields": ["username", "password"]}  # fmt: skip


def load(store_: Store, now: float) -> None:
    store_.put(services.KIND, str(OWN["id"]), OWN)
    for holder, service, fields, by, hours in ENTRIES:
        doc: dict[str, Any] = {"id": f"{holder}:{service}", "holder": holder, "service": service,
               "fields": fields, "by": by, "at": now - hours * HOUR}  # fmt: skip
        store_.put(store.ENTRY, f"{holder}:{service}", doc)
