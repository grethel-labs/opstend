"""All actions OpsTend can run as job steps.

Each action has a description for the preview, the facts its preview depends
on (for stale-preview detection), and is executed by a backend. The live
backend talks to Proxmox, Linux hosts and network sources; the demo backend simulates
the same effects on the example data so every flow can be tried safely.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import logging
import math
import shlex
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, Protocol

import httpx

import opstend
from opstend import (
    directory_resolver,
    hostpower,
    i18n,
    model_release,
    packages,
    secrets_carry,
    ssh_keys,
)
from opstend.adapters.base import Compute, GuestAction
from opstend.adapters.runner import CommandError, Runner
from opstend.builder.catalog_trials import ACTION as CATALOG_TRIAL
from opstend.core import inflight
from opstend.core.host_names import name_of, shown
from opstend.core.jobs import (
    NOTE,
    PERSON,
    SKIP,
    ActionRegistry,
    Context,
    Explained,
    FunctionAction,
    JobError,
    Step,
    StepFailed,
    TookBack,
    Untouched,
)
from opstend.core.models import Guest, GuestKind, GuestState, Health, Host, Node, NodeState, utcnow
from opstend.core.policy import Category
from opstend.core.store import Store
from opstend.disaster import copies as state_copies
from opstend.i18n import joined, said, tr, trn
from opstend.logtext import one_line
from opstend.memory_guard import job as memory_guard
from opstend.memory_guard import restart as memory_restart
from opstend.network.sources import Action
from opstend.security import candidates
from opstend.security.catalog import ACTION as CATALOG_ASSESSMENT
from opstend.selfmanage import computers
from opstend.state import Fleet
from opstend.subscriptions import services
from opstend.workloads import (
    apply_settings,
    aside,
    clone_address,
    closeoff,
    first_setup,
    going_back,
    gone_data,
    kept,
    locations,
    outside,
    porting,
    relocate,
    requirements,
    set_aside,
    sizing,
    stored_adapters,
    subscribed,
    superseded,
    thinning,
)
from opstend.workloads.backends import Can, backend_for, known, lacks, traits_of, vm, why_not
from opstend.workloads.backup_ops import PURGE
from opstend.workloads.backups import size_text
from opstend.workloads.models import Environment, sandbox_start
from opstend.workloads.operations import ACTION as SCOPED_OPERATION
from opstend.workloads.plan import OPSTEND
from opstend.zorec.settings import SHARE_TYPED, share_typed_effect, shares_typed

log = logging.getLogger("opstend.actions")


class Backend(Protocol):
    async def call(self, action: str, params: dict[str, Any]) -> dict[str, Any]: ...
    async def verify(self, action: str, params: dict[str, Any], result: dict[str, Any]) -> bool: ...

    reversible: frozenset[str]  # the actions that `undo` can really take back
    # Set by the runtime: ends the jobs an update of OpsTend was approved to interrupt.
    interrupt: Callable[[Any, list[str]], Awaitable[None]] | None

    async def undo(self, action: str, params: dict[str, Any], result: dict[str, Any]) -> None: ...


class MissingParameter(KeyError):
    """A job of `POST /api/jobs` lacks a parameter that its action reads."""

    def __init__(self, action: str, name: str) -> None:
        super().__init__(name)
        self.action, self.name = action, name


class Given(dict[str, Any]):
    """The parameters somebody gave for a step: reading one they left out says which."""

    def __init__(self, action: str, params: dict[str, Any]) -> None:
        super().__init__(params)
        self.action = action

    def __missing__(self, name: str) -> Any:
        raise MissingParameter(self.action, name)


class WrongParameter(ValueError):
    """A job of `POST /api/jobs` gives a parameter a value that its action does not take."""

    def __init__(self, action: str, name: str, allowed: tuple[str, ...] = ()) -> None:
        super().__init__(name)
        self.action, self.name, self.allowed = action, name, allowed


# Parameters that name a thing OpsTend keeps: looked up in tables, so text only.
NAMED = ("device", "guest", "host", "node", "publication", "workload")


def check_values(action: str, params: dict[str, Any]) -> None:
    """Refuse values that the description of a step could not look up (#840)."""
    for name in NAMED:
        if params.get(name) is not None and not isinstance(params[name], str):
            raise WrongParameter(action, name)
    allowed = CHOICES.get(action, {})
    for name, choices in allowed.items():
        if name in params and params[name] not in choices:
            raise WrongParameter(action, name, choices)


def _name(store: Store, kind: str, oid: str | None) -> str:
    if kind == "host" and oid:
        return name_of(store, oid)
    doc = store.get(kind, oid or "") if oid else None
    return str(doc.get("name", oid)) if doc else str(oid)


POWER: dict[str, Callable[[str], str]] = {
    "start": lambda g: tr("Start {guest}", guest=g),
    "stop": lambda g: tr("Force off {guest}", guest=g),
    "shutdown": lambda g: tr("Shut down {guest}", guest=g),
    "reboot": lambda g: tr("Reboot {guest}", guest=g),
    "suspend": lambda g: tr("Pause {guest}", guest=g),
    "resume": lambda g: tr("Resume {guest}", guest=g),
}
APPLICATION_POWER = ("restart", "start", "stop")  # what `power_text` says
# Parameters that take one of a few values.
CHOICES: dict[str, dict[str, tuple[str, ...]]] = {
    "guest.power": {"action": tuple(sorted(POWER))},
    "workload.power": {"action": APPLICATION_POWER},
}


BACKUP_ACTIONS = (
    "workload.backup",
    "workload.verify_backup",
    "workload.restore",
    "workload.delete_backup",
    "workload.delete_set_aside",
    "workload.delete_aside",
    "workload.put_back_aside",
    "workload.disk_checked",
    "workload.update",
    "workload.configure",
    "workload.egress",
    "workload.rewire",
    "workload.run_action",
    "workload.recover",
    "workload.offsite_push",
    "workload.offsite_verify",
    "workload.offsite_fetch",
)
# The other actions on an application that real systems carry out. Anything else is an
# error: an action nobody handles must never count as done.
WORKLOAD_ACTIONS = (
    "workload.close",
    "workload.reopen",
    "workload.network",
    "workload.deploy",
    "workload.first_start",
    "workload.move",
    "workload.power",
    "workload.test",
    "workload.remove",
    "workload.forwarders",
    "workload.own_data",
    "workload.discard_machine",
)


def _discard_machine(store: Any, p: dict[str, Any], workload: str) -> str:
    """What deleting a machine that was only begun says to who approves it."""
    host = name_of(store, p["host"])
    if isinstance(p["vmid"], int):
        said = tr(
            "Delete the unfinished virtual machine {name} (number {vmid}) on {host} and "
            "discard {workload}. It was never finished and held no data.",
            name=p["name"],
            vmid=p["vmid"],
            host=host,
            workload=workload,
        )
    else:
        said = tr(
            "Delete the unfinished virtual machine {name} on {host} and discard {workload}. "
            "It was never finished and held no data.",
            name=p["name"],
            host=host,
            workload=workload,
        )
    more = []
    if disks := p.get("disks"):
        sizes = ", ".join(f"{size} GB" for size in disks)
        more.append(tr("Its disks: {sizes}.", sizes=sizes))
    if since := p.get("since"):
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(since)))
        if job := p.get("began"):
            more.append(tr("Begun {when} by the job “{job}”.", when=when, job=job))
        else:
            more.append(tr("Begun {when}.", when=when))
    return joined([tr("{text}.", text=said), *more], " ") if more else said


def _lost_text(volumes: dict[str, Any]) -> str:
    """The volumes of a job that gives data back, with how much: for its preview."""
    from opstend.workloads.backups import size_text

    return joined(
        trn("{name}: {count} file, {size}", "{name}: {count} files, {size}",
            count=int(v.get("files", 0)), name=name, size=size_text(int(v.get("bytes", 0))))
        for name, v in sorted(volumes.items())
    )  # fmt: skip


def adapter_of(store: Store, workload_id: str) -> Any:
    """The adapter an application was installed from, drafted ones included."""
    from opstend.workloads.catalog import load_builtin

    doc = store.get("workload", workload_id) or {}
    name = str(doc.get("adapter"))
    if drafted := store.get("adapter", name):
        try:
            return stored_adapters.read(drafted)
        except stored_adapters.Unreadable:
            return None  # not the built-in one instead: that would be another adapter
    return load_builtin().get(name)


def running_adapter(store: Store, workload_id: str) -> Any:
    """The adapter definition an application runs: the one stored with it, else the
    catalog's as far as it applies (see `workloads.redefine.definition`)."""
    from opstend.workloads import redefine
    from opstend.workloads.models import Workload

    doc = store.get("workload", workload_id)
    if doc is None:
        return adapter_of(store, workload_id)
    return redefine.definition(Workload.model_validate(doc), adapter_of(store, workload_id))


def adapter_offer(store: Store, workload_id: str) -> Any:
    """The adapter update offered for an application now, or None."""
    from opstend.workloads import redefine
    from opstend.workloads.models import Workload

    doc = store.get("workload", workload_id)
    if doc is None:
        return None
    digests = (store.get("app_update", workload_id) or {}).get("adapter_digests") or {}
    return redefine.offer(
        Workload.model_validate(doc),
        adapter_of(store, workload_id),
        digests,
        *redefine.fleet_of(store),
    )


def _configure_facts(p: dict[str, Any], s: Store) -> Any:
    """The application as it is; for a job that follows a subscription
    (`configure.follow_source`) also the state of the entries it takes values from."""
    from opstend.workloads import subscribed

    held = {
        k: (s.get("workload", p["workload"]) or {}).get(k)
        for k in ("services", "settings", "secrets", "host_id")
    }
    if not p.get("sources"):
        return held  # as before: the jobs waiting at an update keep their approval
    return [held, subscribed.source_facts(s, p["sources"])]


def control_action(store: Store, p: dict[str, Any]) -> dict[str, Any]:
    adapter = running_adapter(store, p["workload"])
    found = next((a for a in adapter.actions if a.id == p["command"]), None) if adapter else None
    if found is None:
        raise JobError(tr("This application has no such command."))
    if found.in_panel:  # its input, role and one-time values are the panel's to keep
        raise JobError(tr("This command belongs to the application's own pages; run it there."))
    return dict(found.model_dump())


# Steps that say on their job how far they are: host.reboot must know whether it rebooted
# already; a long first start, a load, or a try on a copy that waits for one.
WITH_JOB = frozenset(
    {
        "opstend.self_update",
        "host.reboot",
        "cluster.open_node_port",
        "cluster.follow_address",
        "host.update_vote",
        "host.update_vote_back",
        "host.update_apps_stop",
        "host.update_apps_start",
        "host.update_snapshot",
        "host.patch",
        "host.update_check",
        "host.update_keep",
        "model_service.start",
        "model_service.add",
        "model_service.prepare",
        "model_service.switch",
        "vulnerability_data.load",
        "workload.first_start",
        "workload.update",
        "workload.configure",
        "workload.verify_backup",
        "workload.offsite_push",  # says when the location does not answer
        "workload.egress",
        "host.app_firewall",
    }
)
# Actions that take an application down and build it up again; they need its secrets.
REBUILDS = frozenset(
    {
        "entry.image",
        "workload.close",
        "workload.reopen",
        "workload.network",
        "workload.deploy",
        "workload.move",
        "workload.update",
        "workload.restore",
        "workload.recover",
        "workload.configure",
        "workload.rewire",
        "workload.egress",
    }
)
# What the public entry carries out (see opstend.entry.service).
ENTRY_ACTIONS = frozenset(
    {
        "entry.apply",
        "entry.image",
        "entry.release",
        "publication.publish",
        "publication.withdraw",
        "publication.remove",
        "publication.sign_in",
        "publication.access",
        "publication.paths",
        "publication.target_certificate",
        "entry.guards",
    }
)
ENTRY_REVERSIBLE = frozenset(
    {
        "entry.image",
        "publication.publish",
        "publication.withdraw",
        "publication.remove",
        "publication.sign_in",
        "publication.access",
        "publication.paths",
        "publication.target_certificate",
    }
)
# After these the public entry looks again at where the application is.
ENTRY_FOLLOWS = REBUILDS | {"workload.remove", "workload.relocate", "workload.relocate_back"}
# After these the vulnerability data slot reads the connection of the service it uses
# again (a new authority when its data was lost, a new address when it moved).
VULNERABILITY_FOLLOWS = REBUILDS - {"workload.deploy"}
# Steps of the slot that are undone, and the key their result needs for it.
VULNERABILITY_UNDO = {
    "vulnerability_data.use": "before",
    "vulnerability_data.https": "before",
    "vulnerability_data.connect": "workload",
}
# Actions whose own endpoint checks what they may be given. Creating them as free-form
# jobs would skip those checks, so `POST /api/jobs` refuses them.
OWN_ENDPOINT = frozenset(
    {
        "workload.discard_machine",  # POST /api/workloads/{workload_id}/discard
        "host.app_firewall",  # POST /api/hosts/{host_id}/app-firewall
        "containers.configure",  # POST /api/hosts/{host_id}/containers/jobs
        "settings.change",  # POST /api/settings/changes and the PUT of each page
        "settings.change_app",
        "settings.change_connection",
        "storage.start_new",  # POST /api/storage/locations/{location_id}/start-new
        "subscriptions.vault.connect",  # PUT /api/subscriptions/vault
        "subscriptions.vault.disconnect",
        "adapter.build",
        "adapter.image",
        "app.update.review",
        CATALOG_TRIAL,
        CATALOG_ASSESSMENT,
        SCOPED_OPERATION,
        "cluster.add_node",
        "cluster.edit_node",
        "cluster.follow_address",  # only OpsTend proposes it (cluster.follow)
        "cluster.open_node_port",  # POST /api/cluster/nodes/{node_id}/port
        "cluster.remove_node",
        "cluster.replace_node",
        "core.move_back",
        "core.move_cleanup",
        "core.move_cutover",
        "core.move_prepare",
        "core.move_settle",
        "directory.vm",
        "emergency.approve",
        "emergency.grant",
        "emergency.revoke",
        "emergency.switch",
        SHARE_TYPED,  # POST /api/zorec/share-typed
        "model_service.add",
        "model_service.connect",
        "model_service.forget",
        "model_service.keep",
        "model_service.prepare",
        "model_service.prove",
        "model_service.start",
        "model_service.switch",
        "opstend.self_update",
        "panel.action",
        "directory.group_add",
        "network.unifi_firewall",  # POST /api/network/sources/{id}/firewall/jobs
        "proxmox.firewall",
        "proxmox.firewall_cleanup",
        "entry.image",
        "entry.guards",
        "entry.release",
        "publication.publish",
        "publication.sign_in",
        "publication.access",
        "publication.paths",
        "publication.target_certificate",
        "secrets.initialize",
        "secrets.move",
        "vpn.access",
        "vpn.move",
        "web.authority",  # POST /api/web-certificate/authority
        "vulnerability_data.connect",
        "vulnerability_data.https",
        "vulnerability_data.install",
        "vulnerability_data.load",
        "vulnerability_data.use",
        "workload.backup",
        "workload.configure",
        "workload.egress",
        "workload.delete_backup",
        "workload.delete_set_aside",
        "workload.delete_aside",
        "workload.put_back_aside",
        "workload.disk_checked",
        "workload.deploy",
        "workload.first_start",
        "workload.move",
        "workload.network",
        "workload.offsite_fetch",
        "workload.offsite_push",
        "workload.offsite_verify",
        "workload.recover",
        "workload.relocate",
        "workload.relocate_back",
        "workload.relocate_clean",
        "workload.rewire",
        "workload.restore",
        "workload.run_action",
        "workload.update",
        "workload.verify_backup",
        "storage.check",
        "storage.send_state",
    }
)
# Only administrators may approve these, whoever prepared them.
ADMIN_ONLY = frozenset(
    {
        "audit.archive",  # takes entries out of the controllers' audit logs
        "containers.configure",  # POST /api/hosts/{host_id}/containers/jobs
        "settings.change",
        "settings.change_connection",
        "subscriptions.vault.connect",  # PUT /api/subscriptions/vault
        "subscriptions.vault.disconnect",
        "cluster.add_node",
        "cluster.edit_node",
        "cluster.follow_address",
        "cluster.open_node_port",  # POST /api/cluster/nodes/{node_id}/port
        "cluster.remove_node",
        "core.move_back",
        "core.move_cleanup",
        "core.move_cutover",
        "core.move_prepare",
        "core.move_settle",
        "directory.dns",
        "directory.group_add",
        "directory.enroll",
        "directory.reach",
        "directory.resolver",
        "directory.unenroll",
        "directory.setup",
        "directory.vm",
        "directory.realm",
        "directory.restore",
        "proxmox.adopt_on_node",
        "network.unifi_firewall",
        "proxmox.firewall",
        "proxmox.firewall_cleanup",
        "emergency.approve",
        "emergency.grant",
        SHARE_TYPED,
        "model_service.add",
        "model_service.connect",
        "model_service.forget",
        "model_service.keep",
        "model_service.prepare",
        "model_service.prove",
        "model_service.switch",
        "secrets.initialize",
        "secrets.move",
        "storage.start_new",
        "vpn.access",
        "vpn.move",
        "workload.disk_checked",  # a person says so, and only an administrator
        "web.authority",  # POST /api/web-certificate/authority
        "vulnerability_data.connect",
        "vulnerability_data.https",
        "vulnerability_data.install",
        "vulnerability_data.load",
        "vulnerability_data.use",
    }
)
# Steps OpsTend adds by itself around another one: the way back of a host update, and
# reading the secrets' address again after an application moved. Never a job of their own.
INTERNAL = frozenset(
    {
        "directory.backup",
        "directory.groups",
        "directory.realm",
        "directory.restore",
        "workload.forwarders",
        "workload.own_data",
        "workload.relocate_resume",  # offered for a cut-off change of the runtime
        "host.update_apps_start",
        "host.update_apps_stop",
        "host.update_check",
        "host.update_keep",
        "host.update_snapshot",
        "host.update_vote",
        "host.update_vote_back",
        "secrets.follow",
    }
)
# What `POST /api/jobs` prepares from the steps it is given. Every registered action is
# in exactly one of OWN_ENDPOINT, INTERNAL and FREEFORM (tests/test_access_matrix.py), so
# a new action is refused there until it is placed on purpose.
FREEFORM = frozenset(
    {
        "audit.archive",  # its run checks the setting, its place and the approval
        "container.adopt",
        "container.protect",
        "container.remove_unprotected",
        "directory.dns",
        "directory.enroll",
        "directory.reach",
        "directory.resolver",
        "directory.setup",
        "directory.unenroll",
        "entry.apply",
        "guest.backup",
        "guest.clone",
        "guest.migrate",
        "guest.power",
        "guest.snapshot",
        "guest.snapshot_delete",
        "guest.snapshot_rollback",
        "host.bridge_vlan_aware",
        memory_guard.ACTION,
        "host.patch",
        "host.proxmox_no_subscription",
        "host.reboot",
        ssh_keys.ACTION,
        "network.client_block",
        "network.device_restart",
        "network.device_upgrade",
        "network.firewall_block",
        "network.poe_cycle",
        "network.port_profile",
        "network.port_vlans",
        "proxmox.adopt_on_node",
        "publication.remove",
        "publication.withdraw",
        "pve.ha_disable",
        "pve.ha_enable",
        "router.block",
        "router.unblock",
        "service.restart",
        "unifi.client_block",
        "unifi.device_restart",
        "unifi.device_upgrade",
        "unifi.firewall_block",
        "unifi.poe_cycle",
        "unifi.port_profile",
        "unifi.port_vlans",
        "workload.close",
        "workload.power",
        "workload.remove",
        "workload.reopen",
        "workload.test",
    }
)


def admin_only(steps: Any) -> bool:
    """Whether only administrators may approve a job of these steps: an action of
    `ADMIN_ONLY`, or one of a panel whose adapter asks for an administrator."""
    from opstend.workloads.panel_run import admin_only as panel_admin_only

    return any(
        step.action in ADMIN_ONLY or panel_admin_only(step) or step.params.get("ends_admin_jobs")
        for step in steps
    )


async def follow_model_service(slot: Any, action: str, p: dict[str, Any]) -> None:
    """After an application was built again: if Zorec uses it as its model service, its
    connection is read again (a new address, a new authority, other models after an
    adapter update). A failure is logged; the change itself succeeded."""
    if action not in VULNERABILITY_FOLLOWS or not p.get("workload") or slot is None:
        return
    try:
        await slot("model_service.follow", {"workload": p["workload"]})
    except Exception as exc:
        log.warning("reading the model service %s again failed: %s", p["workload"], exc)


async def follow_secrets(slot: Any, action: str, p: dict[str, Any]) -> None:
    """After an application was built again: if it runs OpenBao, OpsTend reaches it at
    the address of its host now (a move, a recovery on another host). A failure is
    logged; the slot then says that OpenBao cannot be reached.
    """
    if action not in VULNERABILITY_FOLLOWS or not p.get("workload") or slot is None:
        return
    try:
        await slot("secrets.follow", {"workload": p["workload"]})
    except Exception as exc:
        log.warning("following OpenBao to %s failed: %s", p["workload"], exc)


async def follow_vulnerability(slot: Any, action: str, p: dict[str, Any]) -> None:
    """After an application was built again: the vulnerability data slot reads its
    connection again if it is the service the scan uses. A failure is logged and left
    to the scan, which says that the service cannot be reached and what to do.
    """
    if action not in VULNERABILITY_FOLLOWS or not p.get("workload") or slot is None:
        return
    try:
        await slot("vulnerability_data.follow", {"workload": p["workload"]})
    except Exception as exc:  # the change itself succeeded
        log.warning("reading the connection of %s again failed: %s", p["workload"], exc)


async def follow_uses(slot: Any, action: str, p: dict[str, Any]) -> None:
    """After an application was built again, moved or removed: the host firewall holds
    the ways its applications need to the services they use. A failure is logged; the
    reconciler brings the hosts up to date again (`workloads.uses.stale_hosts`)."""
    if action not in ENTRY_FOLLOWS or not p.get("workload") or slot is None:
        return
    try:
        await slot("sync", {"workload": p["workload"]})
    except Exception as exc:
        log.warning("the ways of applications to their services were not updated: %s", exc)


def own_secrets(store: Store, workload_id: str, secret_ids: dict[str, str]) -> None:
    """An application only ever gets secrets stored for it: never somebody else's."""
    for secret_id in secret_ids.values():
        doc = store.get("secret", str(secret_id))
        if doc is None or doc.get("owner") != f"workload/{workload_id}":
            raise JobError(tr("This secret does not belong to the application."))


def _lowers(store: Store, p: dict[str, Any]) -> bool:
    """Whether the step gives a service less memory."""
    from opstend.workloads.models import Workload

    doc = store.get("workload", str(p.get("workload")))
    adapter = running_adapter(store, str(p.get("workload"))) if doc else None
    if p.get("memory") is None or doc is None or adapter is None:
        return False
    now = Workload.model_validate(doc)
    return sizing.lowers(now, sizing.sized(now, adapter, sizing.merged(now, p["memory"])))


def _ports_said(store: Store, p: dict[str, Any]) -> str:
    """Old and new host port of each published port the step changes, and what that means."""
    from opstend.workloads.models import Workload

    doc = store.get("workload", p["workload"])
    if not p.get("ports") or doc is None:
        return ""
    now = Workload.model_validate(doc)
    then = porting.chosen(now, porting.merged(now, p["ports"]))
    parts = [
        tr(
            "{service} ({port}): {old} → {new}",
            service=a["service"],
            port=a["key"],
            old=a["current"],
            new=b["current"],
        )
        for a, b in zip(porting.offered(now), porting.offered(then), strict=True)
        if a["current"] != b["current"]
    ]
    idle = [
        d.get("name", d["id"])
        for d in store.list("workload")
        if d.get("state") != "running"
        and any(u.get("provider") == now.id for u in d.get("wiring") or [])
    ]
    said = [
        tr(
            "Publish {workload} on another port: {ports}. It is stopped for a moment. "
            "Bookmarks and apps on phones or televisions that use the old port need the new one.",
            workload=now.name,
            ports=joined(parts, ", "),
        )
    ]
    if idle:
        said.append(
            tr(
                "These use it and are not running; they are connected again when they run: {apps}.",
                apps=", ".join(idle),
            )
        )
    return joined(said, " ")


def _sizes_said(store: Store, p: dict[str, Any]) -> str:
    """Old and new memory limit of each service the step changes."""
    from opstend.workloads.models import Workload

    doc = store.get("workload", p["workload"])
    adapter = running_adapter(store, p["workload"])
    if p.get("memory") is None or doc is None or adapter is None:
        return ""
    now = Workload.model_validate(doc)
    then = sizing.sized(now, adapter, sizing.merged(now, p["memory"]))
    used = p.get("memory_used") or {}
    suggested = {s.name: s.memory_mb for s in adapter.services}
    parts = []
    for a, b in zip(now.services, then.services, strict=True):
        if a.memory_mb == b.memory_mb:
            continue
        part = tr("{service} {old} MB → {new} MB", service=a.name, old=a.memory_mb, new=b.memory_mb)
        if a.name in used:
            part = tr(
                "{change} (it holds about {used} MB just now and may be ended for lack of memory)",
                change=part,
                used=used[a.name],
            )
        elif b.memory_mb < min(a.memory_mb, suggested.get(a.name, 0)):
            part = tr(
                "{change} (the application suggests {suggested} MB)",
                change=part,
                suggested=suggested[a.name],
            )
        parts.append(part)
    return joined(parts)


def _configure_effect(store: Store, p: dict[str, Any]) -> str:
    own_secrets(store, p["workload"], p["secrets"])
    changed = [*p["settings"], *p["secrets"], *p.get("subscriptions", {}), *p.get("removed", [])]
    adapter = running_adapter(store, p["workload"])
    labels = {s.name: s.label for s in adapter.settings} if adapter else {}

    known = services.known(store) if p.get("subscriptions") else {}
    entries = {x: known[x].name for x in p.get("subscriptions", {}) if x in known}

    def called(names: Iterable[str]) -> str:
        """The settings' labels, each translated for whoever reads, and the names of the
        services whose entries are bound; else the technical name."""
        return joined(
            tr(labels[x]) if x in labels else entries.get(x, x) for x in sorted(set(names))
        )

    sizes = _sizes_said(store, p)
    ports = _ports_said(store, p)
    if ports and not changed and not sizes:
        return ports
    if sizes and not changed:
        said = tr(
            "Change the memory of {workload}: {sizes}",
            workload=_name(store, "workload", p["workload"]),
            sizes=sizes,
        )
        said = _without_trial_said(store, p, said)
        return joined([tr("{text}.", text=said), ports], " ") if ports else said

    def with_ports(said: str) -> str:
        return joined([tr("{text}.", text=said), ports], " ") if ports else said

    if p.get("failed"):
        return with_ports(
            tr(
                "Change settings of {workload}: {names}. It has failed, so nothing is tried "
                "on a copy",
                workload=_name(store, "workload", p["workload"]),
                names=called(changed),
            )
        )
    said = tr(
        "Change settings of {workload}: {names}. First tried on a copy of its data"
        if not _trial_gap(store, p)
        else "Change settings of {workload}: {names}",
        workload=_name(store, "workload", p["workload"]),
        names=called(changed),
    )
    if sizes:
        said = tr("{said}. Memory: {sizes}", said=said, sizes=sizes)
    if p.get("removed"):
        said = tr(
            "{said}. Taken out, because {person} took back their yes: {names}"
            if p.get("withdrawn")
            else "{said}. Taken out, because the entry does not hold it: {names}",
            said=said,
            names=called(p["removed"]),
            person=p.get("withdrawn", ""),
        )
    return with_ports(_without_trial_said(store, p, said))


def _apply_effect(store: Store) -> str:
    from opstend.entry import callers
    from opstend.entry.service import store_entries

    if any(callers.can_be_told(store, e) for e in store_entries(store)):
        return tr(
            "Bring the public entry up to date: its server passes its ports on anew, so that "
            "it sees which address a request comes from. Connections through the entry break "
            "off for a few seconds. Then its configuration is checked and loaded"
        )
    return tr(
        "Bring the public entry up to date: its configuration is checked, then "
        "loaded while requests in progress finish"
    )


def _image_effect(store: Store, p: dict[str, Any]) -> str:
    name = _name(store, "workload", p["workload"])
    if not p.get("image"):
        return tr(
            "Run {name} from the image OpsTend provides again. First tried on a copy of "
            "its data; the names it serves do not answer for a moment",
            name=name,
        )
    return tr(
        "Run {name} from your own image {image} (Caddy {version}). First tried on a copy "
        "of its data; the names it serves do not answer for a moment",
        name=name,
        image=p["image"],
        version=p.get("version") or "?",
    )


def _leaving_effect(said: str, p: dict[str, Any]) -> str:
    """`said`, and what becomes of the name's record in the Directory."""
    dns = p.get("dns")
    if not dns:
        return said
    if dns["after"] == "removed":
        return tr(
            "{said}. The record {name} is removed from the Directory's DNS",
            said=said,
            name=dns["name"],
        )
    if dns["after"] == "back":
        return tr(
            "{said}. The record {name} in the Directory's DNS then leads to {host} again",
            said=said,
            name=dns["name"],
            host=dns["host"],
        )
    if dns["after"] == "shared":
        return tr(
            "{said}. The record {name} in the Directory stays: another publication uses this "
            "name too",
            said=said,
            name=dns["name"],
        )
    return tr(
        "{said}. The record {name} in the Directory stays: OpsTend did not make it",
        said=said,
        name=dns["name"],
    )


def _publish_effect(store: Store, p: dict[str, Any]) -> str:
    """What publishing opens, and what of it stays closed."""
    doc = p.get("document") or store.get("publication", p["publication"]) or {}
    said = _published_as(store, doc)
    if (dns := p.get("dns")) and "stays" in dns:
        said = tr(
            "{said}. The record {name} in the Directory stays as it is and leads to {addresses}",
            said=said,
            name=dns["name"],
            addresses=", ".join(dns["stays"]) or tr("not an address"),
        )
    elif dns and dns.get("points") and not dns.get("new"):
        said = tr(
            "{said}. The record of {name} in the Directory stays; it belongs to the "
            "publication now",
            said=said,
            name=dns["name"],
        )
    elif dns:
        said = tr(
            "{said}. Enters {name} in the Directory's DNS: {address}",
            said=said,
            name=dns["name"],
            address=dns["address"],
        )
        if dns.get("before"):
            said = tr(
                "{said}. Until now {name} leads to {host}; then it leads to the entry",
                said=said,
                name=dns["name"],
                host=dns["before"],
            )
        if dns.get("before") and dns.get("ports"):
            said = tr(
                "{said}, and addresses with a port under this name ({ports}) no longer work",
                said=said,
                ports=", ".join(f":{port}" for port in dns["ports"]),
            )
    if doc.get("paths"):
        said = tr("{said}. Paths: {paths}", said=said, paths=_path_rules(doc))
    if doc.get("upstream_https"):
        said = tr("{said}. Certificate of the target: {how}", said=said, how=_target_check(doc))
    return said


def _old_machine(store: Store, guest: dict[str, Any] | None) -> dict[str, Any] | None:
    """The node of this virtual machine, where it runs an earlier OpsTend than this one."""
    host = (guest or {}).get("host")
    for node in store.list("node"):
        if host and node.get("host_id") == host and node.get("state") != "left":
            return None if LiveBackend._has_version(node, opstend.__version__) else node
    return None


def _updates_machine(store: Store, p: dict[str, Any]) -> str:
    """For taking up kept data: that OpsTend on the machine is brought up to date first."""
    doc = store.get("workload", str(p.get("workload"))) or {}
    if not p.get("kept") or _old_machine(store, doc.get("guest")) is None:
        return ""
    return tr(
        "OpsTend on its virtual machine is brought up to date first. If that does not "
        "work, the application is installed all the same."
    )


def _names_opening(
    store: Store, describe: Callable[[dict[str, Any]], str]
) -> Callable[[dict[str, Any]], str]:
    return lambda p: goes_elsewhere(store, p, describe(p))


def _new_clone_address(store: Store, w: Any, there: Any, host: Any, said: str) -> str:
    """`said`, and that clones made so far need another address afterwards."""
    stood = store.get("host", w.host_id or "")
    if not stood:
        return said
    before = clone_address.told(w, str(stood.get("address") or ""))
    changed = clone_address.follow(there, host.address, before)
    if not changed:
        return said
    news = tr(
        "The address for SSH clones changes ({changes}); existing clones need the new one.",
        changes=joined(tr("{old} becomes {new}", old=o, new=n) for o, n in changed.values()),
    )
    return joined([tr("{text}.", text=said), news], " ")


def goes_elsewhere(store: Store, p: dict[str, Any], said: str) -> str:
    """`said`, and for an application that takes its approved opening to another host:
    what opens there (`workloads.host_ufw`)."""
    from opstend.workloads import host_ufw, manager
    from opstend.workloads.models import Workload

    doc, target = store.get("workload", p["workload"]), str(p.get("host") or "")
    if not doc or not target:
        return said
    w = Workload.model_validate(doc)
    if target == w.host_id or not traits_of(w.runtime).shares_host_ports:
        return said
    if host := store.get("host", target):
        others = [Workload.model_validate(x) for x in store.list("workload")]
        there = w.model_copy(deep=True, update={"host_id": target})
        with contextlib.suppress(Exception):  # an unreadable host record keeps the ports
            there.host_ports = manager.host_ports_on(there, Host.model_validate(host), others)
            if moved := {k: v for k, v in there.host_ports.items() if w.host_ports.get(k) != v}:
                said = joined([tr("{text}.", text=said), *_other_ports(moved)], " ")
            said = _new_clone_address(store, w, there, Host.model_validate(host), said)
        w = there
    opens = w.opens
    if not opens:
        return said
    opened = host_ufw.text(name_of(store, target), w, opens)
    where = tr(
        "Where ufw is active on {host}, it is opened there as approved before. {opened}",
        host=name_of(store, target),
        opened=opened,
    )
    return joined([tr("{text}.", text=said), where], " ")


def _app_firewall_effect(store: Store, p: dict[str, Any]) -> str:
    """What the one job of a host opens, application by application."""
    from opstend.workloads import host_ufw
    from opstend.workloads.models import Opens, Workload

    host = name_of(store, p["host"])
    said = [
        host_ufw.text(host, Workload.model_validate(doc), Opens.model_validate(asked))
        for app, asked in sorted(p["apps"].items())
        if (doc := store.get("workload", app))
    ]
    return joined(said, " ")


def _and_secrets_pause(store: Store, p: dict[str, Any], text: str) -> str:
    """`text`, and what a new version of the secrets store itself interrupts."""
    from opstend import secretstore

    raw = store.meta(secretstore.CONFIG)
    if not raw or _is_stopped(store, p):
        return text
    settings = secretstore.Settings.model_validate_json(raw)
    if settings.workload != p.get("workload"):
        return text
    how = (
        tr("OpsTend then unseals it again")
        if settings.unseal == "auto"
        else tr("It then stays sealed until a person unseals it")
    )
    restarts = tr(
        "OpenBao restarts: now and then for up to a minute no secret can be read; "
        "applications that run keep running"
    )
    said = tr("{update}. {checks}", update=text, checks=restarts)
    return tr("{update}. {checks}", update=said, checks=how)


def _and_new_ports(store: Store, p: dict[str, Any], said: str) -> str:
    """`said`, and the ports an adapter update makes the host newly pass on to the guest of
    the application (#951)."""
    from opstend.workloads import guest_reach, redefine
    from opstend.workloads.models import Workload

    doc = store.get("workload", str(p.get("workload")))
    if not doc or not p.get("adapter"):
        return said
    w = Workload.model_validate(doc)
    found = adapter_of(store, w.id)
    guest = w.guest or {}
    if not guest_reach.server_passes_on(w):
        return said
    if found is None or found.version != p["adapter"]:
        return said
    target, _notes = redefine.rebuilt(w, found, redefine.stored(w))

    def outside(version: Workload) -> set[int]:
        return {version.host_port(port.container) for _, port in guest_reach.passed_on(version)}

    if not (new := sorted(outside(target) - outside(w))):
        return said
    server = store.get("node", str(guest.get("server") or "")) or {}
    host = name_of(store, str(server.get("host_id") or w.host_id or ""))
    more = tr(
        "From now on {host} also passes these TCP ports on to {name}: {ports}.",
        host=host,
        name=w.name,
        ports=", ".join(map(str, new)),
    )
    return joined([said, more], " ")


def _beside_a_cut_off_move(store: Store, p: dict[str, Any], said: str) -> str:
    """`said`, and, where a move was cut off, that starting it may make a second copy."""
    from opstend.workloads import comeback

    mark = store.get(comeback.KIND, p["workload"])
    if p["action"] == "stop" or not mark or not mark.get("other"):
        return said
    warned = tr(
        "A move of it was cut off: make sure nothing of the application runs on {host}.",
        host=name_of(store, mark["other"]),
    )
    return joined([tr("{text}.", text=said), warned], " ")


def _other_ports(host_ports: dict[str, int]) -> list[str]:
    """One sentence for each port that is published under another number than its own."""
    return [
        tr("Port {port} is published on port {outside}.", port=key.split("/")[0], outside=outside)
        for key, outside in sorted(host_ports.items())
    ]


def _and_passed_on(store: Store, p: dict[str, Any], said: str) -> str:
    """`said`, and what a server will pass on to a virtual machine for the first time."""
    from opstend.workloads import guest_reach, host_ufw
    from opstend.workloads.models import Opens, Workload

    doc = store.get("workload", p["workload"])
    if not doc:
        return said
    w = Workload.model_validate(doc)
    more = [guest_reach.pending_text(store, w), *_other_ports(w.host_ports)]
    host_doc = store.get("host", str(p.get("host") or w.host_id or ""))
    if host_doc and (host_doc.get("facts") or {}).get("id_widening"):
        # What the host itself needs changed first: whoever approves the job reads it.
        at = Host.model_validate(host_doc)
        more += [tr("{step}.", step=c.describe) for c in backend_for(w, at).host_steps(at)]
    if p.get("opens"):
        host = name_of(store, str(p.get("host") or w.host_id or ""))
        more.append(host_ufw.text(host, w, Opens.model_validate(p["opens"])))
    if p.get("replaces_vm"):
        more.append(
            tr(
                "The virtual machine {vmid}, left unfinished by the installation that failed, "
                "is deleted first.",
                vmid=p["replaces_vm"],
            )
        )
        # A sentence of its own: jobs stored before keep the one above in every language.
        more.append(tr("That virtual machine is named {name}.", name=vm.guest_name(w)))
    more.append(_updates_machine(store, p))
    more = [x for x in more if x]
    return joined([tr("{text}.", text=said), *more], " ") if more else said


def _reopens(store: Store, pub_id: str, said: str) -> str:
    """`said`, and where the entry kept a port closed to everyone else: that it opens
    again when the last name for it goes."""
    from opstend.core.models import Host
    from opstend.deploy.spec import Exposure
    from opstend.entry.service import passed_on_from
    from opstend.workloads.models import Workload

    doc = store.get("publication", pub_id) or {}
    app = str(doc.get("workload_id") or "")
    found = store.get("workload", app) if app else None
    if not found:
        return said
    w = Workload.model_validate(found)
    served = (app, doc.get("port"))
    others = any(
        (x.get("workload_id"), x.get("port")) == served and x.get("state", "live") == "live"
        for x in store.list("publication")
        if x.get("hostname") != doc.get("hostname")
    )
    ports = [
        w.host_port(port.container)
        for service in w.services
        for port in service.ports
        if port.container == doc.get("port") and port.exposure == Exposure.PUBLIC
    ]
    if others or not ports or w.reached_on() is None:
        return said
    opening = [w.reached_on()]
    # A virtual machine's server may pass the port on: it opens there as well.
    hosts = {h["id"]: Host.model_validate(h) for h in store.list("host")}
    if passed_by := passed_on_from(hosts, w, int(doc.get("port") or 0)):
        opening.append(passed_by[0])
    return joined(
        [
            tr("{text}.", text=said),
            *(
                tr(
                    "Port {port} of {host} is then open again for everyone who reaches {host}.",
                    port=ports[0],
                    host=_name(store, "host", host_id),
                )
                for host_id in opening
            ),
        ],
        " ",
    )


def _target_check(doc: dict[str, Any]) -> str:
    from opstend.entry import trust

    known = doc.get("upstream_trust")
    return trust.described(trust.TargetTrust.model_validate(known) if known else None)


def _target_certificate_effect(store: Store, p: dict[str, Any]) -> str:
    """How a target's certificate is checked, before and after."""
    doc = store.get("publication", p["publication"]) or {}
    return tr(
        "Change how the target behind {hostname} is checked: before {before}; after {after}",
        hostname=doc.get("hostname"),
        before=_target_check(doc),
        after=_target_check({"upstream_trust": p["trust"]}),
    )


def _path_rules(doc: dict[str, Any]) -> str:
    from opstend.entry import paths
    from opstend.entry.endpoint import PathRule

    rules = [PathRule.model_validate(r) for r in doc.get("paths") or []]
    return paths.described(rules, list(doc.get("path_groups") or []))


def _paths_effect(store: Store, p: dict[str, Any]) -> str:
    """What a published name does with its paths, before and after."""
    doc = store.get("publication", p["publication"]) or {}
    return tr(
        "Change the paths of {hostname}: before {before}; after {after}",
        hostname=doc.get("hostname"),
        before=_path_rules(doc),
        after=_path_rules(p),
    )


def _published_as(store: Store, doc: dict[str, Any]) -> str:
    if doc.get("workload_id") or not doc:
        app = _name(store, "workload", doc.get("workload_id"))
    else:
        from opstend.core.models import Publication
        from opstend.entry.service import target_name

        app = target_name(store, Publication.model_validate(doc))
    if doc.get("protocol") in ("tcp", "udp"):
        protocol, port = str(doc["protocol"]).upper(), doc.get("public_port")
        if doc.get("access"):
            return tr(
                "Forward {protocol} port {port} of the entry to {app} - only for {ranges}",
                protocol=protocol,
                port=port,
                app=app,
                ranges=", ".join(doc["access"]),
            )
        return tr(
            "Forward {protocol} port {port} of the entry to {app} - open to everyone",
            protocol=protocol,
            port=port,
            app=app,
        )
    sign_in = doc.get("sign_in") or {}
    if sign_in.get("mode") == "required":
        said = tr(
            "Publish {app} under https://{hostname} - people sign in first",
            app=app,
            hostname=doc.get("hostname"),
        )
        if sign_in.get("groups"):
            said = tr(
                "Publish {app} under https://{hostname} - people sign in first, only "
                "members of {groups} pass",
                app=app,
                hostname=doc.get("hostname"),
                groups=", ".join(sign_in["groups"]),
            )
        if doc.get("access"):
            return tr("{said}, and only from {ranges}", said=said, ranges=", ".join(doc["access"]))
        return said
    if doc.get("access"):
        return tr(
            "Publish {app} under https://{hostname} - only for {ranges}",
            app=app,
            hostname=doc.get("hostname"),
            ranges=", ".join(doc["access"]),
        )
    return tr(
        "Publish {app} under https://{hostname} - open to everyone who knows the name",
        app=app,
        hostname=doc.get("hostname"),
    )


def _sign_in_effect(store: Store, p: dict[str, Any]) -> str:
    hostname = (store.get("publication", p["publication"]) or {}).get("hostname")
    wanted = p.get("sign_in") or {}
    if wanted.get("mode") != "required":
        return tr(
            "Let everyone who may open {hostname} through without signing in", hostname=hostname
        )
    if wanted.get("groups"):
        return tr(
            "Require sign-in for {hostname}: only for the groups {groups}",
            hostname=hostname,
            groups=", ".join(wanted["groups"]),
        )
    return tr("Require sign-in for {hostname}: anyone who can sign in", hostname=hostname)


def _access_effect(store: Store, p: dict[str, Any]) -> str:
    """Who may open a published name, before and after."""
    doc = store.get("publication", p["publication"]) or {}

    def who(ranges: list[str]) -> str:
        if not ranges:
            return tr("everyone")
        return tr("only {ranges}", ranges=", ".join(ranges))

    return tr(
        "Change who may open {hostname}: before {before}, after {after}",
        hostname=doc.get("hostname"),
        before=who(list(doc.get("access") or [])),
        after=who(list(p.get("access") or [])),
    )


def _guards_effect(p: dict[str, Any]) -> str:
    from opstend.entry import guard

    return str(guard.describe(p))


def _version(image: str) -> str:
    """A new version as a preview names it: its tag and the start of its digest."""
    from opstend.workloads.registry import image_parts, tag_and_digest

    tag, digest = tag_and_digest(image_parts(image)[2])
    return f"{tag} ({digest[:19]})" if digest else tag


def _untried(p: dict[str, Any]) -> bool:
    """An update without its trial on a copy, when none is possible: only in a step that
    waits for a person (`jobs.PERSON`), whom the engine and the API make sure of."""
    return p.get("untried") is True and p.get(PERSON) is True


# Changes of an application that are tried on a copy of its data first (`UpdateOps.change`).
TRIED_FIRST = ("workload.update", "workload.configure", "workload.egress", "workload.rewire")


def _without_trial(p: dict[str, Any]) -> dict[str, bool]:
    """A person's own "update without a trial" (`api.workloads.untried`): in Proxmox
    containers no copy is made then (`UpdateOps.change`)."""
    return {"without_trial": True} if _asked_without_trial(p) else {}


def _asked_without_trial(p: dict[str, Any]) -> bool:
    return _untried(p) and p.get("skip_trial") is True


def _no_copy_asked(store: Store, p: dict[str, Any]) -> bool:
    """Whether this update makes no copy because a person asked for it so."""
    from opstend.workloads.backups import sealed_copy
    from opstend.workloads.models import Workload

    doc = store.get("workload", str(p.get("workload")))
    return bool(doc) and _asked_without_trial(p) and sealed_copy(Workload.model_validate(doc))


def _trial_gap(store: Store, p: dict[str, Any]) -> str:
    """Why the change of this step cannot be tried on a copy, "" where it can."""
    from opstend.workloads.backups import no_sandbox, yes_needed
    from opstend.workloads.models import Workload

    doc = store.get("workload", str(p.get("workload")))
    if not doc:
        return ""
    w = Workload.model_validate(doc)
    return no_sandbox(w) or yes_needed(w)


def with_a_yes(store: Store, step: Step) -> Step:
    """Where no trial is possible, that is known when the job is made: the step then waits
    for a person, whose approval is the yes to a change without one (`_untried`)."""
    if step.action not in TRIED_FIRST or step.params.get("failed"):
        return step  # nothing that did not install is tried on a copy
    if not _trial_gap(store, step.params):
        return step
    return step.model_copy(update={"params": {**step.params, "untried": True, PERSON: True}})


def _without_trial_said(store: Store, p: dict[str, Any], said: str) -> str:
    from opstend.workloads.backups import unproven_goes_on
    from opstend.workloads.models import Workload

    if p.get("no_room"):
        return tr(
            "{change}. There is no room to try it on a copy, so it is changed without a "
            "trial, and the backup made right before stays the way back",
            change=said,
        )
    if p.get("failed") or not _trial_gap(store, p):
        return said
    if _lowers(store, p):
        return tr(
            "{change}. It is tried on a copy that cannot reach the internet first. If it "
            "does not pass there, nothing is changed. Where no copy can be made, no service "
            "is given less than it uses now, or than suggested where that cannot be read",
            change=said,
        )
    text = tr(
        "{change}. It is tried on a copy that cannot reach the internet first. Where that "
        "is not possible, it is changed without a trial, and the backup made right before "
        "stays the way back",
        change=said,
    )
    note = unproven_goes_on(Workload.model_validate(store.get("workload", str(p.get("workload")))))
    return tr("{what}. {then}", what=text, then=note) if note else text


def brief(store: Store, action: str, params: dict[str, Any]) -> str:
    """A short title for a change of an application in a guest, whose effect carries what
    a person has to know about the pause and the trial; "" where the effect will do."""
    doc = store.get("workload", str(params.get("workload"))) or {}
    runtime = str(doc.get("runtime") or "")
    waits = lacks(runtime, Can.READ_WHILE_RUNNING)
    if action not in TRIED_FIRST or not (waits or traits_of(runtime).own_machine):
        return ""
    name = str(doc.get("name") or doc["id"])
    if action == "workload.update":
        return tr("Update {workload}", workload=name)
    if action == "workload.configure":
        return tr("Change the settings of {workload}", workload=name)
    if action == "workload.egress":
        return tr("Change which hosts {workload} may reach", workload=name)
    return tr("Connect {workload} anew", workload=name)


def power_text(action: str, workload: str) -> str:
    return {
        "start": tr("Start {workload}", workload=workload),
        "stop": tr("Stop {workload}", workload=workload),
        "restart": tr("Restart {workload}", workload=workload),
    }[action]


def _the_stop(store: Store, p: dict[str, Any]) -> dict[str, Any] | None:
    """The job with which someone stopped, on purpose, the application this step starts."""
    doc = store.get("workload", p["workload"]) or {}
    if p["action"] == "stop" or not (doc.get("state") == "stopped" and doc.get("keep_stopped")):
        return None
    stops = [
        j
        for j in store.list("job")
        if j.get("target") == f"workload/{p['workload']}"
        and j.get("state") == "succeeded"
        and any(
            s.get("action") == "workload.power" and s.get("params", {}).get("action") == "stop"
            for s in j.get("steps") or []
        )
    ]
    return max(stops, key=lambda j: str(j.get("updated_at")), default=None)


def _who_stopped_it(store: Store, p: dict[str, Any], text: str) -> str:
    """Starting an application someone stopped on purpose says who did, with which job and
    why: they may need it to stay stopped (a test that has its memory, say)."""
    job = _the_stop(store, p)
    if job is None:
        return text
    known = {
        "text": text,
        "who": _name(store, "user", job.get("requested_by")),
        "when": datetime.fromisoformat(str(job["updated_at"])),
        "job": job["id"],
    }
    if job.get("reason"):
        return tr(
            "{text}. {who} stopped it on {when:%Y-%m-%d %H:%M} (job {job}): {reason}. Ask "
            "before you start it, if it is still needed stopped",
            **known,
            reason=str(job["reason"]).rstrip(". "),
        )
    return tr(
        "{text}. {who} stopped it on {when:%Y-%m-%d %H:%M} (job {job}) without giving a "
        "reason. Ask before you start it, if it may still be needed stopped",
        **known,
    )


def _no_longer_waits(doc: dict[str, Any], p: dict[str, Any]) -> str:
    """Right before a start self-management makes after a cut-off update (`cut_off` names
    the job): why it is not made after all, or "". A person may have stopped, changed or
    removed the application since the job was proposed."""
    if "cut_off" not in p:
        return ""
    waits = (doc.get("cut_off") or {}).get("job") == p["cut_off"]
    if waits and doc.get("state") == "failed" and not doc.get("keep_stopped"):
        return ""
    return tr("The application does not wait to be started any more; nothing was started.")


def _is_stopped(store: Store, p: dict[str, Any]) -> bool:
    return bool((store.get("workload", p["workload"]) or {}).get("state") == "stopped")


def _pause(store: Store, p: dict[str, Any], text: str) -> str:
    """`text` with what a copy of the data costs where it can only be read while the
    application stands (a Proxmox container): how long, from what the last backup held."""
    doc = store.get("workload", str(p.get("workload"))) or {}
    waits = lacks(str(doc.get("runtime") or ""), Can.READ_WHILE_RUNNING)
    if not waits or doc.get("state") == "stopped":
        return text
    mine = sorted(
        (
            d
            for d in store.list("backup")
            if d.get("workload_id") == doc.get("id") and d.get("state") == "complete"
        ),
        key=lambda d: str(d.get("created_at")),
    )
    held = sum(int(v.get("bytes") or 0) for v in mine[-1].get("volumes", [])) if mine else 0
    if not held:
        return tr(
            "{action}. It stands still while its data is copied: the first time about half "
            "a minute for each gigabyte",
            action=text,
        )
    from opstend.workloads.backups import size_text

    return trn(
        "{action}. It stands still while its data is copied: about {minutes} minute, "
        "going by the last backup ({size})",
        "{action}. It stands still while its data is copied: about {minutes} minutes, "
        "going by the last backup ({size})",
        action=text,
        size=size_text(held),
        minutes=max(1, math.ceil(held / relocate.COPY_RATE / 60)),
        by="minutes",
    )


def _stays_stopped(store: Store, p: dict[str, Any], text: str) -> str:
    """The text of an update; of a stopped application it says that nothing starts."""
    if _is_stopped(store, p):
        text = tr("{update}. It is stopped and stays stopped", update=text)
    if _no_copy_asked(store, p):
        return _pause(
            store,
            p,
            tr(
                "{update}. Without a trial on a copy, as asked: the backup made right "
                "before stays the way back",
                update=text,
            ),
        )
    if _trial_gap(store, p):
        return _pause(store, p, _without_trial_said(store, p, text))
    return _pause(store, p, _untried_text(p, text))


def _untried_text(p: dict[str, Any], text: str) -> str:
    """An update a person allowed without its trial says so in its preview."""
    if not (p.get("untried") and p.get(PERSON)):
        return text
    return tr(
        "{update}. If there is no room for the trial copy (its downloads do not fit a second "
        "time, or the server has too little memory), it is updated without trying it on a "
        "copy; the backup made right before stays the way back",
        update=text,
    )


def _adapter_update_text(p: dict[str, Any], workload: str, tried: bool = True) -> str:
    """The step of an adapter update: the version and the exact images it runs.
    `tried`: whether a trial on a copy is possible, and so may be promised."""
    images = p.get("images") or {}
    source = p.get("source") or {}
    if not tried and not source:
        if not images:
            return tr(
                "Update {workload} to version {version} of its adapter; its images stay",
                workload=workload,
                version=p["adapter"],
            )
        return tr(
            "Update {workload} to version {version} of its adapter: {versions}",
            workload=workload,
            version=p["adapter"],
            versions=", ".join(
                f"{name} {_version(image)}" for name, image in sorted(images.items())
            ),
        )
    if source and p.get("tried"):
        return tr(
            "Update {workload} to version {version} of its adapter: {versions}. The image of "
            "{services} is built from source at commit {commit} of {repository}; exactly the "
            "image the review tried is installed ({ids}), and nothing is built. First tried "
            "on a copy of its data",
            workload=workload,
            version=p["adapter"],
            versions=", ".join(
                f"{name} {_version(image)}" for name, image in sorted(images.items())
            ),
            services=", ".join(source["services"]),
            commit=str(source["commit"])[:12],
            repository=source["repository"],
            ids=", ".join(
                f"{name} {str(i).removeprefix('sha256:')[:12]}"
                for name, i in sorted(p["tried"].items())
            ),
        )
    if source:
        return tr(
            "Update {workload} to version {version} of its adapter: {versions}. The image of "
            "{services} is built from source at commit {commit} of {repository}; the image "
            "that build made is carried to its host, or it is built there first. First tried "
            "on a copy of its data",
            workload=workload,
            version=p["adapter"],
            versions=", ".join(
                f"{name} {_version(image)}" for name, image in sorted(images.items())
            ),
            services=", ".join(source.get("services") or []),
            commit=str(source.get("commit", ""))[:12],
            repository=source.get("repository", "?"),
        )
    if not images:
        return tr(
            "Update {workload} to version {version} of its adapter; its images stay. First "
            "tried on a copy of its data",
            workload=workload,
            version=p["adapter"],
        )
    return tr(
        "Update {workload} to version {version} of its adapter: {versions}. First tried on a "
        "copy of its data",
        workload=workload,
        version=p["adapter"],
        versions=", ".join(f"{name} {_version(image)}" for name, image in sorted(images.items())),
    )


def _backup_time(store: Store, p: dict[str, Any]) -> datetime:
    doc = store.get("backup", str(p.get("backup")))
    if doc is None:
        raise JobError(tr("This backup no longer exists."))
    if doc.get("workload_id") != p.get("workload"):
        # The preview names the application: it must be the one that would change.
        raise JobError(tr("This backup belongs to another application."))
    return datetime.fromisoformat(doc["created_at"])


def _fetch_said(store: Store, p: dict[str, Any], workload: str) -> str:
    node = _name(store, "node", p["node"])
    if not p.get("location"):
        return tr(
            "Bring a copy of {workload} back from outside to {node}",
            workload=workload,
            node=node,
        )
    said = tr(
        "Bring a copy of {workload} back from {place} to {node}",
        workload=workload,
        place=_name(store, "storage_location", p["location"]),
        node=node,
    )
    if not p.get("unsure"):
        return said
    warned = tr("The storage there is damaged, and it cannot be told whether this copy is whole.")
    return joined([said, warned], ". ")


def _delete_backup_said(store: Store, p: dict[str, Any], workload: str) -> str:
    said = tr(
        "Delete the backup of {workload} from {when:%Y-%m-%d %H:%M}",
        workload=workload,
        when=_backup_time(store, p),
    )
    if not thinning.held(store, "", str(p.get("workload"))):
        return said
    return tr(
        "{said}. Its repository does not pass the check: it may be the last one from which "
        "everything can be restored",
        said=said,
    )


def _copies(store: Store, p: dict[str, Any]) -> list[dict[str, Any]]:
    found = aside.entry(store, str(p.get("workload")), str(p.get("aside")))
    return aside.members(store, found) if found else []


def _put_back_said(store: Store, p: dict[str, Any], workload: str) -> str:
    entry = aside.entry(store, str(p.get("workload")), str(p.get("aside")))
    if entry is None:
        raise JobError(tr("This copy no longer exists."))
    found = aside.members(store, entry)
    first = tr(
        "Put the data of {workload} from before a restore back ({name}, {size}, kept until "
        "{until}). The application is stopped for it and started again if it ran",
        workload=workload,
        name=aside.names(found),
        size=size_text(sum(int(e["bytes"]) for e in found)),
        until=str(entry["until"])[:10],
    )
    if p.get("keep_old"):
        rest = tr(
            "What it holds now is kept for 7 days on the server it runs on. If that cannot be "
            "done when the job runs, nothing is changed"
        )
    elif (p.get("keep_why") or {}).get("why") == "half":
        rest = tr("What it holds now is half written and is not kept")
    else:
        why = p.get("keep_why") or {}
        lost = tr("What it holds now is lost")
        because = (
            tr(
                "for lack of room: a copy needs {size}, {free} are free in {where} and {keep} "
                "must stay free",
                size=size_text(int(why["bytes"])),
                free=size_text(int(why["free"])),
                keep=size_text(int(why["keep"])),
                where=str(why.get("where") or ""),
            )
            if why.get("why") == "room"
            else tr("its server cannot keep a copy of it")
        )
        rest = tr("{first}: {why}", first=lost, why=because)
    return tr("{first}. {rest}", first=first, rest=rest)


def _delete_aside_said(store: Store, p: dict[str, Any], workload: str) -> str:
    entry = aside.entry(store, str(p.get("workload")), str(p.get("aside")))
    if entry is None:
        raise JobError(tr("This copy no longer exists."))
    return tr(
        "Delete the copy of the data of {workload} from before a restore ({name}, {size}), "
        "kept on {machine} until {until}. It cannot be brought back",
        workload=workload,
        name=aside.names(aside.members(store, entry)),
        size=size_text(sum(int(e["bytes"]) for e in aside.members(store, entry))),
        machine=name_of(store, str(entry["host"])),
        until=str(entry["until"])[:10],
    )


def _restore_unsaved(p: dict[str, Any], workload: str, when: Any) -> str:
    """What is said of a restore without saving first; whether the old data stays."""
    if p.get("keep_old"):
        return tr(
            "Restore {workload} to the backup of {when:%Y-%m-%d %H:%M}. The data that is there now is NOT saved as a backup first; a copy of it is kept for 7 days on the server it runs on. Who may reach it, and whether it is stopped, stay as they are today",
            workload=workload,
            when=when,
        )
    lost = tr(
        "Restore {workload} to the backup of {when:%Y-%m-%d %H:%M}. The data that is there now is NOT saved first and is lost. Who may reach it, and whether it is stopped, stay as they are today",
        workload=workload,
        when=when,
    )
    why = p.get("keep_why") or {}
    match why.get("why"):
        case "room":
            reason = tr(
                "No copy of it is kept, for lack of room: the copy needs {size}, {free} are "
                "free in {where} and {keep} must stay free. To keep one, make room and ask "
                "again, or save the data first",
                size=size_text(int(why["bytes"])),
                free=size_text(int(why["free"])),
                keep=size_text(int(why["keep"])),
                where=str(why.get("where") or ""),
            )
        case "guest":
            reason = tr(
                "No copy of it is kept: OpsTend keeps none for an application in a Proxmox "
                "container or a virtual machine"
            )
        case "server":
            reason = tr(
                "No copy of it is kept: its server cannot make one yet (it runs an older "
                "OpsTend or does not answer)"
            )
        case _:
            return lost
    return tr("{first}. {rest}", first=lost, rest=reason)


def _delete_set_aside_said(store: Store, p: dict[str, Any], workload: str) -> str:
    """Which backups exist only in what is about to go, by their dates."""
    entry = set_aside.entry(store, str(p.get("workload")), str(p.get("node")), str(p.get("aside")))
    if entry is None:
        raise JobError(tr("These damaged backups no longer exist."))
    records = (store.get("backup", str(b)) for b in entry.get("backups") or [])
    dates = sorted(
        f"{datetime.fromisoformat(r['created_at']):%Y-%m-%d %H:%M}" for r in records if r
    )
    node = _name(store, "node", str(p.get("node")))
    if not dates:
        return tr(
            "Delete the damaged backups of {workload} on {node}. No backup is only there",
            workload=workload,
            node=node,
        )
    return trn(
        "Delete the damaged backups of {workload} on {node}. {count} backup exists only there and goes with them: {dates}",
        "Delete the damaged backups of {workload} on {node}. {count} backups exist only there and go with them: {dates}",
        count=len(dates),
        workload=workload,
        node=node,
        dates=", ".join(dates),
    )


def _minutes(p: dict[str, Any]) -> str:
    """The time a step waits at most, from its `minutes`."""
    minutes = int(p.get("minutes") or 0)
    if minutes < 120:
        return trn("{minutes} minute", "{minutes} minutes", minutes=minutes, by="minutes")
    return trn("{hours} hour", "{hours} hours", hours=-(-minutes // 60), by="hours")


def _patch_effect(store: Store, p: dict[str, Any], host: str) -> str:
    """What installing the updates does, and what happens when it fails."""
    from opstend.updates import host_security, host_way_back

    doc = store.get("host", p["host"]) or {}
    if not p.get("security_only"):
        text = tr("Install updates on {host}", host=host)
    elif host_security.manager_of(doc) == "pacman":
        text = tr(
            "Install all updates on {host} if one of them fixes a security issue: Arch Linux "
            "supports only complete upgrades",
            host=host,
        )
    else:
        text = tr("Install security updates on {host}", host=host)
    if p.get("removes"):
        text = tr(
            "{text}. This removes {packages}",
            text=text,
            packages=", ".join(str(name) for name in p["removes"]),
        )
    if p.get("way_back") == "zfsbootmenu":
        return tr(
            "{text}. If the update fails and its agent answers, OpsTend boots the saved "
            "ZFS environment. If the machine cannot be reached, choose it in ZFSBootMenu",
            text=text,
        )
    if p.get("way_back"):
        return tr(
            "{text}. If the package manager or the check after it fails, OpsTend goes back "
            "to the snapshot",
            text=text,
        )
    reason = host_way_back.find(store, p["host"]).reason if "way_back" in p else ""
    return tr(
        "{text}. No way back on this host: {reason}. If the update fails, the machine stays "
        "as the update left it",
        text=text,
        reason=reason or tr("this job takes no snapshot first"),
    )


def _apps(store: Store, p: dict[str, Any]) -> str:
    return ", ".join(_name(store, "workload", w) for w in p.get("workloads") or [])


# How long the applications of a machine are stopped for its update, until OpsTend has
# measured it on that machine.
APPS_STOP_GUESS = 10
# How often a removal with data looks again for backups still there, and how far apart.
PURGE_WAIT_ROUNDS = 24
PURGE_WAIT_S = 5.0


def _apps_stop_effect(store: Store, p: dict[str, Any], host: str) -> str:
    """Which applications stop, why, and for about how long."""
    from opstend.updates import host_way_back

    last = host_way_back.record(store, p["host"]).get("apps_minutes")
    text = tr(
        "Stop the applications on {host} ({apps}) and remove their containers; their data "
        "stays. Going back to the snapshot then loses nothing they wrote",
        host=host,
        apps=_apps(store, p),
    )
    if last == 1:
        return tr(
            "{text}. They start again after the check; at the last update of this machine "
            "they were stopped for a minute at most",
            text=text,
        )
    if last:
        return trn(
            "{text}. They start again after the check; at the last update of this machine they "
            "were stopped for {minutes} minute",
            "{text}. They start again after the check; at the last update of this machine "
            "they were stopped for {minutes} minutes",
            text=text,
            minutes=last,
            by="minutes",
        )
    return trn(
        "{text}. They start again after the check, expected after about {minutes} minute; longer "
        "if the machine has to reboot",
        "{text}. They start again after the check, expected after about {minutes} minutes; "
        "longer if the machine has to reboot",
        text=text,
        minutes=APPS_STOP_GUESS,
        by="minutes",
    )


def short_title(action: str, params: dict[str, Any]) -> str:
    """The title of a job whose preview (`descriptions`) is a paragraph; "" otherwise."""
    if action == "container.protect":
        return tr("Create the copy {name} anew with protection", name=params["name"])
    if action == "container.adopt":
        return tr("Create {name} anew with protection, with its data", name=params["name"])
    if action == "container.remove_unprotected":
        return tr("Remove the copy {name} without protection", name=params["name"])
    return ""


def _with_other_passwords(store: Store, p: dict[str, Any], said: str) -> str:
    """`said`, and a warning where a kept backup was made with other passwords."""
    others = kept.other_passwords(store, str(p.get("workload") or ""), str(p.get("backup") or ""))
    if not others:
        return said
    warning = tr(
        "This backup was made with another password for: {names}. The restored data may "
        "not open with the one set now.",
        names=", ".join(others),
    )
    return joined([said, warning], " ")


def _removal_said(store: Store, p: dict[str, Any], workload: str) -> str:
    """What the job that removes an application says: what it does, what goes with it and
    what stays, and that "delete data" also takes the old copy a move left behind."""
    from opstend.workloads import removal

    purge, backups = bool(p.get("purge")), bool(p.get("backups", True))
    if purge and backups:
        text = tr(
            "Remove {workload} and delete its data, its secrets and its backups on your machines",
            workload=workload,
        )
    elif purge:
        text = tr(
            "Remove {workload} and delete its data; its backups and passwords stay",
            workload=workload,
        )
    else:
        text = tr("Remove {workload}; keep its data", workload=workload)
    ident = str(p.get("workload"))
    old = removal.question(store, ident) if purge else ""
    more = [*removal.goes(store, ident, purge, backups), *([old] if old else [])]
    return joined([tr("{text}.", text=text), *more], " ") if more else text


def descriptions(store: Store) -> dict[str, tuple[str, Callable[[dict[str, Any]], str]]]:
    n = lambda kind, key: lambda p: _name(store, kind, p.get(key))  # noqa: E731
    w = n("workload", "workload")

    def wh(p: dict[str, Any]) -> str:
        doc = store.get("workload", p["workload"]) or {}
        return _name(store, "host", p.get("host") or doc.get("host_id"))

    g, h, d, s = (
        n("guest", "guest"),
        n("host", "host"),
        n("device", "device"),
        n("service", "service"),
    )
    return {
        "guest.power": (
            Category.POWER,
            lambda p: POWER[p["action"]](g(p)),
        ),
        "guest.snapshot": (
            Category.BACKUP,
            lambda p: tr("Create snapshot '{p_name}' of {g_p}", p_name=p["name"], g_p=g(p)),
        ),
        "guest.snapshot_rollback": (
            Category.POWER,
            lambda p: tr("Roll {g_p} back to snapshot '{p_name}'", g_p=g(p), p_name=p["name"]),
        ),
        "guest.snapshot_delete": (
            Category.BACKUP,
            lambda p: tr("Delete snapshot '{p_name}' of {g_p}", p_name=p["name"], g_p=g(p)),
        ),
        "guest.backup": (
            Category.BACKUP,
            lambda p: tr(
                "Back up {guest} to {destination}",
                guest=g(p),
                destination=p.get("destination") or tr("the default target"),
            ),
        ),
        "guest.clone": (
            Category.DEPLOY,
            lambda p: tr(
                "Create {p_name} from template {g_guest_p_template}",
                p_name=p["name"],
                g_guest_p_template=g({"guest": p["template"]}),
            ),
        ),
        "guest.migrate": (
            Category.RESCHEDULE,
            lambda p: tr("Move {g_p} to {h_p}", g_p=g(p), h_p=h(p)),
        ),
        "service.restart": (
            Category.RESTART,
            lambda p: tr("Restart {s_p} and check its health", s_p=s(p)),
        ),
        "host.patch": (Category.PATCH, lambda p: _patch_effect(store, p, h(p))),
        "host.update_snapshot": (
            Category.PATCH,
            lambda p: (
                tr(
                    "Take a Proxmox snapshot of {guest} as the way back for the update of {host}",
                    guest=g(p),
                    host=h(p),
                )
                if p.get("way") == "proxmox"
                else tr("Save a ZFS boot environment for the update of {host}", host=h(p))
                if p.get("way") == "zfsbootmenu"
                else tr(
                    "Take a snapper snapshot of the root file system of {host} as the way "
                    "back for its update",
                    host=h(p),
                )
            ),
        ),
        "host.update_check": (
            Category.PATCH,
            lambda p: trn(
                "Check {host} after the update: reboot it if the update asks for it, wait up to "
                "{minutes} minute for its agent and its OpsTend node, and compare its failed "
                "services with before. If the check fails, go back to the snapshot",
                "Check {host} after the update: reboot it if the update asks for it, wait up "
                "to {minutes} minutes for its agent and its OpsTend node, and compare its "
                "failed services with before. If the check fails, go back to the snapshot",
                host=h(p),
                minutes=round(hostpower.PATIENCE / 60),
                by="minutes",
            ),
        ),
        "host.update_keep": (
            Category.PATCH,
            lambda p: tr(
                "Keep the update of {host}: remove the snapshots of earlier updates; this "
                "one stays as the way back until the next update proved good",
                host=h(p),
            ),
        ),
        "host.update_vote": (
            Category.PATCH,
            lambda p: tr(
                "Take the vote of {node} away until the update of {host} proved good, so that "
                "going back to the snapshot cannot make the cluster forget what it decided. "
                "Another node votes in its place where one may; if {node} leads the cluster, "
                "another controller takes over the lead and carries this job on",
                node=_name(store, "node", p.get("node")),
                host=h(p),
            ),
        ),
        "host.update_vote_back": (
            Category.PATCH,
            lambda p: tr(
                "Give {node} its vote back once it is healthy",
                node=_name(store, "node", p.get("node")),
            ),
        ),
        "host.update_apps_stop": (Category.PATCH, lambda p: _apps_stop_effect(store, p, h(p))),
        "host.update_apps_start": (
            Category.PATCH,
            lambda p: tr(
                "Start the applications on {host} again ({apps}) and check them",
                host=h(p),
                apps=_apps(store, p),
            ),
        ),
        "host.reboot": (
            Category.POWER,
            lambda p: hostpower.describe(
                store,
                p["host"],
                h(p),
                bool(p.get("anyway")),
                computers.cut_off_by_restart(store, p["host"], computers.window_zone(store))
                if p.get("anyway")
                else "",
            ),
        ),
        "container.protect": (
            Category.NETWORK,
            lambda p: joined(
                [
                    tr(
                        "Create the copy {name} on {host} anew with protection (own user "
                        "namespace, dropped capabilities, no new privileges). Its original "
                        "keeps running. The old copy is stopped and set aside; it is removed "
                        "only when the new one stands as it stood, otherwise it comes back "
                        "as it was. Files the old copy wrote as root are given to the "
                        "original's users and lose set-user-ID.",
                        name=p["name"],
                        host=h(p),
                    ),
                    tr(
                        "This applies to the volumes OpsTend made for the application. "
                        "Other volumes stay as they are: files the old copy wrote there as "
                        "root may no longer be readable afterwards. The result names them."
                    ),
                ],
                " ",
            ),
        ),
        "container.adopt": (
            Category.NETWORK,
            lambda p: tr(
                "Create {members} on {host} anew with protection; their original is gone. "
                "They are stopped, the files in {volumes} get new owners and set-user-ID "
                "bits of files written as root are dropped. Until a new container has "
                "started, a failure puts everything back; after that there is no easy way "
                "back. There is no backup of this data; to make one first, run on {host}: "
                "{commands}",
                members=", ".join(str(p.get("members") or p["name"]).split()),
                volumes=", ".join(str(p.get("volumes", "")).split()) or "–",
                commands="; ".join(
                    f"podman volume export {v} --output {v}.tar"
                    for v in str(p.get("volumes", "")).split()
                )
                or "–",
                host=h(p),
            ),
        ),
        "container.remove_unprotected": (
            Category.NETWORK,
            lambda p: tr(
                "Remove the copy {name} without protection from {host}. Its volumes and "
                "their data stay.",
                name=p["name"],
                host=h(p),
            ),
        ),
        ssh_keys.ACTION: (
            Category.NETWORK,
            lambda p: trn(
                "Allow SSH sign-in on {host} with keys only, no passwords. OpsTend writes "
                "{file}, after a key has signed in there in the last {days} day",
                "Allow SSH sign-in on {host} with keys only, no passwords. OpsTend writes "
                "{file}, after a key has signed in there in the last {days} days",
                by="days",
                host=h(p),
                file=str(ssh_keys.DROP_IN),
                days=ssh_keys.DAYS,
            ),
        ),
        memory_guard.ACTION: (
            Category.HARDENING,
            lambda p: _memory_guard_text(p, h(p)),
        ),
        "host.bridge_vlan_aware": (
            Category.NETWORK,
            lambda p: tr("Make bridge {bridge} VLAN-aware", bridge=p["bridge"]),
        ),
        "network.port_vlans": (
            Category.NETWORK,
            lambda p: tr(
                "Allow VLAN {add_vlan} on {d_p} port {p_port}",
                add_vlan=p["add_vlan"],
                d_p=d(p),
                p_port=p["port"],
            ),
        ),
        "network.port_profile": (
            Category.NETWORK,
            lambda p: tr(
                "Assign profile {profile} to {d_p} port {p_port}",
                profile=p["profile"],
                d_p=d(p),
                p_port=p["port"],
            ),
        ),
        "network.device_restart": (
            Category.POWER,
            lambda p: tr("Restart {d_p}", d_p=d(p)),
        ),
        "network.device_upgrade": (
            Category.UPGRADE,
            lambda p: tr("Install firmware on {d_p}", d_p=d(p)),
        ),
        "network.poe_cycle": (
            Category.POWER,
            lambda p: tr("Power-cycle PoE on {d_p} port {p_port}", d_p=d(p), p_port=p["port"]),
        ),
        "network.client_block": (
            Category.NETWORK,
            lambda p: (
                tr("Block client {mac}", mac=p["mac"])
                if p.get("block", True)
                else tr("Unblock client {mac}", mac=p["mac"])
            ),
        ),
        "network.firewall_block": (
            Category.NETWORK,
            lambda p: tr(
                "Block traffic {name_store_network_p_src} → {name_store_network_p_dst}",
                name_store_network_p_src=_name(store, "network", p["src"]),
                name_store_network_p_dst=_name(store, "network", p["dst"]),
            ),
        ),
        "publication.withdraw": (
            Category.QUARANTINE,
            lambda p: _leaving_effect(
                _reopens(
                    store,
                    p["publication"],
                    tr(
                        "Withdraw public access ({hostname})",
                        hostname=(store.get("publication", p["publication"]) or {}).get("hostname"),
                    ),
                ),
                p,
            ),
        ),
        "publication.publish": (Category.NETWORK, lambda p: _publish_effect(store, p)),
        "publication.remove": (
            Category.NETWORK,
            lambda p: _leaving_effect(
                _reopens(
                    store,
                    p["publication"],
                    tr(
                        "Remove the public entry {hostname}: the name no longer leads to the "
                        "application",
                        hostname=(store.get("publication", p["publication"]) or {}).get("hostname"),
                    ),
                ),
                p,
            ),
        ),
        "publication.sign_in": (Category.NETWORK, lambda p: _sign_in_effect(store, p)),
        "publication.access": (Category.NETWORK, lambda p: _access_effect(store, p)),
        "publication.paths": (Category.NETWORK, lambda p: _paths_effect(store, p)),
        "publication.target_certificate": (
            Category.NETWORK,
            lambda p: _target_certificate_effect(store, p),
        ),
        "entry.guards": (Category.SYSTEM, lambda p: _guards_effect(p)),
        "entry.apply": (
            Category.RESTART,
            lambda p: _apply_effect(store),
        ),
        "entry.image": (Category.DEPLOY, lambda p: _image_effect(store, p)),
        "entry.release": (
            Category.DEPLOY,
            lambda p: tr(
                "Take {name} out of service: firewall rules and paths made for it are removed",
                name=w(p),
            ),
        ),
        "workload.backup": (
            Category.BACKUP,
            lambda p: _pause(
                store,
                p,
                tr("Back up {workload}", workload=w(p))
                if lacks(
                    str((store.get("workload", str(p.get("workload"))) or {}).get("runtime") or ""),
                    Can.READ_WHILE_RUNNING,
                )
                else tr("Back up {workload} (it stops for a moment)", workload=w(p)),
            ),
        ),
        "workload.verify_backup": (
            Category.BACKUP,
            lambda p: tr(
                "Test restoring {workload} from the backup of {when:%Y-%m-%d %H:%M} in a sealed sandbox",
                workload=w(p),
                when=_backup_time(store, p),
            ),
        ),
        "workload.restore": (
            Category.DEPLOY,
            lambda p: secrets_carry.question(
                p,
                _with_other_passwords(
                    store,
                    p,
                    _restore_unsaved(p, w(p), _backup_time(store, p))
                    if p.get("unsaved") and not p.get("no_data")
                    else tr(
                        "Restore {workload} to the backup of {when:%Y-%m-%d %H:%M}. There is no data left that could be saved first. Who may reach it, and whether it is stopped, stay as they are today",
                        workload=w(p),
                        when=_backup_time(store, p),
                    )
                    if p.get("no_data")
                    else tr(
                        "Restore {workload} to the backup of {when:%Y-%m-%d %H:%M}; data that is there now is backed up first. Who may reach it, and whether it is stopped, stay as they are today",
                        workload=w(p),
                        when=_backup_time(store, p),
                    ),
                ),
                store,
            ),
        ),
        "workload.update": (
            Category.DEPLOY,
            lambda p: model_release.noted(
                (p.get("images") or {}).values(),
                candidates.with_checks(
                    store,
                    p,
                    _and_secrets_pause(
                        store,
                        p,
                        _stays_stopped(
                            store,
                            p,
                            _and_new_ports(
                                store,
                                p,
                                _adapter_update_text(
                                    p, w(p), not (_trial_gap(store, p) or p.get("failed"))
                                )
                                if p.get("adapter")
                                else tr(
                                    "Update {workload}: build {versions} from source, sealed in on its host; then try it on a copy of its data",
                                    workload=w(p),
                                    versions=", ".join(
                                        f"{name} {_version(image)}"
                                        for name, image in sorted(p["images"].items())
                                    ),
                                )
                                if any(
                                    str(i).startswith("localhost/opstend-built/")
                                    for i in p["images"].values()
                                )
                                else tr(
                                    "Update {workload}: {versions}. First tried on a copy of its data"
                                    if not _trial_gap(store, p)
                                    else "Update {workload}: {versions}",
                                    workload=w(p),
                                    versions=", ".join(
                                        f"{name} {_version(image)}"
                                        for name, image in sorted(p["images"].items())
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        ),
        "workload.run_action": (
            Category.DEPLOY,
            lambda p: tr(
                "Run in {workload} ({service}): {command}",
                workload=w(p),
                service=control_action(store, p)["service"],
                command=shlex.join(control_action(store, p)["command"]),
            ),
        ),
        "workload.configure": (
            Category.DEPLOY,
            lambda p: _configure_effect(store, p),
        ),
        "workload.egress": (
            Category.NETWORK,
            lambda p: _without_trial_said(
                store,
                p,
                tr(
                    "Allow {workload} to reach these hosts: {hosts}",
                    workload=w(p),
                    hosts=", ".join(p["network"]["egress_hosts"]),
                ),
            ),
        ),
        "workload.rewire": (
            Category.DEPLOY,
            lambda p: _without_trial_said(
                store,
                p,
                tr(
                    "Give {workload} new keys for the services it uses (short interruption)",
                    workload=w(p),
                )
                if p.get("rotate")
                else tr(
                    "Connect {workload} to the services it uses as they are now (short "
                    "interruption). First tried on a copy of its data"
                    if not _trial_gap(store, p)
                    else "Connect {workload} to the services it uses as they are now (short "
                    "interruption)",
                    workload=w(p),
                ),
            ),
        ),
        "workload.recover": (
            Category.RESCHEDULE,
            lambda p: (
                tr(
                    "Start {workload} on {host} from the backup of {when:%Y-%m-%d %H:%M}",
                    workload=w(p),
                    host=_name(store, "host", p["host"]),
                    when=_backup_time(store, p),
                )
                if p["backup"]
                else tr(
                    "Start {workload} on {host}",
                    workload=w(p),
                    host=_name(store, "host", p["host"]),
                )
            ),
        ),
        "workload.offsite_push": (
            Category.BACKUP,
            lambda p: (
                tr("Copy OpsTend's own state to the storage outside")
                if p.get("state_only")
                else tr(
                    "Copy the backup of {workload} from {when:%Y-%m-%d %H:%M} to {location}",
                    workload=w(p),
                    when=_backup_time(store, p),
                    location=_location(store, p).name,
                )
            ),
        ),
        "storage.check": (
            Category.BACKUP,
            lambda p: tr(
                "Test the storage {name} from every machine that may copy",
                name=_location(store, p).name,
            ),
        ),
        "storage.start_new": (
            Category.BACKUP,
            lambda p: tr(
                "Start a new folder on the storage {name} for the copies and keep the damaged "
                "one for reading only. About {size} are copied there again; until you remove "
                "the old one, both take room at the provider.",
                name=_location(store, p).name,
                size=size_text(superseded.to_copy(store, str(p["location"]))),
            ),
        ),
        "storage.send_state": (
            Category.BACKUP,
            lambda p: tr(
                "Copy OpsTend's own state to the storage {name} and read it back",
                name=_location(store, p).name,
            ),
        ),
        "workload.offsite_verify": (
            Category.BACKUP,
            lambda p: tr(
                "Check the copy of {workload} from {when:%Y-%m-%d %H:%M} in the storage outside",
                workload=w(p),
                when=_backup_time(store, p),
            ),
        ),
        "workload.offsite_fetch": (Category.DEPLOY, lambda p: _fetch_said(store, p, w(p))),
        "workload.delete_backup": (Category.BACKUP, lambda p: _delete_backup_said(store, p, w(p))),
        "workload.disk_checked": (
            Category.BACKUP,
            lambda p: tr(
                "I checked the disk of {machine}: start a new repository for the backups of "
                "{workload} there, keep the damaged one, and back up now (the application "
                "stops for a moment)",
                machine=_name(store, "node", p["node"]),
                workload=w(p),
            ),
        ),
        "workload.delete_set_aside": (
            Category.BACKUP,
            lambda p: _delete_set_aside_said(store, p, w(p)),
        ),
        "workload.put_back_aside": (
            Category.DEPLOY,
            lambda p: _put_back_said(store, p, w(p)),
        ),
        "workload.delete_aside": (
            Category.BACKUP,
            lambda p: _delete_aside_said(store, p, w(p)),
        ),
        "cluster.replace_node": (
            Category.RESCHEDULE,
            lambda p: tr(
                "Move OpsTend roles off {name_store_node_p_node}",
                name_store_node_p_node=_name(store, "node", p["node"]),
            ),
        ),
        "secrets.initialize": (
            Category.DEPLOY,
            lambda p: trn(
                "Set up OpenBao: {shares} unseal key share, {threshold} needed; OpsTend gets an "
                "AppRole of its own and gives the root token up",
                "Set up OpenBao: {shares} unseal key shares, {threshold} needed; OpsTend gets "
                "an AppRole of its own and gives the root token up",
                shares=p.get("shares", 1),
                threshold=p.get("threshold", 1),
                by="shares",
            ),
        ),
        "secrets.move": (
            Category.DEPLOY,
            lambda p: tr(
                "Move every secret of applications and services into OpenBao; each is read "
                "back before its copy in the built-in store goes"
            ),
        ),
        "secrets.follow": (
            Category.DEPLOY,
            lambda p: tr("Reach OpenBao at its new address"),
        ),
        "model_service.start": (
            Category.DEPLOY,
            lambda p: (
                tr(
                    "Wait until {workload} answers on port {port}, up to {time}; it may "
                    "download its model first. Then run its checks",
                    workload=w(p),
                    port=p.get("port") or "?",
                    time=_minutes(p),
                )
                if not p.get("size")
                else trn(
                    "Wait until {workload} has downloaded {model} ({size}) and answers, up to "
                    "{minutes} minute; the job shows how far the download is. Then run its checks",
                    "Wait until {workload} has downloaded {model} ({size}) and answers, up to "
                    "{minutes} minutes; the job shows how far the download is. Then run its "
                    "checks",
                    workload=w(p),
                    model=p.get("name") or p["model"],
                    size=p.get("size") or "?",
                    minutes=p.get("minutes") or 0,
                    by="minutes",
                )
                if int(p.get("minutes") or 0) < 120
                else trn(
                    "Wait until {workload} has downloaded {model} ({size}) and answers, up to "
                    "{hours} hour; the job shows how far the download is. Then run its checks",
                    "Wait until {workload} has downloaded {model} ({size}) and answers, up to "
                    "{hours} hours; the job shows how far the download is. Then run its checks",
                    workload=w(p),
                    model=p.get("name") or p["model"],
                    size=p.get("size") or "?",
                    hours=-(-int(p.get("minutes") or 0) // 60),
                    by="hours",
                )
            ),
        ),
        "model_service.connect": (
            Category.DEPLOY,
            lambda p: (
                (
                    tr(
                        "Ask {workload} at {address} for its models and one short answer, then "
                        "let Zorec use {model}; a model Zorec uses now stays as the fallback",
                        workload=w(p),
                        address=p["url"],
                        model=p.get("model") or tr("the first model it offers"),
                    )
                    if p.get("use", True)
                    else tr(
                        "Ask {workload} at {address} for its models and one short answer, then "
                        "add it to Zorec's model sources",
                        workload=w(p),
                        address=p["url"],
                    )
                )
                if p.get("url")
                else tr(
                    "Fetch the connection data of {workload}, ask it for its models and one "
                    "short answer, then let Zorec use {model}; a model Zorec uses now stays "
                    "as the fallback",
                    workload=w(p),
                    model=p.get("model") or tr("the model it marks as its default"),
                )
                if p.get("use", True)
                else tr(
                    "Fetch the connection data of {workload}, ask it for its models and one "
                    "short answer, then add it to Zorec's model sources",
                    workload=w(p),
                )
            ),
        ),
        "emergency.approve": (Category.DEPLOY, lambda p: tr("Approve for this outage")),
        "emergency.grant": (Category.DEPLOY, lambda p: _emergency_effect(store, p)),
        "emergency.switch": (
            Category.DEPLOY,
            lambda p: (
                tr("Switch the emergency path on again")
                if p["on"]
                else tr("Switch off every emergency path")
            ),
        ),
        SHARE_TYPED: (Category.DEPLOY, lambda p: share_typed_effect(p["on"] is True)),
        "emergency.revoke": (
            Category.DEPLOY,
            lambda p: tr(
                "{workload} may no longer use the emergency path of the AI gateway",
                workload=w(p),
            ),
        ),
        "model_service.forget": (
            Category.DEPLOY,
            lambda p: tr(
                "Zorec stops using the model service {workload}; OpsTend forgets its key",
                workload=w(p),
            ),
        ),
        "model_service.add": (
            Category.DEPLOY,
            lambda p: tr(
                "{workload} downloads {model} ({size}) pinned to {repository}@{revision} and "
                "checks it; the model it runs keeps answering. Only then is {model} kept in "
                "the model table",
                workload=w(p),
                model=p["entry"].get("id"),
                size=p.get("size") or "?",
                repository=p["entry"].get("repository"),
                revision=str(p["entry"].get("revision") or "")[:12],
            ),
        ),
        "model_service.prepare": (
            Category.DEPLOY,
            lambda p: tr(
                "{workload} downloads and checks {model} ({size}) unless it has it; {old} keeps "
                "answering. Nothing else changes",
                workload=w(p),
                model=p["to"],
                size=p.get("size") or "?",
                old=p["from"],
            ),
        ),
        "model_service.switch": (
            Category.DEPLOY,
            lambda p: tr(
                "{workload} unloads {old}, then loads {new} with the profile {profile}. The AI "
                "does not answer for about one to two minutes. If {new} does not load, {old} "
                "is loaded again",
                workload=w(p),
                old=p["from"],
                new=p["to"],
                profile=p["profile"],
            ),
        ),
        "model_service.prove": (
            Category.DEPLOY,
            lambda p: tr(
                "Run the standard battery against {model}: a German question, a tool call, "
                "JSON, a long prompt, speed and the host's free memory. If a check fails, "
                "{old} is loaded again with its previous profile and Zorec stays on it",
                model=p["to"],
                old=p["from"],
            ),
        ),
        "model_service.keep": (
            Category.DEPLOY,
            lambda p: (
                tr(
                    "Zorec uses {model} with the profile {profile}",
                    model=p["to"],
                    profile=p["profile"],
                )
                if p["from"] == p["to"]
                else tr(
                    "Zorec uses {new}; the files of {old} are deleted from {workload}",
                    new=p["to"],
                    old=p["from"],
                    workload=w(p),
                )
            ),
        ),
        "vulnerability_data.https": (
            Category.DEPLOY,
            lambda p: tr(
                "Switch {workload} to HTTPS only, with a certificate for the address OpsTend "
                "reaches it at. First tried on a copy of its data",
                workload=w(p),
            ),
        ),
        "vulnerability_data.connect": (
            Category.DEPLOY,
            lambda p: tr(
                "Read the address and the certificate authority of {workload} from the "
                "application itself; from then on OpsTend trusts only that authority for it",
                workload=w(p),
            ),
        ),
        "vulnerability_data.install": (
            Category.SYSTEM,
            lambda p: (
                tr(
                    "Install {adapter} on {host} as a system service, mirroring {ecosystems}, with "
                    "a key OpsTend makes up and seals at once; backed up, updated and sealed like "
                    "every application",
                    adapter=p.get("adapter") or "advisories",
                    host=_name(store, "host", p["host"]),
                    ecosystems=str(p["ecosystems"]).replace(",", ", "),
                )
                if p.get("ecosystems")
                else tr(
                    "Install {adapter} on {host} as a system service, with a key OpsTend makes up "
                    "and seals at once; backed up, updated and sealed like every application",
                    adapter=p.get("adapter") or "advisories",
                    host=_name(store, "host", p["host"]),
                )
            ),
        ),
        "vulnerability_data.load": (
            Category.DEPLOY,
            lambda p: tr(
                "Wait until {workload} has loaded its vulnerability data for the first time "
                "(up to 1.5 GB to download, less without Ubuntu; this can take an hour); until "
                "then the security scan keeps using what it uses now",
                workload=w(p),
            ),
        ),
        "vulnerability_data.use": (
            Category.DEPLOY,
            lambda p: (
                tr(
                    "Ask {workload} a real question, then let the security scan use it",
                    workload=w({"workload": p["settings"].get("workload", "")}),
                )
                if p["settings"].get("provider") == "managed"
                else tr(
                    "Stop using a vulnerability data service: from then on the scan finds "
                    "no new flaws and says so"
                )
            ),
        ),
        "router.block": (
            Category.NETWORK,
            lambda p: tr(
                "Block traffic from {source} to {target} on {router}",
                source=p["source"],
                target=p["target"],
                router=_name(store, "host", p["host"]),
            ),
        ),
        "router.unblock": (
            Category.NETWORK,
            lambda p: tr(
                "Allow traffic from {source} to {target} on {router} again",
                source=p["source"],
                target=p["target"],
                router=_name(store, "host", p["host"]),
            ),
        ),
        "cluster.follow_address": (
            Category.ADDRESS,
            lambda p: _follow_effect(store, p),
        ),
        "cluster.open_node_port": (
            Category.NETWORK,
            lambda p: _node_port_effect(store, p),
        ),
        "cluster.remove_node": (
            Category.POWER,
            lambda p: tr(
                "Remove {name} from the cluster and refuse its certificate",
                name=_name(store, "node", p["node"]),
            ),
        ),
        "workload.deploy": (
            Category.DEPLOY,
            lambda p: _and_passed_on(
                store,
                p,
                tr(
                    "Set up {workload} again, empty, on {host}. What was in {names} is lost for "
                    "good",
                    workload=w(p),
                    host=wh(p),
                    names=", ".join(
                        ((store.get("workload", p["workload"]) or {}).get("data_gone") or {}).get(
                            "names", []
                        )
                    ),
                )
                if p.get("empty")
                else tr("Test {workload} in a sandbox on {host}", workload=w(p), host=wh(p))
                if (store.get("workload", p["workload"]) or {}).get("environment") == "sandbox"
                else tr(
                    "Deploy {workload} on {host}; its own checks follow once its first start "
                    "is complete",
                    workload=w(p),
                    host=wh(p),
                )
                if p.get("later")
                else tr("Deploy {workload} on {host}", workload=w(p), host=wh(p)),
            ),
        ),
        "containers.configure": (
            Category.DEPLOY,
            lambda p: tr(
                "Set up containers of applications on {host}: bridge {bridge}, addresses "
                "{first} to {last} with gateway {gateway}, disks on {storage}",
                host=name_of(store, p["host"]),
                bridge=p["settings"]["net"]["bridge"],
                first=p["settings"]["net"]["first"],
                last=p["settings"]["net"]["last"],
                gateway=p["settings"]["net"]["gateway"],
                storage=p["settings"].get("storage", "local-lvm"),
            ),
        ),
        "host.app_firewall": (
            Category.DEPLOY,
            lambda p: _app_firewall_effect(store, p),
        ),
        "workload.forwarders": (
            Category.MAINTENANCE,
            lambda p: tr(
                "Make the port forwarders of {workload} anew, so that Podman checks their "
                "health every minute; each port is away for a moment",
                workload=w(p),
            ),
        ),
        "workload.discard_machine": (Category.DEPLOY, lambda p: _discard_machine(store, p, w(p))),
        "workload.own_data": (
            Category.DEPLOY,
            lambda p: tr(
                "Stop {workload}, give the data it can no longer write back to its containers "
                "({volumes}), then start it again",
                workload=w(p),
                volumes=_lost_text(p.get("volumes") or {}),
            ),
        ),
        "workload.power": (
            Category.POWER,
            lambda p: _beside_a_cut_off_move(
                store, p, _who_stopped_it(store, p, power_text(p["action"], w(p)))
            ),
        ),
        "workload.first_start": (
            Category.DEPLOY,
            lambda p: (
                tr(
                    "Wait until {workload} answers on port {port}, up to {time}; its first "
                    "start takes long. Then run its checks",
                    workload=w(p),
                    port=p.get("port") or "?",
                    time=_minutes(p),
                )
                if not p.get("size")
                else trn(
                    "Wait until {workload} has downloaded {model} ({size}) and answers, up to "
                    "{minutes} minute; the job shows how far the download is. Then run its checks",
                    "Wait until {workload} has downloaded {model} ({size}) and answers, up to "
                    "{minutes} minutes; the job shows how far the download is. Then run its "
                    "checks",
                    workload=w(p),
                    model=p.get("name") or p.get("model") or "?",
                    size=p.get("size") or "?",
                    minutes=p.get("minutes") or 0,
                    by="minutes",
                )
                if int(p.get("minutes") or 0) < 120
                else trn(
                    "Wait until {workload} has downloaded {model} ({size}) and answers, up to "
                    "{hours} hour; the job shows how far the download is. Then run its checks",
                    "Wait until {workload} has downloaded {model} ({size}) and answers, up to "
                    "{hours} hours; the job shows how far the download is. Then run its checks",
                    workload=w(p),
                    model=p.get("name") or p.get("model") or "?",
                    size=p.get("size") or "?",
                    hours=-(-int(p.get("minutes") or 0) // 60),
                    by="hours",
                )
            ),
        ),
        "workload.test": (
            Category.DEPLOY,
            lambda p: tr("Run the checks of {workload}", workload=w(p)),
        ),
        "workload.network": (
            Category.DEPLOY,
            # With what it newly opens in a firewall, or passes on to a virtual machine.
            lambda p: _and_passed_on(store, p, tr("Apply the network rules of {name}", name=w(p))),
        ),
        "workload.reopen": (
            Category.NETWORK,
            lambda p: tr("Open {workload} again as it was before it was closed off", workload=w(p)),
        ),
        "workload.close": (
            Category.QUARANTINE,
            lambda p: tr(
                "Close {workload} off: it restarts once, with no port reachable, and keeps "
                "its data",
                workload=w(p),
            ),
        ),
        "workload.remove": (
            Category.DEPLOY,
            lambda p: _removal_said(store, p, w(p)),
        ),
        "workload.move": (
            Category.RESCHEDULE,
            lambda p: tr(
                "Move {workload} to {host} (short interruption)",
                workload=w(p),
                host=_name(store, "host", p["host"]),
            ),
        ),
        "pve.ha_enable": (
            Category.DEPLOY,
            lambda p: tr("Make {guest} highly available", guest=_name(store, "guest", p["guest"])),
        ),
        "pve.ha_disable": (
            Category.DEPLOY,
            lambda p: tr(
                "Stop making {guest} highly available", guest=_name(store, "guest", p["guest"])
            ),
        ),
        "vpn.move": (
            Category.RESCHEDULE,
            lambda p: tr(
                "Move the VPN service to {node}",
                node=_name(store, "node", p["target"]),
            ),
        ),
        "vpn.access": (
            Category.NETWORK,
            lambda p: (
                tr("Let {host} reach your whole network through the VPN", host=p["peer"])
                if p["access"] == "network"
                else tr(
                    "Limit {host} to OpsTend: it can no longer reach your network", host=p["peer"]
                )
            ),
        ),
        "opstend.self_update": (
            Category.UPGRADE,
            lambda p: tr(
                "Update OpsTend on {name_store_node_p_node} to {version}",
                name_store_node_p_node=_name(store, "node", p["node"]),
                version=p["version"],
            ),
        ),
        "adapter.image": (Category.DEPLOY, lambda p: _image_build_effect(store, p)),
        "app.update.review": (
            Category.UPGRADE,
            lambda p: tr(
                "Review the update of {name} to {version} on a copy of its data, without "
                "changing the application",
                name=_name(store, "workload", p["workload"]),
                version=p.get("to") or "",
            ),
        ),
        "adapter.build": (
            Category.DEPLOY,
            lambda p: trn(
                "Let {model} write an adapter for {name} and test it in sealed sandboxes, up to "
                "{count} attempt",
                "Let {model} write an adapter for {name} and test it in sealed sandboxes, up to {count} attempts",
                model=(store.get("adapter_build", p["build"]) or {}).get("model"),
                name=_name(store, "adapter_build", p["build"]),
                count=p["attempts"],
            ),
        ),
    }


def _built_kind(p: dict[str, Any]) -> str:
    """Where the adapter whose images are built is kept: the catalog, or beside it the new
    version that waits for approval (`workloads.pending`)."""
    from opstend.workloads import pending

    return pending.KIND if p.get("pending") else "adapter"


def _image_build_effect(store: Store, p: dict[str, Any]) -> str:
    """What building an adapter's images from source does, with what it may reach."""
    doc = store.get(_built_kind(p), p["adapter"]) or {}
    build = doc.get("build") or {}
    hosts = ", ".join(build.get("egress_hosts") or []) or tr("Nothing")
    return tr(
        "Build {services} of {name} from {repository} at commit {commit} on {host}, sealed in; the build may reach: {hosts}",
        services=", ".join(p.get("services") or []),
        name=doc.get("name", p["adapter"]),
        repository=build.get("repository", "?"),
        commit=str(build.get("commit", "?"))[:12],
        host=_name(store, "host", p["host"]),
        hosts=hosts,
    )


def _image_facts(p: dict[str, Any], s: Store) -> Any:
    """A changed source or allowlist makes the preview stale."""
    doc = s.get(_built_kind(p), p["adapter"]) or {}
    return [doc.get("build"), doc.get("status")]


def _build_facts(p: dict[str, Any], s: Store) -> Any:
    doc = s.get("adapter_build", p["build"]) or {}
    keys = ("state", "repo", "notes", "hints", "allowed_images", "build_hosts", "model")
    return [doc.get(k) for k in keys]


async def build_images(
    store: Store,
    images: Any,
    p: dict[str, Any],
    write: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """`adapter.image`: build the images an adapter builds from source, on the host the
    application goes to, and name them in the adapter and in that application."""

    kind = _built_kind(p)
    doc = store.get(kind, p["adapter"])
    if doc is None:
        raise RuntimeError(tr("Adapter not found"))
    adapter = stored_adapters.read(doc)
    made = await images.build_adapter(adapter, p["host"])
    host = store.get("host", p["host"]) or {}
    arch = next(
        (t.split("=", 1)[1] for t in host.get("tags") or [] if str(t).startswith("arch=")),
        "amd64",
    )
    for service in doc["services"]:
        if service["name"] in made:
            service["image"] = made[service["name"]].image
            service["image_id"] = made[service["name"]].image_id
    doc["architectures"] = [arch]  # built for the host it was built on

    async def save(kind: str, oid: str, data: dict[str, Any]) -> None:
        if write is None:
            store.put(kind, oid, data)  # the demo
        else:
            await write({"op": "put", "kind": kind, "id": oid, "data": data})

    await save(kind, adapter.id, doc)
    if p.get("workload") and (wdoc := store.get("workload", p["workload"])) is not None:
        for service in wdoc["services"]:
            if service["name"] in made:
                service["image"] = made[service["name"]].image
                service["image_id"] = made[service["name"]].image_id
        await save("workload", wdoc["id"], wdoc)
    return {"images": {name: record.image_id for name, record in made.items()}}


async def mark_tested(
    store: Store, workload_id: str, write: Callable[[dict[str, Any]], Any]
) -> None:
    """A drafted adapter whose sandbox passes its checks may now be approved; so may the
    new version of an approved one, when the sandbox ran exactly that version."""
    from opstend.workloads import pending

    doc = store.get("workload", workload_id) or {}
    if (tested := pending.passed(store, doc)) is not None:
        await write({"op": "put", "kind": pending.KIND, "id": tested["id"], "data": tested})
        return
    adapter = store.get("adapter", str(doc.get("adapter"))) if doc.get("adapter") else None
    tests = doc.get("tests") or []
    if (
        adapter
        and adapter.get("status") == "draft"
        and doc.get("environment") == "sandbox"
        and doc.get("state") == "testing"
        and tests
        and all(t.get("ok") for t in tests)
    ):
        await write(
            {
                "op": "put",
                "kind": "adapter",
                "id": adapter["id"],
                "data": {**adapter, "status": "tested"},
            }
        )


def _adapter_facts(p: dict[str, Any], s: Store) -> Any:
    offered = adapter_offer(s, p["workload"])
    return [
        (s.get("workload", p["workload"]) or {}).get("adapter_version"),
        offered.version if offered else None,
        sorted((offered.images if offered else {}).items()),
        offered.blocked if offered else None,
    ]


def _location(store: Store, p: dict[str, Any]) -> locations.Location:
    """The storage location of a copy; a job from before locations has none and means
    the first backup target."""
    found = locations.chosen(store, p.get("location"))
    if found is None:
        raise JobError(
            tr("This storage location no longer exists.")
            if p.get("location")
            else tr("No storage outside the fleet is set up.")
        )
    return found


def _offsite_facts(p: dict[str, Any], s: Store) -> Any:
    """As `_backup_facts`, and the location named; a job from before locations keeps
    the facts it was approved with."""
    facts = _backup_facts(p, s)
    return [facts, p["location"]] if p.get("location") else facts


def _backup_facts(p: dict[str, Any], s: Store) -> Any:
    """A restore replaces data: it must still mean the backup and application it showed."""
    record = s.get("backup", str(p.get("backup"))) or {}
    doc = s.get("workload", p["workload"]) or {}
    return [record.get("state"), doc.get("host_id"), doc.get("services"), doc.get("environment")]


def _publication_facts(p: dict[str, Any], s: Store) -> Any:
    """What a person decided about; what OpsTend merely observed is left out."""
    doc = s.get("publication", p["publication"])
    if doc is None:
        return None
    return {k: v for k, v in doc.items() if k not in ("status", "hsts", "i18n")}


def _with(facts: Any, wanted: Any) -> Any:
    return [facts, wanted] if wanted else facts


def _guards_facts(s: Store) -> Any:
    """The identity service that was asked, and what the publications need of it."""
    from opstend.entry import guard

    return [guard.seen(s).get("provider"), guard.wanted(s, {})]


def _follow_effect(store: Store, p: dict[str, Any]) -> str:
    said = _followed(store, p)
    if not p.get("apps"):
        return said
    names = ", ".join(_name(store, "workload", a) for a in p["apps"])
    then = tr(
        "Then each of these is set up again by a job of its own and is briefly unavailable: {apps}.",
        apps=names,
    )
    return joined([tr("{text}.", text=said), then], " ")


def _followed(store: Store, p: dict[str, Any]) -> str:
    if len(found := p.get("moves") or {}) > 1:
        nodes = ", ".join(
            f"{_name(store, 'node', n)} {old} → {new}" for n, (old, new) in found.items()
        )
        return tr("New addresses: {nodes}. Point the fleet at them", nodes=nodes)
    values = {"name": _name(store, "node", p["node"]), "new": p["new"], "old": p["old"]}
    if not p.get("workload"):
        return tr("{name} now has the address {new} instead of {old}: use the new one", **values)
    if p.get("again"):
        return tr(
            "{name} now answers at {new} instead of {old}: point the fleet at the new address "
            "and set the application up again there",
            **values,
        )
    return tr(
        "{name} now answers at {new} instead of {old}: point the fleet, the passed on ports "
        "and the application at the new address",
        **values,
    )


def _node_port_facts(p: dict[str, Any], s: Store) -> Any:
    from opstend.workloads import guest_door

    record = guest_door.record(s, p["node"])
    return [record.get(k) for k in ("server", "port", "sources")]


def _node_port_effect(store: Store, p: dict[str, Any]) -> str:
    """The server, the port and who gets through, before a person approves."""
    server, port, sources = _node_port_facts(p, store)
    return tr(
        "Open TCP port {port} in the firewall of {server}, for these addresses only: "
        "{sources}. Your other nodes reach {node} through it.",
        port=port,
        server=_name(store, "node", server),
        sources=", ".join(sources or []),
        node=_name(store, "node", p["node"]),
    )


def _removal_facts(p: dict[str, Any], s: Store) -> Any:
    """What the preview showed: the node, what runs on it and what it keeps."""
    node = s.get("node", p["node"]) or {}
    host = node.get("host_id")
    return [
        node.get("state"),
        sorted(w["id"] for w in s.list("workload") if host and w.get("host_id") == host),
        sorted(b["id"] for b in s.list("backup") if b.get("node_id") == p["node"]),
    ]


def _ai_facts(s: Store) -> list[Any]:
    ai = json.loads(s.meta("zorec") or "{}")
    return [sorted(p.get("id", "") for p in ai.get("providers") or []), ai.get("active")]


def _emergency_facts(p: dict[str, Any], s: Store) -> list[Any]:
    """A grant approved for one key, one set of decisions and the switch as it was."""
    app = s.get("workload", str(p.get("workload"))) or {}
    return [app.get("wiring"), app.get("emergency"), s.meta("emergency.off") or ""]


def _emergency_effect(store: Store, p: dict[str, Any]) -> str:
    from opstend.workloads import emergency

    try:
        return emergency.describe_grant(store, p)
    except emergency.Failed as exc:
        raise JobError(exc.args[0]) from exc


# States an application stays in until someone acts. The others it only passes through (a
# backup, an update, a failed check): they alone make no preview stale.
AT_REST = frozenset({"draft", "stopped", "expired", "removed"})


def _levels(p: dict[str, Any]) -> list[int] | None:
    """The levels of the early guard a job names, in MiB."""
    soft, hard = p.get("soft_mb"), p.get("hard_mb")
    return [int(soft), int(hard)] if soft and hard else None


def _takeover_text(p: dict[str, Any], host: str) -> str:
    keep = p["takeover"].get("keep") or {}
    kept = [f"{name} {value}" for name, value in sorted((keep.get("guests") or {}).items())]
    for entry in keep.get("kept") or []:
        apart = "".join(f", {n} {v}" for n, v in sorted(entry["except"].items()))
        kept.append(f"{entry['path']} {entry['adj']}{apart}")
    return tr(
        "Take over the order set up by hand on {host}. Its timer is switched off and OpsTend's "
        "applies the order instead; its files stay untouched, and earlyoom stays as it is. Kept "
        "with their values: {kept}. Everything else follows OpsTend's classes. Taking "
        "OpsTend's order away switches the timer on again",
        host=host,
        kept="; ".join(kept) or tr("nothing"),
    )


def _memory_guard_text(p: dict[str, Any], host: str) -> str:
    if p.get("takeover") and p["on"]:
        return _takeover_text(p, host)
    if p.get("early") and p["on"]:
        soft, hard = (i18n.tenths(p[k] / 1024) if p.get(k) else "?" for k in ("soft_mb", "hard_mb"))
        return tr(
            "Let earlyoom on {host} act a little before the kernel has to. When only about "
            "{soft} GB are available, it asks the process that is ended first to stop; below "
            "about {hard} GB it ends it without asking. OpsTend installs the package when it "
            "is missing and writes its own settings beside yours; taking them away leaves the "
            "package installed and its service as it was",
            host=host,
            soft=soft,
            hard=hard,
        )
    if p.get("early"):
        return tr("Take OpsTend's settings of earlyoom on {host} away again", host=host)
    if p["on"] and type(p.get("ceiling_mb")) is int:
        mb = p["ceiling_mb"]
        if mb > 0:
            return tr(
                "Let what OpsTend itself starts on {host} and throws away again (builds, "
                "checks of images, trial copies) use {gb} GB of memory together at most. What "
                "needs more than half of that alone runs outside, as before",
                host=host,
                gb=i18n.tenths(round(mb / 1024, 1)),
            )
        if mb == 0:
            return tr(
                "Take the shared memory ceiling for what OpsTend starts and throws away again "
                "on {host} away: each part keeps only its own limit",
                host=host,
            )
        return tr(
            "Set the shared memory ceiling for what OpsTend starts and throws away again on "
            "{host} back to OpsTend's own: a quarter of the memory, at least 8 GB and at "
            "most half",
            host=host,
        )
    if p["on"]:
        return tr(
            "Set what is ended first on {host} when memory runs out: required "
            "services last, throwaway work first. OpsTend writes its settings, a "
            "timer that applies them every 30 seconds and the order of its own "
            "services, and keeps the list of its own applications current without asking "
            "again. What OpsTend itself starts there and throws away again (builds, checks "
            "of images, trial copies) gets one memory ceiling together. The page of the "
            "machine shows who would be ended first",
            host=host,
        )
    return tr("Take OpsTend's order on {host} away again, as it was before", host=host)


def _app_facts(p: dict[str, Any], s: Store) -> Any:
    """The application a step acts on: whether it is there, on which host, and whether it
    is stopped."""
    doc = s.get("workload", str(p.get("workload")))
    if doc is None:
        return None
    state = doc.get("state")
    return [doc.get("host_id"), state if state in AT_REST else ""]


def _host_of_app(p: dict[str, Any], s: Store) -> Any:
    """Only where the application is: a step of a job that itself changes its state."""
    doc = s.get("workload", str(p.get("workload")))
    return None if doc is None else [doc.get("host_id")]


def _images(p: dict[str, Any], s: Store) -> Any:
    doc = s.get("workload", str(p.get("workload"))) or {}
    return [[i.get("name"), i.get("image")] for i in doc.get("services") or []]


def _guest_place(p: dict[str, Any], s: Store) -> Any:
    """The guest is there, and on which host."""
    doc = s.get("guest", str(p.get("guest")))
    return None if doc is None else [doc.get("host_id")]


def _snapshot_facts(p: dict[str, Any], s: Store) -> Any:
    """The snapshot of that name, not one made since under the same name."""
    doc = s.get("guest", str(p.get("guest"))) or {}
    return [x.get("created_at") for x in doc.get("snapshots") or [] if x["name"] == p.get("name")]


def _host_address(p: dict[str, Any], s: Store) -> Any:
    return (s.get("host", str(p.get("host"))) or {}).get("address")


def _device_facts(p: dict[str, Any], s: Store) -> Any:
    """The device, its firmware and the one it would get; of a port, its profile."""
    doc = s.get("device", str(p.get("device")))
    if doc is None:
        return None
    ports = [x for x in doc.get("ports") or [] if x.get("index") == p.get("port")]
    return [doc.get("firmware"), doc.get("upgrade_to"), [x.get("profile") for x in ports]]


def _vpn_facts(p: dict[str, Any], s: Store) -> Any:
    """Where the VPN runs, and what the peer may reach now."""
    from opstend.vpn.manager import DOC

    doc = s.get("vpn", DOC) or {}
    peers = [x.get("access") for x in doc.get("peers") or [] if x.get("name") == p.get("peer")]
    return [doc.get("hub_node"), peers]


FACTS: dict[str, Callable[[dict[str, Any], Store], Any]] = {
    # Starting names who stopped the application: another stop since needs another look.
    "workload.power": lambda p, s: [
        _app_facts(p, s),
        _images(p, s),
        (_the_stop(s, p) or {}).get("id"),
    ],
    "workload.backup": _app_facts,
    "workload.close": _app_facts,
    "workload.network": lambda p, s: [
        _app_facts(p, s),
        (s.get("workload", str(p.get("workload"))) or {}).get("network"),
        (s.get("workload", str(p.get("workload"))) or {}).get("connections"),
    ],
    "host.app_firewall": lambda p, s: [
        (s.get("workload", app) or {}).get("host_id") for app in sorted(p["apps"])
    ],
    "workload.forwarders": _app_facts,
    "workload.move": _app_facts,
    "workload.own_data": _app_facts,
    "workload.discard_machine": _app_facts,
    "workload.remove": _app_facts,
    "workload.reopen": lambda p, s: [
        _app_facts(p, s),
        (s.get("workload", str(p.get("workload"))) or {}).get("closed_off"),
    ],
    "workload.verify_backup": lambda p, s: (s.get("backup", str(p.get("backup"))) or {}).get(
        "state"
    ),
    "workload.first_start": _host_of_app,
    "workload.test": _host_of_app,
    "entry.release": _host_of_app,
    "app.update.review": lambda p, s: [_host_of_app(p, s), _images(p, s)],
    "model_service.start": _host_of_app,
    "model_service.add": _host_of_app,
    "model_service.prepare": _host_of_app,
    "model_service.prove": _host_of_app,
    "vulnerability_data.connect": _host_of_app,
    "vulnerability_data.load": _host_of_app,
    "emergency.revoke": lambda p, s: (s.get("workload", str(p.get("workload"))) or {}).get(
        "emergency"
    ),
    "guest.snapshot": _guest_place,
    "guest.snapshot_delete": _snapshot_facts,
    "guest.backup": _guest_place,
    "guest.migrate": _guest_place,
    "guest.clone": lambda p, s: _guest_place({"guest": p.get("template")}, s),
    "pve.ha_enable": _guest_place,
    "pve.ha_disable": _guest_place,
    "service.restart": lambda p, s: [
        (s.get("service", str(p.get("service"))) or {}).get(k) for k in ("host_id", "guest_id")
    ],
    "host.reboot": _host_address,
    "host.ssh_keys_only": _host_address,
    "host.memory_guard": _host_address,
    "container.adopt": _host_address,
    "container.protect": _host_address,
    "container.remove_unprotected": _host_address,
    "router.block": _host_address,
    "router.unblock": _host_address,
    "network.device_restart": _device_facts,
    "network.device_upgrade": _device_facts,
    "network.poe_cycle": _device_facts,
    "network.port_profile": _device_facts,
    "vpn.access": _vpn_facts,
    "vpn.move": _vpn_facts,
    # What the node runs now: updated by another job since, this one is for nothing.
    "opstend.self_update": lambda p, s: (s.get("node", str(p.get("node"))) or {}).get("version"),
    "cluster.replace_node": lambda p, s: (
        (s.get("node", str(p.get("node"))) or {}).get("state") == "left"
    ),
    "emergency.approve": _emergency_facts,
    "emergency.grant": _emergency_facts,
    "emergency.switch": lambda p, s: [s.meta("emergency.off") or ""],
    SHARE_TYPED: lambda p, s: [shares_typed(s)],
    "cluster.follow_address": lambda p, s: p.get("moves") or [p["old"], p["new"]],
    "cluster.open_node_port": lambda p, s: _node_port_facts(p, s),
    "cluster.remove_node": _removal_facts,
    "adapter.build": _build_facts,
    "adapter.image": _image_facts,
    "workload.restore": _backup_facts,
    # If its old host comes back, the approval no longer fits.
    "workload.recover": lambda p, s: [
        _backup_facts(p, s),
        sorted(
            n["state"] == "down"
            for n in s.list("node")
            if n.get("host_id") == (s.get("workload", p["workload"]) or {}).get("host_id")
        ),
    ],
    # What is approved is the command itself: a changed adapter needs a new preview.
    "workload.run_action": lambda p, s: [
        control_action(s, p),
        (s.get("workload", p["workload"]) or {}).get("services"),
    ],
    "workload.configure": _configure_facts,
    "workload.egress": lambda p, s: {
        k: (s.get("workload", p["workload"]) or {}).get(k)
        for k in ("services", "network", "connections", "uses", "wiring", "state", "host_id")
    },
    "workload.rewire": lambda p, s: {
        k: (s.get("workload", p["workload"]) or {}).get(k)
        for k in ("services", "uses", "wiring", "host_id")
    },
    # What is switched to HTTPS is the application as it runs and its adapter as it is.
    "vulnerability_data.https": lambda p, s: [
        {
            k: (s.get("workload", p["workload"]) or {}).get(k)
            for k in ("services", "settings", "secrets", "host_id", "address")
        },
        getattr(adapter_of(s, p["workload"]), "version", None),
    ],
    "workload.update": lambda p, s: {
        **{
            k: (s.get("workload", p["workload"]) or {}).get(k)
            for k in ("services", "host_id", "environment")
        },
        # The preview said that it stays stopped; started since, it would be interrupted.
        **({"stopped": True} if _is_stopped(s, p) else {}),
        # An adapter update: the version the application runs, the one offered, and the
        # exact images of the offer. A newer catalog or another digest makes it stale.
        **({"adapter": _adapter_facts(p, s)} if p.get("adapter") else {}),
        # What is offered now, with digests: a tag that moved makes the preview stale.
        "offered": sorted(
            f"{i.get('service')} {i.get('candidate')}"
            for i in (s.get("app_update", p["workload"]) or {}).get("items") or []
            if i.get("service") in p["images"]
        ),
    },
    "workload.delete_backup": _backup_facts,
    "workload.disk_checked": lambda p, s: set_aside.suspected(s, p["workload"], p["node"]),
    # What was set aside as it was previewed: which backups go with it.
    "workload.delete_set_aside": lambda p, s: set_aside.entry(
        s, p["workload"], p["node"], p["aside"]
    ),
    "workload.delete_aside": lambda p, s: _copies(s, p),
    "workload.put_back_aside": lambda p, s: [
        _copies(s, p),
        _backup_facts(p, s)[1:],
    ],
    # Zorec's model sources as they were previewed: what the step changes.
    "model_service.connect": lambda p, s: _ai_facts(s),
    "model_service.forget": lambda p, s: _ai_facts(s),
    # The model an engine runs and the table entry as they were previewed.
    "model_service.switch": lambda p, s: [
        (json.loads(s.meta("model-service.active") or "{}") or {}).get(p["workload"]),
        ((s.get("workload", p["workload"]) or {}).get("settings") or {}).get("model"),
        s.get("model_table", p["to"]),
    ],
    "model_service.keep": lambda p, s: _ai_facts(s),
    "workload.offsite_push": _offsite_facts,
    # The place as it was previewed: another address or kind makes it stale.
    "storage.check": lambda p, s: (s.get(locations.KIND, str(p["location"])) or {}).get("target"),
    "storage.send_state": lambda p, s: (s.get(locations.KIND, str(p["location"])) or {}).get(
        "target"
    ),
    # Stale once it was replaced, or once another place holds the targets.
    "storage.start_new": lambda p, s: [
        (s.get(locations.KIND, str(p["location"])) or {}).get("target"),
        superseded.get(s, str(p["location"])),
        s.meta(locations.RULES),
    ],
    "workload.offsite_fetch": lambda p, s: [
        p.get("snapshot"),
        s.get("node", p["node"]) and True,
        *([p["location"]] if p.get("location") else []),
    ],
    "workload.offsite_verify": _offsite_facts,
    # Where the service goes, and that the name is still free.
    "vulnerability_data.install": lambda p, s: [
        (s.get("host", p["host"]) or {}).get("address"),
        (s.get("workload", p["workload"]) or {}).get("state"),
    ],
    "workload.deploy": lambda p, s: {
        **{
            k: v
            for k, v in (s.get("workload", p["workload"]) or {}).items()
            if k not in ("state", "message", "tests", "i18n")
        },
        # What the chosen host offers, as far as the application requires something.
        **requirements.deploy_facts(p, s),
        # A change to the host that the preview names.
        **(
            {"id_widening": widening}
            if (
                widening := (
                    (s.get("host", str(p.get("host") or "")) or {}).get("facts") or {}
                ).get("id_widening")
            )
            else {}
        ),
    },
    "guest.power": lambda p, s: (s.get("guest", p["guest"]) or {}).get("state"),
    "guest.snapshot_rollback": lambda p, s: [
        x["name"] for x in (s.get("guest", p["guest"]) or {}).get("snapshots", [])
    ],
    "network.port_vlans": lambda p, s: next(
        (
            x
            for x in (s.get("device", p["device"]) or {}).get("ports", [])
            if x["index"] == p["port"]
        ),
        None,
    ),
    # Another image or host since the preview: the check no longer fits.
    "entry.image": lambda p, s: {
        k: (s.get("workload", p["workload"]) or {}).get(k) for k in ("services", "host_id")
    },
    "publication.withdraw": lambda p, s: _publication_facts(p, s),
    # With what is to be stored (name, port, the certificate the target is checked against),
    # so that an approval stands for exactly that.
    "publication.publish": lambda p, s: _with(_publication_facts(p, s), p.get("document")),
    "publication.remove": lambda p, s: _publication_facts(p, s),
    "publication.sign_in": lambda p, s: _publication_facts(p, s),
    "publication.access": lambda p, s: _publication_facts(p, s),
    "publication.paths": lambda p, s: _publication_facts(p, s),
    "publication.target_certificate": lambda p, s: _with(_publication_facts(p, s), p["trust"]),
    # Another identity service, or another answer of it since the preview: ask again.
    "entry.guards": lambda p, s: _guards_facts(s),
    # Other updates, or other packages they would remove (apt), since the preview.
    "host.patch": lambda p, s: [
        *sorted(u["id"] for u in s.list("update") if u["target"] == p["host"]),
        *(f"remove:{name}" for name in _update_removes(p, s)),
    ],
    # Another way back since the preview (a guest moved, snapper went away, another node
    # or other applications on the machine): ask again.
    "host.update_snapshot": lambda p, s: _way_facts(p, s),
}


def _update_removes(p: dict[str, Any], s: Store) -> list[str]:
    """What the update of a host would remove, as last listed (apt)."""
    key = "security_update_removes" if p.get("security_only") else "update_removes"
    return [str(name) for name in (s.get("host", p["host"]) or {}).get(key) or []]


def _way_facts(p: dict[str, Any], s: Store) -> Any:
    from opstend.updates import host_way_back

    found = host_way_back.find(s, p["host"])
    return [found.way, found.guest, found.node, found.lend, found.apps]


def not_live_because(action: str) -> str:
    """Why a demo-only action is not possible on real systems, and what to do instead."""
    reasons = {
        "host.bridge_vlan_aware": tr(
            "Changing a bridge reconfigures the network of the whole host, and OpsTend has not "
            'done this on a real Proxmox host yet. Turn on "VLAN aware" for the bridge in '
            "Proxmox under System, Network; OpsTend sees the change."
        ),
        "network.port_vlans": tr(
            "No network source changes the VLANs of a port from OpsTend: it was never tried on "
            "real devices. Change the port in the device's own app (UniFi: the port profile); "
            "OpsTend sees the change."
        ),
        "network.firewall_block": tr(
            "OpsTend sets firewall rules only on Linux routers it manages. Add the rule in "
            "your firewall's own interface; OpsTend sees the change."
        ),
    }
    return reasons.get(action) or tr(
        "OpsTend cannot do this on real systems yet ({action}).", action=action
    )


def _real_systems_only(_params: dict[str, Any]) -> str:
    raise JobError(tr("The demo has no OpenBao; this works on real systems."))


def _unavailable(action: str) -> Callable[[dict[str, Any]], str]:
    def describe(_params: dict[str, Any]) -> str:
        raise JobError(not_live_because(action))

    return describe


# Actions that only the demo can carry out. Real systems refuse them already in the
# preview, so nobody approves something that cannot happen. tests/test_live_actions.py
# keeps this list honest; ROADMAP.md names what is missing.
NOT_YET_LIVE = frozenset(
    {
        "host.bridge_vlan_aware",
        "network.firewall_block",
        "network.port_vlans",
    }
)


# Earlier names of actions, from when UniFi was the only network source. Jobs, policies
# and programs that use them keep working; they run the action of the new name.
ALIASES = {
    f"unifi.{name}": f"network.{name}"
    for name in (
        "port_vlans", "port_profile", "device_restart", "device_upgrade", "poe_cycle",
        "client_block", "firewall_block",
    )
}  # fmt: skip


def canonical(action: str) -> str:
    return ALIASES.get(action, action)


def _needs_source(
    backend: LiveBackend, action: str, describe: Callable[[dict[str, Any]], str]
) -> Callable[[dict[str, Any]], str]:
    """Real systems refuse a network change in the preview when no source of the device
    can make it."""

    def check(params: dict[str, Any]) -> str:
        backend.source_for(action, params)
        return describe(params)

    return check


# Seconds an update that ends the jobs in its way waits for them (`Runtime._end_for_update`).
END_WAIT = 600


def _grace_minutes() -> int:
    from opstend.updates import selfupdate

    return selfupdate.JOB_GRACE // 60


def _names_jobs_in_the_way(
    backend: Any, describe: Callable[[dict[str, Any]], str]
) -> Callable[[dict[str, Any]], str]:
    """The preview of an update of OpsTend names the jobs its restart would cut off."""

    def say(params: dict[str, Any]) -> str:
        text = describe(params)
        if titles := params.get("interrupt_titles"):
            return trn(
                "{text}. OpsTend first ends these running jobs and takes back what it can: "
                "{jobs}. If one has not ended after {minutes} minute, the update restarts "
                "anyway and that job ends as stopped with its node",
                "{text}. OpsTend first ends these running jobs and takes back what it can: "
                "{jobs}. If one has not ended after {minutes} minutes, the update restarts "
                "anyway and that job ends as stopped with its node",
                text=text,
                jobs=", ".join(titles),
                minutes=END_WAIT // 60,
                by="minutes",
            )  # fmt: skip
        if backend.in_the_way is None:
            return text
        running, approved = backend.in_the_way(params["node"])
        if running:
            text = trn(
                "{text}. The restart waits up to {minutes} minute for these running jobs: "
                "{jobs}. If they still run then, the node stays as it is",
                "{text}. The restart waits up to {minutes} minutes for these running jobs: "
                "{jobs}. If they still run then, the node stays as it is",
                text=text,
                minutes=_grace_minutes(),
                jobs=i18n.joined(running),
                by="minutes",
            )
        if approved:
            text = tr(
                "{text}. These approved jobs either finish before the restart or start after "
                "it: {jobs}",
                text=text,
                jobs=i18n.joined(approved),
            )
        return text

    return say


def _waits_text(node: str, jobs: list[str]) -> str:
    return trn(
        "OpsTend on {node} restarts once these jobs have finished: {jobs}. It waits up to "
        "{minutes} minute; if they still run then, the node stays as it is.",
        "OpsTend on {node} restarts once these jobs have finished: {jobs}. It waits up to "
        "{minutes} minutes; if they still run then, the node stays as it is.",
        node=node,
        jobs=", ".join(jobs),
        minutes=_grace_minutes(),
        by="minutes",
    )


def _not_restarted(node: str, jobs: list[str]) -> str:
    return trn(
        "OpsTend on {node} was not restarted and stays on its version: these jobs still ran "
        "after {minutes} minute of waiting: {jobs}. Start the update again once they are done.",
        "OpsTend on {node} was not restarted and stays on its version: these jobs still ran "
        "after {minutes} minutes of waiting: {jobs}. Start the update again once they are done.",
        node=node,
        jobs=", ".join(jobs),
        minutes=_grace_minutes(),
        by="minutes",
    )


def _keeps_quorum(
    store: Store, action: str, describe: Callable[[dict[str, Any]], str]
) -> Callable[[dict[str, Any]], str]:
    """The same preview, with why it would be refused: controllers run in what it takes."""

    def said_with_it(p: dict[str, Any]) -> str:
        text = describe(p)
        if not hostpower.takes_away(store, action, p):
            return text
        return hostpower.or_refused(store, hostpower.hosts_in(store, str(p.get("guest"))), text)

    return said_with_it


def register(registry: ActionRegistry, store: Store, backend: Backend) -> None:
    described = descriptions(store)
    for real in ("guest.power", "guest.snapshot_rollback", "guest.migrate"):
        category, describe = described[real]
        described[real] = (category, _keeps_quorum(store, real, describe))
    names = {**{n: n for n in described}, **ALIASES}
    for name, real in names.items():
        category, describe = described[real]
        if isinstance(backend, LiveBackend) and real in NOT_YET_LIVE:
            describe = _unavailable(real)
        elif isinstance(backend, LiveBackend) and real.startswith("network."):
            describe = _needs_source(backend, real, describe)
        elif real == "opstend.self_update":
            describe = _names_jobs_in_the_way(backend, describe)
        elif real in ("workload.move", "workload.restore", "workload.recover"):
            describe = _names_opening(store, describe)
        if isinstance(backend, DemoBackend) and name.startswith("secrets."):
            describe = _real_systems_only

        def make(
            action: str,
            real: str = real,
            category: str = category,
            describe: Callable[[dict[str, Any]], str] = describe,
        ) -> FunctionAction:
            async def execute(params: dict[str, Any], ctx: Context) -> dict[str, Any]:
                if real in WITH_JOB or real in REBUILDS:  # it says on its job how far it is
                    params = {**params, "job": ctx.job.id}
                # Only the update of OpsTend ends other jobs: the engine keeps that one for a
                # person (`jobs.PERSON_WITH`). A parameter of this name means nothing else.
                ends = real == "opstend.self_update" and params.get("interrupt")
                if ends and backend.interrupt is not None:
                    await backend.interrupt(ctx.job, params["interrupt"])
                if hostpower.takes_away(store, real, params):  # looked at again, right before
                    voters = getattr(backend, "voters", None)
                    try:
                        hostpower.check_quorum(
                            store,
                            hostpower.hosts_in(store, str(params.get("guest"))),
                            voters()
                            if voters
                            else [n["id"] for n in store.list("node") if n.get("voter")],
                        )
                    except hostpower.RebootRefused as exc:
                        raise Untouched(exc.args[0]) from exc
                return await backend.call(real, params)

            async def check(params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
                return await backend.verify(real, params, result)

            async def undo(params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
                await backend.undo(real, params, result)

            return FunctionAction(
                action,
                category,
                describe=describe,
                execute=execute,
                check=check,
                undo=undo if real in backend.reversible else None,
                facts=FACTS.get(real),
            )

        registry.register(make(name))


# --- demo backend ------------------------------------------------------------


class DemoBackend:
    """Simulates every action on the example data with realistic delays."""

    def __init__(self, store: Store, delay: float = 0.6) -> None:
        self.store = store
        self.delay = delay
        self.vpn: Any = None  # set by the runtime: () -> SiteVpn
        self.builds: Any = None  # set by the runtime: the adapter builder
        self.reviews: Any = None  # set by the runtime: update reviews (workloads.reviews)
        self.images: Any = None  # set by the runtime: images built from source
        self.remove_node: Any = None  # set by the runtime: (node id) -> what was lost
        self.secrets: Any = None  # set by the runtime: (action, params) -> result
        self.entry: Any = None  # set by the runtime: (what, action, params, result) -> result
        self.emergency: Any = None
        self.zorec: Any = None  # set by the runtime: (action, params) -> result
        self.model_service: Any = None  # set by the runtime: (action, params) -> result
        self.vulnerability: Any = None  # set by the runtime: (action, params) -> result
        self.secret_access: Any = None  # the demo has no OpenBao
        self.client_address: Any = None
        self.router: Any = None  # the demo's routers are only its data
        # Set by the runtime, as for `LiveBackend`.
        self.in_the_way: Callable[[str], tuple[list[str], list[str]]] | None = None
        self.interrupt: Callable[[Any, list[str]], Awaitable[None]] | None = None

    async def _wait(self, factor: float = 1.0) -> None:
        await asyncio.sleep(self.delay * factor)

    def _guest(self, gid: str) -> dict[str, Any]:
        doc = self.store.get("guest", gid)
        if doc is None:
            raise RuntimeError(tr("VM or container not found"))
        return doc

    async def call(self, action: str, p: dict[str, Any]) -> dict[str, Any]:
        await self._wait()
        s = self.store
        if action == "cluster.remove_node":
            return await self.remove_node(p["node"])
        if action.startswith("secrets."):
            return dict(await self.secrets(action, p))
        if action in ENTRY_ACTIONS:
            return dict(await self.entry("run", action, p, {}))
        if action.startswith("emergency."):
            return dict(await self.emergency(action, p))
        if action == SHARE_TYPED:
            return dict(await self.zorec(action, p))
        if action.startswith("model_service."):
            return dict(await self.model_service(action, p))
        if action.startswith("vulnerability_data."):
            return dict(await self.vulnerability(action, p))
        if action in ("router.block", "router.unblock"):
            rid = f"router:{p['host']}:{p['source']}:{p['target']}"
            if action == "router.block":
                s.put("firewall", rid, {"id": rid, "name": f"{p['source']} → {p['target']}",
                                        "action": "drop", "src": f"router:{p['host']}:{p['source']}",
                                        "dst": f"router:{p['host']}:{p['target']}",
                                        "source": "linux-router"})  # fmt: skip
            else:
                s.delete("firewall", rid)
            return {}
        if action == "adapter.build":
            await self.builds.start(p["build"])
            return {}
        if action == "app.update.review":
            rid = await self.reviews.begin(p, "opstend", resume=True)
            await self.reviews.finish(rid)
            return {"review": rid}
        if action == "adapter.image":
            return await build_images(self.store, self.images, p)
        if action in ("pve.ha_enable", "pve.ha_disable"):
            doc = self._guest(p["guest"])
            tags = [t for t in doc.get("tags", []) if t != "opstend.ha"]
            doc["tags"] = [*tags, "opstend.ha"] if action == "pve.ha_enable" else tags
            s.put("guest", doc["id"], doc)
            return {}
        if action == "vpn.move":
            moved: dict[str, Any] = await self.vpn().move(p["target"])
            return moved
        if action == "vpn.access":
            before = await self.vpn().set_access(p["peer"], p["access"])
            return {"before": before.value}
        if action == "guest.power":
            g = self._guest(p["guest"])
            before = g["state"]
            g["state"] = {
                "start": "running",
                "resume": "running",
                "reboot": "running",
                "stop": "stopped",
                "shutdown": "stopped",
                "suspend": "paused",
            }[p["action"]]
            s.put("guest", p["guest"], g)
            return {"before": before}
        if action == "guest.snapshot":
            g = self._guest(p["guest"])
            g["snapshots"].append(
                {"name": p["name"], "created_at": None, "description": p.get("description", "")}
            )
            s.put("guest", p["guest"], g)
            return {}
        if action == "guest.snapshot_delete":
            g = self._guest(p["guest"])
            g["snapshots"] = [x for x in g["snapshots"] if x["name"] != p["name"]]
            s.put("guest", p["guest"], g)
            return {}
        if action in ("guest.snapshot_rollback", "guest.backup", "backup.run"):
            await self._wait(2)
            return {"snapshot": f"demo-{action}"}
        if action == "guest.clone":
            tpl = self._guest(p["template"])
            new: dict[str, Any] = dict(
                tpl,
                id=f"{tpl['id']}-{p['name']}",
                name=p["name"],
                template=False,
                state="stopped",
                snapshots=[],
                native_id=str(int(tpl["native_id"]) + 1)
                if tpl["native_id"].isdigit()
                else p["name"],
            )
            s.put("guest", new["id"], new)
            return {"guest": new["id"]}
        if action == "guest.migrate":
            g = self._guest(p["guest"])
            before = g["host_id"]
            g["host_id"] = p["host"]
            s.put("guest", p["guest"], g)
            return {"before": before}
        if action == "service.restart":
            svc = s.get("service", p["service"]) or {}
            await self._wait(1.5)
            svc["health"] = Health.OK
            s.put("service", p["service"], svc)
            return {}
        if action in ("host.update_snapshot", "host.update_check", "host.update_keep",
                      "host.update_vote", "host.update_vote_back", "host.update_apps_stop",
                      "host.update_apps_start"):  # fmt: skip
            await self._wait()
            return {}
        if action.startswith("container."):
            await self._wait()
            for f in s.list("finding"):
                if f.get("action") == action and f.get("params", {}).get("name") == p["name"]:
                    s.delete("finding", f["id"])
            return {}
        if action == memory_guard.ACTION:
            await self._wait()
            before = s.get(memory_guard.SWITCHED, p["host"]) or {}
            mark = (
                {**before, "early": bool(p["on"])}
                if p.get("early")
                else {"on": bool(p["on"]), "early": bool(p["on"]) and bool(before.get("early"))}
            )
            if "ceiling_set" in before:
                mark["ceiling_set"] = before["ceiling_set"]
            if p["on"] and not p.get("early"):
                chosen = p.get("ceiling_mb", before.get("ceiling_set", -1))
                mark = {
                    **mark,
                    "ceiling_set": chosen,
                    "ceiling_mb": 16384 if chosen < 0 else chosen,
                }
            s.put(memory_guard.SWITCHED, p["host"], {**mark, "at": time.time()})
            for f in s.list("finding"):
                if f["target"] == p["host"] and f.get("action") == action:
                    s.delete("finding", f["id"])
            return {}
        if action == ssh_keys.ACTION:
            await self._wait()
            for f in s.list("finding"):
                if f["target"] == p["host"] and f.get("action") == action:
                    s.delete("finding", f["id"])
            return {}
        if action == "host.patch":
            await self._wait(3)
            done = [
                u["id"]
                for u in s.list("update")
                if u["target"] == p["host"] and (u["security"] or not p.get("security_only"))
            ]
            for uid in done:
                s.delete("update", uid)
            # Fixed, not forgotten: the page shows what an update resolved.
            now = datetime.now(UTC).isoformat()
            for f in s.list("finding"):
                if f["target"] == p["host"] and f["kind"] == "vulnerability":
                    s.put("finding", f["id"], {**f, "resolved_at": f.get("resolved_at") or now})
            return {"installed": done}
        if action == "network.port_vlans":
            dev = s.get("device", p["device"]) or {}
            for port in dev.get("ports", []):
                if port["index"] == p["port"] and p["add_vlan"] not in port["tagged_vlans"]:
                    port["tagged_vlans"] = sorted([*port["tagged_vlans"], p["add_vlan"]])
            s.put("device", p["device"], dev)
            return {"added": p["add_vlan"]}
        if action == "network.device_upgrade":
            await self._wait(3)
            dev = s.get("device", p["device"]) or {}
            dev["firmware"], dev["upgrade_to"] = dev.get("upgrade_to") or dev["firmware"], None
            s.put("device", p["device"], dev)
            for u in s.list("update"):
                if u["target"] == p["device"]:
                    s.delete("update", u["id"])
            return {}
        if action == "storage.check":
            return await self._check_storage(p)
        if action == "storage.send_state":
            return await self._send_state(p)
        if action == "storage.start_new":
            return await self._start_new(p)
        if action in BACKUP_ACTIONS:
            return await self._backup(action, p)
        if action.startswith("workload."):
            result = await self._workload(action, p)

            async def put(command: dict[str, Any]) -> None:
                s.put(command["kind"], command["id"], command["data"])

            await mark_tested(s, p["workload"], put)
            return result
        if action == "opstend.self_update":
            await self._wait(2)
            node = s.get("node", p["node"]) or {}
            node["version"] = p["version"]
            s.put("node", p["node"], node)
            for u in s.list("update"):
                if u["target"] == p["node"]:
                    s.delete("update", u["id"])
            return {}
        return {}

    async def _check_storage(self, p: dict[str, Any]) -> dict[str, Any]:
        """The demo reaches every location from every machine that may copy."""
        loc = _location(self.store, p)
        await self._wait(2)
        nodes = [
            n["id"] for n in self.store.list("node") if outside.may_copy(Node.model_validate(n))
        ]
        checked = {"ok": True, "at": utcnow().isoformat(), "reachable_from": nodes, "errors": {}}
        data = {**loc.model_dump(mode="json"), "checked": checked}
        self.store.put(locations.KIND, loc.id, data)
        return {"ok": True, "reachable_from": len(nodes)}

    async def _start_new(self, p: dict[str, Any]) -> dict[str, Any]:
        """The demo's storage takes a second folder."""
        old = _location(self.store, p)
        await self._wait(2)
        now = utcnow()
        others = [x.target for x in locations.list_locations(self.store) if x.kind == old.kind]
        target = superseded.folder(old, now, others)  # the demo starts anew once
        changed = {"id": f"{old.id}-new", "target": target, "secrets": {}}
        new = old.model_copy(update={**changed, "name": superseded.named(old.name, now)})
        self.store.put(locations.KIND, new.id, new.model_dump(mode="json"))

        async def write(command: dict[str, Any]) -> bool:
            return bool(self.store.apply(command))

        await superseded.switch(self.store, write, old.id, new.id, now)
        return {"id": new.id}

    async def _send_state(self, p: dict[str, Any]) -> dict[str, Any]:
        """The demo's storage takes every copy."""
        loc = _location(self.store, p)
        await self._wait(2)
        newest = json.loads(self.store.meta(state_copies.LATEST) or "{}").get("name")
        now = utcnow().isoformat()
        held = {"state": "copied", "name": newest, "to": locations.describe(loc), "at": now}
        value = {
            **state_copies.outside_copies(self.store),
            loc.id: {**held, "verified": {"at": now}},
        }
        self.store.set_meta(state_copies.OUTSIDE, json.dumps(value))
        return {"name": newest}

    async def _backup(self, action: str, p: dict[str, Any]) -> dict[str, Any]:
        from opstend.demo.backups import carry_out

        await self._wait(3)
        return carry_out(self.store, action, p)

    async def _workload(self, action: str, p: dict[str, Any]) -> dict[str, Any]:
        s = self.store
        doc = s.get("workload", p["workload"])
        if doc is None:
            raise RuntimeError(f"workload {p['workload']} not found")
        if action == "workload.forwarders":
            await self._wait()
            return {"recreated": list(p.get("names") or [])}
        if action == "workload.own_data":
            await self._wait()
            return {"volumes": sorted(p.get("volumes") or {})}
        if action == "workload.close":
            before = closeoff.close(doc)
            s.put("workload", doc["id"], doc)
            return {"previous": before}
        if action == "workload.reopen":
            closeoff.reopen(doc)
            s.put("workload", doc["id"], doc)
            return {}
        if action == "workload.deploy":
            sandbox_start(doc)
            doc.update(state="deploying", host_id=p.get("host") or doc.get("host_id"))
            s.put("workload", doc["id"], doc)
            await self._wait(3)
            s.delete(kept.KIND, doc["id"])
            for svc in doc["services"]:
                gid = f"{doc['host_id']}:podman:{doc['id']}-{svc['name']}"
                s.put(
                    "guest",
                    gid,
                    Guest(
                        id=gid,
                        host_id=doc["host_id"],
                        kind=GuestKind.CONTAINER,
                        native_id=f"{doc['id']}-{svc['name']}",
                        name=f"{doc['id']}-{svc['name']}",
                        state=GuestState.RUNNING,
                        image=svc.get("image"),
                        tags=[f"opstend.workload={doc['id']}"],
                    ),
                )
            if p.get("later"):  # its checks follow in a later step of the job
                doc["state"] = "deploying"
                s.put("workload", doc["id"], doc)
                return {"later": True}
            doc["tests"] = [{**t, "ok": True, "detail": "200"} for t in doc.get("tests", [])]
            doc["state"] = "testing" if doc.get("environment") == "sandbox" else "running"
            doc["unproven"] = False
            s.put("workload", doc["id"], doc)
            return {}
        if action == "workload.power":
            if reason := _no_longer_waits(doc, p):
                return {SKIP: reason}
            doc["state"] = "stopped" if p["action"] == "stop" else "running"
            doc["keep_stopped"] = p["action"] == "stop"
            doc["cut_off"] = {}
            s.put("workload", doc["id"], doc)
            for g in s.list("guest"):
                if f"opstend.workload={doc['id']}" in g.get("tags", []):
                    g["state"] = "stopped" if p["action"] == "stop" else "running"
                    s.put("guest", g["id"], g)
            return {}
        if action == "workload.move":
            doc["state"] = "moving"
            s.put("workload", doc["id"], doc)
            await self._wait(4)
            for g in s.list("guest"):
                if f"opstend.workload={doc['id']}" in g.get("tags", []):
                    s.delete("guest", g["id"])
                    g["host_id"] = p["host"]
                    g["id"] = f"{p['host']}:podman:{g['native_id']}"
                    s.put("guest", g["id"], g)
            from opstend.workloads.models import Workload

            moved = Workload.model_validate(
                {**doc, "host_id": p["host"], "address": p.get("address") or None}
            )
            moved.message = tr(
                "Moved. Stopping took {stop} s; {restart} s later it passed its checks on the new host.",
                stop=1.1,
                restart=2.4,
            )
            moved.remember_texts("message")
            s.put("workload", doc["id"], {**moved.model_dump(mode="json"), "state": "running"})
            return {"stop_s": 1.1, "restart_s": 2.4}
        if action == "workload.test":
            await self._wait(2)
            doc["tests"] = [{**t, "ok": True, "detail": "200"} for t in doc.get("tests", [])]
            s.put("workload", doc["id"], doc)
            return {}
        if action == "workload.first_start":
            await self._wait(3)
            doc["tests"] = [{**t, "ok": True, "detail": "200"} for t in doc.get("tests", [])]
            doc.update(state="running", message="")
            s.put("workload", doc["id"], doc)
            return {"seconds": 0}
        if action == "workload.remove":
            for g in s.list("guest"):
                if f"opstend.workload={doc['id']}" in g.get("tags", []):
                    s.delete("guest", g["id"])
            if p.get("purge") and p.get("backups", True):  # its backups go with its data
                for b in s.list("backup"):
                    if b.get("workload_id") == doc["id"]:
                        s.delete("backup", b["id"])
                s.delete(kept.BACKUPS, doc["id"])
            doc["state"] = "removed"
            doc["has_data"] = not p.get("purge") and any(
                x.get("volumes") for x in doc.get("services") or []
            )
            s.put("workload", doc["id"], doc)
            if kept.holds(doc):
                note = {"id": doc["id"], "record": doc, "at": datetime.now(UTC).isoformat()}
                s.put(kept.KIND, doc["id"], note)
            else:
                s.delete(kept.KIND, doc["id"])
            if p.get("purge") and not p.get("backups", True):

                async def put(op: dict[str, Any]) -> None:
                    s.put(op["kind"], op["id"], op["data"])

                await kept.keep_backups(put, s, doc)
        return {}

    async def verify(self, action: str, p: dict[str, Any], result: dict[str, Any]) -> bool:
        if action.startswith("model_service."):
            return bool(await self.model_service("verify:" + action, p))
        if action.startswith("vulnerability_data."):
            return bool(await self.vulnerability("verify:" + action, p))
        if action == "guest.power":
            want = {
                "start": "running",
                "resume": "running",
                "reboot": "running",
                "stop": "stopped",
                "shutdown": "stopped",
                "suspend": "paused",
            }[p["action"]]
            return bool(self._guest(p["guest"])["state"] == want)
        if action == "network.port_vlans":
            dev = self.store.get("device", p["device"]) or {}
            return any(
                x["index"] == p["port"] and p["add_vlan"] in x["tagged_vlans"]
                for x in dev.get("ports", [])
            )
        if action in ENTRY_ACTIONS:
            return bool(await self.entry("verify", action, p, result))
        return True

    reversible = frozenset(
        {
            "guest.power",
            "workload.close",
            "model_service.connect",
            "model_service.forget",
            "model_service.prepare",
            "model_service.switch",
            "vulnerability_data.connect",
            "vulnerability_data.https",
            "vulnerability_data.use",
            *ENTRY_REVERSIBLE,
        }
    )

    async def undo(self, action: str, p: dict[str, Any], result: dict[str, Any]) -> None:
        if action in ("model_service.connect", "model_service.forget") and "before" in result:
            await self.model_service("undo:" + action, result)
            return
        if action in ("model_service.prepare", "model_service.switch"):
            await self.model_service("undo:" + action, {**p, **result})
            return
        if (
            action in ("vulnerability_data.use", "vulnerability_data.https",
                       "vulnerability_data.connect")
            and VULNERABILITY_UNDO[action] in result
        ):  # fmt: skip
            await self.vulnerability("undo:" + action, result)
            return
        if action == "workload.close" and "previous" in result:
            doc = self.store.get("workload", p["workload"]) or {}
            closeoff.reopen(doc, result["previous"])
            self.store.put("workload", p["workload"], doc)
        if action == "guest.power" and result.get("before"):
            g = self._guest(p["guest"])
            g["state"] = result["before"]
            self.store.put("guest", p["guest"], g)
        if action in ENTRY_ACTIONS:
            await self.entry("undo", action, p, result)


# --- live backend ------------------------------------------------------------


def _failed_like(exc: BaseException, message: str) -> RuntimeError:
    """`message` as the error of the step, keeping what `exc` had to show. Never that
    nothing was changed, or that all was taken back: that was true of a part at most."""
    if output := getattr(exc, "output", None):
        return StepFailed(message, output)
    return RuntimeError(message)


class LiveBackend:
    """Dispatches actions to the platform adapters of the systems involved."""

    def __init__(
        self,
        store: Store,
        compute: dict[str, Compute],
        network: dict[str, Any] | Callable[[], dict[str, Any]],
        linux: dict[str, Any],
    ) -> None:
        self.store = store
        self.compute = compute  # host id prefix -> adapter
        # The network sources by id; a callable, so sources added later are found.
        self.sources: Callable[[], dict[str, Any]] = (
            network if callable(network) else (lambda: dict(network))
        )
        self.linux = linux  # host id -> Linux adapter (also Proxmox hosts via SSH)
        self.node_update: Any = None  # set by the runtime: (node id, version) -> result
        self.write: Any = None  # set by the runtime: replicated write
        self.vault: Any = None  # set by the runtime: secret store
        self.vpn: Any = None  # set by the runtime: () -> SiteVpn
        self.pull: Any = None  # set by the runtime: copy a volume between nodes
        self.builds: Any = None  # set by the runtime: the adapter builder
        self.reviews: Any = None  # set by the runtime: update reviews (workloads.reviews)
        self.images: Any = None  # set by the runtime: images built from source
        self.remove_node: Any = None  # set by the runtime: (node id) -> what was lost
        self.secrets: Any = None  # set by the runtime: (action, params) -> result
        self.entry: Any = None  # set by the runtime: (what, action, params, result) -> result
        self.model_service: Any = None  # set by the runtime: (action, params) -> result
        self.vulnerability: Any = None  # set by the runtime: (action, params) -> result
        self.uses: Any = None  # set by the runtime: (what, params) -> result
        self.carry: Any = None  # set by the runtime: `secrets_carry.restore`
        self.guests: Any = None  # set by the runtime: (op, params) -> result (VM runtimes)
        self.emergency: Any = None  # set by the runtime: (action, params) -> result
        self.zorec: Any = None  # set by the runtime: (action, params) -> result
        self.secret_access: Any = None  # set by the runtime: () -> sync node access
        self.client_address: Any = None  # set by the runtime: (w) -> why not, or ""
        self.progress: Any = None  # set by the runtime: (job id, text) -> say it on the job
        self.audit: Any = None  # set by the runtime: core.audit.AuditLog.record
        self.router: Any = None  # set by the runtime: (host id) -> LinuxRouter
        # Set by the runtime: (node id) -> the jobs a restart of OpsTend there would cut
        # off, running and approved; and those its announced restart waits for now.
        self.in_the_way: Callable[[str], tuple[list[str], list[str]]] | None = None
        self.interrupt: Callable[[Any, list[str]], Awaitable[None]] | None = None
        self.restart_waits: Callable[[str], list[str] | None] = lambda _node: None

    # How long a job waits for OpenBao before it gives up (OpsTend restarts OpenBao, or
    # starts it on another host from its backup, meanwhile).
    secrets_patience = 900.0
    secrets_poll = 15.0

    async def _secrets_first(self, workload_id: str, job_id: str | None = None) -> None:
        """Read every secret an application needs before anything of it is taken down:
        when its secrets are in OpenBao and OpenBao cannot be reached or is sealed, the
        job waits here and says why on the job; the application keeps running as it was.
        If OpenBao does not come back in time, the job stops without changing anything.
        """
        doc = self.store.get("workload", workload_id) or {}
        until = time.monotonic() + self.secrets_patience
        while True:
            try:
                for secret_id in set((doc.get("secrets") or {}).values()):
                    try:
                        await asyncio.to_thread(self.vault.check, str(secret_id))
                    except KeyError:
                        continue  # removed with the application; its own step says so
                return
            except RuntimeError as exc:  # OpenBao unreachable or sealed, a key missing
                if time.monotonic() >= until:
                    raise RuntimeError(
                        tr(
                            "The secrets of this application cannot be read, so nothing was "
                            "changed and it keeps running: {reason}",
                            reason=i18n.said(exc),
                        )
                    ) from exc
                if job_id and self.progress is not None:
                    await self.progress(
                        job_id,
                        tr(
                            "Waiting for OpenBao, which keeps the secrets of this "
                            "application; it keeps running meanwhile: {reason}",
                            reason=i18n.said(exc),
                        ),
                    )
                await asyncio.sleep(self.secrets_poll)

    async def _router_rules(self, host_id: str) -> None:
        """Show a router's rules as they are now, not only after the next inventory."""
        from opstend.network.router import SOURCE, rules_of

        current = {r.id: r for r in rules_of(host_id, await self.router(host_id)._blocks())}
        for doc in self.store.list("firewall"):
            if doc.get("source") == SOURCE and doc["id"].startswith(f"router:{host_id}:"):
                if doc["id"] not in current:
                    await self.write({"op": "delete", "kind": "firewall", "id": doc["id"]})
        for rule in current.values():
            data = rule.model_dump(mode="json")
            await self.write({"op": "put", "kind": "firewall", "id": rule.id, "data": data})

    def _guest(self, gid: str) -> tuple[Guest, Compute]:
        doc = self.store.get("guest", gid)
        if doc is None:
            raise RuntimeError(tr("VM or container not found"))
        guest = Guest.model_validate(doc)
        for prefix, adapter in self.compute.items():
            if guest.host_id.startswith(prefix):
                return guest, adapter
        # The machines of the cluster's nodes, and a configured Linux host.
        if machine := self.linux.get(guest.host_id):
            return guest, machine
        raise RuntimeError(f"no adapter manages {guest.host_id}")

    async def _roles_moved(self, node_id: str) -> None:
        """The membership loop re-plans roles when a node goes down; confirm that it did.

        The voter role is left out: a failed voter stays until a healthy node can
        replace it, so that the cluster keeps its majority.
        """
        for _ in range(30):
            placement = json.loads(self.store.meta("placement") or "{}").get("assignments", {})
            if not any(
                node_id in nodes for role, nodes in placement.items() if role != "controller"
            ):
                return
            await asyncio.sleep(1)
        raise RuntimeError(tr("OpsTend roles are still assigned to {node}.", node=node_id))

    async def call(self, action: str, p: dict[str, Any]) -> dict[str, Any]:
        result = await self._call(action, p)
        await follow_secrets(self.secrets, action, p)
        if action in ENTRY_FOLLOWS and p.get("workload") and self.entry is not None:
            # The public entry follows an application that was built again or moved.
            await self.entry("follow", action, p, result)
        await follow_vulnerability(self.vulnerability, action, p)
        await follow_model_service(self.model_service, action, p)
        await follow_uses(self.uses, action, p)
        return result

    async def _call(self, action: str, p: dict[str, Any]) -> dict[str, Any]:
        if action in REBUILDS and p.get("workload"):
            await self._secrets_first(p["workload"], p.get("job"))
            if self.secret_access is not None:
                # The node the application goes to may read its secrets before it starts.
                await self.secret_access()
        if action == "cluster.follow_address":
            job = self.store.get("job", str(p.get("job"))) or {}
            return await self.guests("follow", {**p, "by": str(job.get("approved_by") or "")})
        if action == "cluster.open_node_port":
            return await self._open_node_port(p)
        if action == "cluster.remove_node":
            return dict(await self.remove_node(p["node"]))
        if action.startswith("secrets."):
            return dict(await self.secrets(action, p))
        if action in ENTRY_ACTIONS:
            return dict(await self.entry("run", action, p, {}))
        if action.startswith("model_service."):
            return dict(await self.model_service(action, p))
        if action.startswith("emergency."):
            return dict(await self.emergency(action, p))
        if action == SHARE_TYPED:
            return dict(await self.zorec(action, p))
        if action.startswith("vulnerability_data."):
            return dict(await self.vulnerability(action, p))
        if action in ("router.block", "router.unblock"):
            router = self.router(p["host"])
            change = router.block if action == "router.block" else router.unblock
            before = await change(p["source"], p["target"])
            await self._router_rules(p["host"])
            return {"before": [b.model_dump() for b in before]}
        if action == "adapter.build":
            await self.builds.start(p["build"])
            return {}
        if action == "app.update.review":
            rid = await self.reviews.begin(p, "opstend", resume=True)
            await self.reviews.finish(rid)
            return {"review": rid}
        if action == "adapter.image":
            return await build_images(self.store, self.images, p, self.write)
        if action == "cluster.replace_node":
            await self._roles_moved(p["node"])
            return {}
        if action in ("pve.ha_enable", "pve.ha_disable"):
            guest, adapter = self._guest(p["guest"])
            if not hasattr(adapter, "ha_add"):
                raise RuntimeError(
                    tr("Only Proxmox VMs and containers can be made highly available.")
                )
            change = getattr(adapter, "ha_add" if action == "pve.ha_enable" else "ha_remove")
            await change(guest)
            return {}
        if action == "vpn.move":
            moved: dict[str, Any] = await self.vpn().move(
                p["target"], old_reachable=not p.get("dead")
            )
            return moved
        if action == "vpn.access":
            before = await self.vpn().set_access(p["peer"], p["access"])
            return {"before": before.value}
        if action == "guest.power":
            guest, adapter = self._guest(p["guest"])
            if "fits" in p:  # offered after an end for lack of memory: only where it fits
                native = f"{guest.kind}/{guest.native_id}"
                await self._memory_fits(guest.host_id, p, native)
            await adapter.power(guest, GuestAction(p["action"]))
            return {"before": guest.state}
        if action == "guest.snapshot":
            guest, adapter = self._guest(p["guest"])
            await adapter.snapshot(guest, p["name"], p.get("description", ""))
            return {}
        if action == "guest.snapshot_delete":
            guest, adapter = self._guest(p["guest"])
            await adapter.delete_snapshot(guest, p["name"])
            return {}
        if action == "guest.snapshot_rollback":
            guest, adapter = self._guest(p["guest"])
            await adapter.rollback_snapshot(guest, p["name"])
            return {}
        if action == "guest.backup":
            guest, adapter = self._guest(p["guest"])
            return {"backup": await adapter.backup(guest, p["destination"])}
        if action == "guest.clone":
            guest, adapter = self._guest(p["template"])
            return {"native_id": await adapter.clone(guest, p["name"], p.get("host"))}
        if action == "guest.migrate":
            guest, adapter = self._guest(p["guest"])
            await adapter.migrate(guest, p["host"].rsplit(":", 1)[-1])
            return {"before": guest.host_id}
        if action == "storage.check":
            return await self._check_storage(p)
        if action == "storage.start_new":
            return await self._start_new(p)
        if action == "storage.send_state":
            return await self._send_state(p)
        # Before anything is stopped: what a cut-off change of the runtime left behind.
        from opstend.workloads import comeback

        if why := comeback.refused(self.store, action, p):
            raise RuntimeError(why)
        if action in BACKUP_ACTIONS:
            return await self._backup(action, p)
        if action.startswith("workload."):
            result = await self._workload(action, p)
            await mark_tested(self.store, p["workload"], self.write)
            return result
        if action == "opstend.self_update":
            return await self._self_update(p["node"], p["version"], p.get("job"))
        if action == "service.restart":
            svc = self.store.get("service", p["service"]) or {}
            if svc.get("workload_id"):
                return await self._repair_workload(svc)
            if not svc.get("guest_id"):
                raise RuntimeError(tr("The service has no VM or container to restart"))
            guest, adapter = self._guest(svc["guest_id"])
            await adapter.power(guest, GuestAction.REBOOT)
            return {}
        if action.startswith("container."):
            return await self._unprotected_copy(action, p)
        if action == ssh_keys.ACTION:
            return await self._keys_only(p["host"])
        if action == memory_guard.ACTION:
            was = {}
            if type(p.get("ceiling_mb")) is int:
                before = self.store.get(memory_guard.SWITCHED, p["host"]) or {}
                was = {"ceiling_was": before.get("ceiling_set", -1)}
            await self._memory_guard(
                p["host"], bool(p["on"]), bool(p.get("early")), _levels(p),
                p.get("takeover"), bool(p.get("even_without")), p.get("ceiling_mb"),
            )  # fmt: skip
            return was
        if action == "host.reboot":
            return await self._reboot(p)
        if action == "host.patch":
            return await self.host_updates().patch(p)
        if action == "host.update_snapshot":
            return await self.host_updates().take(p)
        if action == "containers.configure":
            return await self._containers_configure(p)
        if action == "host.app_firewall":
            return await self._app_firewall(p)
        if action == "host.update_check":
            return await self.host_updates().check(p)
        if action == "host.update_keep":
            return await self.host_updates().keep(p)
        if action == "host.update_vote":
            return await self.host_updates().lend(p)
        if action == "host.update_vote_back":
            return await self.host_updates().give_back(p)
        if action == "host.update_apps_stop":
            return await self.host_updates().stop_apps(p)
        if action == "host.update_apps_start":
            return await self.host_updates().start_apps(p)
        if action.startswith("network.") and action not in NOT_YET_LIVE:
            source, target = self.source_for(action, p)
            return await source.act(Action(action.removeprefix("network.")), target, p)
        raise RuntimeError(tr("{action} is not available on live systems yet", action=action))

    async def _memory_guard(
        self,
        host_id: str,
        on: bool,
        early: bool = False,
        levels: list[int] | None = None,
        taking: dict[str, Any] | None = None,
        even_without: bool = False,
        chosen_mb: int | None = None,
    ) -> None:
        machine = self.linux.get(host_id)
        if machine is None:
            raise JobError(tr("OpsTend does not manage this host."))
        name = name_of(self.store, host_id)
        ceiling = memory_guard.ceiling_from(self.store.get(memory_guard.SWITCHED, host_id) or {})
        if chosen_mb is not None:
            ceiling["ceiling_set"] = chosen_mb
        if on and chosen_mb is not None:  # the order is on: only its ceiling changes
            before = self.store.get(memory_guard.SWITCHED, host_id) or {}
            ceiling["ceiling_mb"] = await memory_guard.change_ceiling(
                machine.runner, chosen_mb, name
            )
            doc = memory_guard.switched(
                host_id, True, before.get("config"), before.get("early"), ceiling
            )
            doc["data"]["ranker"] = before.get("ranker")  # not written by this
        elif early:
            before = self.store.get(memory_guard.SWITCHED, host_id) or {}
            found = await memory_guard.early_guard(machine.runner, on, name, levels)
            doc = memory_guard.switched(host_id, True, before.get("config"), found, ceiling)
        else:
            config = await memory_guard.switch(
                machine.runner, self.store, on, name, taking, even_without, ceiling
            )
            doc = memory_guard.switched(host_id, on, config, ceiling=ceiling)
        await self.write(doc)
        machine.runner.ceiling_mb = int(doc["data"].get("ceiling_mb") or 0)

    async def _keys_only(self, host_id: str) -> dict[str, Any]:
        machine = self.linux.get(host_id)
        if machine is None:
            raise JobError(tr("OpsTend does not manage this host."))
        try:
            done = await machine.runner.run([OPSTEND, "ssh-keys-only"], timeout=120)
        except PermissionError as exc:
            # The command is fixed, so only an agent that does not know it refuses it.
            name = name_of(self.store, host_id)
            raise JobError(
                tr(
                    "Nothing was changed: OpsTend on {name} has to be updated first. The "
                    "version there cannot switch SSH to keys only.",
                    name=name,
                )
            ) from exc
        why = str(json.loads(done.stdout.strip().splitlines()[-1])["refused"])
        if why:
            raise JobError(ssh_keys.refusal(why))
        return {}

    async def _unprotected_copy(self, action: str, p: dict[str, Any]) -> dict[str, Any]:
        host_id, name = p["host"], p["name"]
        machine = self.linux.get(host_id)
        if machine is None:
            raise JobError(tr("OpsTend does not manage this host."))
        if action == "container.remove_unprotected":
            await machine.remove_copy(name)
            return {}
        if action == "container.adopt":
            moved = await machine.adopt_copy(
                name, str(p.get("members", "")).split(), str(p.get("volumes", "")).split()
            )
            return {NOTE: tr("{name} has its protection and its data.", name=name), **moved}
        taken = await machine.protect_copy(name)
        left = taken.get("left") or []
        if left:
            log.info("%s: left as they were on %s: %s", name, host_id, left)
        why = {
            "range": tr("its user is beyond the original's range"),
            "linked": tr("it has several names"),
            "special": tr("it is a device, socket or pipe"),
            "mount": tr("something else is mounted there"),
        }
        shown = "; ".join(f"{x['path'][:80]} ({why.get(x['why'], x['why'])})" for x in left[:5])
        note = trn(
            "{name} has its protection again. {count} file got a new owner.",
            "{name} has its protection again. {count} files got a new owner.",
            by="count",
            name=name,
            count=int(taken.get("moved", 0)),
        )
        if left:
            note = tr(
                "{name} has its protection again. Files that got a new owner: {count}. Left "
                "as they were: {left}",
                name=name,
                count=int(taken.get("moved", 0)),
                left=shown,
            )
        skipped = [str(x) for x in taken.get("skipped") or []]
        if skipped:
            untouched = tr(
                "Left as they are, because OpsTend did not make them for this application: "
                "{volumes}. Files the old copy wrote there as root may no longer be readable.",
                volumes=", ".join(skipped[:10]) + (", …" if len(skipped) > 10 else ""),
            )
            note = joined([note, untouched], " ")
        return {NOTE: note, "moved": taken.get("moved", 0), "left": left, "skipped": skipped}

    def host_updates(self) -> Any:
        from opstend.updates.host_update_ops import HostUpdates

        return HostUpdates(self)

    def source_for(self, action: str, p: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
        """The network source that makes this change, and the stored device or client it
        changes. Prefers the sources that report the device; refuses if none can."""
        wanted = Action(canonical(action).removeprefix("network."))
        sources = self.sources()
        if wanted == Action.CLIENT_BLOCK:
            target = self.store.get("client", str(p.get("mac", "")).lower()) or {
                "mac": p.get("mac")
            }
            device = next(
                (d for d in self.store.list("device")
                 if target.get("device_mac") and d.get("mac") == target.get("device_mac")),
                {},
            )  # fmt: skip
            ids = [*target.get("sources", []), *device.get("sources", [])]
        else:
            target = device = self.store.get("device", str(p.get("device", ""))) or {}
            ids = list(device.get("sources", []))
        site = device.get("site")
        # Devices stored before sources were recorded: a source of the same site.
        ids += [k for k, v in sources.items() if getattr(v, "site", None) == site]
        for sid in ids:
            source = sources.get(sid)
            if source is not None and wanted in source.actions:
                return source, target
        raise JobError(
            tr(
                "No network source of {name} can do this ({action}).",
                name=target.get("name") or target.get("mac") or p.get("device") or "?",
                action=wanted.value,
            )
        )

    update_every = 5.0  # how often to look whether a node runs the new version
    update_patience = 1200.0  # seconds one node may take
    ask_patience = 180.0  # seconds to keep asking a node that cannot answer just now

    async def _self_update(
        self, node_id: str, version: str, job_id: str | None = None
    ) -> dict[str, Any]:
        """Start the update on one node, then wait until it reports the new version or
        that it went back. Safe to run again: a new leader does after updating itself.
        While the restart of the node waits for running jobs, the job says for which.
        """
        node = self.store.get("node", node_id)
        if node is None:
            raise RuntimeError(tr("This node is not part of the cluster any more."))
        name = node.get("name", node_id)
        if self._has_version(node, version):
            if self._may_move_python(node):
                return await self._move_python(node_id, str(node["version"]))
            return {"already": True}
        if "self-update" not in node.get("features", []):
            raise RuntimeError(
                tr(
                    "OpsTend on {name} is too old to update itself from the app. Update it "
                    "once with the installer.",
                    name=name,
                )
            )
        if self.node_update is None:
            raise RuntimeError("cluster transport is not ready")
        before = (node.get("update_result") or {}).get("at", "")
        loop = asyncio.get_running_loop()
        asking_until = loop.time() + self.ask_patience
        while True:
            try:
                started = await self.node_update(node_id, version)
                break
            except (httpx.HTTPError, OSError) as exc:
                # It may be restarting, into this very version: a new leader asks again
                # about an update that is under way.
                if loop.time() >= asking_until:
                    raise RuntimeError(
                        tr(
                            "{name} did not answer the request to update: {reason}",
                            name=name,
                            reason=i18n.said(exc, 200),
                        )
                    ) from exc
            await asyncio.sleep(self.update_every)
            node = self.store.get("node", node_id) or {}
            if self._has_version(node, version) and node.get("state") == "healthy":
                return {"updated": True}
        if started.get("code") != 0:
            raise RuntimeError(str(started.get("output", "self-update failed"))[-300:])
        deadline = loop.time() + self.update_patience
        said = ""
        while loop.time() < deadline:
            await asyncio.sleep(self.update_every)
            waits = self.restart_waits(node_id)
            if waits is not None:  # its own limit ends that (see `selfupdate.JOB_GRACE`)
                deadline = loop.time() + self.update_patience
            now = _waits_text(name, waits) if waits else ""
            if now != said and job_id and self.progress is not None:
                await self.progress(job_id, now)
                said = now
            node = self.store.get("node", node_id) or {}
            if self._has_version(node, version) and node.get("state") == "healthy":
                if self._may_move_python(node):
                    # Updated by its earlier version's code, on that version's Python.
                    moved = await self._move_python(node_id, str(node["version"]))
                    return {"updated": True, **moved}
                return {"updated": True}
            told = node.get("update_result") or {}
            if told.get("version") == version and told.get("at", "") > before and not told["ok"]:
                if told.get("jobs"):
                    raise Untouched(
                        _not_restarted(name, told["jobs"]),
                        {"in_the_way": told["jobs"], "node": node_id, "version": version},
                    )
                failed = tr(
                    "{name} could not be updated: {reason}",
                    name=name,
                    reason=str(told.get("message", ""))[:300],
                )
                raise RuntimeError(joined([failed, going_back.said(told.get("lost"))], " "))
        raise RuntimeError(
            tr(
                "{name} did not report version {version} in time. Look at its log: "
                "journalctl -u opstend-self-update.",
                name=name,
                version=version,
            )
        )

    @staticmethod
    def _has_version(node: dict[str, Any], version: str) -> bool:
        """Whether the node runs this version or a newer one: another job may have taken it
        further meanwhile, and an update never takes it back. A build of one's own
        (`1.2.3+mine`) sorts like `1.2.3` but is not the same, so equal means the same text.
        """
        from opstend.updates import selfupdate

        runs = str(node.get("version") or "")
        if runs == version:
            return True
        try:
            return selfupdate.newer(runs, version)
        except ValueError:  # a version that cannot be compared
            return False

    @staticmethod
    def _may_move_python(node: dict[str, Any]) -> bool:
        from opstend.updates import selfupdate

        return selfupdate.RUNTIME_FEATURE in node.get("features", []) and selfupdate.should_move(
            node.get("python")
        )

    async def _move_python(self, node_id: str, version: str) -> dict[str, Any]:
        """Ask a node to install the version it runs again, on OpsTend's current Python.
        Its old environment stays, so it goes back if the new one does not answer. Not
        getting there leaves the node as it is, on the same version: that is said, but
        the update of the fleet goes on.
        """
        from opstend.updates import selfupdate

        node = self.store.get("node", node_id) or {}
        was = str((node.get("python") or {}).get("version", "?"))
        before = (node.get("update_result") or {}).get("at", "")
        try:
            started = await self.node_update(node_id, version)
        except (httpx.HTTPError, OSError) as exc:
            return {"python": was, "python_kept": str(exc)[:200]}
        if started.get("code") != 0:
            return {"python": was, "python_kept": str(started.get("output", ""))[-300:]}
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.update_patience
        while loop.time() < deadline:
            await asyncio.sleep(self.update_every)
            node = self.store.get("node", node_id) or {}
            now = (node.get("python") or {}).get("version")
            if now == selfupdate.PYTHON and node.get("state") == "healthy":
                return {"python": now}
            told = node.get("update_result") or {}
            if told.get("version") == version and told.get("at", "") > before and not told["ok"]:
                return {"python": was, "python_kept": str(told.get("message", ""))[:300]}
        return {"python": was, "python_kept": "the node did not report a new Python in time"}

    async def _bring_up_to_date(self, wl: Any, job_id: str | None) -> str:
        """Update OpsTend on a machine taken up again, which could not be updated while it
        was off. The application is taken up either way: why it did not work, or ""."""
        node = _old_machine(self.store, wl.guest)
        if node is None:
            return ""
        if job_id and self.progress is not None:
            await self.progress(
                job_id, tr("Updating OpsTend on the virtual machine of {name}", name=wl.name)
            )
        try:
            await self._self_update(node["id"], opstend.__version__, job_id)
        except Exception as exc:
            log.warning("the machine of %s was not updated: %s", wl.id, one_line(str(exc)))
            return i18n.said(exc, 300)
        return ""

    def _adapters(self) -> dict[str, Any]:
        from opstend.workloads.catalog import load_builtin

        out = dict(load_builtin())
        for d in self.store.list("adapter"):
            try:
                out[d["id"]] = stored_adapters.read(d)
            except stored_adapters.Unreadable:
                out.pop(d["id"], None)
        return out

    async def _save_workload(self, doc: dict[str, Any]) -> None:
        if doc.get("unproven") and doc.get("state") in ("running", "testing"):
            doc["unproven"] = False
        await self.write({"op": "put", "kind": "workload", "id": doc["id"], "data": doc})

    async def _containers_configure(self, p: dict[str, Any]) -> dict[str, Any]:
        from opstend.workloads.backends import proxmox_lxc

        if p["host"] not in self.linux:
            raise RuntimeError(tr("OpsTend cannot reach this host."))
        backend = proxmox_lxc.backend({})
        # Asked again now: somebody may have set the server up since the job was made.
        now = await backend.probe(self.linux[p["host"]].runner)
        if now.get("settings") is not None:
            raise RuntimeError(
                tr("This server already has container settings. They were left as they are.")
            )
        await backend.configure(self.linux[p["host"]].runner, p["settings"])
        # What the server says now replaces what it said before, so that pages show it at once.
        found: dict[str, Any] = {"probe": await backend.probe(self.linux[p["host"]].runner)}
        found["checked_at"] = time.time()
        kind = proxmox_lxc.HOST_KIND
        await self.write({"op": "put", "kind": kind, "id": p["host"], "data": found})
        return {}

    async def _app_firewall(self, p: dict[str, Any]) -> dict[str, Any]:
        """Open a ufw for the applications this job names (`workloads.host_ufw`)."""
        from opstend.workloads import host_ufw
        from opstend.workloads.models import Workload

        if p["host"] not in self.linux:
            raise RuntimeError(tr("No managed Linux host for this workload"))
        job = self.store.get("job", str(p.get("job")))
        opened: list[str] = []
        said: list[str] = []
        unapproved = False
        for app, asked in sorted(p["apps"].items()):
            doc = self.store.get("workload", app)
            if not doc or doc.get("host_id") != p["host"]:
                continue  # removed or moved since: nothing is opened for it here
            w = Workload.model_validate(doc)
            if not (opens := host_ufw.granted(job, w, asked)):
                unapproved = True
                continue
            left_open = await host_ufw.allow(self.linux[p["host"]].runner, w, opens)
            doc["opens"] = opens.model_dump()
            await self._save_workload(doc)
            opened.append(app)
            if left_open:
                host = name_of(self.store, p["host"])
                said.append(host_ufw.kept_text(host, w, left_open))
        if unapproved:
            raise RuntimeError(
                tr("A firewall is opened only where a person approves the job; nothing was.")
            )
        return {"opened": opened} | ({"summary": joined(said, " ")} if said else {})

    async def _workload(self, action: str, p: dict[str, Any]) -> dict[str, Any]:
        from opstend.core.models import Host
        from opstend.workloads import guest_reach, manager
        from opstend.workloads.backups import data_is_gone, missing_data
        from opstend.workloads.models import Workload
        from opstend.workloads.plan import match_devices

        if action not in WORKLOAD_ACTIONS:
            raise RuntimeError(f"nothing on this system carries out {action}")
        doc = self.store.get("workload", p["workload"])
        if doc is None:
            raise RuntimeError(f"workload {p['workload']} not found")
        wl = Workload.model_validate(doc)
        if action == "workload.forwarders":  # leaves the application and its message be
            if not wl.host_id or wl.host_id not in self.linux:
                raise RuntimeError(tr("No managed Linux host for this workload"))
            machine = self.store.get("host", wl.host_id) or {}
            made = await manager.renew_forwarders(
                wl, self.linux[wl.host_id].runner, wl.bind(machine.get("address", "")), p["names"]
            )
            # Done: the reconciler must not see the old finding again before the next check.
            from opstend.selfmanage.workloads import service_id

            sid = service_id(wl.id)
            service = self.store.get("service", sid)
            if service and service.get("unchecked_forwarders"):
                cleared = {**service, "unchecked_forwarders": []}
                await self.write({"op": "put", "kind": "service", "id": sid, "data": cleared})
            return {"recreated": made}
        if action == "workload.discard_machine":  # nothing of the draft is written again
            if self.guests is not None:
                await self.guests("discard_machine", p)
            return {}
        if action == "workload.own_data":  # leaves the application and its message be
            if not wl.host_id or wl.host_id not in self.linux:
                raise RuntimeError(tr("No managed Linux host for this workload"))
            given = await manager.give_data_back(wl, self.linux[wl.host_id].runner)
            from opstend.selfmanage.workloads import forget_looks, service_id

            forget_looks(wl.id)

            sid = service_id(wl.id)
            service = self.store.get("service", sid)
            if service and service.get("lost_data"):
                cleared = {**service, "lost_data": {}}
                await self.write({"op": "put", "kind": "service", "id": sid, "data": cleared})
            return {"volumes": given}
        manager.restore_checks(wl, self._adapters())
        doc["tests"] = wl.tests
        # A new action replaces the last message, including its translation template.
        doc["message"] = ""
        doc["i18n"] = {k: v for k, v in (doc.get("i18n") or {}).items() if k != "message"}
        if action == "workload.remove":
            return await self._remove(wl, doc, p)
        host_id = p.get("host") or wl.host_id
        if not host_id or host_id not in self.linux:
            raise RuntimeError(tr("No managed Linux host for this workload"))
        runner = self.linux[host_id].runner
        if action in ("workload.close", "workload.reopen", "workload.network"):
            old = self.store.get("workload", wl.id) or {}
            before: dict[str, Any] = {}
            if action == "workload.close":
                before = closeoff.close(doc)
            elif action == "workload.reopen":
                closeoff.reopen(doc)
            else:
                doc.update(network=p["network"], connections=p["connections"])
            doc = Workload.model_validate(doc).model_dump(mode="json")
            # What was closed off stays closed, whatever happens on the way.
            back = doc if action == "workload.close" else old
            await self._reshape(old, doc, back, host_id, p)
            return {} if action == "workload.network" else {"previous": before}
        if action == "workload.first_start":
            known_host = self.store.get("host", host_id) or {}
            return await self._first_start(
                wl, doc, runner, p, wl.bind(known_host.get("address", ""))
            )
        if action == "workload.deploy":
            if p.get("from_sandbox"):
                return await self._deploy_from_sandbox(wl, runner, p)
            was = self.store.get("workload", wl.id) or {}
            # Never had data here: a new installation, or a failed one that is tried
            # again. A volume of its name that is not its own is not taken over.
            partly = bool(doc.get("kept_volumes"))  # an installation over them is not done
            stale = ""  # why a machine taken up again kept its earlier OpsTend
            never_ran = bool(p.get("fresh") or doc.get("never_held_data")) or partly
            if (
                never_ran and not partly
            ):  # saved before anything can fail: a removal has to know too
                doc["never_held_data"] = True
                if p.get("fresh"):
                    doc["unproven"] = True
                await self._save_workload(doc)
            if sandbox_start(doc):
                await self._save_workload(doc)
                wl = Workload.model_validate(doc)
            if traits_of(wl.runtime).behind_server and not wl.guest and p.get("fresh"):
                # Its server passes the ports on (#926): one that is taken there is said
                # before a machine is made for nothing.
                if refusal := await self._taken_on_server(wl, host_id, runner):
                    doc = i18n.with_text(doc, "message", refusal)
                    doc["state"] = "failed"
                    await self._save_workload(doc)
                    raise RuntimeError(refusal)
            if traits_of(wl.runtime).own_machine and not wl.guest and self.guests is not None:
                # A VM runtime: the application goes to a guest of its own, which is made
                # first and joins the fleet; from here it is deployed there.
                made = await self.guests(
                    "make",
                    {"workload": wl.id, "host": host_id, "static": True,
                     "replaces": p.get("replaces_vm")},
                )  # fmt: skip
                host_id = made["host"]
                doc.update(host_id=host_id, guest=made["guest"])
                if wl.address and not why_not(wl, Can.OWN_GATEWAY):
                    doc.update(address=None, gateway="")  # it is the machine's own now
                await self._save_workload(doc)
                if self.secret_access is not None:
                    # Only now has the new machine's node an application to read for.
                    await self.secret_access()
                wl = Workload.model_validate(doc)
                runner = self.linux[host_id].runner
            elif wl.guest and self.guests is not None:
                await self.guests("boot", {"workload": wl.id})  # kept stopped by a removal
                if p.get("kept"):
                    stale = await self._bring_up_to_date(wl, p.get("job"))
            host = shown(self.store, Host.model_validate(self.store.get("host", host_id)))
            devices, missing = match_devices(wl.devices, host.devices, wl.id)
            if missing:
                raise RuntimeError("; ".join(missing))
            peers = {x["id"]: Workload.model_validate(x) for x in self.store.list("workload")}
            if p.get("empty"):  # its data is lost and a person gave up on it (`gone_data`)
                await gone_data.may_set_up_empty(Workload.model_validate(doc), runner)
                doc = {k: v for k, v in doc.items() if k != "data_gone"}
                doc.update(has_data=False, never_held_data=True)
                await self._save_workload(doc)
                wl = Workload.model_validate(doc)
            # An application that had data here must find it again; see data_is_gone.
            if doc.get("has_data") and doc.get("host_id") == host_id:
                if gone := await missing_data(wl, runner):
                    raise RuntimeError(data_is_gone(gone))
            if (p.get("fresh") or p.get("kept")) and (
                refusal := await manager.port_refusal(
                    wl, host, runner, [x for x in peers.values() if x.id != wl.id]
                )
            ):
                # A new installation: a port taken since the preview is refused as the
                # preview would. (Copies of an application deploy next to it: not here.)
                doc = i18n.with_text(doc, "message", refusal)
                doc["state"] = "failed"
                await self._save_workload(doc)
                raise RuntimeError(refusal)
            if p.get("fresh"):
                try:
                    await requirements.verify(wl, host, runner)
                except RuntimeError as exc:
                    doc = i18n.with_text(doc, "message", exc.args[0])
                    doc["state"] = "failed"
                    await self._save_workload(doc)
                    raise
            had: list[str] = []
            if never_ran and not partly:
                try:
                    had = await manager.own_data(wl, runner, host.name)
                except RuntimeError as exc:
                    doc = i18n.with_text(doc, "message", exc.args[0])
                    doc["state"] = "failed"
                    await self._save_workload(doc)
                    raise
            if had:
                # Kept data taken over: from here on it counts, however this try ends.
                # Data kept from before: something does rely on it.
                doc.update(host_id=host_id, has_data=True, never_held_data=False, unproven=False)
                every = {v.name for s in wl.services for v in s.volumes}
                doc["kept_volumes"] = [] if len(had) == len(every) else had
                await self._save_workload(doc)
                wl = Workload.model_validate(doc)
            wiring: dict[str, Any] = {}
            if wl.uses and self.uses is not None:
                # The services it uses: their address and a key of its own. A required
                # one that is not there stops the start; the others are connected later.
                wiring = await self.uses("wire", {"workload": wl.id, "host": host_id})
                doc.update(wiring["fields"])
                wl = Workload.model_validate(doc)
                manager.restore_checks(wl, self._adapters())
            # Beside the public entry, its ports 80 and 443 get other ports on the host.
            others = [
                Workload.model_validate(x) for x in self.store.list("workload") if x["id"] != wl.id
            ]
            # A libvirt machine's ports are its server's as well: chosen there.
            at_host, at_runner = self._ports_taken_on(wl, host, runner)
            stood = self.store.get("host", str(doc.get("host_id") or ""))
            said_before = stood and clone_address.told(wl, Host.model_validate(stood).address)
            wl.host_ports = await manager.place_ports(wl, at_host, at_runner, others)
            clone_address.follow(wl, host.address, said_before, fresh=bool(p.get("fresh")))
            doc.update(state="deploying", host_id=host_id, host_ports=wl.host_ports)
            doc.update(clone_address.stored_fields(wl))
            await self._save_workload(doc)
            # A first start that takes long (a model service downloads gigabytes first):
            # here only that it started and that its way out works; a later step of the
            # same job waits for it and runs its own checks.
            later = bool(p.get("later"))
            from opstend.workloads import host_ufw

            job = self.store.get("job", str(p.get("job")))
            grant = host_ufw.Grant(job, wl, p.get("opens") or {}) if p.get("opens") else None
            try:
                if self.images is not None:  # images built from source come along first
                    await self.images.ensure_workload(wl, host_id)
                bind = wl.bind(host.address)
                if wl.guest and wl.in_own_machine(host.address):
                    wl.guest = {**wl.guest, "every_address": True}
                    doc["guest"] = wl.guest
                dns = directory_resolver.container_dns(self.store, host_id)
                backend = backend_for(wl, host)
                plan = backend.create_plan(wl, bind, devices, peers, dns=dns)
                plan = [*backend.host_steps(host), *plan]
                if never_ran:
                    plan = [replace(c, own_of=wl.id) if c.volume else c for c in plan]
                try:
                    await backend.execute(plan, runner, self.vault, host_name=host.name)
                except Exception:
                    if grant:
                        await grant.failed(runner)
                    raise
                if grant:
                    grant.held(doc)
                checked = wl.model_copy(update={"tests": []}) if later else wl
                doc["tests"] = await manager.smoke_tests(checked, runner, vault=self.vault)
                setup_open = await manager.verify_ingress(wl, runner, bind, backend_ready=not later)
                if self.guests is not None and guest_reach.server_passes_on(wl):
                    # A port that changed is passed on by the machine's host as well.
                    passed = await self.guests(
                        "forward",
                        {
                            "workload": wl.id,
                            "definition": wl.model_dump(mode="json"),
                            "later": later,
                        },
                    )
                    doc["guest"] = passed["guest"]
                if not later and all(t.get("ok") for t in doc["tests"]):
                    await apply_settings.apply_all(wl, runner, self.vault)
            except Exception as exc:
                # A container started again reads its secrets anew: with another key for a
                # service it uses, it does not run as before, and both keys stay valid.
                same = all(
                    (was.get(k) or None) == (doc.get(k) or None) for k in ("secrets", "files")
                )
                if isinstance(exc, manager.PutBack) and was.get("state") == "running" and same:
                    # The containers from before run: so its record stays, or nobody would
                    # look after it.
                    await self._save_workload(was)
                    raise TookBack(
                        tr(
                            "The change failed, and {name} is as before: {error}",
                            name=wl.name,
                            error=i18n.said(exc, 600),
                        )
                    ) from exc
                message = (
                    exc.args[0] if isinstance(exc, manager.IngressError) else i18n.said(exc, 500)
                )
                seen = await self._what_stopped(wl, runner)
                if seen is not None:
                    # "Cannot reach its service" says little when the service died.
                    from opstend.workloads.backup_ops import explain

                    message = tr("{problem}. {cause}", problem=message, cause=explain(seen))
                if blocked := await self._names_blocked(runner):
                    message = tr("{problem}. {cause}", problem=message, cause=blocked)
                doc = i18n.with_text({**doc, "state": "failed"}, "message", message)
                await self._save_workload(doc)
                await self._not_again_by_itself(doc, wl, runner)
                if seen is not None:
                    from opstend.builder import trial as trials

                    seen_so = trials.attachment(seen)
                    if (seen_so.get("cause") or {}).get("kind") == "sockets_refused":
                        # Restarts cannot help: without its socket it dies at every start.
                        with contextlib.suppress(Exception):  # the cause is said anyway
                            await self._power(wl, runner, "stop")
                    raise StepFailed(message, {"trial": seen_so}) from exc
                raise
            from opstend.workloads import updates

            doc["pins"] = {**wl.pins, **await updates.pins(wl, runner)}
            doc["has_data"] = any(s.volumes for s in wl.services)
            doc["never_held_data"] = False  # its volumes are there, and its own
            doc["kept_volumes"] = []
            await kept.forget(self.write, self.store, wl.id)  # the record holds it all
            if wiring:
                await self.uses("done", wiring)
            failed = [t for t in doc["tests"] if not t["ok"]]
            if failed:
                doc["state"] = "failed"
            elif later:
                doc["state"] = "deploying"  # not watched until its own checks pass
                doc["tests"] = wl.tests
                doc = i18n.with_text(
                    doc,
                    "message",
                    tr("Started. Its first start takes long; its job shows how far it is."),
                )
            else:
                doc["state"] = "testing" if wl.environment == "sandbox" else "running"
            doc.pop("setup_open", None)
            if setup_open and not failed and not later:
                doc["setup_open"] = True
                doc = i18n.with_text(doc, "message", first_setup.hint())
            if stale and not failed and not later:
                doc = i18n.with_text(
                    doc,
                    "message",
                    tr(
                        "OpsTend on its virtual machine could not be brought up to date, so "
                        "update it under Updates: {reason}",
                        reason=stale,
                    ),
                )
            await self._save_workload(doc)
            if failed:
                await self._not_again_by_itself(doc, wl, runner)
                said = manager.checks_failed(failed)
                # "Could not resolve host" says little when the service has ended.
                if seen := await self._what_stopped(wl, runner):
                    from opstend.builder import trial as trials
                    from opstend.workloads.backup_ops import explain

                    said = joined([said, explain(seen)], " ")
                    raise StepFailed(said, {"trial": trials.attachment(seen)})
                raise RuntimeError(said)
            result: dict[str, Any] = {"later": True} if later else {}
            if grant and grant.new:
                seen = await host_ufw.shut(runner, wl)
                if seen:
                    result["summary"] = host_ufw.kept_text(name_of(self.store, host_id), wl, seen)
            return result
        if action == "workload.move":
            return await self._move(wl, doc, p)
        if action == "workload.power":
            if reason := _no_longer_waits(doc, p):
                return {SKIP: reason}
            if "fits" in p:
                await self._memory_fits(str(wl.host_id), p, "")
            await self._power(wl, runner, p["action"])
            doc["state"] = "stopped" if p["action"] == "stop" else "running"
            doc["keep_stopped"] = p["action"] == "stop"
            doc["cut_off"] = {}
            if p["action"] != "stop":
                # What runs is recorded first; then settings with `apply` are passed on, at
                # every start, as their help says. If that fails, the application still
                # runs (with the value it had), so it stays running and shows why.
                await self._save_workload(doc)
                try:
                    await apply_settings.apply_all(wl, runner, self.vault)
                except apply_settings.ApplyFailed as exc:
                    await self._save_workload(i18n.with_text(doc, "message", i18n.said(exc)))
                    raise
        elif action == "workload.test":
            doc["tests"] = await manager.smoke_tests(wl, runner, vault=self.vault)
        await self._save_workload(doc)
        return {}

    async def _memory_fits(self, host_id: str, p: dict[str, Any], native: str) -> None:
        host = Fleet(self.store).host_id(host_id)
        machine = self.linux.get(host)
        reserve = memory_restart.reserve_mb(self.store, host)
        await memory_restart.check(machine.runner if machine else None, p, reserve, native)

    def _ports_taken_on(self, wl: Any, host: Any, runner: Any) -> tuple[Any, Any]:
        """The host (and its runner) whose ports count for `wl`: for a machine behind its
        server that server, which passes them on."""
        from opstend.core.models import Host

        if not traits_of(wl.runtime).behind_server or not wl.guest:
            return host, runner
        node = self.store.get("node", str(wl.guest.get("server") or "")) or {}
        server = str(node.get("host_id") or "")
        doc = self.store.get("host", server)
        if doc is None or server not in self.linux:
            return host, runner
        return shown(self.store, Host.model_validate(doc)), self.linux[server].runner

    async def _taken_on_server(self, wl: Any, host_id: str, runner: Any) -> str | None:
        from opstend.core.models import Host
        from opstend.workloads import manager
        from opstend.workloads.models import Workload

        doc = self.store.get("host", host_id)
        if doc is None:
            return None
        server = shown(self.store, Host.model_validate(doc))
        others = [
            Workload.model_validate(x) for x in self.store.list("workload") if x["id"] != wl.id
        ]
        wl.host_ports = await manager.place_ports(wl, server, runner, others)
        return await manager.port_refusal(wl, server, runner, others)

    async def _remove(self, wl: Any, doc: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
        """Remove an application, with `purge` with its data: also where the machine made
        for it does not answer any more (#930), and the old copy a move left behind."""
        from opstend.workloads import comeback, manager, removal

        # Before anything goes: an application whose machine a sandbox entry names too
        # would lose its data and keep the machine.
        if wl.guest and wl.environment != Environment.SANDBOX and self.guests is not None:
            others = (await self.guests("shared", {"workload": wl.id})).get("shared")
            if others:
                raise Untouched(
                    tr(
                        "Remove {names} first: it uses the virtual machine of this "
                        "application too. Nothing was changed.",
                        names=", ".join(others),
                    )
                )
        purge = bool(p.get("purge"))
        moved = self.store.get("relocation", wl.id)
        found: dict[str, Any] = {}
        if purge and self.guests is not None and (wl.guest or moved):
            # Everything that could stand in the way, before the first deletion.
            found = await self.guests("removal", {"workload": wl.id})
        machine = bool(found.get("machine"))
        host_id = p.get("host") or wl.host_id
        here = self.linux.get(host_id) if host_id else None
        # An earlier job may already have taken the machine, and with it its host.
        taken = purge and traits_of(wl.runtime).own_machine and not wl.guest
        taken = taken and self.store.get("host", str(host_id)) is None
        if here is None and not machine and not taken:
            raise RuntimeError(tr("No managed Linux host for this workload"))
        if machine:  # nothing starts it again while it is taken apart
            doc.update(state="stopped", keep_stopped=True)
            await self._save_workload(doc)
        silent = machine and here is None
        killed: list[str] = []
        if here is not None:
            try:
                killed = await backend_for(wl).remove(wl, here.runner, purge)
            except Exception:
                if not machine:
                    raise
                silent = True  # its data goes with the machine
        notes: list[str] = [manager.killed_text(killed)] if killed else []
        shared_with: list[str] = []
        if wl.guest and self.guests is not None:
            done = await self.guests("unmake", {"workload": wl.id, "purge": purge})
            shared_with = done.get("shared") or []
            if done.get("starts"):
                notes.append(
                    tr(
                        "Its kept virtual machine still starts with its server: OpsTend could "
                        "not switch that off. Switch it off on the server."
                    )
                )
            # A sandbox only borrowed a shared machine; an application keeps its own
            # on record while it still stands.
            if purge and (not shared_with or wl.sandbox_of):
                doc["guest"] = None
        if shared_with:
            notes.append(
                tr(
                    "Its virtual machine was left as it is, because {names} uses it too.",
                    names=", ".join(shared_with),
                )
            )
        if silent and wl.state != "removed":  # a kept machine is switched off
            notes.append(
                tr(
                    "Nothing could be done inside its virtual machine, which did not answer. "
                    "Its data went with the machine and its disks."
                )
            )
        if found.get("old") and self.guests is not None:
            await self.guests("drop_old", {"workload": wl.id})
        elif not purge and moved and (record := removal.old_copy(self.store, wl)):
            notes.append(
                tr(
                    "The old copy from before the move is still kept on {host}.",
                    host=removal.where(self.store, record.from_host),
                )
            )
        note = {NOTE: joined(notes, " ")} if notes else {}
        doc["state"] = "removed"
        if wl.wiring and self.uses is not None:
            # Its keys are switched off at the services and their secrets deleted,
            # whether its data stays or not: a key is made again if it comes back.
            doc.update(await self.uses("unwire", {"workload": wl.id}))
        if purge and not p.get("backups", True):
            doc["has_data"] = False
            await self._save_workload(doc)
            await kept.forget(self.write, self.store, wl.id)
            await kept.keep_backups(self.write, self.store, doc)
            await comeback.release(self.write, wl.id)
            stay = tr("Its backups and passwords were left as they are.")
            return {NOTE: joined([note[NOTE], stay], " ") if NOTE in note else stay}
        if purge:
            doc.update(has_data=False, kept_volumes=[])
            # Its data includes its backups on your machines, wherever they are.
            await self._save_workload(doc)
            await kept.forget(self.write, self.store, wl.id)
            await kept.forget_backups(self.write, self.store, wl.id)
            await comeback.release(self.write, wl.id)  # nothing is left to hold
            done = await self._emptied(wl.id, await self.backup_ops().purge(wl))
            if NOTE in done and NOTE in note:
                done[NOTE] = joined([note[NOTE], done[NOTE]], " ")
            return {**note, **done}
        await self._save_workload(doc)
        await kept.remember(self.write, self.store, doc)  # since when
        await comeback.release(self.write, wl.id)
        return note

    async def _open_node_port(self, p: dict[str, Any]) -> dict[str, Any]:
        """Open a server's firewall for a node in one of its machines (`guest_door`);
        only where a person approved it. A policy opens nothing."""
        job = self.store.get("job", str(p.get("job"))) or {}
        if job.get("approved_by") in (None, "", "policy"):
            raise JobError(
                tr("A firewall is opened only where a person approves the job; nothing was.")
            )
        found = await self.guests("port", {"node": p["node"]})
        if found.get("state"):
            raise JobError(tr("The way to the node is still not through."))
        return {}

    async def _emptied(self, workload: str, done: dict[str, Any]) -> dict[str, Any]:
        """A removal with data is not done while machines that answer still hold backups of
        it: wait for them, for a while. What is left then is said, with who finishes it."""
        left = list(done.get("machines_later") or [])
        for _ in range(PURGE_WAIT_ROUNDS):
            states = [(self.store.get("node", n) or {}).get("state") for n in left]
            if "healthy" not in states:  # none left, or all of them are away
                break
            await asyncio.sleep(PURGE_WAIT_S)
            await self.backup_ops().finish_purges(workload)
            left = list((self.store.get(PURGE, workload) or {}).get("pending") or [])
        if "machines_later" not in done:
            return done
        done = {**done, "machines_later": left}
        if left:
            names = [str((self.store.get("node", n) or {}).get("name") or n) for n in left]
            done[NOTE] = tr(
                "Its backups on these machines are not deleted yet: {names}. OpsTend keeps "
                "trying and finishes this on its own.",
                names=", ".join(names),
            )
        return done

    async def _deploy_from_sandbox(
        self, workload: Any, runner: Runner, params: dict[str, Any]
    ) -> dict[str, Any]:
        """Release the sandbox's ports for production and put it back if starting fails."""
        from opstend.workloads.models import Environment, Workload, WorkloadState

        sandbox_id = str(params["from_sandbox"])
        doc = self.store.get("workload", sandbox_id)
        if not doc:
            raise RuntimeError(tr("The application no longer exists."))
        sandbox = Workload.model_validate(doc)
        # In a VM, the sandbox and the application each have a machine of their own.
        if (
            sandbox.environment != Environment.SANDBOX
            or (sandbox.sandbox_of or sandbox.id.removesuffix("-sbx")) != workload.id
            or (not traits_of(sandbox.runtime).own_machine and sandbox.host_id != workload.host_id)
        ):
            raise RuntimeError(tr("Only sandboxes can be taken into operation."))
        start = {k: v for k, v in params.items() if k != "from_sandbox"}
        if sandbox.state != WorkloadState.TESTING:
            return await self._workload("workload.deploy", start)
        theirs = runner
        if traits_of(sandbox.runtime).own_machine:
            machine = self.linux.get(str(sandbox.host_id))
            if machine is None:
                raise Untouched(
                    tr(
                        "The virtual machine of the sandbox is not connected right now, so the "
                        "sandbox cannot be stopped. Nothing was changed. Try again when it is "
                        "back."
                    )
                )
            theirs = machine.runner
        await self._power(sandbox, theirs, "stop")
        try:
            return await self._workload("workload.deploy", start)
        except Exception:
            # A failed check can leave the production containers running. Keep any
            # volumes and remove its containers before putting the sandbox back.
            await backend_for(workload).remove(workload, runner, False)
            await self._power(sandbox, theirs, "start")
            raise

    async def _first_start(
        self, wl: Any, doc: dict[str, Any], runner: Any, p: dict[str, Any], bind: str
    ) -> dict[str, Any]:
        """Wait for the first start of an application that was just deployed with
        `later` (see `opstend.workloads.first_start`), then run its checks. Safe to run
        again: a start that is done is seen at once.
        """
        from opstend.workloads import first_start, manager

        seen_by = first_start.watch(wl, self._adapters().get(wl.adapter or ""))
        if seen_by is None:
            raise RuntimeError(tr("This application has no first start to wait for."))
        if p.get("patience"):  # what the person approved
            seen_by = replace(seen_by, allowed=float(p["patience"]))
        job_id = p.get("job")

        async def say(text: Any, _share: float | None) -> None:
            if job_id and self.progress is not None:
                await self.progress(job_id, text)

        try:
            seconds = await first_start.follow(wl, runner, seen_by, say)
            doc["tests"] = await manager.smoke_tests(wl, runner, vault=self.vault)
            await manager.verify_ingress(wl, runner, bind)
            if all(t.get("ok") for t in doc["tests"]):
                await apply_settings.apply_all(wl, runner, self.vault)
        except Exception as exc:
            message = exc.args[0] if isinstance(exc, manager.IngressError) else i18n.said(exc, 500)
            doc = i18n.with_text({**doc, "state": "failed"}, "message", message)
            await self._save_workload(doc)
            raise
        failed = [t for t in doc["tests"] if not t["ok"]]
        was_unproven = bool(doc.get("unproven"))
        doc["state"] = "failed" if failed else "running"
        await self._save_workload(doc)
        if was_unproven and not failed:
            with contextlib.suppress(Exception):
                backend = backend_for(wl)
                await self._restart_policy(wl, runner, backend.units(wl), "always")
        if failed:
            raise RuntimeError(
                trn("{count} check failed", "{count} checks failed", count=len(failed))
            )
        return {"seconds": seconds}

    async def _repair_workload(self, svc: dict[str, Any]) -> dict[str, Any]:
        """Restart an application; deploy it again if containers are gone. Then check it."""
        redeployed = await self.repair(svc["workload_id"])
        # Judge the repaired application by new checks, not by the old failures.
        await self.write(
            {"op": "put", "kind": "service", "id": svc["id"], "data": {**svc, "checks": []}}
        )
        return {"redeployed": redeployed}

    async def repair(self, workload_id: str) -> bool:
        """Restart an application on its host, or deploy it again from its stored
        definition if containers are gone, then run its checks. Whether it was deployed
        again. Writes nothing to the cluster's data (also used while cut off, see island).
        """
        from opstend.workloads import comeback, manager
        from opstend.workloads.models import Workload

        doc = self.store.get("workload", workload_id)
        if doc is None:
            raise RuntimeError(tr("The application no longer exists."))
        if why := comeback.held_down(self.store, workload_id):
            raise RuntimeError(why)
        wl = Workload.model_validate(doc)
        manager.restore_checks(wl, self._adapters())
        return await self._start_app(wl)

    async def _power(self, wl: Any, runner: Any, what: str) -> None:
        """Start, stop or restart every container of an application: its outbound proxy
        and its entries as well. A stop holds through a restart of the machine: the
        containers lose the restart policy `always`, with which podman-restart.service
        would start them at boot (also after a stop by hand); a start gives it back.
        """

        from opstend.workloads import comeback
        from opstend.workloads.move import _address

        backend = backend_for(wl)
        names = backend.units(wl)
        if what != "stop" and (held := comeback.held(self.store, wl.id)):
            raise RuntimeError(held)
        if what != "stop" and comeback.half_written(self.store, wl.id):
            raise RuntimeError(comeback.half_said())
        if what == "stop":
            # One by one in reverse start order (several names in one `podman stop` stop
            # at once: the application after its database), each with the grace time a
            # backup gives.
            for name in reversed(names):
                await backend.stop(runner, [name], grace=30, timeout=90, check=True)
            await self._restart_policy(wl, runner, names, "no")
            return
        if wl.address:  # a cut-off move may have taken it; refused if another holds it
            await _address(runner, "add", wl.address)
        await self._restart_policy(wl, runner, names, "always")
        if what == "restart":
            await backend.restart(runner, names, wl.network_name)
        else:
            await backend.start_all(runner, names, wl.network_name)

    async def _not_again_by_itself(self, doc: dict[str, Any], wl: Any, runner: Any) -> None:
        """A first installation that failed stays up, so that its log can be read, but no
        restart of its machine starts it again: it counts as failed, and nothing relies on
        it. Deploying it again or starting it brings the restart policy back."""
        if not doc.get("unproven"):
            return
        backend = backend_for(wl)
        for name in backend.units(wl):
            # In place or not at all: making them again would take their logs away.
            with contextlib.suppress(Exception):
                await backend.set_restart_policy(runner, name, "no")

    async def _restart_policy(self, wl: Any, runner: Any, names: list[str], policy: str) -> None:
        """Podman 5.1 and later change it in place. Before (Ubuntu 24.04, Debian 12), or
        where the host's agent is older and refuses `podman update`, the containers are
        created again from the application's definition, with the same volumes: stopped
        ones only created, with `always` started."""

        from opstend.workloads.backups import data_is_gone, missing_data

        backend = backend_for(wl)
        for name in names:
            try:
                done = await backend.set_restart_policy(runner, name, policy) == 0
            except PermissionError:
                done = False
            if not done:
                # Made again for a start, it must find its data: an empty volume made in
                # its place would pass for it.
                if policy == "always" and (gone := await missing_data(wl, runner)):
                    raise RuntimeError(data_is_gone(gone))
                await self._recreate(
                    wl, runner, start=policy == "always", restart=policy, keep_secrets=True
                )
                return

    async def _recreate(
        self,
        wl: Any,
        runner: Any,
        start: bool = True,
        restart: str = "always",
        keep_secrets: bool = False,
    ) -> None:
        """Create an application's containers again from its stored definition.

        `keep_secrets`: only the restart policy changes, so the application's secrets that
        are on the host already stay as they are. A stop or start then never needs OpenBao,
        which may be down meanwhile.
        """
        from opstend.core.models import Host
        from opstend.workloads.models import Workload
        from opstend.workloads.plan import match_devices

        host = shown(self.store, Host.model_validate(self.store.get("host", wl.host_id)))
        devices, missing = match_devices(wl.devices, host.devices, wl.id)
        if missing:
            raise RuntimeError("; ".join(missing))
        peers = {x["id"]: Workload.model_validate(x) for x in self.store.list("workload")}
        dns = directory_resolver.container_dns(self.store, wl.host_id or "")
        backend = backend_for(wl, host)
        plan = backend.create_plan(wl, wl.bind(host.address), devices, peers, start, restart, dns)
        if keep_secrets:
            kept = []
            for cmd in plan:
                if cmd.stdin_secret and cmd.creates:
                    if await backend.secret_exists(runner, cmd.creates):
                        continue
                kept.append(cmd)
            plan = kept
        await backend.execute(plan, runner, self.vault, host_name=host.name)

    async def _names_blocked(self, runner: Any) -> str:
        """Why containers of a Proxmox host with its firewall on may not resolve names."""
        from opstend.workloads import container_dns
        from opstend.workloads.plan import OPSTEND

        try:
            res = await runner.run([OPSTEND, "container-dns-check"], check=False, timeout=200)
        except Exception:  # the failure at hand is said either way
            return ""
        for line in res.stdout.splitlines() if res.code == 0 else []:
            if line.startswith(container_dns.BLOCKED):
                return tr(
                    "The Proxmox firewall rule that lets containers resolve names could not "
                    "be written, so names may not resolve: {reason}",
                    reason=line.removeprefix(container_dns.BLOCKED),
                )
        return ""

    async def _start_app(self, wl: Any) -> bool:
        """Start an application again, or deploy it again where its containers are gone
        (its volumes stay). Then check it. Says whether it was deployed again."""
        from opstend.core.models import Host
        from opstend.workloads import manager
        from opstend.workloads.backends import publishes_on_host
        from opstend.workloads.backups import data_is_gone, missing_data

        if not wl.host_id or wl.host_id not in self.linux:
            raise RuntimeError(tr("No managed Linux host for this workload"))
        runner = self.linux[wl.host_id].runner
        backend = backend_for(wl)
        result = await backend.restart(runner, backend.units(wl), wl.network_name, check=False)
        redeployed = result.code != 0
        # The containers that are there start as they were made. Making them anew, and
        # passing settings on, takes a definition this version can read (#1068).
        unreadable = stored_adapters.refusal(self.store, wl.id)
        if redeployed:
            if unreadable:
                raise RuntimeError(unreadable)
            if gone := await missing_data(wl, runner):
                raise RuntimeError(data_is_gone(gone))
            await self._recreate(wl, runner)
        if not publishes_on_host(wl):  # a guest made again while stopped took them along
            host = shown(self.store, Host.model_validate(self.store.get("host", wl.host_id)))
            await manager.forward_ports(wl, runner, wl.bind(host.address))
        failed = [t for t in await manager.smoke_tests(wl, runner, vault=self.vault) if not t["ok"]]
        if failed:
            raise RuntimeError(manager.checks_failed(failed))
        if unreadable:
            log.warning("%s: settings are not passed on again: %s", wl.id, unreadable)
        else:
            await apply_settings.apply_all(wl, runner, self.vault)
        return redeployed

    def _side(self, host_id: str) -> tuple[Any, Any]:
        """A host that runs OpsTend itself: where data can be copied from and to."""
        from opstend.core.models import Host
        from opstend.workloads.move import Side

        node = next((n for n in self.store.list("node") if n.get("host_id") == host_id), None)
        if node is None or host_id not in self.linux:
            raise RuntimeError(
                tr("This needs hosts that run OpsTend themselves (add them as hosts).")
            )
        host = shown(self.store, Host.model_validate(self.store.get("host", host_id)))
        dns = tuple(directory_resolver.container_dns(self.store, host_id))
        return Side(host_id, node["id"], host.address, self.linux[host_id].runner, dns), host

    def backup_ops(self, job_id: str | None = None) -> Any:
        """The careful operations on applications; `job_id` names the job they tell how far
        a long step is."""
        from opstend.workloads import manager
        from opstend.workloads.update_ops import UpdateOps

        async def say(text: Any, _share: float | None) -> None:
            if job_id and self.progress is not None:
                await self.progress(job_id, text)

        ops = UpdateOps(
            store=self.store,
            write=self.write,
            vault=self.vault,
            pull=self.pull,
            side=self._side,
            restore_checks=lambda w: manager.restore_checks(w, self._adapters()),
            adapters=self._adapters,
            say=say,
            secret_access=self.secret_access,
        )
        ops.built = self.images
        ops.guests = self.guests
        ops.client_address = self.client_address
        ops.audit = self.audit
        ops.policy = self._restart_policy
        return ops

    def storage_nodes(self) -> dict[str, Any]:
        """Every machine of yours that may copy to storage outside the fleet (node id ->
        its runner, or None when it cannot be reached right now)."""
        nodes: dict[str, Any] = {}
        for doc in self.store.list("node"):
            if not outside.may_copy(Node.model_validate(doc)):
                continue
            host = str(doc.get("host_id") or "")
            healthy = doc.get("state") == NodeState.HEALTHY
            nodes[doc["id"]] = self.linux[host].runner if healthy and host in self.linux else None
        return nodes

    async def _check_storage(self, p: dict[str, Any]) -> dict[str, Any]:
        """Test a storage location from every machine that may copy to it."""
        loc = _location(self.store, p)
        nodes = self.storage_nodes()
        if not nodes:
            raise RuntimeError(tr("None of your machines may copy to storage outside the fleet."))
        found = await self.backup_ops(p.get("job")).check_location(loc.id, nodes)
        return {"ok": found["ok"], "reachable_from": len(found["reachable_from"])}

    async def _start_new(self, p: dict[str, Any]) -> dict[str, Any]:
        """A new folder for a damaged storage, and OpsTend's own copy there at once."""
        nodes = self.storage_nodes()
        if not nodes:
            raise RuntimeError(tr("None of your machines may copy to storage outside the fleet."))
        ops = self.backup_ops(p.get("job"))
        done = await superseded.start_new(
            store=self.store,
            vault=ops.vault,
            write=self.write,
            ops=ops,
            nodes=nodes,
            location_id=str(p["location"]),
            now=utcnow(),
        )
        notes = []
        if not self.store.meta(state_copies.LATEST):
            notes.append(tr("OpsTend makes no copy of its own state yet: set up a recovery code."))
        else:
            try:
                await ops.send_state(done["id"], ops.reaching(ops.location(done["id"])))
                notes.append(tr("OpsTend's own state is already copied there."))
            except RuntimeError as exc:
                notes.append(
                    tr(
                        "OpsTend's own state is not there yet, it is tried again: {error}",
                        error=said(exc),
                    )
                )
        old = ops.location(str(p["location"]))
        if inside := superseded.within(self.store, old):
            notes.append(
                tr(
                    "The new folder {name} lies inside the old one. Do not delete the whole "
                    "old folder at the provider, or the new copies are gone too.",
                    name=", ".join(inside),
                )
            )
        return {**done, NOTE: joined(notes, " ")}

    async def _send_state(self, p: dict[str, Any]) -> dict[str, Any]:
        loc = _location(self.store, p)
        ops = self.backup_ops(p.get("job"))
        return await ops.send_state(loc.id, ops.reaching(loc))

    async def _backup(self, action: str, p: dict[str, Any]) -> dict[str, Any]:
        ops = self.backup_ops(p["job"]) if p.get("job") else self.backup_ops()
        done = await self._backup_step(ops, action, p)
        if said := getattr(ops, "aside_said", None):  # where one looks first: the job itself
            return {**done, NOTE: joined([done.get(NOTE, ""), *said], " ")}
        return done

    async def _backup_step(self, ops: Any, action: str, p: dict[str, Any]) -> dict[str, Any]:
        from opstend.workloads import configure

        if action == "workload.verify_backup":
            # Before the check below: a backup removed while the test waited is no error.
            return dict(
                await ops.restore_test(p["workload"], p["backup"], bool(p.get("scheduled")))
            )
        if action == "workload.delete_aside":
            return dict(await ops.delete_aside(p["workload"], p["aside"]))
        if action == "workload.put_back_aside":
            job, progress = str(p.get("job") or ""), self.progress
            heard = {"said": partial(progress, job)} if job and progress is not None else {}
            kept_too = bool(p.get("keep_old"))
            return dict(await ops.put_back(p["workload"], p["aside"], keep_old=kept_too, **heard))
        if action == "workload.delete_set_aside":
            return dict(await ops.delete_set_aside(p["workload"], p["node"], p["aside"]))
        if action == "workload.disk_checked":
            return dict(await ops.disk_checked(p["workload"], p["node"]))
        if p.get("backup") and ops.record(p["backup"]).workload_id != p["workload"]:
            raise RuntimeError(tr("This backup belongs to another application."))
        if action == "workload.update":
            # Looked up before: the checks of an offer are let go once it is taken over.
            seen = candidates.installed_findings(self.store, p)
            found_in_images = {"image_findings": seen} if seen else {}
        if action == "workload.update" and p.get("adapter"):
            from opstend.workloads.reviews import adapt
            from opstend.workloads.update_ops import NotAsTried

            # A version Zorec adapted, approved by the policy only with its passed review.
            found = adapt.found_for(self.store, p) or adapter_of(self.store, p["workload"])
            try:
                done = dict(
                    await ops.update_adapter(
                        p["workload"], found, p["adapter"], p.get("images") or {},
                        untried=_untried(p), define_only=bool(p.get("failed")),
                        tried=p.get("tried"), basis=str(p.get("basis") or ""),
                        **_without_trial(p),
                    )
                )  # fmt: skip
                return done | found_in_images
            except NotAsTried as exc:
                raise Untouched(i18n.said(exc), {"not_as_tried": True}) from exc
        if action == "workload.update":
            done = await ops.update(
                p["workload"], p["images"], untried=_untried(p), **_without_trial(p)
            )
            return dict(done) | found_in_images
        if action == "workload.recover":
            return dict(await ops.recover_elsewhere(p["workload"], p["backup"], p["host"]))
        if action == "workload.run_action":
            spec = control_action(self.store, p)
            output = await ops.run_command(p["workload"], spec["command"], spec["service"])
            return {"output": output}
        if action == "workload.configure":
            own_secrets(self.store, p["workload"], p["secrets"])
            current = (ops.failed if p.get("failed") else ops.running)(p["workload"])
            adapter = running_adapter(self.store, current.id)
            settings, secret_ids = await subscribed.seal_waiting(
                self.vault, ops.write, current, adapter, p
            )
            target = configure.reconfigured(
                current, adapter, settings, secret_ids, p.get("subscriptions"), p.get("memory")
            )
            if p.get("ports"):
                target = await self._repointed(ops, current, target, p["ports"])
                # A failed one is not started here: the step after this one deploys it.
                if not (p["settings"] or p["secrets"] or p.get("subscriptions")
                        or p.get("memory") or p.get("removed") or p.get("failed")):  # fmt: skip
                    return dict(await ops.repoint(current, target))
            if p.get("failed"):
                await self._save_workload(target.model_dump(mode="json"))
                return {}
            room: dict[str, Any] = {}
            if p.get("no_room"):
                room["skip"] = tr("There is no room to try it beside the running application.")
            if suspect := sizing.suspected(current, target):
                room["suspect"] = suspect
            if sizing.lowers(current, target):
                side, _ = ops.side(current.host_id or "")
                used = await sizing.used_now(side.runner, current)
                suggested = {s.name: s.memory_mb for s in adapter.services}
                room["lowers"] = True
                room["unshown"] = sizing.unshown(current, target, suggested, used)
            done = dict(await ops.configure(current, target, untried=_untried(p), **room))
            if note := sizing.said(current, target, done.get("note") or ""):
                done["note"] = note
            return done
        if action == "workload.egress":
            from opstend.workloads.backends.podman import PodmanBackend
            from opstend.workloads.models import NetworkPolicy

            current = ops.running(p["workload"])
            network = NetworkPolicy.model_validate(p["network"])
            target = current.model_copy(deep=True, update={"network": network})
            backend = backend_for(current)
            if current.through_proxy() and isinstance(backend, PodmanBackend):
                side, _ = ops.side(current.host_id or "")
                try:
                    await backend.replace_egress_proxy(side.runner, target, self.vault)
                except Exception:
                    await backend.replace_egress_proxy(side.runner, current, self.vault)
                    raise
                await self._save_workload(target.model_dump(mode="json"))
                return {}
            return dict(await ops.configure(current, target, way_out=network, untried=_untried(p)))
        if action == "workload.rewire":
            return await self._rewire(ops, p)
        if action == "workload.backup":
            from opstend.workloads.backups import stood_said

            if p.get("kind") == "scheduled" and (short := await ops.still_no_room(p["workload"])):
                return {SKIP: short}  # told when it first failed
            record = await ops.backup(p["workload"], p.get("kind") or "manual")
            return {
                **({NOTE: stood} if (stood := stood_said(record)) else {}),
                "backup": record.id,
                "bytes": record.bytes,
                "downtime_s": record.downtime_s,
                **ops.kept_here(record),
                **({NOTE: record.room_note} if record.room_note else {}),
            }
        if action == "workload.restore":
            if p.get("fetched"):  # its machine lost it: the copy brought back from outside
                p = {**p, "backup": ops.fetched_of(p["backup"])}
            job, progress = str(p.get("job") or ""), self.progress
            told = {"said": partial(progress, job)} if job and progress is not None else {}
            how = {"unsaved": bool(p.get("unsaved")), "keep_old": bool(p.get("keep_old"))}
            if self.carry is None:
                return await ops.restore(p["backup"], **how, **told)
            return dict(
                await self.carry(
                    str(p.get("job") or ""),
                    ops.record(p["backup"]),
                    p.get("newer") or "all",
                    partial(ops.restore, p["backup"], **how, **told),
                    gone=partial(ops.data_gone, ops.record(p["backup"]).workload_id),
                )
            )
        if action == "workload.offsite_push":
            location_id = _location(self.store, p).id
            if p.get("state_only"):
                return dict(await ops.push_outside(p["backup"], location_id, state_only=True))
            job, progress = str(p.get("job") or ""), self.progress
            told = {"said": partial(progress, job)} if job and progress is not None else {}
            return dict(await ops.push_outside(p["backup"], location_id, **told))
        if action == "workload.offsite_verify":
            checked = await ops.verify_outside(
                p["backup"],
                _location(self.store, p).id,
                thorough=bool(p.get("thorough")),
                state_only=bool(p.get("state_only")),
            )
            if place := checked.pop("damaged_place", None):
                checked[NOTE] = tr(
                    "This copy was read back whole and is sound, although the storage in "
                    "{place} is damaged.",
                    place=place,
                )
            return checked
        if action == "workload.offsite_fetch":
            where = _location(self.store, p).id
            return dict(await ops.fetch_outside(p["workload"], p["snapshot"], p["node"], where))
        await ops.delete(p["backup"])
        return {}

    async def _reshape(
        self,
        old: dict[str, Any],
        new: dict[str, Any],
        back: dict[str, Any],
        host_id: str,
        p: dict[str, Any],
    ) -> None:
        """Set `new` up in place of what runs, with the same data: `back` where that fails,
        and by the mark where the leader is gone (`comeback`)."""
        from opstend.workloads import comeback
        from opstend.workloads.models import Workload

        ident = str(new["id"])
        stopped = old.get("state") == "stopped"
        running = self.linux[host_id].runner

        # Asked before anything is taken away: with "no" the application stays as it is.
        if old.get("has_data") and old.get("host_id") == host_id:
            from opstend.workloads.backups import data_is_gone, missing_data

            if gone := await missing_data(Workload.model_validate(old), running):
                raise RuntimeError(data_is_gone(gone))

        # Closing off has no way back to the open state: whether it was stopped at all.
        closing = back is new
        if closing and comeback.half_written(self.store, ident):
            # Its data may be half changed: made again without being started, and the
            # mark of the cut-off job stays. Access is what goes away.
            await self._save_workload(new)
            await self.backup_ops(p.get("job"))._create_stopped(
                Workload.model_validate(old), Workload.model_validate(new)
            )
            return
        # While it still runs: what cannot be downloaded changes nothing. (Closing off
        # must not wait for a registry.)
        wanted = Workload.model_validate(new)
        if not closing and known(wanted.runtime):
            try:
                await backend_for(wanted).fetch_ahead(running, wanted)
            except Exception as exc:
                raise Untouched(
                    tr(
                        "The image could not be loaded, so nothing was changed and the application "
                        "stays as it is: {error}",
                        error=i18n.said(exc, 300),
                    )
                ) from exc
        down = stopped

        async def set_up(target: dict[str, Any], instead_of: dict[str, Any]) -> None:
            nonlocal down
            replaced = Workload.model_validate(instead_of)
            await self._save_workload({**target, "state": "deploying"})
            if stopped:
                ops = self.backup_ops(p.get("job"))
                await ops._create_stopped(replaced, Workload.model_validate(target))
                await self._save_workload({**target, "state": "stopped"})
                return
            backend = backend_for(replaced)
            await backend.remove(replaced, running, False)
            if closing:
                if await backend.states(running, backend.units(replaced), strict=True):
                    raise RuntimeError(tr("The application did not stop."))
                down = True
            start = {"workload": ident, "host": host_id}
            await self._workload(
                "workload.deploy", start | {k: p[k] for k in ("job", "opens") if k in p}
            )

        await comeback.keep_left(self.write, self.store, ident)
        await comeback.put(
            self.write,
            comeback.Mark(
                id=ident,
                key=inflight.key(),
                host_id=host_id,
                before=back,
                after=new,
                was_running=not stopped,
                has_data=False,
            ),
        )
        try:
            await set_up(new, old)
        except BaseException as exc:
            if not isinstance(exc, Exception) and not inflight.ended():
                raise  # the service stops: the mark brings it back
            if closing:
                message = (
                    tr("It is closed off and does not run: {error}", error=i18n.said(exc, 300))
                    if down
                    else tr(
                        "Closing it off failed, and it may still be reachable: {error}",
                        error=i18n.said(exc, 300),
                    )
                )
                said = Workload.model_validate({**(new if down else old), "state": "failed"})
                said.message = message
                said.remember_texts("message")
                await self._save_workload(said.model_dump(mode="json"))
            else:
                try:
                    await inflight.to_the_end(set_up(back, new))
                except Exception:
                    await comeback.left_to_a_person(self.write, self.store, ident)
                    log.warning("could not bring %s back", ident, exc_info=True)
                    if not isinstance(exc, Exception):
                        raise exc from None
                    raise await self._not_taken_back(back, running, exc) from exc
            await comeback.clear(self.write, ident)
            if closing or not isinstance(exc, Exception):
                raise
            # Set up again as it was, and its checks passed (or it is stopped, as before).
            raise TookBack(
                tr(
                    "The change failed, and {name} is as before: {error}",
                    name=str(back.get("name") or ident),
                    error=i18n.said(exc, 600),
                ),
                getattr(exc, "output", None),
            ) from exc
        await comeback.clear(self.write, ident)

    async def _not_taken_back(
        self, back: dict[str, Any], runner: Any, exc: Exception
    ) -> RuntimeError:
        """What a person reads where a change failed and going back did too: first whether
        the application runs. It is stored with the application as well."""
        from opstend.workloads.models import Workload

        w = Workload.model_validate(back)
        try:
            backend = backend_for(w)
            found = await backend.states(runner, backend.units(w), strict=True)
            down = [n for n in backend.units(w) if not (n in found and found[n].running)]
        except Exception as inner:
            log.warning("whether %s runs is not known: %s", w.id, inner)
            down = [w.name]
        template = (
            tr(
                "{name} is not running now ({names}). Its definition and network rules are as "
                "before the change. Start it on its page; its log says why if it does not come "
                "up. The change failed because: {error}",
                name=w.name,
                names=", ".join(down),
                error=i18n.said(exc, 600),
            )
            if down
            else tr(
                "The change failed, and going back did too. {name} runs; check its network "
                "rules. The change failed because: {error}",
                name=w.name,
                error=i18n.said(exc, 600),
            )
        )
        doc = self.store.get("workload", w.id) or back
        state = "failed" if down else doc.get("state")
        await self._save_workload(i18n.with_text({**doc, "state": state}, "message", template))
        return _failed_like(exc, template)

    async def _repointed(
        self, ops: Any, current: Any, target: Any, wanted: dict[str, int | None]
    ) -> Any:
        """`target` on the chosen ports, when the host holds none of them for another."""
        from opstend.core.models import Host
        from opstend.workloads import manager
        from opstend.workloads.models import Workload
        from opstend.workloads.plan import port_conflicts

        target = porting.chosen(target, porting.merged(current, wanted))
        side, _ = ops.side(current.host_id or "")
        host = Host.model_validate(self.store.get("host", current.host_id or ""))
        others = [
            Workload.model_validate(x) for x in self.store.list("workload") if x["id"] != current.id
        ]
        target.host_ports = await manager.place_ports(target, host, side.runner, others)
        clone_address.follow(target, host.address, clone_address.told(current, host.address))
        held = await manager.held_by_others(current, host, side.runner, others)
        if reasons := port_conflicts(target, host, others, held):
            raise RuntimeError(
                manager.not_there(target, host, reasons, others, {host.id: held or []})
            )
        return target

    async def _rewire(self, ops: Any, p: dict[str, Any]) -> dict[str, Any]:
        """Give an application the services it uses as they are now (new address, new
        authority, a service installed since, new keys), on the careful path of every
        change of an application: tried on a copy of its data, then switched, or back."""
        from opstend.workloads.models import Workload

        if self.uses is None:
            raise RuntimeError(tr("This system cannot connect applications to services."))
        if p.get("after_port"):
            try:
                return await self._rewire(ops, {**p, "after_port": ""})
            except Exception as exc:  # the new port stays; reconciling proposes this again
                name = _name(self.store, "workload", p["workload"])
                return {
                    "note": tr(
                        "{name} could not be connected again: {reason}. OpsTend proposes it again.",
                        name=name,
                        reason=i18n.said(exc, 300),
                    )
                }
        current = ops.running(p["workload"])
        made = await self.uses(
            "wire", {"workload": current.id, "rotate": bool(p.get("rotate")), "plan": True}
        )
        target = Workload.model_validate({**current.model_dump(mode="json"), **made["fields"]})
        try:
            result = dict(await ops.configure(current, target, untried=_untried(p)))
        except Exception:
            await self.uses("undo", made)
            raise
        await self.uses("done", made)
        return {**result, "connected": len(target.wiring)}

    async def _what_stopped(self, wl: Any, runner: Any) -> Any:
        """After a start that failed: the containers that stopped or restarted, with the
        last lines of their logs (secrets hidden), or None when all of them run."""
        from opstend.builder import trial as trials

        try:
            hidden = [
                await asyncio.to_thread(self.vault.reveal, sid) for sid in set(wl.secrets.values())
            ]
            seen = await trials.failed(wl, runner, hidden, "")
        except Exception:  # only an addition to the reason
            return None
        if not seen.failing:
            return None
        codes = {c["service"]: c["exit"] for c in seen.containers}
        ended = [
            tr("{name} (exit code {code})", name=name, code=codes[name])
            if codes.get(name)
            else name
            for name in seen.failing
        ]
        seen.error = tr("Not stable: {containers} stopped or restarted.", containers=joined(ended))
        return seen

    async def _move(self, wl: Any, doc: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
        from opstend.workloads import comeback
        from opstend.workloads import move as moving
        from opstend.workloads.models import Workload
        from opstend.workloads.plan import match_devices

        if held := comeback.held(self.store, wl.id):
            raise RuntimeError(held)

        source, _ = self._side(wl.host_id)
        target, target_host = self._side(p["host"])
        moved = Workload.model_validate(
            {
                **doc,
                "tests": wl.tests,
                "host_id": target.host_id,
                "address": p.get("address") or None,
            }
        )
        devices, missing = match_devices(moved.devices, target_host.devices, moved.id)
        if missing:
            raise RuntimeError("; ".join(missing))
        peers = {x["id"]: Workload.model_validate(x) for x in self.store.list("workload")}
        from opstend.workloads import manager

        others = [x for x in peers.values() if x.id != wl.id]
        moved.host_ports = await manager.place_ports(moved, target_host, target.runner, others)
        stood = self.store.get("host", wl.host_id)
        if stood:
            before = clone_address.told(wl, Host.model_validate(stood).address)
            clone_address.follow(moved, target_host.address, before)
        if refusal := await manager.port_refusal(moved, target_host, target.runner, others):
            raise RuntimeError(refusal)  # nothing is copied yet
        await requirements.verify(moved, target_host, target.runner)  # nor is this
        before = doc["state"]
        if self.images is not None:  # images built from source come along first
            await self.images.ensure_workload(moved, target.host_id)

        async def reached(phase: str) -> None:
            await comeback.put(
                self.write,
                comeback.Mark(
                    id=wl.id,
                    key=inflight.key(),
                    host_id=source.host_id,
                    other=target.host_id,
                    # "ran": the copy is about to start; nothing is proven yet.
                    phase=comeback.Phase.DOWN if phase == "ran" else comeback.Phase(phase),
                    ran=phase == "ran",
                    before={**doc, "state": before},
                    after=moved.model_dump(mode="json"),
                    was_running=before != "stopped",
                ),
            )

        # A copy an earlier cut-off move left elsewhere stays known.
        await comeback.keep_left(self.write, self.store, wl.id)
        # The mark first: a new leader never finds the state without it.
        copy_left: list[bool] = []
        await reached("down")
        await self._save_workload({**doc, "state": "moving"})
        try:
            stats = await moving.move(
                wl, moved, source, target, devices, peers, self.vault, self.pull,
                reached=reached, policy=self._restart_policy,
                left=lambda: copy_left.append(True),
            )  # fmt: skip
        except (Exception, asyncio.CancelledError) as exc:
            if not isinstance(exc, Exception) and not inflight.ended():
                raise  # the service stops: the mark says what is left to do
            if isinstance(exc, moving.StillThere):
                raise  # the mark brings the old one back once the copy is gone
            failed = Workload.model_validate({**doc, "state": before})
            if isinstance(exc, asyncio.CancelledError) or inflight.ended():
                why = tr("Ended before the move was finished.")
            else:
                why = exc.args[0] if exc.args and isinstance(exc.args[0], str) else i18n.said(exc)
            if copy_left:
                later = tr(
                    "What was already copied to {host} is removed as soon as that computer "
                    "answers again.",
                    host=name_of(self.store, target.host_id),
                )
                why = joined([why, later], " ")
            failed.message = why
            failed.remember_texts("message")
            await self._save_workload(failed.model_dump(mode="json"))
            if copy_left and (found := self.store.get(comeback.KIND, wl.id)):
                # The mark stays: the leader removes the copy when its host is back.
                mark = comeback.Mark.model_validate(found | {"cleanup": True})
                await comeback.put(self.write, mark)
            else:
                await comeback.clear(self.write, wl.id)
            raise
        moved.message = (
            tr(
                "Moved. Stopping took {stop} s; {restart} s later it passed its checks on the new host.",
                stop=stats["stop_s"],
                restart=stats["restart_s"],
            )
            if "restart_s" in stats
            else tr("Moved while stopped.")
        )
        moved.remember_texts("message")
        await self._save_workload({**moved.model_dump(mode="json"), "state": before})
        await comeback.clear(self.write, wl.id)
        return stats

    voters: Callable[[], list[str]] = staticmethod(lambda: [])  # set by the runtime

    async def _reboot(self, p: dict[str, Any]) -> dict[str, Any]:
        # A Proxmox server OpsTend runs on is one machine under two identifiers.
        host_id = Fleet(self.store).host_id(p["host"])
        under_way = hostpower.under_way(self.store, host_id, p["job"])
        if under_way is not None:  # a new leader carries the job on: wait, do not ask
            return under_way
        hostpower.check_quorum(self.store, host_id, self.voters())
        if pve_id := await self._restart_through(p["host"], host_id):
            pve, node = self._pve_node(pve_id)

            async def uptime() -> str:
                return str((await pve.get(f"/nodes/{node}/status")).get("uptime", ""))

            async def command() -> Any:
                return await pve.post(f"/nodes/{node}/status", command="reboot")

            return await hostpower.start(
                self.store, self.write, host_id, p["job"], uptime, command, pve=pve_id
            )
        machine = self.linux[host_id]
        facts = await machine.detect()
        argv = hostpower.reboot_command(facts.init, bool(p.get("anyway")))

        async def restart() -> None:
            try:
                await machine.runner.run(argv, timeout=60)
            except CommandError as exc:
                if "inhibit" not in exc.stderr.lower():
                    raise
                raise packages.Busy({"holder": await hostpower.holders(machine.runner)}) from exc

        try:
            with inflight.anyway(bool(p.get("anyway"))):
                return await hostpower.start(
                    self.store,
                    self.write,
                    host_id,
                    p["job"],
                    lambda: hostpower.boot_id(machine.runner),
                    restart,
                )
        except packages.Busy as exc:  # said on the step, so that a person can insist
            said = packages.busy_note(exc.found, computers.window_zone(self.store))
            raise Untouched(said, {"refused_by_computer": True}) from exc

    async def _restart_through(self, asked: str, host_id: str) -> str:
        """The Proxmox node to send the restart to; "" where OpsTend there restarts its
        computer, which refuses while packages are worked on."""
        doc = self.store.get("host", asked) or {}
        if doc.get("platform") != "proxmox":
            return ""
        if host_id != asked and host_id in self.linux and hostpower.answers(self.store, host_id):
            try:
                await self.linux[host_id].detect()
                return ""
            except Exception:  # it does not answer just now: Proxmox does it
                log.info("no answer from %s, restarting it through Proxmox", one_line(host_id))
        return asked

    def _pve_node(self, host_id: str) -> tuple[Any, str]:
        prefix, _, node = host_id.rpartition(":node:")
        adapter = self.compute.get(f"{prefix}:")
        if adapter is None or not node:
            raise RuntimeError(tr("This machine is not reached through a Proxmox connection."))
        return adapter, node

    def _node_healthy(self, host_id: str, since: float) -> bool:
        """Its node, if any, is healthy and has reported since the reboot began."""
        fleet = Fleet(self.store)
        nodes = [
            n for n in self.store.list("node") if fleet.host_id(str(n.get("host_id"))) == host_id
        ]
        return all(
            n.get("state") == "healthy" and hostpower.seconds(n.get("last_seen")) > since
            for n in nodes
        )

    async def _back(
        self, p: dict[str, Any], result: dict[str, Any], last: list[str] | None = None
    ) -> bool:
        """Wait for a restarted machine, until the time counted from when it was restarted:
        a leader that carries the job on waits for what is left of it."""
        host_id = Fleet(self.store).host_id(p["host"])
        since = float((self.store.get(hostpower.KIND, host_id) or {}).get("at", 0))
        left = self.reboot_patience
        if since:
            left = max(since + self.reboot_patience - time.time(), 0.0)
        healthy = lambda: self._node_healthy(host_id, since)  # noqa: E731
        if pve_id := result.get("pve"):
            pve, node = self._pve_node(pve_id)
            before = float(result["before"] or 0)

            async def now() -> str | None:
                up = float((await pve.get(f"/nodes/{node}/status")).get("uptime", 0))
                return "rebooted" if up < before else None

            return await hostpower.wait_until_back(now, "", healthy, left, last=last)
        runner = self.linux[host_id].runner
        return await hostpower.wait_until_back(
            lambda: hostpower.boot_id(runner), result["before"], healthy, left, last=last
        )

    async def _restarted(self, p: dict[str, Any], result: dict[str, Any]) -> bool:
        """`_back` for a restart that is a job of its own: it says on the job what it waits
        for and until when, and why it is not done."""
        host_id = Fleet(self.store).host_id(p["host"])
        record = self.store.get(hostpower.KIND, host_id) or {}
        at = float(record.get("at") or time.time()) + self.reboot_patience
        until = datetime.fromtimestamp(at, computers.window_zone(self.store)).strftime("%H:%M")
        name = name_of(self.store, host_id)
        if record.get("job") and self.progress is not None:
            await self.progress(record["job"], hostpower.waiting_note(name, until))
        last: list[str] = []
        if await self._back(p, result, last):
            return True
        raise Explained(hostpower.missed_note(last[-1], name, until))

    reboot_patience = hostpower.PATIENCE
    vote_patience = 180.0  # how long a controller may take to hand over its vote
    poll = 1.0
    consensus: Any = None  # set by the runtime: the node's Raft (who stored what)

    async def verify(self, action: str, p: dict[str, Any], result: dict[str, Any]) -> bool:
        if action == "host.reboot":
            return await self._restarted(p, result)
        if action == memory_guard.ACTION:
            what = "early" if p.get("early") else "ours"
            return await memory_guard.is_on(self.linux[p["host"]].runner, what) == bool(p["on"])
        if action.startswith("secrets."):
            return bool(await self.secrets("verify:" + action, p))
        if action in ENTRY_ACTIONS:
            return bool(await self.entry("verify", action, p, result))
        if action.startswith("model_service."):
            return bool(await self.model_service("verify:" + action, p))
        if action.startswith("vulnerability_data."):
            return bool(await self.vulnerability("verify:" + action, p))
        if action in ("router.block", "router.unblock"):
            blocks = await self.router(p["host"])._blocks()
            there = any(b.source == p["source"] and b.target == p["target"] for b in blocks)
            return there == (action == "router.block")
        if action == "workload.close":
            doc = self.store.get("workload", p["workload"]) or {}
            return closeoff.is_closed(doc) and doc.get("state") in ("running", "testing")
        if action == "workload.egress":
            doc = self.store.get("workload", p["workload"]) or {}
            return doc.get("network") == p["network"] and doc.get("state") == "running"
        if action == "workload.first_start":
            doc = self.store.get("workload", p["workload"]) or {}
            return doc.get("state") == "running" and all(
                t.get("ok") for t in doc.get("tests") or []
            )
        if action == "opstend.self_update":
            node = self.store.get("node", p["node"]) or {}
            return self._has_version(node, p["version"])
        if action == "guest.power":
            guest, adapter = self._guest(p["guest"])
            state = getattr(adapter, "state", None)
            if state is None:
                return True
            want = {
                "start": "running",
                "resume": "running",
                "reboot": "running",
                "stop": "stopped",
                "shutdown": "stopped",
                "suspend": "paused",
            }[p["action"]]
            return str(await state(guest)) == want
        return True

    reversible = frozenset(
        {"adapter.build", "vpn.access", "network.port_profile", "workload.close", "secrets.move",
         "secrets.initialize",
         "router.block", "router.unblock", "model_service.connect", "model_service.forget",
         "model_service.prepare", "model_service.switch",
         "vulnerability_data.connect", "vulnerability_data.https", "vulnerability_data.use",
         "host.update_snapshot", "host.patch", "host.update_vote", "host.update_apps_stop",
         "host.memory_guard",
         *ENTRY_REVERSIBLE}
    )  # fmt: skip

    async def undo(self, action: str, p: dict[str, Any], result: dict[str, Any]) -> None:
        if action == "host.memory_guard":
            if type(p.get("ceiling_mb")) is int:  # the order stays, only the ceiling goes back
                was = result.get("ceiling_was", -1)
                await self._memory_guard(p["host"], True, chosen_mb=was)
                return
            await self._memory_guard(p["host"], not p["on"], bool(p.get("early")), _levels(p))
            return
        if action in ("host.update_snapshot", "host.patch"):
            # Both go back to the snapshot of their job, once; without one the update stays.
            await self.host_updates().go_back(p["host"], result.get("job"))
            return
        if action == "host.update_apps_stop":  # after going back, or if nothing changed
            await self.host_updates().start_apps({**p, "job": result.get("job")})
            return
        if action == "host.update_vote":
            await self.host_updates().give_back({**p, "job": result.get("job")}, wait=False)
            return
        if action in ("model_service.connect", "model_service.forget") and "before" in result:
            await self.model_service("undo:" + action, result)
            return
        if action in ("model_service.prepare", "model_service.switch"):
            await self.model_service("undo:" + action, {**p, **result})
            return
        if (
            action in ("vulnerability_data.use", "vulnerability_data.https",
                       "vulnerability_data.connect")
            and VULNERABILITY_UNDO[action] in result
        ):  # fmt: skip
            await self.vulnerability("undo:" + action, result)
            return
        if action == "secrets.move":
            # The way back of moving an updated fleet's secrets: as they were before.
            await self.secrets("secrets.move", {"to": "builtin"})
            return
        if action == "secrets.initialize":
            await self.secrets("undo:secrets.initialize", result)
            return
        if action in (
            "entry.image", "publication.publish", "publication.withdraw", "publication.remove",
            "publication.sign_in", "publication.access", "publication.paths",
            "publication.target_certificate",
        ):  # fmt: skip
            await self.entry("undo", action, p, result)
            return
        if action in ("router.block", "router.unblock") and "before" in result:
            from opstend.network.router import Block

            await self.router(p["host"]).set_blocks(
                [Block.model_validate(b) for b in result["before"]]
            )
            await self._router_rules(p["host"])
            return
        if action == "workload.close" and "previous" in result:
            await self._secrets_first(p["workload"])
            doc = self.store.get("workload", p["workload"]) or {}
            old = dict(doc)
            doc = copy.deepcopy(doc)
            closeoff.reopen(doc, result["previous"])
            if doc.get("host_id") in self.linux:
                await self._reshape(old, doc, old, str(doc["host_id"]), {})
            else:
                await self._save_workload(doc)
            return
        if action == "adapter.build":
            await self.builds.cancel(p["build"])
            return
        if action == "vpn.access" and "before" in result:
            await self.vpn().set_access(p["peer"], result["before"])
            return
        if action == "network.port_profile" and "previous" in result:
            source, target = self.source_for(action, p)
            await source.undo(Action.PORT_PROFILE, target, p, result)
