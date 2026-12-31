"""Turn install requests into workloads, previews and executions."""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import json
import logging
import re
import secrets as pysecrets
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from pydantic import Field

from opstend import i18n
from opstend.adapters.runner import CommandError, Result, Runner
from opstend.core import inflight, journal
from opstend.core.models import Host, HostDevice, Model
from opstend.i18n import tr
from opstend.logtext import one_line
from opstend.secrets import Vault
from opstend.workloads import (
    clone_address,
    first_setup,
    guest_forward,
    hashed,
    hostprep,
    ingress,
    kept,
    prep_diagnostics,
    pulling,
    volume_owner,
)
from opstend.workloads.backends import (
    Can,
    backend_for,
    known,
    publishes_on_host,
    takes,
    why_not,
)
from opstend.workloads.backends import podman as podman_backend
from opstend.workloads.catalog import Adapter, SettingType
from opstend.workloads.models import (
    Connection,
    DeviceRequest,
    Environment,
    NetworkPolicy,
    Resources,
    Workload,
    WorkloadState,
    sandbox_from,
)
from opstend.workloads.plan import (
    CHECK_SECONDS,
    CPU_SHARE,
    MEMORY_SHARE,
    OPSTEND,
    Command,
    Reserved,
    candidates,
    chosen_of,
    cpu_need,
    forwarder_command,
    holds_room,
    host_ports_on,
    isolation_summary,
    match_devices,
    memory_committed,
    port_clashes,
    port_conflicts,
    reservations,
)
from opstend.workloads.ports import EVERY_ADDRESS, Listener, read_listeners

log = logging.getLogger(__name__)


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
    # Of a VM's fixed address; none: the gateway of its server.
    gateway: str = Field(default="", max_length=15)
    assessment: str | None = Field(default=None, pattern=r"^[a-f0-9]{12}$")
    # The new version of an approved adapter that waits for approval (sandbox only).
    pending: bool = False
    # Per service of a subscription: "household", "person:<name>" or "typed" (the value
    # is typed under `secrets` or `settings`). See `workloads.subscribed`.
    subscriptions: dict[str, str] = Field(default_factory=dict)
    # What runs its units: a name of `backends.RUNTIMES`. Empty: the one offered first on the
    # host (Proxmox containers on a Proxmox host that offers them, else Podman).
    runtime: str | None = Field(default=None, max_length=32)
    # A virtual machine of this name that no record points at, to be taken up with its data:
    # only a person names it (`workloads.lost`).
    machine: str | None = Field(default=None, max_length=64)


def as_declared(asked: list[DeviceRequest], declared: list[DeviceRequest]) -> list[DeviceRequest]:
    """The devices a person approved. A request that names only the kind (the app sends
    what was ticked) takes the maker, interface and part the adapter gave that kind."""
    out: list[DeviceRequest] = []
    for want in asked:
        known = [d for d in declared if d.kind == want.kind]
        if not known or want.vendor or want.api or want.service:
            out.append(want)
            continue
        out += [
            d.model_copy(
                update={"selector": want.selector or d.selector, "optional": want.optional}
            )
            for d in known
        ]
    return out


def build(req: InstallRequest, adapter: Adapter, secret_ids: dict[str, str]) -> Workload:
    w = adapter.instantiate(req.id, req.name, req.settings, secret_ids)
    if req.resources:
        w.resources = req.resources
    if req.devices is not None:
        w.devices = as_declared(req.devices, w.devices)
    if req.network:
        w.network = req.network
    w.connections = req.connections
    if req.environment == Environment.SANDBOX:
        w = sandbox_from(w, req.sandbox_hours)
    # After the sandbox copy, which drops an application's own address: the address a
    # person gives here is the sandbox's, the way past ports the host already uses.
    if req.address:
        w.address = Workload.model_validate({**w.model_dump(), "address": req.address}).address
    if req.gateway:
        w.gateway = str(ipaddress.IPv4Address(req.gateway))
    w.host_id = req.host
    return w


def address_refusal(w: Workload, server: Iterable[str] = ()) -> str:
    """Why the fixed address or gateway asked for would not be used; "" when it will be.
    What a person typed is never dropped in silence, and what can be told from the numbers
    alone (with the `server`'s own addresses) is told before a job is made."""
    if w.address and known(w.runtime) and (why := why_not(w, Can.FIXED_ADDRESS)):
        return why
    own_gateway = takes(w.runtime, Can.OWN_GATEWAY)
    if w.gateway and not (own_gateway and w.address):
        return tr(
            "A gateway is only used with a fixed address of a virtual machine on Proxmox VE. "
            "Leave the gateway empty."
        )
    if not own_gateway or not w.address:
        return ""
    face = ipaddress.IPv4Interface(w.address)
    own = [ipaddress.IPv4Address(a) for a in server if _is_ipv4(a)]
    if w.gateway and ipaddress.IPv4Address(w.gateway) not in face.network:
        return tr(
            "The gateway {gateway} is not in the network of the address {address}.",
            gateway=w.gateway,
            address=w.address,
        )
    if face.ip in own or str(face.ip) == w.gateway:
        return tr(
            "The address {address} is already in use. Choose a free one and install again.",
            address=w.address,
        )
    if not w.gateway and own and not any(a in face.network for a in own):
        return tr(
            "{address} is not in the network of this server. Take a free address like "
            "{own}, or name the gateway of that network.",
            address=w.address,
            own=own[0],
        )
    return ""


def _is_ipv4(value: str) -> bool:
    try:
        ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return True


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
    return i18n.joined(
        [_cannot_take(w, host, reasons, others, listening), *failed_notes(w, [host], others)], " "
    )


def _cannot_take(
    w: Workload,
    host: Host,
    reasons: list[str],
    others: list[Workload],
    listening: dict[str, list[Listener]] | None,
) -> str:
    why = i18n.joined(reasons)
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


def failed_holders(w: Workload, host: Host, others: list[Workload]) -> list[Workload]:
    """Applications that failed on `host` after they had run: they still hold their room
    there. Named only when `w` would fit without them, so that removing them helps."""
    failed = [
        o
        for o in others
        if o.host_id == host.id and o.state == WorkloadState.FAILED and holds_room(o)
    ]

    def fits(kept: list[Workload]) -> bool:
        held = reservations(kept).get(host.id, Reserved())
        return (
            host.capacity.cpu_cores * CPU_SHARE - held.cpu >= cpu_need(w, host)
            and int(host.capacity.memory_mb * MEMORY_SHARE) - memory_committed(host, held)
            >= w.resources.memory_mb
        )

    gone = {o.id for o in failed}
    if not failed or fits(others) or not fits([o for o in others if o.id not in gone]):
        return []
    return failed


def failed_notes(w: Workload, hosts: list[Host], others: list[Workload]) -> list[str]:
    """One sentence for each failed application that holds room a host lacks, with what to
    do about it."""
    return [
        tr(
            "{name} failed on {host} and still holds its room. Remove it if you do not need it.",
            name=o.name,
            host=h.name,
        )
        for h in hosts
        for o in failed_holders(w, h, others)
    ]


def nowhere(
    w: Workload,
    ranked: list[Any],
    hosts: list[Host],
    others: list[Workload],
    listening: dict[str, list[Listener]] | None = None,
) -> str:
    """Why no host takes the application: what it needs, what each host lacks and, when a
    taken port or a failed application is part of it, what a person can do about that."""
    if not ranked:
        return tr("No host is known yet, so there is nowhere to run {name}.", name=w.name)
    # The CPU it can use at most: its ceiling, or the largest machine's share.
    caps = [h.capacity.cpu_cores * CPU_SHARE for h in hosts if h.capacity.cpu_cores > 0]
    said = [
        tr(
            "No host can take {name}, which needs {cpus} CPU and {memory} MB memory. {hosts}.",
            name=w.name,
            cpus=round(min(w.resources.cpus, max(caps)) if caps else w.resources.cpus, 1),
            memory=w.resources.memory_mb,
            hosts=i18n.joined(
                [
                    tr("{host}: {reasons}", host=c.name, reasons=i18n.joined(c.reasons) or "–")
                    for c in ranked
                ],
                "; ",
            ),
        )
    ]
    clashes = [
        (h, c) for h in hosts for c in port_clashes(w, h, others, (listening or {}).get(h.id))
    ]
    if everywhere := next(((h, c) for h, c in clashes if c.everywhere), None):
        said.append(
            tr(
                "{program} listens on every address of {host}: let it use another port or one "
                "address only, and {name} can use that port there.",
                program=everywhere[1].name,
                host=everywhere[0].name,
                name=w.name,
            )
        )
    elif clashes and not w.address:
        said.append(
            tr(
                "Give {name} a fixed address in your network: then its ports are its own.",
                name=w.name,
            )
        )
    said += failed_notes(w, hosts, others)
    return i18n.joined(said, " ")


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
    # The switched-off machine of kept data takes nothing but that data.
    resting = kept.machines([x.model_dump(mode="json") for x in others])
    hosts = [h for h in hosts if h.id not in resting or h.id == w.host_id]
    # A Proxmox node id that is a Linux host as well (`core.machines`) names that machine.
    now = next((h.id for h in hosts if w.host_id in h.aliases), None)
    if now:
        w = w.model_copy(update={"host_id": now})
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
        w.host_ports = host_ports_on(w, host_doc, others, (listening or {}).get(host_doc.id))
        clone_address.follow(w, host_doc.address, fresh=True)
    plan = backend_for(w).create_plan(
        w,
        w.bind(host_doc.address if host_doc else "0.0.0.0"),  # noqa: S104
        devices,
    )
    plan = [*backend_for(w).host_steps(host_doc), *plan]
    return {
        "workload": w.model_dump(mode="json"),
        "candidates": [c.__dict__ for c in ranked],
        "host": host.host_id if host else None,
        "isolation": [
            *isolation_summary(w, host_doc.address if host_doc else None),
            # What OpsTend cannot judge on the chosen host before it starts: said here.
            *(
                {"ok": False, "text": tr("{part}: {what}", part=h.name, what=c["text"])}
                for h in ([host] if host else [])
                for c in h.checks
                if c["outcome"] == "advice"
            ),
        ],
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


def _still_moving(store: Any, held: dict[str, Any]) -> str:
    """Why a node cannot read a secret right after a take-over, in words; "" otherwise.
    It is still filed under the sandbox that is gone, until the next round moves it
    (`workloads.refile`)."""
    owner = str(held.get("owner", "")).removeprefix("workload/")
    if not owner.endswith("-sbx"):
        return ""
    sandbox = store.get("workload", owner)
    if sandbox is not None and sandbox.get("state") != "removed":
        return ""
    return tr(
        "This secret is still being moved from the sandbox to the application. Try again "
        "in a few minutes."
    )


def _at_step(step: str, why: object) -> str:
    return tr("{step}: {reason}", step=step, reason=why)


@dataclass
class _Before:
    """The containers a plan replaces, as they were before it: only what the plan itself
    made may be taken away when it fails."""

    known: bool = True  # False: Podman could not say, so all of them count as there
    there: frozenset[str] = frozenset()
    running: frozenset[str] = frozenset()
    undone: bool = False
    replaced: bool = False  # a new container took the place of one that was there, and stays

    def had(self, name: str) -> bool:
        return not self.known or name in self.there


async def _look_before(plan: list[Command], runner: Runner) -> _Before:
    names = [name for cmd in plan if (name := podman_backend.made(cmd.argv))]
    if not names:
        return _Before()
    try:
        found = await backend_for().states(runner, names, timeout=60, strict=True)
    except Exception:
        log.warning("could not see which containers are there", exc_info=True)
        return _Before(known=False, running=frozenset(names))
    running = frozenset(n for n, state in found.items() if state.running)
    return _Before(there=frozenset(found), running=running)


async def _undo(done: list[Command], runner: Runner, before: _Before) -> None:
    """Newest first. What took the place of a container that was there and runs stays: the
    one before it is gone, and the application needs it (its database, its way out)."""
    before.undone = True
    started = {name for c in done if (name := podman_backend.started(c.argv))}
    stay = {name for name in started if before.had(name)}
    before.replaced = bool(stay)
    networks = False
    for prev in reversed(done):
        if not prev.undo or (podman_backend.is_podman(prev.undo) and prev.undo[-1] in stay):
            continue
        if prev.undo[1:] == ["service-address"] and (before.there or not before.known):
            continue  # the application had it already
        data = prev.undo_stdin.encode() if prev.undo_stdin else None
        await runner.run(prev.undo, check=False, input_data=data)
        networks |= podman_backend.is_network_removal(prev.undo)
    if networks:  # the host's rules were made with them and still name them
        await runner.run([OPSTEND, "isolate"], check=False)


async def _not_as_before(runner: Runner, before: _Before) -> str:
    """After a failed plan was undone: what ran before it and does not run now, and what to
    do about it; empty when everything runs."""
    if not before.running:
        return ""
    names = sorted(before.running)
    try:
        found = await backend_for().states(runner, names, timeout=60, strict=True)
        names = [n for n in names if n not in found or not found[n].running]
    except Exception:
        log.warning("could not see what runs after a failed plan", exc_info=True)
    if not names:
        return ""
    return tr(
        "Not everything is as it was: {names} may not run any more. The data is kept. Start "
        "the application again; that sets up what is missing.",
        names=", ".join(names),
    )


async def _make_room(name: str, runner: Runner) -> bool:
    """Remove a Podman secret called `name` that a former deployment left, so it can be
    created again. Only the name goes into the commands, never the value.

    A secret a running container uses can be removed: that container keeps running and keeps
    what it was given. Podman rereads a secret given as an environment variable when the
    container restarts, and fails if it is gone; it does not reread one mounted as a file.
    That is no problem here, because OpsTend never restarts the old container after this: it
    always replaces the container, and the new one is created with the new value, in both ways.
    Not `secret create --replace`: Podman 4.9.3 (Ubuntu 24.04) fails with "no secret data with
    ID" when there is nothing to replace. Only a secret that is there is removed, so a first
    deployment is a plain create. Says whether one was there: then a plan that fails keeps
    the new one, as the old container may have to start again.
    """
    backend = backend_for()
    there = await backend.secret_exists(runner, name)
    if there:
        await backend.discard_secret(runner, name)
    return there


class PutBack(RuntimeError):
    """A plan failed, and every container that ran before it was looked at and runs: the
    same ones, not one of them made anew."""


async def execute(
    plan: list[Command],
    runner: Runner,
    vault: Vault,
    log: Callable[[str], Awaitable[None] | None] | None = None,
    *,
    host_name: str = "",
) -> list[list[str]]:
    """Run a plan; on failure undo what was done (newest first) and raise. What was there
    before the plan stays, and what of it does not run any more is said."""
    before = await _look_before(plan, runner)
    try:
        return await _execute(plan, runner, vault, log, before, host_name)
    except RuntimeError as exc:
        if not before.undone:
            raise
        if not (more := await _not_as_before(runner, before)):
            if before.known and before.running and not before.replaced:
                raise PutBack(*exc.args) from exc
            raise
        why = i18n.said(exc, 500)
        raise RuntimeError(i18n.joined([why, more], " " if why.endswith(".") else ". ")) from exc


async def _execute(
    plan: list[Command],
    runner: Runner,
    vault: Vault,
    log: Callable[[str], Awaitable[None] | None] | None,
    before: _Before,
    host_name: str,
) -> list[list[str]]:
    done: list[Command] = []
    for cmd in plan:
        stdin: bytes | None = None
        # `podman pull` asks the registry even for a digest that is here; with it gone,
        # closing an application off would leave it stopped.
        if podman_backend.is_pull(cmd.argv) and await podman_backend.pinned_here(
            runner, cmd.argv[-1]
        ):
            continue
        if cmd.creates and await _make_room(cmd.creates, runner):
            cmd = replace(cmd, undo=None)
        store = getattr(vault, "store", None)  # a sandbox's throw-away vault has none
        held = store.get("secret", cmd.stdin_secret) if store and cmd.stdin_secret else None
        # A hash is made here: the node would read the password itself.
        if held and not cmd.stdin_hashed and node_reads(held, runner, vault):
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
            except Exception as exc:
                if why := _still_moving(store, held):
                    await _undo(done, runner, before)
                    raise RuntimeError(_at_step(cmd.describe, why)) from exc
                raise
            if res is not None:
                if res.code != 0 and cmd.check:
                    await _undo(done, runner, before)
                    why = _still_moving(store, held) or res.stderr.strip()[:300] or res.code
                    raise RuntimeError(_at_step(cmd.describe, why))
                done.append(cmd)
                continue
        if cmd.stdin_secret:
            # In a thread: the secret may be in OpenBao, across the network.
            value = await asyncio.to_thread(vault.reveal, cmd.stdin_secret)
            if cmd.stdin_hashed:
                value = await asyncio.to_thread(hashed.argon2id, value, cmd.stdin_secret)
            stdin = value.encode()
        elif cmd.stdin_text is not None:
            stdin = cmd.stdin_text.encode()
        if log:
            result = log(cmd.describe)
            if asyncio.iscoroutine(result):
                await result
        run = functools.partial(runner.run, cmd.argv, check=False, input_data=stdin, timeout=900)
        with inflight.stoppable(cmd.stoppable):
            if podman_backend.is_pull(cmd.argv):
                res = await pulling.retried(cmd.argv[-1], cmd.argv, run)
            elif cmd.argv[:1] == [OPSTEND] and cmd.argv[1:] in PREPARES:
                res = await _when_free(run, host_name or tr("this host"))
            else:
                res = await run()
        if res.code != 0 and cmd.volume and cmd.check:
            # Not `volume create --ignore`: Podman 4.3 (Debian 12) does not know it.
            if "already exists" in res.stderr:
                if (
                    cmd.own_of
                    and await backend_for().volume_application(runner, cmd.volume) != cmd.own_of
                ):
                    await _undo(done, runner, before)
                    raise RuntimeError(
                        tr(
                            "{step}: this host already has a volume named {name}, which does "
                            "not belong to this application. It was not touched. Install "
                            "under another short name, or remove the volume on the host if "
                            "nothing in it is needed.",
                            step=cmd.describe,
                            name=cmd.volume,
                        )
                    )
                done.append(cmd)
                continue
        if res.code != 0 and cmd.check:
            await _undo(done, runner, before)
            if cmd.argv == [OPSTEND, "prepare-containers"] or (
                cmd.argv == [OPSTEND, "isolate"] and prep_diagnostics.is_known(res.code)
            ):
                raise RuntimeError(prep_diagnostics.message(res.code, host_name or tr("this host")))
            if podman_backend.is_pull(cmd.argv):
                raise RuntimeError(pull_failure(cmd.argv[-1], res.stderr))
            if (taken := bind_failure(res.stderr)) is not None:
                raise RuntimeError(await port_failure(cmd.describe, taken, runner))
            if cmd.argv == [OPSTEND, "volume-owner"]:
                container = json.loads(cmd.stdin_text or "{}").get("container", "")
                raise RuntimeError(volume_owner.explain(res.stderr, str(container)))
            if podman_backend.is_podman(cmd.argv) and res.stderr.strip():
                raise RuntimeError(_engine_failure(cmd.describe, res.stderr, host_name))
            raise RuntimeError(_at_step(cmd.describe, res.stderr.strip()[:300] or res.code))
        # A network that could not be created was there already (`check=False`).
        done.append(cmd if res.code == 0 else replace(cmd, undo=None))
    return [c.argv for c in done]


# The message inside a line of Podman's own log: time="…" level=error msg="…"
LOGGED = re.compile(r'\bmsg="((?:[^"\\]|\\.)*)"')


def _reason(said: str) -> str:
    """What went wrong, without the log's timestamps, levels and escaped quotes."""
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    errors = [line.removeprefix("Error:").strip() for line in lines if line.startswith("Error:")]
    if errors:
        text = errors[-1]
    else:
        found = LOGGED.search(lines[-1])
        text = found.group(1).replace('\\"', '"') if found else lines[-1]
    return text[:160].rstrip(" .")


# Causes OpsTend knows, by what Podman says. Anything else gets no advice: a wrong one
# sends a person the wrong way.
NO_IDS = re.compile(r"enough (?:available )?IDs|subuid|subgid|insufficient UIDs", re.IGNORECASE)
DISK_FULL = re.compile(r"no space left on device", re.IGNORECASE)
NO_REGISTRY = re.compile(r"initializing source|pinging container registry", re.IGNORECASE)


def _advice(said: str, host: str) -> str:
    if NO_IDS.search(said):
        # Never "remove the line": the files of applications belong to ids of that range.
        return tr(
            "The range of user ids for application containers on {host} is too small. Where "
            "OpsTend can widen it safely, the next installation there does so, and its "
            "preview names the change. Otherwise raise only the last number of the line that "
            "starts with \u201ccontainers:\u201d in /etc/subuid and /etc/subgid there to at "
            "least 65536, without reaching into another user's range, then try again. Leave the number before "
            "it: the files of applications belong to ids of this range.",
            host=host,
        )
    if DISK_FULL.search(said):
        return tr("The disk of {host} is full. Free space there, then try again.", host=host)
    if NO_REGISTRY.search(said):
        return tr(
            "{host} could not fetch the image. Check that it reaches the image registry, "
            "then try again.",
            host=host,
        )
    return ""


def _engine_failure(step: str, said: str, host: str) -> str:
    """One sentence with the cause, the next step where it is known, and everything Podman
    said in the step's record."""
    journal.note(said.strip()[-2000:])
    host = host or tr("this host")
    what = tr(
        "{step} did not work: Podman, which runs the containers on {host}, reported "
        "\u201c{reason}\u201d.",
        step=step,
        host=host,
        reason=_reason(said),
    )
    more = tr("Everything Podman said is listed under this step.")
    return i18n.joined([t for t in (what, _advice(said, host), more) if t], " ")


# The commands that may install packages, and so meet another installation.
PREPARES = (["prepare-containers"], ["isolate"])


async def _when_free(run: Callable[[], Awaitable[Result]], host: str) -> Result:
    """`run`, again for as long as somebody else is installing on the host, and at most
    `hostprep.LOCK_WAIT_S`. The job says what it waits for, and can be ended meanwhile:
    nothing of it runs on the host between two attempts."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + hostprep.LOCK_WAIT_S
    told = False
    try:
        while True:
            res = await run()
            if res.code != hostprep.PackageFailure.BUSY or loop.time() >= deadline:
                return res
            if not told:
                told = True
                await inflight.tell(
                    tr(
                        "Another program is installing software on {host}. The job waits "
                        "until it is done.",
                        host=host,
                    )
                )
            await asyncio.sleep(hostprep.BUSY_PAUSE)
    finally:
        if told and not inflight.ended():
            await inflight.tell("")


# What Podman says when a port it should publish is held by another program.
BIND_FAILURE = re.compile(r"listen (?:tcp|udp)\d? (\S+):(\d+): bind: address already in use")
CONTAINER_PROGRAMS = {"conmon", "rootlessport", "pasta", "slirp4netns", "docker-proxy"}


def bind_failure(stderr: str) -> tuple[str, int] | None:
    """The address and port of a failed bind in Podman's error, ("", 0) when it says only
    that an address is in use, None when it is another failure."""
    if (found := BIND_FAILURE.search(stderr)) is not None:
        return found.group(1).strip("[]"), int(found.group(2))
    return ("", 0) if "address already in use" in stderr else None


async def port_failure(step: str, taken: tuple[str, int], runner: Runner) -> str:
    """A port that was free when the deployment was checked and is not any more, in plain
    words: which port, what holds it if the host says, and what to do."""
    address, port = taken
    if not port:
        return tr(
            "{step}: a port is already used by another program on this host. Choose another "
            "host, or let that program use another port or one address only, then try again.",
            step=step,
        )
    holder = None
    for found in await read_listeners(runner) or []:
        if (found.port == port and EVERY_ADDRESS in (found.address, address)) or (
            found.port == port and found.address == address
        ):
            holder = found
            break
    program = (
        tr("another program")
        if holder is None or not holder.program
        else tr("another container")
        if holder.program in CONTAINER_PROGRAMS
        else holder.program
    )
    return tr(
        "{step}: port {port} on {address} is not free. Already listening there: {program}. "
        "Choose another host, or give what listens there another port or one address only, "
        "then try again.",
        step=step,
        port=port,
        address=address,
        program=program,
    )


async def place_ports(
    w: Workload, host: Host, runner: Runner, others: list[Workload]
) -> dict[str, int]:
    """`plan.host_ports_on` for a deployment on `host`: when a port must be chosen there,
    with what the host reports as listening."""
    if not publishes_on_host(w):
        return chosen_of(w)  # its forwarders hold them on the host
    if not host_ports_on(w, host, others):
        return {}
    return host_ports_on(w, host, others, await held_by_others(w, host, runner, others))


# What `ss` names as the holder of a port that Podman publishes (rootful and rootless).
PODMAN_HOLDERS = ("conmon", "rootlessport")


async def held_by_others(
    w: Workload, host: Host, runner: Runner, others: list[Workload]
) -> list[Listener] | None:
    """What listens on the host, without the ports the application's own containers hold:
    a deployment replaces them, and after a failed one they are still there."""
    found = await read_listeners(runner)
    if not any(x.program in PODMAN_HOLDERS for x in found or []):
        return found
    own = await backend_for(w).published_ports(runner, w.id)
    return [
        x
        for x in found or []
        if x.program not in PODMAN_HOLDERS or (x.address, x.port, x.protocol) not in own
    ]


async def port_refusal(
    w: Workload, host: Host, runner: Runner, others: list[Workload]
) -> str | None:
    """When a deployment starts: the refusal the preview would give, if a port the
    application publishes is held on `host` now. None when it is free or the host cannot
    be asked."""
    if not publishes_on_host(w):
        return None  # its units have addresses of their own: no port of the host is taken
    found = await held_by_others(w, host, runner, others)
    if found is None:
        return None
    reasons = port_conflicts(w, host, others, found)
    if not reasons:
        return None
    return not_there(w, host, reasons, others, {host.id: found})


def pull_failure(image: str, stderr: str) -> str:
    """Why an image could not be downloaded, in plain words, with podman's own reason."""
    text = stderr.lower()
    name = image.split("@")[0]
    last = next((line for line in reversed(stderr.strip().splitlines()) if line.strip()), "")
    reason = last.strip().removeprefix("Error: ")[-200:] or "–"
    if DISK_FULL.search(stderr):
        return tr(
            "{image} could not be downloaded: the disk of the server is full. Free space "
            "there, then try again; nothing was started.",
            image=name,
        )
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
    if pulling.passing(stderr):
        return tr(
            "{image} could not be downloaded: the registry, or the way to it, fails right "
            "now ({reason}); try again later. Nothing was started.",
            image=name,
            reason=reason,
        )
    return tr(
        "{image} could not be downloaded ({reason}). Check that the host can reach the "
        "registry; nothing was started.",
        image=name,
        reason=reason,
    )


# A file the check of the data writes and removes again in each volume. `true`, not `:`:
# a failed redirection of a special built-in ends the shell before it names the folder.
WRITE_CHECK = ".opstend-write-check"
# On failure it names the folder; "taken" first where something else holds the name.
_WRITE_SCRIPT = (
    'for d; do f="$d/' + WRITE_CHECK + '"; '
    'true > "$f" && rm -f "$f" || { '
    '{ [ -e "$f" ] && [ ! -f "$f" ]; } && echo "taken $d" || echo "$d"; exit 1; }; done'
)


async def data_writable(w: Workload, runner: Runner) -> None:
    """Prove that each service can write into the volumes whose files follow it, as root
    of its container: that root writes wherever the owner of a file is a user of the
    container, and nowhere else. An image without a shell cannot say; then the check of
    `volume_owner` when the container was made is what holds. Raises with what to do."""
    from opstend.workloads.plan import owned_volumes

    backend = backend_for(w)
    owned = owned_volumes(w)
    for s in w.services:
        volumes = owned.get(w.container(s.name), [])
        paths = [v.path for v in s.volumes if f"opstend-{w.id}-{v.name}" in volumes]
        if not paths:
            continue
        name = f"{w.id}-write-{pysecrets.token_hex(4)}"
        argv = backend.one_off_args(
            w, s, ["sh", "-c", _WRITE_SCRIPT, "sh", *paths], name, user="0:0", timeout=60
        )
        try:
            result = await runner.run(argv, check=False, timeout=120)
        finally:
            await backend.discard(runner, [name], force=True)
        if result.code in (126, 127):  # no shell in the image: it cannot say
            continue
        if result.code != 0:
            where = (result.stdout.strip().splitlines() or [paths[0]])[-1][:120]
            if where.startswith("taken "):
                raise RuntimeError(
                    tr(
                        "{service} could not check that it can write in {path}: something else is in the place of the check file {name}. Remove it, then try again. The change was not kept.",
                        service=s.name, path=where.removeprefix("taken "), name=WRITE_CHECK,
                    )
                )  # fmt: skip
            raise RuntimeError(
                tr(
                    "{service} cannot write its data in {path}: the files belong to users its container does not have. The application would not work, so the change was not kept.",
                    service=s.name, path=where,
                )
            )  # fmt: skip


async def give_data_back(w: Workload, runner: Runner) -> dict[str, Any]:
    """The job of `workload.own_data`: data an earlier container left in its user range
    goes back to the application's containers (`volume_owner.give_back`). Its containers
    stop for that (the outbound proxy last), start again, and must then write."""
    from opstend.workloads.plan import OPSTEND, owned_volumes, volume_owner_request

    backend = backend_for(w)
    names = backend.units(w)
    given: dict[str, Any] = {}
    try:
        for name in reversed(names):
            await backend.stop(runner, [name], grace=30, timeout=90, check=True)
        for container, volumes in owned_volumes(w).items():
            request = volume_owner_request("give_back", container, volumes)
            res = await runner.run(
                [OPSTEND, "volume-owner"], check=False, input_data=request.encode(), timeout=3600
            )
            if res.code != 0:
                raise RuntimeError(volume_owner.explain(res.stderr, container))
            given.update(json.loads(res.stdout or "{}").get("volumes") or {})
    except BaseException:
        # Started again as it was; the refusal is what the job says.
        await inflight.to_the_end(backend.start_all(runner, names, w.network_name, check=False))
        raise
    # Given back: a start that fails fails the job.
    await backend.start_all(runner, names, w.network_name, check=True)
    await data_writable(w, runner)
    return given


async def own_data(w: Workload, runner: Runner, host_name: str) -> list[str]:
    """The application's volumes that are on this host already and are its own: what an
    installation finds where data was kept. A host without Podman gets it first (the plan
    would in its first step): volumes of an earlier installation may still be on its disk.
    """
    try:
        try:
            return await _own_volumes(w, runner)
        except CommandError as exc:
            if exc.code != 127 or not podman_backend.is_podman(exc.argv):
                raise  # a Podman that fails is not "nothing kept here"
        run = functools.partial(
            runner.run, [OPSTEND, "prepare-containers"], check=False, timeout=900
        )
        prepared = await _when_free(run, host_name)
        if prepared.code:
            raise RuntimeError(prep_diagnostics.message(prepared.code, host_name))
        return await _own_volumes(w, runner)
    except CommandError as exc:
        # The command's own output stays in the log: the application's page is no place for it.
        log.warning("kept data of %s: %s", w.id, one_line(str(exc)))
        raise RuntimeError(
            tr(
                "Podman on {host} does not answer properly, so it cannot be told whether data "
                'of this application is kept there. Nothing was installed. Run "sudo podman '
                'volume ls" on the host to see why.',
                host=host_name,
            )
        ) from exc


async def _own_volumes(w: Workload, runner: Runner) -> list[str]:
    backend = backend_for(w)
    found = []
    for name in sorted({f"opstend-{w.id}-{v.name}" for s in w.services for v in s.volumes}):
        if not await backend.volume_exists(runner, name):
            continue
        owned = getattr(backend, "volume_application", None)  # else its name says it
        if not owned or await owned(runner, name) == w.id:
            found.append(name)
    return found


async def end(w: Workload, runner: Runner) -> list[str]:
    """Stop what runs of it, in reverse start order (its ports, the application, then its
    database), so that each writes what it still has in memory: at least 30 s each, or
    the longer time a unit asks for. Returns the units that were killed after it, where the
    backend knows."""
    backend = backend_for(w)
    names = backend.units(w)
    before = await backend.states(runner, names, timeout=60)
    # Where the backend could not say, each is told to stop.
    names = [n for n in names if not before or (n in before and before[n].running)]
    if not names:
        return []
    ask = getattr(backend, "stop_time", None)
    grace = await ask(runner, names) if ask else 30
    for name in reversed(names):
        await backend.stop(runner, [name], grace=grace, timeout=grace + 60)
    after = await backend.states(runner, names, timeout=60)
    own = [w.container(s.name) for s in w.services]  # the others keep nothing to write
    return [n for n in names if n in own and n in after and after[n].exit_code == KILLED]


KILLED = 128 + 9


def killed_text(names: list[str]) -> str:
    return tr(
        "These containers did not end in time and were stopped hard: {names}. What they had "
        "not written yet may be missing.",
        names=", ".join(names),
    )


async def remove(
    w: Workload, runner: Runner, purge: bool, held: frozenset[str] = frozenset()
) -> list[str]:
    """`held`: what stays, because the application goes on in another place on this host and
    it is that place's now (`guest_forward.held_by`). Returns what `end` does."""
    killed = [] if purge else await end(w, runner)
    for cmd in backend_for(w).removal_plan(w, purge):
        if guest_forward.leaves(cmd, held):
            continue
        data = cmd.stdin_text.encode() if cmd.stdin_text is not None else None
        owner = cmd.own_of
        if owner and await backend_for(w).volume_application(runner, cmd.volume) != owner:
            continue  # a volume of this name that never was this application's stays
        await runner.run(cmd.argv, check=False, input_data=data)
    if not publishes_on_host(w):  # the forwarders on the host that passed its ports on
        for cmd in guest_forward.removal_plan(w):
            if not guest_forward.leaves(cmd, held):
                await runner.run(cmd.argv, check=False)
    return killed


async def forward_ports(w: Workload, runner: Runner, bind: str) -> None:
    """For an application in guests of its own: make the forwarders on its host that pass
    its published ports on to the guests (the host's address and ports stay as they were,
    and the public entry reaches the application as before). Safe to run again."""
    backend = backend_for(w)
    found = await backend.states(runner, backend.units(w), timeout=60, strict=True)
    addresses: dict[str, str] = {}
    for service in w.services:
        state = found.get(w.container(service.name))
        if state is not None and state.addresses:
            addresses[service.name] = next(iter(state.addresses.values()))
    await make_forwarders(w, runner, bind, guest_forward.ways_for(w, addresses))


def interruption(w: Workload) -> str:
    """For a job that makes forwarders anew: for that moment nothing answers at the
    application's ports. "" where it has none."""
    if publishes_on_host(w) or not ingress.ports(w):
        return ""
    return tr("Its ports are unreachable for a moment while their forwarders are made anew.")


async def fetch_forwarder(w: Workload, runner: Runner) -> None:
    """Download the forwarders' image where `w` needs them and the server lacks it, before
    the application stops: nothing at its ports waits for a registry."""
    if publishes_on_host(w) or not ingress.ports(w):
        return
    if await podman_backend.image_exists(runner, ingress.IMAGE):
        return

    async def once() -> Result:
        return await podman_backend.pull_once(runner, ingress.IMAGE)

    done = await pulling.retried(ingress.IMAGE, ["pull", ingress.IMAGE], once)
    if done.code != 0:
        raise RuntimeError(
            tr(
                "{image} could not be downloaded. The server needs it to pass the ports of "
                "{name} on. Check that the server reaches the registry, then try again. "
                "Podman said: {error}",
                image=ingress.IMAGE,
                name=w.name,
                error=(done.stderr or done.stdout).strip()[-300:],
            )
        )


async def fetch_images(runner: Runner, images: Iterable[str]) -> None:
    """Download these while nothing has been changed; the job's page names the one it
    waits for, and the job can be stopped there."""
    for image in images:
        await inflight.tell(
            tr(
                "Downloading {image} first. Nothing has been changed yet.",
                image=image.split("@")[0],
            )
        )
        once = functools.partial(podman_backend.pull_once, runner, image)
        with inflight.stoppable():
            done = await pulling.retried(image, ["pull", image], once)
        if done.code != 0:
            raise RuntimeError(pull_failure(image, done.stderr))
    await inflight.tell("")


async def make_forwarders(
    w: Workload,
    runner: Runner,
    bind: str,
    ways: list[guest_forward.Way],
    dns: tuple[str, ...] = (),
    passed: dict[int, guest_forward.Passed] | None = None,
) -> None:
    """Make (or replace) the forwarders to the guests of `w`, in every network they belong
    in. The one way they are made."""
    # A failed answer stops here, before anything is replaced: a forwarder made without
    # one of its networks would stay that way.
    said = await runner.run(guest_forward.links_command(w), check=False, timeout=30)
    if said.code != 0:
        raise RuntimeError((said.stderr or said.stdout).strip()[-300:] or "network ls failed")
    links = tuple(said.stdout.split())
    if passed and any(p.publish and not p.sources for p in passed.values()):
        raise ValueError(guest_forward.unknown_entry())  # the networks beside are no list
    if passed and links and any(p.publish for p in passed.values()):
        # An entry beside it comes over a link network: the forwarder lets that in too.
        near: list[str] = []
        for name in links:
            found = await runner.run(guest_forward.subnets_command(name), check=True, timeout=30)
            near += found.stdout.split()
        passed = {port: replace(p, sources=(*p.sources, *near)) for port, p in passed.items()}
    steps = guest_forward.forward_plan(w, bind, ways, dns, links, passed)
    # One version by its tag: what is there is not asked for again while the ports are
    # closed. A registry or name server that answers slowly would keep them closed.
    if steps and await podman_backend.image_exists(runner, ingress.IMAGE):
        steps = [c for c in steps if not podman_backend.is_pull(c.argv)]
    for cmd in steps:
        data = cmd.stdin_text.encode() if cmd.stdin_text is not None else None
        await runner.run(cmd.argv, check=cmd.check, input_data=data, timeout=300)


async def mend_forwarders(
    w: Workload,
    runner: Runner,
    bind: str,
    ways: list[guest_forward.Way],
    dns: tuple[str, ...] = (),
) -> bool:
    """Make the forwarders of an application in a guest again where one is missing or
    does not run, or where their network does not name the way to the guest (an earlier
    release made it, and the host's firewall closes it off). The guest is not touched."""
    if not ways:
        return False
    said = await runner.run(guest_forward.look_command(w), check=False, timeout=30)
    names = [ingress.container_name(w.id, way.port) for way in ways]
    found = await backend_for().states(runner, names, timeout=60, strict=True)
    wanted = guest_forward.reach_label([(way.address, way.target_port) for way in ways])
    if said.code == 0 and said.stdout.strip() == wanted:
        if all(n in found and found[n].running for n in names):
            return False
    await make_forwarders(w, runner, bind, ways, dns)
    return True


class IngressError(RuntimeError):
    """The failed endpoint and reason, with their translation kept for the workload."""


async def verify_ingress(
    w: Workload, runner: Runner, bind: str, *, backend_ready: bool = True
) -> bool:
    """Whether a port was not asked to answer because the application's first setup is
    still open (see `opstend.workloads.first_setup`)."""
    waits = False
    if not publishes_on_host(w):
        await forward_ports(w, runner, bind)  # its units have addresses of their own
    for service, port in ingress.ports(w):
        outside = w.host_port(port.container)
        wanted = ingress.Probe.model_validate(
            {
                "workload": w.id,
                "address": bind,
                "port": port.container,
                "backend_ready": backend_ready,
                "outside": outside if outside != port.container else None,
            }
        )
        passed = False
        reason = ""
        for attempt in range(12):
            try:
                result = await runner.run(
                    [OPSTEND, "ingress-probe"],
                    check=False,
                    input_data=wanted.model_dump_json(exclude_none=True).encode(),
                    timeout=40,
                )
            except PermissionError as exc:
                reason = i18n.said(exc, 250)
                break
            if result.code == 0:
                passed = True
                break
            reason = result.stderr.strip()[:250] or str(result.code)
            if result.stdout:
                try:
                    detail = json.loads(result.stdout)
                    reason = i18n.stored(detail["problem"], detail["i18n"].get("problem"))
                except (ValueError, KeyError, TypeError, AttributeError):
                    pass
            known = clone_address.ANNOUNCE.get(w.adapter or "")
            if (
                not attempt
                and wanted.backend_ready
                and known
                and (service.name, port.container) == (known.service, known.port)
                and await first_setup.is_open(w, runner)
            ):
                wanted = wanted.model_copy(update={"backend_ready": False})
                waits = True
            if attempt < 11:
                await asyncio.sleep(5)
        if passed:
            continue
        raise IngressError(
            tr(
                "TCP ingress for {service} at {endpoint} failed: {reason}",
                service=service.name,
                endpoint=ingress.endpoint(bind, outside),
                reason=reason,
            )
        )
    return waits


async def renew_forwarders(w: Workload, runner: Runner, bind: str, names: list[str]) -> list[str]:
    """Make the named forwarders anew with a health check interval: Podman older than
    5.3 cannot give a running container one. Only those that still lack it; then their
    ports are checked. Returns the forwarders made anew."""
    made = []
    for service, port in ingress.ports(w):
        name = ingress.container_name(w.id, port.container)
        if name not in names:
            continue
        if await backend_for(w).check_interval(runner, name) != "0s":
            continue  # gone, or checked already
        await runner.run(forwarder_command(w, service, port, bind), timeout=120)
        made.append(name)
    if made:
        await verify_ingress(w, runner, bind)
    return made


PROBE_IMAGE = podman_backend.PROBE_IMAGE  # where it was before the runtime interface
ATTEMPTS = 12  # a check that fails is tried again, PAUSE seconds apart
PAUSE = 5
# Beyond ATTEMPTS, a check that got no answer at all is tried again while its service is
# still starting (running, never restarted since): software that prepares its database on
# the first start takes minutes. About ten minutes at most.
STARTING_ATTEMPTS = 120
NOT_READY = ("", "000", "502", "503", "504")  # no answer, or "come back later"
DETAIL_CHARS = 160
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


async def hidden_values(w: Workload, vault: Vault) -> list[str]:
    """The values of the application's secrets, to take out of what its commands print."""
    out = []
    for secret_id in sorted(set(w.secrets.values())):
        try:
            out.append(str(await asyncio.to_thread(vault.reveal, secret_id)))
        except Exception:  # noqa: S112 - one that cannot be read cannot be printed either
            continue
    return [v for v in out if v]


async def command_check(
    w: Workload, runner: Runner, test: dict[str, Any], hidden: Sequence[str] | None
) -> tuple[bool, str]:
    """A check of a service without a port: its command, fixed in the service's running
    container as its Podman health check (`plan.service_args`), ends with exit code 0
    (and prints `expect_text`, if given). Podman runs it on request; nothing else can be
    run in a container through the agent. What it printed comes back short and without
    secrets; with `hidden` None (the secrets are not known) only how it ended."""
    name = w.container(str(test["service"]))
    try:
        res = await backend_for(w).run_check(runner, name, timeout=CHECK_SECONDS + 30)
    except CommandError:
        return False, tr("The command took longer than {seconds} s", seconds=CHECK_SECONDS)
    if res.code not in (0, 1):  # no such container, or none with this check yet
        error = " ".join(res.stderr.split())[:120]
        return False, tr("Podman could not run the check: {error}", error=error or str(res.code))
    code, said = await backend_for(w).last_check(runner, name)
    expected = test.get("expect_text")
    ok = res.code == 0 and (not expected or expected in said)
    if ok:
        problem = ""
    elif res.code == 0:
        problem = tr("the expected text is missing")
    elif code not in (None, 0):
        problem = tr("Exit code {code}", code=code)
    else:
        problem = tr("The command took longer than {seconds} s", seconds=CHECK_SECONDS)
    if hidden is None:
        return ok, problem
    said = _ANSI.sub("", said)
    for value in hidden:
        said = said.replace(value, "[secret]")
    said = " ".join(said.split())
    if not said:
        return ok, problem
    return ok, ": ".join(p for p in (problem, said) if p)[:DETAIL_CHARS]


async def smoke_tests(
    w: Workload,
    runner: Runner,
    image: str = PROBE_IMAGE,
    *,
    vault: Vault | None = None,
    hidden: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Run the adapter's checks: those on a port from inside the workload's own network,
    command checks in the service's container (`command_check`). Their output is kept
    only without the application's secrets: `hidden`, or those in `vault`."""
    results = []
    if vault is not None and any(t.get("command") for t in w.tests):
        hidden = [*(hidden or ()), *await hidden_values(w, vault)]
    backend = backend_for(w)
    checks = [t for t in w.tests if t.get("service") != "egress"]
    if w.through_proxy():
        # Without it the application has no way out, however healthy it looks.
        checks.append(
            i18n.with_text(
                {"service": "egress", "port": 3128, "path": "tcp"},
                "name",
                tr("The outbound proxy answers"),
            )
        )
    for test in checks:
        if test.get("command"):
            ok, detail = False, ""
            for attempt in range(ATTEMPTS):
                if attempt:
                    await asyncio.sleep(PAUSE)
                ok, detail = await command_check(w, runner, test, hidden)
                if ok:
                    break
            results.append({**test, "ok": ok, "detail": detail})
            continue
        ok, detail = False, ""
        tries, waited, started = 0, 0, None
        while True:
            if test.get("path") == "tcp":
                res = await backend.probe_tcp(
                    runner,
                    w.network_name,
                    str(test["service"]),
                    test["port"],
                    image=image,
                    write_out="%{http_code}",
                )
            else:
                res = await backend.probe_http(
                    runner,
                    w.network_name,
                    f"http://{test['service']}:{test['port']}{test.get('path', '/')}",
                    image=image,
                )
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
            tries += 1
            if tries >= ATTEMPTS:
                # A wrong answer is an answer: only silence, and the "not ready yet" of a
                # gateway or of the service itself (502/503/504), is waited for.
                silent = test.get("path") == "tcp" or code.strip() in NOT_READY
                if not silent or waited >= STARTING_ATTEMPTS:
                    break
                state = await _state(w, runner, test["service"])
                started = started or state
                if state is None or started is None or state != ("running", started[1]):
                    break  # stopped, or restarted since the wait began
                waited += 1
            await asyncio.sleep(PAUSE)
        # Keep the definition next to the result: the checks run again later.
        results.append({**test, "ok": ok, "detail": detail})
    return results


async def _state(w: Workload, runner: Runner, service: str) -> tuple[str, str] | None:
    """The status of a service's container and how often it restarted, or None."""
    name = w.container(service)
    found = (await backend_for(w).states(runner, [name])).get(name)
    if found is None:
        return None
    return found.status, str(found.restarts)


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
