"""The model's three bounded tasks in a review, each a form (docs/design-autonomous-updates.md,
"What Zorec may do"): read the release notes, choose probes from fixed kinds, judge the
copy's logs.

An answer counts only where it can be checked: an item of the notes form must quote a line
of the notes (or a part of one), a line of the log judgement must occur in the logs, a
probe must pass `probes.validate`. Anything else is dropped. None of these answers can make an update pass
that the rules would hold: the fixed keyword rules mark the notes with or without a model,
whatever the model names in them makes it wait too, the log judgement can make it wait,
and probes only test more.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from opstend.workloads.models import Workload
from opstend.workloads.reviews import model_io
from opstend.workloads.reviews.probes import MOST, ProbeSpec, validate
from opstend.zorec.providers import Provider

NOTES_CHARS = 12_000
# All releases together: what fits a small model's context beside the task and its answer.
ALL_NOTES_CHARS = 24_000
LOG_CHARS = 6_000
ITEMS = 12
# The shortest part of a line that counts as a quote of it.
QUOTE_CHARS = 12
_MARKDOWN = re.compile(r"[*_`]+")
_BULLET = re.compile(r"^(?:[-+>#]+\s+)+")


class _Form(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Item(_Form):
    text: str = Field(max_length=300)
    line: str = Field(max_length=500)


class NotesForm(_Form):
    breaking: list[Item] = Field(default_factory=list, max_length=ITEMS)
    manual_steps: list[Item] = Field(default_factory=list, max_length=ITEMS)
    new_settings: list[Item] = Field(default_factory=list, max_length=ITEMS)
    moved: list[Item] = Field(default_factory=list, max_length=ITEMS)
    migrations: list[Item] = Field(default_factory=list, max_length=ITEMS)


class ProbeList(_Form):
    probes: list[dict[str, Any]] = Field(default_factory=list, max_length=MOST)


class LogJudgement(_Form):
    ok: bool
    lines: list[str] = Field(default_factory=list, max_length=ITEMS)


NOTES = (
    "[task: notes] You read the release notes of an application update for an operator. "
    "List what changes for someone running it: breaking changes, steps a person must do by "
    "hand, new settings that must be set, things that moved, data migrations. Name a step or a "
    'setting also when only some installations need it ("set X to keep Y", "if you use Z, '
    'change W"), and every order of steps (one thing to do before another). They often stand '
    "at the end of a line about something else, such as a new feature or a security fix. "
    "When in doubt, name it: a person decides. For every "
    "item give a short text and the exact line of the notes it comes from. Leave a list "
    "empty when the notes name nothing for it."
)
PROBES = (
    "[task: probes] You choose probes that try an updated application the way a person "
    "would. Kinds: http (a GET to a port of one of its services, with an expected status "
    "and an optional text to find), tcp (a port answers), page (the start page and the "
    "links it names), same (a GET whose answer must look the same on the running version "
    "and on the copy). Use only the services and ports listed. At most twenty."
)
LOGS = (
    "[task: logs] You judge the logs of an updated application that was started on a copy. "
    "Say ok false only for errors that show it does not work; quote each such line exactly."
)


def _lines(text: str) -> set[str]:
    return {line.strip() for line in text.splitlines() if line.strip()}


def _plain(line: str) -> str:
    """A line without its bullet and Markdown emphasis, for comparing a quote with it."""
    return " ".join(_MARKDOWN.sub("", _BULLET.sub("", line.strip())).split())


def kept(form: NotesForm, notes: str) -> NotesForm:
    """The form with only the items that quote a real line of the notes, or a part of one
    (models leave out the bullet, the bold print or the sentence before); each then names
    the whole line."""
    real = [line.strip() for line in notes.splitlines() if line.strip()]
    plain = [(_plain(line), line) for line in real]

    def quoted(item: Item) -> str | None:
        line = item.line.strip()
        if line in real:
            return line
        part = _plain(line)
        if len(part) < QUOTE_CHARS:
            return None
        return next((whole for text, whole in plain if part in text), None)

    def keep(items: list[Item]) -> list[Item]:
        return [i.model_copy(update={"line": line}) for i in items if (line := quoted(i))]

    return NotesForm(**{name: keep(getattr(form, name)) for name in NotesForm.model_fields})


def share(notes: dict[str, str]) -> int:
    """How many characters of each release the model gets."""
    return min(NOTES_CHARS, ALL_NOTES_CHARS // max(1, len(notes)))


async def read_notes(provider: Provider, notes: dict[str, str]) -> NotesForm | None:
    """`notes`: label → text of one release's notes."""
    if not notes:
        return NotesForm()
    material = "\n\n".join(
        model_io.fenced(label, text, share(notes)) for label, text in notes.items()
    )
    form = await model_io.ask_form(provider, NOTES, material, NotesForm)
    return kept(form, "\n".join(notes.values())) if form is not None else None


def _shape(w: Workload) -> str:
    """What the adapter says about the application: its services, ports and checks. It comes
    from the approved adapter, not from outside."""
    lines = [
        f"service {s.name}: ports {', '.join(str(p.container) for p in s.ports) or 'none'}"
        for s in w.services
    ]
    lines += [
        f"check of {t.get('service')}: port {t.get('port')}, path {t.get('path')}"
        for t in w.tests
        if t.get("port")
    ]
    return "\n".join(lines)


async def choose_probes(
    provider: Provider, w: Workload, form: NotesForm | None
) -> list[ProbeSpec] | None:
    material = f"The application {w.name}:\n{_shape(w)}"
    if form is not None:
        named = [
            i.text for name in ("breaking", "moved", "new_settings") for i in getattr(form, name)
        ]
        if named:
            material += "\n\nThe release notes name:\n" + model_io.fenced(
                "notes form", "\n".join(named), NOTES_CHARS
            )
    answer = await model_io.ask_form(provider, PROBES, material, ProbeList)
    return validate(answer.probes, w) if answer is not None else None


async def judge_logs(provider: Provider, logs: dict[str, str]) -> LogJudgement | None:
    """The judgement with only the lines that occur in the logs; `ok` stays false only
    when one of them is left."""
    if not any(text.strip() for text in logs.values()):
        return LogJudgement(ok=True)
    material = "\n\n".join(
        model_io.fenced(f"logs {service}", text[-LOG_CHARS:], LOG_CHARS)
        for service, text in sorted(logs.items())
    )
    answer = await model_io.ask_form(provider, LOGS, material, LogJudgement)
    if answer is None:
        return None
    real = _lines("\n".join(logs.values()))
    lines = [line.strip() for line in answer.lines if line.strip() in real]
    return LogJudgement(ok=answer.ok or not lines, lines=lines)
