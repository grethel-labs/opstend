"""The job that switches the order of the memory guard on or off on one host."""

from __future__ import annotations

import json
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


async def switch(runner: Any, store: Any, on: bool, name: str) -> None:
    request = {"on": True, "config": settings(store)} if on else {"on": False}
    try:
        done = await runner.run(COMMAND, input_data=json.dumps(request).encode(), timeout=180)
    except PermissionError as exc:  # an agent of an earlier version
        raise JobError(
            tr("Nothing was changed: OpsTend on {name} has to be updated first.", name=name)
        ) from exc
    refused = str(json.loads(done.stdout.strip().splitlines()[-1])["refused"])
    if refused:
        raise JobError(refusal(refused))


async def is_on(runner: Any) -> bool:
    done = await runner.run([*COMMAND, "--inspect"], check=False, timeout=60)
    return bool(json.loads(done.stdout)["ours"])
