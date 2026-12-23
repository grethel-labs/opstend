"""The page a person looks at, as Zorec's language model may see it.

The app sends the elements of the page (docs/design-element-system.md, section 8). Here is
decided what of them goes to the model, whatever the app sent:

- never the value of a secret or a password;
- of typed text only that something is there and how long it is, unless the author of the
  field allows its value or an administrator switched "share typed values" on;
- everything else after the values of the shown applications' secrets were taken out. When
  those cannot be read, only closed values (a switch, a choice, a tab) go out.

All of it is data. It goes to the model in a block of its own that no text can close, and
Zorec marks and operates only what the page holds.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from opstend.zorec.commands import REDACTED, redact

OUTLINE = 6000  # characters of the outline that go with a question
BRANCH = 4000  # characters of one `page_describe`
OPEN, CLOSE = "<page_data>", "</page_data>"
MARKS = ("important", "edited", "missing", "problem", "new", "done")

SECRET = {"secret", "password"}
CLOSED = {"switch", "choice", "tab"}
SHOWN = {"page", "section", "dialog", "fact", "list", "row", "text", "node", "progress",
         "button", "link"}  # fmt: skip
FRAME = {"section", "dialog", "list"}
STATES = {"ok", "warning", "problem", "busy", "off", "empty"}
EFFECTS = {"look", "draft", "change"}
# What stands in an address and is not typed: pages, tabs, filters and ids of the inventory.
OPEN_PARAMS = {"tab", "filter", "focus", "from", "guest", "host", "layers", "node", "operation",
               "site", "src", "dst", "type", "variant", "where", "el"}  # fmt: skip
ROOT = "page"
ENTRIES = 5000  # a page sends no more than this
LONGEST = 2000  # characters of one text that are looked at; far more than ever goes out

NO_ELEMENT = "There is no such element on this page. Use only ids from the page data."
PERSON = "Only a person may do this, never Zorec. Say so; you may mark the element instead."


class Refused(ValueError):
    """Why something cannot be done on this page, as a sentence for the model."""

    def __init__(self, reason: str, person: bool = False) -> None:
        super().__init__(reason)
        self.person = person


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [x for x in value[:ENTRIES] if isinstance(x, dict)] if isinstance(value, list) else []


def _json(value: Any) -> str:
    """Compact, and without a sign that could close the block it stands in."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e")


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


class Page:
    """What of the page may reach the model. Make it with `read`."""

    def __init__(self, known: Iterable[str], share_typed: bool, blind: bool) -> None:
        self._known = list(known)
        self._share_typed = share_typed
        self._blind = blind
        self._head: dict[str, Any] = {}
        self._entries: dict[str, dict[str, Any]] = {}
        self._parents: dict[str, str] = {}
        self._old: dict[str, Any] = {}
        self._kept_out = 0

    @classmethod
    def read(
        cls,
        raw: dict[str, Any] | None,
        known: Iterable[str] = (),
        *,
        share_typed: bool = False,
        blind: bool = False,
    ) -> Page:
        """`known`: the secret values the page could show. `blind`: they could not be read."""
        page = cls(known, share_typed, blind)
        raw = raw if isinstance(raw, dict) else {}
        params = raw.get("params")
        page._head = {
            "route": page._clean(_text(raw.get("route")), 300),
            "title": page._clean(_text(raw.get("title")), 200),
            "params": {
                page._clean(str(k), 60): page._clean(str(v), 200)
                if k in OPEN_PARAMS or share_typed
                else {"filled": len(str(v))}
                for k, v in list(params.items())[:20]
            }
            if isinstance(params, dict)
            else {},
        }
        for item in _dicts(raw.get("index")):
            page._add(item)
        # Pages that are no elements yet: what the old search found.
        page._old = {
            "keys": [
                {"key": key, "label": page._clean(_text(e.get("label")), 60)}
                for e in _dicts(raw.get("elements"))[:40]
                if (key := page._id(e.get("key")))
            ],
            "fields": [
                {
                    "name": name,
                    "label": page._clean(_text(f.get("label")), 60),
                    **page._value("choice" if f.get("closed") is True else "field", f, 60),
                }
                for f in _dicts(raw.get("fields"))[:30]
                if (name := page._id(f.get("name")))
            ],
        }
        return page

    # -- what goes out ---------------------------------------------------

    def _clean(self, text: str, limit: int) -> str:
        """Taken out first and cut afterwards: half a secret is not left at the edge."""
        if len(text) > LONGEST:  # `redact` takes long for one endless word
            edge = max(map(len, self._known), default=0)
            text = redact(text[:LONGEST], self._known)
            return text[: max(0, len(text) - edge)][:limit]
        return redact(text, self._known)[:limit]

    def _id(self, value: Any) -> str:
        """An id must stay whole to be of use; one with a secret in it stays out."""
        text = _text(value)
        return text if 0 < len(text) <= 200 and redact(text, self._known) == text else ""

    def _value(self, kind: str, item: dict[str, Any], limit: int) -> dict[str, Any]:
        value, share = item.get("value"), item.get("share")
        length = len(value) if isinstance(value, str) else _count(item.get("filled"))
        filled = {"filled": length} if length else {}
        if kind in SECRET or share == "none":
            return {}
        if kind not in CLOSED:
            open_ = share == "value" or (kind in SHOWN and share is None)
            if not open_ and not self._share_typed:
                return filled
            if self._blind:
                return {}
        if not isinstance(value, str):
            return filled
        if kind in SHOWN and len(value) <= LONGEST:
            # "Admin password: x" is told by its name, which stands beside the value.
            named = f"{_text(item.get('name'))[:200]}: {value}"
            if redact(value, self._known) == value and redact(named) != named:
                return {"value": REDACTED}
        return {"value": self._clean(value, limit)}

    def _add(self, item: dict[str, Any]) -> None:
        kind, raw_id = _text(item.get("kind")), _text(item.get("id"))
        if raw_id == ROOT or raw_id in self._entries or self._own(raw_id):
            return
        id_ = self._id(raw_id)
        if not id_ or (self._blind and kind in ("row", "node")):
            self._kept_out += 1 + _count(item.get("more"))
            return
        entry: dict[str, Any] = {
            "id": id_,
            "kind": kind if kind in SHOWN | SECRET | CLOSED | {"field", "setting"} else "field",
            "name": self._clean(_text(item.get("name")), 120),
        }
        if item.get("state") in STATES:
            entry["state"] = item["state"]
        entry |= self._value(kind, item, 400)
        marks = item.get("marks")
        if isinstance(marks, list) and (known := [m for m in MARKS if m in marks]):
            entry["marks"] = known
        if disabled := self._clean(_text(item.get("disabled")), 200):
            entry["disabled"] = disabled
        can, choices = {}, []
        for action in _dicts(item.get("actions"))[:10]:
            effect = action.get("effect")
            if effect not in EFFECTS:
                continue
            by_person = action.get("by") == "person" or kind in SECRET
            can[_text(action.get("name"))[:60]] = "only a person" if by_person else effect
            if isinstance(given := action.get("choices"), list):
                choices = [self._clean(str(c), 100) for c in given[:50]]
        if can:
            entry["can"] = can
        if choices:
            entry["choices"] = choices
        if more := _count(item.get("more")):
            entry["more"] = more
        self._entries[id_] = entry
        self._parents[id_] = _text(item.get("parent"))

    @staticmethod
    def _own(id_: str) -> bool:
        """Zorec's own window: not part of the page, and nothing he may press himself."""
        return id_ == "zorec" or id_.startswith("zorec/")

    def _above(self, id_: str) -> list[str]:
        out: list[str] = []
        while (id_ := self._parents.get(id_, "")) in self._entries and id_ not in out:
            out.append(id_)
        return out

    def _rank(self, id_: str) -> int:
        """What goes out first when there is no room for everything."""
        kinds = {self._entries[x]["kind"] for x in [id_, *self._above(id_)]}
        if "dialog" in kinds:
            return 0
        if kinds & {"row", "node"}:
            return 4
        if id_.startswith("nav/"):
            return 2
        kind = self._entries[id_]["kind"]
        return 1 if kind in FRAME or kind not in SHOWN - {"button", "link"} else 3

    def _fit(self, ids: list[str], head: dict[str, Any], limit: int, detail: bool) -> str:
        def shown(id_: str) -> dict[str, Any]:
            entry = dict(self._entries[id_])
            if not detail:
                entry.pop("choices", None)
                entry.pop("disabled", None)
                if "value" in entry:
                    entry["value"] = entry["value"][:80]
            # Most ids say where they stand; only the others name their parent.
            parent = self._parents[id_]
            if parent in self._entries and not id_.startswith(parent + "/"):
                entry["in"] = parent
            return entry

        entries = {id_: shown(id_) for id_ in ids}
        order = sorted(ids, key=self._rank) if len(ids) < 2 or ids[0] not in self._above(ids[1]) \
            else [ids[0], *sorted(ids[1:], key=self._rank)]  # fmt: skip
        room, keep = limit - len(_json(head)) - 40, 0
        for id_ in order:
            room -= len(_json(entries[id_])) + 1
            if room < 0:
                break
            keep += 1
        while True:
            taken = set(order[:keep])
            left: dict[str, int] = {}
            for id_ in order[keep:]:
                holder = next((x for x in self._above(id_) if x in taken), "")
                left[holder] = left.get(holder, 0) + 1 + entries[id_].get("more", 0)
            out = [
                {**entries[i], "more": entries[i].get("more", 0) + left[i]}
                if i in left
                else entries[i]
                for i in ids
                if i in taken
            ]
            more = left.get("", 0) + (self._kept_out if head else 0)
            text = _json({**head, "elements": out, **({"more": more} if more else {})})
            if len(text) <= limit or not keep:
                return text
            keep -= 1

    def outline(self, limit: int = OUTLINE) -> str:
        """The page in at most `limit` characters: its parts and lists, every control with what
        it can do, then the facts and rows there is room for. The rest is counted (`more`)."""
        head = {k: v for k, v in {**self._head, **self._old}.items() if v}
        for key in ("keys", "fields", "params", "title", "route"):  # never more than half
            if len(_json(head)) > limit // 2:
                head.pop(key, None)
        return self._fit(list(self._entries), head, limit, detail=False)

    def describe(self, id_: str) -> str:
        """One element with everything in it, in at most `BRANCH` characters."""
        if id_ == ROOT:
            return self._fit(list(self._entries), {"page": ROOT}, BRANCH, detail=True)
        self._entry(id_)
        inside = [x for x in self._entries if x != id_ and id_ in self._above(x)]
        return self._fit([id_, *inside], {}, BRANCH, detail=True)

    def block(self, limit: int = OUTLINE) -> str:
        return f"{OPEN}\n{self.outline(limit)}\n{CLOSE}"

    def __bool__(self) -> bool:
        return bool(self._entries or any(self._head.values()) or any(self._old.values()))

    # -- what Zorec may do -------------------------------------------------

    def _entry(self, id_: str) -> dict[str, Any]:
        found = self._entries.get(id_)
        if found is None:
            raise Refused(NO_ELEMENT)
        return found

    def mark(self, id_: str, kind: str, *, moved: bool) -> None:
        """`moved`: another page was opened before, so only the app knows its elements."""
        if kind not in MARKS:
            raise Refused(f"The kind of a mark is one of: {', '.join(MARKS)}.")
        if self._own(id_):
            raise Refused(NO_ELEMENT)
        if not moved:
            self._entry(id_)

    def fill(self, id_: str) -> None:
        """An older way to fill in: names of fields the page data does not know pass, and
        the app looks for them. What it knows must be for Zorec to fill."""
        found = self._entries.get(id_)
        if self._own(id_):
            raise Refused(NO_ELEMENT)
        if found and "only a person" in found.get("can", {}).values():
            raise Refused(PERSON, person=True)

    def invoke(
        self, id_: str, action: str, *, may_change: bool, moved: bool, touched: bool = False
    ) -> str:
        """The effect of an action Zorec may trigger, or `Refused` with the reason. After
        `moved` the effect is not known here (""). `touched`: he did something on this page
        in the same answer, which may have switched on what was off; the app looks again."""
        if self._own(id_):
            raise Refused(NO_ELEMENT)
        if moved:
            return ""
        found = self._entry(id_)
        effect = found.get("can", {}).get(action)
        if effect is None:
            raise Refused(f"This element does not offer that. It offers: "
                          f"{', '.join(found.get('can', {})) or 'nothing'}.")  # fmt: skip
        if effect == "only a person":
            raise Refused(PERSON, person=True)
        if found.get("disabled") and not touched:
            raise Refused(str(found["disabled"]))
        if effect == "change" and not may_change:
            raise Refused("Read-only mode: changes need the “Change” mode of this window.")
        return str(effect)
