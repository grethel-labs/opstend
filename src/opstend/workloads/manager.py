"""Turn install requests into workloads, previews and executions."""

from __future__ import annotations

import asyncio
import secrets as pysecrets
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import Field

from opstend import i18n
from opstend.adapters.runner import Runner
from opstend.core.models import Host, HostDevice, Model
from opstend.i18n import tr
from opstend.secrets import Vault
from opstend.workloads.catalog import Adapter, SettingType
from opstend.workloads.models import (
    Connection,
    DeviceRequest,
    Egress,
    Environment,
    NetworkPolicy,
    Resources,
    Workload,
    sandbox_from,
)
from opstend.workloads.plan import (
    Command,
    candidates,
    isolation_summary,
    match_devices,
    podman_plan,
    port_clashes,
    removal_plan,
    reservations,
)
from opstend.workloads.ports import Listener


class InstallRequest(Model):
    adapter: str
    id: str
    name: str
    settings: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)  # setting name -> value (write-only)
    resources: Resources | None = None
    devices: list[DeviceRequest] | None = None
    network: NetworkPolicy | None = None
    connections: list[Connection] = Field(default_factory=list)
    environment: Environment = Environment.SANDBOX
    sandbox_hours: int = 4
    host: str | None = None
    address: str | None = None


def build(req: InstallRequest, adapter: Adapter, secret_ids: dict[str, str]) -> Workload:
    w = adapter.instantiate(req.id, req.name, req.settings, secret_ids)
    if req.resources:
        w.resources = req.resources
    if req.devices is not None:
        w.devices = req.devices
    if req.network:
        w.network = req.network
    w.connections = req.connections
    if req.address:
        w.address = Workload.model_validate({**w.model_dump(), "address": req.address}).address
    if req.environment == Environment.SANDBOX:
        w = sandbox_from(w, req.sandbox_hours)
    w.host_id = req.host
    return w


def secret_placeholders(adapter: Adapter) -> dict[str, str]:
    """Stand-in secret ids so a preview can be computed before any value is stored."""
    return {s.name: f"preview-{s.name}" for s in adapter.settings if s.type == SettingType.SECRET}


def not_there(
    w: Workload,
    host: Host | None,
    reasons: list[str],
    others: list[Workload],
    listening: dict[str, list[Listener]] | None = None,
) -> str:
    """Why the application cannot go to the host a person chose, and what to do instead.
    A taken port is solved by another host, by a fixed address of the application's own
    (its ports are then its own) or, when a program holds it on every address, by that
    program using another port or one address only. Adapters fix their ports, so the
    application's own port is not one to change.
    """
    if host is None:
        return tr("There is no host {host}. Choose another host.", host=w.host_id or "–")
    why = ", ".join(reasons)
    clashes = port_clashes(w, host, others, (listening or {}).get(host.id))
    if everywhere := next((c for c in clashes if c.everywhere), None):
        return tr(
            "{host} cannot take {name}: {reasons}. {program} listens on every address of "
            "{host}, so no address of it is free for that port. Choose another host, or let "
            "{program} use another port or one address only, then try again.",
            host=host.name,
            name=w.name,
            reasons=why,
            program=everywhere.name,
        )
    if not w.address and clashes:
        return tr(
            "{host} cannot take {name}: {reasons}. Choose another host, or give {name} a "
            "fixed address in your network: then its ports are its own.",
            host=host.name,
            name=w.name,
            reasons=why,
        )
    return tr(
        "{host} cannot take {name}: {reasons}. Choose another host.",
        host=host.name,
        name=w.name,
        reasons=why,
    )


def nowhere(
    w: Workload,
    ranked: list[Any],
    hosts: list[Host],
    others: list[Workload],
    listening: dict[str, list[Listener]] | None = None,
) -> str:
    """Why no host takes the application: what it needs, what each host lacks and, when a
    taken port is part of it, what a person can do about that."""
    if not ranked:
        return tr("No host is known yet, so there is nowhere to run {name}.", name=w.name)
    said = tr(
        "No host can take {name}, which needs {cpus} CPU and {memory} MB memory. {hosts}",
        name=w.name,
        cpus=w.resources.cpus,
        memory=w.resources.memory_mb,
        hosts="; ".join(f"{c.name}: {', '.join(c.reasons) or '–'}" for c in ranked) + ".",
    )
    clashes = [
        (h, c) for h in hosts for c in port_clashes(w, h, others, (listening or {}).get(h.id))
    ]
    if everywhere := next(((h, c) for h, c in clashes if c.everywhere), None):
        said += " " + tr(
            "{program} listens on every address of {host}: let it use another port or one "
            "address only, and {name} can use that port there.",
            program=everywhere[1].name,
            host=everywhere[0].name,
            name=w.name,
        )
    elif clashes and not w.address:
        said += " " + tr(
            "Give {name} a fixed address in your network: then its ports are its own.",
            name=w.name,
        )
    return said


def preview(
    w: Workload,
    adapter: Adapter,
    hosts: list[Host],
    workloads: list[Workload],
    listening: dict[str, list[Listener]] | None = None,
) -> dict[str, Any]:
    """What installing `w` would do. A host a person chose (`w.host_id`) gets every check a
    host OpsTend picks gets: if it does not fit, there is no host and the problem says why.
    """
    others = [x for x in workloads if x.id != w.id]
    ranked = candidates(
        w, hosts, [], reservations(others), adapter.architectures, others, listening
    )
    problems: list[str] = []
    if w.host_id:
        chosen = next((c for c in ranked if c.host_id == w.host_id), None)
        host = chosen if chosen and chosen.fits else None
        if host is None:
            asked = next((h for h in hosts if h.id == w.host_id), None)
            problems.append(
                not_there(w, asked, chosen.reasons if chosen else [], others, listening)
            )
    else:
        host = next((c for c in ranked if c.fits), None)
        if host is None:
            problems.append(nowhere(w, ranked, hosts, others, listening))
    devices: list[HostDevice] = []
    host_doc = next((h for h in hosts if host and h.id == host.host_id), None)
    if host_doc:
        devices, _missing = match_devices(w.devices, host_doc.devices, w.id)
    plan = podman_plan(w, w.bind(host_doc.address if host_doc else "0.0.0.0"), devices)  # noqa: S104
    return {
        "workload": w.model_dump(mode="json"),
        "candidates": [c.__dict__ for c in ranked],
        "host": host.host_id if host else None,
        "isolation": isolation_summary(w, host_doc.address if host_doc else None),
        "steps": [c.describe for c in plan],
        "problems": problems,
    }


def new_secret_id(workload_id: str, name: str) -> str:
    return f"{workload_id}-{name}-{pysecrets.token_hex(4)}"


def node_reads(held: dict[str, Any], runner: Runner, vault: Vault) -> bool:
    """Whether the node that runs a command reads this secret from OpenBao itself: the
    secret is held there, the command goes to another node, and OpenBao knows the nodes.
    """
    from opstend.secrets import HELD_OUTSIDE

    return (
        held.get("held") == HELD_OUTSIDE
        and getattr(runner, "reads_secrets", False)
        and bool(getattr(vault, "nodes_ready", lambda: False)())
    )


async def _undo(done: list[Command], runner: Runner) -> None:
    for prev in reversed(done):
        if prev.undo:
            data = prev.undo_stdin.encode() if prev.undo_stdin else None
            await runner.run(prev.undo, check=False, input_data=data)


async def _make_room(secret: str, runner: Runner) -> None:
    """Remove a secret of this name that a former deployment left, so it can be created again.

    A secret a running container uses can be removed: Podman gives a container its copy when
    it starts. Not `secret create --replace`: Podman 4.9.3 (Ubuntu 24.04) fails with "no
    secret data with ID" when there is nothing to replace. Only a secret that is there is
    removed, so a first deployment is a plain create.
    """
    found = await runner.run(["podman", "secret", "exists", secret], check=False)
    if found.code == 0:
        await runner.run(["podman", "secret", "rm", secret], check=False)


async def execute(
    plan: list[Command],
    runner: Runner,
    vault: Vault,
    log: Callable[[str], Awaitable[None] | None] | None = None,
) -> list[list[str]]:
    """Run a plan; on failure undo what was done (newest first) and raise."""
    done: list[Command] = []
    for cmd in plan:
        stdin: bytes | None = None
        if cmd.secret:
            await _make_room(cmd.secret, runner)
        store = getattr(vault, "store", None)  # a sandbox's throw-away vault has none
        held = store.get("secret", cmd.stdin_secret) if store and cmd.stdin_secret else None
        if held and node_reads(held, runner, vault):
            if log:
                result = log(cmd.describe)
                if asyncio.iscoroutine(result):
                    await result
            try:
                res = await runner.run_with_secret(cmd.argv, held["path"])  # type: ignore[attr-defined]
            except ConnectionRefusedError:
                # That node cannot reach OpenBao (another site); a refusal is never
                # worked around, only this.
                res = None
            if res is not None:
                if res.code != 0 and cmd.check:
                    await _undo(done, runner)
                    raise RuntimeError(f"{cmd.describe}: {res.stderr.strip()[:300] or res.code}")
                done.append(cmd)
                continue
        if cmd.stdin_secret:
            # In a thread: the secret may be in OpenBao, across the network.
            stdin = (await asyncio.to_thread(vault.reveal, cmd.stdin_secret)).encode()
        elif cmd.stdin_text is not None:
            stdin = cmd.stdin_text.encode()
        if log:
            result = log(cmd.describe)
            if asyncio.iscoroutine(result):
                await result
        res = await runner.run(cmd.argv, check=False, input_data=stdin, timeout=900)
        if res.code != 0 and cmd.check:
            await _undo(done, runner)
            if cmd.argv[:2] == ["podman", "pull"]:
                raise RuntimeError(pull_failure(cmd.argv[-1], res.stderr))
            raise RuntimeError(f"{cmd.describe}: {res.stderr.strip()[:300] or res.code}")
        done.append(cmd)
    return [c.argv for c in done]


def pull_failure(image: str, stderr: str) -> str:
    """Why an image could not be downloaded, in plain words, with podman's own reason."""
    text = stderr.lower()
    name = image.split("@")[0]
    last = next((line for line in reversed(stderr.strip().splitlines()) if line.strip()), "")
    reason = last.strip().removeprefix("Error: ")[-200:] or "–"
    if any(
        word in text
        for word in ("unauthorized", "authentication required", "denied", " 401", " 403")
    ):
        return tr(
            "{image} could not be downloaded: the registry asks for a sign-in ({reason}). The "
            "image is not public, or its name is wrong; nothing was started.",
            image=name,
            reason=reason,
        )
    if "manifest unknown" in text or "not found" in text or "no such" in text:
        return tr(
            "{image} could not be downloaded: the registry does not know this image or this "
            "version ({reason}); nothing was started.",
            image=name,
            reason=reason,
        )
    return tr(
        "{image} could not be downloaded ({reason}). Check that the host can reach the "
        "registry; nothing was started.",
        image=name,
        reason=reason,
    )


async def remove(w: Workload, runner: Runner, purge: bool) -> None:
    for cmd in removal_plan(w, purge):
        data = cmd.stdin_text.encode() if cmd.stdin_text is not None else None
        await runner.run(cmd.argv, check=False, input_data=data)


PROBE_IMAGE = "docker.io/curlimages/curl:8.16.0"


async def smoke_tests(
    w: Workload, runner: Runner, image: str = PROBE_IMAGE
) -> list[dict[str, Any]]:
    """Run the adapter's checks from inside the workload's own network."""
    results = []
    checks = [t for t in w.tests if t.get("service") != "egress"]
    if Egress(w.network.egress) == Egress.ALLOWLIST:
        # Without it the application has no way out, however healthy it looks.
        checks.append(
            i18n.with_text(
                {"service": "egress", "port": 3128, "path": "tcp"},
                "name",
                tr("The outbound proxy answers"),
            )
        )
    for test in checks:
        if test.get("path") == "tcp":
            argv = [
                "podman",
                "run",
                "--rm",
                "--network",
                w.network_name,
                "--cap-drop=ALL",
                image,
                "-sS",
                "--max-time",
                "5",
                "-o",
                "/dev/null",
                "-w",
                "%{http_code}",
                f"telnet://{test['service']}:{test['port']}",
            ]
        else:
            argv = [
                "podman",
                "run",
                "--rm",
                "--network",
                w.network_name,
                "--cap-drop=ALL",
                image,
                "-sS",
                "--max-time",
                "10",
                "-w",
                "\n%{http_code}",
                f"http://{test['service']}:{test['port']}{test.get('path', '/')}",
            ]
        ok, detail = False, ""
        for _attempt in range(12):
            res = await runner.run(argv, check=False, timeout=60)
            body, _, code = res.stdout.rpartition("\n")
            if test.get("path") == "tcp":
                ok = res.code in (0, 28, 49)  # connected; telnet scheme ends with a timeout
            else:
                ok = (
                    code.strip().isdigit()
                    and int(code) in test.get("expect_status", [200])
                    and (not test.get("expect_text") or test["expect_text"] in body)
                )
            if test.get("path") == "tcp":
                # curl has no status for a plain connection and would print 000.
                detail = "" if ok else res.stderr.strip()[:120]
            else:
                detail = code.strip() or res.stderr.strip()[:120]
            if ok:
                break
            await asyncio.sleep(5)
        # Keep the definition next to the result: the checks run again later.
        results.append({**test, "ok": ok, "detail": detail})
    return results


def checks_failed(failed: list[dict[str, Any]]) -> str:
    """What failed, by name and with what each said, for a step's error."""
    parts = [
        f"{t.get('name') or t.get('service')}: {str(t.get('detail') or '').strip()[:160]}".rstrip(
            ": "
        )
        for t in failed
    ]
    return tr("Failed checks: {checks}", checks="; ".join(parts))


def restore_checks(w: Workload, adapters: dict[str, Adapter]) -> None:
    """Workloads saved by earlier versions kept only results; take the checks from the adapter."""
    if all("service" in t for t in w.tests):
        return
    found = adapters.get(w.adapter or "")
    w.tests = [t.model_dump() for t in found.tests] if found else []
