"""The job that switches the order of the memory guard on or off on one host."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from opstend.adapters.runner import CommandError
from opstend.core.jobs import JobError, Untouched
from opstend.i18n import tr
from opstend.memory_guard import classes, order, rank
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
    said |= {
        "state": tr(
            "Nothing was changed: the note of an earlier takeover on this machine cannot be "
            "read. Both timers stay as they are."
        ),
        "taken": tr("Nothing was changed: OpsTend has already taken this setup over."),
        "form": tr(
            "Nothing was changed: this setup is not a timer that runs a script once, so "
            "OpsTend cannot take it over."
        ),
        "changed": tr(
            "Nothing was changed: the files of this setup are not the ones of the preview any "
            "more. Look at the page of the machine again and start a new job."
        ),
        "more": tr(
            "Nothing was changed: the script of this setup does more than order, and the job "
            "does not say that this may stop."
        ),
        "failed": tr(
            "The takeover did not work. Your own setup is switched on again and nothing of "
            "OpsTend's was left behind."
        ),
        "theirs": tr(
            "Your own setup could not be switched on again, so OpsTend's order goes on as "
            "before. See why your setup's service fails, then switch back again."
        ),
        "neither": tr(
            "Your own setup could not be switched on again, and OpsTend's order does not "
            "hold either: nothing sets the order on this machine right now. See why your "
            "setup's service fails, then switch back again."
        ),
        "gone": tr(
            "Nothing was changed: files of your own setup are gone. Without OpsTend's order "
            "nothing would guard this machine. Say so in the job to take it away all the same."
        ),
    }
    return said.get(reason) or tr("The order could not be set; nothing of it was left behind.")


async def switch(
    runner: Any, store: Any, on: bool, name: str, taking: dict[str, Any] | None = None,
    even_without: bool = False, ceiling: dict[str, int] | None = None,
) -> dict[str, Any] | None:  # fmt: skip
    """`ceiling`: "ceiling_set" is what a person chose for the throwaway work, if anything;
    "ceiling_mb" is filled with what the host now has.

    Returns the settings the host now has, None once it is off. `taking`: what a person
    approved of a hand-made order: its checksum and what is kept of it."""
    config = settings(store) if on else None
    request: dict[str, Any] = {"on": True, "config": config} if on else {"on": False}
    if config is not None and taking is not None:
        # No "on": a version that does not know a takeover refuses the request.
        keep = taking.get("keep") or {}
        request = {
            "takeover": {"sum": taking.get("sum"), "extra": taking.get("extra") is True},
            "config": {**config, "guests": keep.get("guests", {}), "kept": keep.get("kept", [])},
        }
    if even_without:
        request["even_without"] = True
    if on and ceiling is not None and ceiling.get("ceiling_set", -1) >= 0:  # -1: OpsTend's own
        request["ceiling_mb"] = ceiling["ceiling_set"]
    older = tr("Nothing was changed: OpsTend on {name} has to be updated first.", name=name)
    try:
        done = await runner.run(COMMAND, input_data=json.dumps(request).encode(), timeout=600)
    except PermissionError as exc:  # an agent of an earlier version
        raise JobError(older) from exc
    except CommandError as exc:
        if exc.code == 2 and "invalid request" in exc.stderr:
            raise Untouched(older) from exc
        raise
    answer = json.loads(done.stdout.strip().splitlines()[-1])
    refused = str(answer["refused"])
    if refused:  # "failed" was set and taken back; the others were seen before the first write
        untouched = ("systemd", "order", "earlyoom", "state", "taken", "form", "changed",
                     "more", "gone")  # fmt: skip
        raise (Untouched if refused in untouched else JobError)(refusal(refused))
    if ceiling is not None:
        ceiling["ceiling_mb"] = int(answer.get("ceiling_mb") or 0)
    return config


async def change_ceiling(runner: Any, chosen_mb: int, name: str) -> int:
    """Another ceiling for the throwaway work, where the order is on. -1: OpsTend's own.
    Returns what the host now has in MB, 0 for none."""
    # "config": null makes a version that does not know "ceiling" refuse the request.
    chosen = None if chosen_mb < 0 else chosen_mb
    request = {"on": True, "config": None, "ceiling": chosen}
    older = tr("Nothing was changed: OpsTend on {name} has to be updated first.", name=name)
    try:
        done = await runner.run(COMMAND, input_data=json.dumps(request).encode(), timeout=300)
    except PermissionError as exc:
        raise Untouched(older) from exc
    except CommandError as exc:
        if exc.code == 2 and "invalid request" in exc.stderr:
            raise Untouched(older) from exc
        raise
    answer = json.loads(done.stdout.strip().splitlines()[-1])
    if refused := str(answer["refused"]):
        said = {
            "off": tr("Nothing was changed: OpsTend's order has to be set on this machine first."),
            "manager": tr(
                "Nothing was changed: Podman on this machine does not leave its groups to "
                "systemd, so there can be no shared ceiling here."
            ),
        }
        failed = tr("The ceiling could not be changed; the one that was there stays.")
        raise (Untouched if refused in said else JobError)(said.get(refused, failed))
    return int(answer["ceiling_mb"])


async def early_guard(
    runner: Any, on: bool, name: str, levels: list[int] | None = None
) -> dict[str, Any] | None:
    """earlyoom on or off, where the order is on. Returns its levels, None once it is off."""
    # "config": null makes a version that does not know "early" refuse the request.
    request: dict[str, Any] = {"on": True, "config": None, "early": on}
    if on:
        if not levels:
            raise Untouched(
                tr(
                    "Nothing was changed: the job does not say at which levels earlyoom is to "
                    "act. Start it from the page of the machine or from the findings."
                )
            )
        request["levels"] = levels
    try:
        done = await runner.run(COMMAND, input_data=json.dumps(request).encode(), timeout=3900)
    except (PermissionError, RuntimeError, OSError) as exc:
        older = isinstance(exc, PermissionError) or (
            isinstance(exc, CommandError) and exc.code == 2 and "invalid request" in exc.stderr
        )
        if older:
            raise Untouched(
                tr("Nothing was changed: OpsTend on {name} has to be updated first.", name=name)
            ) from exc
        raise JobError(
            tr(
                "How it ended on {name} is not known: the answer did not arrive. The page of "
                "the machine shows what is there now.",
                name=name,
            )
        ) from exc
    answer = dict(json.loads(done.stdout.strip().splitlines()[-1]))
    if refused := str(answer.pop("refused")):
        before = ("off", "guard", "earlyoom", "changed", "busy")  # said before any write
        raise (Untouched if refused in before else JobError)(early_refusal(refused))
    return answer if on else None


def early_refusal(reason: str) -> str:
    said = {
        "off": tr("Nothing was changed: OpsTend's order has to be set on this machine first."),
        "guard": tr(
            "Nothing was changed: another program already ends processes when memory runs "
            "short here (systemd-oomd or nohang). Two of them would end twice."
        ),
        "earlyoom": refusal("earlyoom"),
        "package": tr(
            "earlyoom could not be installed on this machine. OpsTend's order stays as it is."
        ),
        "busy": tr("Another program is installing packages on this machine. Try again in a while."),
    }
    said["other"] = tr(
        "earlyoom did not start with OpsTend's levels: something else on this machine sets how "
        "it runs. OpsTend's settings were taken away again."
    )
    said["changed"] = tr(
        "Nothing was changed: the memory in use has changed so much that the approved levels "
        "no longer fit. Start a new job from the page of the machine."
    )
    return said.get(reason) or tr("earlyoom could not be started; its settings are as before.")


def _changed(before: dict[str, Any], now: dict[str, Any]) -> list[str]:
    def classes(config: dict[str, Any]) -> dict[str, int]:
        return {**dict(config["tags"]), **config["names"], **dict(config["prefixes"])}

    old, new = classes(before), classes(now)
    return sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))


async def keep(
    store: Any,
    runners: dict[str, Any],
    record: Callable[..., Any],
    write: Callable[[dict[str, Any]], Awaitable[Any]],
) -> None:
    """What the job said it would: where the order is on, the hosts learn which class what
    OpsTend made since has. A host that cannot be reached is tried again the next time."""
    for doc in store.list(SWITCHED):
        runner = runners.get(doc.get("id", ""))
        if runner is None:
            continue
        # What throwaway work on this host starts inside (`throwaway.grouped`).
        runner.ceiling_mb = int(doc.get("ceiling_mb") or 0) if doc.get("on") else 0
        if not doc.get("on") or not doc.get("config"):
            continue
        config = settings(store)
        ranker = rank.own_sum()
        if config == doc["config"] and doc.get("ranker") == ranker:
            continue
        # "config": null makes a version that does not know "classes" refuse the request.
        request = {"on": True, "config": None, "classes": config}
        try:
            done = await runner.run(COMMAND, input_data=json.dumps(request).encode(), timeout=60)
            answer = json.loads(done.stdout.strip().splitlines()[-1])
            refused = answer["refused"]
        except (PermissionError, RuntimeError, OSError, ValueError, IndexError, KeyError):
            continue
        if refused == "off":  # its settings were removed there: not asked again
            record("opstend", "host.memory_guard.gone", doc["id"])
            await write(switched(doc["id"], False, None, ceiling=ceiling_from(doc)))
        elif not refused:
            # A node behind answers without it, or with an earlier one: asked again.
            current = answer.get("ranker") == ranker
            if config != doc["config"]:
                changed = {"changed": _changed(doc["config"], config)}
                record("opstend", "host.memory_guard.classes", doc["id"], detail=changed)
            elif not current:
                continue
            update = switched(doc["id"], True, config, doc.get("early"), ceiling_from(doc))
            if not current:
                update["data"]["ranker"] = doc.get("ranker")
            await write(update)


def ceiling_from(doc: dict[str, Any]) -> dict[str, int]:
    """What the record of a host says about its ceiling."""
    return {k: doc[k] for k in ("ceiling_mb", "ceiling_set") if doc.get(k) is not None}


def switched(
    host_id: str,
    on: bool,
    config: dict[str, Any] | None,
    early: dict[str, Any] | None = None,
    ceiling: dict[str, int] | None = None,
) -> dict[str, Any]:
    """The replicated write of what a host has now: every node knows it, so a new leader
    goes on where the old one was."""
    data = {"id": host_id, "on": on, "at": time.time(), "config": config, "early": early}
    # What a person chose stays while the order is off, for the next time it is on.
    data.update({k: v for k, v in (ceiling or {}).items() if on or k == "ceiling_set"})
    if on:  # the job put the ranker of the node's version there; a later one replaces it
        data["ranker"] = rank.own_sum()
    return {"op": "put", "kind": SWITCHED, "id": host_id, "data": data}


async def is_on(runner: Any, what: str = "ours") -> bool:
    done = await runner.run([*COMMAND, "--inspect"], check=False, timeout=60)
    return bool(json.loads(done.stdout)[what])
