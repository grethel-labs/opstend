"""OpsTend's own line under an answer from which nothing arose, although a change was asked
for or the text says that it happened. Decided without the model."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from functools import cache
from importlib import resources
from typing import TYPE_CHECKING, Any

from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.zorec.assistant import Answer

SHORT = 4  # words a consent has at most


@cache
def _words() -> dict[str, Any]:
    return dict(json.loads(resources.files(__package__).joinpath("notice_words.json").read_text()))


def _split(text: str) -> list[str]:
    return re.findall(r"[^\W\d_]+", text.casefold())


def _any(told: Sequence[str], words: Sequence[str], endings: Sequence[str]) -> bool:
    folded = [w.casefold() for w in words]  # as `told` is, which also writes a sharp s as two
    stems = tuple(w[:-1] for w in folded if w.endswith("*"))
    whole = {w + e for w in folded if not w.endswith("*") for e in endings}
    return any(word in whole or (stems and word.startswith(stems)) for word in told)


def _tables(lang: str) -> list[dict[str, Any]]:
    """The language's words, and English ones, which people mix in."""
    words = _words()
    return [words[name] for name in dict.fromkeys((lang, "en")) if name in words]


def wants_change(question: str, lang: str, history: Sequence[dict[str, str]]) -> bool:
    told = _split(question)
    if any(_any(told, t["ask"], t["endings"]) for t in _tables(lang)):
        return True
    answered = any(turn.get("role") == "assistant" for turn in history)
    return answered and 0 < len(told) <= SHORT and any(told[0] in t["yes"] for t in _tables(lang))


def claims(text: str, lang: str) -> bool:
    """Whether a text says that something was done."""
    told = _split(text)
    return any(_any(told, t["done"], [""]) for t in _tables(lang))


def arose(answer: Answer) -> bool:
    """Whether the answer holds something that changes, or that a person presses to."""
    return bool(
        answer.actions
        or any(c.get("decision") != "blocked" for c in answer.commands)
        or any(u.kind == "fill" or u.changes for u in answer.ui)
    )


def line(question: str, lang: str, history: Sequence[dict[str, str]], answer: Answer) -> str:
    """The line for this answer, "" where none belongs. It rests on what arose, never on
    what the model says it did; words only decide whether a person would expect something."""
    if arose(answer) or answer.choices:  # a choice says itself that nothing was prepared
        return ""
    claimed = answer.text if answer.source == "model" else ""
    return nothing(question, lang, history, claimed, answer.tried)


def nothing(
    question: str, lang: str, history: Sequence[dict[str, str]], claimed: str, tried: bool = False
) -> str:
    """The line where a person would expect that something arose, else ""."""
    if not (tried or wants_change(question, lang, history) or claims(claimed, lang)):
        return ""
    return tr("OpsTend changed nothing. This answer made neither a button nor a job.")
