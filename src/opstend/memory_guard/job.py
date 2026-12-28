"""The job that switches the order of the memory guard on or off on one host."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from opstend.core.jobs import JobError
from opstend.i18n import tr
from opstend.memory_guard import classes, order
from opstend.workloads.backups import SANDBOX
from opstend.workloads.plan import OPSTEND

ACTION = "host.memory_guard"
# When it was last switched on a host, so the page reads the host again at once.
SWITCHED = "memory_order"
COMMAND = [OPSTEND, "memory-guard-apply"]


def settings(store: Any) -> dict[str, Any]:
    fleet = classes.known(store.list("workload"), store.list(SANDBOX), store.list("node"))
    return order.settings(fleet.applications, fleet.containers, fleet.directory_vms)


def refusal(reason: str) -> str:
    said = {
        "systemd": tr(
            "Nothing was changed: this machine has no systemd, and OpsTend's order needs it so far."
        ),
        "order": tr(
            "Nothing was changed: something on this machine already sets what is ended first. "
            "The page of the machine names it. OpsTend cannot take it over yet."
        ),
        "earlyoom": tr(
            "Nothing was changed: earlyoom is already set up by hand on this machine. "
            "OpsTend cannot take it over yet."
        ),
    }
    return said.get(reason) or tr("The order could not be set; nothing of it was left behind.")


async def switch(runner: Any, store: Any, on: bool, name: str) -> dict[str, Any] | None:
    """Returns the settings the host now has, None once it is off."""
    config = settings(store) if on else None
    request = {"on": True, "config": config} if on else {"on": False}
    try:
        done = await runner.run(COMMAND, input_data=json.dumps(request).encode(), timeout=180)
    except PermissionError as exc:  # an agent of an earlier version
        raise JobError(
            tr("Nothing was changed: OpsTend on {name} has to be updated first.", name=name)
        ) from exc
    refused = str(json.loads(done.stdout.strip().splitlines()[-1])["refused"])
    if refused:
        raise JobError(refusal(refused))
    return config


def _changed(before: dict[str, Any], now: dict[str, Any]) -> list[str]:
    def classes(config: dict[str, Any]) -> dict[str, int]:
        return {**dict(config["tags"]), **config["names"], **dict(config["prefixes"])}

    old, new = classes(before), classes(now)
    return sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))


async def keep(store: Any, runners: dict[str, Any], record: Callable[..., Any]) -> None:
    """What the job said it would: where the order is on, the hosts learn which class what
    OpsTend made since has. A host that cannot be reached is tried again the next time."""
    for doc in store.list(SWITCHED):
        runner = runners.get(doc.get("id", ""))
        if runner is None or not doc.get("on") or not doc.get("config"):
            continue
        config = settings(store)
        if config == doc["config"]:
            continue
        try:
            done = await runner.run(
                COMMAND, input_data=json.dumps({"classes": config}).encode(), timeout=60
            )
            if json.loads(done.stdout.strip().splitlines()[-1])["refused"]:
                continue
        except (PermissionError, RuntimeError, OSError, ValueError, IndexError, KeyError):
            continue
        record(
            "opstend",
            "host.memory_guard.classes",
            doc["id"],
            detail={"changed": _changed(doc["config"], config)},
        )
        store.put(SWITCHED, doc["id"], {**doc, "config": config})


async def is_on(runner: Any) -> bool:
    done = await runner.run([*COMMAND, "--inspect"], check=False, timeout=60)
    return bool(json.loads(done.stdout)["ours"])
