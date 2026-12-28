"""Running the commands of a panel (panel v1, see `opstend.workloads.panel`).

A command runs in a one-off container beside the service (as every adapter action does),
gets its input as JSON on stdin and prints one JSON document, the envelope:

    {"format": 1, "data": <any JSON>}          success
    {"format": 1, "effect": "<one sentence>"}  preview (OPSTEND_PREVIEW=1)
    {"format": 1, "error": "<text>"}           failure (an exit code other than 0 fails too)

at most 1 MiB within 60 seconds. Anything else is a service that did not answer as agreed.
Read actions run directly for viewers; changing actions are jobs (`PanelAction`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend import i18n
from opstend.i18n import tr
from opstend.logtext import one_line
from opstend.workloads.models import WorkloadState

if TYPE_CHECKING:
    from opstend.runtime import Runtime
    from opstend.workloads.catalog import Adapter, ControlAction

log = logging.getLogger("opstend.panel")

MAX_OUTPUT = 1024 * 1024
TIMEOUT = 60
MAX_INPUT = 64 * 1024
PREVIEW_ENV = "OPSTEND_PREVIEW"


class PanelError(Exception):
    """Something a person is told, with the HTTP status the API answers with."""

    status = 409

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFound(PanelError):
    status = 404


class Invalid(PanelError):
    status = 422


class Refused(PanelError):
    status = 403


class Disagreed(PanelError):
    """The service printed something other than the envelope, too much, or too late."""

    status = 502

    def __init__(self) -> None:
        super().__init__(tr("The service did not answer as agreed."))


class Failed(PanelError):
    """The service said that it failed, in its own words."""

    status = 502


@dataclass
class Envelope:
    data: Any = None
    effect: str = ""


def adapter_with_panel(rt: Runtime, workload_id: str) -> Adapter:
    """The adapter the application runs, if it has a panel."""
    from opstend.actions import running_adapter

    if rt.store.get("workload", workload_id) is None:
        raise NotFound(tr("Application not found"))
    adapter = running_adapter(rt.store, workload_id)
    if adapter is None or adapter.panel is None:
        raise NotFound(tr("This application has no pages of its own."))
    return adapter


def pages_of(rt: Runtime, workload_id: str, lang: str) -> list[dict[str, str]]:
    """The pages an application brings (id and title), for lists; none when it has none."""
    from opstend.workloads import panel

    # Most applications have none: tell that from the stored definition, without reading
    # the adapter (lists of a large fleet name many applications).
    doc = rt.store.get("workload", workload_id) or {}
    kept = doc.get("definition") or {}
    if kept and not kept.get("panel"):
        return []
    if not kept:
        drafted = rt.store.get("adapter", str(doc.get("adapter")))
        builtin = rt.catalog.get(str(doc.get("adapter")))
        if not (drafted or {}).get("panel") and (builtin is None or builtin.panel is None):
            return []
    try:
        adapter = adapter_with_panel(rt, workload_id)
    except PanelError:
        return []
    return [{"id": p["id"], "title": p["title"]} for p in panel.view(adapter, lang)["pages"]]


def action_of(rt: Runtime, workload_id: str, action_id: str) -> ControlAction:
    """An action the application's panel uses. Others (such as the actions that make keys
    for other applications) never run through a panel."""
    from opstend.workloads import panel

    adapter = adapter_with_panel(rt, workload_id)
    used = panel.view(adapter, "en")["actions"]
    found = next((a for a in adapter.actions if a.id == action_id), None)
    if found is None or action_id not in used:
        raise NotFound(tr("This application has no such command."))
    return found


def check_input(action: ControlAction, given: dict[str, Any] | None) -> dict[str, Any]:
    """The input, checked against the action's schema before anything runs."""
    import jsonschema

    given = given or {}
    if action.input is None:
        if given:
            raise Invalid(tr("This action takes no input."))
        return {}
    if len(json.dumps(given)) > MAX_INPUT:
        raise Invalid(tr("The input is too large."))
    validator = jsonschema.Draft202012Validator(
        action.input, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER
    )
    error = jsonschema.exceptions.best_match(validator.iter_errors(given))
    if error is not None:
        where = "/".join(str(p) for p in error.absolute_path)
        raise Invalid(
            tr(
                "The input is not valid ({field}): {reason}",
                field=where or "–",
                reason=error.message,
            )
        )
    return given


async def run(
    rt: Runtime,
    workload_id: str,
    action: ControlAction,
    given: dict[str, Any] | None,
    preview: bool = False,
) -> Envelope:
    """Run one command of the panel and read its envelope."""
    from opstend.actions import LiveBackend

    checked = check_input(action, given)
    doc = rt.store.get("workload", workload_id) or {}
    if doc.get("state") != WorkloadState.RUNNING:
        raise PanelError(tr("{name} is not running now.", name=doc.get("name", workload_id)))
    stdin = json.dumps(checked).encode()
    if not isinstance(rt.backend, LiveBackend):
        from opstend.demo import panel as demo

        code, out = 0, demo.answer(rt.store, action.id, checked, preview)
    else:
        env = {PREVIEW_ENV: "1"} if preview else {}
        try:
            code, out = await rt.backend.backup_ops().exchange(
                workload_id, action.command, action.service, stdin, env, TIMEOUT
            )
        except TimeoutError:
            log.info(
                "a panel command of %s did not finish in %s s", one_line(doc.get("name")), TIMEOUT
            )
            raise Disagreed() from None
        except RuntimeError as exc:
            raise PanelError(
                tr("The application could not be asked: {reason}", reason=i18n.said(exc, 300))
            ) from None
    return read(code, out, preview)


def read(code: int, out: str, preview: bool = False) -> Envelope:
    """The envelope a command printed (see the module's description)."""
    if len(out.encode()) > MAX_OUTPUT:
        raise Disagreed()
    try:
        doc = json.loads(out)
    except ValueError:
        raise Disagreed() from None
    if not isinstance(doc, dict) or doc.get("format") != 1:
        raise Disagreed()
    if "error" in doc:
        said = doc["error"]
        if not isinstance(said, str) or not said.strip():
            raise Disagreed()
        raise Failed(" ".join(said.split())[:600])
    if code != 0:
        raise Failed(tr("The service's command failed with code {code}.", code=code))
    if preview:
        effect = doc.get("effect")
        if not isinstance(effect, str) or not effect.strip():
            raise Disagreed()
        return Envelope(effect=" ".join(effect.split())[:300])
    if "data" not in doc:
        raise Disagreed()
    return Envelope(data=doc["data"])


# -- changing actions -----------------------------------------------------------------------

ACTION = "panel.action"
# Where the values of a result marked secret wait to be shown once (kind "secret").
RESULT = "panel-result-{job}"
MAX_KEPT = 64 * 1024  # what a job keeps of a result; the rest is the service's to show
KEEP_UNSEEN = timedelta(days=1)


def admin_only(step: Any) -> bool:
    """Whether only administrators may approve this step of a panel."""
    return bool(step.action == ACTION and step.params.get("role") == "admin")


def _digest(given: Any) -> str:
    return hashlib.sha256(json.dumps(given, sort_keys=True).encode()).hexdigest()


class PanelAction:
    """A changing action of a panel, as a job: the service's preview, a person's approval
    by the role the adapter names, the command, and its result. Values marked secret are
    kept sealed until shown once; neither the job nor the audit trail holds them."""

    name = ACTION
    category = "deploy"
    reversible = False  # the service has no way back; its next action is the way back

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def _action(self, params: dict[str, Any]) -> ControlAction:
        from opstend.core.jobs import JobError

        try:
            found = action_of(self.rt, params["workload"], params["action"])
        except PanelError as exc:
            raise JobError(exc.message) from None
        if found.read or found.role != params.get("role"):
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        return found

    def fingerprint(self, params: dict[str, Any], store: Any) -> Any:
        """What was approved: this command of this version of the adapter, with exactly
        this input, while the application runs as it did."""
        from opstend.actions import running_adapter

        adapter = running_adapter(store, params["workload"])
        found = next((a for a in getattr(adapter, "actions", []) if a.id == params["action"]), None)
        doc = store.get("workload", params["workload"]) or {}
        return [
            params["workload"],
            params["action"],
            _digest(params.get("input")),
            getattr(adapter, "version", None),
            found.model_dump(mode="json") if found else None,
            doc.get("state"),
            doc.get("host_id"),
        ]

    async def preview(self, params: dict[str, Any], ctx: Any) -> str:
        from opstend.core.jobs import JobError

        found = self._action(params)
        name = (self.rt.store.get("workload", params["workload"]) or {}).get("name")
        if not found.preview:
            return tr("{workload}: {action}", workload=name, action=found.label)
        try:
            said = await run(self.rt, params["workload"], found, params.get("input"), True)
        except PanelError as exc:
            raise JobError(exc.message) from None
        return tr("{workload}: {effect}", workload=name, effect=said.effect)

    async def run(self, params: dict[str, Any], ctx: Any) -> dict[str, Any]:
        from opstend.core.jobs import JobError

        found = self._action(params)
        try:
            said = await run(self.rt, params["workload"], found, params.get("input"))
        except PanelError as exc:
            raise JobError(exc.message) from None
        await _people_may_have_changed(self.rt, params["workload"], ctx.job.id)
        data = said.data
        hidden = [k for k in found.secret if isinstance(data, dict) and k in data]
        out: dict[str, Any] = {"secret": hidden}
        if hidden:
            kept = {k: data[k] for k in hidden}
            data = {k: v for k, v in data.items() if k not in hidden}
            try:
                await self._keep(ctx.job.id, params["workload"], kept)
            except Exception as exc:  # the change is made; only its one-time values are lost
                log.warning("one-time values of job %s could not be kept: %s", ctx.job.id, exc)
                out["secret"] = []
                out["note"] = tr(
                    "The service made values to be shown once, and OpsTend could not keep "
                    "them for you: {reason}",
                    reason=i18n.said(exc, 200),
                )
        if len(json.dumps(data)) > MAX_KEPT:
            data = None
        out["data"] = data
        return out

    async def _keep(self, job_id: str, workload: str, values: dict[str, Any]) -> None:
        sid = RESULT.format(job=job_id)
        doc = await asyncio.to_thread(
            self.rt.vault.seal, sid, json.dumps(values), "Panel: shown once", f"panel/{workload}"
        )
        await self.rt.write({"op": "put", "kind": "secret", "id": sid, "data": doc})
        await forget_unseen(self.rt)

    async def verify(self, params: dict[str, Any], ctx: Any, result: dict[str, Any]) -> bool:
        return True  # the command's own answer is its readback

    async def rollback(self, params: dict[str, Any], ctx: Any, result: dict[str, Any]) -> None:
        return None


async def _people_may_have_changed(rt: Runtime, workload_id: str, job_id: str) -> None:
    """An application that manages people in the Directory changed something: the owners
    of AI keys are checked at once and the sign-in reads the Directory, not only at
    their next regular times."""
    from opstend import ai_keys
    from opstend.identity import sync

    doc = rt.store.get("workload", workload_id) or {}
    if any(u.get("slot") == "directory" for u in doc.get("uses") or []):
        try:
            await ai_keys.request_check(rt)
        except Exception:  # the regular check follows within minutes
            log.warning("could not ask for a check of AI key owners", exc_info=True)
        # The sign-in uses the Directory too, but its own actions change nothing there.
        if workload_id not in sync.identity_apps(rt):
            try:
                await sync.request(rt, job_id)
            except Exception:  # its own next sync follows
                log.warning("could not ask the sign-in to read the Directory", exc_info=True)


async def forget_unseen(rt: Runtime, now: datetime | None = None) -> None:
    """One-time values nobody fetched within a day are deleted: they were meant to be
    seen right after the job, never to be kept."""
    now = now or datetime.now(UTC)
    for doc in rt.store.list("secret"):
        if not str(doc.get("id", "")).startswith(RESULT.format(job="")):
            continue
        try:
            made = datetime.fromisoformat(str(doc.get("updated_at")))
        except ValueError:
            made = now - KEEP_UNSEEN
        if now - made >= KEEP_UNSEEN:
            try:
                await asyncio.to_thread(rt.vault.discard, doc["id"])
                await rt.write({"op": "delete", "kind": "secret", "id": doc["id"]})
            except Exception as exc:  # tried again after the next panel action
                log.warning("an unseen one-time value could not be deleted yet: %s", exc)


async def show_once(rt: Runtime, job_id: str) -> dict[str, Any]:
    """The values of a result marked secret; afterwards OpsTend has no copy."""
    sid = RESULT.format(job=job_id)
    try:
        values = json.loads(await asyncio.to_thread(rt.vault.reveal, sid))
    except KeyError:
        raise NotFound(
            tr("This result was shown already, or it had nothing to show once.")
        ) from None
    await asyncio.to_thread(rt.vault.discard, sid)
    await rt.write({"op": "delete", "kind": "secret", "id": sid})
    return dict(values)
