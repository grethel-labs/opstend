"""API for the application catalog, workloads, sandboxes and adapters."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import re
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import yaml
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from opstend import actions, appaccess, secrets_carry, vulndata
from opstend.ai_tools import bridge
from opstend.api import containers_api, settings_index_api
from opstend.api.names import by_id_or_name
from opstend.builder import discovery
from opstend.builder import draft as draft_rules
from opstend.builder import image as image_build
from opstend.builder.built import containerfile_path, needs_build
from opstend.core.host_names import name_of
from opstend.core.jobs import PERSON, Job, JobError, JobState, Step
from opstend.core.models import Host, NodeState, Platform, Trust, trust_of, utcnow
from opstend.core.store import Store
from opstend.deploy import analyzer
from opstend.deploy.spec import WorkloadSpec, validate
from opstend.entry import guard as entry_guard
from opstend.entry import service as entry_service
from opstend.entry.endpoint import endpoint_of
from opstend.i18n import joined, tr, translate
from opstend.memory_guard import events as memory_events
from opstend.security.catalog import approved_images
from opstend.selfmanage import recovery
from opstend.settings_connections import NEXT
from opstend.settings_index import GROUPS
from opstend.subscriptions import lookup, store
from opstend.system_services import role_of
from opstend.workloads import (
    agreements,
    aside,
    clone_address,
    comeback,
    config_view,
    configure,
    declined,
    entry_ports,
    first_start,
    guest_images,
    guest_network,
    guest_reach,
    holdback,
    host_ufw,
    kept,
    locations,
    lost,
    manager,
    outside_damage,
    pending,
    porting,
    redefine,
    requirements,
    set_aside,
    sizing,
    subscribed,
    thinning,
    upstream,
    uses,
)
from opstend.workloads import guests as vm_guests
from opstend.workloads.address import lan_address
from opstend.workloads.backends import backend_for, proxmox_lxc, traits_of, vm
from opstend.workloads.backends.podman import PodmanBackend
from opstend.workloads.backup_ops import PURGE, doubted, other_host_away, storage_node
from opstend.workloads.backups import (
    Backup,
    data_volumes,
    sealed_copy,
    unproven_goes_on,
    yes_needed,
)
from opstend.workloads.catalog import (
    Adapter,
    AdapterStatus,
    SettingType,
    adapter_from_spec,
    builtin_names,
    fill,
    localized,
    sealed,
    secret_values,
)
from opstend.workloads.models import (
    ENTRY_LINK,
    KEPT_FOR_PRODUCTION,
    BackupPolicy,
    Connection,
    Egress,
    Environment,
    NetworkPolicy,
    Opens,
    RecoveryPolicy,
    UpdateOptions,
    UpdatePolicy,
    Workload,
    WorkloadState,
    promote,
    sandbox_from,
)
from opstend.workloads.plan import (
    MEMORY_SHARE,
    Reserved,
    candidates,
    isolation_summary,
    memory_committed,
    port_conflicts,
    reservations,
)
from opstend.workloads.ports import Listener, read_listeners
from opstend.workloads.reviews import rules as review_rules
from opstend.workloads.updates import AppUpdates

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.api.workloads")


class NoRoom(HTTPException):
    """A change that could be made without its trial: the page offers that only then."""


def made_on(w: Any, host: str) -> list[str]:
    """That a new installation makes a machine on the Proxmox server, and on which; on
    libvirt `guest_reach.notes` says it."""
    if w.guest:
        return []
    if w.runtime == "proxmox-vm":
        return [tr("A virtual machine of its own is made for {name} on {host}.",
                   name=w.name, host=host)]  # fmt: skip
    if w.runtime == "proxmox-lxc":
        return [tr("Each service of {name} gets a system container of its own, made on {host}.",
                   name=w.name, host=host)]  # fmt: skip
    return []


def sentences(texts: Iterable[str]) -> str:
    """Whole sentences one after another ("A. B."), not "A., B.". Each keeps its template,
    so a stored text is read in the reader's language."""
    return joined(
        (t if t.rstrip().endswith((".", "!", "?")) else tr("{text}.", text=t) for t in texts), " "
    )


# What may run in production: the curated catalog, and what a person approved.
PRODUCTION_READY = (AdapterStatus.CURATED, AdapterStatus.APPROVED)


class WorkloadAction(BaseModel):
    action: str
    purge: bool = False
    # With `purge`: whether its backups on your machines go too.
    backups: bool = True
    hours: int = Field(default=4, ge=1, le=72)
    backup: str | None = Field(default=None, max_length=32)  # restore, verify, delete
    # delete_aside: the copy from before a restore (`aside`);
    # delete_set_aside: the damaged repository kept aside, and the node that keeps it;
    # disk_checked: that node alone
    aside: str | None = Field(default=None, max_length=64)
    node: str | None = Field(default=None, max_length=64)
    # restore of OpenBao: which access data younger than the backup is written back
    newer: secrets_carry.Mode = "all"
    # restore: without saving what is there now first, for when that does not work. What
    # is there is then lost; only a person signed in to the web app can approve such a job.
    unsaved: bool = False
    # restore of a backup that is gone from its machine: bring it back from this storage
    # location. Without one, the copy checked last is taken.
    location: str = Field(default="", max_length=64)
    images: dict[str, str] = Field(default_factory=dict)  # update: service -> new image
    # update: the version of the adapter, as offered by `/updates` (an adapter update)
    adapter: str | None = Field(default=None, max_length=40)
    command: str | None = Field(default=None, max_length=32)  # command: the action's id
    host: str | None = None  # move: the new host
    address: str | None = Field(default=None, max_length=18)  # move: fixed LAN address
    # update: if its downloads cannot be copied for a trial on a copy, update without the
    # trial. Only a person signed in to the web app can approve such a job.
    allow_without_trial: bool = False
    # stop: why. Whoever wants to start the application again reads it in the preview.
    reason: str = Field(default="", max_length=300)


class NewSettings(BaseModel):
    settings: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)  # setting name -> value (write-only)
    # Per service of a subscription: "household", "person:<name>" or "typed".
    subscriptions: dict[str, str] = Field(default_factory=dict)
    # Memory limit per service in MB (`workloads.sizing`); null: the adapter's own again.
    memory: dict[str, int | None] = Field(default_factory=dict)
    # Host port per published port ("80/tcp", `workloads.porting`); null: its own again.
    ports: dict[str, int | None] = Field(default_factory=dict)
    # No room to try the change beside the running application: without that trial. Only a
    # person signed in to the web app can approve such a job.
    allow_without_trial: bool = False


class Rewire(BaseModel):
    rotate: bool = False  # also give it new keys, and switch the old ones off


class NewBackupPolicy(BackupPolicy):
    """As sent by a person: a mistyped field is an error, not silently a default."""

    model_config = ConfigDict(extra="forbid", use_enum_values=True)


class RecoveryRule(BaseModel):
    recovery: RecoveryPolicy


class UpdateRule(BaseModel):
    updates: UpdatePolicy
    options: UpdateOptions | None = None


class NetworkChange(BaseModel):
    network: NetworkPolicy
    connections: list[Connection] = Field(default_factory=list)


HOSTNAME = entry_guard.HOSTNAME.pattern


class AllowHosts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hosts: list[str] = Field(min_length=1, max_length=32)


TEMPLATE = Path(draft_rules.__file__).with_name("template.yaml")


class DraftAdapter(BaseModel):
    repo: str
    name: str | None = None


class CatalogHost(BaseModel):
    host: str = Field(min_length=1, max_length=128)


class BuildHosts(BaseModel):
    # Every host the build of the adapter's images may reach, replacing the list.
    hosts: list[str] = Field(max_length=40)


class ImportAdapter(BaseModel):
    adapter_yaml: str = Field(max_length=draft_rules.MAX_REPLY)


def own_adapter_id(text: str) -> str:
    """The id the writer chose, or one made from the name."""
    found = re.search(r"(?m)^id:[ \t]*[\"']?([^\"'#\n]+)", text) or re.search(
        r"(?m)^name:[ \t]*[\"']?([^\"'#\n]+)", text
    )
    wanted = re.sub(r"[^a-z0-9]+", "-", (found.group(1) if found else "").strip().lower())
    return wanted.strip("-")[:40] or "own-adapter"


class DeployFromSpec(BaseModel):
    spec: WorkloadSpec
    host: str | None = None
    public_ok: bool = False
    # As for `/api/workloads`: values of the drafted adapter's settings; secrets write-only.
    settings: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)


def tried_reason(w: Workload, said: str, without_trial: bool = False, lowers: bool = False) -> str:
    """`said` of a trial on a copy, with what is different in Proxmox containers."""
    if without_trial and sealed_copy(w):
        return tr(
            "A backup first, then the change, without a trial on a copy, as you asked. If "
            "it fails, the application goes back to how it was."
        )
    if not yes_needed(w):
        return said
    if lowers:
        return tr(
            "A backup first, then a trial on a copy that cannot reach the internet. If it "
            "does not pass there, nothing is changed. If the change fails, the application "
            "goes back to how it was."
        )
    text = tr(
        "A backup first, then a trial on a copy that cannot reach the internet. Where that "
        "is not possible, it is changed without one. If the change fails, the application "
        "goes back to how it was."
    )
    note = unproven_goes_on(w)
    return tr("{first} {rest}.", first=text, rest=note) if note else text


def untried(step: Step) -> Step:
    """An update step a person allowed to run without its trial on a copy, when none is
    possible. Its job waits for a person signed in to the web app (`jobs.PERSON`).
    `skip_trial`: the person asked for it, so in a Proxmox container no copy is made
    (`UpdateOps.change`)."""
    if step.action != "workload.update":
        return step
    params = {**step.params, "untried": True, "skip_trial": True, PERSON: True}
    return step.model_copy(update={"params": params})


def _kept_copies(store: Store, application: str) -> list[dict[str, Any]]:
    """The data from before restores without saving first, one row for each restore."""
    sets: dict[str, list[dict[str, Any]]] = {}
    for e in aside.entries(store):
        if e["application"] == application and e["complete"]:
            sets.setdefault(aside.set_of(e), []).append(e)
    rows = []
    for found in sets.values():
        found.sort(key=lambda e: str(e["name"]))
        rows.append(
            {
                "id": found[0]["id"],
                "name": aside.names(found),
                "bytes": sum(int(e["bytes"]) for e in found),
                "until": found[0]["until"],
                "host_name": name_of(store, found[0]["host"]),
            }
        )
    return sorted(rows, key=lambda r: str(r["until"]))


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    admin: Callable[..., Any],
    dump: Callable[[Any], Any],
    fetch_repo: Callable[[str], Any],
    interactive: Callable[..., Any],
) -> None:
    def workloads() -> list[Workload]:
        return [Workload.model_validate(d) for d in rt.store.list("workload")]

    def translated_checks(data: dict[str, Any]) -> dict[str, Any]:
        """Check names come from the application catalog, which is translated as a whole.
        The stored adapter definition is left out: `GET /api/workloads/{id}` gives it,
        translated, as `adapter`."""
        data.pop("definition", None)
        # An application named as its catalog adapter is: that name, translated.
        english = builtin_names().get(str(data.get("adapter") or ""))
        if english and data.get("name") == english:
            data["name"] = translate(english)
        data["tests"] = [
            {**c, "name": translate(c["name"])} if c.get("name") else c
            for c in data.get("tests", [])
        ]
        return data

    def hosts() -> list[Host]:
        return rt.fleet().hosts()

    async def listening(only: str | None = None) -> dict[str, list[Listener]]:
        """What listens on each Linux host OpsTend manages, as the host itself says (a port
        another program holds only the host knows). A host that cannot be asked is left
        out: it is not called free, but not refused for it either.
        """
        wanted = [
            h.id for h in hosts() if h.platform == Platform.LINUX and (only is None or h.id == only)
        ]
        runners = {i: r for i in wanted if (r := rt.host_runner(i)) is not None}
        found = await asyncio.gather(*(read_listeners(r) for r in runners.values()))
        return {i: seen for i, seen in zip(runners, found, strict=True) if seen is not None}

    def sandbox_id_free(sbx: Workload) -> None:
        """A sandbox's id is cut from its application's: never write it over an entry
        that is not a sandbox of exactly that application."""
        there = rt.store.get("workload", sbx.id)
        if there and there.get("sandbox_of") != sbx.sandbox_of:
            raise HTTPException(
                409,
                tr(
                    "A sandbox of {name} would get the name {id}, which {other} already has.",
                    name=sbx.name.replace(" (Sandbox)", ""),
                    id=sbx.id,
                    other=str(there.get("name") or sbx.id),
                ),
            )

    def get(workload_id: str) -> Workload:
        """An application by its id, or by a name that only it has (models use names)."""
        doc = rt.store.get("workload", workload_id)
        if doc is not None:
            return Workload.model_validate(doc)
        return by_id_or_name(workloads(), workload_id, tr("Workload not found"))

    async def job(
        title: str,
        target: str,
        steps: list[Step],
        user: str,
        reason: str = "",
        *,
        category: str = "deploy",
    ) -> Any:
        created = await rt.engine.preview(
            Job(
                title=title,
                category=category,
                target=target,
                steps=steps,
                requested_by=user,
                reason=reason,
            )
        )
        if not title:
            first = created.steps[0]
            brief = actions.brief(rt.store, first.action, first.params)
            created.title = brief or first.effect
            await rt.engine._save(created)
        return dump(created)

    async def with_build_hosts(adapter: Adapter) -> tuple[Adapter, list[str]]:
        """The hosts the build of a drafted adapter will probably reach, by the tools its
        Containerfiles run, and the Containerfiles that are missing. A person approves
        the hosts with the job that builds it."""
        if adapter.build is None:
            return adapter, []
        hosts: list[str] = []
        missing: list[str] = []
        for service in adapter.services:
            if not (service.build_context or service.dockerfile):
                continue
            path = containerfile_path(service.build_context, service.dockerfile)
            try:
                text = await rt.images.fetch_file(
                    adapter.build.repository, adapter.build.commit, path
                )
            except (OSError, ValueError, httpx.HTTPError):
                missing.append(tr("{path} is not in the repository.", path=path))
                continue
            hosts += [h for h in image_build.proposed_hosts(text) if h not in hosts]
        adapter.build.egress_hosts = hosts
        return adapter, missing

    # -- catalog -------------------------------------------------------------

    @app.get("/api/catalog")
    async def catalog(_: Any = Depends(viewer)) -> list[dict[str, Any]]:
        """The application catalog: curated and drafted adapters. `pending` is the new
        version of an approved adapter that waits for its sandbox and approval, with its
        state (`draft` or `tested`), or null."""
        installed = {w.adapter for w in workloads() if w.state != WorkloadState.REMOVED}
        return [
            {
                **localized(a.model_dump(mode="json")),
                "installed": a.id in installed,
                "pending": pending.summary(rt.store, a.id),
            }
            for a in sorted(rt.adapters().values(), key=lambda a: (a.status != "curated", a.name))
        ]

    public_discovery = discovery.Discovery()

    @app.get("/api/catalog/discovery")
    async def discover_software(
        purpose: discovery.Purpose | None = None,
        query: str = "",
        public: bool = False,
        vendor: bool = False,
        _: Any = Depends(viewer),
    ) -> dict[str, Any]:
        """Compare catalog choices, public GitHub repositories and reviewed vendor
        references. The local query never leaves OpsTend. Public lookup sends only the
        selected generic purpose to GitHub. Vendor references are stored locally.
        These candidates have not been scanned as installation artifacts.
        """
        local = discovery.catalog(rt.adapters().values(), purpose, query[:120])
        remote, complete = (
            await public_discovery.lookup(purpose) if public and purpose else ([], None)
        )
        alternatives = discovery.vendors(purpose, query[:120]) if vendor else []
        return dump(
            {
                "catalog": local,
                "repositories": remote,
                "vendor_alternatives": alternatives,
                "public_complete": complete,
            }
        )

    @app.get("/api/catalog/discovery/repository")
    async def repository_candidate(url: str, _: Any = Depends(operator)) -> dict[str, Any]:
        """Resolve a public GitHub repository by its complete URL. This reads metadata
        from GitHub and does not download the repository or change the fleet.
        """
        try:
            candidate = await public_discovery.repository(url)
        except httpx.HTTPError as exc:
            raise HTTPException(503, tr("Repository not found or not public")) from exc
        except ValueError as exc:
            raise HTTPException(
                422, tr("Only https://github.com/<owner>/<repo> URLs are supported yet")
            ) from exc
        if not candidate:
            raise HTTPException(404, tr("Repository not found or not public"))
        return dump(candidate)

    @app.get("/api/catalog/discovery/source")
    async def software_source(url: str, _: Any = Depends(operator)) -> dict[str, Any]:
        """Identify a known catalog or vendor homepage or look up a public GitHub
        repository. Links outside these sources are refused without opening them.
        """
        try:
            candidate = discovery.known_source(rt.adapters().values(), url)
        except ValueError as exc:
            raise HTTPException(
                422,
                tr("Enter a public HTTPS software link without credentials or added parameters."),
            ) from exc
        if candidate:
            return dump(candidate)
        try:
            return await repository_candidate(url, _)
        except HTTPException as exc:
            if exc.status_code != 422:
                raise
            raise HTTPException(
                404, tr("This software link was not found in the supported sources.")
            ) from exc

    @app.get("/api/catalog/{adapter_id}")
    async def adapter(adapter_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """One catalog entry with its services, settings, devices and network needs.
        `pending` is the new version that waits for approval, in full, or null."""
        found = rt.adapters().get(adapter_id)
        if found is None:
            raise HTTPException(404, tr("Adapter not found"))
        data: dict[str, Any] = localized(found.model_dump(mode="json"))
        waits = pending.waiting(rt.store, adapter_id)
        data["pending"] = localized(waits.model_dump(mode="json")) if waits else None
        data["built"] = [
            dump(record)
            for s in found.services
            if s.image_id and (record := rt.images.get(s.image_id)) is not None
        ]
        return data

    @app.post("/api/catalog/{adapter_id}/trial")
    async def prepare_trial(adapter_id: str, body: CatalogHost, s: Any = Depends(operator)) -> Any:
        """Preview a sealed trial on a reachable Linux host. Runs a curated or approved
        adapter with throwaway secrets and data, no production connections, and no open
        ports. Approve the job in OpsTend to run it and read the measured results.
        """
        return await job(
            "", f"adapter/{adapter_id}", [rt.catalog_trials.step(adapter_id, body.host)], s.user
        )

    @app.post("/api/catalog/{adapter_id}/assessment")
    async def prepare_assessment(
        adapter_id: str, body: CatalogHost, s: Any = Depends(operator)
    ) -> Any:
        """Preview an assessment of the published images for a catalog application. Once
        approved, the job measures inventory and reported component licenses. It asks the
        configured vulnerability data service about that inventory and records coverage.
        The application does not run during the assessment.
        """
        step = rt.catalog_assessment.step(adapter_id, body.host)
        return await job("", f"adapter/{adapter_id}", [step], s.user)

    @app.put("/api/catalog/{adapter_id}/build-hosts")
    async def build_hosts(
        adapter_id: str,
        body: BuildHosts,
        request: Request,
        pending_version: bool = False,
        s: Any = Depends(admin),
    ) -> Any:
        """Set the hosts the build of an adapter's images from source may reach through its
        outbound proxy (package mirrors, registries). A build that was refused a host it
        needs says which; allow it here and build again. With `pending_version`, for the new
        version that waits for approval. Prepares a job (`202`). Administrators only.
        """
        kind, end = (pending.KIND, NEXT) if pending_version else ("adapter", "")
        return await settings_index_api.replace(
            rt, request, s, "builds", {"hosts": body.hosts},
            lambda: dict((rt.store.get(kind, adapter_id) or {})["build"]),
            subject=f"{adapter_id}{end}",
        )  # fmt: skip

    @app.post("/api/catalog/draft")
    async def draft_adapter(body: DraftAdapter, s: Any = Depends(operator)) -> dict[str, Any]:
        """Draft an adapter from a repository with fixed rules, without a model. It runs only in a
        sandbox until its checks pass. For adapters a model writes, see `/api/adapter-builds`.
        """
        files, revision = await fetch_repo(body.repo)
        name = body.name or body.repo.rstrip("/").rsplit("/", 1)[-1]
        spec = analyzer.analyze(files, name, body.repo, revision)
        if not spec.services:
            raise HTTPException(422, tr("No container definition found in this repository."))
        draft, missing = await with_build_hosts(adapter_from_spec(spec, body.repo))
        await rt.write(
            {"op": "put", "kind": "adapter", "id": draft.id, "data": draft.model_dump(mode="json")}
        )
        rt.audit.record(s.user, "adapter.draft", f"adapter/{draft.id}", detail={"repo": body.repo})
        return {"adapter": draft.model_dump(mode="json"), "questions": [*missing, *spec.questions]}

    @app.get("/api/catalog-template")
    async def adapter_template(_: Any = Depends(viewer)) -> dict[str, str]:
        """A small, complete, commented adapter to start your own from."""
        return {"adapter_yaml": TEMPLATE.read_text()}

    @app.get("/api/catalog/{adapter_id}/yaml")
    async def adapter_yaml(adapter_id: str, _: Any = Depends(viewer)) -> dict[str, str]:
        """An adapter as the file it can be written as, to start your own from."""
        found = rt.adapters().get(adapter_id)
        if found is None:
            raise HTTPException(404, tr("Adapter not found"))
        data = found.model_dump(mode="json", exclude_defaults=True, exclude={"status", "origin"})
        text = yaml.safe_dump(
            {"id": found.id, **data}, sort_keys=False, allow_unicode=True, width=100
        )
        return {"adapter_yaml": text}

    @app.post("/api/catalog/import")
    async def import_adapter(body: ImportAdapter, s: Any = Depends(operator)) -> dict[str, Any]:
        """Take an adapter you wrote. It is checked with every safety rule of a model's draft,
        and with the limits of a published adapter (up to 20 actions, settings without a
        default, the resources it names), and then runs in sandboxes only, until its checks
        passed and an administrator approved it. Once approved, a new version of it needs a
        higher version number; it does not replace the approved one but waits beside it
        (`pending` in the answer and in the catalog), goes the same way (a sandbox with
        `pending`, then approval), and may be replaced by another import until it is approved.
        """
        adapter_id = own_adapter_id(body.adapter_yaml)
        if adapter_id in rt.catalog:
            raise HTTPException(
                409, tr("{id} is a built-in adapter. Choose another id.", id=adapter_id)
            )
        checked = draft_rules.check(
            body.adapter_yaml,
            body.adapter_yaml,
            set(),
            adapter_id,
            f"written by {s.user}",
            by_person=True,
            # The person sees what it asks for, as with a published adapter: the limits that
            # keep a model's draft small do not apply; every safety rule does.
            published=True,
        )
        if checked.problems or checked.adapter is None:
            return {"saved": None, "problems": [str(p) for p in checked.problems], "pending": None}
        try:
            # Once approved, a new version waits beside the approved one (`pending`).
            kind = pending.place(rt.store, checked.adapter)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if checked.adapter.build and (reason := rt.images.readiness()):
            raise HTTPException(409, reason)
        await rt.write(
            {
                "op": "put",
                "kind": kind,
                "id": adapter_id,
                "data": checked.adapter.model_dump(mode="json"),
            }
        )
        waits = checked.adapter.version if kind == pending.KIND else None
        rt.audit.record(
            s.user,
            "adapter.import",
            f"adapter/{adapter_id}",
            detail={"version": checked.adapter.version, "pending": waits is not None},
        )
        return {"saved": adapter_id, "problems": [], "pending": waits}

    @app.post("/api/catalog/{adapter_id}/approve")
    async def approve_adapter(adapter_id: str, s: Any = Depends(admin)) -> dict[str, Any]:
        """Approve a drafted adapter that passed its sandbox, so it can run in production.
        For an approved adapter with a new version waiting that passed its sandbox: that
        version becomes the catalog's, and applications that run the older one are offered
        the update (`/api/workloads/{id}/updates`); they keep running it until updated.
        """
        doc = rt.store.get("adapter", adapter_id)
        if doc is None:
            raise HTTPException(404, tr("Only drafted adapters need approval"))
        if (waits := pending.waiting(rt.store, adapter_id)) is not None:
            if waits.status != AdapterStatus.TESTED:
                raise HTTPException(409, tr("Test the adapter in a sandbox first."))
            new = {
                **(rt.store.get(pending.KIND, adapter_id) or {}),
                "status": AdapterStatus.APPROVED,
            }
            await rt.write({"op": "put", "kind": "adapter", "id": adapter_id, "data": new})
            await rt.write({"op": "delete", "kind": pending.KIND, "id": adapter_id})
            rt.audit.record(
                s.user,
                "adapter.approve",
                f"adapter/{adapter_id}",
                detail={"version": waits.version, "before": doc.get("version")},
            )
            return new
        if doc["status"] != AdapterStatus.TESTED:
            raise HTTPException(409, tr("Test the adapter in a sandbox first."))
        doc["status"] = AdapterStatus.APPROVED
        await rt.write({"op": "put", "kind": "adapter", "id": adapter_id, "data": doc})
        rt.audit.record(s.user, "adapter.approve", f"adapter/{adapter_id}")
        return dict(doc)

    # -- workloads -----------------------------------------------------------

    def published_names() -> dict[str, list[str]]:
        """Application -> the host names the public entry serves for it now."""
        out: dict[str, list[str]] = {}
        if entry_service.provider(rt.store, dict(rt.adapters())) == "none":
            return out
        for p in entry_service.publications(rt.store):
            if p.state == "live" and p.workload_id:
                out.setdefault(p.workload_id, []).append(p.hostname)
        return out

    @app.get("/api/kept-data")
    async def kept_data(_: Any = Depends(viewer)) -> list[dict[str, Any]]:
        """Removed applications whose data was kept: where it is and since when."""
        notes = {d["id"]: d for d in rt.store.list(kept.KIND)}
        ids = sorted({d["id"] for d in rt.store.list("workload")} | set(notes))
        found = []
        for ident in ids:
            record = kept.find(rt.store, ident)
            if record is None or record.get("environment") == Environment.SANDBOX:
                continue
            w = Workload.model_validate(record)
            copies = [x for x in rt.store.list("backup") if x.get("workload_id") == ident]
            newest = max(copies, key=lambda x: str(x.get("created_at") or ""), default={})
            found.append(
                {
                    "id": ident,
                    "name": w.name,
                    "adapter": w.adapter,
                    "version": w.adapter_version,
                    "host_name": name_of(rt.store, str(w.host_id or "")),
                    "machine": str((w.guest or {}).get("name") or ""),
                    "since": (notes.get(ident) or {}).get("at"),
                    "backups": len(copies),
                    # Its size as the newest backup found it; none is measured otherwise.
                    "bytes": sum(v.get("bytes") or 0 for v in newest.get("volumes") or []),
                    "only_backups": False,
                }
            )
        for mark in rt.store.list(kept.BACKUPS):
            ident = mark["id"]
            now = rt.store.get("workload", ident)
            stored = [b for b in rt.store.list("backup") if b.get("id") in mark.get("backups", [])]
            if not stored or (now and now.get("state") != WorkloadState.REMOVED):
                continue  # installed again, or all of them deleted: nothing to offer here
            w = Workload.model_validate(mark["record"])
            newest = max(stored, key=lambda x: str(x.get("created_at") or ""))
            found.append(
                {
                    "id": ident,
                    "name": w.name,
                    "adapter": w.adapter,
                    "version": w.adapter_version,
                    "host_name": name_of(rt.store, str(newest.get("stored_on") or w.host_id or "")),
                    "machine": "",
                    "since": mark.get("at"),
                    "backups": len(stored),
                    "bytes": sum(v.get("bytes") or 0 for v in newest.get("volumes") or []),
                    "only_backups": True,
                }
            )
        return sorted(found, key=lambda x: str(x["id"]))

    @app.get("/api/workloads")
    async def list_workloads(_: Any = Depends(viewer)) -> list[dict[str, Any]]:
        """Installed applications with their host and what isolates them."""
        names = {h.id: h.name for h in hosts()}
        down = holdback.silent_hosts(rt)
        served = published_names()
        return [
            {
                **translated_checks(dump(w)),
                "host_name": names.get(w.host_id or ""),
                # What it said last no longer holds while nobody hears from its host.
                "host_down": w.host_id in down,
                "isolation": isolation_summary(w, published=served.get(w.id)),
                "role": role_of(rt.adapters(), w),
            }
            for w in workloads()
            if w.state != WorkloadState.REMOVED
        ]

    def deploy_blocked(w: Workload) -> bool:
        """Whether deploying it again could start it on half written data or a second time."""
        if w.data_gone:  # without its data: only "set up again" (`gone_data`)
            return True
        mark = rt.store.get(comeback.KIND, w.id) or {}
        asks_of_move = bool(mark.get("asks") and mark.get("other"))
        held = bool(comeback.held(rt.store, w.id))
        return held or asks_of_move or comeback.half_written(rt.store, w.id) is not None

    def ended(w: Any) -> dict[str, Any] | None:
        """Whether something of it was lately ended for lack of memory, and where."""
        found = memory_events.of_workload(rt.store, dump(w), time.time())
        return found and {**found, "name": name_of(rt.store, found["host"])}

    @app.get("/api/workloads/{workload_id}")
    async def show(workload_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """One application with its containers, checks, jobs and isolation."""
        w = get(workload_id)
        guests = [g for g in rt.fleet().guests() if f"opstend.workload={w.id}" in g.tags]
        shown = translated_checks(dump(w))
        # The definition it runs: its settings, commands and notes, not a newer version's.
        found = redefine.definition(w, rt.adapters().get(w.adapter or ""))
        shown["host_down"] = w.host_id in holdback.silent_hosts(rt)
        address = next((h.address for h in hosts() if h.id == w.reached_on()), None)
        not_kept = dump(entry_ports.notes(rt.store, w.id))
        return {
            "workload": shown,
            "isolation": [
                *isolation_summary(w, address, published_names().get(w.id), bool(not_kept)),
                # A service it uses that it has not, or cannot reach as it is now.
                *({"ok": False, "text": n} for n in dump(uses.notes(rt, w))),
                *({"ok": False, "text": n} for n in not_kept),
                *({"ok": False, "text": n} for n in dump(guest_images.notes(rt.store, w.id))),
                *({"ok": False, "text": n} for n in dump(guest_network.notes(rt.store, w.id))),
            ],
            "guests": dump(guests),
            "jobs": dump(rt.engine.list(target=f"workload/{w.id}")[:10]),
            "adapter": localized(found.model_dump(mode="json")) if found else None,
            "host": dump(next((h for h in hosts() if h.id == w.host_id), None)),
            # The services it uses: whether it is connected, and if not, why.
            "uses": dump(uses.status(rt, w)),
            "deploy_blocked": deploy_blocked(w),
            # A machine of its own: its memory cannot be changed yet.
            "memory_fixed": traits_of(w.runtime).own_machine,
            # The published ports a person can choose, and why none can where that is so.
            "ports": porting.offered(w),
            "ports_fixed": dump(porting.fixed(w, known))
            if (known := rt.adapters().get(w.adapter or ""))
            else "",
            "ended": ended(w),
            "clone_address": clone_address.offer(
                w, next((h.address for h in hosts() if h.id == w.host_id), "")
            ),
        }

    @app.get("/api/workloads/{workload_id}/firewall")
    async def firewall_notice(workload_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """What a ufw on its host keeps from the application, asked of the host."""
        w = get(workload_id)
        host = name_of(rt.store, w.host_id or "")
        return {**await host_ufw.notice(rt, w, host), "host": w.host_id}

    @app.post("/api/hosts/{host_id}/app-firewall")
    async def open_firewall(host_id: str, s: Any = Depends(operator)) -> Any:
        """One job that opens a host's ufw for what its applications need."""
        if rt.store.get("host", host_id) is None:
            raise HTTPException(404, "Host not found")
        apps = await host_ufw.pending(rt, host_id)
        if not apps:
            raise HTTPException(409, tr("No application on this host is kept shut in."))
        host = name_of(rt.store, host_id)
        said = [
            host_ufw.text(host, get(app_id), Opens.model_validate(asked))
            for app_id, asked in sorted(apps.items())
        ]
        return await job(
            tr("Open the firewall of {host} for its applications", host=host),
            f"host/{host_id}",
            [Step(action="host.app_firewall", params={"host": host_id, "apps": apps})],
            s.user,
            reason=sentences(said),
        )

    @app.get("/api/workloads/{workload_id}/access-diagnostics")
    async def access_diagnostics(workload_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """Current and adapter-default network rules, publication settings, the sign-in
        provider, application OIDC setting presence and recent access-related failures.
        No credential values, runtime environments or service logs are returned.
        """
        w = get(workload_id)
        adapters = dict(rt.adapters())
        definition = redefine.definition(w, adapters.get(w.adapter or ""))
        provider = entry_guard.provider(rt.store, adapters, running=False)
        publications = entry_service.publications(rt.store)
        failures = [
            {"job": j.id, "action": step.action, "error": step.error}
            for j in rt.engine.list(target=f"workload/{w.id}")
            for step in j.steps
            if step.error is not None
        ][:6]
        oidc = {setting.name: setting for setting in (definition.settings if definition else [])}
        secret = oidc.get("oidc_client_secret")
        return {
            "application": w.id,
            "state": w.state,
            "network": dump(w.network),
            "adapter_network": dump(definition.network) if definition else None,
            "uses": dump(uses.status(rt, w)),
            "publications": [
                {
                    "hostname": p.hostname,
                    "state": p.state,
                    "sign_in": dump(p.sign_in),
                    # What was last seen of it, as the page about public access says it.
                    "status": dump(p.status),
                }
                for p in publications if p.workload_id == w.id
            ],
            "sign_in": {
                "provider": provider.workload.id,
                "state": provider.workload.state,
                "hostnames": [
                    p.hostname for p in publications
                    if p.workload_id == provider.workload.id and p.state == "live"
                ],
            } if provider else None,
            "oidc": {
                "settings_available": {"oidc_issuer", "oidc_client_id", "oidc_client_secret"}
                <= oidc.keys(),
                "issuer_set": bool(w.settings.get("oidc_issuer")),
                "client_id_set": bool(w.settings.get("oidc_client_id")),
                "client_secret_set": secret is not None
                and any(env in w.secrets for env in ([t.env for t in secret.targets()] or [secret.name])),
            },
            "failures": dump(failures),
        }  # fmt: skip

    @app.get("/api/workloads/{workload_id}/egress-probe")
    async def egress_probe(
        workload_id: str,
        host: str = Query(pattern=HOSTNAME, max_length=253),
        _: Any = Depends(operator),
    ) -> dict[str, Any]:
        """Check HTTPS on one allowed host from a production Podman application's own
        network. Reports direct and proxy status separately. Does not read response
        bodies, follow redirects, or run the application's own client or credentials.
        """
        from opstend.actions import LiveBackend

        w = get(workload_id)
        policy = w.network
        allowed = policy.egress == Egress.INTERNET or (
            policy.egress == Egress.ALLOWLIST
            and any(
                host == name
                or (name.startswith("*.") and (host == name[2:] or host.endswith(name[1:])))
                for name in policy.egress_hosts
            )
        )
        found: dict[str, Any] = {"host": host, "allowed": allowed, "direct": None, "proxy": None}
        if not allowed:
            return {**found, "state": "blocked_by_policy"}
        backend = backend_for(w)
        live = rt.backend
        if (
            w.state != WorkloadState.RUNNING
            or w.environment != Environment.PRODUCTION
            or not isinstance(backend, PodmanBackend)
            or not isinstance(live, LiveBackend)
            or w.host_id not in live.linux
        ):
            return {**found, "state": "unavailable"}
        runner = live.linux[w.host_id].runner
        try:
            direct = await backend.probe_https_egress(runner, w.network_name, host, proxy=False)
            through = (
                await backend.probe_https_egress(runner, w.network_name, host, proxy=True)
                if w.through_proxy()
                else None
            )
        except (RuntimeError, OSError, TimeoutError):
            return {**found, "state": "unavailable"}
        return {**found, "state": "tested", "direct": direct, "proxy": through}

    @app.post("/api/workloads/{workload_id}/egress")
    async def allow_hosts(workload_id: str, body: AllowHosts, s: Any = Depends(operator)) -> Any:
        """Preview adding exact host names to a running application's outbound
        allowlist. Keeps its LAN and service connections. A Podman application with a
        proxy keeps its containers while the proxy is replaced. Other changes are tried
        on a copy first. Every change waits for approval.
        """
        w = get(workload_id)
        if w.environment != Environment.PRODUCTION or w.state != WorkloadState.RUNNING:
            raise HTTPException(409, tr("Only a running application can be changed like this."))
        if any(len(host) > 253 or not re.fullmatch(HOSTNAME, host) for host in body.hosts):
            raise HTTPException(422, tr("Enter exact host names for outbound access."))
        existing = set(w.network.egress_hosts) if w.network.egress == Egress.ALLOWLIST else set()
        hosts = sorted(existing | set(body.hosts))
        network = NetworkPolicy(egress=Egress.ALLOWLIST, egress_hosts=hosts, lan=w.network.lan)
        if w.network.egress == Egress.INTERNET or set(body.hosts) <= existing:
            raise HTTPException(409, tr("Nothing would change."))
        step = Step(action="workload.egress", params={
            "workload": w.id, "network": network.model_dump(mode="json"),
        })  # fmt: skip
        return await job("", f"workload/{w.id}", [step], s.user, category="network")

    def server_addresses(host_id: str | None) -> list[str]:
        """The addresses a server itself holds, its own first."""
        if not host_id:
            return []
        own = [str((rt.store.get("host", host_id) or {}).get("address") or "")]
        own += [
            str(b.get("address") or "").split("/")[0]
            for b in rt.store.list("bridge")
            if b.get("host_id") == host_id
        ]
        return [address for address in own if address]

    async def deploy_again(w: Workload) -> list[Step]:
        """The steps that deploy a failed application again."""
        params: dict[str, Any] = {"workload": w.id, "host": w.host_id}
        if opens := await host_ufw.needed(rt, w, str(w.host_id)):
            params["opens"] = opens.model_dump()
        then: list[Step] = []
        if w.never_held_data or w.kept_volumes:
            # A first installation that failed: checked and waited for as one.
            params["fresh"] = True
            long = first_start.watch(w, rt.adapters().get(w.adapter or ""))
            if long is not None and w.environment == Environment.PRODUCTION:
                params["later"] = True
                then = [Step(action="workload.first_start", params=waiting(w.id, long))]
        return [Step(action="workload.deploy", params=params), *then]

    def correctable(w: Workload) -> bool:
        """A failed application may be changed and deployed again, unless that could start
        it on half written data or a second time."""
        return w.state == WorkloadState.FAILED and bool(w.host_id) and not deploy_blocked(w)

    def not_tried() -> str:
        return tr(
            "It has failed: the change is stored and it is deployed again, without a trial "
            "on a copy."
        )

    def corrected_title(w: Workload, steps: list[Step]) -> str:
        """The job says what it is about, not only the backup it starts with."""
        first = steps[0].action == "workload.backup"
        if steps[int(first)].action == "workload.update":
            if first:
                return tr(
                    "Update {workload}: backed up first, then deployed again", workload=w.name
                )
            return tr("Update {workload} and deploy it again", workload=w.name)
        if first:
            return tr(
                "Change settings of {workload}: backed up first, then deployed again",
                workload=w.name,
            )
        return tr("Change settings of {workload} and deploy it again", workload=w.name)

    async def corrected(w: Workload, change: Step) -> list[Step]:
        """The change of a failed application, then its deployment, as one job. What ran
        before may hold data, so it is backed up first."""
        first = []
        kept_in_backups = any(v.backup for x in w.services for v in x.volumes)
        if w.has_data and kept_in_backups and not w.unproven:
            first = [Step(action="workload.backup", params={"workload": w.id, "kind": "manual"})]
        change = change.model_copy(update={"params": {**change.params, "failed": True}})
        return [*first, change, *await deploy_again(w)]

    def removing(workload_id: str) -> bool:
        return any(
            j.target == f"workload/{workload_id}"
            and j.state in (JobState.RUNNING, JobState.VERIFYING)
            and any(s.action == "workload.remove" for s in j.steps)
            for j in rt.engine.list(open_only=True)
        )

    async def settle_removal(workload_id: str) -> None:
        """A removal whose job is over leaves its secrets and records to the backup watch,
        which looks only now and then: the name is wanted, so this happens now. A sandbox
        takes the name with "-sbx" (`models.sandbox_from`)."""
        ops = getattr(rt.backend, "backup_ops", None)
        for name in (workload_id, f"{workload_id[:30]}-sbx"):
            if ops is not None and rt.store.get(PURGE, name) and not removing(name):
                await ops().finish_purges(name=name)

    def during_removal(workload_id: str, existing: dict[str, Any] | None) -> None:
        if existing and removing(workload_id):
            raise HTTPException(
                409, tr("The removal of {id} is still in progress. Try again when it has finished.", id=workload_id)
            )  # fmt: skip
        left = rt.store.get(PURGE, workload_id)
        if not left:
            return
        if nodes := [rt.store.get("node", n) or {} for n in left.get("pending") or []]:
            names = ", ".join(sorted(str(n.get("name") or "?") for n in nodes))
            raise HTTPException(
                409, tr("The removal of {id} is not finished: its backups on {nodes} are still to be deleted. Try again once that is possible.", id=workload_id, nodes=names)
            )  # fmt: skip
        if left.get("secrets"):
            raise HTTPException(
                409, tr("The removal of {id} is not finished: its secrets could not be deleted yet, the secrets store does not answer. Try again in a few minutes.", id=workload_id)
            )  # fmt: skip
        raise HTTPException(
            409, tr("The removal of {id} is still in progress. Try again when it has finished.", id=workload_id)
        )  # fmt: skip

    def chosen(req: manager.InstallRequest) -> Adapter:
        """The adapter an installation is made from: the catalog's, or with `pending` the
        new version that waits for approval, which runs only in a sandbox."""
        if not req.pending:
            found = rt.adapters().get(req.adapter)
            if found is None:
                raise HTTPException(404, tr("Adapter not found"))
            return found
        if req.environment != Environment.SANDBOX:
            raise HTTPException(
                409,
                tr("A drafted adapter runs only in a sandbox until it passes and is approved."),
            )
        waits = pending.waiting(rt.store, req.adapter)
        if waits is None:
            raise HTTPException(404, tr("No new version of this adapter waits for approval."))
        return waits

    def resolve(
        req: manager.InstallRequest, secret_ids: dict[str, str], own_route: bool = False
    ) -> tuple[Workload, Any]:
        found = chosen(req)
        if req.environment != Environment.SANDBOX and found.status not in PRODUCTION_READY:
            raise HTTPException(
                409,
                tr("A drafted adapter runs only in a sandbox until it passes and is approved."),
            )
        if req.adapter == entry_service.ADAPTER and not own_route:
            # Its own route checks the host's ports, the certificate authority and the
            # image, and only an administrator opens a host to the internet.
            raise HTTPException(
                409, tr("The public entry is set up under Settings, Public access.")
            )
        if (
            vulndata.SLOT in (found.provides or [])
            and req.environment != Environment.SANDBOX
            and (reason := vulndata.not_installable(rt, found.id))
        ):
            raise HTTPException(409, reason)
        try:
            # Given now, so of their setting's kind (the same sentences as a change);
            # `null` is the same as not saying anything.
            configure.check_shapes(found, {k: v for k, v in req.settings.items() if v is not None})
            built = manager.build(req, sealed(found, req.subscriptions), secret_ids)
            built.definition = found.definition()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        existing = rt.store.get("workload", built.id)
        if (
            existing
            and existing.get("state") != WorkloadState.REMOVED
            and not declined.failed_machine(rt, existing)  # `stage` asks its server
        ):
            raise HTTPException(409, tr("The name {id} is already used.", id=built.id))
        if built.sandbox_of:
            sandbox_id_free(built)
        # An access for an application outside OpsTend reads apps/<its name>/ (appaccess).
        for taken in {req.id, built.id}:
            if rt.store.get(appaccess.KIND, taken) is not None:
                raise HTTPException(409, tr("The name {id} is already used.", id=taken))
        during_removal(built.id, existing)
        return built, found

    def assessed_request(
        request: manager.InstallRequest, adapter_def: Adapter
    ) -> tuple[manager.InstallRequest, dict[str, str]]:
        if not request.assessment:
            return request, {}
        host, images = approved_images(rt.store, adapter_def, request.assessment, request.host)
        return request.model_copy(update={"host": host}), images

    @app.post("/api/workloads/preview")
    async def preview(
        req: manager.InstallRequest,
        s: Any = Depends(operator),
        request: Request = None,  # type: ignore[assignment]  # none when called inside
    ) -> dict[str, Any]:
        """What installing would do: chosen host, other candidates with reasons, isolation and
        every step. Nothing changes. A host given in `host` gets every check a host OpsTend
        picks gets (ports, also those a program on the host itself holds, memory, devices,
        architecture, and what the adapter requires). Each candidate has `checks`: part,
        kind, outcome (`met`, `unmet`, `unknown`, `advice`) and text. If it does not fit,
        `host` is null
        and `problems` says why and what to do, and installing is refused the same way.
        """
        found = chosen(req)
        if by_a_tool(s, request):  # before a button is offered that could never be pressed
            typed_by_a_person(found, req.settings, req.secrets)
        if record := kept_record(req):
            w, _, info, problems = await plan_again(record, req, found)
            note = rt.store.get(kept.KIND, w.id) or {}
            return {
                **info,
                "host": None if problems else info["host"],
                "problems": list(dict.fromkeys(problems)),
                "runtimes": [],
                "runtime": w.runtime or "",
                "kept": {
                    "since": note.get("at"),
                    "host": name_of(rt.store, str(w.host_id)),
                    "version": w.adapter_version,
                    "machine": str((w.guest or {}).get("name") or ""),
                },
            }
        if req.subscriptions:  # refused here as installing would refuse it; nothing is read
            checked(found, req.subscriptions, s)
            req = req.model_copy(update={"settings": {
                **subscribed.stand_ins(found, req.subscriptions), **req.settings,
            }})  # fmt: skip
        req, images = assessed_request(req, found)
        w, adapter_def = resolve(req, manager.secret_placeholders(sealed(found, req.subscriptions)))
        for service in w.services:
            if service.name in images:
                service.image = images[service.name]
        result: dict[str, Any] = manager.preview(
            w, adapter_def, hosts(), workloads(), await listening(w.host_id)
        )
        # What can run it on the host it goes to, and what is chosen.
        if result.get("host"):
            await containers_api.fresh(rt, result["host"])
        offered = containers_api.runtimes_for(rt, w, result.get("host"))
        result["runtimes"] = offered
        if result.get("host"):
            result["containers"] = containers_api.setup_of(rt, result["host"])
        try:
            result["runtime"] = containers_api.chosen_runtime(req.runtime, offered)
        except HTTPException as exc:
            result["runtime"] = ""
            result["problems"] = [*result["problems"], str(exc.detail)]
        if result["runtime"]:
            w.runtime = result["runtime"]
        if refused := manager.address_refusal(w, server_addresses(result.get("host"))):
            result["problems"] = [*result["problems"], refused]
        if result["runtime"] == "proxmox-lxc":
            result["isolation"] = [
                *result["isolation"],
                *({"ok": False, "text": n} for n in proxmox_lxc.isolation_notes(w)),
            ]
        if result.get("host"):
            said_there = await guest_reach.notes(rt, w, result["host"])
            if opens := await host_ufw.needed(rt, w, result["host"]):
                said_there.append(host_ufw.text(name_of(rt.store, result["host"]), w, opens))
            result["isolation"] += [{"ok": False, "text": n} for n in said_there]
        # What happens to ports meant for the public, with and without an entry.
        _, notes = await entry_service.steps_for(rt.entry_ctx(), w, "")
        result["isolation"] = [*result["isolation"], *({"ok": False, "text": n} for n in notes)]
        # The services it uses: which it is connected to, and which stop its start.
        blocked, said = uses.preview(rt, w)
        if blocked:
            result["problems"] = [*result["problems"], str(blocked)]
        result["isolation"] = [
            *result["isolation"],
            *({"ok": True, "text": n} for n in said),
            *({"ok": False, "text": n} for n in uses.warnings(w)),
        ]
        with contextlib.suppress(Exception):  # a server that cannot be asked says it later
            names = [x.name for x in adapter_def.settings if x.type == SettingType.SECRET]
            if there := await look_lost(w, names, quickly=True):
                result["lost"] = {"machine": there.name, "can_take": there.guest is not None}
                if there.guest is None or req.machine != there.name:
                    result["problems"] = [
                        *result["problems"], str(joined([there.text, there.why_not], " ").strip()),
                    ]  # fmt: skip
                    result["host"] = None
        if requirements.asks_something(w) and (old := holdback.old_nodes(rt, requirements.FEATURE)):
            result["isolation"].append(
                {
                    "ok": False,
                    "text": tr(
                        "Update OpsTend on these nodes: {names}. Until then, what this "
                        "application requires of a host is not checked there.",
                        names=", ".join(old),
                    ),
                }
            )
        return result

    @app.post("/api/workloads")
    async def install(
        req: manager.InstallRequest,
        s: Any = Depends(operator),
        request: Request = None,  # type: ignore[assignment]  # none when called inside
    ) -> Any:
        """Install an application. Secrets are encrypted at once. Returns the previewed job, which
        must be approved. An optional assessment job pins the checked images on its host
        and refuses installation when the report has gaps or serious findings.
        """
        if by_a_tool(s, request):
            typed_by_a_person(chosen(req), req.settings, req.secrets)
        return await install_with(req, s)

    async def install_with(
        req: manager.InstallRequest,
        s: Any,
        then: list[Step] | None = None,
        *,
        title: str | None = None,
        deploy: dict[str, Any] | None = None,
        images: dict[str, str] | None = None,
        host_settings: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> Any:
        """Install, with further steps after the deployment in the same job. `deploy`
        adds parameters to the deployment step, `title` names the job, `images` replaces
        the image of a service; the route that passes it has checked it. `host_settings`
        gives settings that depend on the host the application lands on.
        """
        from_entry = any(step.action == "entry.apply" for step in then or [])
        w, steps, reason = await stage(
            req, s, deploy=deploy, images=images, host_settings=host_settings,
            own_route=from_entry,
        )  # fmt: skip
        title = title or (
            tr("Test {name} in a sandbox", name=w.name)
            if w.environment == Environment.SANDBOX
            else tr("Install {name}", name=w.name)
        )
        deploying, publishing = steps
        return await job(
            title, f"workload/{w.id}", [*deploying, *(then or []), *publishing], s.user,
            reason=reason,
        )  # fmt: skip

    async def install_many(
        parts: list[tuple[manager.InstallRequest, dict[str, Any], list[Step]]],
        s: Any,
        then: list[Step],
        *,
        title: str,
    ) -> Any:
        """Install several applications in one job, one after the other: each part is a
        request, the parameters of its deployment step and the steps that follow it;
        `then` comes last. Each is checked as if the ones before it were installed."""
        steps: list[Step] = []
        reasons: list[str] = []
        staged: list[Workload] = []
        try:
            for req, deploy, after in parts:
                w, (deploying, publishing), reason = await stage(req, s, deploy=deploy)
                staged.append(w)
                steps += [*deploying, *after, *publishing]
                reasons.append(reason)
        except HTTPException:
            # What was staged before goes again: nothing stays half prepared.
            for w in staged:
                await kept.drop_draft(rt.write, rt.store, w.id)
            raise
        first = staged[0].id if staged else ""
        return await job(title, f"workload/{first}", [*steps, *then], s.user,
                         reason=joined((r for r in reasons if r), " "))  # fmt: skip

    def record_bindings(user: str, workload_id: str, chosen: dict[str, str]) -> None:
        """A person's entry bound to an application is in the audit log: whose, which
        service, which application. Never a value."""
        for service, holder in sorted(chosen.items()):
            if holder.startswith("person:"):
                rt.audit.record(user, "workload.subscription.bind", f"workload/{workload_id}",
                                detail={"service": service, "holder": holder})  # fmt: skip

    def binder(s: Any) -> subscribed.Binder:
        """Who binds subscriptions: an administrator, and the caller's Directory name."""
        from opstend.api.subscriptions_api import person_of

        # A model never has an administrator's rights, whatever role its access claims.
        return subscribed.Binder(admin=s.role == "admin" and not s.ai, person=person_of(rt, s))

    def by_a_tool(s: Any, request: Request | None) -> bool:
        """A model asks itself, or the values are a model's (a button of Zorec)."""
        return s.ai or (request is not None and bridge.SESSION in request.scope)

    async def used_by(w: Workload, adapter: Adapter, chosen: dict[str, int]) -> dict[str, int]:
        """What each service takes just now, asked only where one is to get less."""
        runner = rt.host_runner(w.host_id or "")
        if runner is None:
            return {}
        limits = {x.name: x.memory_mb for x in sizing.sized(w, adapter, chosen).services}
        if not any(limits[x.name] < x.memory_mb for x in w.services):
            return {}
        return await sizing.used_now(runner, w)

    def sized_by_a_person(
        w: Workload, adapter: Adapter, body: NewSettings, s: Any, request: Request | None
    ) -> dict[str, Any]:
        """What the step says of the chosen memory limits, when the server can give them."""
        if by_a_tool(s, request):
            raise HTTPException(
                403,
                tr("A memory limit is chosen by a person on the application's page, never "
                   "by an AI."),
            )  # fmt: skip
        if traits_of(w.runtime).own_machine:
            raise HTTPException(
                409,
                tr("{name} has a machine of its own. Its memory cannot be changed yet.",
                   name=w.name),
            )  # fmt: skip
        if old := holdback.old_nodes(rt, sizing.FEATURE):
            raise HTTPException(
                409,
                tr("Update OpsTend on these nodes first: {names}. An older version would not "
                   "keep the chosen memory limit.", names=", ".join(old)),
            )  # fmt: skip
        try:
            chosen = sizing.changed(w, adapter, body.memory)
        except ValueError as exc:
            status = 409 if exc.args[0] == tr("Nothing would change.") else 422
            raise HTTPException(status, str(exc)) from exc
        total = sizing.sized(w, adapter, chosen).resources.memory_mb
        host = next((h for h in hosts() if h.id == w.host_id), None)
        step: dict[str, Any] = {"memory": dict(body.memory)}
        if host is None or not host.capacity.memory_mb:
            return step
        held = reservations(workloads()).get(host.id, Reserved())
        free = int(host.capacity.memory_mb * MEMORY_SHARE) - memory_committed(host, held)
        more = max(0, total - w.resources.memory_mb)
        if more and more > free:  # less always fits, however full it is
            raise HTTPException(
                409,
                tr("{host} has {free} MB free for applications; this needs {more} MB more.",
                   host=host.name, free=max(0, free), more=more),
            )  # fmt: skip
        # The copy runs beside the application, which keeps its old limit until then.
        if total > free and w.state == WorkloadState.RUNNING:
            if not body.allow_without_trial:
                raise NoRoom(
                    409,
                    tr("{host} has no room to try this on a copy beside the running "
                       "application. It can be changed without that trial; the backup made "
                       "right before stays the way back.", host=host.name),
                )  # fmt: skip
            step |= {"untried": True, "no_room": True, PERSON: True}
        return step

    async def ported_by_a_person(
        w: Workload, adapter: Adapter, body: NewSettings, s: Any, request: Request | None
    ) -> dict[str, Any]:
        """What the step says of the chosen ports, when the host can give them."""
        if by_a_tool(s, request):
            raise HTTPException(
                403,
                tr("A port is chosen by a person on the application's page, never by an AI."),
            )
        if why := porting.fixed(w, adapter):
            raise HTTPException(409, why)
        if old := holdback.old_nodes(rt, porting.FEATURE):
            raise HTTPException(
                409,
                tr("Update OpsTend on these nodes first: {names}. An older version would not "
                   "keep the chosen ports.", names=", ".join(old)),
            )  # fmt: skip
        try:
            choice = porting.changed(w, body.ports)
        except ValueError as exc:
            status = 409 if exc.args[0] == tr("Nothing would change.") else 422
            raise HTTPException(status, str(exc)) from exc
        host = next((h for h in hosts() if h.id == w.host_id), None)
        if host is not None:
            target = porting.chosen(w, choice)
            others = [x for x in workloads() if x.id != w.id]
            target.host_ports = manager.host_ports_on(target, host, others)
            runner = rt.host_runner(host.id)
            held = None
            if runner is not None:
                try:
                    held = await asyncio.wait_for(
                        manager.held_by_others(w, host, runner, others), 10
                    )
                except Exception as exc:  # the job asks again before anything stops
                    log.info("could not read what %s listens on: %s", host.id, exc)
            if reasons := port_conflicts(target, host, others, held):
                raise HTTPException(409, joined(reasons, "; "))
        return {"ports": dict(body.ports)}

    def consumers(w: Workload) -> list[Workload]:
        """The applications that were told where `w` is reached."""
        return [
            x
            for x in workloads()
            if x.state == WorkloadState.RUNNING and any(u.provider == w.id for u in x.wiring)
        ]

    def behind_the_entry(w: Workload) -> bool:
        """Whether a public entry leads to `w` and runs, so that the job can bring it along."""
        entries = entry_service.entries(rt.store, dict(rt.adapters()))
        return (
            bool(entries)
            and all(e.state == WorkloadState.RUNNING for e in entries)
            and any(
                end.kind == "workload" and end.workload == w.id
                for end in map(endpoint_of, rt.store.list("publication"))
            )
        )

    def typed_by_a_person(
        adapter: Adapter, settings: dict[str, Any], secrets: dict[str, str]
    ) -> None:
        """No password or key comes from a model (docs/design-subscriptions.md)."""
        secret = {x.name for x in adapter.settings if x.type == SettingType.SECRET}
        if names := sorted({*secrets, *(secret & set(settings))}):
            raise HTTPException(
                403,
                tr("{names}: a password or key is typed by a person on its page, never handed "
                   "over by an AI.", names=", ".join(names)),
            )  # fmt: skip

    def checked(
        adapter: Adapter, chosen: dict[str, str], s: Any, before: dict[str, str] | None = None
    ) -> dict[str, str]:
        """`subscribed.check` for a request: the same rule on every way that takes
        `subscriptions` (installation, its preview, a change on the tab)."""
        if s.ai and any(
            store.person_of(holder) is not None and (before or {}).get(service) != holder
            for service, holder in chosen.items()
        ):
            # Whoever gives an application their own sign-in does so themselves: text a model
            # read could otherwise make it do that, and a policy approve the job.
            raise HTTPException(
                403,
                tr("An AI cannot let an application use a person's entry. Ask the person to "
                   "press the button Zorec offers, or to choose it on the application's page."),
            )  # fmt: skip
        try:
            return subscribed.check(rt, adapter, chosen, binder(s), before)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    async def agreed(
        application: str, name: str, adapter_id: str, chosen: dict[str, str], s: Any
    ) -> None:
        """Somebody else's entry is read only after they agreed (`agreements.require`)."""
        from opstend.api.subscriptions_api import person_of

        try:
            await agreements.require(
                rt,
                application=application,
                name=name,
                adapter=adapter_id,
                chosen=chosen,
                user=s.user,
                user_name=s.name,
                person=person_of(rt, s),
            )
        except agreements.Waiting as exc:
            raise HTTPException(409, str(exc)) from exc

    async def subscription_values(
        req: manager.InstallRequest, found: Adapter, s: Any
    ) -> tuple[manager.InstallRequest, dict[str, dict[str, str]]]:
        """The request with the values of the subscriptions it binds, found by the lookup,
        and per secret where it was found (kept with the stored secret)."""
        if not req.subscriptions:
            return req, {}
        chosen = checked(found, req.subscriptions, s)
        if typed := subscribed.typed_although_bound(found, chosen, [*req.settings, *req.secrets]):
            raise HTTPException(
                422,
                tr("{names}: the value comes from the subscription; choose Type it instead "
                   "to set it here.", names=", ".join(typed)),
            )  # fmt: skip
        await agreed(req.id, req.name, found.id, chosen, s)
        try:
            taken = await subscribed.take(rt, found, chosen, req.id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except lookup.SourceUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        update = {
            "settings": {**req.settings, **taken.plain},
            "secrets": {**req.secrets, **taken.secrets},
        }
        return req.model_copy(update=update), taken.sources

    def kept_record(req: manager.InstallRequest) -> dict[str, Any] | None:
        """The removed application under this name whose data is there to take up again.
        A sandbox has a name of its own and starts empty."""
        if req.environment == Environment.SANDBOX:
            return None
        return kept.find(rt.store, req.id)

    async def look_lost(
        w: Workload, names: list[str], *, quickly: bool = False
    ) -> lost.Found | None:
        """The machine of this name on the server that no record points at, if any. A
        preview is asked again at every keystroke: it waits shortly and remembers."""
        if not traits_of(w.runtime).own_machine or w.environment == Environment.SANDBOX:
            return None
        ask = lost.asker(rt, str(w.runtime))
        if quickly:
            ask = lost.shortly(ask, seen_lost)
        return await lost.find(rt, w, names, ask, lost.fleet_id(rt))

    seen_lost: lost.Seen = {}

    async def take_lost(
        w: Workload, req: manager.InstallRequest, names: list[str], s: Any
    ) -> dict[str, str]:
        """Point `w` at the machine a person asked for by name, or refuse while one of that
        name is in the way. Returns the old secrets by setting name."""
        try:
            found = await look_lost(w, names)
        except Exception:  # the server cannot be asked: making the machine will say why
            return {}
        if found is None:
            return {}
        if found.guest is None:
            raise HTTPException(409, joined([found.text, found.why_not], " "))
        if req.machine != found.name or s.ai:
            raise HTTPException(
                409,
                joined(
                    [
                        found.text,
                        tr("A person can take it up with its data on the installation page."),
                    ],
                    " ",
                ),
            )
        w.secrets = {
            env: next(
                (old for name, old in found.secrets.items() if i.startswith(f"{w.id}-{name}-")), i
            )
            for env, i in w.secrets.items()
        }
        if older := kept.old_nodes(rt):
            raise HTTPException(409, kept.behind_text(rt, older))
        await kept.hold(rt.write, w.id, sorted(found.secrets.values()))
        w.guest, w.host_id = found.guest, str(found.guest["host"])
        w.has_data, w.never_held_data = True, False
        return found.secrets

    async def plan_again(
        record: dict[str, Any], req: manager.InstallRequest, found: Adapter
    ) -> tuple[Workload, Adapter, dict[str, Any], list[str]]:
        """What taking up the kept data would do, and what stands against it."""
        w = kept.revived(record, req.address)
        w.name = req.name  # only how it is shown: the data goes by the short name
        problems = kept.contradictions(rt, w, req, found) + kept.missing(rt, w)
        adapter_def = redefine.definition(w, rt.adapters().get(w.adapter or "")) or found
        others = [x for x in workloads() if x.id != w.id and x.state != WorkloadState.REMOVED]
        machine = bool(w.guest)
        info = manager.preview(
            w, adapter_def, hosts(), others, None if machine else await listening(w.host_id)
        )
        if machine:  # it is switched off until the job starts it: its server counts
            server = next(
                (h for h in hosts() if h.id == vm_guests.server_host(rt, w.guest or {})), None
            )
            info["host"] = w.host_id
            if server is not None:
                problems += kept.room(rt, w, server, others)
        else:
            problems += info["problems"]
        return w, adapter_def, info, problems

    async def stage_again(
        record: dict[str, Any],
        req: manager.InstallRequest,
        s: Any,
        found: Adapter,
        *,
        deploy: dict[str, Any] | None,
    ) -> tuple[Workload, tuple[list[Step], list[Step]], str]:
        """`stage` for a name whose data was kept: the application as it was."""
        during_removal(req.id, record)
        w, _, _, problems = await plan_again(record, req, found)
        if problems:
            raise HTTPException(409, joined(dict.fromkeys(problems), " "))
        blocked, used = uses.preview(rt, w)
        if blocked:
            raise HTTPException(409, str(blocked))
        w.created_by = s.user
        note = rt.store.get(kept.KIND, w.id) or {}
        await kept.remember(rt.write, rt.store, rt.store.get("workload", w.id))
        await rt.write(
            {"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")}
        )
        rt.audit.record(
            s.user, "workload.create", f"workload/{w.id}",
            detail={"adapter": w.adapter, "environment": w.environment, "kept_data": True},
        )  # fmt: skip
        publish, notes = await entry_service.steps_for(rt.entry_ctx(), w, s.user)
        params = {**(deploy or {}), "workload": w.id, "host": w.host_id, "kept": True}
        if opens := await host_ufw.needed(rt, w, str(w.host_id)):
            params["opens"] = opens.model_dump()
        since = datetime.fromisoformat(note["at"]) if note.get("at") else None
        said = (
            tr(
                "{name} gets its old data back and is set up as it was when it was removed "
                "on {when:%Y-%m-%d}: version {version}, the same settings and passwords. Change "
                "settings or update it afterwards.",
                name=w.name, when=since, version=w.adapter_version or "–",
            )
            if since
            else tr(
                "{name} gets its old data back and is set up as it was when it was removed: "
                "version {version}, the same settings and passwords. Change settings or "
                "update it afterwards.",
                name=w.name, version=w.adapter_version or "–",
            )
        )  # fmt: skip
        reason = sentences([said, *await guest_reach.notes(rt, w, str(w.host_id)), *notes, *used])
        steps = [Step(action="workload.deploy", params=params)]
        return w, (steps, [Step(action="publication.publish", params=p) for p in publish]), reason

    async def stage(
        req: manager.InstallRequest,
        s: Any,
        *,
        deploy: dict[str, Any] | None = None,
        images: dict[str, str] | None = None,
        host_settings: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        own_route: bool = False,
    ) -> tuple[Workload, tuple[list[Step], list[Step]], str]:
        """Check one installation, seal its secrets and store the application to be
        deployed: its deployment steps, the steps that publish it, and why it is safe."""
        await settle_removal(req.id)
        found = chosen(req)
        if record := kept_record(req):
            return await stage_again(record, req, s, found, deploy=deploy)
        req, assessed = assessed_request(req, found)
        if req.assessment:
            images = assessed
            deploy = {**(deploy or {}), "assessment": req.assessment}
        req, sources = await subscription_values(req, found, s)
        try:
            values = secret_values(sealed(found, req.subscriptions), req.settings, req.secrets)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        secret_ids = {name: manager.new_secret_id(req.id, name) for name in values}
        old = rt.store.get("workload", req.id)
        if not (failed := declined.failed_machine(rt, old)):
            old = None
        # Only the entry's own route ends with its configuration being loaded.
        w, adapter_def = resolve(req, secret_ids, own_route=own_route)
        for service in w.services:
            if images and service.name in images:
                service.image = images[service.name]
        if (unbuilt := needs_build(adapter_def)) and adapter_def.build is None:
            raise HTTPException(
                409, tr("{services}: needs a published image; there is no repository to build it from",
                        services=", ".join(unbuilt)),
            )  # fmt: skip
        info = manager.preview(w, adapter_def, hosts(), workloads(), await listening(w.host_id))
        if info["host"] is None:
            raise HTTPException(409, info["problems"][0])
        blocked, used = uses.preview(rt, w)
        if blocked:
            raise HTTPException(409, str(blocked))
        if host_settings is not None:
            extra = host_settings(rt.store.get("host", info["host"]) or {})
            if extra:
                req = req.model_copy(update={"settings": {**req.settings, **extra}})
                w, adapter_def = resolve(req, secret_ids, own_route=own_route)
                for service in w.services:
                    if images and service.name in images:
                        service.image = images[service.name]
        w.host_id = info["host"]
        w.subscriptions = dict(req.subscriptions)
        record_bindings(s.user, w.id, w.subscriptions)
        w.created_by = s.user
        await containers_api.fresh(rt, w.host_id)
        w.runtime = containers_api.chosen_runtime(
            req.runtime, containers_api.runtimes_for(rt, w, w.host_id)
        )
        if refused := manager.address_refusal(w, server_addresses(w.host_id)):
            raise HTTPException(409, refused)
        old_ones = await take_lost(w, req, list(values), s)
        # Backups of an earlier one of this name were kept: a password OpsTend makes
        # itself stays what they were made with. A typed one is the person's.
        made = [x.name for x in adapter_def.settings if x.generate and x.name in values]
        was = kept.passwords(
            rt.store, w.id, str(w.adapter), [n for n in made if n not in req.secrets]
        )
        if was:
            w.secrets = {
                env: next((old for n, old in was.items() if i == secret_ids[n]), i)
                for env, i in w.secrets.items()
            }
            old_ones = {**old_ones, **was}
        review_rules.install_default(rt, w)
        replaces = 0  # the unfinished VM of a failed installation, removed by the job
        if failed and old is not None and old["id"] == w.id:
            gone = await declined.machine_gone(rt, old)
            if not gone and w.runtime == "proxmox-vm":
                replaces = int(await declined.unfinished_machine(rt, old, w.host_id) or 0)
            if not gone and not replaces:
                raise HTTPException(
                    409,
                    tr(
                        "The installation of {name} that failed may have left its virtual "
                        "machine on the server. Remove that machine there, then install again.",
                        name=w.name,
                    ),
                )
            await declined.replace(rt, old)
        others: list[int] = []  # stopped VMs of the name that stay as they are
        if w.runtime == "proxmox-vm":
            stopped = await declined.stopped_machines(rt, w, w.host_id)
            taken = (w.guest or {}).get("vmid")
            others = [number for number in stopped if number not in (replaces, taken)]
        for name, value in values.items():
            if name in old_ones:  # the data was made with the old one: that one stays
                continue
            doc = await asyncio.to_thread(
                rt.vault.seal,
                secret_ids[name],
                value,
                label=f"{w.name}: {name}",
                owner=f"workload/{w.id}",
            )
            if name in sources:  # found by the lookup: where, never the value
                doc["source"] = sources[name]
            await rt.write({"op": "put", "kind": "secret", "id": secret_ids[name], "data": doc})
        await kept.remember(rt.write, rt.store, rt.store.get("workload", w.id))
        # The ports the preview chose, so that the job names them to whoever approves it.
        w.host_ports = dict(info["workload"]["host_ports"])
        await rt.write(
            {"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")}
        )
        rt.audit.record(
            s.user,
            "workload.create",
            f"workload/{w.id}",
            detail={"adapter": w.adapter, "environment": w.environment},
        )
        # Ports declared for the public with a host name are published in the same
        # job, if there is an entry and the name is ready; the reason says what happens.
        publish, notes = await entry_service.steps_for(rt.entry_ctx(), w, s.user)
        # A first start that takes long is waited for in a step of its own, unless the
        # route that called follows it itself (the model service does).
        long = (
            first_start.watch(w, adapter_def)
            if w.environment == Environment.PRODUCTION and not (deploy or {}).get("later")
            else None
        )
        if long is not None:
            deploy = {**(deploy or {}), "later": True}
        # Images built from source are built first, on the host the application goes to.
        build_first = (
            [
                Step(
                    action="adapter.image",
                    params={"adapter": adapter_def.id, "host": w.host_id, "workload": w.id,
                            "services": unbuilt, **({"pending": True} if req.pending else {})},
                )
            ]
            if unbuilt
            else []
        )  # fmt: skip
        if opens := await host_ufw.needed(rt, w, str(w.host_id)):
            deploy = {**(deploy or {}), "opens": opens.model_dump()}
        deploying = [
            *build_first,
            Step(
                action="workload.deploy",
                params={
                    **(deploy or {}),
                    "workload": w.id,
                    "host": w.host_id,
                    # A machine taken up with its data: only a person lets that run.
                    **({"kept": True, PERSON: True} if w.guest else {"fresh": True}),
                    **({"replaces_vm": replaces} if replaces else {}),
                },
            ),
            *([Step(action="workload.first_start", params=waiting(w.id, long))] if long else []),
        ]
        # Every sentence keeps its template: a job is read in the reader's language, also
        # one a model prepared.
        reason = sentences(
            [
                *(
                    [
                        tr(
                            "Backups of an earlier {name} were kept: it gets the passwords "
                            "they were made with, so that one of them can be restored after "
                            "the installation.",
                            name=w.name,
                        )
                    ]
                    if was
                    else []
                ),
                *(
                    [
                        tr(
                            "The virtual machine {machine} and the data in it are taken up again.",
                            machine=w.guest["name"],
                        )
                    ]
                    if w.guest
                    else []
                ),
                *made_on(w, name_of(rt.store, str(w.host_id))),
                *(x["text"] for x in info["isolation"][: 4 if w.listen_all else 3]),
                *await guest_reach.notes(rt, w, str(w.host_id)),
                *notes,
                *(
                    [tr("Install the exact images from assessment {id}.", id=req.assessment)]
                    if req.assessment
                    else []
                ),
                *used,
                *[
                    tr(
                        "A stopped virtual machine of this application is already on the "
                        "server (number {vmid}). It stays as it is, with what is on it, and "
                        "a new one is made beside it.",
                        vmid=number,
                    )
                    for number in others
                ],
                *uses.warnings(w),
                *subscribed.bindings_said(
                    rt,
                    w.name,
                    {k: v for k, v in w.subscriptions.items() if v != subscribed.TYPED},
                ),
            ]
        )
        return (
            w,
            (deploying, [Step(action="publication.publish", params=p) for p in publish]),
            reason,
        )

    app.state.install_with = install_with
    app.state.install_many = install_many

    def waiting(workload_id: str, long: first_start.Watch) -> dict[str, Any]:
        """The parameters of the step that waits for a long first start; the preview
        shows how long at most and, when the log says it, what is downloaded."""
        params: dict[str, Any] = {
            "workload": workload_id,
            "minutes": math.ceil(long.allowed / 60),
            "patience": long.allowed,
            "port": long.port,
        }
        if long.reads_log and long.size:
            params |= {"name": long.model, "size": f"{long.size / 1e9:.1f} GB"}
        return params

    @app.post("/api/deploy")
    async def deploy(body: DeployFromSpec, s: Any = Depends(operator)) -> Any:
        """Deploy an analyzed application (see `/api/deploy/analyze`). Like every application
        that does not come from a reviewed adapter, it becomes a drafted adapter and runs in
        a sealed sandbox first; returns that previewed job.
        """
        problems = [v for v in validate(body.spec, allow_public=body.public_ok) if v.blocking]
        if problems:
            raise HTTPException(422, "; ".join(f"{v.service}: {v.message}" for v in problems))
        draft, missing = await with_build_hosts(adapter_from_spec(body.spec, body.spec.source))
        if (unbuilt := needs_build(draft)) and draft.build is None:
            raise HTTPException(
                422,
                tr("{services} must be built from source, which needs the GitHub repository and its exact commit.",
                   services=", ".join(unbuilt)),
            )  # fmt: skip
        if missing:
            raise HTTPException(422, " ".join(missing))
        if draft.build and (reason := rt.images.readiness()):
            raise HTTPException(409, reason)
        await rt.write(
            {"op": "put", "kind": "adapter", "id": draft.id, "data": draft.model_dump(mode="json")}
        )
        rt.audit.record(s.user, "adapter.draft", f"adapter/{draft.id}", detail={"from": "spec"})
        request = manager.InstallRequest(
            adapter=draft.id, id=body.spec.name, name=body.spec.name, host=body.host,
            settings=body.settings, secrets=body.secrets,
        )  # fmt: skip
        return await install(request, s)

    def move_blockers(w: Workload) -> list[str]:
        """Reasons this workload cannot be moved at all."""
        out = []
        if w.state not in (WorkloadState.RUNNING, WorkloadState.STOPPED, WorkloadState.TESTING):
            out.append(tr("Only running or stopped workloads can be moved."))
        # The public entry follows an application wherever it goes; its paths do not count.
        if w.connections or any(
            c.to_workload == w.id and c.reason != ENTRY_LINK
            for x in workloads()
            if x.state != WorkloadState.REMOVED
            for c in x.connections
        ):
            out.append(
                tr(
                    "It has direct paths to other workloads, which only work on the same host. Remove them first."
                )
            )
        return out

    def targets(w: Workload, taken: dict[str, list[Listener]]) -> list[dict[str, Any]]:
        found = rt.adapters().get(w.adapter or "")
        managed = {n.host_id: n for n in rt.fleet().nodes() if n.host_id}
        others = [x for x in workloads() if x.id != w.id]
        ranked = candidates(
            w,
            hosts(),
            [],
            reservations(others),
            found.architectures if found else None,
            others,
            taken,
        )
        out = []
        linux = {h.id for h in hosts() if h.platform == Platform.LINUX}
        for c in ranked:
            if c.host_id == w.host_id or c.host_id not in linux:
                continue
            reasons = list(c.reasons)
            node = managed.get(c.host_id)
            if node is None:
                reasons.append(tr("OpsTend does not run on this host"))
            elif node.state != NodeState.HEALTHY:
                reasons.append(tr("the host is not healthy"))
            elif trust_of(node.labels) == Trust.MANAGED:
                reasons.append(tr("a managed host does not take over applications"))
            elif w.wiring and uses.FEATURE not in node.features:
                reasons.append(
                    tr("its OpsTend is too old to keep the application connected to its services")
                )
            out.append({**c.__dict__, "fits": not reasons, "reasons": reasons})
        return out

    @app.get("/api/workloads/{workload_id}/move-targets")
    async def move_targets(workload_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """Hosts the application can move to, with free resources or the reason why not."""
        w = get(workload_id)
        host = next((h for h in hosts() if h.id == w.host_id), None)
        suggestion = w.address
        if not suggestion and host:
            suggestion = f"{host.address.rsplit('.', 1)[0]}.x/24"
        return {
            "blockers": move_blockers(w),
            "targets": targets(w, await listening()),
            "address": w.address,
            "address_hint": suggestion,
            "lan": w.exposure() != "internal",
        }

    @app.get("/api/workloads/{workload_id}/backups")
    async def list_backups(workload_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """The application's backups, newest first, what is backed up and where the next one
        would be kept.
        """
        w = get(workload_id)
        names = {h.id: h.name for h in hosts()}
        found = sorted(
            (
                Backup.model_validate(d)
                for d in rt.store.list("backup")
                if d.get("workload_id") == w.id
            ),
            key=lambda b: b.created_at,
            reverse=True,
        )
        node = storage_node(rt.store, w)
        # After a job cut off while it wrote the data: the copy from before it.
        half = comeback.half_written(rt.store, w.id)
        return {
            "policy": dump(w.backup),
            "volumes": sorted(name for name, _owner in data_volumes(w).values()),
            "keeps_next": names.get(node.host_id or "") if node else None,
            "same_host": bool(node and node.host_id == w.host_id),
            "other_host_away": other_host_away(rt.store, w),
            # OpsTend's own OpenBao: a restore asks what becomes of younger access data.
            "carries": w.id == secrets_carry.openbao_app(rt),
            # Its own repository is not cleared (workloads.thinning); the storage
            # locations say theirs, to administrators.
            "held": [
                s.shown()
                for s in thinning.told(rt.store)
                if not s.location and s.application == w.id
            ],
            # Damaged repositories kept aside on a keeping host (workloads.set_aside).
            "aside": [s.shown() for s in set_aside.told(rt.store) if s.application == w.id],
            # Data from before a restore without saving first (workloads.aside).
            "kept_copies": _kept_copies(rt.store, w.id),
            "suspects": [s.shown() for s in doubted(rt.store, w)],
            "backups": [
                {
                    **{k: v for k, v in dump(b).items() if k not in ("workload", "sandbox")},
                    "outside": outside_damage.shown(b.outside),
                    "bytes": b.bytes,
                    "stored_name": names.get(b.stored_on, b.stored_on),
                    "before_cut": bool(half and half.backup == b.id),
                    "same_host": b.stored_on == b.host_id,
                    # A backup found without a record does not know its application.
                    "versions": {s.name: s.image for s in b.snapshot().services}
                    if b.workload
                    else {},
                }
                for b in found
            ],
        }

    def versions_of(w: Workload) -> dict[str, Any]:
        doc = rt.store.get("app_update", w.id)
        current = {s.name: s.image for s in w.services}
        news = AppUpdates.model_validate(doc) if doc else None
        data: dict[str, Any] = dump(news) if news else {}
        failed = data.get("failed", {})
        offered = rt.adapter_update(w)[0] if w.environment == Environment.PRODUCTION else None
        found = rt.adapters().get(w.adapter or "")
        curated = found is not None and found.status == AdapterStatus.CURATED
        still = {
            (i.service, i.candidate)
            for i in redefine.covered(news.items if news else [], offered, curated)
        }
        kept = rt.store.get(upstream.KIND, w.id)
        notes = upstream.AppNotes.model_validate(kept) if kept else None
        items = [
            {
                **i,
                "failed": failed.get(f"{i['service']} {i['candidate']}"),
                "notes": upstream.shown_notes(notes, i),
            }
            for i in data.get("items", [])
            # What no longer applies to the running version is not offered, nor what
            # an adapter update covers.
            if current.get(i["service"]) == i["current"] and (i["service"], i["candidate"]) in still
        ]
        exploited = (
            {f["id"] for f in rt.store.list("finding") if f.get("kev")}
            if notes is not None and any(s.advisories for s in notes.sources)
            else set()
        )
        return {
            "workload": w.id,
            "name": w.name,
            "policy": w.updates,
            "options": w.update_options.model_dump(),
            **review_rules.shown(rt, w),
            "checked_at": data.get("checked_at"),
            "error": data.get("error", ""),
            "items": items,
            # Release notes and advisories (see workloads.upstream): text of others, to be
            # shown as plain text only.
            **upstream.shown_advisories(notes, f"workload/{w.id}", items, exploited),
            # A newer version of the application's adapter (see workloads.redefine).
            "adapter": {
                **dump(offered),
                "failed": failed.get(redefine.failed_key(offered.version)),
            }
            if offered
            else None,
        }

    @app.post("/api/workloads/{workload_id}/secrets/{name}/reveal")
    async def reveal_secret(
        workload_id: str, name: str, response: Response, s: Any = Depends(interactive)
    ) -> dict[str, str]:
        """A secret OpsTend generated for an application, for a person who needs it (the
        password of the application's own page). Only in the web app, by an administrator;
        each time is recorded."""
        w = get(workload_id)
        adapter = redefine.definition(w, rt.adapters().get(w.adapter or ""))
        setting = next(
            (x for x in adapter.settings if x.name == name) if adapter else iter(()), None
        )
        if setting is None or setting.type != "secret" or not setting.generate:
            raise HTTPException(404, tr("This application has no generated secret of that name."))
        held = next((w.secrets.get(t.env) for t in setting.targets() if t.env in w.secrets), None)
        if not held:
            raise HTTPException(404, tr("This application has no generated secret of that name."))
        value = await asyncio.to_thread(rt.vault.reveal, held)
        rt.audit.record(
            s.user, "workload.secret.reveal", f"workload/{w.id}", detail={"setting": name}
        )
        response.headers["Cache-Control"] = "no-store"
        return {"name": name, "value": value}

    @app.get("/api/workloads/{workload_id}/config")
    async def config(workload_id: str, s: Any = Depends(viewer)) -> dict[str, Any]:
        """Everything the application is given, in four blocks (settings, secrets,
        subscription credentials, connected services), with where each value comes from
        and where it goes, what needs a person, and the last changes. A secret's value is
        never part of it (docs/design-app-config.md). The user name of a person's
        subscription is one of these secrets; only that person, signed in to the web app,
        gets it as `value`."""
        w = get(workload_id)
        state = await asyncio.to_thread(config_view.openbao_state, rt)
        # A model never gets a value of a subscription, not even its person's user name.
        person = None if s.ai or s.via or s.api_token_id else binder(s).person
        return dump(await config_view.compose(rt, w, state, rt.engine.list(), person))

    @app.get("/api/workloads/{workload_id}/config/export")
    async def config_export(workload_id: str, _: Any = Depends(operator)) -> dict[str, Any]:
        """The plain settings of the application as a file to keep or to fill another
        one's form with. Never a secret, nor a value from a subscription: `left_out` names
        them."""
        w = get(workload_id)
        return config_view.export(w, redefine.definition(w, rt.adapters().get(w.adapter or "")))

    def shaped(
        workload_id: str, values: dict[str, Any], secrets: Iterable[str] = ()
    ) -> tuple[Workload, Adapter]:
        """The application and its adapter, when it has every named setting and each value
        given is of its setting's kind."""
        w = get(workload_id)
        catalog = rt.adapters().get(w.adapter or "")
        adapter = redefine.declared(w, catalog)
        if adapter is None:
            raise HTTPException(
                409,
                tr("The adapter of this application is gone. Install it again from the catalog."),
            )
        runs = {x.name for x in adapter.settings}
        for name in [*values, *secrets]:
            newer = next((x for x in catalog.settings if x.name == name), None) if catalog else None
            if name not in runs and newer is not None and catalog is not None:
                raise HTTPException(
                    409,
                    tr(
                        "{setting} comes with version {version} of the adapter; the application runs version {running}. Update the application to adapter version {version} first.",
                        setting=newer.label,
                        version=catalog.version,
                        running=w.adapter_version or "–",
                    ),
                )
        try:
            configure.check_shapes(adapter, values)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return w, adapter

    @app.post("/api/workloads/{workload_id}/settings")
    async def change_settings(
        workload_id: str,
        body: NewSettings,
        s: Any = Depends(operator),
        request: Request = None,  # type: ignore[assignment]  # none when called inside
    ) -> Any:
        """Change settings of an installed application. Only what a person set can change,
        and only settings of the adapter version the application runs: a setting that only
        a newer version has is refused (409) until the application is updated to it.
        Returns a job; the new settings are first tried on a copy of the data. Of an
        application whose installation failed they are stored and it is deployed again
        (without a trial; where it ran before, after a backup).
        """
        w, adapter = shaped(workload_id, body.settings, body.secrets)
        if w.state != WorkloadState.RUNNING and not correctable(w):
            raise HTTPException(
                409, tr("Only a running application can be changed like this. Start it first.")
            )
        if by_a_tool(s, request):
            typed_by_a_person(
                sealed(adapter, {**w.subscriptions, **body.subscriptions}, w.secrets),
                body.settings, body.secrets,
            )  # fmt: skip
        chosen = checked(adapter, body.subscriptions, s, w.subscriptions)
        rebound = {k: v for k, v in chosen.items() if w.subscriptions.get(k, subscribed.TYPED) != v}
        binding = {**w.subscriptions, **chosen}
        typed = subscribed.typed_although_bound(adapter, binding, [*body.settings, *body.secrets])
        if typed:
            raise HTTPException(
                422,
                tr("{names}: the value comes from the subscription; choose Type it instead "
                   "to set it here.", names=", ".join(typed)),
            )  # fmt: skip
        # Also a binding that stays: its entry is read again only with the person's yes.
        unagreed = {
            service: holder
            for service, holder in chosen.items()
            if service in rebound
            or not agreements.allowed(rt.store, w.id, adapter.id, service, holder)
        }
        await agreed(w.id, w.name, adapter.id, unagreed, s)
        try:
            taken = await subscribed.take(rt, adapter, rebound, w.id)
            removed = subscribed.dropped(adapter, w, rebound, taken)
            clear = subscribed.in_the_clear(w, adapter)
            adapter = sealed(adapter, binding, w.secrets)
            # A user name typed in place of a person's stays a secret.
            hidden = {x.name for x in adapter.settings
                      if x.type == SettingType.SECRET and x.subscription is not None}  # fmt: skip
            typed_names = {k: str(v) for k, v in body.settings.items() if k in hidden}
            plain_given = {k: v for k, v in body.settings.items() if k not in hidden}
            secrets_given = {**body.secrets, **typed_names, **taken.secrets}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except lookup.SourceUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        try:
            plain, secret_names = configure.changed_settings(
                w, adapter, {**plain_given, **taken.plain}, secrets_given
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            sizes = sized_by_a_person(w, adapter, body, s, request) if body.memory else {}
        except NoRoom as exc:
            return JSONResponse({"detail": exc.detail, "no_room": True}, status_code=409)
        if sizes:
            limits_wanted = sizing.merged(w, sizes["memory"])
            used = await used_by(w, adapter, limits_wanted)
            then = sizing.sized(w, adapter, limits_wanted)
            after = {x.name: x.memory_mb for x in then.services}
            # Said with the job: what holds more than it would get.
            if over := {
                x.name: used[x.name]
                for x in w.services
                if after[x.name] < x.memory_mb and used.get(x.name, 0) > after[x.name]
            }:
                sizes["memory_used"] = over
            if sizes.get("no_room"):  # no copy will be tried: say now what cannot be
                suggested = {x.name: x.memory_mb for x in adapter.services}
                if why := sizing.unshown(w, then, suggested, used):
                    raise HTTPException(409, why)
        moved = await ported_by_a_person(w, adapter, body, s, request) if body.ports else {}
        if not plain and not secret_names and not rebound and not sizes and not moved:
            raise HTTPException(409, tr("Nothing would change."))
        values: dict[str, str] = {name: secrets_given[name] for name in secret_names}
        composed = configure.recomposed(adapter, {*plain, *secret_names})
        if composed:
            known: dict[str, Any] = {
                x.name: w.settings.get(x.name, x.default) for x in adapter.settings
            }
            for setting in adapter.settings:
                if held := config_view.held(w, setting):
                    known[setting.name] = await asyncio.to_thread(rt.vault.reveal, held)
            known.update({**plain, **values})
            for setting in composed:
                values[setting.name] = fill(setting.template or "", known)
        # What lies in the clear moves with this change, unless it is taken out.
        for name in clear.keys() - plain.keys() - set(removed):
            values.setdefault(name, clear[name])
        secret_ids = {name: manager.new_secret_id(w.id, name) for name in values}
        for name, value in values.items():
            doc = await asyncio.to_thread(
                rt.vault.seal,
                secret_ids[name],
                value,
                label=f"{w.name}: {name}",
                owner=f"workload/{w.id}",
            )
            if name in taken.sources:  # found by the lookup: where, never the value
                doc["source"] = taken.sources[name]
            await rt.write({"op": "put", "kind": "secret", "id": secret_ids[name], "data": doc})
        params: dict[str, Any] = {"workload": w.id, "settings": plain, "secrets": secret_ids}
        if removed:
            configure.take_out(params, removed)
        if rebound:
            params["subscriptions"] = rebound
            record_bindings(s.user, w.id, rebound)
        params.update(sizes)
        params.update(moved)
        step = Step(action="workload.configure", params=params)
        steps = await corrected(w, step) if w.state == WorkloadState.FAILED else [step]
        if moved and w.state != WorkloadState.FAILED:
            if behind_the_entry(w):  # an entry on another host asks at the old number
                steps += [Step(action="entry.apply", params={})]
            steps += [
                Step(action="workload.rewire", params={"workload": x.id, "after_port": w.id})
                for x in consumers(w)
            ]
        only_ports = bool(moved) and not (plain or secret_names or rebound or sizes or removed)
        return await job(
            corrected_title(w, steps) if w.state == WorkloadState.FAILED else "",
            f"workload/{w.id}",
            steps,
            s.user,
            reason=not_tried()
            if w.state == WorkloadState.FAILED
            else tr(
                "Only the port changes: no copy is tried and the data is not touched. If the "
                "new port does not answer, the old one comes back."
            )
            if only_ports
            else tr("A backup first. If the change fails, it goes back.")
            if sizes.get("no_room")
            else joined(
                [
                    tried_reason(
                        w,
                        tr(
                            "A backup first; the settings must work on a copy of the data before anything changes. If they fail afterwards, it goes back."
                        ),
                        lowers="memory" in sizes
                        and sizing.lowers(
                            w, sizing.sized(w, adapter, sizing.merged(w, sizes["memory"]))
                        ),
                    ),
                    *subscribed.bindings_said(rt, w.name, rebound),
                ],
                " ",
            ),
        )

    # The same two, for the list of all settings (`settings_index_api`).
    app.state.app_config, app.state.change_app_settings = config, change_settings
    app.state.check_app_settings = shaped

    @app.get("/api/workloads/{workload_id}/recovery")
    async def recovery_options(workload_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """Whether the application's host is gone, and from which backups it could start where.
        `hosts` could take it, best first; `others` could not, each with its `reasons`.
        """
        w = get(workload_id)
        nodes = rt.fleet().nodes()
        names = {h.id: h.name for h in hosts()}
        records = [Backup.model_validate(d) for d in rt.store.list("backup")]
        found = rt.adapters().get(w.adapter or "")
        targets = recovery.places(
            w, hosts(), nodes, workloads(), found.architectures if found else None
        )
        return {
            "policy": w.recovery,
            "keeps_data": bool(data_volumes(w)),
            "warning": recovery.cannot_stop_itself(w.host_id or "", nodes),
            "host_gone": bool(w.host_id)
            and recovery.host_gone(w.host_id or "", nodes, hosts(), utcnow()),
            "backups": [
                {"id": b.id, "created_at": b.created_at.isoformat(), "tested": bool(b.restore_test)}
                for b in recovery.usable_backups(w, records, nodes)
            ],
            "hosts": [{"id": h, "name": names.get(h, h)} for h in targets],
            "others": [
                {"id": c.host_id, "name": c.name, "reasons": c.reasons}
                for c in recovery.judged(
                    w, hosts(), nodes, workloads(), found.architectures if found else None
                )
                if not c.fits
            ],
        }

    async def rule(
        workload_id: str,
        changed: dict[str, Any],
        request: Request,
        s: Any,
        shown: Callable[[Workload], Any],
    ) -> Any:
        """Prepare the change of what OpsTend does with one application by itself."""
        w = get(workload_id)
        return await settings_index_api.replace(
            rt, request, s, "apps", {**GROUPS["apps"].read(rt, w.id), **changed},
            lambda: shown(get(w.id)), subject=w.id,
        )  # fmt: skip

    @app.put("/api/workloads/{workload_id}/recovery-policy")
    async def change_recovery_policy(
        workload_id: str, body: RecoveryRule, request: Request, s: Any = Depends(operator)
    ) -> Any:
        """When the host is gone: `ask` (offer another host), `automatic` or `off`. Prepares a
        job (`202`)."""
        return await rule(
            workload_id, {"recovery": body.recovery}, request, s,
            lambda w: {"recovery": w.recovery},
        )  # fmt: skip

    @app.get("/api/app-updates")
    async def all_app_updates(_: Any = Depends(viewer)) -> list[dict[str, Any]]:
        """Newer versions of installed applications."""
        return [
            found
            for w in workloads()
            if w.environment == Environment.PRODUCTION
            and w.state != WorkloadState.REMOVED
            and ((found := versions_of(w))["items"] or found["adapter"])
        ]

    @app.get("/api/workloads/{workload_id}/updates")
    async def app_updates(workload_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """Newer versions of one application, and when OpsTend last looked. Each offered
        version has `notes`: the releases in between from the application's source
        repository, as plain-text `lines` with `marks` (breaking, migration, security), or a
        `problem` saying why there are none. `advisories` are the security advisories the
        running version is in, with the offered version that fixes each (`fixed_by`).
        The texts are written by others: show them as text, never as HTML."""
        return versions_of(get(workload_id))

    @app.post("/api/workloads/{workload_id}/check-updates")
    async def check_updates(workload_id: str, _: Any = Depends(operator)) -> dict[str, Any]:
        """Look for newer versions now. Reads the image registries; changes nothing."""
        w = get(workload_id)
        try:
            await rt.check_app_updates(w.id)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return versions_of(get(workload_id))

    @app.post("/api/workloads/{workload_id}/rewire")
    async def rewire(
        workload_id: str, body: Rewire | None = None, s: Any = Depends(operator)
    ) -> Any:
        """Connect an application to the services it uses as they are now (the address, the
        certificate authority, a service installed since), or with `rotate` also give it
        new keys and switch the old ones off. OpsTend does this by itself when a service
        moves; this is for doing it on purpose. Returns a job; the change is first tried
        on a copy of the application's data. 409 when it uses no service.
        """
        w = get(workload_id)
        if not w.uses and not w.wiring:
            raise HTTPException(409, tr("This application uses no service of the fleet."))
        if w.state != WorkloadState.RUNNING:
            raise HTTPException(409, tr("Only a running application can be changed like this."))
        return await job(
            "",
            f"workload/{w.id}",
            [
                Step(
                    action="workload.rewire",
                    params={"workload": w.id, "rotate": bool(body and body.rotate)},
                )
            ],
            s.user,
            reason=tried_reason(
                w,
                tr(
                    "A backup first; the change must work on a copy of the data before anything changes. If it fails afterwards, it goes back."
                ),
            ),
        )

    @app.put("/api/workloads/{workload_id}/update-policy")
    async def change_update_policy(
        workload_id: str, body: UpdateRule, request: Request, s: Any = Depends(operator)
    ) -> Any:
        """`autonomous` (every offered version is reviewed and a passed one taken over in
        the maintenance window), `automatic` (fixes install themselves, newer versions
        ask), `ask` or `off`. `options` belong to `autonomous`; taking over versions that
        may do more (`wider_rights`) is an administrator's decision. `marked_fixes` takes
        fixes over although the keyword rules mark a line in their release notes; only a
        signed-in person switches it on (`403` for an AI or a token), anyone with the role
        switches it off. Prepares a job (`202`)."""
        options = body.options or get(workload_id).update_options
        changed = {"updates": body.updates, "options": options.model_dump(mode="json")}
        return await rule(workload_id, changed, request, s, versions_of)

    @app.put("/api/workloads/{workload_id}/backup-policy")
    async def change_backup_policy(
        workload_id: str, body: NewBackupPolicy, request: Request, s: Any = Depends(operator)
    ) -> Any:
        """How often the application is backed up, how many are kept and how often one is
        test-restored. Prepares a job (`202`).
        """
        return await rule(
            workload_id, {"backup": body.model_dump(mode="json")}, request, s,
            lambda w: dict(dump(w.backup)),
        )  # fmt: skip

    @app.post("/api/workloads/{workload_id}/actions")
    async def act(workload_id: str, body: WorkloadAction, s: Any = Depends(operator)) -> Any:
        """Preview `deploy` (a failed one, again), `start`, `stop`, `restart`, `close` (no port reachable any more), `test`, `remove`, `promote` (sandbox to production),
        `sandbox`, `move` (with `host` and optional fixed `address`), `backup`, or with a
        `backup` id: `restore`, `verify_backup` and `delete_backup`, or `update` with `images`
        (service to new image, as offered by `/updates`), or `command` with the id of one of the
        adapter's actions, or `recover` with `backup` and `host` when the application's host is
        gone.
        """
        if rt.store.get("workload", workload_id) is None and (
            record := kept.find(rt.store, workload_id)
        ):  # an earlier version dropped the record; only the note is left
            await rt.write({"op": "put", "kind": "workload", "id": workload_id, "data": record})
        w = get(workload_id)
        target = f"workload/{w.id}"
        if body.action in ("start", "stop", "restart"):
            from opstend.actions import power_text

            return await job(
                power_text(body.action, w.name),
                target,
                [Step(action="workload.power", params={"workload": w.id, "action": body.action})],
                s.user,
                reason=body.reason.strip() if body.action == "stop" else "",
            )
        if body.action in ("close", "reopen"):
            step = Step(action=f"workload.{body.action}", params={"workload": w.id})
            return await job("", target, [step], s.user)
        if body.action == "move":
            problems = move_blockers(w)
            try:
                moved_to = lan_address(body.address) if body.address else None
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            # With a new fixed address the ports are its own.
            wanted_there = w.model_copy(update={"address": moved_to})
            taken = await listening(body.host)
            choice = next(
                (t for t in targets(wanted_there, taken) if t["host_id"] == body.host), None
            )
            if choice is None:
                problems.append(tr("Choose another host."))
            elif not choice["fits"]:
                there = next(h for h in hosts() if h.id == body.host)
                others = [x for x in workloads() if x.id != w.id]
                problems.append(
                    manager.not_there(wanted_there, there, choice["reasons"], others, taken)
                )
            try:
                address = lan_address(body.address) if body.address else ""
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if problems:
                raise HTTPException(409, " ".join(problems))
            return await job(
                "",
                target,
                [
                    Step(
                        action="workload.move",
                        params={"workload": w.id, "host": body.host, "address": address},
                    )
                ],
                s.user,
                reason=tr(
                    "Data is copied while the service runs; it stops only for the last changes. If anything fails, it runs on the old host again."
                ),
            )
        if body.action == "recover":
            options = await recovery_options(w.id, s)
            if not options["host_gone"]:
                raise HTTPException(409, tr("Its host answers. Move the application instead."))
            wanted = body.backup or ""
            allowed = [b["id"] for b in options["backups"]] if data_volumes(w) else [""]
            if wanted not in allowed:
                raise HTTPException(
                    409, tr("This backup cannot be used here. Choose one of the backups offered.")
                )
            if body.host not in [h["id"] for h in options["hosts"]]:
                raise HTTPException(409, tr("Choose another host."))
            return await job(
                "",
                target,
                [
                    Step(
                        action="workload.recover",
                        params={"workload": w.id, "backup": wanted, "host": body.host},
                    )
                ],
                s.user,
                reason=tr(
                    "What changed after this backup is missing. If the old host returns, it stops its copy and keeps its data."
                ),
            )
        if body.action == "command":
            return await job(
                "",
                target,
                [
                    Step(
                        action="workload.run_action",
                        params={"workload": w.id, "command": body.command or ""},
                    )
                ],
                s.user,
                reason=tr(
                    "Runs once in its own container with the application's data and network, then it is removed."
                ),
            )
        if body.action == "update" and body.adapter:
            # Only the version the catalog offers, with the images of the offer.
            found, steps = rt.adapter_update(w)
            if found is None or found.version != body.adapter:
                raise HTTPException(409, tr("Choose one of the offered versions."))
            if found.blocked:
                raise HTTPException(409, found.blocked)
            if body.allow_without_trial:
                steps = [untried(step) for step in steps]
            if correctable(w) and [x.action for x in steps] == ["workload.update"]:
                again = await corrected(w, steps[0])
                return await job(
                    corrected_title(w, again), target, again, s.user, reason=not_tried()
                )
            return await job(
                "",
                target,
                steps,
                s.user,
                reason=sentences(
                    [
                        *found.changes,
                        tried_reason(
                            w,
                            tr(
                                "A backup first; the new version must pass on a copy of the data before anything changes. If it fails afterwards, data and version go back."
                            ),
                            body.allow_without_trial,
                        ),
                    ]
                ),
            )
        if body.action == "update":
            # Only versions OpsTend found: a request cannot pick any tag, let alone image.
            offered = {(i["service"], i["candidate"]) for i in versions_of(w)["items"]}
            if not body.images or any(pair not in offered for pair in body.images.items()):
                raise HTTPException(409, tr("Choose one of the offered versions."))
            step = Step(action="workload.update", params={"workload": w.id, "images": body.images})
            return await job(
                "",
                target,
                [untried(step) if body.allow_without_trial else step],
                s.user,
                reason=tried_reason(
                    w,
                    tr(
                        "A backup first; the new version must pass on a copy of the data before anything changes. If it fails afterwards, data and version go back."
                    ),
                    body.allow_without_trial,
                ),
            )
        if body.action == "backup":
            if not data_volumes(w):
                raise HTTPException(409, tr("This application has no data to back up."))
            live = getattr(rt.backend, "backup_ops", None)
            return await job(
                "",
                target,
                [Step(action="workload.backup", params={"workload": w.id, "kind": "manual"})],
                s.user,
                reason=await live().room_preview(w.id) if live else "",
            )
        if body.action == "disk_checked":
            if all(s.node != body.node for s in doubted(rt.store, w)):
                raise HTTPException(409, tr("There is nothing to say here: no fresh repository was refused."))  # fmt: skip
            checked = {"workload": w.id, "node": body.node}
            return await job(
                "", target, [Step(action="workload.disk_checked", params=checked)], s.user
            )
        if body.action == "delete_aside":
            copy_of = aside.entry(rt.store, w.id, body.aside or "")
            if copy_of is None:
                raise HTTPException(404, tr("This copy no longer exists."))
            gone = {"workload": w.id, "aside": body.aside, "host": copy_of["host"]}
            return await job(
                "", target, [Step(action="workload.delete_aside", params=gone)], s.user
            )
        if body.action == "put_back_aside":
            back: dict[str, Any] = {"workload": w.id, "aside": body.aside or ""}
            if aside.entry(rt.store, w.id, back["aside"]) is None:
                raise HTTPException(404, tr("This copy no longer exists."))
            keeps = {"why": ""}
            if ops_of := getattr(rt.backend, "backup_ops", None):
                keeps = {"why": "server"}
                try:
                    with contextlib.suppress(OSError):
                        keeps = await ops_of().keeps_before_put_back(w.id, back["aside"])
                except RuntimeError as exc:
                    raise HTTPException(409, str(exc)) from exc
            back["keep_old"] = not keeps["why"]
            if keeps["why"]:
                back["keep_why"] = keeps
            step = Step(action="workload.put_back_aside", params=back)
            return await job("", target, [step], s.user)
        if body.action == "delete_set_aside":
            if not set_aside.entry(rt.store, w.id, body.node or "", body.aside or ""):
                raise HTTPException(404, tr("These damaged backups no longer exist."))
            kept_aside = {"workload": w.id, "node": body.node, "aside": body.aside}
            return await job(
                "",
                target,
                [Step(action="workload.delete_set_aside", params=kept_aside)],
                s.user,
            )
        if body.action in ("restore", "verify_backup", "delete_backup"):
            record = rt.store.get("backup", body.backup or "")
            if record is None or record.get("workload_id") != w.id:
                raise HTTPException(404, tr("This backup no longer exists."))
            if body.action != "delete_backup" and record.get("state") != "complete":
                raise HTTPException(409, tr("This backup is not complete. Choose another one."))
            params: dict[str, Any] = {"workload": w.id, "backup": record["id"]}
            if body.action == "restore":
                if body.unsaved:
                    params.update({"unsaved": True, PERSON: True})
                lost = await secrets_carry.look(rt, Backup.model_validate(record))
                if lost:
                    params.update(lost, newer=body.newer)
            steps = [Step(action=f"workload.{body.action}", params=params)]
            title = ""
            live = getattr(rt.backend, "backup_ops", None)
            if body.action == "restore" and live:
                # The preview must not promise a copy of data that is not there.
                with contextlib.suppress(RuntimeError, OSError):
                    if await live().data_gone(w.id):
                        params["no_data"] = True
                try:
                    found = await live().way_back(Backup.model_validate(record), body.location)
                except RuntimeError as exc:
                    raise HTTPException(409, str(exc)) from exc
                if body.unsaved and not params.get("no_data"):
                    # Said in the preview, and held to when the job runs.
                    keeps = {"why": "server"}
                    with contextlib.suppress(RuntimeError, OSError):
                        keeps = await live().keeps_old(record["id"])
                    params["keep_old"] = not keeps["why"]
                    if keeps["why"]:
                        params["keep_why"] = keeps
                if found:
                    params["fetched"] = True
                # A step holds its own copy of the parameters: made of the final ones.
                steps = [Step(action="workload.restore", params=params)]
                if found and "snapshot" in found:
                    fetch = {"workload": w.id, **found}
                    steps.insert(0, Step(action="workload.offsite_fetch", params=fetch))
                    place = locations.get(rt.store, found["location"])
                    title = tr(
                        "Restore {name} from {place} (state of {when:%Y-%m-%d %H:%M})",
                        name=w.name,
                        place=place.name if place else found["location"],
                        when=Backup.model_validate(record).created_at,
                    )
            return await job(title, target, steps, s.user)
        if body.action == "deploy":
            if w.state != WorkloadState.FAILED or not w.host_id:
                raise HTTPException(
                    409, tr("Only an application that has failed is deployed again.")
                )
            if deploy_blocked(w):
                raise HTTPException(
                    409,
                    tr(
                        "Deploying could start it on half written data or a second time. "
                        "Follow what the application says."
                    ),
                )
            return await job("", target, await deploy_again(w), s.user)
        if body.action == "test":
            return await job(
                "", target, [Step(action="workload.test", params={"workload": w.id})], s.user
            )
        if body.action == "remove":
            params = {"workload": w.id, "purge": body.purge}
            if body.purge and not body.backups:
                if older := kept.old_nodes(rt):
                    raise HTTPException(
                        409,
                        tr(
                            "Update OpsTend on these nodes first: {names}. An older one would "
                            "delete the backups too.",
                            names=", ".join(older),
                        ),
                    )
                params["backups"] = False
            return await job("", target, [Step(action="workload.remove", params=params)], s.user)
        if body.action == "promote":
            if w.environment != Environment.SANDBOX:
                raise HTTPException(409, tr("Only sandboxes can be taken into operation."))
            if any(not t.get("ok") for t in w.tests):
                raise HTTPException(409, tr("All checks must pass first."))
            used = rt.adapters().get(w.adapter or "")
            if used is not None and used.status not in PRODUCTION_READY:
                raise HTTPException(409, tr("An administrator has to approve the adapter first."))
            prod = promote(w)
            await settle_removal(prod.id)
            original = rt.store.get("workload", prod.id)
            if original and original.get("state") not in ("removed", "draft"):
                raise HTTPException(409, tr("{id} is already in operation.", id=prod.id))
            during_removal(prod.id, original)
            if original:
                previous = Workload.model_validate(original)
                for name in KEPT_FOR_PRODUCTION:
                    setattr(prod, name, getattr(previous, name))
                prod.has_data = previous.has_data
            prod.host_id = w.host_id
            if w.guest:
                prod.host_id = vm_guests.server_host(rt, w.guest)  # it gets a machine there
            if original and previous.guest:
                # Removed with its data kept: its own machine still holds that data.
                prod.guest, prod.runtime = previous.guest, previous.runtime
                prod.host_id = previous.host_id
            await kept.remember(rt.write, rt.store, original)
            await rt.write(
                {
                    "op": "put",
                    "kind": "workload",
                    "id": prod.id,
                    "data": prod.model_dump(mode="json"),
                }
            )
            publish, notes = await entry_service.steps_for(rt.entry_ctx(), prod, s.user)
            # Its machine has taken the address over from the sandbox, fixed or not.
            theirs = str((w.guest or {}).get("address") or "")
            own = traits_of(w.runtime).own_machine and not traits_of(w.runtime).behind_server
            address_stays = (
                [
                    tr(
                        "The application gets a virtual machine of its own and with it another "
                        "address than the sandbox ({address}), by DHCP. Reserve it in your "
                        "router.",
                        address=theirs,
                    )
                ]
                if own and theirs and not prod.address and not prod.guest
                else []
            )
            return await job(
                tr("Take {name} into operation", name=prod.name),
                f"workload/{prod.id}",
                [
                    Step(
                        action="workload.deploy",
                        params={
                            "workload": prod.id,
                            "host": prod.host_id,
                            "from_sandbox": w.id,
                        },
                    ),
                    Step(action="workload.remove", params={"workload": w.id, "purge": True}),
                    *(Step(action="publication.publish", params=p) for p in publish),
                ],
                s.user,
                reason=sentences(
                    [
                        tr("All checks passed in the sandbox."),
                        *(line["text"] for line in isolation_summary(prod)),
                        *address_stays,
                        *notes,
                    ]
                ),
            )
        if body.action == "sandbox":
            sbx = sandbox_from(w, body.hours)
            sandbox_id_free(sbx)
            sbx.host_id = w.host_id
            if w.guest:
                # The application's host is its own machine: the sandbox's is made on the
                # server, unless an earlier sandbox of its own still has one.
                sbx.host_id = vm_guests.server_host(rt, w.guest)
                old = rt.store.get("workload", sbx.id) or {}
                if old.get("guest") and old["guest"].get("host") != w.guest.get("host"):
                    sbx.guest, sbx.host_id = old["guest"], old.get("host_id")
            await rt.write(
                {"op": "put", "kind": "workload", "id": sbx.id, "data": sbx.model_dump(mode="json")}
            )
            return await job(
                tr("Test a copy of {name} in a sandbox", name=w.name),
                f"workload/{sbx.id}",
                [Step(action="workload.deploy", params={"workload": sbx.id, "host": sbx.host_id})],
                s.user,
            )
        raise HTTPException(422, tr("Unknown action"))

    async def discard_with_machine(w: Workload, user: str) -> str | None:
        """Where a failed installation left an unfinished VM, discarding is a job that
        deletes exactly that one, approved by a person. Returns its id, else "". None: the
        server did not answer, so there may be one that nobody knows of."""
        if not traits_of(w.runtime).own_machine or w.guest or not w.host_id:
            return ""
        vmid = await declined.unfinished_machine(rt, w.model_dump(mode="json"), w.host_id)
        if not vmid:
            return None if vmid is None else ""
        found = await declined.machines(rt, w.model_dump(mode="json"), w.host_id) or []
        it = next((m for m in found if m.ref == vmid), None)
        began = rt.store.get("job", it.job) if it and it.job else None
        step = Step(
            action="workload.discard_machine",
            params={
                "workload": w.id, "vmid": vmid, "host": w.host_id,
                "name": vm.guest_name(w), PERSON: True,
                **({"disks": list(it.disks_gb)} if it and it.disks_gb else {}),
                **({"since": it.since} if it and it.since else {}),
                **({"began": str(began.get("title") or "")} if began else {}),
            },
        )  # fmt: skip
        job = Job(title="", category="deploy", target=f"workload/{w.id}", steps=[step],
                  requested_by=user)  # fmt: skip
        try:
            created = await rt.engine.preview(job)
        except JobError as exc:
            raise HTTPException(409, str(exc)) from exc
        created.title = created.steps[0].effect
        await rt.engine._save(created)
        return str(created.id)

    @app.post("/api/workloads/{workload_id}/discard")
    async def discard_draft(workload_id: str, s: Any = Depends(operator)) -> dict[str, Any]:
        """Clear away an application that never started (a draft whose installation failed,
        ran out of time or was taken back), so that its short name is free again. At once,
        without a job: nothing of it exists outside OpsTend. One that a job still waits to
        start is refused: decide that job first."""
        w = get(workload_id)
        if not declined.never_started(w.model_dump(mode="json")):
            raise HTTPException(
                409,
                tr(
                    "Only an application that never started can be discarded. Remove it on its page instead."
                ),
            )
        if declined.waiting_jobs(rt, w.id):
            raise HTTPException(
                409, tr("A job still waits to start {name}. Reject it first.", name=w.name)
            )
        if job := await discard_with_machine(w, s.user):
            return {"workload": w.id, "discarded": False, "job": job}
        await declined.discard(rt, w.id)
        rt.audit.record(s.user, "workload.discard", f"workload/{w.id}")
        said = {"workload": w.id, "discarded": True}
        if job is None:
            said["note"] = tr(
                "Discarded. The server did not answer, so an unfinished virtual machine "
                "named {name} may still be there.",
                name=vm.guest_name(w),
            )
        return said

    @app.put("/api/workloads/{workload_id}/network")
    async def change_network(
        workload_id: str, body: NetworkChange, s: Any = Depends(operator)
    ) -> Any:
        """Change an application's network rules and paths; returns the job that applies them."""
        w = get(workload_id)
        peers = {x.id for x in workloads()}
        for c in body.connections:
            if c.to_workload not in peers or c.to_workload == w.id:
                raise HTTPException(422, tr("Unknown target workload {id}", id=c.to_workload))
        if not w.host_id or w.state in (WorkloadState.DRAFT, WorkloadState.REMOVED):
            raise HTTPException(
                409, tr("Nothing of this application runs: there are no rules to apply.")
            )
        w.network, w.connections = body.network, body.connections
        # Stored by the job, not here: rejected, the old rules stay (#953).
        again: dict[str, Any] = {
            "workload": w.id,
            "host": w.host_id,
            "network": w.network.model_dump(mode="json"),
            "connections": [c.model_dump(mode="json") for c in w.connections],
        }
        # The networks are made anew: what they need through a ufw is named and approved.
        if opens := await host_ufw.needed(rt, w, str(w.host_id)):
            again["opens"] = opens.model_dump()
        return await job(
            tr("Apply the network rules of {name}", name=w.name),
            f"workload/{w.id}",
            [Step(action="workload.network", params=again)],
            s.user,
            reason=sentences(
                filter(
                    None,
                    [
                        *(
                            x["text"]
                            for x in isolation_summary(
                                w,
                                published=published_names().get(w.id),
                                beside=bool(entry_ports.notes(rt.store, w.id)),
                            )
                        ),
                        manager.interruption(w),
                    ],
                )
            ),
        )
