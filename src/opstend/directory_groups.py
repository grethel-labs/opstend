"""The groups OpsTend needs in the Directory.

`ai`: people who may use the fleet's AI models with API keys of their own
(`opstend.ai_keys`). OpsTend makes it with its own account when it makes that account
(`adapters.freeipa.FreeIPA.ensure_account`); on an installation whose account is older,
this job makes it once per Directory. A group of that name that is there already is
left as it is. It runs by itself under the presets "balanced" and "full" (policy
category `system`).
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import httpx

from opstend import directory
from opstend.adapters import freeipa
from opstend.core.jobs import TERMINAL, Context, Job, JobError, Step
from opstend.core.store import Store
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "directory.groups"
TARGET = "system/directory-groups"
GROUPS = "groups"  # directory/groups: {"binding": [...], "groups": [...]}
WANTED = (freeipa.AI_GROUP,)


def _bound(rt: Runtime) -> list[str] | None:
    found = directory.account(rt)
    return list(found["binding"]) if found else None


def done(store: Store) -> dict[str, Any]:
    return store.get(directory.KIND, GROUPS) or {}


def step(rt: Runtime) -> Step:
    return Step(action=ACTION, params={"groups": list(WANTED), "binding": _bound(rt)})


def _last(rt: Runtime) -> Job | None:
    found = [j for j in rt.engine.list() if j.target == TARGET and j.state in TERMINAL]
    return max(found, key=lambda j: j.created_at, default=None)


def wanted(rt: Runtime) -> list[dict[str, Any]]:
    """A proposal while OpsTend has an account in the selected Directory and has not made
    its groups there yet. A failed job waits for a person; a declined one is not proposed
    again for the same Directory."""
    bound = _bound(rt)
    if rt.demo or bound is None:
        return []
    made = done(rt.store)
    if made.get("binding") == bound and set(WANTED) <= set(made.get("groups") or []):
        return []
    last = _last(rt)
    params = step(rt).params
    if last is not None and last.steps and last.steps[0].params == params:
        if last.state == "rejected":
            return []
    failed = last is not None and last.state in ("failed", "rolled_back")
    return [{
        "target": TARGET, "key": TARGET, "ask": failed,
        "title": tr("Make the group ai in the Directory"),
        "reason": tr(
            "People in this group may make API keys of their own for the fleet's AI models"
        ),
        "steps": [step(rt)],
    }]  # fmt: skip


class Groups:
    name = ACTION
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(directory.KIND, directory.SETTINGS)]

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        if step(self.rt).params != params:
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        return tr(
            "Make the group {group} in the Directory, unless it is there already. Its "
            "members may make API keys of their own for the fleet's AI models.",
            group=", ".join(params["groups"]),
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        made: list[str] = []
        try:
            async with asyncio.timeout(60), directory._apps_ipa(self.rt).signed_in() as call:
                for group in params["groups"]:
                    if await freeipa.ensure_group(call, group, freeipa.AI_GROUP_DESCRIPTION):
                        made.append(group)
        except (TimeoutError, httpx.HTTPError, freeipa.Unavailable, RuntimeError) as exc:
            raise JobError(
                tr("The Directory refused a change: {reason}", reason=str(exc)[:200])
            ) from exc
        await self.rt.write({
            "op": "put", "kind": directory.KIND, "id": GROUPS,
            "data": {"binding": params["binding"], "groups": list(params["groups"])},
        })  # fmt: skip
        return {"made": made}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        async with asyncio.timeout(60), directory._apps_ipa(self.rt).signed_in() as call:
            for group in params["groups"]:
                await call("group_show", [group], {})
        return True

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        # A group made now is empty and harmless; it stays, so a person's later use of it
        # is never removed by a retry.
        return None
