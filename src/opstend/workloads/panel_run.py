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

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from opstend.i18n import tr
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
            log.info("%s of %s did not finish in %s s", action.id, workload_id, TIMEOUT)
            raise Disagreed() from None
        except RuntimeError as exc:
            raise PanelError(
                tr("The application could not be asked: {reason}", reason=str(exc)[:300])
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
