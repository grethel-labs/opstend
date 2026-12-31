"""Carrying out a host update with its way back (see `updates.host_way_back`).

The steps run on the leader through the live backend: lend the vote of the controller
on the machine, stop its applications, take the way back, install, check, keep, start
the applications, give the vote back. A failing step makes the job engine roll back the
steps before it: the rollback of the way back and of the update itself both go back to
the snapshot, once; then the applications start again and the vote comes back.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from opstend import hostpower, i18n
from opstend.adapters.base import GuestAction
from opstend.adapters.linux import ALWAYS_STARTED, parse_always_started
from opstend.cluster import lent_votes
from opstend.core.jobs import NOTE, Kept, StepFailed, Untouched
from opstend.core.models import GuestState
from opstend.i18n import joined, tr, trn
from opstend.selfmanage import security_timing
from opstend.updates import host_mode, host_security, zfs_boot
from opstend.updates import host_way_back as wb

if TYPE_CHECKING:
    from opstend.actions import LiveBackend

log = logging.getLogger("opstend.updates")

FAILED_UNITS = ["systemctl", "list-units", "--failed", "--plain", "--no-legend"]
# What starts containers at boot, and how long one may still take once that is through.
STARTERS = ["systemctl", "is-active", "podman-restart.service", "opstend-boot-containers.service"]
SETTLE = 45.0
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

    async def _containers(self, host_id: str) -> dict[str, tuple[bool, int]] | None:
        """The containers that start with the machine and are not OpsTend's own, see
        `adapters.linux.parse_always_started`. None where that cannot be told."""
        machine = self.b.linux[host_id]
        if not getattr(machine.facts, "podman", None):
            return None
        res = await machine.runner.run(ALWAYS_STARTED, check=False, timeout=60)
        if res.code != 0:
            return None
        try:
            return parse_always_started(res.stdout)
        except ValueError:
            return None

    async def _starting(self, host_id: str) -> bool:
        """Whether the containers of the machine are still being started."""
        runner = self.b.linux[host_id].runner
        res = await runner.run(STARTERS, check=False, timeout=60)
        return "activating" in res.stdout.split()

    async def _gone(self, host_id: str, before: dict[str, int]) -> list[str]:
        """Which of the containers that ran before the update do not run and were not
        started again since. One that was, and has ended in between (a task that is run
        over and over), did start. They are started one after another after a restart:
        it waits while that is under way and a little longer, so that a machine whose
        container stays down goes back soon."""
        loop = asyncio.get_running_loop()
        until = loop.time() + self.b.reboot_patience
        settled: float | None = None
        while True:
            now = await self._containers(host_id) or {}
            gone = sorted(
                name
                for name, (runs, started) in now.items()
                if name in before and not runs and started <= before[name]
            )
            if not gone or loop.time() >= until:
                return gone
            if await self._starting(host_id):
                settled = None
            elif settled is None:
                settled = loop.time() + SETTLE
            elif loop.time() >= settled:
                return gone
            await asyncio.sleep(min(self.b.poll, max(0.0, until - loop.time())))

    async def _wait(self, done: Any, patience: float) -> bool:
        """Look every `poll` seconds whether `done()` holds, for up to `patience`."""
        loop = asyncio.get_running_loop()
        until = loop.time() + patience
        while not done():
            if loop.time() >= until:
                return False
            await asyncio.sleep(min(self.b.poll, max(0.0, until - loop.time())))
        return True

    def _votes(self, node: str) -> bool:
        voters = getattr(self.b, "voters", None)
        if callable(voters):
            return node in voters()
        return bool((self.store.get("node", node) or {}).get("voter"))

    def _node_name(self, node: str) -> str:
        return str((self.store.get("node", node) or {}).get("name") or node)

    # -- 0. the vote of the controller on the machine ----------------------------------

    async def lend(self, p: dict[str, Any]) -> dict[str, Any]:
        """The controller on the machine gives up its vote until the update proved good
        (see `cluster.lent_votes`). If it leads, another controller takes over the lead
        and carries this job on: the step is safe to run again."""
        node, job = p["node"], p["job"]
        loan = self.store.get(lent_votes.KIND, node) or {}
        if loan.get("job") != job or loan.get("state") != lent_votes.LENT:
            doc = lent_votes.lend(node, job, p["host"])
            await self.b.write({"op": "put", "kind": lent_votes.KIND, "id": node, "data": doc})
        if not await self._wait(lambda: not self._votes(node), self.b.vote_patience):
            raise RuntimeError(
                trn(
                    "{node} did not hand over its vote within {minutes} minute. Nothing was "
                    "changed on the machine.",
                    "{node} did not hand over its vote within {minutes} minutes. Nothing "
                    "was changed on the machine.",
                    node=self._node_name(node),
                    minutes=math.ceil(self.b.vote_patience / 60),
                    by="minutes",
                )
            )
        return {"node": node, "job": job}

    async def give_back(self, p: dict[str, Any], wait: bool = True) -> dict[str, Any]:
        """The update is over: the node gets its vote back once it is healthy. Never
        fails; when the job ends, the vote comes back anyway."""
        node, job = p["node"], p.get("job")
        loan = self.store.get(lent_votes.KIND, node) or {}
        if loan and loan.get("job") == job and loan.get("state") == lent_votes.LENT:
            doc = {**loan, "state": lent_votes.RETURNING}
            await self.b.write({"op": "put", "kind": lent_votes.KIND, "id": node, "data": doc})
        back = not wait or await self._wait(lambda: self._votes(node), self.b.vote_patience)
        return {"node": node, "votes": self._votes(node), "waited": wait and back}

    # -- 0. the applications on the machine --------------------------------------------

    async def stop_apps(self, p: dict[str, Any]) -> dict[str, Any]:
        """Stop the applications and remove their containers (their volumes stay), so
        that a reboot does not start them: whatever they write before going back would
        be lost. Safe to run again."""
        from opstend.workloads import manager
        from opstend.workloads.backends import backend_for
        from opstend.workloads.models import Workload

        host_id, job, wanted = p["host"], p["job"], list(p["workloads"])
        doc = wb.record(self.store, host_id)
        mine = (doc.get("apps") or {}).get("job") == job
        others = sorted(set(wb.apps_on(self.store, host_id)) - set(wanted))
        if others:
            names = ", ".join(self._app_name(w) for w in others)
            raise StepFailed(
                tr(
                    "Other applications run on this machine than when this update was "
                    "prepared ({names}). Nothing was changed; prepare the update again.",
                    names=names,
                ),
                {"apps_came": others},  # the job's page offers to prepare it again
            )
        if not mine:
            before = {
                w: (self.store.get("workload", w) or {}).get("state", "running") for w in wanted
            }
            doc["apps"] = {"job": job, "at": datetime.now(UTC).isoformat(), "before": before}
            await self._save(doc)
        runner = self.b.linux[host_id].runner
        apps: list[tuple[str, Workload]] = []
        for wid in wanted:
            wdoc = self.store.get("workload", wid)
            if wdoc is None:
                continue  # removed in the meantime
            if wdoc.get("state") != "stopped":
                said = tr("Stopped while its machine is updated; it starts again after the check.")
                wdoc = i18n.with_text({**wdoc, "state": "stopped"}, "message", said)
                await self.b.write({"op": "put", "kind": "workload", "id": wid, "data": wdoc})
            app = Workload.model_validate(wdoc)
            if backend_for(app).units(app):
                apps.append((str(wdoc.get("name") or wid), app))
        # Side by side: each gets the time it needs, and the machine is not down for the sum.
        ended = await asyncio.gather(
            *(manager.end(app, runner) for _, app in apps), return_exceptions=True
        )
        for one in ended:
            if isinstance(one, BaseException):
                raise one
        killed = [name for one in ended if isinstance(one, list) for name in one]
        for shown, app in apps:
            backend = backend_for(app)
            containers = backend.units(app)
            await backend.discard(runner, containers, timeout=300)
            for name in containers:
                if await backend.exists(runner, name):
                    raise RuntimeError(
                        tr(
                            "{app} could not be stopped for the update ({name} is still there).",
                            app=shown,
                            name=name,
                        )
                    )
        note = {NOTE: manager.killed_text(killed)} if killed else {}
        return {"job": job, "workloads": wanted, **note}

    def _app_name(self, wid: str) -> str:
        return str((self.store.get("workload", wid) or {}).get("name") or wid)

    async def start_apps(self, p: dict[str, Any]) -> dict[str, Any]:
        """Start the applications this job stopped and check them. What a person changed
        in the meantime (started, removed) is left as it is."""
        from opstend.workloads import manager
        from opstend.workloads.models import Workload

        host_id, job = p["host"], p.get("job")
        doc = wb.record(self.store, host_id)
        apps = doc.get("apps") or {}
        if apps.get("job") != job:
            return {"started": []}
        failed = []
        for wid, before in (apps.get("before") or {}).items():
            wdoc = self.store.get("workload", wid)
            if wdoc is None or wdoc.get("state") != "stopped":
                continue
            wl = Workload.model_validate(wdoc)
            manager.restore_checks(wl, self.b._adapters())
            try:
                await self.b._start_app(wl)
            except Exception as exc:
                failed.append(f"{wl.name}: {str(exc)[:300]}")
                wdoc = i18n.with_text({**wdoc, "state": "failed"}, "message", str(exc)[:500])
            else:
                state = before if before in wb.APPS else "running"
                wdoc = i18n.with_text({**wdoc, "state": state}, "message", "")
            await self.b.write({"op": "put", "kind": "workload", "id": wid, "data": wdoc})
        at = datetime.fromisoformat(str(apps.get("at")))
        minutes = max(1, math.ceil((datetime.now(UTC) - at).total_seconds() / 60))
        doc = wb.record(self.store, host_id)
        doc["apps"] = {**apps, "done": True}
        doc["apps_minutes"] = minutes
        await self._save(doc)
        if failed:
            raise RuntimeError(
                tr("These applications did not start again: {apps}.", apps="; ".join(failed))
            )
        # Also those an earlier leader started before it handed this job on.
        running = [
            w for w in apps.get("before") or {}
            if (self.store.get("workload", w) or {}).get("state") in wb.APPS
        ]  # fmt: skip
        return {"started": running, "minutes": minutes}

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
        if p["way"] == wb.PROXMOX:
            await self._ready_for_snapshot(p)
        failed = await self._failed_units(host_id)
        found: dict[str, Any] = {"failed_before": sorted(failed) if failed is not None else None}
        containers = await self._containers(host_id) or {}
        found["running_before"] = {n: at for n, (runs, at) in containers.items() if runs}
        try:
            if p["way"] == wb.PROXMOX:
                guest, adapter = self.b._guest(p["guest"])
                name = wb.snapshot_name(job)
                if not any(s.name == name for s in guest.snapshots):  # taken already
                    await adapter.snapshot(guest, name, wb.SNAPSHOT_DESCRIPTION)
                found |= {"guest": p["guest"], "name": name}
            elif p["way"] == zfs_boot.WAY:
                name = "opstend-update-" + hashlib.sha256(job.encode()).hexdigest()[:24]
                saved = await zfs_boot.remote(machine.runner, "take", name=name)
                found |= {
                    "source": saved["source"],
                    "boot_environment": saved["clone"],
                    "name": name,
                }
            else:
                out = await machine.runner.run(
                    ["snapper", "-q", "create", "--type", "pre", *SNAPPER_CREATE], timeout=600
                )
                found |= {"number": wb.parse_number(out.stdout)}
        except Exception as exc:
            reason = i18n.said(exc, 300) or type(exc).__name__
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
            **{k: v for k, v in found.items() if k not in ("failed_before", "running_before")},
        }

    async def _ready_for_snapshot(self, p: dict[str, Any]) -> None:
        """Before a Proxmox snapshot: nothing runs on the machine that going back would
        lose, its node does not vote, and its copy of the log holds what was decided so
        far (that its vote was lent, that its applications stopped)."""
        host_id, node = p["host"], p.get("node") or ""
        running = wb.apps_on(self.store, host_id)
        if running:
            names = ", ".join(self._app_name(w) for w in running)
            came = tr(
                "Applications run on this machine by now that were not there when this update "
                "was prepared ({names}). Nothing was changed.",
                names=names,
            )
            host = self.store.get("host", host_id)
            by_hand = host is None or host_mode.effective(self.store, host) == host_mode.Mode.MANUAL
            then = (
                tr("Prepare the update again.")
                if by_hand
                else tr("OpsTend prepares the update again by itself.")
            )
            # Kept on the step for the job's page, which offers to prepare it again.
            output = {"apps_came": sorted(running)} if by_hand else {}
            raise Untouched(joined([came, then], " "), output)
        if not node:
            return
        if self._votes(node):
            raise RuntimeError(
                tr(
                    "{node} still votes, so no snapshot was taken. Nothing was changed; "
                    "prepare the update again.",
                    node=self._node_name(node),
                )
            )
        raft = self.b.consensus
        if raft is None or node not in raft.targets:
            return  # it lives from views: a view replaces everything it has
        target = raft.commit_index
        if not await self._wait(
            lambda: raft.match_index.get(node, 0) >= target, self.b.vote_patience
        ):
            raise RuntimeError(
                tr(
                    "{node} did not confirm the latest decisions of the cluster, so no "
                    "snapshot was taken. Nothing was changed.",
                    node=self._node_name(node),
                )
            )

    # -- 2. the update ---------------------------------------------------------------

    async def patch(self, p: dict[str, Any]) -> dict[str, Any]:
        host_id = p["host"]
        machine = self.b.linux[host_id]
        await machine.detect()
        pick = None
        if p.get("security_only") and machine.facts.security == host_security.DATA:
            pick = host_security.picker(self.store, self.store.get("host", host_id) or {})
        installed = await machine.upgrade(
            security_only=bool(p.get("security_only")),
            pick=pick,
            removes=[str(name) for name in p.get("removes") or []],
        )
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
        under_way = hostpower.under_way(self.store, host_id, f"{job}:check")
        # Ran at once outside the window: the reboot follows the setting for security
        # updates. One that began already is carried on.
        later = None if under_way else security_timing.reboot_waits(self.store, job)
        needs = bool(under_way) or await machine.reboot_required()
        if needs and later:
            waits = later  # it is proposed for the window, as a reboot of its own
        elif needs:
            try:
                started = await self.b._reboot({"host": host_id, "job": f"{job}:check"})
            except hostpower.RebootRefused as exc:
                waits = exc.args[0] if exc.args else str(exc)  # it reboots later, when it can
            else:
                rebooted = True
                if not await self.b._back({"host": host_id}, started):
                    raise RuntimeError(
                        trn(
                            "The machine did not come back within {minutes} minute after the "
                            "reboot.",
                            "The machine did not come back within {minutes} minutes after "
                            "the reboot.",
                            minutes=minutes,
                            by="minutes",
                        )
                    )
        if not rebooted and not await self._answers(host_id, time.time() - 600):
            raise RuntimeError(
                trn(
                    "The machine's agent or OpsTend node did not answer within {minutes} minute "
                    "after the update.",
                    "The machine's agent or OpsTend node did not answer within {minutes} "
                    "minutes after the update.",
                    minutes=minutes,
                    by="minutes",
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
        if gone := await self._gone(host_id, current.get("running_before") or {}):
            raise RuntimeError(
                tr(
                    "After the update these containers did not run again: {names}.",
                    names=", ".join(gone[:10]),
                )
            )
        # Shown under the step, in the reader's language.
        return i18n.with_text({"rebooted": rebooted}, "reboot_waits", waits)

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
        if old.get("way") == zfs_boot.WAY:
            await zfs_boot.remote(
                self.b.linux[host_id].runner, "remove", name=old["name"], source=old["source"]
            )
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
        elif current["way"] == zfs_boot.WAY:
            await self._zfs_back(host_id, current, job)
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

    async def _zfs_back(self, host_id: str, current: dict[str, Any], job: str) -> None:
        runner = self.b.linux[host_id].runner
        environment = current["boot_environment"]
        try:
            selected = await zfs_boot.remote(
                runner, "select", name=current["name"], source=current["source"]
            )
            if selected["root"] != environment:
                started = await self.b._reboot({"host": host_id, "job": f"{job}:back"})
                if not await self.b._back({"host": host_id}, started):
                    raise RuntimeError(tr("The machine did not come back after the reboot"))
            if (await zfs_boot.remote(runner, "probe")).get("root") != environment:
                raise RuntimeError(tr("The machine started from a different boot environment"))
        except Exception as exc:
            raise RuntimeError(
                tr(
                    "Could not return automatically to {environment}. Choose it in ZFSBootMenu: "
                    "{reason}",
                    environment=environment,
                    reason=i18n.said(exc, 300),
                )
            ) from exc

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
                    reason=i18n.said(exc, 300),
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
