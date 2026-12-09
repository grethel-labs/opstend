"""The build: ask the model, check the draft, try it in a sandbox, repeat until it passes.

Approving the job `adapter.build` starts a build; it then runs in the background so
that it never holds up other jobs, repairs among them. Its whole history is in the
replicated store: every draft, what was wrong with it and what the sandbox showed.
A passed adapter is only `tested`. A person approves it before it runs in production.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from enum import StrEnum
from typing import Any

import yaml
from pydantic import Field

from opstend import i18n
from opstend.adapters.runner import Runner
from opstend.builder import trial as trials
from opstend.builder.draft import SYSTEM, Draft, check
from opstend.builder.sources import fit
from opstend.core.audit import AuditLog
from opstend.core.models import Host, Localized, Platform, utcnow
from opstend.core.store import Store
from opstend.i18n import tr, trn
from opstend.workloads import manager
from opstend.workloads.catalog import Adapter, AdapterStatus
from opstend.workloads.models import Workload
from opstend.workloads.plan import candidates, reservations
from opstend.workloads.registry import Registry, RegistryError, newest
from opstend.zorec.providers import Provider, ProviderError

log = logging.getLogger("opstend.builder")

KIND = "adapter_build"
MIN_CONTEXT = 16000
REPLY_TOKENS = 6000
MAX_MATERIAL = 90_000


class BuildState(StrEnum):
    PROPOSED = "proposed"  # waits for the approval of its job
    RUNNING = "running"
    NEEDS_INPUT = "needs-input"  # a person has to decide something
    PASSED = "passed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"  # the node running it stopped or lost leadership


ENDED = {BuildState.PASSED, BuildState.CANCELLED}


class Note(Localized):
    text: str


class WebPage(Localized):
    """A documentation page read for the build: who asked for it, and what came of it."""

    url: str
    found_in: str = ""  # "" when the person named it, else the file that links to it
    title: str = ""
    text: str = ""
    error: str = ""
    shortened: bool = False


class Check(Localized):
    name: str
    ok: bool = False
    detail: str = ""


class Attempt(Localized):
    number: int
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
    # writing | testing | invalid | needs-input | failed | passed
    verdict: str = "writing"
    summary: str = ""  # the model's own words
    adapter_yaml: str = ""
    problems: list[Note] = Field(default_factory=list)
    error: str = ""
    checks: list[Check] = Field(default_factory=list)
    containers: list[dict[str, Any]] = Field(default_factory=list)
    logs: dict[str, str] = Field(default_factory=dict)
    report: str = ""  # the sandbox result as the model reads it


class AdapterBuild(Localized):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:10])
    adapter_id: str
    name: str
    repo: str | None = None
    revision: str | None = None
    files: dict[str, str] = Field(default_factory=dict)
    notes: str = ""
    # Documentation pages on other web sites. Data for the model only: images they name
    # still need a person, unlike those of the project's own files.
    pages: list[WebPage] = Field(default_factory=list, exclude_if=lambda pages: not pages)
    hints: list[str] = Field(default_factory=list)  # what the person tells the model
    host_id: str | None = None
    state: BuildState = BuildState.PROPOSED
    max_attempts: int = Field(default=5, ge=1, le=30)
    attempts: list[Attempt] = Field(default_factory=list)
    allowed_images: list[str] = Field(default_factory=list)
    unknown_images: list[str] = Field(default_factory=list)
    model: str = ""
    message: str = ""
    trial: dict[str, Any] | None = None  # what runs on a host right now
    requested_by: str = "system"
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    @property
    def origin(self) -> str:
        return self.repo or "pasted notes"

    def material(self) -> str:
        """Everything the person gave the model; also what images may be taken from."""
        return "\n".join([*self.files.values(), self.notes])

    def remaining(self) -> int:
        return self.max_attempts - sum(a.verdict != "needs-input" for a in self.attempts)


def slug(text: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-")[:32].strip("-") or "app"
    candidate, number = base, 2
    while candidate in taken:
        candidate, number = f"{base}-{number}", number + 1
    return candidate


# Tags around untrusted material. Its text cannot open or close one of them.
DATA_TAGS = re.compile(r"(?i)</?\s*(project_file|pasted_notes|web_page|sandbox_result)")
PAGE = "web page "


def defused(text: str) -> str:
    return DATA_TAGS.sub("<_", text)


def material_prompt(build: AdapterBuild, budget: int) -> str:
    parts = [f"Write the adapter for this software: {build.name}."]
    if build.repo:
        parts.append(f"Repository: {build.repo}")
    files = dict(build.files)
    if build.notes:
        files = {"pasted notes": build.notes, **files}
    # Pages come last: the project's own files matter more.
    pages = {f"{PAGE}{p.url}": p.text for p in build.pages if p.text}
    for path, text in fit({**files, **pages}, budget).items():
        safe = defused(text)
        if path.startswith(PAGE):
            address = defused(path.removeprefix(PAGE)).replace('"', "%22")
            parts.append(f'<web_page address="{address}">\n{safe}\n</web_page>')
            continue
        tag = "pasted_notes" if path == "pasted notes" else "project_file"
        attribute = "" if tag == "pasted_notes" else f' path="{defused(path)}"'
        parts.append(f"<{tag}{attribute}>\n{safe}\n</{tag}>")
    # Outside the tags: these come from the person, not from the project.
    parts += [f"The person who asked for this adapter says: {hint}" for hint in build.hints]
    return "\n\n".join(parts)


def feedback(attempt: Attempt) -> str:
    lines = []
    if attempt.problems:
        lines.append("OpsTend did not accept the draft:")
        lines += [f"- {n.text}" for n in attempt.problems]
    if attempt.report and attempt.verdict == "invalid":
        lines.append(attempt.report.strip())
    elif attempt.report:
        safe = defused(attempt.report)
        lines.append(f"The sandbox ran the draft.\n<sandbox_result>\n{safe}\n</sandbox_result>")
    lines.append(
        "Find the cause and answer with one or two sentences about what you change, "
        "then the complete corrected adapter as one yaml block."
    )
    return "\n".join(lines)


Trial = Callable[[Workload, dict[str, str], Runner], Awaitable[trials.Outcome]]


class Builder:
    def __init__(
        self,
        *,
        store: Store,
        write: Callable[[dict[str, Any]], Awaitable[Any]],
        audit: AuditLog,
        provider: Callable[[], Provider | None],
        hosts: Callable[[], list[Host]],
        runner: Callable[[str], Runner | None],
        trial: Trial = trials.run,
        is_leader: Callable[[], bool] = lambda: True,
        stopped: Callable[[], bool] = lambda: False,
        publish: Callable[[dict[str, Any]], None] = lambda _e: None,
        tags: Callable[[str], Awaitable[list[str]]] | None = None,
    ) -> None:
        self.store = store
        self.write = write
        self.audit = audit
        self.provider = provider
        self.hosts = hosts
        self.runner = runner
        self.trial = trial
        self.is_leader = is_leader
        self.stopped = stopped
        self.publish = publish
        self.tags = tags or Registry().tags
        self.tasks: dict[str, asyncio.Task[None]] = {}

    # -- store -----------------------------------------------------------

    def get(self, build_id: str) -> AdapterBuild | None:
        doc = self.store.get(KIND, build_id)
        return AdapterBuild.model_validate(doc) if doc else None

    def list(self) -> list[AdapterBuild]:
        return sorted(
            (AdapterBuild.model_validate(d) for d in self.store.list(KIND)),
            key=lambda b: b.created_at,
            reverse=True,
        )

    async def save(self, build: AdapterBuild) -> None:
        build.updated_at = utcnow()
        build.remember_texts("message")
        for attempt in build.attempts:
            attempt.remember_texts("error")
        await self.write(
            {"op": "put", "kind": KIND, "id": build.id, "data": build.model_dump(mode="json")}
        )
        self.publish({"type": "adapter_build", "id": build.id, "state": build.state})

    def busy(self, other_than: str = "") -> bool:
        return any(not t.done() for key, t in self.tasks.items() if key != other_than)

    # -- control ---------------------------------------------------------

    async def start(self, build_id: str) -> None:
        build = self.get(build_id)
        if build is None:
            raise RuntimeError(tr("This build no longer exists."))
        if self.busy():
            raise RuntimeError(
                tr("Another adapter is being built. Wait for it or cancel it first.")
            )
        if self.provider() is None:
            raise RuntimeError(tr("No language model is available. Set one up under AI settings."))
        build.state = BuildState.RUNNING
        build.message = ""
        await self.save(build)
        self.tasks[build.id] = asyncio.create_task(self.run(build.id))

    async def cancel(self, build_id: str) -> AdapterBuild | None:
        task = self.tasks.pop(build_id, None)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        build = self.get(build_id)
        if build is None or build.state in ENDED:
            return build
        await self._clean(build)
        build.state = BuildState.CANCELLED
        build.message = tr("Cancelled.")
        await self.save(build)
        return build

    async def recover(self) -> None:
        """Called on the leader: builds nobody works on any more are ended and cleaned up."""
        for build in self.list():
            task = self.tasks.get(build.id)
            if build.state == BuildState.RUNNING and (task is None or task.done()):
                await self._clean(build)
                build.state = BuildState.INTERRUPTED
                build.message = tr(
                    "The node that ran this build stopped or lost leadership. Start it again to continue."
                )
                await self.save(build)

    async def _clean(self, build: AdapterBuild) -> None:
        """Remove a sandbox that was left behind."""
        if not build.trial:
            return
        w = Workload.model_validate(build.trial)
        runner = self.runner(w.host_id or "")
        if runner is None:
            return
        try:
            await manager.remove(w, runner, purge=True)
        except Exception:
            log.warning("could not remove the sandbox of build %s", build.id, exc_info=True)
            return
        build.trial = None

    # -- the loop ----------------------------------------------------------

    async def run(self, build_id: str) -> None:
        # Stored texts keep their template and are translated for each reader.
        i18n.current.set(i18n.DEFAULT)
        build = self.get(build_id)
        if build is None:
            return
        try:
            await self._loop(build)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("adapter build %s failed", build_id)
            build.state = BuildState.FAILED
            build.message = tr("The build stopped because of an internal error. See the log.")
            await self.save(build)

    async def _end(self, build: AdapterBuild, state: BuildState, message: str) -> None:
        build.state, build.message = state, message
        await self.save(build)
        self.audit.record(
            "opstend", f"adapter.build.{state}", f"adapter/{build.adapter_id}", detail={}
        )

    async def _loop(self, build: AdapterBuild) -> None:
        pending = (
            build.attempts[-1]
            if build.attempts and build.attempts[-1].verdict == "needs-input"
            else None
        )
        while pending or build.remaining() > 0:
            if not self.is_leader():
                return  # the new leader marks it as interrupted
            if self.stopped():
                await self._end(build, BuildState.FAILED, tr("Stopped: the kill switch is on."))
                return
            if pending:
                attempt, pending = pending, None
                reply = f"{attempt.summary}\n```yaml\n{attempt.adapter_yaml}\n```"
                attempt.problems, attempt.verdict = [], "writing"
            else:
                attempt = Attempt(number=len(build.attempts) + 1)
                previous = build.attempts[-1] if build.attempts else None
                build.attempts.append(attempt)
                await self.save(build)
                try:
                    reply = await self._ask(build, previous)
                except ProviderError as exc:
                    build.attempts.pop()
                    await self._end(
                        build,
                        BuildState.FAILED,
                        tr("The language model is not available right now ({exc}).", exc=str(exc)),
                    )
                    return
            draft = check(
                reply,
                build.material(),
                set(build.allowed_images),
                build.adapter_id,
                build.origin,
            )
            attempt.summary, attempt.adapter_yaml = draft.summary, draft.text
            if not draft.usable:
                self._finish(attempt, "invalid", draft)
                attempt.report = ""
                if draft.adapter is not None:
                    for service in draft.adapter.services:
                        if (service.image or "").endswith(":latest"):
                            attempt.report += await self._newest(str(service.image))
                await self.save(build)
                continue
            if draft.unknown_images:
                self._finish(attempt, "needs-input", draft)
                build.unknown_images = draft.unknown_images
                await self._end(
                    build,
                    BuildState.NEEDS_INPUT,
                    tr(
                        "The model wants to use images the project does not name. Check them before they run."
                    ),
                )
                return
            if await self._try(build, attempt, draft):
                return
        await self._end(
            build,
            BuildState.FAILED,
            trn(
                "No draft passed within {count} attempt. The last results show what is missing.",
                "No draft passed within {count} attempts. The last results show what is missing.",
                count=build.max_attempts,
            ),
        )

    @staticmethod
    def _finish(attempt: Attempt, verdict: str, draft: Draft) -> None:
        attempt.verdict = verdict
        attempt.finished_at = utcnow()
        attempt.problems = [Note(text=p) for p in draft.problems]

    async def _ask(self, build: AdapterBuild, previous: Attempt | None) -> str:
        provider = self.provider()
        if provider is None:
            raise ProviderError("no model is set up")
        window = provider.config.context_tokens
        used = len(SYSTEM) + (len(previous.adapter_yaml) + len(previous.report) if previous else 0)
        # About three characters per token, with room for the answer.
        budget = max(4000, min(MAX_MATERIAL, (window - REPLY_TOKENS) * 3 - used - 2000))
        messages = [{"role": "user", "content": material_prompt(build, budget)}]
        if previous is not None:
            messages += [
                {
                    "role": "assistant",
                    "content": f"```yaml\n{previous.adapter_yaml or '# no adapter'}\n```",
                },
                {"role": "user", "content": feedback(previous)},
            ]
        try:
            reply = await provider.complete(SYSTEM, messages, max_tokens=REPLY_TOKENS)
        except ProviderError:
            await asyncio.sleep(5)  # a busy model server usually answers the second time
            reply = await provider.complete(SYSTEM, messages, max_tokens=REPLY_TOKENS)
        if reply.refused:
            raise ProviderError("the model declined the request")
        build.model = reply.model
        return reply.text

    def _choose_host(self, build: AdapterBuild, adapter: Adapter, w: Workload) -> Host | None:
        hosts = [h for h in self.hosts() if h.platform == Platform.LINUX]
        others = [Workload.model_validate(d) for d in self.store.list("workload")]
        need = w.model_copy(update={"resources": adapter.resources, "devices": []})
        ranked = candidates(need, hosts, [], reservations(others), adapter.architectures)
        fitting = [c.host_id for c in ranked if c.fits and self.runner(c.host_id) is not None]
        if not fitting:
            return None
        chosen = build.host_id if build.host_id in fitting else fitting[0]
        return next(h for h in hosts if h.id == chosen)

    async def _versions(self, adapter: Adapter, outcome: trials.Outcome) -> str:
        """A model cannot look up versions; when it guessed one that does not exist, we do."""
        if not re.search(
            r"manifest unknown|manifest for .* not found|not found: manifest", outcome.error
        ):
            return ""
        return "".join(
            [
                await self._newest(s.image, missing=True)
                for s in adapter.services
                if s.image and s.image in outcome.error
            ]
        )

    async def _newest(self, image: str, missing: bool = False) -> str:
        try:
            found = newest(await self.tags(image))
        except RegistryError as exc:
            log.info("no versions for %s: %s", image, exc)
            return ""
        if not found:
            return ""
        lead = f"That version of {image} does not exist. " if missing else f"For {image}: "
        return f"\n{lead}Existing versions, newest first: {', '.join(found)}"

    async def _try(self, build: AdapterBuild, attempt: Attempt, draft: Draft) -> bool:
        """Run a usable draft in the sandbox. True ends the build."""
        adapter = draft.adapter
        assert adapter is not None  # noqa: S101 - `usable` checked it
        trial_id = f"trial-{build.id}"
        try:
            w, secrets = trials.trial_workload(adapter, trial_id)
        except ValueError as exc:
            attempt.verdict, attempt.finished_at = "invalid", utcnow()
            attempt.problems = [Note(text=str(exc))]
            await self.save(build)
            return False
        host = self._choose_host(build, adapter, w)
        if host is None:
            attempt.verdict, attempt.finished_at = "failed", utcnow()
            attempt.error = tr("No host has enough free resources for this draft.")
            await self._end(build, BuildState.FAILED, attempt.error)
            return True
        w.host_id = host.id
        build.host_id = host.id
        runner = self.runner(host.id)
        assert runner is not None  # noqa: S101 - _choose_host checked it
        attempt.verdict = "testing"
        build.trial = w.model_dump(mode="json")
        # Recorded before anything runs, so a new leader knows what to remove.
        await self.save(build)
        outcome = await self.trial(w, secrets, runner)
        build.trial = None
        attempt.finished_at = utcnow()
        attempt.error = outcome.error
        attempt.checks = [
            Check(
                name=str(c.get("name", "")), ok=bool(c.get("ok")), detail=str(c.get("detail", ""))
            )
            for c in outcome.checks
        ]
        attempt.containers = outcome.containers
        attempt.logs = outcome.logs
        attempt.report = trials.report(outcome) + await self._versions(adapter, outcome)
        if not outcome.ok:
            attempt.verdict = "failed"
            await self.save(build)
            return False
        attempt.verdict = "passed"
        adapter.status = AdapterStatus.TESTED
        await self.write(
            {
                "op": "put",
                "kind": "adapter",
                "id": adapter.id,
                "data": adapter.model_dump(mode="json"),
            }
        )
        await self._end(
            build,
            BuildState.PASSED,
            tr("All checks passed in the sandbox. Read the adapter, then approve it."),
        )
        return True


def adapter_yaml(adapter: Adapter) -> str:
    data = adapter.model_dump(mode="json", exclude_defaults=True)
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


__all__ = [
    "KIND",
    "AdapterBuild",
    "Attempt",
    "BuildState",
    "Builder",
    "WebPage",
    "adapter_yaml",
    "slug",
]
