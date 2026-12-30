"""Run a draft once, in a sandbox on a real host, and report exactly what happened.

The trial is stricter than any installation: no port is opened to any network, there
is no internet access, no device and no path to other applications, and every secret
is a throwaway value made up for this run. Whatever happens, everything is removed.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets as pysecrets
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from opstend import i18n
from opstend.adapters.runner import Runner
from opstend.deploy.spec import Exposure
from opstend.i18n import I18nStr, tr, trn
from opstend.workloads import manager, uses
from opstend.workloads.backends import backend_for, publishes_on_host
from opstend.workloads.catalog import Adapter, SettingType, secret_values
from opstend.workloads.models import Egress, Environment, NetworkPolicy, Workload
from opstend.workloads.plan import container_names, podman_plan

SETTLE_SECONDS = 20.0
# What a failed trial keeps of each container's log: enough to see why it stopped.
LOG_LINES = 200
LOG_CHARS = 20000
# What of each log goes to the model that writes an adapter.
REPORT_CHARS = 3000
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


@dataclass
class Outcome:
    ok: bool = False
    error: str = ""
    checks: list[dict[str, Any]] = field(default_factory=list)
    containers: list[dict[str, Any]] = field(default_factory=list)
    logs: dict[str, str] = field(default_factory=dict)
    # A restore test (`workloads.backups.try_out`): the backup's data volumes it was filled
    # with ({"volume", "files", "bytes"}), the volumes with downloads copied from the
    # application, and those that were not ({"volume", "bytes", "reason"}). With any of
    # the last the application was not started: `ok` then says only that the data came back.
    restored: list[dict[str, Any]] = field(default_factory=list)
    staged: list[str] = field(default_factory=list)
    not_staged: list[dict[str, Any]] = field(default_factory=list)
    # The services whose container stopped or restarted, in start order.
    failing: list[str] = field(default_factory=list)
    # The backup could not be fetched, because the connection between two nodes broke off
    # and stayed away (`workloads.copying`): the copy never ran, and `error` says nothing
    # about it.
    interrupted: bool = False
    # A sealed copy of Proxmox containers that could not be made, or did not pass only
    # without the internet: why. No verdict on the application.
    impossible: str = ""
    # Of those: why a copy without a way out did not pass, of an application that uses one.
    offline: str = ""
    # Of those: the copy could not be made at all, so nothing was run.
    unmade: bool = False
    # Volumes of downloads a sealed copy started empty, by the adapter's names.
    emptied: list[str] = field(default_factory=list)
    # What `Inspect` found while the copy ran (the probes of a review).
    inspected: Any = None


# Looks at a copy while it runs, before it is removed: (the copy, its host's runner).
Inspect = Callable[[Workload, Runner], Awaitable[Any]]


class _Throwaway:
    """Secrets of one trial. They are never stored anywhere."""

    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def reveal(self, secret_id: str) -> str:
        return self.values[secret_id]


def same_way_out(production: NetworkPolicy) -> NetworkPolicy:
    """What a copy of an application in operation may reach: the same way out as the
    application (its allowlist through its own outbound proxy, or the internet), never
    more, and never the local network.
    """
    egress = Egress(production.egress)
    return NetworkPolicy(
        egress=egress,
        egress_hosts=list(production.egress_hosts) if egress == Egress.ALLOWLIST else [],
        lan=False,
    )


def seal(w: Workload, way_out: NetworkPolicy | None = None) -> Workload:
    """A sandbox that nothing can reach. It reaches nothing, unless it is a copy of an
    application in operation: then `way_out` is that application's network policy, and
    the copy gets the same way out (`same_way_out`), never the local network, the host
    or other applications.
    """
    w = uses.strip(w)  # no key and no way to a service: a copy gets throwaway secrets only
    w.environment = Environment.SANDBOX
    w.expires_at = datetime.now(UTC) + timedelta(hours=2)
    w.sandbox_hours = 2  # counted again from its start
    w.devices = []
    w.connections = []
    w.address = None
    w.network = same_way_out(way_out) if way_out else NetworkPolicy(egress=Egress.NONE)
    for service in w.services:
        for port in service.ports:
            port.exposure = Exposure.INTERNAL
            port.hostname = None
        for env in service.env:
            # The software's own trial mode, as its adapter says (an AI engine loads
            # no model then: never a second large model beside the one in operation).
            if env.trial is not None:
                env.value = env.trial
    return Workload.model_validate(w.model_dump())


def trial_workload(adapter: Adapter, trial_id: str) -> tuple[Workload, dict[str, str]]:
    """The sandbox workload for a draft, and its throwaway secrets by id."""
    # What only a person could know is replaced by a random value for the trial.
    stand_ins = {
        s.name: pysecrets.token_hex(24)
        for s in adapter.settings
        if s.type == SettingType.SECRET and s.required and not (s.generate or s.template)
    }
    values = secret_values(adapter, {}, stand_ins)
    ids = {name: f"trial-{trial_id}-{name}" for name in values}
    w = adapter.instantiate(trial_id, f"{adapter.name} (trial)", {}, ids)
    return seal(w), {ids[n]: v for n, v in values.items()}


def _own_runtime(w: Workload) -> tuple[Any, set[str]]:
    """The runtime of an application in guests of its own and the names it answers for.
    What else belongs to the application (the forwarders of its ports) is Podman's."""
    backend = backend_for(w)
    # A virtual machine runs Podman itself and is asked like a server.
    return backend, set() if publishes_on_host(w) else set(backend.units(w))


async def _states(w: Workload, runner: Runner) -> list[dict[str, Any]]:
    out = []
    backend, guests = _own_runtime(w)
    found = await backend.states(runner, sorted(guests), timeout=60) if guests else {}
    limits = {w.container(s.name): s.memory_mb for s in w.services}
    for name in container_names(w):
        known = {"service": name.removeprefix(f"{w.id}-"), "memory_mb": limits.get(name)}
        if name in guests:
            unit = found.get(name)
            out.append(
                {
                    **known,
                    "name": name,
                    "status": unit.status if unit else "missing",
                    "exit": unit.exit_code if unit else None,
                    "restarts": unit.restarts if unit else 0,
                    "oom": bool(unit and unit.out_of_memory),
                }
            )
            continue
        result = await runner.run(
            [
                "podman",
                "inspect",
                "--format",
                "{{.State.Status}}|{{.State.ExitCode}}|{{.RestartCount}}|{{.State.OOMKilled}}",
                name,
            ],
            check=False,
            timeout=60,
        )
        parts = result.stdout.strip().split("|")
        if result.code != 0 or len(parts) != 4:
            out.append(
                {"name": name, "status": "missing", "exit": 0, "restarts": 0, "oom": False, **known}
            )
            continue
        out.append(
            {
                **known,
                "name": name,
                "status": parts[0],
                "exit": int(parts[1] or 0),
                "restarts": int(parts[2] or 0),
                "oom": parts[3] == "true",
            }
        )
    return out


async def _logs(w: Workload, runner: Runner, secrets: list[str]) -> dict[str, str]:
    out = {}
    backend, guests = _own_runtime(w)
    for name in container_names(w):
        if name in guests:
            code, printed = 0, await backend.log_tail(runner, name, LOG_LINES)
        else:
            result = await runner.run(
                ["podman", "logs", "--tail", str(LOG_LINES), name], check=False, timeout=60
            )
            code, printed = result.code, f"{result.stdout}\n{result.stderr}"
        text = _ANSI.sub("", printed).strip()
        for value in secrets:
            text = text.replace(value, "[secret]")
        if code == 0 and text:
            out[name.removeprefix(f"{w.id}-")] = text[-LOG_CHARS:]
    return out


def _unstable(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> list[str]:
    earlier = {c["name"]: c for c in before}
    return [
        c["name"]
        for c in after
        if c["status"] != "running" or c["restarts"] > earlier.get(c["name"], c)["restarts"]
    ]


async def observe(
    w: Workload,
    runner: Runner,
    hidden: list[str],
    settle: float = SETTLE_SECONDS,
    *,
    bind: str | None = None,
) -> Outcome:
    """Check running containers, wait, and check again. `hidden` values never leave in logs.
    `bind`: the host's address, after containers or machines were replaced or started
    again. Where the ports are passed on by forwarders, those are made first: they are
    watched with the rest."""
    outcome = Outcome()
    if bind is not None and not publishes_on_host(w):
        await manager.forward_ports(w, runner, w.bind(bind))
    outcome.checks = await manager.smoke_tests(w, runner, hidden=hidden)
    passed = all(c["ok"] for c in outcome.checks)
    before = await _states(w, runner)
    if passed:
        # It has to stay up, not merely answer once.
        await asyncio.sleep(settle)
    after = await _states(w, runner)
    outcome.containers = after
    failing = _unstable(before, after)
    if passed and not failing:
        outcome.checks = await manager.smoke_tests(w, runner, hidden=hidden)
        passed = all(c["ok"] for c in outcome.checks)
    outcome.ok = passed and not failing
    outcome.failing = [n.removeprefix(f"{w.id}-") for n in failing]
    if failing:
        outcome.error = tr(
            "Not stable: {containers} stopped or restarted.",
            containers=", ".join(n.removeprefix(f"{w.id}-") for n in failing),
        )
    elif not passed:
        outcome.error = trn(
            "{count} check failed",
            "{count} checks failed",
            count=sum(not c["ok"] for c in outcome.checks),
        )
    outcome.logs = await _logs(w, runner, hidden)
    return outcome


async def failed(w: Workload, runner: Runner, hidden: list[str], error: str) -> Outcome:
    """What there is to report when the sandbox did not even start."""
    # Our own text keeps its template (see i18n.said); any other is cut short.
    outcome = Outcome(error=error if isinstance(error, I18nStr) else error[:1500])
    outcome.containers = await _states(w, runner)
    outcome.failing = [
        c["service"]
        for c in outcome.containers
        if c["status"] in ("exited", "stopped", "dead") or c["restarts"] or c["oom"]
    ]
    outcome.logs = await _logs(w, runner, hidden)
    return outcome


def attachment(outcome: Outcome) -> dict[str, Any]:
    """What a job keeps of a sandbox that did not work: the state, exit code and memory
    flag of every container that stopped or restarted, the last lines of its log, and
    the cause in plain words (`builder.causes`). Secrets are hidden in the logs already.
    """
    from opstend.builder import causes

    def entry(c: dict[str, Any]) -> dict[str, Any]:
        return {
            "service": c["service"],
            "status": c["status"],
            **({"exit": c["exit"]} if c["exit"] is not None else {}),
            "restarts": c["restarts"],
            "oom": c["oom"],
            "memory_mb": c.get("memory_mb"),
            "log": outcome.logs.get(c["service"], ""),
        }

    cause = causes.classify(outcome)
    shown = set(outcome.failing)
    if cause is not None and cause.kind == causes.Kind.HOST_REFUSED:
        shown.add("egress")  # what the way out refused is in its log
    out: dict[str, Any] = {
        "containers": [entry(c) for c in outcome.containers if c["service"] in shown or c["oom"]]
    }
    if cause is not None:
        out["cause"] = cause.as_dict()
    return out


async def discard(w: Workload, runner: Runner) -> None:
    """Remove a sandbox and its data, also while being cancelled."""
    with contextlib.suppress(Exception):
        await asyncio.shield(manager.remove(w, runner, purge=True))


async def run(
    w: Workload,
    secrets: dict[str, str],
    runner: Runner,
    settle: float = SETTLE_SECONDS,
    dns: Sequence[str] = (),
) -> Outcome:
    """Deploy, check, wait, check again. Removes everything afterwards. `dns`: the
    servers the trial's networks ask for other names (`directory_resolver.container_dns`)."""
    hidden = list(secrets.values())
    try:
        plan = podman_plan(w, "127.0.0.1", [], dns=dns)
        try:
            await manager.execute(plan, runner, _Throwaway(secrets))  # type: ignore[arg-type]
        except Exception as exc:
            return await failed(w, runner, hidden, i18n.said(exc))
        return await observe(w, runner, hidden, settle)
    finally:
        # Also when the build is cancelled: nothing of a trial stays behind.
        await discard(w, runner)


def report(outcome: Outcome) -> str:
    """The sandbox result as text for the model."""
    lines = [f"passed: {'yes' if outcome.ok else 'no'}"]
    if outcome.error:
        lines.append(f"error: {outcome.error}")
    for check in outcome.checks:
        lines.append(
            f"check {check.get('service')}:{check.get('port')} {check.get('path')}: "
            f"{'ok' if check.get('ok') else 'failed'} (answer: {check.get('detail') or 'none'})"
        )
    for c in outcome.containers:
        extra = " killed: out of memory" if c["oom"] else ""
        lines.append(
            f"container {c['name']}: {c['status']}, "
            f"exit code {'not known' if c['exit'] is None else c['exit']}, "
            f"restarts {c['restarts']}{extra}"
        )
    for name, text in outcome.logs.items():
        lines.append(f"--- last log lines of {name} ---\n{text[-REPORT_CHARS:]}")
    return "\n".join(lines)
