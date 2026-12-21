"""Which entry of a collection belongs to which service, as password managers match for
filling in: by the address it signs in at, or by a custom field `opstend` that names the
service and then counts alone."""

from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import urlsplit

from opstend.subscriptions.services import Service
from opstend.subscriptions.vault.client import Item

TAG = "opstend"


def _host(uri: str) -> str:
    try:
        return (urlsplit(uri if "://" in uri else "//" + uri).hostname or "").rstrip(".")
    except ValueError:
        return ""


def by_address(item: Item, known: Iterable[Service]) -> set[str]:
    """The services one of the entry's addresses belongs to: for each address the one
    with the longest domain that fits."""
    out = set()
    domains = [(d, s.id) for s in known for d in s.domains]
    for uri in item.uris:
        host = _host(uri)
        fits = [(len(d), sid) for d, sid in domains if host == d or host.endswith("." + d)]
        if fits:
            out.add(max(fits)[1])
    return out


def candidates(items: Iterable[Item], known: Iterable[Service]) -> dict[str, list[Item]]:
    """The entries of one collection that stand for each service: those tagged for it,
    or else those whose address fits and that carry no tag."""
    known = list(known)
    tagged: dict[str, list[Item]] = {}
    found: dict[str, list[Item]] = {}
    for item in items:
        tag = item.custom.get(TAG, "").strip().lower()
        if tag:
            tagged.setdefault(tag, []).append(item)
        else:
            for service in by_address(item, known):
                found.setdefault(service, []).append(item)
    return {**found, **tagged}


def values(item: Item, service: Service) -> dict[str, str]:
    """The fields of the service the entry has filled."""
    own = {"username": item.username, "password": item.password, "totp": item.totp}
    got = {f: own.get(f) or item.custom.get(f, "") for f in service.fields}
    return {f: v for f, v in got.items() if v}
