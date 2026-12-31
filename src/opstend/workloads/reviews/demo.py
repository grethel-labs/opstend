"""Reviews in the demo: every step answers as on a healthy copy, without hosts."""

from __future__ import annotations

from typing import Any

from opstend.builder.trial import Outcome
from opstend.core.models import Finding as Seen
from opstend.workloads.models import Workload
from opstend.workloads.reviews.model import UpdateReview
from opstend.workloads.reviews.probes import ProbeRun, ProbeSpec
from opstend.workloads.reviews.steps import TrialResult


class DemoTools:
    notes = None
    current = None  # the demo has no model, so nothing is adapted

    async def adapt(self, adapter: Any, key: str) -> None:
        raise RuntimeError("the demo adapts no adapter")

    async def no_room(self) -> str:
        return ""

    async def try_copy(self, specs: list[ProbeSpec]) -> TrialResult:
        checks = [{"name": "web", "ok": True}]
        runs = [ProbeRun(s, True, "", (200,)) for s in specs]
        return TrialResult(Outcome(ok=True, checks=checks), "", runs)

    async def probe_running(self, specs: list[ProbeSpec]) -> list[ProbeRun]:
        return [ProbeRun(s, True, "", (200,)) for s in specs]

    def widens(self) -> list[str]:
        return []

    def rebuilt(self) -> bool:
        return False

    async def scan_new(self) -> list[Seen] | None:
        return []

    def findings_now(self) -> list[Seen]:
        return []

    async def moved(self) -> list[str]:
        return []


def tools(_review: UpdateReview, _w: Workload) -> Any:
    return DemoTools()
