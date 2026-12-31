"""Which computers a job works on, so that a computer is not restarted or updated under
a job that works on an application there.

A job holds computers in one of two ways. "Shared": it works on something there, and others
may do so at the same time. "Alone": it restarts the computer, installs its updates or
updates OpsTend on it, and nothing else works there meanwhile. A virtual machine stands on
another computer: whoever works on it also shares that one.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import tzinfo
from zoneinfo import ZoneInfo

from opstend import directory, i18n
from opstend.core.host_names import name_of
from opstend.core.jobs import Job, JobState, Step, StepState, unfinished
from opstend.core.models import NodeState
from opstend.core.policy import stored as stored_policy
from opstend.core.store import Store
from opstend.directory_vm import DOC as DIRECTORY_VM
from opstend.i18n import tr
from opstend.proxmox import firewall_left
from opstend.state import Fleet
from opstend.workloads import guest_door, relocate
from opstend.workloads.backup_ops import storage_node
from opstend.workloads.models import Workload

log = logging.getLogger(__name__)
ALONE, SHARED, NONE = "alone", "shared", "none"
# The power actions that do not take a running machine away from what runs on it.
STARTS = frozenset({"start", "resume"})
# Every action there is, said outright: a new one has to be sorted in here (a test).
ACTIONS: dict[str, str] = {
    **dict.fromkeys(
        (
            "host.reboot", "host.patch", "host.update_vote", "host.update_vote_back",
            "host.update_apps_stop", "host.update_apps_start", "host.update_snapshot",
            "host.update_check", "host.update_keep", "opstend.self_update",
            "guest.power", "guest.snapshot_rollback", "guest.migrate",
        ),
        ALONE,
    ),
    **dict.fromkeys(
        (
            "adapter.assess", "adapter.trial", "app.update.review", "cluster.add_node",
            "cluster.edit_node", "cluster.follow_address", "cluster.open_node_port", "cluster.remove_node",
            "cluster.replace_node", "container.adopt", "container.protect",
            "container.remove_unprotected", "core.move_back", "core.move_cleanup",
            "core.move_cutover", "core.move_prepare", "core.move_settle", "directory.backup",
            "directory.enroll", "directory.realm", "directory.restore",
            "directory.setup", "directory.unenroll",
            "directory.vm", "entry.apply", "entry.guards", "entry.image", "entry.release",
            "guest.backup", "guest.clone", "guest.snapshot", "guest.snapshot_delete",
            "containers.configure", "host.app_firewall", "host.bridge_vlan_aware",
            "host.proxmox_no_subscription", "host.ssh_keys_only", "host.memory_guard", "model_service.add", "model_service.prepare",
            "model_service.prove", "model_service.start", "model_service.switch",
            "panel.action", "proxmox.adopt_on_node", "proxmox.firewall",
            "proxmox.firewall_cleanup", "publication.access", "publication.paths",
            "publication.publish", "publication.remove", "publication.sign_in",
            "publication.target_certificate", "publication.withdraw", "pve.ha_disable",
            "pve.ha_enable", "service.restart", "vulnerability_data.connect",
            "vulnerability_data.https", "vulnerability_data.install",
            "vulnerability_data.load", "workload.backup",
            "workload.close", "workload.configure", "workload.delete_backup",
            "workload.delete_set_aside", "workload.disk_checked",
            "workload.delete_aside",
            "workload.put_back_aside",
            "workload.deploy", "workload.egress", "workload.first_start",
            "workload.forwarders", "workload.move", "workload.network", "workload.offsite_fetch",
            "workload.offsite_push", "workload.offsite_verify", "workload.own_data",
            "workload.discard_machine",
            "workload.power", "workload.recover", "workload.relocate",
            "workload.relocate_back", "workload.relocate_clean", "workload.relocate_resume",
            "workload.remove",
            "workload.reopen", "workload.restore", "workload.rewire", "workload.run_action",
            "workload.scoped_operation", "workload.test", "workload.update",
            "workload.verify_backup",
        ),
        SHARED,
    ),
    **dict.fromkeys(
        (
            "adapter.build", "adapter.image", "audit.archive", "directory.dns",
            "directory.group_add", "directory.groups", "directory.reach",
            "directory.resolver", "emergency.approve", "emergency.grant", "emergency.revoke",
            "emergency.switch", "model_service.connect", "model_service.forget",
            "model_service.keep", "network.client_block", "network.device_restart",
            "network.device_upgrade", "network.firewall_block", "network.poe_cycle",
            "network.port_profile", "network.port_vlans", "network.unifi_firewall",
            "router.block", "router.unblock", "secrets.follow", "secrets.initialize",
            "secrets.move", "settings.change", "settings.change_app",
            "settings.change_connection", "storage.check", "storage.send_state", "storage.start_new",
            "subscriptions.vault.connect",
            "subscriptions.vault.disconnect", "unifi.client_block", "unifi.device_restart",
            "unifi.device_upgrade", "unifi.firewall_block", "unifi.poe_cycle",
            "unifi.port_profile", "unifi.port_vlans", "vpn.access", "vpn.move",
            "vulnerability_data.use", "web.authority", "zorec.share_typed",
        ),
        NONE,
    ),
}  # fmt: skip
# Bringing an application back after its computer failed: only where it goes is held.
RESCUES = frozenset({"workload.recover"})
BACKUPS = frozenset({"workload.backup", "workload.update", "workload.configure"})

# Where the computers of an action are named: the parameters of its steps. Applications
# (`workload`, `workloads`, `apps`, and what the job works on) lead to their computers.
# Every action that holds a computer stands here or in `ELSEWHERE` (a test).
_APP = ("workload",)
_HOST = ("host",)
_GUEST = ("guest",)
_BACKUP = ("backup",)
_NODE = ("node",)
NAMES: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(
        (
            "app.update.review", "model_service.add", "model_service.prepare",
            "model_service.prove", "model_service.start", "model_service.switch",
            "panel.action", "vulnerability_data.connect", "vulnerability_data.https",
            "vulnerability_data.load", "workload.backup", "workload.close",
            "workload.configure", "workload.egress", "workload.first_start",
            "workload.discard_machine", "workload.forwarders", "workload.network",
            "workload.own_data", "workload.power",
            "workload.relocate", "workload.relocate_back", "workload.relocate_clean",
            "workload.relocate_resume",
            "workload.remove", "workload.reopen", "workload.rewire", "workload.run_action",
            "workload.scoped_operation", "workload.test", "workload.update",
        ),
        _APP,
    ),
    **dict.fromkeys(
        (
            "container.adopt", "container.protect", "container.remove_unprotected",
            "directory.enroll", "directory.unenroll", "host.patch",
            "host.proxmox_no_subscription", "host.reboot", "host.ssh_keys_only", "host.memory_guard",
            "host.update_check", "host.update_keep", "proxmox.adopt_on_node",
        ),
        _HOST,
    ),
    **dict.fromkeys(
        (
            "guest.backup", "guest.power", "guest.snapshot", "guest.snapshot_delete",
            "guest.snapshot_rollback", "pve.ha_disable", "pve.ha_enable",
        ),
        _GUEST,
    ),
    **dict.fromkeys(
        ("workload.delete_backup", "workload.offsite_push", "workload.offsite_verify",
         "workload.verify_backup"),
        _BACKUP,
    ),
    "workload.delete_set_aside": _NODE,
    "workload.delete_aside": _HOST,
    "workload.put_back_aside": _HOST,
    "workload.disk_checked": _NODE,
    **dict.fromkeys(("cluster.remove_node", "cluster.replace_node", "opstend.self_update"), _NODE),
    "adapter.assess": _HOST,
    "adapter.trial": _HOST,
    "cluster.add_node": ("address",),
    "cluster.edit_node": ("node", "address"),
    "cluster.follow_address": _NODE,
    "cluster.open_node_port": ("node", "port_server"),
    "directory.setup": _NODE,
    "directory.vm": ("server",),
    "guest.clone": ("template", "host"),
    "guest.migrate": ("guest", "host"),
    "containers.configure": _HOST,
    "host.app_firewall": ("apps",),
    "host.update_apps_start": ("host", "workload"),
    "host.update_apps_stop": ("host", "workload"),
    "host.update_snapshot": ("host", "guest", "node", "workload"),
    "host.update_vote": ("host", "node"),
    "host.update_vote_back": ("host", "node"),
    "proxmox.firewall": ("cluster",),
    "proxmox.firewall_cleanup": ("note",),
    "service.restart": ("service",),
    "vulnerability_data.install": ("host", "workload"),
    "workload.deploy": ("host", "workload"),
    "workload.move": ("host", "workload"),
    "workload.offsite_fetch": ("node", "workload"),
    "workload.recover": ("host", "workload", "backup"),
    "workload.restore": ("backup", "workload"),
}  # fmt: skip
_ENTRIES = "changes the entries: they are what the job works on"
_HERE = "works on the computer OpsTend runs on"
_MANAGED = "works in the Directory's VM, which OpsTend keeps a note of"
ELSEWHERE: dict[str, str] = {
    **dict.fromkeys(
        (
            "entry.apply", "entry.guards", "entry.image", "entry.release",
            "publication.access", "publication.paths", "publication.publish",
            "publication.remove", "publication.sign_in", "publication.target_certificate",
            "publication.withdraw",
        ),
        _ENTRIES,
    ),
    **dict.fromkeys(
        ("core.move_back", "core.move_cleanup", "core.move_cutover", "core.move_prepare",
         "core.move_settle"),
        _HERE,
    ),
    "directory.backup": _MANAGED,
    "directory.realm": _MANAGED,
    "directory.restore": _MANAGED,
    "host.bridge_vlan_aware": "no step names one: the demo only",
}  # fmt: skip
# Actions on a virtual machine or container: it is held alone, the computers beside it shared.
_ON_GUESTS = "guest."


@dataclass(frozen=True)
class Claim:
    alone: frozenset[str] = frozenset()
    shared: frozenset[str] = frozenset()

    def clash(self, other: Claim) -> str | None:
        """A computer the two cannot both work on, or None."""
        found = (self.alone & (other.alone | other.shared)) | (other.alone & self.shared)
        return min(found) if found else None

    def without(self, gone: Collection[str]) -> Claim:
        return Claim(self.alone - set(gone), self.shared - set(gone))


def takes_alone(job: Job) -> bool:
    """Whether a job may hold a computer alone. From its steps only: cheap."""
    return any(
        ACTIONS.get(s.action) == ALONE
        and not (s.action == "guest.power" and s.params.get("action") in STARTS)
        for s in job.steps
    )


def window_zone(store: Store) -> tzinfo:
    """The time zone of the maintenance window, in which OpsTend names times."""
    return ZoneInfo(stored_policy(store.meta("policy"), None).window.timezone)


def cut_off_by_restart(store: Store, host_id: str, zone: tzinfo) -> str:
    """For the preview of a restart without waiting: the jobs that work on the computer or
    on what runs on it right now, each with since when; empty when none does."""
    computers, found = Computers(store), []
    for doc in unfinished(store):
        job = Job.model_validate(doc)
        running = next((s for s in job.steps if s.state == StepState.RUNNING), None)
        if running is None or job.state not in (JobState.RUNNING, JobState.VERIFYING):
            continue
        claim = computers.claim(job, [job.target])
        if host_id not in claim.alone | claim.shared:
            continue
        since = f"{running.started_at.astimezone(zone):%H:%M}" if running.started_at else "?"
        found.append(tr("“{title}” (since {time})", title=job.stored_text("title"), time=since))
    return ", ".join(str(f) for f in found)


class Computers:
    """The claims of jobs, as the fleet stands in this round."""

    def __init__(
        self, store: Store, here: str = "", heard: Callable[[str], bool] = lambda node: False
    ) -> None:
        """`here`: the node this controller is. `heard`: whether the cluster has an answer
        from a node just now."""
        self.store, self.here, self.heard = store, here, heard
        self.fleet = Fleet(store)
        self.hosts = {h.id: h for h in self.fleet.hosts()}
        self.guests = {g.id: g for g in self.fleet.guests()}
        self.under: dict[str, str] = {}
        nics = [(str(n.mac).lower(), g) for g in self.guests.values() for n in g.nics if n.mac]
        by_mac = {mac: g.host_id for mac, g in nics}
        guest_by_mac = {mac: g.id for mac, g in nics}
        self.host_of_guest: dict[str, str] = {}
        for h in self.hosts.values():
            macs = [m.lower() for m in h.macs]
            self.host_of_guest.update({g: h.id for m, g in guest_by_mac.items() if m in macs})
            machine = next((by_mac[m] for m in macs if m in by_mac), None)
            if machine and machine != h.id:
                self.under[h.id] = machine
        for g in self.guests.values():  # one that is no computer of its own
            if g.id not in self.host_of_guest and g.host_id:
                self.under[g.id] = g.host_id

    def below(self, host_id: str) -> set[str]:
        """The computer itself and every one it stands on."""
        found: set[str] = set()
        here: str | None = host_id
        while here and here not in found:
            found.add(here)
            here = self.under.get(here)
        return found

    def silent(self) -> set[str]:
        """Computers whose node does not answer now. One without a node is never counted.

        A suspect node counts too: this is only asked about a job a person has ended. Its
        command may still be running there, and what the job works on stays held for that
        reason; only the computer as a whole is let go.

        A node the cluster hears again is not silent, though its stored state says so for
        some seconds more: it takes a command again, and the old one may still run there."""
        return {
            self.fleet.host_id(str(n["host_id"]))
            for n in self.store.list("node")
            if n.get("host_id")
            and n.get("state") in (NodeState.SUSPECT, NodeState.DOWN)
            and not self.heard(str(n["id"]))
        }

    def claim(self, job: Job, items: Iterable[str], steps: Iterable[Step] | None = None) -> Claim:
        """What `job` holds. `items`: what it works on (`Runtime._touches`). `steps`: only
        those of its steps, when the computer of this moment is asked for."""
        chosen = job.steps if steps is None else list(steps)
        alone: set[str] = set()
        shared: set[str] = set()
        apps = {i.removeprefix("workload/") for i in items if i.startswith("workload/")}
        if steps is not None and len(chosen) < len(job.steps):
            apps = set()  # only those of the steps asked about
        for step in chosen:
            kind = ACTIONS.get(step.action, SHARED)
            if kind == NONE:
                continue
            here = self._named(step)
            beside = here.pop("beside", set())
            shared |= beside
            found = set().union(*here.values()) if here else set()
            if kind != ALONE or (
                step.action == "guest.power" and step.params.get("action") in STARTS
            ):
                shared |= found
            elif step.action.startswith(_ON_GUESTS):
                guest = here.get("guest", set()) | here.get("template", set())
                alone |= guest
                shared |= found - guest
            else:
                alone |= found
            for key in ("workload", "workloads", "apps"):
                value = step.params.get(key)
                apps |= {str(v) for v in (value if isinstance(value, list) else [value]) if v}
        rescued = {str(s.params.get("workload")) for s in chosen if s.action in RESCUES}
        actions = {s.action for s in chosen}
        for app in apps:
            doc = self.store.get("workload", app)
            if doc is None:
                continue
            w = Workload.model_validate(doc)
            if app not in rescued:
                shared |= {self.fleet.host_id(h) for h in (w.host_id, w.reached_on()) if h}
                if kept := self.store.get(relocate.KIND, app):
                    moved = relocate.Relocation.model_validate(kept)
                    shared |= {self.fleet.host_id(h) for h in (moved.from_host, moved.to_host) if h}
            if actions & BACKUPS and (node := storage_node(self.store, w)) and node.host_id:
                shared.add(self.fleet.host_id(node.host_id))
        for below in [self.below(h) for h in alone | shared]:
            shared |= below
        return Claim(frozenset(alone), frozenset(shared - alone))

    def _named(self, step: Step) -> dict[str, set[str]]:
        """The computers the step's parameters name (`NAMES`), by parameter; "beside":
        those that are only worked beside, whatever the action holds."""
        found: dict[str, set[str]] = {}
        if step.action.startswith("core."):
            found["node"] = self._of_node(self.here)
        if ELSEWHERE.get(step.action) == _MANAGED:
            vm = self.store.get(directory.KIND, DIRECTORY_VM) or {}
            found["host"] = self._of_host(vm.get("host")) | self._of_node(vm.get("server"))
        for key in NAMES.get(step.action, ()):
            value = step.params.get(key)
            if key == "port_server":
                record = guest_door.record(self.store, str(step.params.get("node")))
                found["beside"] = self._of_node(record.get("server"))
            elif not value:
                continue
            elif key == "host":
                found[key] = self._of_host(value)
            elif key in ("node", "server"):
                found[key] = self._of_node(value)
            elif key in ("guest", "template"):
                # A guest that is a computer of the fleet is that computer.
                found[key] = {self.host_of_guest.get(str(value), str(value))}
            elif key == "backup":
                backup = self.store.get("backup", str(value))
                found["beside"] = self._of_host(backup and backup["stored_on"])
            elif key == "address":
                found[key] = {
                    self.fleet.host_id(h.id) for h in self.hosts.values() if h.address == value
                }
            elif key == "service":
                service = self.store.get("service", str(value)) or {}
                found[key] = self._of_host(service.get("host_id"))
                if guest := service.get("guest_id"):
                    found[key].add(self.host_of_guest.get(str(guest), str(guest)))
            elif key in ("cluster", "note"):
                if key == "note":
                    value = (self.store.get(firewall_left.KIND, str(value)) or {}).get("cluster")
                prefix = f"pve:{value}:"
                found["beside"] = {
                    self.fleet.host_id(str(h["id"]))
                    for h in self.store.list("host")
                    if str(h["id"]).startswith(prefix)
                }
        return found

    def _of_host(self, host: object) -> set[str]:
        return {self.fleet.host_id(str(host))} if host else set()

    def _of_node(self, node: object) -> set[str]:
        """The computer of a node; one not in the cluster yet is named by nothing that
        stands."""
        doc = self.store.get("node", str(node)) if node else None
        return self._of_host(doc and doc.get("host_id"))

    def name(self, computer: str) -> str:
        if computer in self.guests and computer not in self.hosts:
            return self.guests[computer].name
        return name_of(self.store, computer)


def _stopping(title: str, computer: str, time: str) -> str:
    return tr(
        "Waits until “{title}” has stopped on {computer}. It is being ended: the command "
        "under way ends at {time} at the latest, then it still tidies up.",
        title=title, computer=computer, time=time,
    )  # fmt: skip


def _tidying(title: str, computer: str) -> str:
    return tr(
        "Waits until “{title}” has stopped on {computer}. It is being ended and still tidies up.",
        title=title, computer=computer,
    )  # fmt: skip


def _working(title: str, computer: str) -> str:
    return tr(
        "Waits until “{title}” is done: it works on {computer}.", title=title, computer=computer
    )


def _first(title: str, computer: str) -> str:
    return tr("Waits: “{title}” comes first on {computer}.", title=title, computer=computer)


def unknown() -> str:
    """What a job says while nobody can tell which computers it works on."""
    return tr("Waits: which computers this job works on cannot be told right now.")


def says(job: Job) -> bool:
    """Whether the job's message is one of these."""
    made = i18n.capture(
        {
            "stopping": _stopping("", "", ""),
            "tidying": _tidying("", ""),
            "working": _working("", ""),
            "first": _first("", ""),
            "unknown": unknown(),
        }
    )
    return job.i18n.get("message", {}).get("t") in {meta["t"] for meta in made.values()}


class Round:
    """One look of the dispatcher at the jobs that are due, in the order it takes them.

    `running` and `interrupted`: the jobs that hold what they work on, each with its items
    and the term it had before this leader took it up (0: it began under this one);
    `started` adds to them. `reviewing`: items of the reviews that run without a job.
    `ends_at`: when the last command of a running job is over at the latest, as "HH:MM",
    or None when none runs. `here`, `heard`: as for `Computers`."""

    def __init__(
        self,
        store: Store,
        running: list[tuple[Job, frozenset[str], int]],
        interrupted: list[tuple[Job, frozenset[str]]],
        reviewing: set[str],
        ends_at: Callable[[str], str | None],
        here: str = "",
        heard: Callable[[str], bool] = lambda node: False,
    ) -> None:
        self.store, self.ends_at, self.here, self.heard = store, ends_at, here, heard
        self.holding = running + [(job, items, job.term) for job, items in interrupted]
        if reviewing:
            review = Job(title="", category="deploy", target="")
            self.holding.append((review, frozenset(reviewing), 0))
        self.reserved: list[tuple[Job, Claim]] = []
        self._computers: Computers | None = None
        self._claims: dict[tuple[str, bool], Claim | None] = {}

    @property
    def computers(self) -> Computers:
        if self._computers is None:  # only read when a job holds a computer alone
            self._computers = Computers(self.store, self.here, self.heard)
        return self._computers

    def _claim(self, job: Job, items: frozenset[str], now: bool) -> Claim | None:
        """What a job that holds its computers holds; None when that cannot be told.
        `now`: only the computer of the step it is at (a rollout takes one after another).
        A later step may then restart where a rescue still runs. That is meant: a rescue
        must not wait for a whole rollout, and the rollout of OpsTend restarts only the
        service there, after waiting for the jobs that run."""
        if (job.id, now) not in self._claims:
            try:
                steps = None
                if now:
                    steps = [s for s in job.steps if s.state == StepState.RUNNING] or [
                        s for s in job.steps if s.state == StepState.PENDING
                    ][:1]
                found = self.computers.claim(job, items, steps or None)
            except Exception:  # one broken job never stops all the others
                log.warning("the computers of job %s cannot be told", job.id, exc_info=True)
                found = None
            self._claims[job.id, now] = found
        return self._claims[job.id, now]

    def waits(self, job: Job, items: frozenset[str]) -> str | None:
        """Why `job` does not start now, or None. Ask only about one that could start: a
        job that holds a computer alone and has to wait keeps it from those after it.
        Raises when its computers cannot be told."""
        if all(s.action == "host.reboot" and s.params.get("anyway") for s in job.steps):
            return None  # a person said so, knowing what it cuts off (#972)
        alone = takes_alone(job)
        others = [other for other, _, _ in self.holding] + [other for other, _ in self.reserved]
        if not alone and not any(map(takes_alone, others)):
            return None
        mine = self.computers.claim(job, items)
        # Bringing an application back waits only for what works there this moment.
        rescue = any(s.action in RESCUES for s in job.steps)
        why = self._running(job, mine, rescue)
        if not rescue:
            why = why or self._reserved(job, mine)
        if why and alone:
            self.reserved.append((job, mine))
        return why

    def _running(self, job: Job, mine: Claim, rescue: bool) -> str | None:
        # An update of OpsTend that a person lets end these jobs does not wait for them.
        ends = {i for s in job.steps for i in s.params.get("interrupt") or []}
        silent: set[str] | None = None
        for other, items, term in self.holding:
            # Jobs that ran side by side under an earlier leader carry on side by side.
            if (job.term and job.term == term) or other.id in ends:
                continue
            claim = self._claim(other, items, rescue)
            if claim is None:
                # Nobody can tell where it works: nothing is restarted or updated meanwhile.
                if takes_alone(job):
                    return unknown()
                continue
            if other.ended_by:
                # Its command on a computer that does not answer may take an hour to give
                # up: that computer is not held for it. What it works on still is.
                silent = self.computers.silent() if silent is None else silent
                claim = claim.without(silent)
            if (host := mine.clash(claim)) is None:
                continue
            title, computer = other.stored_text("title"), self.computers.name(host)
            if not other.ended_by:
                return _working(title, computer)
            end = self.ends_at(other.id)
            return _stopping(title, computer, end) if end else _tidying(title, computer)
        return None

    def _reserved(self, job: Job, mine: Claim) -> str | None:
        for other, claim in self.reserved:
            # What a person approved does not wait behind what the rules would start.
            if other.by_policy and not job.by_policy:
                continue
            if (host := mine.clash(claim)) is not None:
                return _first(other.stored_text("title"), self.computers.name(host))
        return None

    def started(self, job: Job, items: frozenset[str]) -> None:
        self.holding.append((job, items, job.term))
