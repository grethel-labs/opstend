"""Carrying out a host update with its way back (see `updates.host_way_back`).

The steps run on the leader through the live backend: take the way back, install,
check, keep. A failing step makes the job engine roll back the steps before it; the
rollback of the way back and of the update itself both go back to the snapshot, once.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from opstend import hostpower
from opstend.adapters.base import GuestAction
from opstend.core.jobs import Kept
from opstend.core.models import GuestState
from opstend.i18n import tr
from opstend.updates import host_security
from opstend.updates import host_way_back as wb

if TYPE_CHECKING:
    from opstend.actions import LiveBackend

log = logging.getLogger("opstend.updates")

FAILED_UNITS = ["systemctl", "list-units", "--failed", "--plain", "--no-legend"]
SNAPPER_CREATE = ["--cleanup-algorithm", "number", "--print-number", "--description",
                  wb.SNAPPER_DESCRIPTION]  # fmt: skip


class HostUpdates:
    def __init__(self, backend: LiveBackend) -> None:
        self.b = backend

    @property
    def store(self) -> Any:
        return self.b.store

    async def _save(self, doc: dict[str, Any]) -> None:
        await self.b.write({"op": "put", "kind": wb.KIND, "id": doc["id"], "data": doc})

    async def _failed_units(self, host_id: str) -> set[str] | None:
        """The services that failed, where systemd says so; None elsewhere."""
        machine = self.b.linux[host_id]
        if machine.facts.init != "systemd":
            return None
        res = await machine.runner.run(FAILED_UNITS, check=False, timeout=60)
        return wb.parse_failed_units(res.stdout) if res.code == 0 else None

    # -- 1. the way back -------------------------------------------------------------

    async def take(self, p: dict[str, Any]) -> dict[str, Any]:
        host_id, job = p["host"], p["job"]
        found_way = wb.find(self.store, host_id)
        if found_way.way != p["way"] or found_way.guest != p.get("guest", ""):
            # Never another guest's snapshot: only the way back this machine has now.
            raise RuntimeError(
                tr(
                    "The way back of this machine is not the one this job names any more. "
                    "Nothing was changed; prepare the update again."
                )
            )
        machine = self.b.linux[host_id]
        await machine.detect()
        if p.get("security_only") and machine.facts.security == host_security.DATA:
            why = host_security.problem(self.store, self.store.get("host", host_id) or {})
            if why:  # nothing would be installed: no snapshot either
                raise RuntimeError(why)
        before = wb.record(self.store, host_id)
        current = before.get("current") or {}
        if current.get("job") == job:  # a new leader carries the job on
            return {"job": job, "way": current["way"]}
        failed = await self._failed_units(host_id)
        found: dict[str, Any] = {"failed_before": sorted(failed) if failed is not None else None}
        try:
            if p["way"] == wb.PROXMOX:
                guest, adapter = self.b._guest(p["guest"])
                name = wb.snapshot_name(job)
                await adapter.snapshot(guest, name, tr("Before OpsTend installed updates"))
                found |= {"guest": p["guest"], "name": name}
            else:
                out = await machine.runner.run(
                    ["snapper", "-q", "create", "--type", "pre", *SNAPPER_CREATE], timeout=600
                )
                found |= {"number": wb.parse_number(out.stdout)}
        except Exception as exc:
            reason = str(exc)[:300] or type(exc).__name__
            refused = {"way": p["way"], "reason": reason, "at": datetime.now(UTC).isoformat()}
            await self._save({**before, "refused": refused})
            raise RuntimeError(
                tr(
                    "No snapshot could be taken, so nothing was changed: {reason}. The next "
                    "update of this machine goes without a way back unless this is solved.",
                    reason=reason,
                )
            ) from exc
        await self._save(wb.taken(before, job, p["way"], datetime.now(UTC), **found))
        return {
            "job": job,
            "way": p["way"],
            **{k: v for k, v in found.items() if k != "failed_before"},
        }

    # -- 2. the update ---------------------------------------------------------------

    async def patch(self, p: dict[str, Any]) -> dict[str, Any]:
        host_id = p["host"]
        machine = self.b.linux[host_id]
        await machine.detect()
        pick = None
        if p.get("security_only") and machine.facts.security == host_security.DATA:
            pick = host_security.picker(self.store, self.store.get("host", host_id) or {})
        installed = await machine.upgrade(security_only=bool(p.get("security_only")), pick=pick)
        result: dict[str, Any] = {"reboot": await machine.reboot_required(), "job": p.get("job")}
        if pick is not None:
            result["installed"] = installed
        current = wb.record(self.store, host_id).get("current") or {}
        if current.get("job") == p.get("job") and current.get("way") == wb.SNAPPER:
            out = await machine.runner.run(
                ["snapper", "-q", "create", "--type", "post", "--pre-number",
                 str(current["number"]), *SNAPPER_CREATE],
                check=False,
                timeout=600,
            )  # fmt: skip
            if out.code == 0:
                doc = wb.record(self.store, host_id)
                doc["current"] = {**current, "post": wb.parse_number(out.stdout)}
                await self._save(doc)
        return result

    # -- 3. the check ----------------------------------------------------------------

    async def _answers(self, host_id: str, since: float) -> bool:
        """The agent answers and the machine's OpsTend node, if any, is healthy."""
        machine = self.b.linux[host_id]
        loop = asyncio.get_running_loop()
        until = loop.time() + self.b.reboot_patience
        while loop.time() < until:
            try:
                await machine.detect()
                if self.b._node_healthy(host_id, since):
                    return True
            except Exception as exc:  # still down: no answer is the expected answer
                log.info("%s does not answer yet: %s", host_id, exc)
            await asyncio.sleep(min(hostpower.POLL, max(0.0, until - loop.time())))
        return False

    async def check(self, p: dict[str, Any]) -> dict[str, Any]:
        host_id, job = p["host"], p["job"]
        machine = self.b.linux[host_id]
        minutes = round(self.b.reboot_patience / 60)
        rebooted, waits = False, ""
        if await machine.reboot_required() or hostpower.under_way(
            self.store, host_id, f"{job}:check"
        ):
            try:
                started = await self.b._reboot({"host": host_id, "job": f"{job}:check"})
            except hostpower.RebootRefused as exc:
                waits = str(exc)  # it reboots later, when that is possible
            else:
                rebooted = True
                if not await self.b._back({"host": host_id}, started):
                    raise RuntimeError(
                        tr(
                            "The machine did not come back within {minutes} minutes after "
                            "the reboot.",
                            minutes=minutes,
                        )
                    )
        if not rebooted and not await self._answers(host_id, time.time() - 600):
            raise RuntimeError(
                tr(
                    "The machine's agent or OpsTend node did not answer within {minutes} "
                    "minutes after the update.",
                    minutes=minutes,
                )
            )
        await machine.detect()
        current = wb.record(self.store, host_id).get("current") or {}
        before = current.get("failed_before")
        now = await self._failed_units(host_id)
        if before is not None and now is not None and now - set(before):
            raise RuntimeError(
                tr(
                    "After the update these services failed: {units}.",
                    units=", ".join(sorted(now - set(before))[:10]),
                )
            )
        return {"rebooted": rebooted, "reboot_waits": waits}

    # -- 4. keep ---------------------------------------------------------------------

    async def keep(self, p: dict[str, Any]) -> dict[str, Any]:
        """The update proved good: remove the snapshots of earlier updates and keep this
        one. Never fails: a snapshot that cannot be removed now is removed next time."""
        host_id = p["host"]
        doc = wb.record(self.store, host_id)
        current = doc.get("current") or {}
        if current.get("job") == p.get("job"):
            current["state"] = wb.PROVED
        left, removed = [], 0
        for old in doc.get("earlier") or []:
            try:
                await self._remove(host_id, old)
                removed += 1
            except Exception as exc:
                log.warning("could not remove the snapshot of an earlier update: %s", exc)
                left.append(old)
        await self._save({**doc, "current": current, "earlier": left})
        return {"removed": removed, "left": len(left)}

    async def _remove(self, host_id: str, old: dict[str, Any]) -> None:
        if old.get("way") == wb.PROXMOX:
            guest, adapter = self.b._guest(old["guest"])
            if any(s.name == old["name"] for s in guest.snapshots):
                await adapter.delete_snapshot(guest, old["name"])
            return
        numbers = [str(old[k]) for k in ("number", "post") if old.get(k)]
        if numbers:
            res = await self.b.linux[host_id].runner.run(
                ["snapper", "-q", "delete", *numbers], check=False, timeout=600
            )
            if res.code not in (0,) and "not found" not in (res.stderr or "").lower():
                raise RuntimeError(res.stderr.strip()[-200:] or f"snapper exit {res.code}")

    # -- going back ------------------------------------------------------------------

    async def go_back(self, host_id: str, job: str | None) -> None:
        """Back to the snapshot this job took, once. What proved good stays."""
        doc = wb.record(self.store, host_id)
        current = doc.get("current") or {}
        if not job or current.get("job") != job or current.get("state") == wb.PROVED:
            raise Kept()
        if current.get("state") == wb.WENT_BACK:
            return
        if current["way"] == wb.PROXMOX:
            await self._proxmox_back(host_id, current, job)
        else:
            await self._snapper_back(host_id, current, job)
        doc = wb.record(self.store, host_id)
        doc["current"] = {**current, "state": wb.WENT_BACK}
        await self._save(doc)

    async def _proxmox_back(self, host_id: str, current: dict[str, Any], job: str) -> None:
        guest, adapter = self.b._guest(current["guest"])
        runner = self.b.linux[host_id].runner
        try:
            before = await hostpower.boot_id(runner)
        except Exception:
            before = ""
        await adapter.rollback_snapshot(guest, current["name"])
        state = getattr(adapter, "state", None)  # Proxmox says it; others may not
        if state is None or await state(guest) != GuestState.RUNNING:
            await adapter.power(guest, GuestAction.START)
        since = time.time()
        back = await hostpower.wait_until_back(
            lambda: hostpower.boot_id(runner),
            before,
            lambda: self.b._node_healthy(host_id, since),
            self.b.reboot_patience,
        )
        if not back:
            raise RuntimeError(
                tr(
                    "The VM or container is back on its snapshot from before the update, "
                    "but the machine does not answer. Look at its console in Proxmox."
                )
            )

    async def _snapper_back(self, host_id: str, current: dict[str, Any], job: str) -> None:
        machine = self.b.linux[host_id]
        try:
            await machine.runner.run(
                ["snapper", "-q", "rollback", str(current["number"])], timeout=600
            )
        except Exception as exc:
            raise RuntimeError(
                tr(
                    "snapper could not go back to snapshot {number}: {reason}. If the "
                    "machine does not start, choose that snapshot in its boot menu.",
                    number=current["number"],
                    reason=str(exc)[:300],
                )
            ) from exc
        started = await self.b._reboot({"host": host_id, "job": f"{job}:back"})
        if not await self.b._back({"host": host_id}, started):
            raise RuntimeError(
                tr(
                    "The machine did not come back after going back to snapshot {number}. "
                    "Choose that snapshot in its boot menu.",
                    number=current["number"],
                )
            )
