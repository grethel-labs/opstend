"""Passing settings on through an action of the adapter (`apply`, docs/adapters.md).

Software that keeps a setting in its own database reads a variable only at its first
start. For such a setting the adapter names one of its actions; after the health checks
of every start, move, update and change OpsTend runs it in a one-off container beside the
service with `{"value": ...}` as JSON on stdin and reads its envelope like a panel's. The
value never goes on a command line, into a job or a log: what the command prints or says
in failing is cleaned of every secret of the application before it is kept anywhere.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from opstend.i18n import said, tr
from opstend.logtext import one_line
from opstend.workloads import panel_run, redefine
from opstend.workloads.backends import Unsupported, backend_for
from opstend.workloads.catalog import Adapter, Setting, SettingType
from opstend.workloads.models import Workload

if TYPE_CHECKING:
    from opstend.adapters.runner import Runner

log = logging.getLogger("opstend.apply")

TIMEOUT = panel_run.TIMEOUT


async def _run(
    backend: Any, w: Workload, found: Any, command: list[str], stdin: bytes, runner: Runner
) -> Any:
    """The command in a one-off container beside the service; in a Proxmox container,
    inside the running one (the host agent runs only programs the adapter names)."""
    try:
        name = f"{w.id}-apply-{uuid.uuid4().hex[:8]}"
        argv = backend.one_off_args(w, found, command, name, stdin=True, timeout=TIMEOUT)
    except Unsupported:
        inside = getattr(backend, "run_one_off", None)
        if inside is None:
            raise
        return await inside(runner, w.container(found.name), command, stdin=stdin, timeout=TIMEOUT)
    try:
        return await runner.run(argv, check=False, timeout=TIMEOUT + 15, input_data=stdin)
    finally:
        await backend.discard(runner, [name], force=True)


class ApplyFailed(RuntimeError):
    """An action that passes a setting on failed; the message is cleaned of secrets."""


def wanted(adapter: Adapter | None, names: Iterable[str] | None = None) -> list[Setting]:
    """The settings passed on through an action; of `names` only, when given."""
    if adapter is None:
        return []
    only = set(names) if names is not None else None
    return [s for s in adapter.settings if s.apply is not None and (only is None or s.name in only)]


def _held(w: Workload, setting: Setting) -> str | None:
    names = [t.env for t in setting.targets()] or [setting.name]
    return next((w.secrets[n] for n in names if n in w.secrets), None)


async def apply_all(
    w: Workload, runner: Runner, vault: Any, names: Iterable[str] | None = None
) -> list[str]:
    """Run the action of every setting of `w` that says `apply` (of `names` only, when
    given) and has a value. Returns the names passed on; raises `ApplyFailed`."""
    adapter = redefine.stored(w)
    settings = wanted(adapter, names)
    if not settings or adapter is None:
        return []
    hidden = [await asyncio.to_thread(vault.reveal, sid) for sid in sorted(set(w.secrets.values()))]
    done = []
    for setting in settings:
        if setting.type == SettingType.SECRET:
            held = _held(w, setting)
            if held is None:
                continue
            value: Any = await asyncio.to_thread(vault.reveal, held)
        elif setting.name in w.settings:
            value = w.settings[setting.name]
        else:
            continue
        await _one(w, adapter, setting, value, runner, hidden)
        done.append(setting.name)
    return done


def _clean(text: str, hidden: list[str]) -> str:
    for value in hidden:
        if value:
            text = text.replace(value, "[secret]")
    return text


async def _one(
    w: Workload, adapter: Adapter, setting: Setting, value: Any, runner: Runner, hidden: list[str]
) -> None:
    action = next(a for a in adapter.actions if setting.apply and a.id == setting.apply.action)
    found = next((s for s in w.services if s.name == action.service), None)
    if found is None:
        raise ApplyFailed(tr("The application has no service {service}.", service=action.service))
    stdin = json.dumps({"value": value}).encode()
    backend = backend_for(w)
    try:
        result = await _run(backend, w, found, action.command, stdin, runner)
    except Unsupported as exc:
        raise ApplyFailed(said(exc)) from None
    try:
        panel_run.read(result.code, result.stdout)
    except panel_run.PanelError as exc:
        log.info("passing %s on to %s failed", setting.name, one_line(w.name))
        raise ApplyFailed(
            tr(
                "{setting} could not be passed on to the application: {reason}",
                setting=setting.label,
                reason=_clean(exc.message, [*hidden, str(value)])[:600],
            )
        ) from None
