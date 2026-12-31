"""Storage locations and the backup rules in the web app."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import Field

from opstend import actions
from opstend.api import settings_index_api
from opstend.api.asking import in_person
from opstend.api.auth import Session, Sessions
from opstend.api.confirm import confirm as confirm_identity
from opstend.api.users import Confirmed
from opstend.core.jobs import Job, Step
from opstend.core.models import Model
from opstend.core.policy import Category
from opstend.i18n import said, tr
from opstend.workloads import locations, superseded, thinning
from opstend.workloads.backups import (
    DIRECTORY_DATA,
    DIRECTORY_FULL,
    KIND,
    data_volumes,
    good_record,
)
from opstend.workloads.models import Environment, Workload

if TYPE_CHECKING:
    from opstend.runtime import Runtime

# How long a request of the web app waits for an operation on an exclusive location
# (Internxt) to end before it answers 409; jobs wait longer (`BackupOps.lane_patience`).
LANE_WAIT = 30.0
SECRET_FIELDS = ("login", "access_key", "secret_key", "ssh_key", "remote", "password", "code")


class Secrets(Model):
    # Left empty, a stored secret stays as it is. `password` is the restic repository
    # password of this location alone; a server's own password is `login`.
    login: str = Field(default="", max_length=500)
    access_key: str = Field(default="", max_length=200)
    secret_key: str = Field(default="", max_length=200)
    ssh_key: str = Field(default="", max_length=8000)
    remote: str = Field(default="", max_length=8000)
    password: str = Field(default="", max_length=200)
    code: str = Field(default="", max_length=40)


class LocationBody(Confirmed):
    name: str = Field(min_length=1, max_length=80)
    kind: str = Field(max_length=20)
    target: dict[str, Any] = Field(default_factory=dict)
    append_only: bool = False
    # A new location becomes a backup target (with the default number of copies kept).
    backup_target: bool = True
    secrets: Secrets = Field(default_factory=Secrets)


class InternxtSignIn(Confirmed):
    login: str = Field(min_length=1, max_length=500)
    code: str = Field(default="", max_length=40)


class RulesBody(Confirmed):
    backup_targets: list[locations.BackupTarget] = Field(max_length=50)


def operations(rt: Runtime) -> Any:
    """The operations on backups for a request: they wait only `LANE_WAIT` for the lease
    of an exclusive location."""
    ops = cast(Any, rt.backend).backup_ops()
    ops.lane_patience = LANE_WAIT
    return ops


def machinery(rt: Runtime) -> tuple[Any, dict[str, Any]]:
    """The operations on backups and the machines that may copy to storage outside."""
    backend = cast(Any, rt.backend)
    nodes: dict[str, Any] = backend.storage_nodes()
    # Any controller can serve the web app: this machine's own agent is always at hand, the
    # others are reached over the cluster like for every job (`Machines`).
    if rt.config.node.id in nodes:
        nodes[rt.config.node.id] = rt.runner_for(rt.config.node.id)
    if not nodes:
        raise HTTPException(409, tr("None of your machines may copy to storage outside the fleet."))
    return operations(rt), nodes


def lock(rt: Runtime) -> asyncio.Lock:
    """One change of storage locations at a time: a failed add takes back what it wrote,
    which must not touch what another add has just used."""
    held = cast(Any, rt).__dict__
    return cast(asyncio.Lock, held.setdefault("_storage_lock", asyncio.Lock()))


async def forget(rt: Runtime, loc: locations.Location) -> None:
    """Remove a location with its secrets and the request to sign in again."""
    for sid in loc.secrets.values():
        await rt.write({"op": "delete", "kind": "secret", "id": sid})
    await rt.write({"op": "delete", "kind": locations.SIGN_IN, "id": loc.id})
    await rt.write({"op": "delete", "kind": locations.LANE, "id": loc.id})
    await rt.write({"op": "delete", "kind": locations.SUPERSEDED, "id": loc.id})
    await rt.write({"op": "delete", "kind": locations.KIND, "id": loc.id})


def routes(
    app: FastAPI,
    rt: Runtime,
    sessions: Sessions,
    admin: Callable[..., Any],
    interactive: Callable[..., Any],
) -> None:
    def confirm(s: Session, password: str) -> None:
        confirm_identity(rt, sessions, s, password)

    def changing(s: Session, body: Confirmed) -> None:
        confirm(s, body.your_password)
        if rt.demo:
            raise HTTPException(409, tr("The demo does not connect to any storage."))

    def shown(loc: locations.Location) -> dict[str, Any]:
        """A location as the browser sees it: never a secret nor where one is kept."""
        return {
            "id": loc.id,
            "name": loc.name,
            "kind": loc.kind,
            "target": loc.target,
            "where": locations.describe(loc),
            "use": loc.use,
            "append_only": loc.append_only,
            "own_repository_key": "password" in loc.secrets,
            **superseded.shown(rt.store, loc),
            "needs_sign_in": rt.store.get(locations.SIGN_IN, loc.id) is not None,
            "checked": loc.checked,
            "created_at": loc.created_at.isoformat(),
        }

    def row(ident: str, name: str, last: dict[str, Any], found: list[Any]) -> dict[str, Any]:
        copies = {}
        for loc in found:
            state = locations.copy_state(last, loc)
            if state:
                copies[loc.id] = {
                    "state": state.get("state"),
                    "at": state.get("at"),
                    "error": state.get("error", ""),
                    "verified": (state.get("verified") or {}).get("at"),
                    "verify_failed": state.get("verify_failed"),
                    "damage": state.get("damage"),
                }
        return {"workload": ident, "name": name, "backup": last.get("created_at"), "copies": copies}

    def overview() -> dict[str, Any]:
        apps = [
            Workload.model_validate(d)
            for d in rt.store.list("workload")
            if d.get("environment") == Environment.PRODUCTION and d.get("state") != "removed"
        ]
        newest: dict[str, dict[str, Any]] = {}
        for d in sorted(rt.store.list(KIND), key=lambda d: d["created_at"]):
            if good_record(d):
                newest[d["workload_id"]] = d
        found = locations.list_locations(rt.store)
        rows = []
        for w in (w for w in apps if data_volumes(w)):
            rows.append(row(w.id, w.name, newest.get(w.id) or {}, found))
        for ident, name in (
            (DIRECTORY_DATA, tr("the Directory: people, groups and DNS")),
            (DIRECTORY_FULL, tr("the Directory: whole state")),
        ):
            if last := newest.get(ident):
                rows.append(row(ident, name, last, found))
        rules = locations.rules(rt.store)
        return {
            "locations": [shown(loc) for loc in found],
            "rules": {"backup_targets": [t.model_dump() for t in rules.backup_targets]},
            "applications": rows,
            # Where old copies are not cleared away (workloads.thinning).
            "held": [s.shown() for s in thinning.told(rt.store) if s.location],
        }

    def location_or_404(location_id: str) -> locations.Location:
        loc = locations.get(rt.store, location_id)
        if loc is None:
            raise HTTPException(404, tr("This storage location no longer exists."))
        return loc

    async def saved(
        s: Session, body: LocationBody, location_id: str | None, action: str
    ) -> dict[str, Any]:
        changing(s, body)
        ops, nodes = machinery(rt)
        given = {k: v for k, v in body.secrets.model_dump().items() if v}
        try:
            async with lock(rt):
                answer = await locations.save(
                    store=rt.store,
                    vault=rt.vault,
                    write=rt.write,
                    ops=ops,
                    nodes=nodes,
                    location_id=location_id,
                    name=body.name,
                    kind=body.kind,
                    target=body.target,
                    append_only=body.append_only,
                    given=given,
                    join_rules=body.backup_target,
                )
        except locations.Invalid as exc:
            raise HTTPException(422, str(exc)) from exc
        except locations.Conflict as exc:
            detail: Any = {"need": exc.need, "detail": said(exc)} if exc.need else str(exc)
            raise HTTPException(409, detail) from exc
        except (RuntimeError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc
        loc = location_or_404(answer["id"])
        rt.audit.record(
            s.user, action, "cluster", detail={"id": loc.id, "where": locations.describe(loc)}
        )
        return answer

    @app.get("/api/storage", tags=["Backups outside the fleet"])
    async def state(_: Session = Depends(admin)) -> dict[str, Any]:
        """Every storage location (never its secrets), the rules saying which of them
        backups go to, and for each application where its newest backup has been copied.
        """
        return overview()

    @app.post("/api/storage/locations", tags=["Backups outside the fleet"])
    async def add(body: LocationBody, s: Session = Depends(interactive)) -> dict[str, Any]:
        """Test a new location from every machine of yours and keep it if one reaches it.
        The first location also makes the repository password all locations share; the
        answer holds it **once**: keep it with the recovery code. For Internxt, the
        sign-in (`login`, and `code` when asked) happens first; a missing two-factor
        code answers 409 with `need: code` and nothing is kept.
        """
        return await saved(s, body, None, "storage.add")

    @app.put("/api/storage/locations/{location_id}", tags=["Backups outside the fleet"])
    async def edit(
        location_id: str, body: LocationBody, s: Session = Depends(interactive)
    ) -> dict[str, Any]:
        """Change a location and test it again. A secret left empty stays as it is; the
        old location stays when the test fails.
        """
        location_or_404(location_id)
        return await saved(s, body, location_id, "storage.edit")

    @app.delete("/api/storage/locations/{location_id}", tags=["Backups outside the fleet"])
    async def remove(
        location_id: str, body: Confirmed, s: Session = Depends(interactive)
    ) -> dict[str, Any]:
        """Remove a location and its secrets. What is stored there stays there. Refused
        while backups still go there: take it out of the rules first.
        """
        changing(s, body)
        loc = location_or_404(location_id)
        for place, target in enumerate(locations.rules(rt.store).backup_targets, 1):
            if target.location == loc.id:
                raise HTTPException(
                    409,
                    tr(
                        "Backups still go to {name} (backup target {place} in the rules). "
                        "Take it out of the rules first.",
                        name=loc.name,
                        place=place,
                    ),
                )
        async with lock(rt):
            await forget(rt, loc)
        rt.audit.record(
            s.user, "storage.remove", "cluster", detail={"where": locations.describe(loc)}
        )
        return overview()

    @app.post("/api/storage/locations/{location_id}/start-new", tags=["Backups outside the fleet"])
    async def start_new(location_id: str, s: Session = Depends(admin)) -> Any:
        """Prepare a new folder for a damaged storage: it takes the copies from then on,
        and the damaged one stays for reading only. Nothing happens before the job is
        approved.
        """
        loc = location_or_404(location_id)
        if why := superseded.refused(rt.store, loc):
            raise HTTPException(409, why)
        step = Step(action="storage.start_new", params={"location": loc.id})
        _category, title = actions.descriptions(rt.store)[step.action]
        job = Job(
            title=str(title(step.params)),
            category=Category.BACKUP,
            target=f"storage/{loc.id}",
            steps=[step],
            requested_by=s.user,
        )
        from opstend.api.app import dump

        return dump(await rt.engine.preview(job))

    @app.post("/api/storage/locations/{location_id}/check", tags=["Backups outside the fleet"])
    async def check(location_id: str, s: Session = Depends(interactive)) -> dict[str, Any]:
        """Test a location now from every machine of yours; the answer is what each
        machine saw and, where the storage can tell, how much room is left.
        """
        loc = location_or_404(location_id)
        if rt.demo:
            raise HTTPException(409, tr("The demo does not connect to any storage."))
        ops, nodes = machinery(rt)
        try:
            found = await ops.check_location(loc.id, nodes)
        except (RuntimeError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc
        rt.audit.record(
            s.user, "storage.check", "cluster", detail={"where": locations.describe(loc)}
        )
        return dict(found)

    @app.post("/api/storage/locations/{location_id}/sign-in", tags=["Backups outside the fleet"])
    async def sign_in(
        location_id: str, body: InternxtSignIn, s: Session = Depends(interactive)
    ) -> dict[str, Any]:
        """Sign in to an Internxt location again (after a password change or when it asked
        for a two-factor code). The new sign-in replaces the old one and the request to
        sign in disappears. A missing code answers 409 with `need: code`; while another
        operation runs on the location for more than half a minute, 409 too.
        """
        changing(s, body)
        loc = location_or_404(location_id)
        if loc.kind != "internxt":
            raise HTTPException(409, tr("Only Internxt needs to be signed in to."))
        ops, nodes = machinery(rt)
        runner = next((r for r in nodes.values() if r is not None), None)
        if runner is None:
            raise HTTPException(409, tr("None of your machines can be reached right now."))
        try:
            # Internxt rotates the token: no other operation runs there meanwhile.
            async with ops.one_at_a_time(loc):
                remote = await locations.sign_in_internxt(
                    runner, locations.node_target(loc), body.login, body.code
                )
                await ops.signed_in(loc.id, body.login, remote)
        except locations.Conflict as exc:
            detail: Any = {"need": exc.need, "detail": said(exc)} if exc.need else str(exc)
            raise HTTPException(409, detail) from exc
        except (RuntimeError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc
        try:  # the sign-in is done; a test that fails now does not undo it
            ok = bool((await ops.check_location(loc.id, nodes))["ok"])
        except (RuntimeError, OSError):
            ok = False
        rt.audit.record(
            s.user, "storage.sign_in", "cluster", detail={"where": locations.describe(loc)}
        )
        return {"id": loc.id, "ok": ok}

    @app.put("/api/storage/rules", tags=["Backups outside the fleet"])
    async def set_rules(body: RulesBody, request: Request, s: Session = Depends(admin)) -> Any:
        """Say which locations every backup is copied to (in this order) and how many
        copies each keeps. An unknown location is refused. Prepares a job (`202`), which
        only an administrator signed in to the web app approves. In the web app, send your
        own password here; a job prepared with an API token asks the approver for it.
        """
        proven: tuple[str, ...] = ()
        if in_person(request, s):
            changing(s, body)
            proven = ("password",)
        targets = [{"id": t.location, "keep": t.keep.model_dump(mode="json")}
                   for t in body.backup_targets]  # fmt: skip
        return await settings_index_api.replace(
            rt, request, s, "backup-targets", {"targets": targets}, overview,
            read_at="/api/storage", proven=proven,
        )  # fmt: skip
