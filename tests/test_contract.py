"""1.x keeps what 1.0 offered: API operations, MCP tools, configuration and file formats (docs/compatibility.md)."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("contract", ROOT / "scripts" / "contract.py")
assert spec and spec.loader
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)
KEPT = json.loads((ROOT / "tests" / "contract" / "1.json").read_text())


def test_nothing_of_1_0_was_taken_away() -> None:
    now, cfg = contract.api_now(), contract.config_now()
    assert contract.broken(KEPT, now, KEPT["config"], cfg) == []


def test_what_is_new_is_recorded() -> None:
    """Run `uv run python scripts/contract.py --add` after adding a route or key."""
    assert contract.unrecorded(KEPT, contract.api_now(), contract.config_now()) == []


def test_a_new_body_field_of_a_recorded_operation_is_not_recorded_yet() -> None:
    """#680: unnoticed, a later change could take the field away again."""
    now, cfg = contract.api_now(), contract.config_now()
    op = next(o for o, s in KEPT["api"].items() if s["body"] and o in now)
    more = {**now, op: {**now[op], "body": [*now[op]["body"], "one_more"]}}
    assert contract.unrecorded(KEPT, more, cfg) == [f"{op} body:one_more"]


def test_the_comparison_notices_a_break() -> None:
    now = contract.api_now()
    op = next(o for o, s in KEPT["api"].items() if s["body"])
    changed = {k: dict(v) for k, v in now.items() if k != "GET /api/session"}
    changed[op] = {"required": [*now[op]["required"], "body:new"], "body": now[op]["body"][1:]}
    problems = contract.broken(KEPT, changed, KEPT["config"], contract.config_now()[1:])
    assert any("GET /api/session was removed" in p for p in problems)
    assert any(p.startswith(f"{op} now requires body:new") for p in problems)
    assert any(p.startswith(f"{op} no longer takes") for p in problems)
    assert any(p.startswith("key ") for p in problems)
