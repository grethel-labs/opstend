"""What the steps of a review use on a real fleet: the update path in its trying-only
form, probes from inside the application's network, the rights of two adapter versions,
the image scan and the registry."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from opstend.builder.trial import Outcome
from opstend.core.models import Finding as Seen
from opstend.i18n import said, tr
from opstend.workloads import redefine, upstream
from opstend.workloads.models import Workload
from opstend.workloads.registry import Registry
from opstend.workloads.reviews import probes
from opstend.workloads.reviews.model import UpdateReview
from opstend.workloads.reviews.probes import ProbeRun, ProbeSpec
from opstend.workloads.reviews.steps import TrialResult
from opstend.workloads.updates import moved

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.reviews")


class LiveTools:
    def __init__(self, rt: Runtime, review: UpdateReview, w: Workload) -> None:
        self.rt, self.review, self.w = rt, review, w
        kept = rt.store.get(upstream.KIND, w.id)
        self.notes = upstream.AppNotes.model_validate(kept) if kept else None

    def _adapter(self) -> Any:
        from opstend.actions import adapter_of

        return adapter_of(self.rt.store, self.w.id)

    def _runner(self) -> Any:
        linux = getattr(self.rt.backend, "linux", {}) or {}
        host = linux.get(self.w.host_id or "")
        return host.runner if host is not None else None

    async def try_copy(self, specs: list[ProbeSpec]) -> TrialResult:
        backend: Any = self.rt.backend
        ops = backend.backup_ops()

        async def inspect(copy: Workload, runner: Any) -> list[ProbeRun]:
            return await probes.run(specs, copy, runner)

        try:
            if self.review.kind == "adapter":
                found = self._adapter()
                result = await ops.update_adapter(
                    self.w.id, found, (found.version if found else ""), self.review.images,
                    only_try=True, inspect=inspect,
                )  # fmt: skip
            else:
                result = await ops.update(
                    self.w.id, self.review.images, only_try=True, inspect=inspect
                )
        except Exception as exc:
            return TrialResult(Outcome(ok=False, error=said(exc)))
        outcome: Outcome = result["outcome"]
        return TrialResult(outcome, result.get("no_trial") or "", list(outcome.inspected or []))

    async def probe_running(self, specs: list[ProbeSpec]) -> list[ProbeRun]:
        runner = self._runner()
        if runner is None:
            return [ProbeRun(s, False, tr("The host cannot be reached.")) for s in specs]
        return await probes.run(specs, self.w, runner)

    def widens(self) -> list[str]:
        if self.review.kind != "adapter":
            return []  # other images of the same definition: the same rights
        old, new = redefine.stored(self.w), self._adapter()
        if old is None or new is None:
            return [tr("What the running version may do is not known; a person decides.")]
        return redefine.widens(old, new)

    async def scan_new(self) -> list[Seen] | None:
        from opstend import vulndata
        from opstend.security import images

        service = vulndata.client(self.rt)
        runner = self._runner()
        if service is None or runner is None:
            return None
        pseudo = {
            "id": self.w.id,
            "state": "running",
            "pins": {},
            "services": [{"name": s, "image": i} for s, i in self.review.images.items()],
        }
        try:
            found, _ = await images.scan_with_service(runner, [pseudo], service)
        except Exception as exc:
            log.info("scanning the offered images of %s failed: %s", self.w.id, exc)
            return None
        return found

    def findings_now(self) -> list[Seen]:
        target = f"workload/{self.w.id}"
        return [
            Seen.model_validate(d)
            for d in self.rt.store.list("finding")
            if d.get("target") == target
        ]

    async def moved(self) -> list[str]:
        return await moved(self.review.images, Registry())
