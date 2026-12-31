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
from opstend.workloads.catalog import Adapter, AdapterStatus
from opstend.workloads.models import Workload
from opstend.workloads.registry import Registry
from opstend.workloads.reviews import adapt, probes
from opstend.workloads.reviews.model import UpdateReview
from opstend.workloads.reviews.probes import ProbeRun, ProbeSpec
from opstend.workloads.reviews.steps import NoRoom, NotNow, TrialResult
from opstend.workloads.updates import moved

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.reviews")


class LiveTools:
    def __init__(self, rt: Runtime, review: UpdateReview, w: Workload) -> None:
        self.rt, self.review, self.w = rt, review, w
        kept = rt.store.get(upstream.KIND, w.id)
        self.notes = upstream.AppNotes.model_validate(kept) if kept else None
        # A draft of the adapter (`reviews.adapt`) tried in place of the offered version.
        self.draft: Adapter | None = None
        change = review.adapter
        if change is not None and (doc := rt.store.get(adapt.KIND, change.pending)):
            self.draft = Adapter.model_validate(doc, extra="ignore")  # a review resumed

    @property
    def current(self) -> Adapter | None:
        """What a draft adapts: the offered version of the adapter in an adapter update,
        else the definition the application runs."""
        from opstend.actions import running_adapter

        found = (
            self._adapter()
            if self.review.kind == "adapter"
            else running_adapter(self.rt.store, self.w.id)
        )
        return found if isinstance(found, Adapter) else None

    async def adapt(self, adapter: Adapter, key: str) -> None:
        doc = {**adapter.model_dump(mode="json"), "review": self.review.id}
        await self.rt.write({"op": "put", "kind": adapt.KIND, "id": key, "data": doc})
        self.draft = adapter

    def _adapter(self) -> Any:
        from opstend.actions import adapter_of

        return adapter_of(self.rt.store, self.w.id)

    def _runner(self) -> Any:
        linux = getattr(self.rt.backend, "linux", {}) or {}
        host = linux.get(self.w.host_id or "")
        return host.runner if host is not None else None

    def _connection(self) -> Any:
        """The action of the version on trial that names its certificate authority. An
        update of the images alone keeps its ports: no probe has to follow one."""
        from opstend import vulndata

        if self.draft is None and self.review.kind != "adapter":
            return None
        return vulndata.connection_action(self.draft or self._adapter())

    async def no_room(self) -> str:
        from opstend.workloads.update_ops import NoMemoryVerdict

        backend: Any = self.rt.backend
        try:
            short = await backend.backup_ops().memory_short(self.w)
        except Exception as exc:  # not to be told: the trial itself says what is wrong
            log.info("could not ask for the free memory of %s: %s", self.w.id, exc)
            return ""
        return said(NoMemoryVerdict(short)) if short else ""

    async def try_copy(self, specs: list[ProbeSpec]) -> TrialResult:
        from opstend.workloads.update_ops import NoMemoryVerdict, NoVerdict

        backend: Any = self.rt.backend
        ops = backend.backup_ops()

        async def inspect(copy: Workload, runner: Any) -> list[ProbeRun]:
            return await probes.run(specs, copy, runner, connection=self._connection())

        try:
            if self.draft is not None:
                # Approved for this trial only; the takeover needs the passed review.
                found = self.draft.model_copy(update={"status": AdapterStatus.APPROVED})
                result = await ops.update_adapter(
                    self.w.id, found, found.version, self.review.images,
                    only_try=True, inspect=inspect,
                )  # fmt: skip
            elif self.review.kind == "adapter":
                found = self._adapter()
                if found is None or found.version != self.review.to_version:
                    # The catalog moved on: this review cannot vouch for what would run.
                    raise RuntimeError(tr("The adapter changed since the review started."))
                result = await ops.update_adapter(
                    self.w.id, found, (found.version if found else ""), self.review.images,
                    only_try=True, inspect=inspect,
                )  # fmt: skip
            else:
                result = await ops.update(
                    self.w.id, self.review.images, only_try=True, inspect=inspect
                )
        except NoVerdict as exc:
            # Another node stayed away. Counted, so that it is not reviewed without end.
            adapter = self.review.to_version if self.review.kind == "adapter" else ""
            if isinstance(exc, NoMemoryVerdict):
                raise NoRoom(said(exc)) from exc
            await ops.interrupted(self.w.id, self.review.images, exc.reason, adapter)
            raise NotNow(said(exc)) from exc
        except Exception as exc:
            # The new version did not fail: the trial could not be made now (the
            # application is busy, its host cannot be reached). It is tried again later.
            raise NotNow(said(exc)) from exc
        outcome: Outcome = result["outcome"]
        return TrialResult(
            outcome, result.get("no_trial") or "", list(outcome.inspected or []),
            result.get("tried") or {}, result.get("basis") or "",
        )  # fmt: skip

    async def probe_running(self, specs: list[ProbeSpec]) -> list[ProbeRun]:
        runner = self._runner()
        if runner is None:
            return [ProbeRun(s, False, tr("The host cannot be reached.")) for s in specs]
        return await probes.run(specs, self.w, runner)

    def widens(self) -> list[str]:
        if self.review.kind != "adapter" and self.draft is None:
            return []  # other images of the same definition: the same rights
        old, new = redefine.stored(self.w), self.draft or self._adapter()
        if old is None or new is None:
            return [tr("What the running version may do is not known; a person decides.")]
        return redefine.widens(old, new)

    def rebuilt(self) -> bool:
        if self.review.kind != "adapter":
            return False  # image updates built from source are never reviewed by the rule
        offered, _ = self.rt.adapter_update(self.w)
        return offered is not None and offered.source is not None

    async def scan_new(self) -> list[Seen] | None:
        from opstend import vulndata
        from opstend.security import images

        service = vulndata.client(self.rt)
        runner = self._runner()
        if service is None or runner is None:
            return None
        offered = self.review.images
        if not offered:
            return []  # no new image: nothing new to find
        running = {s.name: (self.w.pins.get(s.name) or s.image or "") for s in self.w.services}
        # The running images are scanned beside the new ones: what is new is what they do
        # not have, also where nothing of the running version was scanned yet.
        pseudo = [
            {"id": self.w.id, "state": "running", "pins": {},
             "services": [{"name": s, "image": i} for s, i in offered.items()]},
            {"id": f"{self.w.id}-running", "state": "running", "pins": {},
             "services": [{"name": s, "image": running[s]} for s in offered if running.get(s)]},
        ]  # fmt: skip
        try:
            found, _ = await images.scan_with_service(runner, pseudo, service)
        except Exception as exc:
            log.info("scanning the offered images of %s failed: %s", self.w.id, exc)
            return None
        before = {f.cve or f.title for f in found if f.target == f"workload/{self.w.id}-running"}
        new: dict[str, Seen] = {}
        for f in found:
            if f.target == f"workload/{self.w.id}" and (f.cve or f.title) not in before:
                new.setdefault(f.cve or f.title, f)
        return list(new.values())

    def findings_now(self) -> list[Seen]:
        target = f"workload/{self.w.id}"
        return [
            Seen.model_validate(d)
            for d in self.rt.store.list("finding")
            if d.get("target") == target
        ]

    async def moved(self) -> list[str]:
        return await moved(self.review.images, Registry())
