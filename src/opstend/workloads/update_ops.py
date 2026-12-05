"""Update an application: prove the new version on a copy, switch, or go back.

1. Back the application up.
2. Start the new version in a sealed sandbox on a copy of that data and run the
   checks. This is where a migration that fails, fails: the application is untouched.
3. Back up once more and leave it stopped, so that nothing is written in between.
4. Switch to the new version and check it.
5. If that fails, put back that last backup and the exact images it ran before.

Applications without data skip the backups; their new version is tried in an empty
sandbox.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from opstend.builder import trial as trials
from opstend.i18n import tr
from opstend.workloads import backups, manager, updates
from opstend.workloads.backup_ops import BackupOps, explain
from opstend.workloads.backups import Backup, BackupKind, data_volumes
from opstend.workloads.models import Workload, WorkloadState
from opstend.workloads.move import Side
from opstend.workloads.plan import match_devices, one_off_args, podman_plan
from opstend.workloads.registry import Registry
from opstend.workloads.updates import KIND, AppUpdates, Failure

log = logging.getLogger("opstend.updates")

OUTPUT_CHARS = 4000
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Podman says this for every one-off command of a read-only container: its /tmp is a
# tmpfs, which --volumes-from cannot take over (the one-off gets its own). Not the
# command's output.
_TMPFS_NOTE = re.compile(
    r'^time="[^"]*" level=warning msg="Unable to match volume /tmp from container [0-9a-f]+ '
    r'for volumes-from"\n?',
    re.M,
)


def versions(images: dict[str, str]) -> str:
    return ", ".join(f"{name} {updates.reference(image)[1]}" for name, image in images.items())


class UpdateOps(BackupOps):
    # Asks whether a tag still points to what was approved (set by tests).
    registry: Registry | None = None

    def known(self, workload_id: str) -> AppUpdates | None:
        doc = self.store.get(KIND, workload_id)
        return AppUpdates.model_validate(doc) if doc else None

    async def _remember(self, found: AppUpdates) -> None:
        for failure in found.failed.values():
            failure.remember_texts("reason")
        await self.write(
            {"op": "put", "kind": KIND, "id": found.id, "data": found.model_dump(mode="json")}
        )

    async def _failed(self, workload_id: str, images: dict[str, str], reason: str) -> None:
        found = self.known(workload_id) or AppUpdates(id=workload_id)
        for name, image in images.items():
            found.failed[f"{name} {image}"] = Failure(reason=reason)
        await self._remember(found)

    async def _installed(self, workload_id: str, images: dict[str, str]) -> None:
        found = self.known(workload_id)
        if found is None:
            return
        found.items = [i for i in found.items if images.get(i.service) != i.candidate]
        found.failed = {
            k: v
            for k, v in found.failed.items()
            if k not in {f"{n} {i}" for n, i in images.items()}
        }
        await self._remember(found)

    async def update(self, workload_id: str, images: dict[str, str]) -> dict[str, Any]:
        current = self.running(workload_id)
        try:
            target = updates.updated(current, images)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        # The preview named exact images; a tag that moved since means another version.
        if moved := await updates.moved(images, self.registry or Registry()):
            raise RuntimeError(
                tr(
                    "The preview is out of date: {versions} now point to other images than "
                    "the ones approved. Nothing was changed; check for updates again and "
                    "approve the new offer.",
                    versions=", ".join(moved),
                )
            )

        async def failed(reason: str) -> None:
            await self._failed(current.id, images, reason)

        result = await self.change(
            current,
            target,
            done=tr("Updated: {versions}.", versions=versions(images)),
            not_on_copy=lambda reason: tr(
                "The new version did not work on a copy of the data, so nothing was changed: {reason}",
                reason=reason,
            ),
            not_for_real=lambda reason: tr(
                "The update failed on the real application; it runs the old version again: {error}",
                error=reason,
            ),
            failed=failed,
        )
        await self._installed(current.id, images)
        return result

    async def use_image(self, workload_id: str, images: dict[str, str]) -> dict[str, Any]:
        """Run services from other images, on the same careful path as an update. An
        update only ever changes the version; which other image is acceptable is for
        the caller to have checked (the public entry does, see `opstend.entry.image`).
        """
        current = self.running(workload_id)
        target = current.model_copy(deep=True)
        services = {s.name: s for s in target.services}
        for name, image in images.items():
            if name not in services:
                raise RuntimeError(tr("The application has no service {service}.", service=name))
            services[name].image = image

        async def failed(_reason: str) -> None:
            return None

        return await self.change(
            current,
            target,
            done=tr("The chosen image is in use."),
            not_on_copy=lambda reason: tr(
                "The image did not work on a copy of the data, so nothing was changed: {reason}",
                reason=reason,
            ),
            not_for_real=lambda reason: tr(
                "Switching the image failed on the real application; it runs the "
                "previous image again: {error}",
                error=reason,
            ),
            failed=failed,
        )

    async def configure(self, current: Workload, target: Workload) -> dict[str, Any]:
        """Switch to new settings, on the same careful path as an update."""

        async def failed(_reason: str) -> None:
            return None

        return await self.change(
            current,
            target,
            done=tr("The new settings are in use."),
            not_on_copy=lambda reason: tr(
                "With these settings it did not work on a copy of the data, so nothing was changed: {reason}",
                reason=reason,
            ),
            not_for_real=lambda reason: tr(
                "With these settings it failed for real; it runs as before: {error}",
                error=reason,
            ),
            failed=failed,
        )

    def running(self, workload_id: str) -> Workload:
        current = self.workload(workload_id)
        if current.state != WorkloadState.RUNNING:
            raise RuntimeError(tr("Only a running application can be changed like this."))
        return current

    async def change(
        self,
        current: Workload,
        target: Workload,
        *,
        done: str,
        not_on_copy: Callable[[str], str],
        not_for_real: Callable[[str], str],
        failed: Callable[[str], Awaitable[None]],
    ) -> dict[str, Any]:
        """Prove `target` on a copy of the data, switch to it, or go back to `current`."""
        side, _host = self.side(current.host_id or "")
        # Going back means these exact images, not whatever their tags point to later.
        current.pins = {**current.pins, **await updates.pins(current, side.runner)}
        await self._put(current)
        # Services whose image stays keep running exactly the same bytes.
        images = {s.name: s.image for s in current.services}
        kept = {
            s.name: current.pins[s.name]
            for s in target.services
            if s.name in current.pins and images.get(s.name) == s.image
        }
        # A new version approved by its digest: exactly that image is pulled.
        approved = {
            name: pin
            for name, pin in target.pins.items()
            if name not in kept and pin != current.pins.get(name)
        }
        target.pins = {**kept, **approved}
        has_data = bool(data_volumes(current))

        proof: Backup | None = None
        if has_data:
            proof = await self.backup(current.id, BackupKind.BEFORE_UPDATE)
            outcome = await self.rehearse(proof, target)
        else:
            outcome = await self._try_without_data(current, target, side)
        if not outcome.ok:
            reason = explain(outcome)
            await failed(reason)
            raise RuntimeError(not_on_copy(reason))

        final: Backup | None = None
        if has_data:
            final = await self.backup(current.id, BackupKind.BEFORE_UPDATE, leave_stopped=True)
        await self._state(current.id, WorkloadState.UPDATING)
        try:
            await self._switch(current, target)
        except Exception as exc:
            log.warning("changing %s failed, going back: %s", current.id, exc)
            await self._go_back(target, current, final)
            reason = str(exc)[:300]
            await failed(reason)
            raise RuntimeError(not_for_real(reason)) from exc
        target.pins = {**target.pins, **await updates.pins(target, side.runner)}
        target.state = WorkloadState.RUNNING
        target.message = done
        target.i18n.pop("message", None)
        target.remember_texts("message")
        await self._put(target)
        if proof is not None:
            # The one made right before switching is newer; one copy of before is enough.
            await self.delete(proof.id)
        await self.prune(target)
        return {"backup": final.id if final else None}

    async def _put(self, w: Workload) -> None:
        await self.write(
            {"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")}
        )

    async def run_command(self, workload_id: str, command: list[str], service: str) -> str:
        """One maintenance command in a one-off container beside the service."""
        w = self.running(workload_id)
        found = next((s for s in w.services if s.name == service), None)
        if found is None:
            raise RuntimeError(tr("The application has no service {service}.", service=service))
        side, _host = self.side(w.host_id or "")
        name = f"{w.id}-action-{uuid.uuid4().hex[:8]}"
        argv = one_off_args(w, found, command, name)
        try:
            result = await side.runner.run(argv, check=False, timeout=900)
        finally:
            # A command that hung or was interrupted must not stay behind with the data.
            await side.runner.run(["podman", "rm", "-f", "--ignore", name], check=False)
        output = _ANSI.sub("", f"{result.stdout}\n{_TMPFS_NOTE.sub('', result.stderr)}").strip()
        for value in await self._hidden(w):
            output = output.replace(value, "[secret]")
        output = output[-OUTPUT_CHARS:]
        if result.code != 0:
            said = _said_error(result.stdout)
            for value in await self._hidden(w) if said else ():
                said = said.replace(value, "[secret]")
            raise RuntimeError(
                tr(
                    "The command failed with code {code}: {output}",
                    code=result.code,
                    output=said[:600] if said else output[-600:] or "–",
                )
            )
        return output

    async def _try_without_data(
        self, current: Workload, target: Workload, side: Side
    ) -> trials.Outcome:
        """Try `target` in an empty sandbox, with the way out and the caches of `current`."""
        sandbox = target.model_copy(deep=True)
        sandbox.id = f"upd-{target.id}"[:40].rstrip("-")
        sandbox = trials.seal(sandbox, current.network)
        sandbox.host_id = side.host_id
        await self.write(
            {
                "op": "put",
                "kind": backups.SANDBOX,
                "id": sandbox.id,
                "data": {"id": sandbox.id, "workload": current.id,
                         "sandbox": sandbox.model_dump(mode="json")},
            }
        )  # fmt: skip
        try:
            return await backups.try_out(
                sandbox, side, self.vault, self.pull, production=current,
                seen_by=self.watch_start(sandbox), say=self.say,
            )  # fmt: skip
        finally:
            await self.write({"op": "delete", "kind": backups.SANDBOX, "id": sandbox.id})

    async def _switch(self, current: Workload, target: Workload) -> None:
        side, host = self.side(target.host_id or "")
        devices, missing = match_devices(target.devices, host.devices, target.id)
        if missing:
            raise RuntimeError("; ".join(missing))
        peers = {x["id"]: Workload.model_validate(x) for x in self.store.list("workload")}
        await manager.remove(current, side.runner, purge=False)
        plan = podman_plan(target, target.bind(host.address), devices, peers)
        await manager.execute(plan, side.runner, self.vault)
        outcome = await trials.observe(target, side.runner, await self._hidden(target))
        if not outcome.ok:
            raise RuntimeError(explain(outcome))

    async def _hidden(self, w: Workload) -> list[str]:
        return [await asyncio.to_thread(self.vault.reveal, sid) for sid in set(w.secrets.values())]

    async def _go_back(self, target: Workload, current: Workload, final: Backup | None) -> None:
        try:
            if final is not None:
                await self._replace(target, current, final, self.storage(final))
            else:
                await self._switch(target, current)
        except Exception as again:
            message = (
                tr(
                    "The update failed, and so did going back. The data before the update is in the backup of {when:%Y-%m-%d %H:%M}.",
                    when=final.created_at,
                )
                if final
                else tr("The update failed, and so did going back.")
            )
            await self._state(current.id, WorkloadState.FAILED, message)
            raise RuntimeError(message) from again
        current.state = WorkloadState.RUNNING
        await self._put(current)


def _said_error(stdout: str) -> str:
    """The reason a command gave as JSON (`{"error": "…"}`), which a warning of the
    container runtime after it must not cut off; empty when it gave none."""
    text = _ANSI.sub("", stdout or "").strip()
    if not text.startswith("{"):
        return ""
    try:
        data = json.loads(text)
    except ValueError:
        return ""
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        error = error.get("message")
    return error.strip() if isinstance(error, str) else ""
