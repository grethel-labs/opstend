"""The fleet's update rule for new installations (`apps.update_default`) and its options
(`apps.update_options`). Existing applications keep their own rule."""

from __future__ import annotations

import json
from typing import Any

from opstend.workloads.models import UpdateOptions, UpdatePolicy, Workload

DEFAULT = "apps.update_default"
OPTIONS = "apps.update_options"


def default(store: Any) -> tuple[UpdatePolicy, UpdateOptions]:
    try:
        policy = UpdatePolicy(store.meta(DEFAULT) or UpdatePolicy.AUTOMATIC)
    except ValueError:
        policy = UpdatePolicy.AUTOMATIC
    raw = store.meta(OPTIONS)
    try:
        options = UpdateOptions.model_validate(json.loads(raw)) if raw else UpdateOptions()
    except ValueError:
        options = UpdateOptions()
    return policy, options


def apply_default(store: Any, w: Workload) -> None:
    """A new installation starts with the fleet's rule."""
    w.updates, w.update_options = default(store)


def commands(policy: UpdatePolicy, options: UpdateOptions) -> list[dict[str, Any]]:
    return [
        {"op": "meta", "key": DEFAULT, "value": str(policy)},
        {"op": "meta", "key": OPTIONS, "value": options.model_dump_json()},
    ]
