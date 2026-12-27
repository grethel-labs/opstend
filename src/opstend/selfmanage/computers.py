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

from opstend import i18n
from opstend.core.host_names import name_of
from opstend.core.jobs import Job, Step
from opstend.core.models import NodeState
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.state import Fleet
from opstend.workloads import relocate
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
            "cluster.edit_node", "cluster.open_node_port", "cluster.remove_node",
            "cluster.replace_node", "container.adopt", "container.protect",
            "container.remove_unprotected", "core.move_back", "core.move_cleanup",
            "core.move_cutover", "core.move_prepare", "core.move_settle", "directory.backup",
            "directory.enroll", "directory.realm", "directory.setup", "directory.unenroll",
            "directory.vm", "entry.apply", "entry.guards", "entry.image", "entry.release",
            "guest.backup", "guest.clone", "guest.snapshot", "guest.snapshot_delete",
            "host.app_firewall", "host.bridge_vlan_aware", "host.proxmox_no_subscription",
            "host.ssh_keys_only", "model_service.add", "model_service.connect",
            "model_service.forget", "model_service.keep", "model_service.prepare",
            "model_service.prove", "model_service.start", "model_service.switch",
            "panel.action", "proxmox.adopt_on_node", "proxmox.firewall",
            "proxmox.firewall_cleanup", "publication.access", "publication.paths",
            "publication.publish", "publication.remove", "publication.sign_in",
            "publication.target_certificate", "publication.withdraw", "pve.ha_disable",
            "pve.ha_enable", "service.restart", "vulnerability_data.connect",
            "vulnerability_data.https", "vulnerability_data.install",
            "vulnerability_data.load", "vulnerability_data.use", "workload.backup",
            "workload.close", "workload.configure", "workload.delete_backup",
            "workload.deploy", "workload.egress", "workload.first_start",
            "workload.forwarders", "workload.move", "workload.offsite_fetch",
            "workload.offsite_push", "workload.offsite_verify", "workload.own_data",
            "workload.power", "workload.recover", "workload.relocate",
            "workload.relocate_back", "workload.relocate_clean", "workload.remove",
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
            "emergency.switch", "network.client_block", "network.device_restart",
            "network.device_upgrade", "network.firewall_block", "network.poe_cycle",
            "network.port_profile", "network.port_vlans", "network.unifi_firewall",
            "router.block", "router.unblock", "secrets.follow", "secrets.initialize",
            "secrets.move", "settings.change", "settings.change_app",
            "settings.change_connection", "storage.check", "subscriptions.vault.connect",
            "subscriptions.vault.disconnect", "unifi.client_block", "unifi.device_restart",
            "unifi.device_upgrade", "unifi.firewall_block", "unifi.poe_cycle",
            "unifi.port_profile", "unifi.port_vlans", "vpn.access", "vpn.move",
            "web.authority", "zorec.share_typed",
        ),
        NONE,
    ),
}  # fmt: skip
# Bringing an application back after its computer failed: only where it goes is held.
RESCUES = frozenset({"workload.recover"})
BACKUPS = frozenset({"workload.backup", "workload.update", "workload.configure"})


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


class Computers:
    """The claims of jobs, as the fleet stands in this round."""

    def __init__(self, store: Store) -> None:
        self.store = store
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
        """Computers whose node does not answer now. One without a node is never counted."""
        return {
            self.fleet.host_id(str(n["host_id"]))
            for n in self.store.list("node")
            if n.get("host_id") and n.get("state") in (NodeState.SUSPECT, NodeState.DOWN)
        }

    def claim(self, job: Job, items: Iterable[str]) -> Claim:
        """What `job` holds. `items`: what it works on (`Runtime._touches`)."""
        alone: set[str] = set()
        shared: set[str] = set()
        apps = {i.removeprefix("workload/") for i in items if i.startswith("workload/")}
        for step in job.steps:
            kind = ACTIONS.get(step.action, SHARED)
            if kind == NONE:
                continue
            named = self._named(step)
            if kind == ALONE and not (
                step.action == "guest.power" and step.params.get("action") in STARTS
            ):
                alone |= named
            else:
                shared |= named
        rescued = {str(s.params.get("workload")) for s in job.steps if s.action in RESCUES}
        actions = {s.action for s in job.steps}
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

    def _named(self, step: Step) -> set[str]:
        """The computers the step's parameters name."""
        found: set[str] = set()
        p = step.params
        if host := p.get("host"):
            found.add(self.fleet.host_id(str(host)))
        if node := p.get("node"):
            doc = self.store.get("node", str(node))
            # A node not in the cluster yet is named by nothing that stands.
            if doc and doc.get("host_id"):
                found.add(self.fleet.host_id(str(doc["host_id"])))
        if backup := p.get("backup"):
            if record := self.store.get("backup", str(backup)):
                found.add(self.fleet.host_id(str(record["stored_on"])))
        if guest := p.get("guest"):
            # A guest that is a computer of the fleet is that computer.
            found.add(self.host_of_guest.get(str(guest), str(guest)))
        return found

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

    `running` and `interrupted`: the jobs that hold what they work on, each with its items;
    `started` adds to them. `reviewing`: items of the reviews that run without a job.
    `ends_at`: when the last command of a running job is over at the latest, as "HH:MM",
    or None when none runs."""

    def __init__(
        self,
        store: Store,
        running: list[tuple[Job, frozenset[str]]],
        interrupted: list[tuple[Job, frozenset[str]]],
        reviewing: set[str],
        ends_at: Callable[[str], str | None],
    ) -> None:
        self.store, self.ends_at = store, ends_at
        self.holding = running + interrupted
        if reviewing:
            review = Job(title="", category="deploy", target="")
            self.holding.append((review, frozenset(reviewing)))
        self.reserved: list[tuple[Job, Claim]] = []
        self._computers: Computers | None = None
        self._claims: dict[str, Claim] = {}

    @property
    def computers(self) -> Computers:
        if self._computers is None:  # only read when a job holds a computer alone
            self._computers = Computers(self.store)
        return self._computers

    def _claim(self, job: Job, items: frozenset[str]) -> Claim:
        if job.id not in self._claims:
            try:
                self._claims[job.id] = self.computers.claim(job, items)
            except Exception:  # one broken job never stops all the others
                log.warning("the computers of job %s cannot be told", job.id, exc_info=True)
                self._claims[job.id] = Claim()
        return self._claims[job.id]

    def waits(self, job: Job, items: frozenset[str]) -> str | None:
        """Why `job` does not start now, or None. Ask only about one that could start: a
        job that holds a computer alone and has to wait keeps it from those after it.
        Raises when its computers cannot be told."""
        alone = takes_alone(job)
        others = [other for other, _ in self.holding] + [other for other, _ in self.reserved]
        if not alone and not any(map(takes_alone, others)):
            return None
        mine = self.computers.claim(job, items)
        why = self._running(job, mine) or self._reserved(job, mine)
        if why and alone:
            self.reserved.append((job, mine))
        return why

    def _running(self, job: Job, mine: Claim) -> str | None:
        # An update of OpsTend that a person lets end these jobs does not wait for them.
        ends = {i for s in job.steps for i in s.params.get("interrupt") or []}
        silent: set[str] | None = None
        for other, items in self.holding:
            # Jobs that ran side by side before this leader carry on side by side.
            if (job.term and other.term) or other.id in ends:
                continue
            claim = self._claim(other, items)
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
        self.holding.append((job, items))
