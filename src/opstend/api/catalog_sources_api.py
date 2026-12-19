"""API for the sources of new services: where OpsTend looks for services projects publish,
what it found, taking one into the catalog as a draft (see opstend.builder.published), and
approving a newer version of an approved or built-in service (see opstend.builder.follow).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from opstend.builder import follow, published
from opstend.i18n import tr
from opstend.secrets import MissingKey
from opstend.workloads import pending

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.published")

TOKEN = re.compile(r"[A-Za-z0-9_]{20,255}")


class SourcesChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: list[dict[str, Any]] = Field(
        max_length=published.MAX_SOURCES,
        description="every source: id, kind (github, registry, docker-hub), enabled, "
        "owner (organisation, user or namespace), topic (github), images (registry), "
        "follow (new versions of services approved from it are taken by themselves when safe)",
    )
    tokens: dict[str, str] = Field(
        default_factory=dict,
        max_length=published.MAX_SOURCES,
        description="source id -> a GitHub token for it; write-only, never sent back",
    )
    clear_tokens: list[str] = Field(
        default_factory=list,
        max_length=published.MAX_SOURCES,
        description="source ids whose stored token is removed",
    )


class Take(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(
        min_length=3, max_length=200, description="`key` of a service the last look found"
    )


def public(source: published.CatalogSource) -> dict[str, Any]:
    """A source as the browser may see it: whether it has a token, never which secret."""
    data = source.model_dump(mode="json", exclude={"secret_id"})
    data["has_token"] = bool(source.secret_id)
    return data


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    admin: Callable[..., Any],
    dump: Callable[[Any], Any],
) -> None:
    def looking() -> bool:
        return rt.published_look is not None and not rt.published_look.done()

    def in_catalog(item: published.Found) -> dict[str, Any] | None:
        """The catalog entry this found service became, if a person took it already or it
        followed by itself."""
        if item.follow is not None and item.follow.state in ("followed", "current"):
            entry = rt.adapters().get(item.follow.adapter)
            if entry is not None and entry.version == item.version:
                return {"id": entry.id, "status": entry.status, "pending": False}
        wanted = published.taken_id(item, rt.catalog)
        waits = pending.waiting(rt.store, wanted)
        doc = waits.model_dump(mode="json") if waits else rt.store.get("adapter", wanted)
        if (
            doc is None
            or doc.get("version") != item.version
            or doc.get("origin") != item.repository
        ):
            return None
        # `pending`: a newer version beside the approved one, tried with `pending` too.
        return {"id": wanted, "status": doc.get("status"), "pending": waits is not None}

    @app.get("/api/catalog/sources")
    async def catalog_sources(_: Any = Depends(viewer)) -> dict[str, Any]:
        """Where OpsTend looks for new services that projects publish for it: GitHub
        organisations by topic, container images by their labels, Docker Hub namespaces.
        `hosts` lists what looking connects to besides the registries images name. Tokens
        are never returned, only `has_token`.
        """
        return {
            "sources": [public(s) for s in published.load(rt.store).sources],
            "hosts": list(published.HOSTS),
            "topic": published.TOPIC,
            "label": published.ADAPTER_LABEL,
        }

    @app.put("/api/catalog/sources")
    async def change_catalog_sources(
        body: SourcesChange, s: Any = Depends(admin)
    ) -> dict[str, Any]:
        """Replace the sources of new services. A GitHub token in `tokens` (by source id)
        is stored as a secret and sent only to api.github.com; a source keeps its token
        until it is removed or named in `clear_tokens`. Administrators only.
        """
        old = {x.id: x for x in published.load(rt.store).sources}
        try:
            new = published.Sources.model_validate(
                {
                    "sources": [
                        {k: v for k, v in x.items() if k not in ("secret_id", "has_token")}
                        for x in body.sources
                    ]
                }
            )
        except ValidationError as exc:
            details = "; ".join(e["msg"] for e in exc.errors()[:4])
            raise HTTPException(422, tr("Check the sources: {error}", error=details[:300])) from exc
        ids = {x.id for x in new.sources}
        for wanted in (*body.tokens, *body.clear_tokens):
            if wanted not in ids:
                raise HTTPException(422, tr("Unknown source {id}", id=wanted[:40]))
        for source in new.sources:
            before = old.get(source.id)
            keep = before is not None and before.kind == source.kind == published.SourceKind.GITHUB
            source.secret_id = before.secret_id if keep and before else None
            if source.id in body.clear_tokens:
                source.secret_id = None
            token = body.tokens.get(source.id, "").strip()
            if not token:
                continue
            if source.kind != published.SourceKind.GITHUB:
                raise HTTPException(422, tr("Only GitHub sources take a token."))
            if not TOKEN.fullmatch(token):
                raise HTTPException(422, tr("This is not a GitHub token."))
            secret_id = f"catalog-source-{source.id}"
            try:
                doc = rt.vault.seal(
                    secret_id,
                    token,
                    label=f"GitHub token: {source.id}",
                    owner=f"catalog/{source.id}",
                )
            except MissingKey as exc:
                raise HTTPException(409, str(exc)) from exc
            await rt.write({"op": "put", "kind": "secret", "id": secret_id, "data": doc})
            source.secret_id = secret_id
        kept_ids = {x.secret_id for x in new.sources if x.secret_id}
        for before in old.values():
            if before.secret_id and before.secret_id not in kept_ids:
                try:
                    rt.vault.discard(before.secret_id)
                except MissingKey:
                    log.warning("the old token of source %s stays in OpenBao for now", before.id)
                await rt.write({"op": "delete", "kind": "secret", "id": before.secret_id})
        await rt.write({"op": "meta", "key": published.META, "value": new.model_dump_json()})
        rt.audit.record(
            s.user,
            "catalog.sources",
            "catalog/sources",
            detail={
                "sources": [f"{x.kind}:{x.id}" for x in new.sources if x.enabled],
                "tokens_set": sorted(k for k, v in body.tokens.items() if v.strip()),
                "tokens_removed": sorted(body.clear_tokens),
            },
        )
        return {"sources": [public(x) for x in new.sources]}

    @app.get("/api/catalog/published")
    async def published_services(_: Any = Depends(viewer)) -> dict[str, Any]:
        """What the last look in the sources found: each adapter with its source, release,
        file and checksum, its images pinned by digest with the result of their signature
        check, problems that keep it out of the catalog, the version OpsTend ships under the
        same id (`newer`: a later one was found), and `in_catalog` once a person took it.
        `looking` is true while a look runs. Nothing here is installed.
        """
        report = published.kept(rt.store)
        found = []
        for item in report.found if report else []:
            found.append({**dump(item), "in_catalog": in_catalog(item)})
        checked_at = report.checked_at if report else None
        hours = published.look_settings(rt.store).interval_hours
        upcoming = published.next_check(checked_at, hours)
        return {
            "checked_at": checked_at.isoformat() if checked_at else None,
            "next_check_at": upcoming.isoformat() if upcoming else None,
            "interval_hours": hours,
            "found": found,
            "gaps": dump(report.gaps) if report else [],
            "looking": looking(),
            "enabled": any(x.enabled for x in published.load(rt.store).sources),
        }

    @app.post("/api/catalog/published/look")
    async def look_for_services(_: Any = Depends(operator)) -> dict[str, Any]:
        """Look in every enabled source now, in the background (up to a few minutes), and
        then for newer versions of every running application. Read the result with
        `GET /api/catalog/published`. The leader also looks by itself as the schedule says
        (`/api/catalog/look`). Nothing is installed; only versions that follow by
        themselves (`follow`) change the catalog.
        """
        if not looking():

            async def run() -> None:
                try:
                    await published.look_and_keep(rt)
                except Exception:
                    log.warning("looking for new services failed", exc_info=True)
                await rt.check_all_app_updates()

            rt.published_look = asyncio.create_task(run())
        return {"looking": True}

    @app.post("/api/catalog/published/take")
    async def take_service(body: Take, s: Any = Depends(operator)) -> dict[str, Any]:
        """Add a found service to the catalog as a draft. It is read again with the rules
        for every adapter, its images are pinned to the digests checked when it was found,
        and it runs in sandboxes only until its checks passed there and an administrator
        approved it. A built-in adapter with the same id stays; the found one gets its
        version added to its id. A newer release of a service already approved waits beside
        it as `pending`, as a new version of an adapter you wrote does (`/api/catalog/import`).
        """
        item, text = await found_item(body.key, unknown=409)
        if item.follow is not None and item.follow.state in ("followed", "current"):
            raise HTTPException(
                409,
                tr(
                    "The catalog has {id} {version} already.",
                    id=item.follow.adapter,
                    version=item.version,
                ),
            )
        adapter_id = published.taken_id(item, rt.catalog)
        try:
            adapter = published.adapter_from(item, text, adapter_id)
            # A newer release of an approved service waits beside it (`workloads.pending`).
            kind = pending.place(rt.store, adapter)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        await rt.write(
            {
                "op": "put",
                "kind": kind,
                "id": adapter_id,
                "data": adapter.model_dump(mode="json"),
            }
        )
        # Once approved, it follows the releases of this repository (`builder.follow`).
        await follow.remember(rt, adapter_id, item.repository)
        rt.audit.record(
            s.user,
            "adapter.take",
            f"adapter/{adapter_id}",
            detail={
                "source": item.source,
                "repository": item.repository,
                "release": item.release,
                "file": item.file,
                "sha256": item.sha256,
                "images": {c.service: c.pinned for c in item.images},
                "signatures": {c.service: c.signature for c in item.images},
                "pending": kind == pending.KIND,
            },
        )
        return {"saved": adapter_id, "pending": adapter.version if kind == pending.KIND else None}

    async def found_item(key: str, unknown: int) -> tuple[published.Found, str]:
        """A service of the last look and its file. The file is fetched again when this
        node has not kept it (found by another node, or before a restart). `unknown` is the
        status for a key the last look did not find."""
        report = published.kept(rt.store)
        item = next((x for x in report.found if x.key == key), None) if report else None
        if item is None:
            raise HTTPException(
                unknown,
                tr("Its source no longer offers this service. Look for new services again."),
            )
        text = rt.published.text(key)
        if text is None:
            report = await published.look_and_keep(rt)
            item = next((x for x in report.found if x.key == key), None)
            text = rt.published.text(key)
        if item is None or text is None:
            raise HTTPException(
                409, tr("Its source no longer offers this service. Look for new services again.")
            )
        return item, text

    @app.post("/api/catalog/published/approve")
    async def approve_newer_version(body: Take, s: Any = Depends(admin)) -> dict[str, Any]:
        """Let a newer version of an approved or built-in service replace the version in
        use, when it did not follow by itself (`follow.state` is `waits`; `follow.reasons`
        says why: following is off for its source, an image is not signed by its own
        repository, or it may reach more). Applications that run it get it as an adapter
        update, as their update rule says. Administrators only. `404`: the last look did
        not find it; `409`: it does not wait, or its source no longer offers it.
        """
        item, text = await found_item(body.key, unknown=404)
        try:
            return {"saved": await follow.approve(rt, item, text, s.user)}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/catalog/look")
    async def look_schedule(_: Any = Depends(admin)) -> dict[str, Any]:
        """How often OpsTend looks by itself in the sources and for newer versions of the
        applications: every `interval_hours` (1 to 24, default 6), or `null` for only when a
        person asks. Administrators only."""
        return published.look_settings(rt.store).model_dump(mode="json")

    @app.put("/api/catalog/look")
    async def change_look_schedule(
        body: published.LookSettings, s: Any = Depends(admin)
    ) -> dict[str, Any]:
        """Set how often OpsTend looks by itself (`interval_hours` 1 to 24, or `null`);
        `422` outside that range. Administrators only."""
        await rt.write({"op": "meta", "key": published.LOOK, "value": body.model_dump_json()})
        rt.audit.record(s.user, "catalog.look", "catalog/look", detail=body.model_dump())
        return body.model_dump(mode="json")
