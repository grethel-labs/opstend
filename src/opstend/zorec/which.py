"""Which application or VM a change is for: did the person name the one the model chose?

A small model picks a wrong one where a person said "the media thing". OpsTend checks it
without the model: names, ids, catalog titles and categories against what was said."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

# Changing tools whose `id` is an application or a VM, and the list that holds them.
TARGETS = {
    "prepare_application_action": "list_applications",
    "prepare_application_settings": "list_applications",
    "prepare_application_egress": "list_applications",
    "prepare_update_review": "list_applications",
    "prepare_vm_or_container_action": "list_vms_and_containers",
}
MOST = 5  # others a person is offered
# Words of names that say what a thing is, not which one.
_PLAIN = {"application", "server", "service", "library", "sandbox", "broker", "test"}
# What takes something away: nothing is offered for one the person did not name.
_TAKES = {"stop", "close", "remove", "delete_backup", "restore", "recover", "sandbox"}


def takes_away(tool: str, arguments: dict[str, Any]) -> bool:
    action = arguments.get("action")
    if tool == "prepare_application_action":
        return action in _TAKES
    if tool == "prepare_vm_or_container_action" and action == "power":
        params = arguments.get("params")
        return not isinstance(params, dict) or params.get("action") != "start"
    return False


def _words(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", str(text).casefold()))


@dataclass(frozen=True)
class _Hit:
    """One place in a text where an entry is meant."""

    start: int  # words
    end: int
    level: int  # 3 its name or id, 2 a word of its name, 1 its category
    length: int  # of what matched
    id: str

    def covers(self, other: _Hit) -> bool:
        """Whether this one says more at the same place: "speech lab" over "speech"."""
        mine = (self.end - self.start, self.level, self.length)
        its = (other.end - other.start, other.level, other.length)
        return self.start <= other.start and other.end <= self.end and mine > its


def _hits(said: str, entries: Sequence[dict[str, Any]]) -> list[_Hit]:
    told = _words(said).split()
    found: list[_Hit] = []

    def whole(phrase: str, level: int, ident: str) -> None:
        words = phrase.split()
        found.extend(
            _Hit(at, at + len(words), level, len(phrase), ident)
            for at in range(len(told))
            if words and told[at : at + len(words)] == words
        )

    for entry in entries:
        for key in ("name", "id"):
            whole(_words(entry.get(key, "")), 3, entry["id"])
        parts = {
            part
            for k in ("name", "id", "adapter", "title")
            for part in _words(entry.get(k, "")).split()
            if len(part) >= 4 and part not in _PLAIN
        }
        found.extend(
            _Hit(at, at + 1, 2, len(part), entry["id"])
            for at, word in enumerate(told)
            for part in parts
            if len(word) >= 4 and (word.startswith(part) or part.startswith(word))
        )
        if len(category := _words(entry.get("category", ""))) >= 4:
            whole(category, 1, entry["id"])
    return found


def _score(said: str, entry: dict[str, Any]) -> tuple[int, int]:
    """How well `said` names an entry; (0, 0) not at all. Prefers the longer match."""
    return max(((h.level, h.length) for h in _hits(said, [entry])), default=(0, 0))


def _names(said: str, entries: Sequence[dict[str, Any]], by_person: bool) -> set[str]:
    """Every entry a text means. Zorec's own answers count with full names only."""
    said = said.split("\n\n$ ")[0]  # what a command printed is data, not the person's word
    if by_person and (picked := re.search(r"\(([^()]+)\)\s*$", said)):
        # The question a choice sends ends with the name that was chosen.
        word = _words(picked[1])
        ids = {e["id"] for e in entries for k in ("name", "id") if _words(e.get(k, "")) == word}
        if len(ids) == 1:
            return ids
    hits = _hits(said, entries)
    if not by_person:
        hits = [h for h in hits if h.level == 3]
    told = [h for h in hits if not any(other.covers(h) for other in hits)]
    full = {h.id for h in told if h.level == 3}
    # "the media server Jellyfin": a word that fits the one named in full adds nothing.
    explained = {(h.start, h.end) for h in hits if h.id in full}
    return full | {h.id for h in told if (h.start, h.end) not in explained}


def named(
    turns: Sequence[tuple[bool, str]],
    chosen: str,
    entries: Sequence[dict[str, Any]],
    takes: bool = False,
) -> bool:
    """Whether what was said means `chosen`. `turns` are (by the person, text), newest
    first: the newest that names anything decides, and must name one. A list in an answer
    of Zorec's is no choice, and its word alone does not take anything away."""
    if len(entries) < 2:
        return True
    for by_person, said in turns:
        ids = _names(said, entries, by_person)
        if not ids or (not by_person and len(ids) > 1):
            continue
        return ids == {chosen} and (by_person or not takes)
    return False


def _meant(said: str, entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    hits = [(s, e) for e in entries if (s := _score(said, e))[0]]
    return [e for _, e in sorted(hits, key=lambda h: h[0], reverse=True)]


def others(said: str, chosen: str, entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The others that come into question: those said, else any."""
    rest = [e for e in entries if e["id"] != chosen]
    return (_meant(said, rest) or rest)[:MOST]


def choices(said: str, chosen: str, entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """What to choose from where there is no button: the chosen one is one of them."""
    first = sorted(entries, key=lambda e: e["id"] != chosen)
    return (_meant(said, first) or first)[:MOST]


def label(entry: dict[str, Any], entries: Sequence[dict[str, Any]]) -> tuple[str, str]:
    """What a choice shows and what it puts at the end of the question: the name, and
    where another one has it too, the id."""
    name = str(entry.get("name") or entry["id"])
    if sum(_words(e.get("name", "")) == _words(name) for e in entries) < 2:
        return name, name
    return f"{name} ({entry['id']})", str(entry["id"])


def found_alone(arguments: dict[str, Any], result: str, entries: Sequence[dict[str, Any]]) -> str:
    """The id a search left alone, when it searched for something else than a name: "the
    one that failed". A search for a name would only repeat the model's guess."""
    search = str(arguments.get("search") or "")
    try:
        found = json.loads(result)
        (only,) = found["entries"]
        if not search or found["total"] != 1:
            return ""
        entry = next(e for e in entries if e["id"] == only["id"])
    except (ValueError, KeyError, TypeError, StopIteration):
        return ""
    return "" if _score(search, entry)[0] else str(entry["id"])
