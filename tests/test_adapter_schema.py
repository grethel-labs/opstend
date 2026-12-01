"""The published JSON Schema of the adapter format accepts every built-in adapter and
refuses what the code refuses.
"""

import json
from pathlib import Path

import jsonschema

from opstend.workloads.catalog import load_builtin

SCHEMA = json.loads((Path(__file__).parents[1] / "docs/reference/adapter.schema.json").read_text())


def test_every_built_in_adapter_is_valid_by_the_published_schema():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    validator = jsonschema.Draft202012Validator(SCHEMA)
    adapters = load_builtin()
    assert len(adapters) >= 5
    for adapter in adapters.values():
        errors = list(validator.iter_errors(adapter.model_dump(mode="json", exclude_none=True)))
        assert not errors, (adapter.id, errors[0].message)


def test_what_the_code_refuses_the_schema_refuses_too():
    adapter = next(iter(load_builtin().values())).model_dump(mode="json", exclude_none=True)
    validator = jsonschema.Draft202012Validator(SCHEMA)
    for broken in ({**adapter, "services": "x"}, {k: v for k, v in adapter.items() if k != "id"}):
        assert list(validator.iter_errors(broken))
