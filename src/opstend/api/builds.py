"""API for adapters that a model writes (see opstend.builder)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from opstend.builder import webdocs
from opstend.builder.draft import named_images
from opstend.builder.service import AdapterBuild, BuildState, Note, WebPage, slug
from opstend.builder.sources import MAX_NOTES, SourceError
from opstend.core.jobs import Job, Step
from opstend.core.models import NodeState, Platform
from opstend.i18n import said, tr
from opstend.security.images import built_ref as images_ref
from opstend.workloads.catalog import AdapterStatus, localized

if TYPE_CHECKING:
    from opstend.runtime import Runtime

Fetch = Callable[[str], Awaitable[tuple[dict[str, str], str | None]]]
FetchPage = Callable[[str], Awaitable[webdocs.Fetched]]


class NewBuild(BaseModel):
    repo: str | None = Field(default=None, max_length=300)
    # Installation instructions pasted by the person, e.g. for software without a repository.
    notes: str = Field(default="", max_length=MAX_NOTES)
    name: str | None = Field(default=None, max_length=60)
    host: str | None = None
    attempts: int = Field(default=5, ge=1, le=10)
    # Documentation pages on other web sites the model should read (http or https).
    pages: list[str] = Field(default_factory=list, max_length=webdocs.MAX_PAGES)
    # Also read installation and configuration pages the repository's README links to.
    readme_links: bool = True


class LicenseReport(BaseModel):
    # Also look at loose files (slower); the report says which scope it has.
    extended: bool = False
    # A policy for this report only: categories whose licenses count as violations.
    deny: list[str] = Field(default_factory=list, max_length=10)


class ContinueBuild(BaseModel):
    allow_images: list[str] = Field(default_factory=list, max_length=12)
    # Hosts the build of an image from source may reach (administrators).
    allow_hosts: list[str] = Field(default_factory=list, max_length=40)
    hint: str = Field(default="", max_length=2000)
    attempts: int = Field(default=3, ge=1, le=10)


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    dump: Callable[[Any], Any],
    fetch_repo: Fetch,
    fetch_page: FetchPage = webdocs.fetch,
) -> None:
    def get(build_id: str) -> AdapterBuild:
        found = rt.builds.get(build_id)
        if found is None:
            raise HTTPException(404, tr("This build no longer exists."))
        return found

    async def read_pages(named: list[str], files: dict[str, str]) -> list[WebPage]:
        """The pages the person named, then those the README links to, read side by side."""
        wanted = [(u.strip(), "") for u in named if u.strip()]
        readme = next((p for p in files if p.lower() == "readme.md"), None)
        if readme is not None:
            wanted += [(u, readme) for u in webdocs.readme_links(files[readme])]
        unique: dict[str, str] = {}
        for url, found_in in wanted:
            unique.setdefault(url, found_in)

        async def one(url: str, found_in: str) -> WebPage:
            try:
                got = await fetch_page(url)
            except webdocs.PageError as exc:
                return WebPage(url=url, found_in=found_in, error=said(exc))
            return WebPage(
                url=got.url,
                found_in=found_in,
                title=got.title,
                text=got.text,
                shortened=got.shortened,
            )

        chosen = list(unique.items())[: webdocs.MAX_PAGES]
        return list(await asyncio.gather(*(one(u, f) for u, f in chosen)))

    def summary(build: AdapterBuild) -> dict[str, Any]:
        data: dict[str, Any] = dump(build)
        adapter = rt.store.get("adapter", build.adapter_id)
        data.pop("trial", None)
        data["files"] = list(build.files)
        # What was read, never the text itself: it is the model's material.
        data["pages"] = [
            {k: v for k, v in page.items() if k != "text"} | {"chars": len(p.text)}
            for page, p in zip(data.get("pages", []), build.pages, strict=True)
        ]
        data["notes"] = len(build.notes)
        data["adapter_status"] = adapter.get("status") if adapter else None
        return data

    async def propose(build: AdapterBuild, attempts: int, user: str) -> Any:
        job = await rt.engine.preview(
            Job(
                title="",
                category="deploy",
                target=f"adapter/{build.adapter_id}",
                requested_by=user,
                reason=tr(
                    "Drafts run sealed in: no open ports, no internet, no devices, throwaway "
                    "passwords. Each sandbox is removed afterwards. A passed adapter waits for approval."
                ),
                steps=[
                    Step(action="adapter.build", params={"build": build.id, "attempts": attempts})
                ],
            )
        )
        job.title = job.steps[0].effect
        await rt.engine._save(job)
        return {"build": build.id, "job": dump(job)}

    @app.get("/api/adapter-builds")
    async def list_builds(_: Any = Depends(viewer)) -> dict[str, Any]:
        """Adapters being written by a model, and which model would write the next one."""
        provider, reason = rt.writer_model()
        return {
            "model": {
                "available": provider is not None,
                "label": provider.config.label if provider else "",
                "local": provider.config.local if provider else False,
                "reason": reason,
            },
            "builds": [
                {
                    **{
                        k: v
                        for k, v in summary(b).items()
                        if k not in ("attempts", "files", "hints")
                    },
                    "attempts": len(b.attempts),
                }
                for b in rt.builds.list()
            ],
        }

    @app.get("/api/adapter-builds/{build_id}")
    async def show_build(build_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """One build with every draft, what was wrong with it and what its sandbox showed."""
        build = get(build_id)
        adapter = rt.store.get("adapter", build.adapter_id)
        return {
            **summary(build),
            "adapter": localized(adapter) if adapter and build.state == BuildState.PASSED else None,
            "host_name": next((h.name for h in rt.fleet().hosts() if h.id == build.host_id), None),
        }

    @app.post("/api/adapter-builds")
    async def create_build(body: NewBuild, s: Any = Depends(operator)) -> Any:
        """Read the project and prepare a build. A model writes the adapter once the returned
        job is approved.
        """
        provider, reason = rt.writer_model()
        if provider is None:
            raise HTTPException(409, reason)
        repo = (body.repo or "").strip().rstrip("/") or None
        if not repo and not body.notes.strip():
            raise HTTPException(422, tr("Give a repository or paste installation instructions."))
        files: dict[str, str] = {}
        revision: str | None = None
        if repo:
            try:
                files, revision = await fetch_repo(repo)
            except SourceError as exc:
                raise HTTPException(422, str(exc)) from exc
            if not files:
                raise HTTPException(
                    422, tr("Nothing readable found in this repository. Paste instructions too.")
                )
        for url in body.pages:
            try:
                webdocs.checked_url(url.strip())
            except webdocs.PageError as exc:
                raise HTTPException(
                    422, tr("{url}: {problem}", url=url.strip()[:100], problem=said(exc))
                ) from exc
        pages = await read_pages(body.pages, files if body.readme_links else {})
        if pages and not rt.demo:
            old = sorted(
                node.name
                for node in rt.fleet().nodes()
                if node.state != NodeState.LEFT and webdocs.FEATURE not in node.features
            )
            if old:
                raise HTTPException(
                    409,
                    tr(
                        "Update OpsTend on these nodes before reading web documentation: {names}.",
                        names=", ".join(old),
                    ),
                )
        if body.host and not any(
            h.id == body.host and h.platform == Platform.LINUX for h in rt.fleet().hosts()
        ):
            raise HTTPException(422, tr("Choose a Linux host."))
        name = (body.name or "").strip() or (repo.rsplit("/", 1)[-1] if repo else "")
        if not name:
            raise HTTPException(422, tr("Give the software a name."))
        taken = set(rt.adapters()) | {b.adapter_id for b in rt.builds.list()}
        build = AdapterBuild(
            adapter_id=slug(name, taken),
            name=name,
            repo=repo,
            revision=revision,
            files=files,
            notes=body.notes.strip(),
            pages=pages,
            host_id=body.host,
            max_attempts=body.attempts,
            model=provider.config.label,
            requested_by=s.user,
        )
        await rt.builds.save(build)
        rt.audit.record(
            s.user,
            "adapter.build.create",
            f"adapter/{build.adapter_id}",
            detail={"repo": repo, "pages": [p.url for p in pages]},
        )
        return await propose(build, build.max_attempts, s.user)

    @app.post("/api/adapter-builds/{build_id}/continue")
    async def continue_build(build_id: str, body: ContinueBuild, s: Any = Depends(operator)) -> Any:
        """Go on with a build that stopped: allow images it asked for (administrators), give
        the model a hint or more attempts. Returns a job to approve.
        """
        provider, reason = rt.writer_model()
        if provider is None:
            raise HTTPException(409, reason)
        build = get(build_id)
        if build.state == BuildState.RUNNING:
            raise HTTPException(409, tr("This build does not need to be continued."))
        if build.state == BuildState.PASSED:
            # Passing checks proves that it answers, not that it is right.
            if not body.hint.strip():
                raise HTTPException(409, tr("Say what should be different."))
            stored = rt.store.get("adapter", build.adapter_id)
            if stored is not None and stored["status"] == AdapterStatus.APPROVED:
                raise HTTPException(
                    409, tr("This adapter is approved. Start a new build to change it.")
                )
            if stored is not None:
                # What the person found wrong must not be approved while it is rewritten.
                await rt.write(
                    {
                        "op": "put",
                        "kind": "adapter",
                        "id": build.adapter_id,
                        "data": {**stored, "status": AdapterStatus.DRAFT},
                    }
                )
        if body.allow_images:
            if s.role != "admin":
                raise HTTPException(403, tr("Only administrators can allow images."))
            if any(i not in build.unknown_images for i in body.allow_images):
                raise HTTPException(422, tr("Allow only images the build asked for."))
            build.allowed_images = sorted({*build.allowed_images, *body.allow_images})
            build.unknown_images = [i for i in build.unknown_images if i not in body.allow_images]
        if body.allow_hosts:
            if s.role != "admin":
                raise HTTPException(403, tr("Only administrators can allow hosts for a build."))
            if any(h not in build.unknown_hosts for h in body.allow_hosts):
                raise HTTPException(422, tr("Allow only hosts the build asked for."))
            build.build_hosts = sorted({*build.build_hosts, *body.allow_hosts})
            build.unknown_hosts = [h for h in build.unknown_hosts if h not in body.allow_hosts]
        pending = bool(build.attempts) and build.attempts[-1].verdict == "needs-input"
        if body.hint.strip():
            build.hints = [*build.hints, body.hint.strip()][-6:]
        if pending and (build.unknown_images or build.unknown_hosts or body.hint.strip()):
            # Not allowed, or the person wants something else: the model writes a new draft.
            refused = build.attempts[-1]
            if build.unknown_images:
                # Said where the model reads what was wrong with its last draft.
                named = named_images(build.material())
                refused.problems = [
                    Note(
                        text=tr(
                            "Not allowed: {images}. Use an image the project itself names: {named}",
                            images=", ".join(build.unknown_images),
                            named=", ".join(named) or "–",
                        )
                    )
                ]
            if build.unknown_hosts:
                refused.problems.append(
                    Note(
                        text=tr(
                            "The build of the image may not reach: {hosts}. Use a published image, or build without them.",
                            hosts=", ".join(build.unknown_hosts),
                        )
                    )
                )
            refused.verdict = "invalid"
            build.unknown_images = []
            build.unknown_hosts = []
        if build.remaining() <= 0:
            build.max_attempts = min(30, build.max_attempts + body.attempts)
            if build.remaining() <= 0:
                raise HTTPException(
                    409, tr("This build has used all its attempts. Start a new one.")
                )
        build.state = BuildState.PROPOSED
        build.model = provider.config.label
        build.message = ""
        await rt.builds.save(build)
        return await propose(build, max(build.remaining(), 1), s.user)

    @app.post("/api/adapter-builds/{build_id}/cancel")
    async def cancel_build(build_id: str, s: Any = Depends(operator)) -> dict[str, Any]:
        """Stop a build and remove its sandbox."""
        get(build_id)
        build = await rt.builds.cancel(build_id)
        assert build is not None  # noqa: S101 - `get` found it
        rt.audit.record(s.user, "adapter.build.cancel", f"adapter/{build.adapter_id}")
        return summary(build)

    @app.delete("/api/adapter-builds/{build_id}")
    async def delete_build(build_id: str, s: Any = Depends(operator)) -> dict[str, bool]:
        """Delete the history of a build. An adapter it produced stays in the catalog."""
        build = get(build_id)
        if build.state == BuildState.RUNNING or build.trial:
            raise HTTPException(409, tr("Cancel the build first."))
        await rt.write({"op": "delete", "kind": "adapter_build", "id": build.id})
        rt.audit.record(s.user, "adapter.build.delete", f"adapter/{build.adapter_id}")
        return {"deleted": True}

    @app.get("/api/images/{image_id}/licenses")
    async def show_licenses(image_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """The license report of an image OpsTend built, if one was asked for: bound to
        the image ID, with its scope and whether the scan finished."""
        record = rt.images.get(image_id)
        if record is None:
            raise HTTPException(404, tr("This image is not known."))
        return {"image_id": record.image_id, "report": record.licenses}

    @app.post("/api/images/{image_id}/licenses")
    async def make_licenses(
        image_id: str, body: LicenseReport, s: Any = Depends(operator)
    ) -> dict[str, Any]:
        """Ask for the license report of an image OpsTend built (opt-in). It lists the
        licenses found in its packages, which package each comes from and what could not
        be classified; `extended` looks at loose files too. Nothing is blocked unless
        `deny` names license categories, and then only this report says what violates
        them. A scan that fails or is cut short is stored as incomplete.
        """
        from opstend.security import licenses

        record = rt.images.get(image_id)
        if record is None:
            raise HTTPException(404, tr("This image is not known."))
        if bad := licenses.invalid(body.deny):
            raise HTTPException(422, bad)
        runner = next((r for h in record.hosts if (r := rt.images.runner(h)) is not None), None)
        if runner is None:
            raise HTTPException(409, tr("No machine that has this image can be reached."))
        record.licenses = await licenses.report(
            runner, images_ref(record.image_id), body.extended, body.deny
        )
        await rt.images.save(record)
        rt.audit.record(s.user, "image.licenses", f"image/{record.id}")
        return {"image_id": record.image_id, "report": record.licenses}
