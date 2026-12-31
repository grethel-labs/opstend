"""One tool for an area, and `what` says which of its tools is meant: what Zorec is shown.

A small model's window does not hold every tool of its own. The tools behind an area are
the ones the person may use, each as it was: the call is turned back into theirs before it
is carried out, so rights, checks, previews, buttons and the audit log stay where they
are. Other programs see the tools under their own names."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import replace
from importlib.resources import files
from typing import Any

from opstend.zorec.providers import ToolCall, ToolSpec

AREAS: dict[str, dict[str, Any]] = json.loads(
    files("opstend.zorec").joinpath("areas.json").read_text(encoding="utf-8")
)
_AREA_OF = {name: area for area, said in AREAS.items() for name in said["what"]}


def _values(area: str, offered: dict[str, ToolSpec]) -> dict[str, str]:
    """`what` of an area, and the tool each value means, of those offered."""
    return {what: name for name, (what, _) in AREAS[area]["what"].items() if name in offered}


# What the server checks anyway, and what every list and id say alike.
_LIMITS = ("minLength", "maxLength", "minimum", "maximum")
_PLAIN = ("id", "search", "limit")


def _short(schema: dict[str, Any], name: str = "") -> dict[str, Any]:
    """A schema in fewer words. The bridge checks the arguments, whatever the model is told."""
    found: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _LIMITS or (key == "additionalProperties" and value is False):
            continue
        if key == "description" and (name in _PLAIN or str(value).startswith("The id of the ")):
            continue
        if key == "properties":
            value = {k: _short(v, k) for k, v in value.items()}
        elif isinstance(value, dict):
            value = _short(value)
        found[key] = value
    return found


def _merged(area: str, offered: dict[str, ToolSpec], lead: str) -> ToolSpec:
    said = AREAS[area]
    lines: list[str] = []
    properties: dict[str, Any] = {}
    values = _values(area, offered)
    for what, name in values.items():
        member = offered[name].schema
        needs = member.get("required") or []
        words = said["what"][name][1]
        lines.append(f"{what}: {words}" + (f" (needs {', '.join(needs)})" if needs else ""))
        for key, schema in (member.get("properties") or {}).items():
            known = properties.setdefault(key, schema)
            if known != schema:
                # It means something else there: the line of `what` has to say it.
                properties[key] = {k: v for k, v in known.items() if k != "description"}
    # What every one of them needs, the area needs, and it is asked for first.
    needed = [list(offered[n].schema.get("required") or []) for n in values.values()]
    common = [k for k in needed[0] if all(k in other for other in needed[1:])]
    properties = {**{k: properties[k] for k in common}, **properties}
    return ToolSpec(
        area,
        f"{lead}{said['about']} " + "; ".join(lines) + ".",
        {
            "type": "object",
            "properties": {"what": {"type": "string", "enum": list(values)}, **properties},
            "required": ["what", *common],
        },
    )


def merge(specs: Sequence[ToolSpec], *, lead: str) -> list[ToolSpec]:
    """The tools as Zorec sees them. `lead`: what the offers for a change begin with, said
    once for an area instead of once for each of its tools."""
    offered = {s.name: replace(s, schema=_short(s.schema)) for s in specs}
    found, done = [], set()
    for spec in specs:
        area = _AREA_OF.get(spec.name)
        if area is None:
            found.append(offered[spec.name])
        elif area not in done:
            done.add(area)
            changes = area.startswith("prepare_")
            found.append(_merged(area, offered, lead if changes else ""))
    return found


def resolve(call: ToolCall, offered: dict[str, ToolSpec]) -> ToolCall | str:
    """The call of the tool an area's call means, or what is wrong with it."""
    if call.name not in AREAS:
        return call
    values = _values(call.name, offered)
    arguments = dict(call.arguments)
    what = arguments.pop("what", None)
    if not isinstance(what, str) or what not in values:
        return f"what is one of: {', '.join(values)}"
    name = values[what]
    own = offered[name].schema.get("properties") or {}
    others = {
        k: v
        for n in values.values()
        for k, v in (offered[n].schema.get("properties") or {}).items()
    }
    changes = call.name.startswith("prepare_")
    for key in [k for k in arguments if k in others and k not in own]:
        # Where something changes it might mean something: only what says nothing goes.
        if changes and arguments[key] not in (None, "", [], {}, others[key].get("default")):
            needs = ", ".join(offered[name].schema.get("required") or [])
            return f"{key} does not belong to what={what}: call it again without {key}" + (
                f"; it needs {needs}" if needs else ""
            )
        del arguments[key]
    return replace(call, name=name, arguments=arguments)


def renamed(text: str, specs: Sequence[ToolSpec]) -> str:
    """`text` with the names of the tools as Zorec sees them."""
    offered = {s.name: s for s in specs}
    for name, area in _AREA_OF.items():
        if name in offered:
            said = f'{area} (what="{AREAS[area]["what"][name][0]}")'
            text = re.sub(rf"\b{name}\b", said, text)
    return text
