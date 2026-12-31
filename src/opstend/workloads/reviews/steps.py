"""The six steps of a review, in their fixed part (without a model).

Each step writes its findings and the reasons it gives for the verdict into the review,
which is stored after every step: a new leader starts the step under way again and reads
what the steps before it found from the document. The verdict (step 6) follows from the
reasons by fixed rules (`verdict.decide`)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol

from opstend.core.models import Finding as Seen
from opstend.i18n import joined, tr, trn
from opstend.workloads.models import UpdateOptions, UpdatePolicy, Workload
from opstend.workloads.reviews import adapt, prompts
from opstend.workloads.reviews import probes as probing
from opstend.workloads.reviews.model import (
    AdapterChange,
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
    from opstend.workloads.catalog import Adapter
    from opstend.zorec.providers import Provider

FINE = Facts(trial="ok", checks_ok=True, probes_ok=True)
# Kinds whose lines marked by the keyword rules wait for a person, whatever a model says.
# Fixes install by themselves under the rule `automatic` too, so there a marked line only
# draws attention; what a model names waits for every kind.
NEWER = ("minor", "major", "adapter")
NOTE_LINES = 12


class NotNow(RuntimeError):
    """The trial could not be made now; the review is made again later."""


class NoRoom(NotNow):
    """The server has no memory for the copy. The review job fails with this, so that the
    pause between failed jobs holds the next one back."""


@dataclass
class TrialResult:
    outcome: Outcome | None
    no_trial: str = ""
    copy: list[ProbeRun] = field(default_factory=list)
    # What it ran that was built from source (`UpdateReview.tried`, `.basis`).
    tried: dict[str, str] = field(default_factory=dict)
    basis: str = ""


class Tools(Protocol):
    notes: AppNotes | None

    @property
    def current(self) -> Adapter | None:
        """What a draft adapts; None: nothing to adapt."""

    async def adapt(self, adapter: Adapter, key: str) -> None:
        """Keep the draft under `key` and try, scan and compare with it from now on."""

    async def no_room(self) -> str:
        """Why the server has no memory for a copy just now, "" where it has or that
        cannot be told. Asked before anything is read or asked."""
        ...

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
    # Given only to the fixed probes; None: the fixed ones, plus what the model chooses.
    chosen: list[ProbeSpec] | None = None
    # Zorec's model (`model_io.provider_for`); None reviews without one.
    model: Provider | None = None
    # What the model read in the notes, for choosing probes.
    form: prompts.NotesForm | None = None
    # What the failed trial said, for a draft of the adapter.
    failure: str = ""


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


def _releases(ctx: Context) -> dict[str, str]:
    """The offered releases' notes: "<service> <tag>" → text."""
    notes = ctx.tools.notes
    out: dict[str, str] = {}
    for service, image in sorted(ctx.review.images.items()):
        offered = notes.notes_for(service, image) if notes else None
        for release in offered.releases if offered else []:
            out[f"{service} {release.tag}"] = release.body
    return out


def _unread(ctx: Context) -> list[str]:
    """What of the release notes nobody read: neither the rules nor a model saw it."""
    out: list[str] = []
    for service, image in sorted(ctx.review.images.items()):
        offered = ctx.tools.notes.notes_for(service, image) if ctx.tools.notes else None
        if offered is None:
            continue
        if cut := [r.tag for r in offered.releases if r.cut]:
            out.append(
                tr(
                    "The release notes of {service} are longer than OpsTend keeps; the end "
                    "was not read: {releases}.",
                    service=service,
                    releases=", ".join(cut),
                )
            )
        if offered.more:
            out.append(
                trn(
                    "The notes of {count} release of {service} in between were not read.",
                    "The notes of {count} releases of {service} in between were not read.",
                    count=offered.more,
                    service=service,
                )
            )
        elif offered.gap:
            out.append(
                tr(
                    "The list of releases of {service} may lack older releases in between; "
                    "their notes were not read.",
                    service=service,
                )
            )
    return out  # fmt: skip


def _missing(ctx: Context) -> list[str]:
    """Services with a new version whose release notes were not found."""
    found = _releases(ctx)
    services = [
        s for s in sorted(ctx.review.images)
        if not any(k.startswith(f"{s} ") and text.strip() for k, text in found.items())
    ]  # fmt: skip
    if ctx.review.kind == "rebuild":
        return []  # the same version, built again
    if ctx.review.kind == "adapter" and len(services) < len(ctx.review.images):
        return []  # an adapter names every image, also those that stay
    return services


def _marked(ctx: Context) -> list[str]:
    lines = [
        line.strip()
        for body in _releases(ctx).values()
        for line in body.splitlines()
        if {"breaking", "migration"} & set(marks(line)) and line.strip()
    ]
    return list(dict.fromkeys(lines))


def _answered(ctx: Context) -> None:
    """The review used an answer of the model: only then does the report name it."""
    if ctx.model is not None:
        ctx.review.model = ctx.model.model


def _by_rules(ctx: Context, form: prompts.NotesForm | None = None) -> None:
    """End step 2: what the fixed keyword rules mark, together with what the model named.
    The model adds to the rules; its silence about a marked line changes nothing. A marked
    line waits for a person, also in a fix unless the switch `marked_fixes` is on."""
    settings = [i.line for i in form.new_settings] if form else []
    named = [
        i.line
        for i in (
            [*form.breaking, *form.manual_steps, *form.moved, *form.migrations] if form else []
        )
    ]
    marked = [line for line in _marked(ctx) if line not in {*settings, *named}][:NOTE_LINES]
    for line in marked:
        _note(ctx, "notes", line, "attention")
    unread = _unread(ctx)
    for text in unread:
        _note(ctx, "notes", text, "attention")
    if missing := _missing(ctx):
        _note(ctx, "notes", tr("No release notes were found for {services}, so none were read.",
                               services=", ".join(missing)))  # fmt: skip
    fix = ctx.review.kind not in NEWER
    ctx.review.despite_marks = bool(fix and marked and ctx.options.marked_fixes)
    if fix and marked:
        _note(ctx, "notes", tr(
            "Marked by keyword rules only; the rule takes marked fixes over, so these lines "
            "do not make it wait."
        ) if ctx.review.despite_marks else tr(
            "Marked by keyword rules; the rule lets marked fixes wait for a person."
        ))  # fmt: skip
    by_hand = [*named, *([] if ctx.review.despite_marks else marked)]
    given = _reasons(ctx, replace(
        FINE,
        manual_steps=[line for line in dict.fromkeys(by_hand) if line not in settings],
        new_required_settings=list(dict.fromkeys(settings)),
        unread=unread,
    ))  # fmt: skip
    if fix:
        only_marked = {x.text for x in decide(replace(FINE, manual_steps=marked), ctx.options)[1]}
        for reason in ctx.review.reasons:
            if reason in given and reason.text in only_marked:
                reason.marked = True
    seen = marked or named or settings or unread
    _end(ctx, "notes", StepState.ATTENTION if seen else StepState.OK)


async def notes(ctx: Context) -> None:
    _begin(ctx, "notes")
    if ctx.model is None:
        _note(
            ctx,
            "notes",
            tr("No model read the release notes; they were marked by fixed keyword rules."),
        )
        _by_rules(ctx)
        return
    releases = _releases(ctx)
    form = await prompts.read_notes(ctx.model, releases)
    if form is None:
        _note(
            ctx,
            "notes",
            tr(
                "The model's reading could not be used; the notes were marked by fixed keyword rules."
            ),
        )
        _by_rules(ctx)
        return
    if releases:
        _answered(ctx)
    limit = prompts.share(releases)
    if long := [label for label, text in releases.items() if len(text) > limit]:
        _note(ctx, "notes", trn(
            "The model read only the first {count} character of {releases}; the keyword rules "
            "read all that OpsTend keeps.",
            "The model read only the first {count} characters of {releases}; the keyword rules "
            "read all that OpsTend keeps.", count=limit, releases=", ".join(long),
        ))  # fmt: skip
    ctx.form = form
    for name, label in (
        ("breaking", tr("Breaking")), ("manual_steps", tr("By hand")),
        ("new_settings", tr("New setting")), ("moved", tr("Moved")),
        ("migrations", tr("Migration")),
    ):  # fmt: skip
        for item in getattr(form, name):
            _note(ctx, "notes", f"{label}: {item.text} ({item.line})", "attention")
    _by_rules(ctx, form)


async def _probes(ctx: Context) -> list[ProbeSpec]:
    fixed = probing.default_probes(ctx.workload)
    if ctx.chosen is not None:
        return ctx.chosen
    if ctx.model is None:
        return fixed
    picked = await prompts.choose_probes(ctx.model, ctx.workload, ctx.form)
    if picked is None:
        _note(ctx, "function", tr("The model's probes could not be used; the fixed probes ran."))
        return fixed
    _answered(ctx)
    out: list[ProbeSpec] = []
    for spec in [*fixed, *picked]:
        if spec not in out:
            out.append(spec)
    return out[: probing.MOST]


async def _logs(ctx: Context, outcome: Outcome) -> bool:
    """Whether the model found errors in the copy's logs, quoting real lines."""
    if ctx.model is None or not any(text.strip() for text in outcome.logs.values()):
        return False  # no model, or nothing to judge
    judged = await prompts.judge_logs(ctx.model, outcome.logs)
    if judged is None:
        _note(ctx, "function", tr("The model's judgement of the logs could not be used."))
        return False
    _answered(ctx)
    if judged.ok:
        _note(ctx, "function", tr("The model found no errors in the copy's logs."))
        return False
    for line in judged.lines:
        _note(ctx, "function", line, "attention")
    reason = Reason(
        kind="other",
        text=tr(
            "The model found errors in the copy's logs: {lines}", lines="; ".join(judged.lines)
        ),
    )
    if reason not in ctx.review.reasons:
        ctx.review.reasons.append(reason)
    return True


async def function(ctx: Context) -> None:
    _begin(ctx, "function")
    specs = await _probes(ctx)
    running = await ctx.tools.probe_running(specs)
    tried = await ctx.tools.try_copy(specs)
    outcome = tried.outcome
    worked = outcome is not None and outcome.ok and not tried.no_trial
    ctx.review.tried = tried.tried if worked else {}
    ctx.review.basis = tried.basis if worked else ""
    if tried.no_trial:
        _note(ctx, "function", tried.no_trial, "blocker")
        _reasons(ctx, replace(FINE, trial="none", no_trial=tried.no_trial))
        _end(ctx, "function", StepState.ATTENTION)
        return
    if outcome is None or not outcome.ok:
        error = outcome.error if outcome else tr("The copy did not start.")
        _note(ctx, "function", error, "blocker")
        logs = "\n".join(
            f"{k}: {v[-1500:]}" for k, v in sorted((outcome.logs if outcome else {}).items())
        )
        ctx.failure = joined([error.strip(), logs.strip()], "\n")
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
    ctx.failure = "\n".join(f"{p.target}: {p.detail}" for p in failed)
    _reasons(ctx, replace(FINE, probes_ok=not failed))
    if failed:
        _end(ctx, "function", StepState.FAILED)
        return
    logs_bad = await _logs(ctx, outcome)
    _end(ctx, "function", StepState.ATTENTION if logs_bad else StepState.OK)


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
    # The rule `autonomous` installs the very images its trial ran; every other takeover
    # builds them again where they are missing.
    bound = ctx.workload.updates == UpdatePolicy.AUTONOMOUS and bool(ctx.review.tried)
    if ctx.tools.rebuilt() and not bound:
        reason = Reason(kind="rebuilt", text=tr(
            "The takeover builds its images from source again, so they may differ from "
            "the ones tried; a person decides."
        ))  # fmt: skip
        if reason not in ctx.review.reasons:
            ctx.review.reasons.append(reason)
        attention = True
    _end(ctx, "security", StepState.ATTENTION if attention or given else StepState.OK)


async def adapter(ctx: Context) -> None:
    """Nothing to adapt: step 3 passed (or the review has no model)."""
    if ctx.review.at("adapter").state in (StepState.CHANGED, StepState.FAILED):
        return  # adapted after step 3 already
    _begin(ctx, "adapter")
    _end(ctx, "adapter", StepState.SKIPPED)


async def adapting(ctx: Context, saved: Any = None) -> bool:
    """After a failed step 3: drafts of the adapter until the copy passes with one (at
    most `adapt.MOST`). True when one did; step 3 then stands as it ran with the draft."""
    current = getattr(ctx.tools, "current", None)
    if ctx.model is None or current is None:
        return False
    _begin(ctx, "adapter")
    r = ctx.review
    done = r.adapter.drafts if r.adapter else 0
    for n in range(done + 1, adapt.MOST + 1):
        key = f"{r.id}:{n}"
        r.adapter = AdapterChange(
            version=adapt.version_for(current.version, n), pending=key, drafts=n
        )
        drafted = await adapt.draft(ctx.model, r, ctx.workload, current, ctx.form, ctx.failure, n)
        if drafted.adapter is None:
            for problem in drafted.problems[:5]:
                _note(ctx, "adapter", tr("Draft {n}: {problem}", n=n, problem=problem), "attention")
            continue
        _answered(ctx)
        await ctx.tools.adapt(drafted.adapter, key)
        r.adapter.diff = adapt.diff(current, drafted.adapter)
        _note(ctx, "adapter", tr("Draft {n}: {version}", n=n, version=drafted.adapter.version))
        # The failure of the copy before belongs to the definition it replaces.
        r.reasons = [x for x in r.reasons if not x.kind.startswith("failed_")]
        if saved is not None:
            await saved()
        await function(ctx)
        if ctx.review.at("function").state != StepState.FAILED:
            _end(ctx, "adapter", StepState.CHANGED)
            r.step = ctx.review.at("security").n
            return True
        r.step = ctx.review.at("adapter").n
    _end(ctx, "adapter", StepState.FAILED)
    return False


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
        if step.n > after and step.name != "plan" and step.state != StepState.FAILED:
            step.state = StepState.SKIPPED


ORDER: list[tuple[str, Any]] = [
    ("found", found), ("notes", notes), ("function", function),
    ("security", security), ("adapter", adapter),
]  # fmt: skip


async def run_from(ctx: Context, n: int, saved: Any = None) -> None:
    """Run the steps from step `n` on; `saved` is awaited after every step."""
    if n <= 2:
        ctx.review.model = None  # nothing read yet; `_answered` names it
    for i, (name, step) in enumerate(ORDER, start=1):
        if i < n:
            continue
        await step(ctx)
        if saved is not None:
            await saved()
        if ctx.review.at(name).state == StepState.FAILED:
            if name == "function" and await adapting(ctx, saved):
                continue
            _skip_rest(ctx, i)
            break
    plan(ctx)
    if saved is not None:
        await saved()
