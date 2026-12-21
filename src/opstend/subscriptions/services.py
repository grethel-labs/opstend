"""The services subscription credentials belong to (docs/design-subscriptions.md).

OpsTend ships a list of common services (`catalog/subscriptions/services.yaml`); a fleet
adds its own, kept in the replicated state as kind `subscription_service` in the same
shape. A service has an id that never changes, a name, a category, the internet domains
it signs in at (base domains, as password managers match them; each belongs to one
service only), and the fields a credential of it has.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import yaml

from opstend.i18n import tr

LIST = Path(__file__).resolve().parent.parent / "catalog" / "subscriptions" / "services.yaml"
KIND = "subscription_service"  # store: a service of the fleet's own
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
DOMAIN = re.compile(r"[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63}){1,5}")
CATEGORIES = (
    "video",
    "anime",
    "music",
    "audiobooks-podcasts",
    "books-reading",
    "sport",
    "live-tv",
    "games",
    "accounts",
    "media-data",
    "other",
)
FIELDS = (
    "username",
    "password",
    "api_key",
    "client_id",
    "client_secret",
    "token",
    "totp",
    "profile",
)
DEFAULT_FIELDS = ("username", "password")
KEYS = frozenset({"id", "name", "category", "domains", "fields"})


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    category: str
    domains: tuple[str, ...] = ()
    fields: tuple[str, ...] = DEFAULT_FIELDS
    own: bool = False  # added by the fleet, not shipped


class Records(Protocol):
    def list(self, kind: str) -> list[dict[str, Any]]: ...


def check(doc: dict[str, Any], own: bool = False) -> Service:
    """A service from its record, or ValueError saying what is wrong with it."""
    extra = set(doc) - KEYS
    if extra:
        raise ValueError(tr("A service has no {key}.", key=", ".join(sorted(extra))))
    sid = str(doc.get("id") or "")
    if not ID.fullmatch(sid):
        raise ValueError(
            tr("The id of a service has lower case letters, digits and dashes, at most 48.")
        )
    name = str(doc.get("name") or "").strip()
    if not name or len(name) > 80:
        raise ValueError(tr("A service has a name of at most 80 characters."))
    category = str(doc.get("category") or "")
    if category not in CATEGORIES:
        raise ValueError(tr("There is no category {category}.", category=category))
    domains = tuple(str(d).strip().lower() for d in doc.get("domains") or [])
    bad = [d for d in domains if not DOMAIN.fullmatch(d)]
    if bad or len(set(domains)) != len(domains):
        raise ValueError(tr("Domains are names like example.com, each named once."))
    fields = tuple(str(f) for f in doc.get("fields", DEFAULT_FIELDS))
    if not fields or len(set(fields)) != len(fields) or not set(fields) <= set(FIELDS):
        raise ValueError(
            tr("The fields of a service are some of {fields}, each named once.",
               fields=", ".join(FIELDS))
        )  # fmt: skip
    return Service(sid, name, category, domains, fields, own)


@functools.cache
def load() -> dict[str, Service]:
    """The services OpsTend ships, by id."""
    out: dict[str, Service] = {}
    for doc in yaml.safe_load(LIST.read_text()) or []:
        service = check(doc)
        if service.id in out:
            raise ValueError(f"{service.id}: listed twice")  # the shipped list, for developers
        out[service.id] = service
    return out


def known(store: Records) -> dict[str, Service]:
    """The services shipped and those of the fleet; a shipped one keeps its id. A record
    of the fleet that is not a valid service is left out."""
    out = dict(load())
    for doc in store.list(KIND):
        try:
            service = check({k: v for k, v in doc.items() if k in KEYS}, own=True)
        except ValueError:
            continue
        out.setdefault(service.id, service)
    return out
