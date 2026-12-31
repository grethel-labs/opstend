"""Update an application: prove the new version on a copy, switch, or go back.

1. Back the application up.
2. Start the new version in a sealed sandbox on a copy of that data and run the
   checks. This is where a migration that fails, fails: the application is untouched.
3. Back up once more and leave it stopped, so that nothing is written in between.
4. Switch to the new version and check it.
5. If that fails, put back that last backup and the exact images it ran before.

Applications without data skip the backups; their new version is tried in an empty
sandbox.

An application a person stopped is updated too, and stays stopped: the new version is
tried on the copy as always, then its containers are created and not started. Its data
cannot change in between, so the first backup is the last one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from opstend import i18n
from opstend.adapters.runner import CommandError, Runner
from opstend.builder import trial as trials
from opstend.builder.image import BUILT
from opstend.core import inflight
from opstend.core.host_names import name_of
from opstend.core.jobs import NOTE, TookBack, Untouched
from opstend.core.models import NodeState
from opstend.i18n import joined, tr
from opstend.selfmanage import known_causes
from opstend.workloads import (
    apply_settings,
    backups,
    comeback,
    copying,
    manager,
    redefine,
    requirements,
    runtime_resume,
    sizing,
    stored_adapters,
    updates,
)
from opstend.workloads.backends import Unsupported, backend_for, traits_of
from opstend.workloads.backends.proxmox_lxc import LxcError
from opstend.workloads.backup_ops import BackupOps, explain
from opstend.workloads.backups import Backup, BackupKind, data_volumes
from opstend.workloads.catalog import Adapter, SettingType, sealed, secret_values
from opstend.workloads.models import NetworkPolicy, Workload, WorkloadState
from opstend.workloads.move import Side, _address
from opstend.workloads.registry import Registry
from opstend.workloads.updates import KIND, AppUpdates, Failure

log = logging.getLogger("opstend.updates")

OUTPUT_CHARS = 4000
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Podman says this for every one-off command of a read-only container: its /tmp is a
# tmpfs, which --volumes-from cannot take over (the one-off gets its own). Not the
# command's output.
_TMPFS_NOTE = re.compile(
    r'^time="[^"]*" level=warning msg="Unable to match volume /tmp from container [0-9a-f]+ '
    r'for volumes-from"\n?',
    re.M,
)


async def _available_mb(runner: Runner) -> int | None:
    """The memory a host has free right now, as its kernel counts it; None when unread."""
    try:
        res = await asyncio.wait_for(runner.run(["cat", "/proc/meminfo"], check=False), 5)
    except Exception as exc:  # a host that does not answer, however it fails
        log.info("could not read the free memory: %s", exc)
        return None
    found = re.search(r"^MemAvailable:\s+(\d+) kB$", res.stdout, re.M)
    return int(found[1]) // 1024 if res.code == 0 and found else None


class NotTried(Untouched):
    """The data could not be copied, because another node stayed away: nothing was tried,
    nothing changed, and nothing is known about the change. `reason` is for people."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            tr(
                "{reason} So the change could not be tried on a copy of the data first, and "
                "nothing was changed.",
                reason=reason,
            )
        )
        self.reason = reason


class NoMemoryNow(NotTried):
    """The server has no memory for a copy beside the running application just now. That
    passes: it is not counted against the version or towards giving up (`updates.TRIES`)."""


# What a copy takes beyond what the application holds at rest: its helpers and a first
# start. Free memory as the host counts it already includes what its cache gives back.
MEMORY_RESERVE_MB = 256


class NoVerdict(Untouched):
    """The same for an update: it says nothing against the new version."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            tr(
                "{reason} So the new version could not be tried on a copy of the data, and "
                "nothing was changed. This says nothing about the new version itself.",
                reason=reason,
            )
        )
        self.reason = reason


class NoMemoryVerdict(NoVerdict):
    """`NoMemoryNow` of an update."""


def _with(first: str, then: str) -> str:
    return joined([first, then], " ") if first else then


def versions(images: dict[str, str]) -> str:
    return ", ".join(f"{name} {updates.reference(image)[1]}" for name, image in images.items())


# States only a job at work gives an application.
_LEFT_HALF_WAY = frozenset({"updating", "moving", "deploying"})


def _trial_said(
    done: str,
    no_trial: str,
    sealed: bool,
    *,
    unproven: bool = False,
    offline: str = "",
    stopped: bool = False,
) -> str:
    """What a person reads at the end about the trial, "" where `done` says it all. A trial
    in a sealed copy is named: it had no way to the internet."""
    if no_trial:
        if stopped:
            return ""
        if offline:
            return tr(
                "{done} It was tried on a copy without the internet first; the copy did not "
                "pass ({reason}). This application needs the internet, so that says nothing "
                "certain, and it was updated as approved.",
                done=done,
                reason=offline.rstrip("."),
            )
        if unproven:  # there was a copy, and what it showed does not count
            return tr(
                "{done} No trial on a copy showed that it works; it was changed as a person "
                "approved: {why}",
                done=done,
                why=no_trial,
            )
        return tr(
            "{done} It was not tried on a copy first, as a person approved: {why}",
            done=done,
            why=no_trial,
        )
    if not sealed:
        return ""
    return tr("{done} It was tried on a copy that cannot reach the internet first.", done=done)


def _noted(result: dict[str, Any], note: str) -> dict[str, Any]:
    if note:
        result[NOTE] = joined([note, result[NOTE]], " ") if NOTE in result else note
    return result


class NotAsTried(RuntimeError):
    """What a review's trial ran cannot be installed: nothing is changed."""


class UpdateOps(BackupOps):
    # Asks whether a tag still points to what was approved (set by tests).
    registry: Registry | None = None

    # Why a changed secrets store does not take client addresses as it claims to
    # (`appaccess.client_address_problem`); set by the backend.
    client_address: Callable[[Workload], Awaitable[str]] | None = None

    def known(self, workload_id: str) -> AppUpdates | None:
        doc = self.store.get(KIND, workload_id)
        return AppUpdates.model_validate(doc) if doc else None

    async def _remember(self, found: AppUpdates) -> None:
        for kept in (*found.failed.values(), *found.interrupted.values()):
            kept.remember_texts("reason")
        await self.write(
            {"op": "put", "kind": KIND, "id": found.id, "data": found.model_dump(mode="json")}
        )

    async def _failed(
        self,
        workload_id: str,
        images: dict[str, str],
        reason: str,
        adapter: str = "",
        no_trial: bool = False,
    ) -> None:
        found = self.known(workload_id) or AppUpdates(id=workload_id)
        for key in redefine.version_keys(images, adapter):
            found.failed[key] = Failure(reason=reason, no_trial=no_trial)
            found.interrupted.pop(key, None)  # now something is known about it
        await self._remember(found)

    async def interrupted(
        self, workload_id: str, images: dict[str, str], reason: str, adapter: str = ""
    ) -> None:
        """A trial of this version could not take place: after `updates.TRIES` of them it
        is not tried again by itself."""
        found = self.known(workload_id) or AppUpdates(id=workload_id)
        for key in redefine.version_keys(images, adapter):
            before = found.interrupted.get(key)
            found.interrupted[key] = updates.Interruption(
                reason=reason, count=before.count + 1 if before else 1
            )
        await self._remember(found)

    async def _installed(self, workload_id: str, images: dict[str, str], adapter: str = "") -> None:
        found = self.known(workload_id)
        if found is None:
            return
        found.items = [i for i in found.items if images.get(i.service) != i.candidate]
        done = {f"{n} {i}" for n, i in images.items()}
        if adapter:
            done.add(redefine.failed_key(adapter))
        found.failed = {k: v for k, v in found.failed.items() if k not in done}
        found.interrupted = {k: v for k, v in found.interrupted.items() if k not in done}
        await self._remember(found)

    async def _from_source(
        self, current: Workload, images: dict[str, str]
    ) -> tuple[Workload, dict[str, str]]:
        """Build the release a person approved, on the application's own host: the
        application with the new images, and the images still to be pulled."""
        built = {n: i for n, i in images.items() if i.startswith(BUILT)}
        if not built:
            return current, images
        known = self.known(current.id)
        offered = {
            (i.commit, i.version)
            for i in (known.items if known else [])
            if i.commit and built.get(i.service) == i.candidate
        }
        adapter = redefine.definition(current, self.adapters().get(current.adapter or ""))
        if len(offered) != 1 or adapter is None or adapter.build is None or self.built is None:
            raise RuntimeError(
                tr(
                    "The preview is out of date: this release is no longer offered. Nothing "
                    "was changed; check for updates again and approve the new offer."
                )
            )
        commit, version = next(iter(offered))
        assert commit is not None  # noqa: S101 - only offers with a commit are taken
        made = await self.built.build_adapter(
            adapter, current.host_id or "", commit=commit, version=version
        )
        target = current.model_copy(deep=True)
        for service in target.services:
            if service.name in made:
                service.image = made[service.name].image
                service.image_id = made[service.name].image_id
        if target.definition is not None:
            target.definition["build"] = {
                **(target.definition.get("build") or {}),
                "commit": commit,
                "version": version,
            }
            for service in target.definition.get("services") or []:
                if service.get("name") in made:
                    service["image"] = made[service["name"]].image
                    service["image_id"] = made[service["name"]].image_id
        return target, {n: i for n, i in images.items() if n not in built}

    async def update(
        self,
        workload_id: str,
        images: dict[str, str],
        untried: bool = False,
        *,
        only_try: bool = False,
        inspect: trials.Inspect | None = None,
        without_trial: bool = False,
    ) -> dict[str, Any]:
        """Update to `images`, tried on a copy first. `untried`, `without_trial`: see `change`. `only_try`:
        a review (`workloads.reviews`): only the copy, see `change`."""
        current = self.updatable(workload_id)
        # The preview named exact images; a tag that moved since means another version.
        if moved := await updates.moved(images, self.registry or Registry()):
            raise RuntimeError(
                tr(
                    "The preview is out of date: {versions} now point to other images than "
                    "the ones approved. Nothing was changed; check for updates again and "
                    "approve the new offer.",
                    versions=", ".join(moved),
                )
            )

        await self._room_for_a_copy(current, untried)
        built, pulled = await self._from_source(current, images)
        try:
            target = updates.updated(built, pulled)
        except ValueError as exc:
            raise RuntimeError(i18n.said(exc)) from exc

        async def failed(reason: str, no_trial: bool) -> None:
            await self._failed(current.id, images, reason, no_trial=no_trial)

        result = await self._judged(
            current,
            target,
            images,
            done=tr("Updated: {versions}.", versions=versions(images)),
            not_on_copy=lambda reason: tr(
                "The new version did not work on a copy of the data, so nothing was changed: {reason}",
                reason=reason,
            ),
            not_for_real=lambda reason: tr(
                "The update failed on the real application; it runs the old version again: {error}",
                error=reason,
            ),
            failed=failed,
            untried=untried,
            only_try=only_try,
            inspect=inspect,
            without_trial=without_trial,
            blocks=True,
        )
        if not only_try:
            await self._installed(current.id, images)
        return result

    async def update_adapter(
        self,
        workload_id: str,
        found: Adapter | None,
        version: str,
        images: dict[str, str] | None,
        values: dict[str, Any] | None = None,
        untried: bool = False,
        *,
        only_try: bool = False,
        inspect: trials.Inspect | None = None,
        define_only: bool = False,
        without_trial: bool = False,
        tried: dict[str, str] | None = None,
        basis: str = "",
    ) -> dict[str, Any]:
        """Build the application again from a newer version of its adapter, on the same
        careful path as an update: tried on a copy of the data first, with the way out
        the new definition describes, then switched, checked, and put back on failure.

        `images` are the exact images of the preview; the update stops before anything
        changes when the offer is another one by now. `values` sets settings the caller
        knows (a slot's own); None skips comparing the images, for a caller whose
        preview covered the adapter's version (`vulnerability_data.https`).
        """
        current = (self.failed if define_only else self.updatable)(workload_id)
        if found is None or found.version != version or not redefine.is_newer(current, found):
            raise RuntimeError(
                tr(
                    "The preview is out of date: the catalog has another version of the "
                    "adapter by now. Nothing was changed; check for updates again and approve "
                    "the new offer."
                )
            )
        known = self.known(current.id)
        digests = known.adapter_digests if known else {}
        offered = redefine.offer(current, found, digests, *redefine.fleet_of(self.store))
        if offered is None or offered.blocked:
            raise RuntimeError(offered.blocked if offered else tr("Nothing would change."))
        if images is not None and offered.images != images:
            raise RuntimeError(
                tr(
                    "The preview is out of date: the adapter now names other images than the "
                    "ones approved. Nothing was changed; check for updates again and approve "
                    "the new offer."
                )
            )
        if moved := await updates.moved(offered.images, self.registry or Registry()):
            raise RuntimeError(
                tr(
                    "The preview is out of date: {versions} now point to other images than "
                    "the ones approved. Nothing was changed; check for updates again and "
                    "approve the new offer.",
                    versions=", ".join(moved),
                )
            )
        if tried and redefine.tried_basis(current, found) != basis:
            raise NotAsTried(
                tr(
                    "The application, its settings or the adapter changed since the trial. "
                    "Nothing was changed."
                )
            )
        await self._room_for_a_copy(current, untried)
        base = redefine.stored(current)
        # What the new version requires is asked of the host itself before anything is made.
        side, host = self.side(current.host_id or "")
        wanted, _ = redefine.rebuilt(current, found, base, digests=digests, values=values)
        await requirements.verify(wanted, host, side.runner, staying=True)
        made = await self._new_secrets(current, found, base, values or {})
        target, _notes = redefine.rebuilt(
            current, found, base, digests=digests, values=values, secret_ids=made
        )
        try:
            if tried:
                target = await self._as_tried(current, target, tried)
                built: dict[str, str] = {}
            else:
                target, built = await self._built_here(current, target, found)
        except Exception:
            for secret_id in made.values():
                await self.write({"op": "delete", "kind": "secret", "id": secret_id})
            raise

        if define_only:  # it did not install: the deploy step that follows makes it
            await self.write({"op": "put", "kind": "workload", "id": current.id,
                              "data": target.model_dump(mode="json")})  # fmt: skip
            return {}

        async def failed(reason: str, no_trial: bool) -> None:
            await self._failed(
                current.id, offered.images, reason, adapter=found.version, no_trial=no_trial
            )

        try:
            result = await self._judged(
                current,
                target,
                offered.images,
                found.version,
                done=tr("Updated to version {version} of its adapter.", version=found.version),
                not_on_copy=lambda reason: tr(
                    "The new version of the adapter did not work on a copy of the data, so "
                    "nothing was changed: {reason}",
                    reason=reason,
                ),
                not_for_real=lambda reason: tr(
                    "The update failed on the real application; it runs the old version again: {error}",
                    error=reason,
                ),
                failed=failed,
                way_out=target.network,
                untried=untried,
                only_try=only_try,
                inspect=inspect,
                without_trial=without_trial,
                blocks=True,
            )
        except Exception:
            for secret_id in made.values():
                await self.write({"op": "delete", "kind": "secret", "id": secret_id})
            raise
        if only_try:
            # The copy is gone; secrets made for the new version are made again when it
            # is taken over.
            for secret_id in made.values():
                await self.write({"op": "delete", "kind": "secret", "id": secret_id})
            sources = [s for s in target.services if redefine.from_source(s)]
            if sources and all(s.image_id for s in sources):
                result = {
                    **result,
                    "tried": {s.name: s.image_id for s in sources},
                    "basis": redefine.tried_basis(current, found),
                }
            return result
        await self._installed(current.id, offered.images, adapter=found.version)
        return {**result, "adapter": found.version, **({"built": built} if built else {})}

    async def _built_here(
        self, current: Workload, target: Workload, found: Adapter
    ) -> tuple[Workload, dict[str, str]]:
        """Before a new version of the adapter is tried: the images it builds from source
        are on the application's host. The image the offer named (by the ID its build
        made) is carried there from a host that has it; when no host has it any more, or
        it was never built, the adapter's commit is built there (a build of the same
        source already on that host is reused). Returns the application with those images
        and the image IDs it built here."""
        source = redefine.built_from(current, target, found)
        if source is None:
            return target, {}
        if self.built is None:
            raise RuntimeError(
                tr("This needs hosts that run OpsTend themselves (add them as hosts).")
            )
        host = current.host_id or ""
        wanted = {s.name: s for s in target.services if s.name in source["services"]}
        missing = []
        for name, service in wanted.items():
            if service.image_id:
                try:
                    await self.built.ensure(service.image_id, host)
                    continue
                except (RuntimeError, OSError, CommandError) as exc:
                    log.info("%s is built again on %s: %s", service.image_id, host, exc)
            missing.append(name)
        if not missing:
            return target, {}
        made = await self.built.build_adapter(found, host)
        for service in target.services:
            if service.name in missing and service.name in made:
                service.image = made[service.name].image
                service.image_id = made[service.name].image_id
        for service in (target.definition or {}).get("services") or []:
            if service.get("name") in missing and service["name"] in made:
                service["image"] = made[service["name"]].image
                service["image_id"] = made[service["name"]].image_id
        return target, {n: made[n].image_id for n in missing if n in made}

    async def _as_tried(
        self, current: Workload, target: Workload, tried: dict[str, str]
    ) -> Workload:
        """`target` with exactly the images the trial ran, by their IDs, on the
        application's host: carried there if need be, and never built again."""
        gone = tr(
            "The image the trial ran is not to be had any more. Nothing was built and "
            "nothing was changed."
        )
        sources = {s.name: s for s in target.services if redefine.from_source(s)}
        if self.built is None or set(sources) != set(tried):
            raise NotAsTried(gone)
        for name, image_id in tried.items():
            record = self.built.get(image_id)
            if record is None:
                raise NotAsTried(gone)
            try:
                await self.built.ensure(image_id, current.host_id or "")
            except (RuntimeError, OSError, CommandError) as exc:
                log.info("%s cannot be had any more: %s", image_id, exc)
                raise NotAsTried(gone) from exc
            sources[name].image, sources[name].image_id = record.image, image_id
        for service in (target.definition or {}).get("services") or []:
            if service.get("name") in tried:
                chosen = sources[service["name"]]
                service["image"], service["image_id"] = chosen.image, chosen.image_id
        return target

    async def _new_secrets(
        self, current: Workload, found: Adapter, base: Adapter | None, values: dict[str, Any]
    ) -> dict[str, str]:
        """Store the secrets a new version of the adapter has that the application does
        not hold yet: made up, composed from other settings, or a person's user name
        stored in the clear by an earlier version of OpsTend. Returns their ids."""
        found = sealed(found, current.subscriptions, current.secrets)
        held = {
            s.name: redefine.held_secret(current, s, None)
            for s in found.settings
            if s.type == SettingType.SECRET
        }
        before = {s.name: s for s in base.settings} if base else {}
        for name in held:
            if not held[name] and name in before:
                setting = next(s for s in found.settings if s.name == name)
                held[name] = redefine.held_secret(current, setting, before[name])
        wanted = [
            s for s in found.settings
            if s.type == SettingType.SECRET and not held[s.name]
            and (s.generate or s.template or s.name in current.settings)
        ]  # fmt: skip
        if not wanted:
            return {}
        provided = {
            name: await asyncio.to_thread(self.vault.reveal, sid)
            for name, sid in held.items()
            if sid
        }
        provided.update({s.name: str(current.settings[s.name])
                         for s in wanted if s.name in current.settings})  # fmt: skip
        plain = {**current.settings, **values}
        made_up = secret_values(found, plain, provided)
        out: dict[str, str] = {}
        for setting in wanted:
            sid = manager.new_secret_id(current.id, setting.name)
            doc = await asyncio.to_thread(
                self.vault.seal,
                sid,
                made_up[setting.name],
                label=f"{current.name}: {setting.name}",
                owner=f"workload/{current.id}",
            )
            await self.write({"op": "put", "kind": "secret", "id": sid, "data": doc})
            out[setting.name] = sid
        return out

    async def use_image(self, workload_id: str, images: dict[str, str]) -> dict[str, Any]:
        """Run services from other images, on the same careful path as an update. An
        update only ever changes the version; which other image is acceptable is for
        the caller to have checked (the public entry does, see `opstend.entry.image`).
        """
        current = self.running(workload_id)
        target = current.model_copy(deep=True)
        services = {s.name: s for s in target.services}
        for name, image in images.items():
            if name not in services:
                raise RuntimeError(tr("The application has no service {service}.", service=name))
            services[name].image = image

        async def failed(_reason: str, _no_trial: bool) -> None:
            return None

        return await self.change(
            current,
            target,
            done=tr("The chosen image is in use."),
            not_on_copy=lambda reason: tr(
                "The image did not work on a copy of the data, so nothing was changed: {reason}",
                reason=reason,
            ),
            not_for_real=lambda reason: tr(
                "Switching the image failed on the real application; it runs the "
                "previous image again: {error}",
                error=reason,
            ),
            failed=failed,
        )

    async def configure(
        self,
        current: Workload,
        target: Workload,
        *,
        way_out: NetworkPolicy | None = None,
        untried: bool = False,
        skip: str = "",
        suspect: str = "",
        lowers: bool = False,
        unshown: str = "",
    ) -> dict[str, Any]:
        """Switch to new settings, on the same careful path as an update. `skip`: why no
        copy is tried, in a step a person approved. `suspect`: what most likely is the
        reason should it fail. `lowers` and `unshown`: see `change`."""

        async def failed(_reason: str, _no_trial: bool) -> None:
            return None

        return await self.change(
            current,
            target,
            done=tr("The new settings are in use."),
            not_on_copy=lambda reason: _with(
                suspect,
                tr(
                    "With these settings it did not work on a copy of the data, so nothing was changed: {reason}",
                    reason=reason,
                ),
            ),
            not_for_real=lambda reason: _with(
                suspect,
                tr(
                    "With these settings it failed for real; it runs as before: {error}",
                    error=reason,
                ),
            ),
            failed=failed,
            way_out=way_out,
            untried=untried,
            skip=skip,
            lowers=lowers,
            unshown=unshown,
        )

    async def repoint(self, current: Workload, target: Workload) -> dict[str, Any]:
        """Publish it on other host ports: its containers are stopped and made anew, and
        the ports are asked to answer. No copy and no backup: its data is not touched.
        Where a port does not answer, the ports of before come back and are asked too."""
        side, _host = self.side(current.host_id or "")
        current.pins = {**current.pins, **await updates.pins(current, side.runner)}
        await self._put(current)
        target.pins = dict(current.pins)
        await self._prepared(target, missing=False)
        await self._mark(current, target, running=True, backup=None)
        try:
            await self._state(current.id, WorkloadState.UPDATING)
            await self._switch(current, target)
        except asyncio.CancelledError:
            if inflight.ended():
                await inflight.to_the_end(self._go_back(target, current, None))
            raise
        except Exception as exc:
            log.warning("changing the ports of %s failed, going back: %s", current.id, exc)
            await self._go_back(target, current, None)
            raise TookBack(
                tr(
                    "The new port did not work, so it is published as before: {error}",
                    error=i18n.said(exc, 300),
                )
            ) from exc
        await comeback.clear(self.write, current.id)
        done = tr("The new ports are in use. The data was not touched.")

        async def keep() -> None:
            target.tests = await manager.smoke_tests(target, side.runner, vault=self.vault)
            target.state = WorkloadState.RUNNING
            target.message = ""  # the job says it; this would outlast a later way back
            target.i18n.pop("message", None)
            await self._put(target)

        await inflight.past_return(keep())
        return {"note": done}

    def running(self, workload_id: str) -> Workload:
        current = self.workload(workload_id)
        if current.state != WorkloadState.RUNNING:
            raise RuntimeError(tr("Only a running application can be changed like this."))
        return current

    def failed(self, workload_id: str) -> Workload:
        """An application that is corrected before it is deployed again."""
        current = self.workload(workload_id)
        if current.state != WorkloadState.FAILED:
            raise RuntimeError(tr("Only an application that has failed is deployed again."))
        return current

    def updatable(self, workload_id: str) -> Workload:
        """An application an update may change: one that runs, or one that is stopped."""
        current = self.workload(workload_id)
        return current if current.state == WorkloadState.STOPPED else self.running(workload_id)

    async def _memory_short(self, current: Workload, stoppable: bool) -> str:
        """Why a copy does not fit beside the running application just now, "" where it
        does or that cannot be told: only Podman says what its containers hold. Both
        numbers are read now. `stoppable`: the change can also be made while it is stopped."""
        # With a machine of its own, the copy gets another one: what that leaves is not read.
        if current.state != WorkloadState.RUNNING or traits_of(current.runtime).own_machine:
            return ""
        side, host = self.side(current.host_id or "")
        used = await sizing.used_now(side.runner, current)
        free = await _available_mb(side.runner)
        if free is None or set(used) != {s.name for s in current.services}:
            return ""
        holds = sum(used.values())
        if free >= holds + MEMORY_RESERVE_MB:
            return ""
        said = {"host": host.name, "free": free, "name": current.name, "used": holds}
        if stoppable:
            return tr(
                "{host} has {free} MB of memory free and {name} holds {used} MB, so there is "
                "no room for a copy to try it on. Free memory on {host}, or stop {name}, "
                "update it and start it again.",
                **said,
            )
        return tr(
            "{host} has {free} MB of memory free and {name} holds {used} MB, so there is no "
            "room for a copy to try it on. Free memory on {host} and try again.",
            **said,
        )

    async def _room_for_a_copy(self, current: Workload, untried: bool) -> None:
        """Asked before an update builds or loads anything."""
        if not untried and (short := await self._memory_short(current, stoppable=True)):
            raise NoMemoryVerdict(short)

    async def _say_if_limits_exceed(
        self, current: Workload, target: Workload, side: Side, host: str
    ) -> None:
        if self.say is None or current.state != WorkloadState.RUNNING:
            return
        free = await _available_mb(side.runner)
        if free is not None and target.resources.memory_mb > free:
            await self.say(
                tr(
                    "A copy that used all it may would not fit in the free memory of {host}. "
                    "It is tried all the same.",
                    host=host,
                ),
                None,
            )

    async def _judged(
        self,
        current: Workload,
        target: Workload,
        images: dict[str, str],
        adapter: str = "",
        **how: Any,
    ) -> dict[str, Any]:
        """`change` to a new version. Where it could not be tried, the version is not
        remembered as one that did not work. A review counts that itself: what it tries
        may be a draft for the version offered."""
        try:
            return await self.change(current, target, **how)
        except NoMemoryNow as exc:
            raise NoMemoryVerdict(exc.reason) from exc
        except NotTried as exc:
            if not how.get("only_try"):
                await self.interrupted(current.id, images, exc.reason, adapter)
            raise NoVerdict(exc.reason) from exc

    async def change(
        self,
        current: Workload,
        target: Workload,
        *,
        done: str,
        not_on_copy: Callable[[str], str],
        not_for_real: Callable[[str], str],
        failed: Callable[[str, bool], Awaitable[None]],
        way_out: NetworkPolicy | None = None,
        untried: bool = False,
        only_try: bool = False,
        inspect: trials.Inspect | None = None,
        without_trial: bool = False,
        blocks: bool = False,
        skip: str = "",
        lowers: bool = False,
        unshown: str = "",
    ) -> dict[str, Any]:
        """Prove `target` on a copy of the data, switch to it, or go back to `current`.
        The copy reaches what `current` may reach, or `way_out` when given: the network
        policy of a new definition, which the copy needs to work as it describes.

        `NotTried` when the data could not be copied because another node stayed away.

        A copy whose downloads cannot be staged beside the application (no room for them
        a second time) cannot be tried. Then nothing changes, and `failed` hears that no
        trial was possible, unless `untried`: a person approved the change without its
        trial (`jobs.PERSON`). The backup right before the switch stays the way back.

        In Proxmox containers, `without_trial` (the button of that name, pressed by a
        person) makes no copy at all. A sealed copy that did not pass stops an update
        (`blocks`); other changes have no such button, so they go on and say so. The backup
        right before is the way back.

        `only_try` (a review): the copy only, and nothing else changes. `inspect` runs
        while the copy is up (probes).

        `lowers`: a service gets less memory. A copy that ran and did not pass then stops
        the change, whatever else could explain it: too little memory does not crash, it
        stalls, and the running application would stand until the checks give up.
        `unshown`: why it may not go ahead where no copy was tried at all, "" where it
        may (`sizing.unshown`).

        Returns `{"outcome", "no_trial"}`; `failed` is not
        called, since nothing was attempted on the application.
        """
        side, host = self.side(current.host_id or "")
        stopped = current.state == WorkloadState.STOPPED
        # Asked first, so that nothing is touched where the answer is no.
        gap = (skip if untried else "") or backups.no_sandbox(current)
        if not gap and (short := await self._memory_short(current, stoppable=False)):
            if not untried:
                raise NoMemoryNow(short)
            gap = short  # a person said yes to a change without its trial
        elif not gap:
            await self._say_if_limits_exceed(current, target, side, host.name)
        # Going back means these exact images, not whatever their tags point to later.
        current.pins = {**current.pins, **await updates.pins(current, side.runner)}
        await self._put(current)
        # Services whose image stays keep running exactly the same bytes.
        images = {s.name: s.image for s in current.services}
        kept = {
            s.name: current.pins[s.name]
            for s in target.services
            if s.name in current.pins and images.get(s.name) == s.image
        }
        # A new version approved by its digest: exactly that image is pulled.
        approved = {
            name: pin
            for name, pin in target.pins.items()
            if name not in kept and pin != current.pins.get(name)
        }
        target.pins = {**kept, **approved}
        has_data = bool(data_volumes(current))
        inspect = self._applied_first(target, inspect)
        sealed = backups.sealed_copy(current)
        if sealed and without_trial and untried and not only_try:
            gap = tr("It was asked for without a trial.")

        proof: Backup | None = None
        # Without a trial a copy is only the way back of a stopped application: a running
        # one gets that from the backup right before the switch, so it stands only once.
        no_copy = bool(gap) and (only_try or not untried or not stopped)
        try:
            if has_data and not no_copy:
                proof = await self._copied(current.id)
            if gap:
                outcome = trials.Outcome(ok=True)  # nothing was tried: `no_trial` says so
            elif proof is not None:
                try:
                    outcome = await self.rehearse(
                        proof, target, way_out, partial=True, inspect=inspect
                    )
                finally:
                    if only_try:
                        await self.discard(proof.id)
            else:
                outcome = await self._try_without_data(current, target, side, way_out, inspect)
        except apply_settings.ApplyFailed as exc:
            # The copy took the new value of a setting passed on through an action: not.
            if proof is not None and not only_try:
                await self.discard(proof.id)
            await failed(i18n.said(exc), False)
            raise Untouched(not_on_copy(i18n.said(exc))) from None
        if outcome.interrupted:
            raise NotTried(outcome.error)
        if lowers and not gap and not outcome.ok and not outcome.unmade:
            reason = explain(outcome)
            if sealed and outcome.offline:
                way = tr(
                    "The copy has no way to the internet, so it may have failed for that "
                    "alone. For less memory, move the application to Podman, change it there "
                    "and move it back."
                )
                reason = joined([reason, way], " ")
            await failed(reason, False)
            raise Untouched(not_on_copy(reason), {"trial": self._kept(outcome, target)})
        no_trial = gap or (backups.not_staged(outcome.not_staged) if outcome.not_staged else "")
        unproven = bool(outcome.impossible)
        offline = outcome.offline if blocks else ""  # an update is told in its own words
        if outcome.impossible:  # nothing was proven either way: `no_trial` says so
            no_trial, outcome = outcome.impossible, trials.Outcome(ok=True)
        if only_try:
            return {"outcome": outcome, "no_trial": no_trial}
        if sealed and not blocks and untried and not outcome.ok:
            unproven = True
            no_trial = tr(
                "The trial on a sealed copy did not pass: {reason}", reason=explain(outcome)
            )
            outcome = trials.Outcome(ok=True)
        if no_trial and not untried:
            await failed(no_trial, True)
            raise RuntimeError(
                tr(
                    "No trial on a copy was possible, so nothing was changed: {reason}",
                    reason=no_trial,
                )
            )
        if not outcome.ok:
            reason = explain(outcome)
            await failed(reason, sealed)  # sealed: offers "Update without a trial"
            raise Untouched(not_on_copy(reason), {"trial": self._kept(outcome, target)})
        if no_trial and unshown:
            reason = joined([no_trial, unshown], " ")
            await failed(reason, False)
            raise Untouched(
                tr("No trial on a copy was possible, so nothing was changed: {reason}",
                   reason=reason)
            )  # fmt: skip
        if no_trial:
            log.info("%s changes without a trial on a copy, as approved: %s", current.id, no_trial)

        if stopped:
            await self._switch_stopped(current, target, done, failed)
            await self.prune(target)
            return _noted(
                {
                    "backup": proof.id if proof else None,
                    "tried": not no_trial,
                    "not_staged": outcome.not_staged,
                    **self.kept_here(proof),
                },
                _trial_said(
                    done, no_trial, sealed, unproven=unproven, offline=offline, stopped=True
                ),
            )
        final: Backup | None = None
        switching = False
        # While it still runs: what cannot be downloaded changes nothing.
        await self._prepared(target, missing=False)
        # Before anything stops: the copy leaves it stopped.
        await self._mark(current, target, running=True, backup=None)
        try:
            if has_data:
                final = await self._copied(current.id, leave_stopped=True)
            await self._state(current.id, WorkloadState.UPDATING)
            await self._mark(current, target, running=True, backup=final)
            switching = True
            await self._switch(current, target)
        except asyncio.CancelledError:
            if inflight.ended():  # not when the service stops: the next one sees to that
                if switching:
                    await inflight.to_the_end(self._go_back(target, current, final))
                else:  # the last copy may have left it stopped
                    await inflight.to_the_end(self._start_again(current, side))
                    await comeback.clear(self.write, current.id)
            raise
        except Exception as exc:
            if not switching:
                await comeback.clear(self.write, current.id)  # it was left as it was
                raise
            log.warning("changing %s failed, going back: %s", current.id, exc)
            await self._go_back(target, current, final)
            reason = i18n.said(exc, 300)
            await failed(reason, False)
            raise TookBack(not_for_real(reason)) from exc

        await comeback.clear(self.write, current.id)

        async def keep() -> None:  # it runs: what is left to say of it
            target.pins = {**target.pins, **await updates.pins(target, side.runner)}
            # The checks of the new definition, run: stored unrun they read as failed.
            target.tests = await manager.smoke_tests(target, side.runner, vault=self.vault)
            target.state = WorkloadState.RUNNING
            target.message = done
            target.i18n.pop("message", None)
            target.remember_texts("message")
            await self._put(target)

        await inflight.past_return(keep())
        if proof is not None:
            # The one made right before switching is newer; one copy of before is enough.
            await self.discard(proof.id)
        await self.prune(target)
        result: dict[str, Any] = {
            "backup": final.id if final else None,
            "tried": not no_trial,
            "not_staged": outcome.not_staged,
            **self.kept_here(final),
        }
        said = _trial_said(done, no_trial, sealed, unproven=unproven, offline=offline)
        return _noted(result, said)

    async def _start_again(self, current: Workload, side: Side) -> None:
        """Start what a change that did not begin had stopped."""
        backend = backend_for(current)
        await backend.start_all(
            side.runner, backend.units(current), current.network_name, check=False
        )
        await self._state(current.id, WorkloadState.RUNNING)

    async def _copied(self, workload_id: str, leave_stopped: bool = False) -> Backup:
        """The backup before a change. One that failed left the application as it was."""
        try:
            return await self.backup(
                workload_id,
                BackupKind.BEFORE_UPDATE,
                leave_stopped=leave_stopped,
                then=WorkloadState.UPDATING if leave_stopped else None,
            )
        except copying.Interrupted as exc:
            raise NotTried(i18n.said(exc)) from exc

    async def _switch_stopped(
        self,
        current: Workload,
        target: Workload,
        done: str,
        failed: Callable[[str, bool], Awaitable[None]],
    ) -> None:
        """Create the containers of `target` in place of those of `current`, without
        starting any. Nothing of the new version touched the data, so going back is
        creating the old containers again."""
        await self._prepared(target, missing=False, start=False, restart="no")
        await self._mark(current, target, running=False, backup=None)
        await self._state(current.id, WorkloadState.UPDATING)
        try:
            await self._create_stopped(current, target)
        except asyncio.CancelledError:
            if inflight.ended():

                async def as_before() -> None:
                    await self._create_stopped(target, current)
                    await self._put(current)
                    await comeback.clear(self.write, current.id)

                await inflight.to_the_end(as_before())
            raise
        except Exception as exc:
            log.warning("changing the stopped %s failed, going back: %s", current.id, exc)
            reason = i18n.said(exc, 300)
            await failed(reason, False)
            try:
                await self._create_stopped(target, current)
            except Exception as again:
                message = tr("The update failed, and so did going back.")
                await self._state(current.id, WorkloadState.FAILED, message)
                await comeback.left_to_a_person(self.write, self.store, current.id)
                raise RuntimeError(message) from again
            await self._put(current)
            await comeback.clear(self.write, current.id)
            raise RuntimeError(
                tr(
                    "The new version could not be set up; the application keeps the old one "
                    "and stays stopped: {error}",
                    error=reason,
                )
            ) from exc
        await comeback.clear(self.write, current.id)
        target.state = WorkloadState.STOPPED
        target.keep_stopped = current.keep_stopped
        # What its checks said of the new version on the copy is on the job; its own run
        # after it was started.
        target.message = tr("{done} It was stopped and stays stopped.", done=done)
        target.i18n.pop("message", None)
        target.remember_texts("message")
        await self._put(target)

    async def _create_stopped(self, current: Workload, target: Workload) -> None:
        backend, plan, side = await self._prepared(
            target, missing=True, start=False, restart="no"
        )  # as after a stop: a restart of the machine does not start it either
        await backend.remove(current, side.runner, purge=False)
        await backend.execute(plan, side.runner, self.vault)
        await self._pass_on(target, later=True)

    async def _mark(
        self, current: Workload, target: Workload, *, running: bool, backup: Backup | None
    ) -> None:
        """What a job about to replace `current` leaves, so that it can be brought back."""
        await comeback.keep_left(self.write, self.store, current.id)
        await comeback.put(
            self.write,
            comeback.Mark(
                id=current.id,
                key=inflight.key(),
                host_id=target.host_id or "",
                before=current.model_dump(mode="json"),
                after=target.model_dump(mode="json"),
                was_running=running,
                was_well=current.state != WorkloadState.FAILED,
                # Containers made without being started write nothing into the data.
                has_data=running and bool(data_volumes(current)),
                backup=backup.id if backup else None,
            ),
        )

    async def recover(
        self,
        busy: set[str],
        *,
        running: Callable[[], set[str]] | None = None,
        held: set[str] | None = None,
    ) -> None:
        """Also bring back what a job that is gone had taken down (`comeback`), and say
        of one an earlier version left half way that it was cut off."""
        kinds = (comeback.KIND, comeback.RUNTIME)
        left = [m for kind in kinds for m in self.store.list(kind)]
        marked = {str(m["id"]) for m in left if not m.get("cleanup")}
        await super().recover(busy | {f"workload/{x}" for x in marked})
        running = running or (lambda: busy)
        held = set() if held is None else held
        for cut in map(comeback.Mark.model_validate, self.store.list(comeback.RUNTIME)):
            if not cut.asks and f"workload/{cut.id}" not in running():
                await comeback.job_says(self, cut)
        await comeback.settle(
            self.store, self.write, running, held, self._quiet, self.come_back, self._tell
        )
        for mark in self.store.list(comeback.KIND):
            if mark.get("cleanup") and self._left(str(mark["other"])):
                await comeback.clear(self.write, str(mark["id"]))  # nothing to reach any more
        await comeback.settle_left(
            self.store, self.write, running, held, self._quiet, self.come_back
        )
        for kept in map(comeback.Mark.model_validate, self.store.list(comeback.LEFT)):
            if self._left(kept.other):  # nothing to reach any more
                gone = {"op": "delete", "kind": comeback.LEFT, "id": comeback.left_id(kept)}
                await self.write(gone)
        busy = running()
        for doc in self.store.list("workload"):
            ident = str(doc["id"])
            if (
                doc.get("state") not in _LEFT_HALF_WAY
                or f"workload/{ident}" in busy
                or ident in marked
                or doc.get("environment") == "sandbox"
                or self.store.get("relocation", ident)  # it has its own way back
            ):
                continue
            message = tr(
                "The job that was changing this application was cut off. Check whether it "
                "runs, then deploy it again or restore a backup."
            )
            await self._state(ident, WorkloadState.FAILED, message)

    async def _quiet(self, mark: comeback.Mark) -> bool | None:
        answers: list[bool | None] = []
        # A move acts on two machines: both have to show it.
        if mark.other and mark.phase == comeback.Phase.STARTED:
            # It runs on the new host: all a late command can still do is remove the old.
            return True
        # A change of the runtime may have made a new place on another computer (a VM).
        new = str(mark.after.get("host_id") or "") if mark.runtime_change else ""
        for host_id in dict.fromkeys(h for h in (mark.host_id, mark.other, new) if h):
            if mark.off and host_id == new:
                continue  # seen off by its server: nothing runs there
            if self._left(host_id):
                answers.append(None)  # it cannot be shown any more: not waited for
                continue
            try:
                runner = self.side(host_id)[0].runner
            except Exception:  # out of reach
                found: bool | None = False
            else:
                found = await comeback.quiet(runner, mark)
            if found is False and host_id == new != mark.host_id:
                found = None  # a VM that does not answer: a person may have it switched off
            answers.append(found)
        if False in answers:
            return False
        return None if None in answers else True

    def _left(self, host_id: str) -> bool:
        """Whether a machine is not in the fleet any more."""
        if self.store.get("host", host_id) is None:
            return True
        states = [n.get("state") for n in self.store.list("node") if n.get("host_id") == host_id]
        return bool(states) and all(s == NodeState.LEFT for s in states)

    async def _tell(self, mark: comeback.Mark, why: str) -> None:
        said = {
            "waiting": tr(
                "A job that changed this application was cut off. OpsTend brings it back "
                "as soon as it is sure that nothing of that job runs any more."
            ),
            "unproven": tr(
                "A job that changed this application was cut off, and OpsTend cannot make "
                "sure that nothing of it still runs. Check that on its computer, then "
                "deploy the application again."
            ),
            "ask": tr(
                "A job that changed this application was cut off while its data may have "
                "been half changed. Nothing was started. Restore a backup."
            ),
            "failed": tr(
                "A job that changed this application was cut off, and bringing it back "
                "failed. Deploy it again or restore a backup."
            ),
        }[why]
        if self.store.get(comeback.RUNTIME, mark.id):
            if why == "waiting":
                return
            held = comeback.check_both()
            offer = tr("Decide under Jobs and log where it runs.")
            if await self._runs_as_before(mark):
                still = tr(
                    "A move was cut off. It still runs as before, with its data. It is not "
                    "moved again: a copy of it may exist at the other place. Check it there."
                )
                await self._state(
                    mark.id, WorkloadState(mark.before["state"]), joined([still, offer], " ")
                )
            else:
                await self._state(mark.id, WorkloadState.FAILED, joined([held, offer], " "))
            await comeback.job_says(self, mark, offer)
            return
        # From the mark at hand: it is noted as asking only after this was said.
        half = mark if mark.phase == comeback.Phase.WRITING and not mark.runtime_change else None
        if half and why != "waiting" and self.store.get("backup", half.backup or ""):
            when = self.record(half.backup or "").created_at
            said = tr(
                "A job that changed this application was cut off while its data may have "
                "been half changed. Restore the backup of {when:%Y-%m-%d %H:%M}: it holds "
                "the state from before the job.",
                when=when,
            )
            if why == "unproven":
                said = tr(
                    "A job that changed this application was cut off while its data may "
                    "have been half changed, and OpsTend cannot make sure that nothing of "
                    "it still runs. Check that on its computer, then restore the backup of "
                    "{when:%Y-%m-%d %H:%M}: it holds the state from before the job.",
                    when=when,
                )
        if half and why in ("ask", "failed"):
            await self._take_down(mark)
        if mark.other:
            old, new = name_of(self.store, mark.host_id), name_of(self.store, mark.other)
            # Deploying or restoring could run it a second time: only Restart is named.
            said = (
                tr(
                    "A move of this application was cut off. OpsTend brings it back on {old} "
                    "as soon as it reaches {old} and {new} and is sure nothing of the move "
                    "still runs there. If {new} does not come back, make sure nothing of the "
                    "application runs there, then press Restart.",
                    old=old,
                    new=new,
                )
                if why == "waiting"
                else tr(
                    "A move of this application was cut off, and OpsTend could not bring it "
                    "back to one place. Make sure nothing of it runs on {new}, then press "
                    "Restart: it starts on {old}.",
                    old=old,
                    new=new,
                )
            )
        doc = self.store.get("workload", mark.id)
        if doc and doc.get("message") != said:
            state = WorkloadState(doc["state"] if why == "waiting" else WorkloadState.FAILED)
            await self._state(mark.id, state, said)

    async def _runs_as_before(self, mark: comeback.Mark) -> bool:
        """Whether all of the application runs where it was before the job."""
        if not mark.was_running:
            return False
        try:
            w = Workload.model_validate(mark.before)
            names = backend_for(w).units(w)
            runner = self.side(mark.host_id)[0].runner
            found = await backend_for(w).states(runner, names, timeout=30)
        except Exception:
            log.info("could not see whether %s runs", mark.id, exc_info=True)
            return False
        return all(name in found and found[name].running for name in names)

    async def _take_down(self, mark: comeback.Mark) -> None:
        """Containers of half written data go, their volumes stay: a restart of the
        computer would start them again. Both of what the job found and what it made."""
        for doc in (mark.before, mark.after):
            w = Workload.model_validate(doc)
            try:
                runner = self.side(mark.host_id)[0].runner
                await backend_for(w).remove(w, runner, purge=False)
            except Exception:
                log.warning("could not take %s down", mark.id, exc_info=True)

    async def _come_back_from_move(self, action: comeback.Action, mark: comeback.Mark) -> None:
        before = Workload.model_validate(mark.before)
        after = Workload.model_validate(mark.after)
        if action == comeback.Action.MOVE_FINISH:
            try:  # they do not start by themselves: an old host out of reach holds nothing up
                source = self.side(mark.host_id)[0]
                await backend_for(before).remove(before, source.runner, purge=False)
            except Exception:
                log.warning("the old containers of %s stay", mark.id, exc_info=True)
            after.state = before.state
            after.message = tr("Moved.") if mark.was_running else tr("Moved while stopped.")
            after.i18n.pop("message", None)
            after.remember_texts("message")
            await self._put(after)
            return
        source = self.side(mark.host_id)[0]
        # The copy on the target first, and seen gone: the application never runs twice.
        if mark.other != mark.host_id:
            await self._remove_copy(mark, data=not mark.ran)
        if before.address:
            await _address(source.runner, "add", before.address, check=False)
        if mark.was_running:
            backend = backend_for(before)
            await self.policy(before, source.runner, backend.units(before), "always")
            await backend.start_all(source.runner, backend.units(before), before.network_name)
        why = tr(
            "The move was cut off. The application is on its old host, as before; move it again."
        )
        if mark.ran and mark.other != mark.host_id:
            kept = tr(
                "What the copy on {host} had written was kept there; moving the application "
                "there again overwrites it.",
                host=name_of(self.store, mark.other),
            )
            why = joined([why, kept], " ")
        before.message = why
        before.i18n.pop("message", None)
        before.remember_texts("message")
        await self._put(before)

    async def _remove_copy(self, mark: comeback.Mark, *, data: bool = True) -> None:
        """What a cut-off move made on the other host goes, and is seen gone. `data`: its
        volumes too; kept where it may have been in use."""
        after = Workload.model_validate(mark.after)
        there = self.side(mark.other)[0]
        backend = backend_for(after)
        await backend.remove(after, there.runner, purge=data)
        if await backend.states(there.runner, backend.units(after), timeout=60, strict=True):
            raise RuntimeError(tr("The copy on the new host could not be removed."))
        if after.address:
            await _address(there.runner, "remove", after.address, check=False)

    async def come_back(self, action: comeback.Action, mark: comeback.Mark) -> None:
        """Bring back what a job that is gone had taken down (`comeback.settle`)."""
        # Not refused where this version cannot read the definition (#1068), unlike the
        # steps of a job: this only finishes what was already begun, and refusing it
        # would leave the application down. It is said in the log.
        if action != comeback.Action.CLEAN and (
            unreadable := stored_adapters.refusal(self.store, mark.id)
        ):
            log.warning("%s is brought back all the same: %s", mark.id, unreadable)
        if action == comeback.Action.RUNTIME:
            await runtime_resume.settle(self, mark)
            return
        if action == comeback.Action.CLEAN:
            await self._remove_copy(mark, data=False)
            said = tr(
                "A copy left by a cut-off move on {host} was removed; its data there was "
                "kept. Moving the application there again overwrites it.",
                host=name_of(self.store, mark.other),
            )
            state = WorkloadState((self.store.get("workload", mark.id) or {})["state"])
            await self._state(mark.id, state, said)
            return
        if action in (comeback.Action.MOVE_BACK, comeback.Action.MOVE_FINISH):
            await self._come_back_from_move(action, mark)
            return
        before = Workload.model_validate(mark.before)
        after = Workload.model_validate(mark.after)
        if action == comeback.Action.RESTORE_BACKUP:
            record = self.record(mark.backup or "")
            await self._replace(
                after, before, record, self.storage(record), back=True, check=mark.was_well
            )
        elif mark.was_running:
            await self._switch(after, before, back=True)
        else:
            await self._create_stopped(after, before)
        if action == comeback.Action.RESTORE_BACKUP and not mark.was_running:
            await self._stop_all(before)  # what was stopped stays stopped
        if before.state != WorkloadState.FAILED or not mark.was_running:
            # One that had failed stays marked so, though its containers run again.
            before.state = WorkloadState.RUNNING if mark.was_running else WorkloadState.STOPPED
        # Not what was said of it before the job: what happened since.
        before.message = tr(
            "A job that changed this application was cut off. The application was brought "
            "back as it was before; run the job again."
        )
        before.i18n.pop("message", None)
        before.remember_texts("message")
        await self._put(before)

    async def _stop_all(self, w: Workload) -> None:
        backend, runner = backend_for(w), self.side(w.host_id or "")[0].runner
        for name in reversed(backend.units(w)):
            await backend.stop(runner, [name], grace=30, timeout=90, check=False)
        await self.policy(w, runner, backend.units(w), "no")

    def _kept(self, outcome: trials.Outcome, target: Workload) -> dict[str, Any]:
        """What the job keeps of a copy that did not work (`trial.attachment`), with what
        its cause depends on, so that self-management does not try the same again before
        one of them changed (`selfmanage.known_causes`)."""
        kept = trials.attachment(outcome)
        if "cause" in kept:
            kept["cause"]["inputs"] = known_causes.inputs(self.store, target)
        return kept

    async def _put(self, w: Workload) -> None:
        await self.write(
            {"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")}
        )

    async def run_command(self, workload_id: str, command: list[str], service: str) -> str:
        """One maintenance command in a one-off container beside the service."""
        w = self.running(workload_id)
        found = next((s for s in w.services if s.name == service), None)
        if found is None:
            raise RuntimeError(tr("The application has no service {service}.", service=service))
        side, _host = self.side(w.host_id or "")
        backend = backend_for(w)
        inside = getattr(backend, "run_one_off", None)
        if inside is not None:  # a Proxmox container: inside the running one, nothing beside
            result = await inside(side.runner, w.container(service), command, timeout=900)
        else:
            name = f"{w.id}-action-{uuid.uuid4().hex[:8]}"
            argv = backend.one_off_args(w, found, command, name)
            try:
                result = await side.runner.run(argv, check=False, timeout=900)
            finally:
                # A command that hung or was interrupted must not stay behind with the data.
                await backend.discard(side.runner, [name], force=True)
        output = _ANSI.sub("", f"{result.stdout}\n{_TMPFS_NOTE.sub('', result.stderr)}").strip()
        for value in await self._hidden(w):
            output = output.replace(value, "[secret]")
        output = output[-OUTPUT_CHARS:]
        if result.code != 0:
            said = _said_error(result.stdout)
            for value in await self._hidden(w) if said else ():
                said = said.replace(value, "[secret]")
            raise RuntimeError(
                tr(
                    "The command failed with code {code}: {output}",
                    code=result.code,
                    output=said[:600] if said else output[-600:] or "–",
                )
            )
        return output

    async def exchange(
        self,
        workload_id: str,
        command: list[str],
        service: str,
        stdin: bytes,
        env: dict[str, str],
        timeout: int,
    ) -> tuple[int, str]:
        """One command of a panel in a one-off container beside the service: given JSON on
        stdin, its exit code and what it printed are returned as they are (the caller
        reads the envelope). Raises TimeoutError when it does not finish in time."""
        w = self.running(workload_id)
        found = next((s for s in w.services if s.name == service), None)
        if found is None:
            raise RuntimeError(tr("The application has no service {service}.", service=service))
        side, _host = self.side(w.host_id or "")
        name = f"{w.id}-panel-{uuid.uuid4().hex[:8]}"
        backend = backend_for(w)
        inside = getattr(backend, "run_one_off", None)
        if inside is not None:  # a Proxmox container: inside the running one, nothing beside
            try:
                answer = await inside(
                    side.runner,
                    w.container(service),
                    command,
                    stdin=stdin,
                    mode="panel",
                    env=env,
                    timeout=timeout,
                )
            except LxcError as exc:
                if str(exc).startswith("invalid request"):  # a server with an older OpsTend
                    raise Unsupported(
                        tr("Panels of an application in a Proxmox container are not available yet.")
                    ) from None
                if str(exc).endswith("is not running"):
                    raise RuntimeError(
                        tr(
                            "{name} is not running right now; a backup or an update may be under "
                            "way. Try again in a moment.",
                            name=w.name,
                        )
                    ) from None
                raise
            return answer.code, answer.stdout
        argv = backend.one_off_args(w, found, command, name, stdin=True, env=env, timeout=timeout)
        started = time.monotonic()
        try:
            result = await side.runner.run(
                argv, check=False, timeout=timeout + 15, input_data=stdin
            )
        except CommandError as exc:
            if time.monotonic() - started >= timeout:
                raise TimeoutError(i18n.said(exc)) from None
            raise
        finally:
            await backend.discard(side.runner, [name], force=True)
        if time.monotonic() - started >= timeout:  # Podman stopped it (`--timeout`)
            raise TimeoutError("the command did not finish in time")
        return result.code, result.stdout

    async def _try_without_data(
        self,
        current: Workload,
        target: Workload,
        side: Side,
        way_out: NetworkPolicy | None = None,
        inspect: trials.Inspect | None = None,
    ) -> trials.Outcome:
        """Try `target` in an empty sandbox, with the way out (or `way_out`) and the
        caches of `current`."""
        sandbox = target.model_copy(deep=True)
        # A name of its own for each try: a node that was deposed in the middle of an
        # earlier try (job.adopt) goes on removing "its" copy, and must not remove the
        # containers and secrets of the try a new leader runs under the same name.
        sandbox.id = f"upd-{target.id}"[:30].rstrip("-") + f"-{uuid.uuid4().hex[:6]}"
        sandbox = trials.seal(sandbox, way_out or current.network)
        sandbox.host_id = side.host_id
        await self.write(
            {
                "op": "put",
                "kind": backups.SANDBOX,
                "id": sandbox.id,
                "data": {"id": sandbox.id, "workload": current.id,
                         "sandbox": sandbox.model_dump(mode="json")},
            }
        )  # fmt: skip
        try:
            await self.follow_secrets()
            return await backups.try_out(
                sandbox, side, self.vault, self.pull, production=current,
                seen_by=self.watch_start(sandbox), say=self.say, partial=True, inspect=inspect,
            )  # fmt: skip
        finally:
            await self.write({"op": "delete", "kind": backups.SANDBOX, "id": sandbox.id})
            await self.follow_secrets()

    def _applied_first(
        self, target: Workload, inspect: trials.Inspect | None
    ) -> trials.Inspect | None:
        """On the copy, settings passed on through an action of the adapter are passed on
        before anything else is looked at (`apply_settings`); unchanged without such."""
        if not apply_settings.wanted(redefine.stored(target)):
            return inspect

        async def applied(copy: Workload, runner: Any) -> Any:
            await apply_settings.apply_all(copy, runner, self.vault)
            return await inspect(copy, runner) if inspect is not None else None

        return applied

    async def _switch(self, current: Workload, target: Workload, *, back: bool = False) -> None:
        """Replace the containers of `current` with those of `target` and see them run.
        `back`: `target` is the state from before, so nothing new runs against the data."""
        backend, plan, side = await self._prepared(target, missing=True)
        host = self.side(target.host_id or "")[1]
        await backend.remove(current, side.runner, purge=False)
        if not back:
            await comeback.advance(self.write, self.store, target.id, comeback.Phase.STARTED)
        await backend.execute(plan, side.runner, self.vault)
        hidden = await self._hidden(target)
        outcome = await trials.observe(target, side.runner, hidden, bind=host.address)
        if not outcome.ok:
            raise RuntimeError(explain(outcome))
        # Running is not enough: the data must still be the application's to write. First,
        # so that unwritable data fails with its own sentence, not as a setting.
        if traits_of(target.runtime).volumes_on_host:  # a user range of its own per container
            await manager.data_writable(target, side.runner)
        # Every start: also going back passes the values it had on again.
        await apply_settings.apply_all(target, side.runner, self.vault)
        await manager.verify_ingress(target, side.runner, target.bind(host.address))
        # Going back is to the version that ran before.
        if not back and self.client_address is not None:
            if problem := await self.client_address(target):
                raise RuntimeError(problem)
        await self._pass_on(target)

    async def _hidden(self, w: Workload) -> list[str]:
        return [await asyncio.to_thread(self.vault.reveal, sid) for sid in set(w.secrets.values())]

    async def _go_back(self, target: Workload, current: Workload, final: Backup | None) -> None:
        try:
            if final is not None:
                well = current.state != WorkloadState.FAILED
                await self._replace(
                    target, current, final, self.storage(final), back=True, check=well
                )
            else:
                await self._switch(target, current, back=True)
        except Exception as again:
            message = (
                tr(
                    "The update failed, and so did going back. The data before the update is in the backup of {when:%Y-%m-%d %H:%M}.",
                    when=final.created_at,
                )
                if final
                else tr("The update failed, and so did going back.")
            )
            if isinstance(again, apply_settings.ApplyFailed):
                # It runs as before, but may keep the value of the change in its own data.
                message = tr(
                    "The change failed, and going back could not pass the values before it "
                    "on to the application: it may still use the value of the change. Set "
                    "the value again under Settings and secrets. {reason}",
                    reason=i18n.said(again),
                )
            await self._state(current.id, WorkloadState.FAILED, message)
            await comeback.left_to_a_person(self.write, self.store, current.id)
            raise RuntimeError(message) from again
        current.state = WorkloadState.RUNNING
        await self._put(current)
        await comeback.clear(self.write, current.id)


def _said_error(stdout: str) -> str:
    """The reason a command gave as JSON (`{"error": "…"}`), which a warning of the
    container runtime after it must not cut off; empty when it gave none."""
    text = _ANSI.sub("", stdout or "").strip()
    if not text.startswith("{"):
        return ""
    try:
        data = json.loads(text)
    except ValueError:
        return ""
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        error = error.get("message")
    return error.strip() if isinstance(error, str) else ""
