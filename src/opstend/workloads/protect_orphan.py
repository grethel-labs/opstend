"""Create a copy without protection anew when its original is gone (#876).

The new containers get a range of their own, and `volume_adopt` moves the data there. In
the order that keeps the most: the old containers are set aside, all new ones are created
but not started (nothing on disk changed yet), the old ones are stopped, the data moves,
the new ones start, and only then are the old ones removed. A failure before the first
start puts everything back; after it, only going on is left. Every step looks at what is
there, so a run after an interruption finishes what an earlier one began.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from opstend import agent_rules
from opstend.adapters.runner import CommandError
from opstend.core import inflight
from opstend.core.jobs import TookBack, Untouched
from opstend.i18n import tr
from opstend.workloads import volume_owner
from opstend.workloads.plan import OPSTEND

if TYPE_CHECKING:
    from opstend.adapters.linux import Linux

ASIDE = agent_rules.SET_ASIDE
RESTART, RUNNING = "opstend.restart", "opstend.running"
_ANY = {"UidMap": ["0:65536:65536"], "GidMap": ["0:65536:65536"]}


def _without_idmap(command: list[str]) -> list[str]:
    """The create command without the ID mappings of its volumes: the old ones belong to
    a range that is gone."""
    out: list[str] = []
    option = ""
    for arg in command:
        name, eq, value = arg.partition("=") if arg.startswith("--") else (arg, "", arg)
        if option in ("--volume", "-v"):
            arg = _stripped_volume(arg)
        elif option == "--mount":
            arg = _stripped_mount(arg)
        elif eq and name == "--volume":
            arg = f"{name}={_stripped_volume(value)}"
        elif eq and name == "--mount":
            arg = f"{name}={_stripped_mount(value)}"
        option = "" if option in ("--volume", "-v", "--mount") else arg
        out.append(arg)
    return out


def _stripped_volume(value: str) -> str:
    parts = value.split(":")
    if len(parts) != 3:
        return value
    kept = ",".join(o for o in parts[2].split(",") if not o.startswith("idmap"))
    return ":".join(parts[:2] + ([kept] if kept else []))


def _stripped_mount(value: str) -> str:
    return ",".join(f for f in value.split(",") if not f.startswith("idmap"))


def command_for(
    made: dict[str, Any],
    name: str,
    ids: dict[str, list[str]] | None,
    running: bool,
    later: bool = True,
) -> list[str] | None:
    """`podman create` for the new container. With `later` it is not started by Podman on
    its own: the restart policy it had is kept in a label until the job is through (a
    Podman that cannot change one afterwards gets it at once)."""
    policy = str(made.get("restart") or "no")
    # `always` is set when the job is through; the others are the command's own.
    held = "no" if later and policy in agent_rules.RESTART_POLICIES else policy
    try:
        command = agent_rules.copy_of(_without_idmap(made["command"]), name, held, dict(ids or {}))
    except (ValueError, TypeError, KeyError):
        return None
    if command is None:
        return None
    command = ["--userns=auto:size=65536" if a == "--userns=auto" else a for a in command]
    at = command.index("--name") + 2
    command[at:at] = [
        "--label", f"{RESTART}={policy}", "--label", f"{RUNNING}={int(running)}",
    ]  # fmt: skip
    return command


async def _owner(machine: Linux, action: str, container: str) -> dict[str, Any]:
    request = json.dumps({"action": action, "container": container}) + "\n"
    done = await machine.runner.run(
        [OPSTEND, "volume-owner"], check=False, input_data=request.encode(), timeout=3600
    )
    if done.code != 0:
        if '"request"' in done.stderr:
            raise RuntimeError(machine._update_first())
        if '"refused": "unknown"' in done.stderr:
            raise RuntimeError(
                tr(
                    "Files in the volumes of {name} belong to a user range that neither a "
                    "record nor the volume names, so nothing can say whose they were. Nothing "
                    "was changed.",
                    name=container.removesuffix(ASIDE),
                )
            )
        raise RuntimeError(volume_owner.explain(done.stderr, container))
    return dict(json.loads(done.stdout.strip().splitlines()[-1]))


async def _look(machine: Linux, container: str) -> dict[str, Any] | None:
    look = (
        '{"running":{{json .State.Running}},"labels":{{json .Config.Labels}},'
        '"restart":{{json .HostConfig.RestartPolicy.Name}},'
        '"ids":{{json .HostConfig.IDMappings}}}'
    )
    seen = await machine.podman("container", "inspect", "--format", look, container, check=False)
    if seen.code != 0:
        return None
    return dict(json.loads(seen.stdout))


def _why(exc: BaseException) -> str:
    """The reason as it was said, still translatable where it was a sentence of OpsTend."""
    said = exc.args[0] if len(exc.args) == 1 and isinstance(exc.args[0], str) else str(exc)
    return said if len(said) <= 600 else said[:600]


async def _can_update(machine: Linux, container: str, policy: str) -> bool:
    """Whether this Podman can change a restart policy (4.9 cannot). Asked by setting the
    one the container already has."""
    if policy not in agent_rules.RESTART_POLICIES:
        return True
    done = await machine.podman("update", f"--restart={policy}", container, check=False)
    return not (done.code != 0 and "unknown flag" in done.stderr)


def _unreadable(name: str) -> str:
    return tr("{name} was not copied: the way it was made cannot be read.", name=name)


async def _can_share(machine: Linux, name: str, members: list[str]) -> None:
    """A further copy sees the volumes through the first one's user range. Podman before
    4.3 refuses such a mount ("could not find a user namespace mapping") and nothing is
    known to work there; 4.3 up to 5 get it written out (`Linux._create`)."""
    said = await machine.podman("--version", check=False)
    version = said.stdout.split()[-1] if said.code == 0 and said.stdout.split() else ""
    parts = [int(n) for n in version.split(".")[:2] if n.isdigit()]
    if len(parts) == 2 and tuple(parts) < (4, 3):
        raise RuntimeError(
            tr(
                "{name} shares its data with {others}, and Podman {version} on this host "
                "cannot show one volume to containers with different user ranges. Remove "
                "all copies but one (their volumes stay), then create that one anew; or update "
                "this host to Podman 5. Nothing was changed.",
                name=name, others=", ".join(m for m in members if m != name), version=version,
            )
        )  # fmt: skip


async def check(machine: Linux, name: str) -> dict[str, Any]:
    """Who moves together and what they are made with; changes nothing. Raises with the
    reason when it cannot be done."""
    found = await _owner(machine, "adopt_look", name)
    if not found.get("members"):
        raise RuntimeError(machine._update_first())
    if len(found["members"]) > 1:
        await _can_share(machine, name.removesuffix(ASIDE), found["members"])
    owner = name.removesuffix(ASIDE)
    for member in found["members"]:
        old = member + ASIDE if await _look(machine, member + ASIDE) else member
        made = await machine._made_from(old)
        command = (
            command_for(made, member, None if member == owner else _ANY, True) if made else None
        )
        if command is None:
            raise RuntimeError(_unreadable(member))
        if obstacle := machine._obstacle(command):
            raise RuntimeError(
                tr("{name} cannot be created anew. {why} Nothing was changed.",
                   name=member, why=obstacle)
            )  # fmt: skip
        try:
            agent_rules.check(command[0], command[1:])
        except PermissionError as exc:
            raise RuntimeError(
                tr("{name} cannot be created anew. {why} Nothing was changed.",
                   name=member, why=_why(exc))
            ) from None  # fmt: skip
    return found


async def run(machine: Linux, name: str, approved: list[str], volumes: list[str]) -> dict[str, Any]:
    try:
        found = await check(machine, name)
    except RuntimeError as exc:
        raise Untouched(exc.args[0]) from exc
    owner = name.removesuffix(ASIDE)
    members = [owner, *(m for m in found["members"] if m != owner)]
    old = {m: m + ASIDE for m in members}
    begun = [m for m in members if await _look(machine, old[m])]
    if (approved and sorted(members) != sorted(approved)) or (
        volumes and sorted(found["volumes"]) != sorted(volumes)
    ):
        raise Untouched(
            tr(
                "Other containers use this data now than when the job was approved. "
                "Nothing was changed. Look for findings again."
            )
        )
    new = {m: await _look(machine, m) if m in begun else None for m in members}
    for m in begun:
        held = await _look(machine, old[m])
        if held and held["running"] and new[m] is not None:
            raise Untouched(
                tr("{name} runs. Stop it, then finish the job; nothing was changed.", name=old[m])
            )
    if all((new[m] or {}).get("running") for m in members):  # only clearing away was left
        return await _finish(machine, members, old, {})
    try:
        for m in members:
            if m not in begun:
                await machine.podman("rename", m, old[m])
    except PermissionError as exc:
        raise RuntimeError(machine._update_first()) from exc
    moved: dict[str, Any] = {}
    # Once a volume is recorded for the new range, only going on is left.
    committed = bool(found.get("committed"))
    try:
        first = await machine._made_from(old[owner])
        later = await _can_update(machine, old[owner], str((first or {}).get("restart") or "no"))
        for m in members:
            if new[m] is None:
                await _create(machine, m, old[m], None if m == owner else owner, later)
        for m in members:
            await machine.podman("stop", old[m], timeout=300)
            if later:
                await machine.podman("update", "--restart=no", old[m])
            if (new[m] or {}).get("running"):  # an earlier run started it
                await machine.podman("stop", m, timeout=300)
        moved = await _owner(machine, "adopt", owner)
    except BaseException as exc:
        if committed:
            raise
        try:
            await inflight.to_the_end(_back(machine, members, old, owner))
        except Exception:
            raise RuntimeError(
                tr(
                    "{name} is not created anew yet, and not everything could be put back. "
                    "Its data is closed to every container. Finish it from the finding. {why}",
                    name=owner, why=_why(exc),
                )
            ) from exc  # fmt: skip
        if not isinstance(exc, Exception):
            raise
        raise TookBack(
            tr(
                "{name} was not created anew; the old copy is back as it was. {why}",
                name=name.removesuffix(ASIDE), why=_why(exc),
            )
        ) from None  # fmt: skip
    # From here on only forward: a new container may write its data.
    await _owner(machine, "adopt_done", owner)
    try:
        await _start(machine, members)
    except (RuntimeError, CommandError, PermissionError) as exc:
        raise RuntimeError(
            tr(
                "{name} has its protection and its data, but did not keep running. The "
                "old copy stays stopped; do not start it. {why}",
                name=name.removesuffix(ASIDE), why=_why(exc),
            )
        ) from None  # fmt: skip
    return await _finish(machine, members, old, moved)


async def _create(machine: Linux, member: str, old: str, owner: str | None, later: bool) -> None:
    made = await machine._made_from(old)
    ids = None
    if owner is not None:
        first = await machine._made_from(owner)
        ids = first["ids"] if first else None
    command = command_for(made, member, ids, bool(made["running"]), later) if made else None
    if made is None or command is None or (owner is not None and not ids):
        raise RuntimeError(_unreadable(member))
    await machine._create(made, command, member)


async def _start(machine: Linux, members: list[str]) -> None:
    started = []
    for m in members:
        seen = await _look(machine, m)
        if seen and (seen["labels"] or {}).get(RUNNING) == "1":
            await machine.podman("start", m, timeout=300)
            started.append(m)
    if started:
        await asyncio.sleep(machine.settle_seconds)
    for m in started:
        seen = await _look(machine, m)
        if not seen or not seen["running"]:
            raise RuntimeError(tr("The new container stopped right after its start."))


async def _finish(
    machine: Linux, members: list[str], old: dict[str, str], moved: dict[str, Any]
) -> dict[str, Any]:
    for m in members:
        seen = await _look(machine, m)
        policy = ((seen or {}).get("labels") or {}).get(RESTART, "no")
        if policy == "always" and (seen or {}).get("restart") != policy:
            await machine.podman("update", f"--restart={policy}", m)
    for m in members:
        await machine.podman("rm", "--ignore", old[m])
    return moved


async def _back(machine: Linux, members: list[str], old: dict[str, str], owner: str) -> None:
    """Data first: while it is not back, nothing else is touched and the finding offers
    to finish."""
    await _owner(machine, "adopt_back", owner)
    for m in members:
        if not await _look(machine, old[m]):
            continue
        seen = await _look(machine, m)
        labels = (seen or {}).get("labels") or {}
        made = await machine._made_from(old[m])
        policy = labels.get(RESTART) or str((made or {}).get("restart") or "no")
        if seen is not None:
            await machine.podman("rm", "-f", m, check=False)
        await machine.podman("rename", old[m], m, check=False)
        if policy in agent_rules.RESTART_POLICIES:
            await machine.podman("update", f"--restart={policy}", m, check=False)
        # Without a new container the old one was never stopped: it stays as it is.
        if labels.get(RUNNING) == "1":
            await machine.podman("start", m, check=False, timeout=300)
