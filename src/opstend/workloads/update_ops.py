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

import logging
from typing import Any

from opstend.builder import trial as trials
from opstend.i18n import tr
from opstend.workloads import manager, updates
from opstend.workloads.backup_ops import BackupOps, explain
from opstend.workloads.backups import Backup, BackupKind, data_volumes
from opstend.workloads.models import Workload, WorkloadState
from opstend.workloads.move import Side
from opstend.workloads.plan import match_devices, podman_plan
from opstend.workloads.updates import KIND, AppUpdates, Failure

log = logging.getLogger("opstend.updates")


def versions(images: dict[str, str]) -> str:
    return ", ".join(f"{name} {updates.reference(image)[1]}" for name, image in images.items())


class UpdateOps(BackupOps):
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
        current = self.workload(workload_id)
        if current.state != WorkloadState.RUNNING:
            raise RuntimeError(tr("Only a running application can be updated."))
        try:
            target = updates.updated(current, images)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        side, _host = self.side(current.host_id or "")
        # Going back means these exact images, not whatever their tags point to later.
        current.pins = {**current.pins, **await updates.pins(current, side.runner)}
        await self._put(current)
        target.pins = {k: v for k, v in current.pins.items() if k not in images}
        has_data = bool(data_volumes(current))

        proof: Backup | None = None
        if has_data:
            proof = await self.backup(current.id, BackupKind.BEFORE_UPDATE)
            outcome = await self.rehearse(proof, target)
        else:
            outcome = await self._try_without_data(target, side)
        if not outcome.ok:
            reason = explain(outcome)
            await self._failed(current.id, images, reason)
            raise RuntimeError(
                tr(
                    "The new version did not work on a copy of the data, so nothing was changed: {reason}",
                    reason=reason,
                )
            )

        final: Backup | None = None
        if has_data:
            final = await self.backup(current.id, BackupKind.BEFORE_UPDATE, leave_stopped=True)
        await self._state(current.id, WorkloadState.UPDATING)
        try:
            await self._switch(current, target)
        except Exception as exc:
            log.warning("update of %s failed, going back: %s", current.id, exc)
            await self._go_back(target, current, final)
            reason = str(exc)[:300]
            await self._failed(current.id, images, reason)
            raise RuntimeError(
                tr(
                    "The update failed on the real application; it runs the old version again: {error}",
                    error=reason,
                )
            ) from exc
        target.pins = {**target.pins, **await updates.pins(target, side.runner)}
        done = tr("Updated: {versions}.", versions=versions(images))
        target.state = WorkloadState.RUNNING
        target.message = done
        target.remember_texts("message")
        await self._put(target)
        await self._installed(current.id, images)
        if proof is not None:
            # The one made right before switching is newer; one copy of before is enough.
            await self.delete(proof.id)
        await self.prune(target)
        return {"backup": final.id if final else None}

    async def _put(self, w: Workload) -> None:
        await self.write(
            {"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")}
        )

    async def _try_without_data(self, target: Workload, side: Side) -> trials.Outcome:
        sandbox = target.model_copy(deep=True)
        sandbox.id = f"upd-{target.id}"[:40].rstrip("-")
        sandbox = trials.seal(sandbox)
        secrets = {sid: self.vault.reveal(sid) for sid in set(sandbox.secrets.values())}
        return await trials.run(sandbox, secrets, side.runner)

    async def _switch(self, current: Workload, target: Workload) -> None:
        side, host = self.side(target.host_id or "")
        devices, missing = match_devices(target.devices, host.devices, target.id)
        if missing:
            raise RuntimeError("; ".join(missing))
        peers = {x["id"]: Workload.model_validate(x) for x in self.store.list("workload")}
        await manager.remove(current, side.runner, purge=False)
        plan = podman_plan(target, target.bind(host.address), devices, peers)
        await manager.execute(plan, side.runner, self.vault)
        outcome = await trials.observe(target, side.runner, self._hidden(target))
        if not outcome.ok:
            raise RuntimeError(explain(outcome))

    def _hidden(self, w: Workload) -> list[str]:
        return [self.vault.reveal(sid) for sid in set(w.secrets.values())]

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
