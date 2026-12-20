"""The six steps of a review, in their fixed part (without a model).

Each step writes its findings and the reasons it gives for the verdict into the review,
which is stored after every step: a new leader starts the step under way again and reads
what the steps before it found from the document. The verdict (step 6) follows from the
reasons by fixed rules (`verdict.decide`)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol

from opstend.core.models import Finding as Seen
from opstend.i18n import tr
from opstend.workloads.models import UpdateOptions, Workload
from opstend.workloads.reviews import probes as probing
from opstend.workloads.reviews.model import (
    Finding,
    Reason,
    ReviewState,
    StepState,
    UpdateReview,
    now,
)
from opstend.workloads.reviews.probes import ProbeRun, ProbeSpec
from opstend.workloads.reviews.verdict import Facts, NewFinding, decide, growth
from opstend.workloads.upstream import AppNotes, marks

if TYPE_CHECKING:
    from opstend.builder.trial import Outcome

FINE = Facts(trial="ok", checks_ok=True, probes_ok=True)
# Kinds whose marked release notes wait for a person when no model reads them. Fixes
# install by themselves under the rule `automatic` too, notes or not.
NEWER = ("minor", "major", "adapter")
NOTE_LINES = 12


class NotNow(RuntimeError):
    """The trial could not be made now; the review is made again later."""


@dataclass
class TrialResult:
    outcome: Outcome | None
    no_trial: str = ""
    copy: list[ProbeRun] = field(default_factory=list)


class Tools(Protocol):
    notes: AppNotes | None

    async def try_copy(self, specs: list[ProbeSpec]) -> TrialResult: ...
    async def probe_running(self, specs: list[ProbeSpec]) -> list[ProbeRun]: ...
    def widens(self) -> list[str]: ...
    def rebuilt(self) -> bool:
        """Whether the takeover builds images from source again (not the bytes tried)."""
        ...

    async def scan_new(self) -> list[Seen] | None: ...
    def findings_now(self) -> list[Seen]: ...
    async def moved(self) -> list[str]: ...


@dataclass
class Context:
    review: UpdateReview
    workload: Workload
    options: UpdateOptions
    tools: Tools
    # Chosen by Zorec (`reviews.zorec`); without a model the fixed probes.
    chosen: list[ProbeSpec] | None = None


def _begin(ctx: Context, name: str) -> None:
    r = ctx.review
    step = r.at(name)
    r.step = step.n
    step.state, step.findings, step.started_at, step.ended_at = StepState.RUNNING, [], now(), None


def _end(ctx: Context, name: str, state: StepState) -> None:
    step = ctx.review.at(name)
    step.state, step.ended_at = state, now()


def _note(ctx: Context, name: str, text: str, level: str = "info") -> None:
    ctx.review.at(name).findings.append(Finding(text=text, level=level))  # type: ignore[arg-type]


def _reasons(ctx: Context, facts: Facts) -> list[Reason]:
    """The reasons these facts give, added once (a step run again repeats none)."""
    _, given = decide(facts, ctx.options)
    have = {(x.kind, x.text) for x in ctx.review.reasons}
    for reason in given:
        if (reason.kind, reason.text) not in have:
            ctx.review.reasons.append(reason)
    return given


async def found(ctx: Context) -> None:
    _begin(ctx, "found")
    for service, image in sorted(ctx.review.images.items()):
        _note(ctx, "found", tr("{service}: {image}", service=service, image=image))
    if moved := await ctx.tools.moved():
        reason = Reason(
            kind="moved",
            text=tr("The offered images moved to other bytes since they were found: {images}",
                    images=", ".join(moved)),
        )  # fmt: skip
        if reason not in ctx.review.reasons:
            ctx.review.reasons.append(reason)
        _end(ctx, "found", StepState.FAILED)
        return
    if ctx.review.kind == "major":
        _reasons(ctx, replace(FINE, major=True))
    _end(ctx, "found", StepState.OK)


def _marked(ctx: Context) -> list[str]:
    notes = ctx.tools.notes
    lines: list[str] = []
    for service, image in ctx.review.images.items():
        offered = notes.notes_for(service, image) if notes else None
        for release in offered.releases if offered else []:
            lines += [
                line.strip()
                for line in release.body.splitlines()
                if {"breaking", "migration"} & set(marks(line)) and line.strip()
            ]
    return list(dict.fromkeys(lines))


async def notes(ctx: Context) -> None:
    _begin(ctx, "notes")
    if ctx.review.model is None:
        _note(
            ctx,
            "notes",
            tr("No model read the release notes; they were marked by fixed keyword rules."),
        )
    marked = _marked(ctx)
    for line in marked[:NOTE_LINES]:
        _note(ctx, "notes", line, "attention")
    if marked and ctx.review.kind in NEWER and ctx.review.model is None:
        _reasons(ctx, replace(FINE, manual_steps=marked[:NOTE_LINES]))
    _end(ctx, "notes", StepState.ATTENTION if marked else StepState.OK)


async def function(ctx: Context) -> None:
    _begin(ctx, "function")
    specs = ctx.chosen if ctx.chosen is not None else probing.default_probes(ctx.workload)
    running = await ctx.tools.probe_running(specs)
    tried = await ctx.tools.try_copy(specs)
    outcome = tried.outcome
    if tried.no_trial:
        _note(ctx, "function", tried.no_trial, "blocker")
        _reasons(ctx, replace(FINE, trial="none", no_trial=tried.no_trial))
        _end(ctx, "function", StepState.ATTENTION)
        return
    if outcome is None or not outcome.ok:
        error = outcome.error if outcome else tr("The copy did not start.")
        _note(ctx, "function", error, "blocker")
        _reasons(ctx, replace(FINE, trial="failed"))
        _end(ctx, "function", StepState.FAILED)
        return
    for check in outcome.checks:
        _note(
            ctx,
            "function",
            tr("Check passed: {name}", name=check.get("name") or check.get("service")),
        )
    ctx.review.probes = probing.compare(running, tried.copy)
    failed = [p for p in ctx.review.probes if not p.ok_copy and p.ok_running is not False]
    for p in failed:
        _note(ctx, "function", f"{p.target}: {p.detail}", "blocker")
    _reasons(ctx, replace(FINE, probes_ok=not failed))
    _end(ctx, "function", StepState.FAILED if failed else StepState.OK)


def _key(f: Seen) -> str:
    return f.id


async def security(ctx: Context) -> None:
    _begin(ctx, "security")
    wider = ctx.tools.widens()
    if wider and "wider_rights" not in ctx.review.relied_on:
        ctx.review.relied_on.append("wider_rights")
    if ctx.review.kind == "major" and "majors" not in ctx.review.relied_on:
        ctx.review.relied_on.append("majors")
    facts = replace(FINE, wider=wider)
    if (grew := growth(facts)) is not None:
        ctx.review.at("security").findings.append(grew)
    scanned = await ctx.tools.scan_new()
    attention = bool(wider)
    if not ctx.review.images:
        _note(ctx, "security", tr("No image changes; there is nothing new to scan."))
    elif scanned is None:
        _note(
            ctx,
            "security",
            tr("The new images could not be scanned; nothing is concluded from that."),
            "attention",
        )
        attention = True
    else:
        known = {_key(f) for f in ctx.tools.findings_now() if not f.resolved_at}
        new = [f for f in scanned if f.kind == "vulnerability" and _key(f) not in known]
        for f in new:
            level = "attention" if f.severity in ("high", "critical") or f.kev else "info"
            _note(ctx, "security", f"{f.cve or f.title} ({f.severity})", level)
        facts = replace(facts, new_findings=[
            NewFinding(f.cve or f.title, str(f.severity), f.kev) for f in new
        ])  # fmt: skip
        if not new and ctx.review.images:
            _note(ctx, "security", tr("No new security findings in the new images."))
    given = _reasons(ctx, facts)
    if ctx.tools.rebuilt():
        reason = Reason(kind="rebuilt", text=tr(
            "The takeover builds its images from source again, so they may differ from "
            "the ones tried; a person decides."
        ))  # fmt: skip
        if reason not in ctx.review.reasons:
            ctx.review.reasons.append(reason)
        attention = True
    _end(ctx, "security", StepState.ATTENTION if attention or given else StepState.OK)


async def adapter(ctx: Context) -> None:
    _begin(ctx, "adapter")
    _end(ctx, "adapter", StepState.SKIPPED)


def plan(ctx: Context) -> None:
    """The verdict from the reasons the steps gave."""
    _begin(ctx, "plan")
    r = ctx.review
    if any(x.kind.startswith("failed_") or x.kind == "moved" for x in r.reasons):
        r.state = ReviewState.FAILED
    elif r.reasons:
        r.state = ReviewState.WAITS
    else:
        r.state = ReviewState.PASSED
    _end(ctx, "plan", StepState.OK)


def _skip_rest(ctx: Context, after: int) -> None:
    for step in ctx.review.steps:
        if step.n > after and step.name != "plan":
            step.state = StepState.SKIPPED


ORDER: list[tuple[str, Any]] = [
    ("found", found), ("notes", notes), ("function", function),
    ("security", security), ("adapter", adapter),
]  # fmt: skip


async def run_from(ctx: Context, n: int, saved: Any = None) -> None:
    """Run the steps from step `n` on; `saved` is awaited after every step."""
    for i, (name, step) in enumerate(ORDER, start=1):
        if i < n:
            continue
        await step(ctx)
        if saved is not None:
            await saved()
        if ctx.review.at(name).state == StepState.FAILED:
            _skip_rest(ctx, i)
            break
    plan(ctx)
    if saved is not None:
        await saved()
