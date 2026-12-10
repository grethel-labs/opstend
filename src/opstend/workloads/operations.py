"""Token-scoped maintenance of an existing application through the shared job engine."""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from opstend.api.auth import Role, Session
from opstend.core.jobs import Context, FunctionAction, Job, JobError, Step
from opstend.core.models import utcnow
from opstend.core.policy import PRESETS, Category, Governor, Verdict
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.workloads import configure, redefine
from opstend.workloads.backups import Backup, data_volumes
from opstend.workloads.catalog import Adapter, SettingType
from opstend.workloads.models import Environment, Workload, WorkloadState
from opstend.workloads.plan import container_names

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "workload.scoped_operation"
PATH = "/api/application-operations"
Operation = Literal["start", "stop", "restart", "backup", "configure"]
SettingValue = str | int | float | bool


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    application: str = Field(min_length=1, max_length=128)
    operation: Operation


class Grant(Target):
    fields: list[str] = Field(default_factory=list, max_length=15)


class Request(Target):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{12,80}$")
    settings: dict[str, SettingValue] = Field(default_factory=dict, max_length=15)


class ApplicationOperations:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.lock = asyncio.Lock()
        rt.registry.register(
            FunctionAction(
                ACTION,
                Category.POWER,
                describe=self.describe,
                execute=self.run,
                check=self.verify,
                facts=self.facts,
            )
        )

    @property
    def full_automation(self) -> bool:
        return self.rt.policy.autonomy == PRESETS["full"]

    def application(self, application: str) -> Workload:
        doc = self.rt.store.get("workload", application)
        workload = Workload.model_validate(doc) if doc else None
        if (
            workload is None
            or workload.environment != Environment.PRODUCTION
            or not workload.host_id
            or not workload.adapter
            or workload.state not in (WorkloadState.RUNNING, WorkloadState.STOPPED)
        ):
            raise JobError(
                tr("Choose an installed production application that is running or stopped.")
            )
        adapter = self.rt.adapters().get(workload.adapter)
        if adapter is None or adapter.provides:
            raise JobError(tr("Scoped maintenance is available for ordinary catalog applications."))
        return workload

    def operating_adapter(self, work: Workload) -> Adapter:
        found = redefine.definition(work, self.rt.adapters().get(work.adapter or ""))
        if found is None:
            raise JobError(tr("Adapter not found"))
        return found

    def setting_scope(self, work: Workload, fields: set[str]) -> Adapter:
        adapter = self.operating_adapter(work)
        eligible = {
            field.name
            for field in adapter.settings
            if configure.editable(field) and field.type != SettingType.SECRET
        }
        if not fields or not fields <= eligible or configure.recomposed(adapter, fields):
            raise JobError(tr("Choose editable settings that do not contain or change secrets."))
        return adapter

    def bind(self, grant: Grant) -> dict[str, Any]:
        work = self.application(grant.application)
        if grant.operation == "configure":
            self.setting_scope(work, set(grant.fields))
        elif grant.fields:
            raise JobError(tr("Setting names only apply to a configuration grant."))
        record = self.rt.store.get("workload", work.id) or {}
        return {
            **grant.model_dump(exclude_defaults=True),
            "host": work.host_id,
            "adapter": work.adapter,
            "instance": record.get("created_at"),
        }

    def granted(self, token: str, application: str, operation: Operation, fields: set[str]) -> bool:
        if not (record := self.rt.store.get("api_token", token)):
            return False
        if record.get("role") != Role.OPERATOR:
            return False
        expires = record.get("expires")
        if expires is not None and time.time() >= expires:
            return False
        owner = self.rt.store.get("user", record["created_by"])
        if not ((owner and owner.get("role") == Role.ADMIN) or (owner is None and self.rt.demo)):
            return False
        try:
            bound = self.bind(
                Grant(application=application, operation=operation, fields=sorted(fields))
            )
        except JobError:
            return False
        bound.pop("fields", None)
        return any(
            {k: v for k, v in grant.items() if k != "fields"} == bound
            and fields <= set(grant.get("fields", []))
            for grant in record.get("application_grants", [])
        )

    def params(self, p: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if p["operation"] == "backup":
            return "workload.backup", {"workload": p["workload"], "kind": "manual"}
        if p["operation"] == "configure":
            work = self.application(p["workload"])
            if work.state != WorkloadState.RUNNING:
                raise JobError(
                    tr("Only a running application can be changed like this. Start it first.")
                )
            settings = p.get("settings", {})
            adapter = self.setting_scope(work, set(settings))
            for field in adapter.settings:
                if field.name not in settings:
                    continue
                value = settings[field.name]
                valid = {
                    SettingType.BOOLEAN: isinstance(value, bool),
                    SettingType.NUMBER: isinstance(value, (int, float))
                    and not isinstance(value, bool),
                    SettingType.STRING: isinstance(value, str) and len(value) <= 512,
                    SettingType.SELECT: isinstance(value, str) and value in field.options,
                }
                if not valid.get(SettingType(field.type), False):
                    raise JobError(
                        tr(
                            "The value of {name} has the wrong type or is outside its options.",
                            name=field.label,
                        )
                    )
            try:
                plain, _ = configure.changed_settings(work, adapter, settings, {})
            except ValueError as exc:
                raise JobError(exc.args[0]) from exc
            if not plain:
                raise JobError(tr("Nothing would change."))
            return "workload.configure", {"workload": work.id, "settings": plain, "secrets": {}}
        return "workload.power", {"workload": p["workload"], "action": p["operation"]}

    def describe(self, p: dict[str, Any]) -> str:
        app = self.application(p["workload"])
        if p["operation"] == "backup" and not data_volumes(app):
            raise JobError(tr("This application has no data to back up."))
        action, params = self.params(p)
        from opstend.actions import descriptions

        return descriptions(self.rt.store)[action][1](params)

    def facts(self, p: dict[str, Any], store: Store) -> Any:
        doc = store.get("workload", p["workload"]) or {}
        return [
            p,
            *[
                doc.get(k)
                for k in (
                    "adapter",
                    "adapter_version",
                    "created_at",
                    "environment",
                    "host_id",
                    "state",
                    "pins",
                    "settings",
                    "services",
                )
            ],
        ]

    def decision(self, category: Category, target: str, exclude: str = "") -> Verdict:
        # Use the replicated start history so failover does not reset this access's budget.
        governor = Governor(self.rt.policy)
        for job in reversed(self.rt.engine.list()):
            if (
                job.id != exclude
                and job.approved_by == "policy"
                and job.target == target
                and job.category == category
                and len(job.steps) == 1
                and job.steps[0].action == ACTION
                and job.steps[0].started_at
            ):
                governor.spend(category, target, job.steps[0].started_at)
        return governor.decide(category, target).verdict

    async def prepare(self, request: Request, session: Session) -> Job:
        token, operation, application = session.api_token_id, request.operation, request.application
        if not self.granted(token, application, operation, set(request.settings)):
            raise PermissionError
        key = f"app-operation:{token}:{request.request_id}"
        target = f"workload/{application}"
        category = Category.BACKUP if operation == "backup" else Category.POWER
        params: dict[str, Any] = {
            "workload": application,
            "operation": operation,
            "request_token": token,
        }
        if request.settings:
            params["settings"] = request.settings
        async with self.lock:
            for previous in self.rt.engine.list():
                if previous.idempotency_key == key:
                    if previous.target != target or previous.steps[0].params != params:
                        raise JobError(
                            tr("This request ID already belongs to a different operation.")
                        )
                    return previous
            verdict = (
                self.decision(category, target) if self.full_automation else Verdict.WAIT_APPROVAL
            )
            automatic = verdict in (Verdict.RUN, Verdict.WAIT_WINDOW)
            if automatic and not self.safety_backup(params):
                automatic = False
            later = (
                self.rt.policy.window.next_open(utcnow())[0]
                if automatic and verdict == Verdict.WAIT_WINDOW
                else None
            )
            job = await self.rt.engine.preview(
                Job(
                    title=self.describe(params),
                    category=category,
                    target=target,
                    requested_by=session.user,
                    idempotency_key=key,
                    not_before=later,
                    steps=[Step(action=ACTION, params=params)],
                ),
                auto_approve=automatic,
            )
        if automatic:
            await self.rt.dispatch()
        return job

    def safety_backup(self, p: dict[str, Any]) -> bool:
        if (
            p["operation"] not in ("stop", "restart")
            or not self.rt.policy.require_backup_before_disruptive
        ):
            return True
        app = self.application(p["workload"])
        volumes = set(data_volumes(app))
        if not volumes:
            return True
        since = utcnow() - timedelta(hours=app.backup.every_hours)
        instance = (self.rt.store.get("workload", app.id) or {}).get("created_at")
        for doc in self.rt.store.list("backup"):
            if doc.get("workload_id") != app.id or doc.get("state") != "complete":
                continue
            backup = Backup.model_validate(doc)
            if (
                backup.created_at >= since
                and backup.host_id == app.host_id
                and volumes <= {volume.volume for volume in backup.volumes}
                and backup.workload.get("created_at") == instance
            ):
                return True
        return False

    async def pending(self, job: Job, p: dict[str, Any]) -> bool:
        if not self.granted(
            p["request_token"], p["workload"], p["operation"], set(p.get("settings", {}))
        ):
            await self.rt.engine.withdraw(
                job.id, tr("The application maintenance grant was revoked or no longer matches.")
            )
            return False
        if not self.rt.engine.preview_matches(job):
            await self.rt.engine.withdraw(
                job.id, tr("The target changed after the preview. Create a new preview.")
            )
            return False
        if job.approved_by != "policy":
            return True
        if not self.full_automation or not self.safety_backup(p):
            await self.rt.engine.ask_again(
                job.id, tr("The automation rules changed: this needs your approval now.")
            )
            return False
        verdict = self.decision(Category(job.category), job.target)
        if verdict == Verdict.RUN:
            return True
        if verdict == Verdict.BLOCKED:
            await self.rt.engine.ask_again(
                job.id, tr("The application maintenance budget was reached.")
            )
        return False

    async def run(self, p: dict[str, Any], ctx: Context) -> dict[str, Any]:
        if not self.granted(
            p["request_token"], p["workload"], p["operation"], set(p.get("settings", {}))
        ):
            raise JobError(
                tr("The application maintenance grant was revoked or no longer matches.")
            )
        if not self.rt.engine.preview_matches(ctx.job):
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        if ctx.job.approved_by == "policy" and (
            not self.full_automation
            or not self.safety_backup(p)
            or self.decision(Category(ctx.job.category), ctx.job.target, exclude=ctx.job.id)
            != Verdict.RUN
        ):
            raise JobError(tr("The automation rules changed: this needs your approval now."))
        action, params = self.params(p)
        return await self.rt.backend.call(action, {**params, "job": ctx.job.id})

    async def verify(self, p: dict[str, Any], _ctx: Context, result: dict[str, Any]) -> bool:
        app = self.application(p["workload"])
        if p["operation"] == "backup":
            record = self.rt.store.get("backup", result.get("backup") or "") or {}
            return record.get("state") == "complete" and record.get("workload_id") == app.id
        if p["operation"] == "configure":
            adapter = self.operating_adapter(app)
            try:
                remaining, _ = configure.changed_settings(app, adapter, p["settings"], {})
            except ValueError:
                return False
            return app.state == WorkloadState.RUNNING and not remaining
        stopping = p["operation"] == "stop"
        if app.state != (WorkloadState.STOPPED if stopping else WorkloadState.RUNNING):
            return False
        if self.rt.demo:
            return True
        runner = self.rt.host_runner(app.host_id or "")
        names = container_names(app)
        if runner is None or not names:
            return False
        for name in names:
            status = await runner.run(
                ["podman", "inspect", "--format", "{{.State.Status}}", name],
                check=False,
                timeout=60,
            )
            want = {"created", "configured", "exited", "stopped"} if stopping else {"running"}
            if status.code != 0 or status.stdout.strip() not in want:
                return False
        return True
