"""API of the applications page as a shop: one answer that joins catalog, found services,
installed applications and their updates, a program's page, and where its variants fit
(docs/design-app-shop.md, "Interfaces"; see `opstend.workloads.programs`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException

from opstend.i18n import tr
from opstend.workloads import manager, programs
from opstend.workloads.catalog import Adapter, SettingType, Unfilled, localized
from opstend.workloads.models import Environment, Workload, WorkloadState
from opstend.workloads.plan import candidates, reservations
from opstend.workloads.requirements import BLOCKING

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.api")

# Which reason a host that does not fit names first: what no waiting changes (the kind of
# machine, a device it lacks), then what its adapter requires, then room.
WEIGHT = ("measured", "platform", "arch", "role", "health", "devices", "device_memory")
LAST = ("memory", "cpu", "ports")


def weightiest(checks: list[dict[str, Any]]) -> str | None:
    """The text of the weightiest check that keeps an application off a host."""
    blocking = [c for c in checks if c["outcome"] in BLOCKING]

    def rank(c: dict[str, Any]) -> int:
        kind = c["kind"]
        if kind in WEIGHT:
            return WEIGHT.index(kind)
        return len(WEIGHT) + 1 + LAST.index(kind) if kind in LAST else len(WEIGHT)

    return str(min(blocking, key=rank)["text"]) if blocking else None


def fits(rt: Runtime, adapter: Adapter) -> tuple[list[str], list[dict[str, str]]]:
    """The hosts an application of this adapter, with its defaults, fits on, and why not
    on the others: the placement check of an installation (`/api/workloads/preview`)."""
    values = {
        s.name: s.default if s.default is not None else (s.options[0] if s.options else "x")
        for s in adapter.settings
        if s.type != SettingType.SECRET
    }
    request = manager.InstallRequest(
        adapter=adapter.id,
        id="fit-check",
        name=adapter.name,
        settings=values,
        environment=Environment.PRODUCTION,
    )
    try:
        w = manager.build(request, adapter, manager.secret_placeholders(adapter))
    except Unfilled as exc:
        return [], [{"host": "", "text": exc.reason}]
    except ValueError:
        # A check of the application's record: its text quotes what it was given.
        log.exception("adapter %s makes no application with its defaults", adapter.id)
        text = tr("OpsTend could not check where this variant fits. Its log says why.")
        return [], [{"host": "", "text": text}]
    others = [
        Workload.model_validate(d)
        for d in rt.store.list("workload")
        if d.get("state") != WorkloadState.REMOVED
    ]
    ranked = candidates(
        w, rt.fleet().hosts(), [], reservations(others), adapter.architectures, others
    )
    fit = [c.name for c in ranked if c.fits]
    why = [
        {"host": c.name, "text": weightiest(c.checks) or tr("It does not fit there.")}
        for c in ranked
        if not c.fits
    ]
    return fit, why


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
) -> None:
    def program(program_id: str) -> programs.Group:
        builtin = set(rt.catalog)
        found = next(
            (g for g in programs.group(rt.adapters().values(), builtin) if g.id == program_id),
            None,
        )
        if found is None:
            raise HTTPException(404, tr("There is no program {id}.", id=program_id))
        return found

    @app.get("/api/apps/overview", tags=["Applications"])
    async def apps_overview(_: Any = Depends(viewer)) -> dict[str, Any]:
        """Everything the applications page shows, in one answer: each program (adapters
        of one program from one place) with its variants, its installed applications and
        sandboxes and the state of each one's update, services the sources offer that
        nobody took yet (`mark: new`, `found`), when the sources were looked at, and the
        fleet's default update rule. Texts are in the reader's language."""
        return programs.overview(rt)

    @app.get("/api/apps/programs/{program_id}", tags=["Applications"])
    async def apps_program(program_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """One program as in the overview, with each variant's whole adapter (as
        `GET /api/catalog/{id}` gives it) under `variants[].definition`."""
        shown = next((p for p in programs.build(rt) if p["id"] == program_id), None)
        if shown is None:
            raise HTTPException(404, tr("There is no program {id}.", id=program_id))
        adapters = rt.adapters()
        for v in shown["variants"]:
            v["definition"] = localized(adapters[v["adapter"]].model_dump(mode="json"))
        return shown

    @app.get("/api/apps/programs/{program_id}/fit", tags=["Applications"])
    async def apps_program_fit(program_id: str, _: Any = Depends(operator)) -> dict[str, Any]:
        """Which hosts each variant of a program fits on, with its defaults, and why not on
        the others; `recommended` is the first variant by `order` that fits a host and is
        no part, or null."""
        found = program(program_id)
        out = []
        where: dict[str, list[str]] = {}
        for adapter in found.variants:
            fit, why = fits(rt, adapter)
            where[adapter.id] = fit
            out.append({"adapter": adapter.id, "fits": fit, "reasons": why})
        return {"variants": out, "recommended": programs.recommended(found, where)}
