"""What 1.x keeps: every API operation, MCP tool, configuration key and key of the
adapter and `opstend apply` formats that 1.0 offered.

    uv run python scripts/contract.py          # compare with tests/contract/*.json
    uv run python scripts/contract.py --add    # record what is new (never removes)

An operation (or MCP tool) keeps its path and method (its name); it takes no new required parameter or body
field; every body field it took is still taken. A key keeps its place. Adding is
always allowed; `tests/test_contract.py` runs the comparison in CI.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
HERE = ROOT / "tests" / "contract"
DOCS = ROOT / "docs" / "reference"


def _resolve(spec: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        schema = spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]]
    if "allOf" in schema and len(schema["allOf"]) == 1:
        return _resolve(spec, schema["allOf"][0])
    return schema


def api_now() -> dict[str, Any]:
    from opstend.api.app import build_app
    from opstend.config import Config
    from opstend.runtime import Runtime

    spec = build_app(Runtime(Config(), demo=True)).openapi()
    out: dict[str, Any] = {}
    for path, operations in spec["paths"].items():
        for method, op in operations.items():
            required = sorted(
                f"{p['in']}:{p['name']}" for p in op.get("parameters", []) if p.get("required")
            )
            body = op.get("requestBody", {}).get("content", {}).get("application/json")
            fields: list[str] = []
            if body:
                schema = _resolve(spec, body.get("schema", {}))
                required += sorted(f"body:{f}" for f in schema.get("required", []))
                fields = sorted(schema.get("properties", {}))
            out[f"{method.upper()} {path}"] = {"required": required, "body": fields}
    from opstend.ai_tools.catalog import TOOLS

    for tool in TOOLS:  # the tools of the MCP server, by name
        schema = tool.input_schema()
        out[f"MCP {tool.name}"] = {
            "required": sorted(f"body:{f}" for f in schema.get("required", [])),
            "body": sorted(schema["properties"]),
        }
    return dict(sorted(out.items()))


def config_now() -> list[str]:
    from pydantic import BaseModel

    from opstend.config import Config

    keys: list[str] = []

    def walk(model: type[BaseModel], prefix: str) -> None:
        for name, field in model.model_fields.items():
            keys.append(prefix + name)
            kind = field.annotation
            inner = getattr(kind, "__args__", (kind,))
            for k in inner:
                if isinstance(k, type) and issubclass(k, BaseModel):
                    walk(k, prefix + name + ("[]." if kind is not k else "."))

    walk(Config, "")
    keys = [f"config:{k}" for k in keys]
    # The file formats: adapters and `opstend apply`, by their JSON schemas.
    for name in ("adapter", "apply"):
        schema = json.loads((DOCS / f"{name}.schema.json").read_text())
        for owner, part in [("", schema), *schema.get("$defs", {}).items()]:
            for prop in part.get("properties", {}):
                keys.append(f"{name}:{owner + '.' if owner else ''}{prop}")
    return sorted(keys)


def broken(
    kept: dict[str, Any], now: dict[str, Any], kept_cfg: list[str], cfg: list[str]
) -> list[str]:
    problems = []
    for op, was in kept["api"].items():
        if op not in now:
            problems.append(f"{op} was removed")
            continue
        new_required = set(now[op]["required"]) - set(was["required"])
        if new_required:
            problems.append(f"{op} now requires {', '.join(sorted(new_required))}")
        gone = set(was["body"]) - set(now[op]["body"])
        if gone:
            problems.append(f"{op} no longer takes {', '.join(sorted(gone))}")
    problems += [f"key {k} was removed" for k in kept_cfg if k not in cfg]
    return problems


def unrecorded(kept: dict[str, Any], now: dict[str, Any], cfg: list[str]) -> list[str]:
    """All that --add would write: new operations, new body fields of the recorded ones and
    new keys. Only what is recorded is kept from then on."""
    fields = [
        f"{op} body:{name}"
        for op, shape in now.items()
        if op in kept["api"]
        for name in sorted(set(shape["body"]) - set(kept["api"][op]["body"]))
    ]
    operations = [op for op in now if op not in kept["api"]]
    return operations + fields + [k for k in cfg if k not in kept["config"]]


def main() -> int:
    now, cfg = api_now(), config_now()
    path = HERE / "1.json"
    kept = json.loads(path.read_text()) if path.exists() else {"api": {}, "config": []}
    problems = broken(kept, now, kept["config"], cfg)
    for p in problems:
        print(p)
    for new in unrecorded(kept, now, cfg):
        print(f"not recorded yet: {new}")
    if "--add" in sys.argv:
        api = dict(kept["api"])
        for op, shape in now.items():
            if op not in api:
                api[op] = shape
            else:  # new optional fields become part of the promise too
                api[op] = {
                    "required": api[op]["required"],
                    "body": sorted(set(api[op]["body"]) | set(shape["body"])),
                }
        config = sorted(set(kept["config"]) | set(cfg))
        path.write_text(
            json.dumps({"api": dict(sorted(api.items())), "config": config}, indent=1) + "\n"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
