"""Which application or VM a change is for: did the person name the one the model chose?

A small model picks a wrong one where a person said "the media thing". OpsTend checks it
without the model: names, ids, catalog titles and categories against what was said."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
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


def _score(said: str, entry: dict[str, Any]) -> tuple[int, int]:
    """How well `said` names an entry: (3, …) its name or id, (2, …) a word of its name,
    (1, …) its category; (0, 0) not at all. The second number prefers the longer match."""
    text = f" {_words(said)} "
    names = [_words(entry.get(k, "")) for k in ("name", "id")]
    if full := [len(n) for n in names if n and f" {n} " in text]:
        return 3, max(full)
    told = text.split()
    parts = {
        part
        for k in ("name", "id", "adapter", "title")
        for part in _words(entry.get(k, "")).split()
        if len(part) >= 4 and part not in _PLAIN
    }
    close = [p for p in parts for w in told if len(w) >= 4 and (w.startswith(p) or p.startswith(w))]
    if close:
        return 2, max(map(len, close))
    category = _words(entry.get("category", ""))
    if len(category) >= 4 and f" {category} " in text:
        return 1, len(category)
    return 0, 0


def named(said: str, chosen: str, entries: Sequence[dict[str, Any]]) -> bool:
    """Whether what was said means `chosen` and no other as well."""
    if len(entries) < 2:
        return True
    scores = {e["id"]: _score(said, e) for e in entries}
    mine = scores.pop(chosen, (0, 0))
    return mine[0] > 0 and all(mine > other for other in scores.values())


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
