"""Find catalog and public repository candidates without downloading or running code."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from opstend.builder.sources import REPOSITORY
from opstend.i18n import tr
from opstend.workloads.catalog import Adapter, AdapterStatus

API = "https://api.github.com"
MAX_RESULTS = 8
CACHE_SECONDS = 300
# Only these generic keywords may leave the fleet during a search.
TERMS = {
    "office": "document management self-hosted",
    "development": "git forge self-hosted",
    "iot": "home automation self-hosted",
    "media": "media server self-hosted",
    "monitoring": "uptime monitoring self-hosted",
    "security": "password manager self-hosted",
}
OPEN_SOURCE = frozenset(
    {
        "MIT",
        "Apache-2.0",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "MPL-2.0",
        "ISC",
        "GPL-2.0",
        "GPL-3.0",
        "LGPL-2.1",
        "LGPL-3.0",
        "AGPL-3.0",
    }
)


class Purpose(StrEnum):
    OFFICE = "office"
    DEVELOPMENT = "development"
    IOT = "iot"
    MEDIA = "media"
    MONITORING = "monitoring"
    SECURITY = "security"


class Candidate(BaseModel):
    name: str
    description: str
    source: Literal["catalog", "github", "vendor"]
    reference: str
    adapter: str | None = None
    status: AdapterStatus | None = None
    version: str | None = None
    homepage: str | None = None
    license: str | None = None
    license_source: str | None = None
    open_source: bool | None = None
    last_push: datetime | None = None
    archived: bool | None = None
    security: Literal["not_checked"] = "not_checked"


def catalog(adapters: Iterable[Adapter], purpose: Purpose | None, query: str) -> list[Candidate]:
    keys = query.casefold().split()
    found = []
    for adapter in adapters:
        if purpose and adapter.category != purpose:
            continue
        if not all(
            key
            in " ".join(
                (adapter.id, adapter.name, adapter.description, adapter.homepage or "")
            ).casefold()
            for key in keys
        ):
            continue
        found.append(
            Candidate(
                name=adapter.name,
                description=adapter.description,
                source="catalog",
                reference=adapter.id,
                adapter=adapter.id,
                version=adapter.version,
                status=adapter.status,
                homepage=adapter.homepage
                if adapter.homepage and adapter.homepage.startswith("https://")
                else None,
            )
        )
    return sorted(
        found, key=lambda a: (a.status not in {"curated", "approved"}, a.name.casefold())
    )[:MAX_RESULTS]


def vendors(purpose: Purpose | None = None, query: str = "") -> list[Candidate]:
    """The small collection of self-hosted proprietary editions with vendor references."""
    found = (
        (
            Purpose.OFFICE,
            Candidate(
                name="ONLYOFFICE Docs Enterprise",
                description=tr(
                    "Self-hosted editors for documents, spreadsheets and presentations."
                ),
                source="vendor",
                reference="https://www.onlyoffice.com/docs",
                license_source="https://helpcenter.onlyoffice.com/docs/installation/enterprise/faq",
                license="Commercial proprietary",
                open_source=False,
            ),
        ),
        (
            Purpose.DEVELOPMENT,
            Candidate(
                name="Bitbucket Data Center",
                description=tr(
                    "Self-managed Git hosting. Review the current Bitbucket Hybrid License terms."
                ),
                source="vendor",
                reference="https://www.atlassian.com/software/bitbucket/enterprise",
                license_source="https://www.atlassian.com/migration/bitbucket-hybrid-license",
                license="Commercial subscription",
                open_source=False,
            ),
        ),
        (
            Purpose.MEDIA,
            Candidate(
                name="Plex Media Server",
                description=tr("A self-hosted server for personal media collections."),
                source="vendor",
                reference="https://support.plex.tv/articles/200288586-installation/",
                homepage="https://www.plex.tv/",
                license_source="https://www.plex.tv/about/privacy-legal/plex-terms-of-service/",
                license="Plex terms of service",
                open_source=False,
            ),
        ),
        (
            Purpose.MONITORING,
            Candidate(
                name="ManageEngine Applications Manager",
                description=tr("On-premises monitoring for applications and servers."),
                source="vendor",
                reference="https://www.manageengine.com/products/applications_manager/",
                license_source="https://www.manageengine.com/products/applications_manager/pricing.html",
                license="Commercial editions",
                open_source=False,
            ),
        ),
    )
    words = query.casefold().split()
    return [
        choice
        for category, choice in found
        if (purpose is None or purpose == category)
        and all(word in f"{choice.name} {choice.reference}".casefold() for word in words)
    ]


def known_source(adapters: Iterable[Adapter], url: str) -> Candidate | None:
    def canonical(value: str) -> tuple[str, str] | None:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or parsed.username is not None
            or not parsed.hostname
            or parsed.query
            or parsed.fragment
            or parsed.port is not None
            or not re.fullmatch(r"[A-Za-z0-9.-]+", parsed.netloc)
        ):
            return None
        return parsed.netloc.casefold(), parsed.path.rstrip("/")

    identity = canonical(url)
    if identity is None:
        raise ValueError
    for candidate in vendors():
        if identity in {canonical(candidate.reference), canonical(candidate.homepage or "")}:
            return candidate
    for adapter in adapters:
        if adapter.homepage and canonical(adapter.homepage) == identity:
            return next(iter(catalog([adapter], None, "")), None)
    return None


def _candidate(doc: Any) -> Candidate | None:
    if not isinstance(doc, dict):
        return None
    path = doc.get("full_name")
    if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", path):
        return None
    if doc.get("private") or doc.get("fork") or doc.get("disabled"):
        return None
    if any(part in {".", ".."} for part in path.split("/")):
        return None
    metadata = doc.get("license")
    spdx = metadata.get("spdx_id") if isinstance(metadata, dict) else None
    license_id = spdx if isinstance(spdx, str) and spdx not in {"NOASSERTION", "OTHER"} else None
    try:
        last_push = datetime.fromisoformat(str(doc.get("pushed_at", "")))
    except ValueError:
        last_push = None
    return Candidate(
        name=path,
        description=str(doc.get("description") or "")[:350],
        source="github",
        reference=f"https://github.com/{path}",
        license=license_id,
        open_source=True if license_id in OPEN_SOURCE else None,
        last_push=last_push,
        archived=bool(doc.get("archived")),
    )


class Discovery:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport
        self.cache: dict[Purpose, tuple[float, list[Candidate], bool]] = {}
        self.lock = asyncio.Lock()

    async def lookup(self, purpose: Purpose) -> tuple[list[Candidate], bool]:
        """Return candidates and whether GitHub completed the query."""
        async with self.lock:
            found = self.cache.get(purpose)
            if found and time.monotonic() - found[0] < CACHE_SECONDS:
                return found[1], found[2]
            async with httpx.AsyncClient(
                base_url=API, timeout=8, follow_redirects=False, transport=self.transport
            ) as client:
                try:
                    response = await client.get(
                        "/search/repositories",
                        params={"q": TERMS[purpose] + " fork:false archived:false", "per_page": 16},
                    )
                    response.raise_for_status()
                    payload = response.json()
                    items = payload.get("items") if isinstance(payload, dict) else None
                    if not isinstance(items, list):
                        raise ValueError
                except (httpx.HTTPError, ValueError):
                    self.cache[purpose] = (time.monotonic(), [], False)
                    return [], False
            matches = [candidate for item in items[:16] if (candidate := _candidate(item))]
            matches.sort(
                key=lambda candidate: (candidate.archived, candidate.open_source is not True)
            )
            selected = matches[:MAX_RESULTS]
            complete = not payload.get("incomplete_results", True)
            self.cache[purpose] = (time.monotonic(), selected, complete)
            return selected, complete

    async def repository(self, public_url: str) -> Candidate | None:
        """Resolve an exact supported public repository URL through GitHub metadata."""
        match = REPOSITORY.fullmatch(public_url)
        if not match or any(part in {".", ".."} for part in match.groups()):
            raise ValueError
        wanted = "/".join(match.groups())
        async with httpx.AsyncClient(
            base_url=API, timeout=8, follow_redirects=False, transport=self.transport
        ) as client:
            # Keep the HTTP destination and resource fixed. Repository qualifiers are
            # encoded as query data and the returned repository is matched exactly.
            response = await client.get(
                "/search/repositories", params={"q": f"repo:{wanted}", "per_page": 5}
            )
            if response.status_code in {404, 422}:
                return None
            response.raise_for_status()
            payload = response.json()
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return None
        return next(
            (
                found
                for item in items[:5]
                if (found := _candidate(item)) and found.name.casefold() == wanted.casefold()
            ),
            None,
        )
