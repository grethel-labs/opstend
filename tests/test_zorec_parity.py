"""Every address of the API has a tool, or stands in `data/zorec_parity.json` with why not."""

import json
import re
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from opstend.ai_tools.catalog import TOOLS
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime

LISTED = json.loads((Path(__file__).parent / "data/zorec_parity.json").read_text())
# How many addresses wait for a tool. Lower it with every tool added; never raise it: a new
# address gets its tool, or a reason of its own.
OPEN = 163


def _plain(entry: str) -> str:
    return re.sub(r"{[^}]*}", "{}", entry)


@pytest.fixture(scope="module")
def addresses() -> set[str]:
    app = build_app(Runtime(Config(), demo=True))
    return {
        f"{method} {route.path}"
        for route in app.routes
        if isinstance(route, APIRoute) and route.path.startswith("/api/")
        for method in route.methods
    }


def _tools() -> set[str]:
    return {_plain(f"{t.method} {t.path}") for t in TOOLS}


def _listed() -> list[str]:
    return [route for group in LISTED.values() for route in group["routes"]]


def test_every_address_has_a_tool_or_a_reason(addresses):
    tools, listed = _tools(), set(_listed())
    missing = sorted(a for a in addresses - listed if _plain(a) not in tools)
    assert missing == [], "give each a tool, or list it in data/zorec_parity.json with why not"


def test_the_list_holds_only_addresses_that_exist_and_have_no_tool(addresses):
    listed = _listed()
    assert sorted(set(listed) - addresses) == [], "these addresses are gone"
    assert sorted(a for a in listed if _plain(a) in _tools()) == [], "these have a tool now"
    assert len(listed) == len(set(listed)), "once each"


def test_every_reason_says_why_and_the_open_list_only_shrinks():
    assert all(group["why"] for group in LISTED.values())
    assert len(LISTED["open"]["routes"]) == OPEN


def test_other_ai_programs_are_offered_exactly_these_tools():
    """Programs over MCP and A2A keep the reach they have: a name that is added or goes
    is the owner's decision, not a by-product of what Zorec gets."""
    known = json.loads((Path(__file__).parent / "data/zorec_outside_tools.json").read_text())
    assert sorted(t.name for t in TOOLS) == known
