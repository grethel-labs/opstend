"""Wire the parts of a node together and run its background loops."""

from __future__ import annotations

import asyncio
import binascii
import contextlib
import functools
import ipaddress
import json
import logging
import os
import random
import secrets
import shutil
import ssl
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import uvicorn

from opstend import (
    __version__,
    accounts,
    actions,
    ai_keys,
    appaccess,
    approval_links,
    core_move,
    directory,
    directory_backup,
    directory_dns,
    directory_groups,
    directory_hosts,
    directory_reach,
    directory_realm,
    directory_resolver,
    directory_setup,
    directory_vm,
    i18n,
    model_service,
    model_table,
    notify,
    person_binding,
    secrets_carry,
    secrets_wait,
    secretstore,
    settings_change,
    setup,
    tlsgroups,
    vulndata,
    web_apps,
    webpush,
    webtls,
)
from opstend.adapters.runner import Result, Runner
from opstend.builder import built, forges, published, sources, webdocs
from opstend.builder.catalog_trials import ACTION as CATALOG_TRIAL
from opstend.builder.catalog_trials import CatalogTrials
from opstend.builder.service import MIN_CONTEXT, Builder
from opstend.cluster import (
    addresses,
    certificates,
    datakey,
    discovery,
    follow,
    guest_probe,
    lent_votes,
    moved,
    own_address,
    placement,
    quorum,
    reach_probe,
    retire,
    views,
    webauthority,
    wire,
)
from opstend.cluster.consensus import (
    NotLeader,
    RaftConfig,
    RaftNode,
    RaftStorage,
    Role,
    ViewRequest,
)
from opstend.cluster.enrollment import ClusterCA, EnrollmentError
from opstend.cluster.node import STALE_KEY, Identity, cluster_app
from opstend.cluster.peers import REMOVED, Connections, is_revoked
from opstend.cluster.remote import Machines
from opstend.cluster.transport import HttpTransport, LocalTransport
from opstend.config import Config, read_secret
from opstend.core import inflight
from opstend.core.audit import AuditLog
from opstend.core.host_names import name_of
from opstend.core.jobs import (
    ActionRegistry,
    Engine,
    Job,
    JobError,
    JobState,
    NotStored,
    Step,
    StepState,
)
from opstend.core.models import (
    DOWN_AFTER,
    SUSPECT_AFTER,
    Health,
    Node,
    NodeState,
    Platform,
    Resources,
    Service,
    Severity,
    Trust,
    Usage,
    trust_of,
    utcnow,
)
from opstend.core.policy import (
    APART,
    DISRUPTIVE,
    ISLAND_BACKUPS,
    OWN_UPDATE_WAIT,
    SECURITY_UPDATES,
    Autonomy,
    Category,
    Governor,
    Policy,
    Verdict,
)
from opstend.core.policy import stored as stored_policy
from opstend.core.store import StaleKey, Store
from opstend.disaster import audit_archive, auditlogs
from opstend.disaster import copies as state_copies
from opstend.entry import callers
from opstend.entry import forward as entry_forward
from opstend.entry import guard as entry_guard
from opstend.entry import hostside as entry_hostside
from opstend.entry import passed as entry_passed
from opstend.entry import paths as entry_paths
from opstend.entry import service as entry_service
from opstend.entry import trust as entry_trust
from opstend.i18n import tr, trn
from opstend.integrations import Integrations
from opstend.logtext import one_line
from opstend.memory_guard import events as memory_events
from opstend.memory_guard import job as memory_guard
from opstend.memory_guard import low as memory_low
from opstend.memory_guard import restart as memory_restart
from opstend.network import modules as network_modules
from opstend.network import unifi_firewall
from opstend.onboarding.host_changes import HOST_OPERATIONS, HostChanges
from opstend.proxmox import firewall_confirm
from opstend.proxmox import firewall_job as pve_firewall_job
from opstend.proxmox import firewall_left as pve_firewall_left
from opstend.proxmox import on_node as pve_on_node
from opstend.secrets import DataKey, MissingKey, Vault
from opstend.security import candidates, release
from opstend.security import fleet as security_scan
from opstend.security.catalog import CatalogAssessment, approved_images
from opstend.selfmanage import (
    computers,
    outside_view,
    own_update,
    restarts,
    resume,
    start_check,
    way_out,
)
from opstend.selfmanage import island as island_mode
from opstend.selfmanage import workloads as app_health
from opstend.selfmanage.health import ProbeResult
from opstend.selfmanage.proposal import Proposal
from opstend.selfmanage.reconciler import BUSY, Incident, Observations, Reconciler
from opstend.state import Fleet
from opstend.subscriptions import changes
from opstend.subscriptions.vault import job as vault_job
from opstend.updates import host_mode, host_way_back, releases, selfupdate
from opstend.vpn import tunnels as vpn_tunnels
from opstend.vpn.manager import DOC as VPN_DOC
from opstend.vpn.manager import (
    PSK_FEATURE,
    REACH_FEATURE,
    SiteVpn,
    Vpn,
    free_address,
    lan_of,
    link_facts,
    local_nodes,
    ping,
    rank_hubs,
    status_on,
)
from opstend.workloads import (
    agreements,
    backends,
    bootgate,
    comeback,
    copying,
    declined,
    emergency,
    engines,
    entry_ports,
    fence,
    first_setup,
    forwarding,
    gone_data,
    guest_door,
    guest_images,
    guest_network,
    guest_reach,
    guests,
    holdback,
    hostprep,
    ingress,
    kept,
    locations,
    machine_off,
    made_machine,
    operations,
    outside,
    outside_damage,
    panel,
    panel_run,
    porting,
    proxmox_repos,
    redefine,
    refile,
    relocate,
    relocate_job,
    requirements,
    reviews,
    runtime_resume,
    set_aside,
    silent_machine,
    sizing,
    stored_adapters,
    subscribed,
    transfer,
    upstream,
    uses,
)
from opstend.workloads import updates as app_versions
from opstend.workloads.backends.proxmox_lxc import ProxmoxLxcBackend
from opstend.workloads.catalog import (
    APPLY_FEATURE,
    HASH_FEATURE,
    PROGRAMS_FEATURE,
    SUBSCRIPTION_FEATURE,
    WEB_FEATURE,
    Adapter,
    AdapterStatus,
    load_builtin,
)
from opstend.workloads.models import Egress, Workload, WorkloadState
from opstend.workloads.plan import LXC_DATA_FEATURE
from opstend.workloads.registry import Registry
from opstend.workloads.reviews import demo as review_demo
from opstend.workloads.reviews import runner as review_runner
from opstend.workloads.reviews import store as review_store
from opstend.zorec import selection
from opstend.zorec import settings as zorec_settings
from opstend.zorec.assistant import Zorec
from opstend.zorec.providers import Kind, Provider, ProviderConfig, ProviderError
from opstend.zorec.providers import build as build_provider
from opstend.zorec.settings import AISettings, Capability

COPY_LIMIT = 6 * 3600.0  # seconds; the latest end of one copy between two nodes

log = logging.getLogger("opstend")

UI_ACTIONS = ["deploy.analyze", "rollout.plan"]
# What this version does that the rest of the cluster relies on.
FEATURES = [
    "fence",
    guest_door.FEATURE,
    guest_probe.FEATURE,
    reach_probe.FEATURE,
    release.FEATURE,
    own_address.FEATURE,
    releases.FEATURE,
    views.FEATURE,
    datakey.FEATURE,
    datakey.RESEAL_FEATURE,
    webauthority.FEATURE,
    PSK_FEATURE,
    REACH_FEATURE,
    directory_resolver.FEATURE,
    directory_resolver.CONTAINERS_FEATURE,
    uses.FEATURE,
    uses.DIRECTORY_FEATURE,
    webdocs.FEATURE,
    built.FEATURE,
    built.FORGES_FEATURE,
    built.PRIVATE_FEATURE,
    requirements.FEATURE,
    emergency.FEATURE,
    engines.FEATURE,
    selfupdate.RUNTIME_FEATURE,
    sizing.FEATURE,
    porting.FEATURE,
    secretstore.FEATURE,
    reviews.FEATURE,
    subscribed.BINDING_FEATURE,  # Workload.subscriptions
    set_aside.FEATURE,
    set_aside.ALLOWS,
    outside_damage.FEATURE,
    kept.FEATURE,  # keeps the passwords of kept data when an installation is refused
    subscribed.HIDDEN_NAMES_FEATURE,
    refile.FEATURE,
    entry_forward.FEATURE,
    entry_hostside.UDP_GUARD,
    entry_forward.LOOK_FEATURE,
    entry_hostside.WATCH_FEATURE,
    entry_guard.FEATURE,
    quorum.FEATURE,
    PROGRAMS_FEATURE,
    SUBSCRIPTION_FEATURE,
    APPLY_FEATURE,
    web_apps.TOKEN_FEATURE,
    WEB_FEATURE,
    ingress.PROXY_FEATURE,
    backends.CALLERS_FEATURE,
    HASH_FEATURE,
    entry_paths.FEATURE,
    panel.FEATURE,
    entry_trust.FEATURE,
    firewall_confirm.FEATURE,
    settings_change.FEATURE,
    settings_change.CONNECTIONS_FEATURE,
    settings_change.PROOF_FEATURE,
    LXC_DATA_FEATURE,
    person_binding.FEATURE,
    hostprep.WIDEN_FEATURE,
]
if tlsgroups.hybrid_available():
    FEATURES.append(tlsgroups.FEATURE)
RELEASE_CHECK = timedelta(hours=6)
SOON_SECONDS = 2.0  # when a background task could not run yet
VIEW_TIMEOUT = 5.0  # for a view to arrive, plus time for its size
TICKET_SECONDS = 600  # how long a granted volume copy may take to start
RECOVERED = "crashes.told"  # which crash made good was last written down, by service
# Actions that only copy and check data: they run beside the other jobs.
DATA_ACTIONS = (
    "workload.backup",
    "workload.verify_backup",
    "workload.offsite_push",
    "storage.check",
    "storage.send_state",
    "workload.offsite_verify",
)
MAX_COPIES = 2
# Those that wait for a storage outside: as many side by side as copies of a kind, and
# beside them there is always room for one that stays here.
OUTSIDE_COPIES = ("workload.offsite_push", "workload.offsite_verify", "storage.send_state")
FIREWALL_RETRY = 10.0  # seconds between tries to rebuild the firewall after a start
FIREWALL_TRIES = 60
CONTAINER_DNS_EVERY = 3600.0  # the Proxmox rule for names is checked this often
MAX_PERSONAL = 4
SECRETS_EVERY = 600.0  # the secret files of containers are looked at this often
NOTE_AGAIN = 600.0  # after a note about forwarders that could not be written
# Rounds (5 s each) a takeover may fail to be written before somebody is told.
STUCK_ROUNDS = 12
REASON_MAX = 300  # characters of a reason in the log, when a join fails


class JoinRefused(EnrollmentError):
    """An expected reason why a node cannot join with its code: said in one line, without
    a traceback (#764)."""


def _not_joined(path: Path, code: str, exc: Exception) -> str:
    """The one line for a join that failed for an expected reason."""
    if isinstance(exc, binascii.Error):  # a code that cannot be decoded is damaged
        reason = "malformed join token"
    elif isinstance(exc, httpx.TransportError):  # reached, then the connection failed
        reason = f"{ClusterCA.token_address(code)} cannot be reached ({type(exc).__name__})"
    else:
        reason = i18n.said(exc)
    # It may come from the other node: one line, and not a long one.
    reason = " ".join(reason.split())[:REASON_MAX]
    return (
        f"OpsTend could not join with the code in {path}: {reason}. No cluster or key was "
        "created. Check that the other node can be reached, or put a new code there (Cluster "
        "and roles, Connect a node), or remove the file to start a new cluster."
    )


def _join_code(path: Path) -> str | None:
    """The waiting join code, or None when there is none. PermissionError when we may not
    look, at the file or at a folder on the way: then a code may well be waiting."""
    try:
        return path.read_text().strip()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _may_wait_for_join(path: Path) -> bool:
    try:
        return _join_code(path) is not None
    except PermissionError:
        return True


def _data_key(data: Path, joining: bool = False) -> tuple[DataKey, Path | None]:
    """The key to the stored secrets and its file. A new cluster makes its own. Without a
    file, the key is a throwaway in memory that opens nothing: before a node has joined
    (`joining`; nothing is sealed until then) and on a node that only carries out. A
    member that lacks the key gets one too, until it has fetched the cluster's.
    """
    membership = Identity(data).membership()
    if joining or membership.get("view_only"):
        return DataKey.generate(), None
    path = data / "cluster" / "data.key"
    if not path.exists() and membership.get("founder") is False:
        return DataKey.generate(), path
    return DataKey.load_or_create(path), path


def _template(meta: dict[str, Any] | None, text: str) -> dict[str, Any]:
    """The template and parameters of a stored text, for `I18nStr`."""
    meta = meta or {}
    return {
        "template": meta.get("t", text),
        "params": meta.get("p", {}),
        "one": meta.get("one"),
        "by": meta.get("by"),
    }


def local_resources() -> tuple[Resources, Usage]:
    """CPU and memory of this machine, for role placement."""
    cpus = os.cpu_count() or 1
    total = used = 0
    try:
        from opstend.adapters.linux import parse_meminfo

        total, used = parse_meminfo(Path("/proc/meminfo").read_text())
    except OSError:
        pass
    load = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
    return (
        Resources(cpu_cores=cpus, memory_mb=total),
        Usage(cpu_pct=round(min(100.0, load / cpus * 100), 1), memory_mb=used),
    )


class _QuietServer(uvicorn.Server):
    """Second server in the same process: leave signal handling to the web server."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


# How bad a node's state is, for judging it no better than it was.
_RANK = {
    NodeState.HEALTHY: 0,
    NodeState.JOINING: 0,
    NodeState.SUSPECT: 1,
    NodeState.DOWN: 2,
    NodeState.DRAINING: 0,
    NodeState.LEFT: 0,
}


def _judged(silent: timedelta) -> NodeState:
    """A node's state from how long nothing was heard of it."""
    if silent > DOWN_AFTER:
        return NodeState.DOWN
    if silent > SUSPECT_AFTER:
        return NodeState.SUSPECT
    return NodeState.HEALTHY


def _web_inside_only(node: dict[str, Any]) -> bool:
    """The Directory's own VM: FreeIPA holds 8443 there, so OpsTend's web app answers only
    on the machine itself, and the node cannot be a controller."""
    return (node.get("labels") or {}).get("role") == "directory"


def _cannot_decide(name: str) -> str:
    return tr(
        "{name} is the Directory's own VM. Other machines cannot reach its web app, so it "
        "cannot be a controller.",
        name=name,
    )


def _after_restart() -> str:
    """What a job says that a restart announced now would cut off."""
    return tr("Starts after OpsTend has restarted for its update, which would interrupt it.")


def _behind(title: str | None) -> str:
    """What a job says that waits for another one working on the same thing."""
    if title is None:
        return tr("Waits until other work on the same thing is done.")
    return tr("Waits until “{title}” is done.", title=title)


def _says_behind(job: Job) -> bool:
    said = i18n.capture({"work": _behind(None), "job": _behind("")})
    return job.i18n.get("message", {}).get("t") in {meta["t"] for meta in said.values()}


class Runtime:
    def __init__(
        self, config: Config, *, demo: bool = False, demo_delay: float = 0.6, scale: int = 0
    ) -> None:
        self.config = config
        self.demo = demo
        self.join_refused = False
        data = Path(config.data_dir)
        self.data_dir = data
        # GitHub's and OSV's answers about applications, kept on this node (see upstream).
        self._notes_cache: upstream.Cache | None = None
        self._read: dict[str, str] = {}  # machines read because a person asked
        self._uses_asked: dict[str, float] = {}  # when a service was asked about a key
        self._engines_read: dict[str, float] = {}  # when an AI engine said its certificate
        self._uses_refused: set[str] = set()  # applications whose key a service refused
        if not demo:
            data.mkdir(parents=True, exist_ok=True)
            setup.apply_pending_join(data)
            setup.apply_node_name(data, config)
        self.store = Store(":memory:" if demo else data / "state.db")
        model_table.bind(self.store)
        self.identity: Identity | None = (
            None if demo else Identity(data, config.cluster.post_quantum == "required")
        )
        if self.identity is None:
            self.vault = Vault(self.store, DataKey.generate())
        else:
            code = Path(config.cluster.join_token_file)
            joining = not self.identity.exists and _may_wait_for_join(code)
            self.vault = Vault(self.store, *_data_key(data, joining))
        self.vault.outside = secretstore.router(self)
        self.vault.nodes_ready = lambda: secretstore.nodes_ready(self)  # type: ignore[attr-defined]
        self.catalog = load_builtin()
        self.audit = AuditLog(":memory:" if demo else data / "audit.db")
        # Where the heartbeats of the other nodes arrive from (see workloads.guest_door).
        self.seen_from: dict[str, str] = {}
        self.doors = guest_door.Doors()
        self.own_address_note: dict[str, str] = {}  # cluster.own_address
        self.own_moved: tuple[str, float] = ("", 0.0)  # cluster.follow.own: what, since
        # cluster.moved: what a moved node was told; on the leader what was reported
        # (address, first, last) and why a node is not followed (why, address, when);
        # the search's times.
        self.moved_note: dict[str, str] = {}
        self.moved_reports: dict[str, tuple[str, float, float]] = {}
        self.moved_why: dict[str, tuple[str, str, float]] = {}
        self.moved_deciding = asyncio.Lock()
        self.rebinding = asyncio.Lock()  # cluster.follow: the applications to set up again
        self.moved_lost = 0.0
        self.moved_searched = float("-inf")  # never: also right after a start
        self.silent_since: dict[str, datetime] = {}  # moves waiting for a machine
        self.probing: set[str] = set()  # machines an address is tried for (guest_probe)
        joined = self.identity.membership() if self.identity is not None else {}
        voters = config.cluster.voters or list(joined.get("voters") or [config.node.id])
        if joined.get("peers") and not self.store.meta("peers"):
            self.store.set_meta("peers", json.dumps(joined["peers"]))
        self.raft = RaftNode(
            config.node.id,
            voters,
            LocalTransport(),
            self.store,
            storage=RaftStorage(":memory:" if demo else data / "raft.db"),
            config=RaftConfig(),
        )
        self.registry = ActionRegistry()
        self.engine = Engine(
            self.store,
            self.audit,
            self.registry,
            term=lambda: self.raft.term,
            is_leader=lambda: self.raft.role == Role.LEADER,
            unrivalled=lambda: not self.raft.rival_possible,
            writer=self.write,
        )
        self.engine.node_id = lambda: self.config.node.id
        self.engine.admin_only = actions.admin_only
        self.engine.runner_of = self._runner_of
        self.engine.is_gone = self._node_gone
        self.engine.is_off = partial(machine_off.switched_off, self)
        self.engine.prepare = functools.partial(actions.with_a_yes, self.store)
        self.engine.refuses = functools.partial(stored_adapters.blocked, self.store)
        # Applications being brought back after a job that is gone (`comeback`).
        self._reviving: set[str] = set()
        self._forwarders = guest_reach.Patience()
        self._note_retry: dict[str, float] = {}  # not before then, after a note that failed
        self._secrets_looked: dict[str, float] = {}
        self.version = __version__
        self.demo_delay = demo_delay
        # Set by the server: stops it so the service manager starts it again.
        self.restart_hook: Callable[[], None] | None = None
        self.restart_requested = False
        # A self-update of this machine that is about to restart the service: its version
        # and when (see selfupdate.announce). The web app shows it.
        self.restart_announced: dict[str, Any] | None = None
        # What each job here that the restart would cut off is called, as last looked.
        self.restart_waits_for: list[str] = []
        # This process is that restart, and the update still restarts the agent: jobs
        # that need the agent wait a moment longer.
        self.restart_finishing = False
        # Machine -> whether its Podman updates health checks in place, and when asked.
        self._podman_health: dict[str, tuple[bool, float]] = {}
        self.demo_copies: dict[str, bytes] = {}  # the demo writes no files
        self.removed = False  # the cluster told this node that it was removed
        self._exports: dict[str, tuple[str, str, float]] = {}  # ticket -> volume, node, until
        self.copies = copying.UnderWay()  # what this node delivers or receives now
        if demo:
            from opstend.demo import config as demo_config
            from opstend.demo import fixtures
            from opstend.demo.onboarding import DemoRunner, no_ping

            self.demo_runner: Runner = DemoRunner(self.store, demo_delay * 0.3)
            self._no_ping = no_ping

            fixtures.load(self.store)
            demo_config.load(self.store, self.vault)  # the tab Settings and secrets
            if scale:
                from opstend.demo import scale as large

                large.grow(self.store, scale)
            self.integrations = Integrations()
            self.machines = Machines({}, list, dict, None)
            self.backend: actions.Backend = actions.DemoBackend(self.store, demo_delay)
        else:
            self.integrations = Integrations.from_config(config)
            self.machines = Machines(
                self.integrations.linux,
                lambda: self.store.list("node"),
                lambda: json.loads(self.store.meta("peers") or "{}"),
                self.identity.client_context if self.identity is not None else None,
                partial(machine_off.switched_off, self),
            )
            self.backend = actions.LiveBackend(
                self.store,
                self.integrations.compute,
                lambda: {src.id: src for src in network_modules.sources(self)},
                self.machines,  # type: ignore[arg-type]
            )
        backends.CONTEXT["proxmox"] = self.proxmox_clients
        backends.CONTEXT["entry_only"] = lambda workload: entry_ports.entry_only(
            self.store, self.adapters(), workload
        )
        actions.register(self.registry, self.store, self.backend)
        self.registry.register(directory_setup.Setup(self))
        self.registry.register(pve_on_node.AdoptOnNode(self))
        self.registry.register(pve_firewall_job.FirewallWrite(self))
        self.registry.register(unifi_firewall.UnifiFirewall(self))
        self.firewall_cleanup = pve_firewall_left.FirewallCleanup(self)
        self.registry.register(self.firewall_cleanup)
        self.registry.register(directory_reach.Reachable(self))
        self.registry.register(webauthority.Enable(self))
        self.registry.register(directory_dns.Names(self))
        self.registry.register(directory_groups.Groups(self))
        self.registry.register(directory_groups.AddGroup(self))
        self.registry.register(directory_resolver.Resolvers(self))
        proxmox_repos.register(self)
        self.registry.register(directory_vm.MakeVm(self))
        core_move.register(self)
        vault_job.register(self)
        settings_change.register(self)
        self.registry.register(directory_realm.MakeRealm(self))
        self.registry.register(directory_realm.Restore(self))
        self.registry.register(directory_backup.BackUp(self))
        self.registry.register(audit_archive.Archive(self))
        self.registry.register(directory_hosts.Enroll(self))
        self.registry.register(directory_hosts.Unenroll(self))
        self.registry.register(panel_run.PanelAction(self))
        relocate_job.register(self)
        self.images = self._images()
        self.builds = self._builder()
        self.catalog_trials = CatalogTrials(
            self.store,
            self.adapters,
            lambda: self.fleet().hosts(),
            self.host_runner,
            self.write,
            demo=self.demo,
        )
        self.catalog_trials.register(self.registry)
        # Services projects publish for OpsTend, and the look running now (if any).
        self.published = published.Finder()
        if not demo:
            published.keep_trust_root(config.data_dir)
        self.published_look: asyncio.Task[Any] | None = None
        self.catalog_assessment = CatalogAssessment(self)
        self.backend.builds = self.builds
        self.reviews = review_runner.Reviews(
            self, tools_for=review_demo.tools if self.demo else None
        )
        self.backend.reviews = self.reviews
        self.backend.images = self.images
        self.backend.remove_node = self.remove_node
        self.backend.secrets = self.secrets_action
        self.backend.entry = self.entry_action
        self.backend.emergency = partial(emergency.action, self)
        self.backend.zorec = partial(zorec_settings.switch, self)
        self.backend.model_service = partial(model_service.action, self)
        self.backend.secret_access = lambda: secretstore.keep_nodes(self)
        self.backend.client_address = partial(appaccess.client_address_problem, self)
        self.backend.vulnerability = partial(vulndata.action, self)
        self._scan_lock = asyncio.Lock()
        self._rescans: set[asyncio.Task[None]] = set()  # hosts looked at again after updates
        self.backend.router = lambda host_id: network_modules.router_for(self, host_id)
        self.backend.in_the_way = self._in_the_way
        self.backend.interrupt = self._end_for_update
        if isinstance(self.backend, actions.DemoBackend):
            self.backend.vpn = self.vpn
        if isinstance(self.backend, actions.LiveBackend):
            self.backend.node_update = self._node_update
            self.backend.restart_waits = self._restart_waits
            self.backend.uses = partial(uses.action, self)
            self.backend.carry = partial(secrets_carry.restore, self)
            self.backend.guests = partial(guests.action, self)
            self.backend.voters = lambda: list(self.raft.voters)
            self.backend.consensus = self.raft
            self.backend.pull = self.pull_volume
            self.backend.write = self.write
            self.backend.vault = self.vault
            self.backend.vpn = self.vpn
            self.backend.progress = self.engine.progress
            self.backend.audit = self.audit.record
        self._policy_raw: tuple[str | None, str | None, str | None, str | None] | None = None
        self.governor = Governor(Policy())
        self.reconciler = Reconciler(self.governor, self.engine)
        self.probes: dict[str, list[ProbeResult]] = {}
        self._ai_raw: str | None = None
        self._ai = AISettings()
        self._providers: dict[str, Provider] = {}
        self._selection_running = False
        from opstend.api.console_api import Screens
        from opstend.onboarding.tasks import Tasks

        self.screens = Screens()
        self.tasks = Tasks(self.publish)
        self.host_changes = HostChanges(self)
        self.application_operations = operations.ApplicationOperations(self)
        self._restarts: dict[str, dict[str, int]] = {}  # workload -> container restart counts
        self._observer = outside_view.Observer()  # published ports of other computers
        self._way_out = way_out.Watch()  # whether anything gets out of this computer
        # job id -> (lane, what it touches, task)
        self._active: dict[str, tuple[str, frozenset[str], asyncio.Task[Any]]] = {}
        # The term each job it started had before: who ran side by side under an earlier
        # leader (`computers.Round`). And the ending time last told of one being ended.
        self._ran_before: dict[str, int] = {}
        self._said_end: dict[str, datetime] = {}
        # Interrupted jobs whose takeover cannot be written: rounds, job, reason.
        self._stuck: dict[str, tuple[int, Job, str]] = {}
        # The vulnerability data slot: one change of it at a time, and the key the
        # latest switch of this node replaced, for its way back (see `vulndata.use`).
        self.slot_lock = asyncio.Lock()
        self.former_key: tuple[str, dict[str, Any]] | None = None
        # Jobs an approved update ends that would not end in time: it restarts anyway.
        self._cut_anyway: set[str] = set()
        # What `_notify` remembers and could not save: it still counts.
        self._unsaved_sent: dict[str, Any] = {}
        self._jobs_since = ""
        # Why an application's account name could not move yet, said once (`seal_names`).
        self.names_held_back: dict[str, str] = {}
        # Secrets taken over from a sandbox (`refile`): what could not be done, said once,
        # and when the places of the moved ones were last looked at.
        self.refile_problems: dict[str, str] = {}
        self.refile_looked: datetime | None = None
        self.refile_unnamed: set[str] = set()  # of a sandbox, named by nothing for now
        # The term this node leads in, and when it first saw that (see _membership).
        self._leading: tuple[int, datetime] | None = None
        # When each machine was last asked what it keeps of each application
        # (`BackupOps.survey`); empty after a start, so that all are asked at once.
        self._surveyed: dict[tuple[str, str], float] = {}
        self._vpn_down_since: float | None = None
        self._vpn_enforced = 0.0
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._views_under_way: dict[str, asyncio.Task[None]] = {}
        self.web_certificate: Path | None = None  # set when the web app serves TLS
        # The file the service was started with; `web_certificate` is what is served,
        # which may be one of OpsTend's web authority instead (`cluster.webauthority`).
        self.web_certificate_file: Path | None = None
        self.web_context: Any = None  # the web port's TLS context, to renew without a restart
        # The web authority's last switch of this node, to take back; when to try again.
        self.web_before: list[tuple[Path, bytes | None]] = []
        self.web_retry_at = 0.0
        self.web_key: Path | None = None  # the key belonging to `web_certificate_file`
        self._tasks: list[asyncio.Task[Any]] = []
        self._data_missed: dict[str, list[str]] = {}  # found lost once (`gone_data`)
        # application -> (what was wanted, when to look again, failures in a row)
        self._guest_healed: dict[str, tuple[float, int]] = {}
        self._guest_network: dict[str, tuple[float, int]] = {}
        self._guest_fit: dict[str, tuple[set[tuple[str, str, int]] | None, float, int]] = {}
        self.started_at = datetime.now(UTC)
        self.engine.on_change(
            lambda job: self.publish({"type": "job", "id": job.id, "state": job.state})
        )
        self.engine.on_change(self._secrets_follow_job)
        self.engine.on_change(self._secrets_left_behind)
        self.engine.on_change(self._declined_draft_goes)
        self.audit.subscribe(lambda e: self.publish({"type": "event", "entry": e}))
        # Cut off from every leader, this node looks after its own machine only.
        self.island = island_mode.for_runtime(self)
        self._config_provider: tuple[ProviderConfig, str | None] | None = None
        if config.zorec.provider != "none":
            try:
                self._config_provider = self._from_config(config)
            except (OSError, ValueError) as exc:
                log.warning("zorec provider from the configuration is unusable: %s", exc)

    # -- first start -------------------------------------------------------

    def joining(self) -> bool:
        """A member that has not received the cluster's state yet."""
        if self.identity is None or self.store.list("user"):
            return False
        return self.identity.membership().get("founder") is False

    def fresh(self) -> bool:
        """Nobody has set this node up and it is not part of another cluster."""
        return not self.store.list("user") and not self.joining()

    def my_address(self) -> str:
        """Where this node is reached now (`cluster.addresses`)."""
        return addresses.of(self.store, self.config.node.id, self.config.node.address)

    def node_info(self, name: str) -> dict[str, Any]:
        """What this node tells a cluster about itself when it joins."""
        cfg = self.config
        return {
            "name": name,
            "address": cfg.node.address,
            "site": cfg.node.site,
            "labels": cfg.node.labels,
            "capacity": local_resources()[0].model_dump(),
            "version": __version__,
            "features": FEATURES,
            "cluster_port": int(cfg.listen.cluster.rpartition(":")[2]),
            "addresses": [cfg.node.address],
        }

    async def join_existing(self, token: str, name: str = "") -> None:
        """Enroll into another cluster; the next start switches over to it."""
        if name and not setup.NODE_NAME.fullmatch(name):
            raise ValueError("names use letters, digits and '-'")
        ClusterCA.parse_token(token)  # refuse typos before touching the network
        node_id = f"node-{name}" if name else self.config.node.id
        await setup.stage_join(
            self.data_dir, token, node_id, self.node_info(name or self.config.node.name)
        )
        if name:
            setup.choose_node_name(self.data_dir, name)
        # choose_node_name must be stored before the staging directory counts as ready.
        setup.mark_ready(self.data_dir)
        self.audit.record("setup", "cluster.join", f"node/{node_id}")

    async def _watch_restart(self) -> None:
        """Tell the web app at once when a self-update is about to restart this service.

        Leading, list the running jobs that the restart would cut off (`selfupdate.hold`):
        the update lets them finish first, for a while. New ones wait (see `dispatch`).
        Any other node lists the copies it is part of: it cuts off the leader's jobs.
        """
        found = self._read_restart()
        holds = self.data_dir / selfupdate.HOLDS
        held: list[dict[str, str]] = []
        try:
            if found is not None:
                leads = self.raft.role == Role.LEADER
                held = self._cut_off_by_restart() if leads else self._copies_under_way()
                selfupdate.hold(holds, held)
                if held:
                    found = {**found, "jobs": len(held)}
            else:
                holds.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("could not list the jobs a restart would cut off: %s", exc)
        self.restart_waits_for = [job["title"] for job in held]
        if found != self.restart_announced:
            self.restart_announced = found
            # Without a version: the update gave up, and nothing restarts.
            self.publish({"type": "restart", **(found or {"version": None})})

    def _read_restart(self) -> dict[str, Any] | None:
        """The restart announced, unless this process is that restart: then the update
        only confirms it and restarts the agent, and new jobs still wait for that."""
        found: dict[str, Any] | None = selfupdate.announced()
        self.restart_finishing = (
            found is not None and datetime.fromisoformat(found["at"]) < self.started_at
        )
        return None if self.restart_finishing else found

    def _cut_off_by_restart(self) -> list[dict[str, str]]:
        """The jobs running here that would not carry on after a restart. Never one that
        is updating OpsTend itself: the restart would wait for the job that waits for it."""
        out = []
        for job_id in self._active:
            if job_id in self._cut_anyway:
                continue
            job = self.engine.get(job_id)
            if any(
                s.action == "opstend.self_update" and s.state == StepState.RUNNING
                for s in job.steps
            ):
                continue
            if not self.engine.survives_restart(job):
                out.append({"id": job.id, "title": str(job.title)})
        return out

    def _copies_under_way(self) -> list[dict[str, str]]:
        """What this node delivers to or receives from another one now."""
        out = {}
        for volume in self.copies.volumes():
            ident = volume
            if volume.startswith("backup:"):  # backup:<application>/<backup>/<volume>
                ident = volume.removeprefix("backup:").split("/")[0]
            name = str((self.store.get("workload", ident) or {}).get("name") or ident)
            out[ident] = {"id": ident, "title": tr("copying the data of {name}", name=name)}
        return list(out.values())

    def _restart_waits(self, node_id: str) -> list[str] | None:
        """For the step that updates a node: what its announced restart waits for.
        None where no restart of this node is announced, as far as this one knows: a node
        says so with its heartbeat (an earlier version does not), and what it said last
        no longer counts once it went silent."""
        if node_id != self.config.node.id:
            node = self.store.get("node", node_id) or {}
            heard = node.get("last_seen")
            if not heard or datetime.now(UTC) - datetime.fromisoformat(str(heard)) > SUSPECT_AFTER:
                return None
            waits = node.get("restart_waits")
            return list(waits) if isinstance(waits, list) else None
        if self.restart_announced is None:
            return None
        return list(self.restart_waits_for)

    def _in_the_way(self, node_id: str) -> tuple[list[str], list[str]]:
        """What a restart of OpsTend on this node would cut off: the titles of the jobs
        running, and of those approved that have not started. Jobs run on the leader."""
        if node_id != (self.raft.leader_id or self.config.node.id):
            return [], []
        running: list[str] = []
        approved: list[str] = []
        for job in reversed(self.engine.list(open_only=True)):
            if self.engine.survives_restart(job):
                continue
            title = i18n.stored(job.title, job.i18n.get("title"))
            if job.state in (JobState.RUNNING, JobState.VERIFYING):
                running.append(title)
            elif job.state == JobState.SCHEDULED:
                approved.append(title)
        return running, approved

    async def _end_for_update(self, update: Job, ids: list[str]) -> None:
        """End the jobs a person agreed to interrupt for this update (#839). Those that
        have not ended after `END_WAIT` do not hold the restart: it cuts them off."""
        under_way = (JobState.RUNNING, JobState.VERIFYING)
        for job_id in ids:
            with contextlib.suppress(JobError):  # it ended meanwhile
                await self.engine.end(job_id, update.approved_by or update.requested_by)
        loop = asyncio.get_running_loop()
        until = loop.time() + actions.END_WAIT
        while (left := {i for i in ids if self.engine.get(i).state in under_way}) and (
            loop.time() < until
        ):
            await asyncio.sleep(1)
        self._cut_anyway |= left

    def _held_up_incidents(self) -> list[Incident]:
        """A job that still runs and has kept more than one update of OpsTend from
        restarting (#839)."""
        recent = datetime.now(UTC) - timedelta(days=30)
        held: dict[str, int] = {}
        for doc in self.store.where("job", "state", JobState.FAILED):
            if datetime.fromisoformat(doc["updated_at"]) < recent:
                continue
            job = Job.model_validate(doc)
            for step in job.steps:
                for title in set(step.output.get("in_the_way") or []):
                    held[title] = held.get(title, 0) + 1
        return [
            Incident(
                f"job-holds-updates:{job.id}",
                job.target,
                trn(
                    "The job “{job}” has kept OpsTend from updating {count} time",
                    "The job “{job}” has kept OpsTend from updating {count} times",
                    job=job.stored_text("title"),
                    count=count,
                    by="count",
                ),
                tr("It is still running. End it on its page, or wait until it is done."),
                Severity.MEDIUM,
                "needs_operator",
                job.id,
            )
            for job in self.engine.list(open_only=True)
            if job.state in (JobState.RUNNING, JobState.VERIFYING)
            and (count := held.get(str(job.title)[: selfupdate.TITLE_CUT], 0)) > 1
        ]

    def _held_for_restart(self, job: Job) -> bool:
        """A restart is announced that would cut this job off: it starts afterwards."""
        return bool(
            self.restart_announced or self.restart_finishing
        ) and not self.engine.survives_restart(job)

    def request_restart(self) -> None:
        self.restart_requested = True
        if self.restart_hook is not None:
            self.restart_hook()

    @staticmethod
    def _from_config(config: Config) -> tuple[ProviderConfig, str | None]:
        z = config.zorec
        kind = {"local": Kind.OLLAMA}.get(z.provider, Kind(z.provider))
        cfg = ProviderConfig(
            id="config",
            label=z.label or z.provider,
            kind=kind,
            url=z.url,
            model=z.model,
            local=z.local if z.local is not None else kind in (Kind.OLLAMA,),
            context_tokens=z.context_tokens,
            ca_pem=Path(z.ca_file).read_text() if z.ca_file else None,
        )
        return cfg, read_secret(z.api_key_file)

    # -- adapters built with AI --------------------------------------------

    def forge_of(self, repository: str) -> forges.Source | None:
        """The registered forge of a repository (its token, certificate), or None for a
        public one on GitHub, GitLab.com or Codeberg. A forge of your own that was not
        registered raises RuntimeError with what to do."""
        try:
            return forges.resolve(self.store, repository)[1]
        except ValueError as exc:
            raise RuntimeError(i18n.said(exc)) from exc

    def _images(self) -> built.Images:
        """Images built from source, and carrying them to the hosts that need them."""
        from opstend.builder import image

        async def build(
            runner: Runner, request: image.Request, containerfile: str | None, host_id: str
        ) -> image.Outcome:
            async def fetch_source(
                on: Runner, host: str, body: str, source: forges.Source
            ) -> Result:
                return await forges.fetch(self, on, host, body, source)

            return await image.build(
                runner,
                request,
                containerfile,
                host_id,
                service=vulndata.client(self),
                fetch_source=fetch_source,
                dns=directory_resolver.container_dns(self.store, host_id),
            )

        extra: dict[str, Any] = {"build": build}
        if self.demo:
            from opstend.demo.builder import demo_containerfile, demo_image_build

            extra = {"build": demo_image_build, "fetch_file": demo_containerfile}

        def runner(host_id: str) -> Runner | None:
            if self.demo:
                return self.demo_runner
            return self.machines[host_id].runner if host_id in self.machines else None

        def node_of(host_id: str) -> str | None:
            found = next((n for n in self.store.list("node") if n.get("host_id") == host_id), None)
            return str(found["id"]) if found else None

        return built.Images(
            store=self.store,
            write=self.write,
            runner=runner,
            node_of=node_of,
            pull=None if self.demo else self.pull_volume,
            readiness=lambda: built.readiness(self),
            forge_readiness=lambda: built.readiness(self, built.FORGES_FEATURE),
            private_readiness=lambda: built.readiness(self, built.PRIVATE_FEATURE),
            forge_of=self.forge_of,
            hosts=None if self.demo else (lambda: self.fleet().hosts()),
            **{"fetch_file": sources.fetch_file, **extra},
        )

    def _builder(self) -> Builder:
        trial: dict[str, Any] = {}
        if self.demo:
            from opstend.demo.builder import DemoWriter, demo_trial

            self._demo_writer: Provider = DemoWriter()
            trial = {"trial": demo_trial(self.demo_delay)}

        def runner(host_id: str) -> Runner | None:
            if self.demo:
                return self.demo_runner
            return self.machines[host_id].runner if host_id in self.machines else None

        return Builder(
            store=self.store,
            write=self.write,
            audit=self.audit,
            provider=lambda: self.writer_model()[0],
            hosts=lambda: self.fleet().hosts(),
            runner=runner,
            is_leader=lambda: self.raft.role == Role.LEADER,
            stopped=lambda: self.policy.kill_switch,
            publish=self.publish,
            images=self.images,
            release=None if self.demo else sources.release,
            **trial,
        )

    def writer_model(self) -> tuple[Provider | None, str]:
        """The model that would write adapters, or the reason there is none."""
        if not self.ai.allowed(Capability.ADAPTERS):
            return None, tr("Drafting adapters is turned off in the AI settings.")
        provider = self._demo_writer if self.demo else self.provider
        if provider is None:
            return None, tr("No language model is available. Set one up under AI settings.")
        if provider.config.context_tokens < MIN_CONTEXT:
            return None, trn(
                "The model's window of {tokens} token is too small to write adapters; {minimum} "
                "are needed.",
                "The model's window of {tokens} tokens is too small to write adapters; {minimum} are needed.",
                tokens=provider.config.context_tokens,
                minimum=MIN_CONTEXT,
                by="tokens",
            )
        return provider, ""

    # -- state -----------------------------------------------------------

    def adapters(self) -> dict[str, Adapter]:
        """Curated adapters plus those drafted or approved in this cluster. A version of a
        built-in adapter that followed its project's release (`builder.follow`) is used only
        while it is newer than the one this OpsTend ships."""
        from opstend.builder import follow

        out = dict(self.catalog)
        taken = follow.taken_from(self.store)
        for doc in self.store.list("adapter"):
            if not follow.in_use(doc, self.catalog.get(doc["id"]), taken):
                continue
            try:
                out[doc["id"]] = stored_adapters.read(doc)
            except stored_adapters.Unreadable:
                # Not the built-in one of the same id instead: that would be another adapter.
                out.pop(doc["id"], None)
        return model_service.live_options(out)

    def unreadable_adapters(self) -> list[str]:
        """What to say of each stored adapter this version cannot keep."""
        out = []
        for doc in self.store.list("adapter"):
            try:
                stored_adapters.read(doc)
            except stored_adapters.Unreadable as exc:
                out.append(exc.reason)
        return sorted(out)

    def fleet(self) -> Fleet:
        return Fleet(self.store)

    # -- zorec ------------------------------------------------------------

    @property
    def ai(self) -> AISettings:
        """Replicated AI settings; a provider from the config file is offered when unset."""
        raw = self.store.meta("zorec")
        if raw != self._ai_raw:
            self._ai_raw = raw
            self._providers = {}
            if raw:
                self._ai = AISettings.model_validate_json(raw)
            elif self._config_provider:
                cfg = self._config_provider[0]
                self._ai = AISettings(enabled=True, providers=[cfg], active=cfg.id)
            else:
                self._ai = AISettings()
        return self._ai

    async def save_ai(self, settings: AISettings) -> None:
        await self.write({"op": "meta", "key": "zorec", "value": settings.model_dump_json()})

    def provider_for(self, cfg: ProviderConfig) -> Provider:
        cached = self._providers.get(cfg.id)
        if cached is not None and cached.config == cfg:
            return cached
        key: str | None = None
        if cfg.secret_id:
            try:
                key = self.vault.reveal(cfg.secret_id)
            except KeyError as exc:
                raise ProviderError("the API key is missing") from exc
            except MissingKey as exc:  # in OpenBao, which cannot be reached now
                raise ProviderError(str(exc)) from exc
        elif self._config_provider and cfg.id == self._config_provider[0].id:
            key = self._config_provider[1]
        provider = build_provider(cfg, key)
        self._providers[cfg.id] = provider
        return provider

    def _usable(self, provider_id: str | None) -> Provider | None:
        cfg = self.ai.usable(provider_id)
        if cfg is None:
            return None
        try:
            return self.provider_for(cfg)
        except ProviderError as exc:
            log.warning("zorec provider %s unavailable: %s", cfg.id, exc)
            return None

    @property
    def provider(self) -> Provider | None:
        return self._usable(self.ai.active)

    def zorec(self) -> Zorec:
        ai = self.ai
        caps = {c.value for c in Capability if ai.allowed(c)}
        if not ai.enabled:
            # Without a model: rules, guidance, jobs, and fixed diagnostic commands if allowed.
            caps = {Capability.GUIDE.value, Capability.PROPOSE.value} | (
                {Capability.EXECUTE.value} if ai.allowed(Capability.EXECUTE) else set()
            )
        active = self.provider
        fallback = self._usable(ai.fallback) if ai.fallback != ai.active else None
        if active is None:
            # The active model may not be used now (no permission to send data out, or it
            # is gone): the fallback is there for exactly that.
            active, fallback = fallback, None
        return Zorec(
            self.fleet(),
            self.engine,
            active,
            # Only what `POST /api/jobs` takes: the rest is prepared on its own page (#757).
            [n for n in self.registry.names() if n in actions.FREEFORM] + UI_ACTIONS,
            capabilities=caps,
            fallback=fallback,
            events=self.audit.entries(limit=40),
            run_mode=ai.execution.chat,
            kill_switch=self.policy.kill_switch,
            restart=self.restart_announced,
        )

    async def run_selection(self, user: str = "opstend") -> dict[str, Any]:
        """Test the listed models and switch when a better one passes (see zorec.selection)."""
        if self._selection_running:
            raise RuntimeError("a model search is already running")
        self._selection_running = True
        try:
            ai = self.ai
            providers: dict[str, Provider] = {}
            for cfg in ai.providers:
                with contextlib.suppress(ProviderError):
                    providers[cfg.id] = self.provider_for(cfg)
            decision = await selection.search(ai, providers)
            decision["applied"] = False
            if decision["action"] == "switch" and ai.selection.auto_switch:
                await self.save_ai(selection.apply(self.ai, decision))
                decision["applied"] = True
            history = json.loads(self.store.meta("zorec.selection") or "[]")[-9:]
            await self.write(
                {
                    "op": "meta",
                    "key": "zorec.selection",
                    "value": json.dumps([*history, decision]),
                }
            )
            self.audit.record(
                user,
                "zorec.model_search",
                "zorec",
                detail={"action": decision["action"], "best": decision["best"]},
            )
            return decision
        finally:
            self._selection_running = False

    async def _model_search(self) -> None:
        ai = self.ai
        if not (ai.enabled and ai.selection.enabled) or not self.policy.window.is_open():
            return
        history = json.loads(self.store.meta("zorec.selection") or "[]")
        if history:
            last = datetime.fromisoformat(history[-1]["ran_at"])
            if datetime.now(UTC) - last < timedelta(days=ai.selection.interval_days):
                return
        with contextlib.suppress(RuntimeError):
            await self.run_selection()

    @property
    def policy(self) -> Policy:
        """The replicated policy; followers see changes as soon as they are committed."""
        raw = self._stored_policy()
        if raw != self._policy_raw:
            self._policy_raw = raw
            self.governor.policy = stored_policy(*raw)
        return self.governor.policy

    def _stored_policy(self) -> tuple[str | None, str | None, str | None, str | None]:
        return (
            self.store.meta("policy"),
            self.store.meta(SECURITY_UPDATES),
            self.store.meta(ISLAND_BACKUPS),
            self.store.meta(OWN_UPDATE_WAIT),
        )

    async def save_policy(self, policy: Policy) -> None:
        # Newer settings are kept apart (`APART`): a node of an earlier version, during a
        # rollout, still reads the policy it knows.
        kept = policy.model_dump_json(exclude=set(APART))
        await self.write({"op": "meta", "key": "policy", "value": kept})
        timing = policy.security_updates.model_dump_json()
        await self.write({"op": "meta", "key": SECURITY_UPDATES, "value": timing})
        backups = "true" if policy.island_backups else "false"
        await self.write({"op": "meta", "key": ISLAND_BACKUPS, "value": backups})
        wait = repr(policy.own_update_wait_days)
        await self.write({"op": "meta", "key": OWN_UPDATE_WAIT, "value": wait})
        self.governor.policy = policy
        self._policy_raw = self._stored_policy()

    async def write(self, command: dict[str, Any], patience: float = 10.0) -> Any:
        """Replicate a command. During a leader change, wait and retry for up to `patience` s."""
        if self.island.cut_off:  # cut off, also when it restarted as an island (see island)
            raise NotLeader(None)
        if inflight.deposed():
            raise NotLeader(None)  # what another leader has now says nothing from here
        command = wire.plain(command)  # refused here if it could not reach the other nodes
        command = holdback.trimmed(self, command)
        holdback.hold_back(self, command)
        built.hold_back(self, command)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + patience
        while True:
            try:
                if self.raft.role == Role.LEADER:
                    return await self.raft.propose(command)
                if self.raft.leader_id:
                    result, index = await self._forward_indexed("/cluster/propose", command)
                    # Read your own writes: wait until this node has applied the entry too.
                    for _ in range(60):
                        if index is None or self.raft.last_applied >= index:
                            break
                        await asyncio.sleep(0.05)
                    return result
            except (NotLeader, TimeoutError, httpx.HTTPError):
                pass
            if loop.time() >= deadline:
                raise NotLeader(self.raft.leader_id)
            await asyncio.sleep(0.2)

    async def _forward(self, path: str, body: dict[str, Any]) -> Any:
        return (await self._forward_indexed(path, body))[0]

    async def _forward_indexed(self, path: str, body: dict[str, Any]) -> tuple[Any, int | None]:
        """Send a write or heartbeat to the current leader over mutual TLS."""
        leader = self.raft.leader_id
        peers = moved.peers(self)
        if not leader or leader not in peers or self.identity is None:
            raise NotLeader(leader)
        async with httpx.AsyncClient(verify=self.identity.client_context(leader), timeout=10) as c:
            resp = await c.post(f"{peers[leader]}{path}", json=body)
        if resp.status_code == 403:
            reason = str(resp.json().get("detail", ""))
            self._refused(reason)
            if reason != REMOVED:
                raise PermissionError(reason)  # final: asking again changes nothing
        if resp.status_code == 409 and resp.json().get("detail") == STALE_KEY:
            raise StaleKey(STALE_KEY)  # asking again with the same seal changes nothing
        if resp.status_code != 200:
            raise NotLeader(leader)
        data = resp.json()
        return data.get("result"), data.get("index")

    # -- events ----------------------------------------------------------

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def publish(self, event: dict[str, Any]) -> None:
        for q in list(self._subscribers):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(json.loads(json.dumps(event, default=str)))

    # -- loops -----------------------------------------------------------

    async def start(self) -> None:
        if not self.demo:
            self.restart_announced = self._read_restart()  # before any job starts
        if not self.demo and self.fresh():
            setup.ensure_code(self.data_dir)
            log.info("not set up yet; `sudo opstend setup-code` shows the setup code")
        if self.identity is not None:
            try:
                await self._cluster_setup()
            except JoinRefused as exc:
                self.join_refused = True  # the web server leaves its traceback out
                log.error("%s", exc)
                raise
            self._tasks.append(
                asyncio.create_task(self._loop(self._certificates, 10.0, leader_only=False))
            )
            self._tasks.append(
                asyncio.create_task(self._loop(self._tls_policy, 10.0, leader_only=False))
            )
        self._tasks.append(asyncio.create_task(self.raft.run()))
        self._tasks.append(asyncio.create_task(self._loop(self.dispatch, 1.0)))
        self._tasks.append(
            asyncio.create_task(
                self._loop(self._container_dns, CONTAINER_DNS_EVERY, leader_only=False)
            )
        )
        self._tasks.append(asyncio.create_task(self._loop(self._reconcile, 20.0)))
        if not self.demo:
            self._tasks.append(asyncio.create_task(self._loop(self._look_for_data, 300.0)))
            self._tasks.append(asyncio.create_task(self._loop(self._memory_classes, 60.0)))
            self._tasks.append(asyncio.create_task(self._loop(self._memory_events, 300.0)))
        self._tasks.append(asyncio.create_task(self._loop(self._observe_directory, 30.0)))
        self._tasks.append(asyncio.create_task(self._loop(self._membership, 10.0)))
        if not self.demo:
            self._tasks.append(asyncio.create_task(self._loop(self._save_state, 60.0)))
            self._tasks.append(
                asyncio.create_task(self._loop(self._fetch_state, 60.0, leader_only=False))
            )
            if self.config.updates.check:
                self._tasks.append(asyncio.create_task(self._loop(self._watch_releases, 600.0)))
        self._tasks.append(asyncio.create_task(self._loop(self._adopt_jobs, 5.0)))
        self._tasks.append(asyncio.create_task(self._loop(self._watch_secrets, 15.0)))
        watch_logs = partial(auditlogs.watch, self)
        self._tasks.append(asyncio.create_task(self._loop(watch_logs, auditlogs.WATCH_EVERY)))
        watch_years = partial(audit_archive.watch, self)
        self._tasks.append(asyncio.create_task(self._loop(watch_years, auditlogs.WATCH_EVERY)))
        self._tasks.append(asyncio.create_task(self._loop(self._advance_data_key, 2.0)))
        self._tasks.append(asyncio.create_task(self._loop(partial(changes.tick, self), 900.0)))
        left = partial(settings_change.tick, self)
        self._tasks.append(asyncio.create_task(self._loop(left, 900.0)))
        self._tasks.append(
            asyncio.create_task(self._loop(self._follow_data_key, 3.0, leader_only=False))
        )
        if not self.demo:
            keep = partial(own_address.keep, self)
            self._tasks.append(asyncio.create_task(self._loop(keep, 60.0, leader_only=False)))
        if not self.demo:
            self._tasks.append(
                asyncio.create_task(
                    self._loop(self._watch_restart, 2.0, leader_only=False, without_leader=True)
                )
            )
            self._tasks.append(asyncio.create_task(self._loop(self._watch_entry, 60.0)))
            # Short: an entry that starts again resumes what it had before.
            self._tasks.append(asyncio.create_task(self._loop(self._retract_entry, 5.0)))
            self._tasks.append(asyncio.create_task(self._loop(self._fit_guest_ports, 60.0)))
            self._tasks.append(asyncio.create_task(self._loop(self._heal_guest_images, 60.0)))
            self._tasks.append(asyncio.create_task(self._loop(self._fit_guest_networks, 60.0)))
            self._tasks.append(asyncio.create_task(self._loop(self._send_views, 2.0)))
        self._tasks.append(asyncio.create_task(self._loop(self._watch_model_table, 600.0)))
        self._tasks.append(asyncio.create_task(self._loop(self.builds.recover, 15.0)))
        self._tasks.append(asyncio.create_task(self._loop(self.reviews.recover, 15.0)))
        # Also without a leader: a node cut off from the others stops what it ran.
        stop = self.reviews.stop_without_lead
        self._tasks.append(
            asyncio.create_task(self._loop(stop, 1.0, leader_only=False, without_leader=True))
        )
        self._tasks.append(asyncio.create_task(self._loop(self.catalog_trials.recover, 15.0)))
        if not self.demo:
            self._tasks.append(
                asyncio.create_task(
                    self._loop(lambda: published.look_when_due(self), published.LOOK_ROUND)
                )
            )
        if not self.demo:
            self._tasks.append(asyncio.create_task(self._loop(self._notify, 30.0)))
        self._tasks.append(asyncio.create_task(self._loop(self._recover_backups, 60.0)))
        self._tasks.append(asyncio.create_task(self._loop(self._survey_backups, 600.0)))
        if not self.demo:
            self._tasks.append(
                asyncio.create_task(
                    self._loop(self._local_requests, 5.0, leader_only=False, without_leader=True)
                )
            )
            self._tasks.append(asyncio.create_task(self._loop(self._keep_emergency, 30.0)))
            self._tasks.append(asyncio.create_task(self._loop(self._keep_ai_keys, 10.0)))
            self._tasks.append(asyncio.create_task(self._loop(self._keep_person_binding, 60.0)))
            self._tasks.append(asyncio.create_task(self._loop(self._keep_sign_in, 10.0)))
            self._tasks.append(asyncio.create_task(self._loop(self._check_app_updates, 120.0)))
            self._tasks.append(asyncio.create_task(self._loop(self._collect, 60.0)))
            self._tasks.append(asyncio.create_task(self._loop(partial(follow.tick, self), 60.0)))
            self._tasks.append(asyncio.create_task(self._loop(partial(follow.own, self), 60.0)))
            again = partial(follow.rebind, self)
            self._tasks.append(asyncio.create_task(self._loop(again, 20.0)))
            look = partial(moved.tick, self)
            self._tasks.append(
                asyncio.create_task(
                    self._loop(look, moved.EVERY, leader_only=False, without_leader=True)
                )
            )
            self._tasks.append(
                asyncio.create_task(self._loop(self._collect_own, 60.0, leader_only=False))
            )
            self._tasks.append(
                asyncio.create_task(self._loop(self._read_when_asked, 3.0, leader_only=False))
            )
            self._tasks.append(asyncio.create_task(self._loop(self._vpn_watch, 10.0)))
            self._tasks.append(asyncio.create_task(self._loop(self._vpn_keys, 60.0)))
            self._tasks.append(
                asyncio.create_task(self._loop(self._watch_workloads, 30.0, leader_only=False))
            )
            self._tasks.append(asyncio.create_task(self.island.run()))
            self._tasks.append(asyncio.create_task(self._firewall_at_start()))
            self._tasks.append(
                asyncio.create_task(self._loop(self._fence, 15.0, leader_only=False))
            )
            self._tasks.append(asyncio.create_task(self._loop(self._scan, security_scan.EVERY)))
            self._tasks.append(asyncio.create_task(self._loop(self._model_search, 1800.0)))
            if self.config.discovery_subnets:
                self._tasks.append(asyncio.create_task(self._loop(self._discover, 900.0)))
            with contextlib.suppress(OSError):
                self._beacons = await discovery.listen_beacons(self._on_beacon)
        self._tasks.append(asyncio.create_task(self._loop(self._scan_when_asked, 2.0)))
        self._tasks.append(asyncio.create_task(self._loop(self._core_move_watch, 5.0)))
        if not self.demo:
            self._tasks.append(asyncio.create_task(self._loop(self._recheck_service, 60.0)))
        if self.demo:
            self._tasks.append(asyncio.create_task(self._loop(self._demo_tick, 5.0)))
        for _ in range(40):
            if self.raft.role == Role.LEADER:
                break
            await asyncio.sleep(0.05)
        if self.demo:
            await self._seed_demo_jobs()

    async def _cluster_setup(self) -> None:
        """Create or join the cluster, then serve Raft on the cluster port with mutual TLS."""
        if self.identity is None:
            return
        cfg = self.config
        token_file = Path(cfg.cluster.join_token_file)
        try:
            code = _join_code(token_file)
        except PermissionError as exc:
            if not self.identity.exists:
                # Never a cluster of its own instead: the node could not join afterwards.
                raise JoinRefused(
                    f"OpsTend may not read the join code {token_file}. Nothing was joined "
                    "and no cluster or key was created. Make the file and its folder readable "
                    "for the user of the service (opstend), or remove the file to start a "
                    "new cluster."
                ) from exc
            log.warning("may not read the join code %s; this node is a member", token_file)
            code = None
        if not self.identity.exists:
            info = self.node_info(cfg.node.name)
            if code is not None:
                try:
                    data = await self.identity.join(code, cfg.node.id, info)
                except (EnrollmentError, binascii.Error, httpx.TransportError) as exc:
                    raise JoinRefused(_not_joined(token_file, code, exc)) from exc
                self.raft.voters = list(data["voters"])
                weak = data.get("weak")
                self.raft.weak = weak if weak in self.raft.voters else None
                self.vault.reset(*_data_key(self.data_dir))
                if self.vault.main is None:  # a start of an earlier version left a key
                    self.keep_only_the_view()
                self.store.set_meta("peers", json.dumps(data["peers"]))
                with contextlib.suppress(OSError):  # /etc is read-only for the service
                    token_file.unlink()
                log.info("joined cluster; leader set has %s voters", len(data["voters"]))
            else:
                self.identity.bootstrap(cfg.cluster.name, cfg.node.id, [cfg.node.address])
                self.vault.reset(*_data_key(self.data_dir))
                log.info("created a new cluster %s", cfg.cluster.name)
        if self.identity.membership().get("founder") is False:
            # A member is set up by its cluster: no code of its own stays behind (#916).
            setup.consume(self.data_dir)
        peers = {**json.loads(self.store.meta("peers") or "{}"), **cfg.cluster.peers}
        self.identity.post_quantum = self._post_quantum_between_nodes()
        self.identity.revoked = partial(is_revoked, self.store)
        self.raft.transport = HttpTransport(
            peers, self.identity.client_context, refused=self._refused
        )
        host, _, port = cfg.listen.cluster.rpartition(":")
        connections = Connections()
        server = _QuietServer(
            config := uvicorn.Config(
                cluster_app(self, connections),
                http=connections.protocol(),
                host=host or "0.0.0.0",  # noqa: S104 - mTLS only
                port=int(port),
                log_level="warning",
                lifespan="off",
                ssl_keyfile=str(self.identity.path("node.key")),
                ssl_certfile=str(self.identity.path("node.crt")),
                ssl_ca_certs=str(self.identity.path("ca.crt")),
                ssl_cert_reqs=ssl.CERT_REQUIRED,
            )
        )
        # OpsTend's own context: TLS 1.3 and the key exchange groups (see tlsgroups).
        tlsgroups.load_cluster(config, self.identity.server_context())
        log.info("%s", tlsgroups.describe(self.identity.post_quantum, self._without_hybrid()))
        self._cluster_server = server
        self._cluster_config = config
        self._tasks.append(asyncio.create_task(server.serve()))
        self._tasks.append(asyncio.create_task(self._heartbeat()))

    async def _heartbeat(self) -> None:
        """Followers report to the leader; the leader refreshes the peer list for Raft."""
        while True:
            try:
                peers = moved.peers(self)
                if isinstance(self.raft.transport, HttpTransport):
                    self.raft.transport.peers = peers
                # Nodes that live from views are not part of the consensus.
                self.raft.learners = [
                    p
                    for p in peers
                    if p not in self.raft.voters
                    and not views.lives_from_views(self.store.get("node", p), self.raft.voters)
                ]
                if self.raft.role != Role.LEADER and self.raft.leader_id:
                    await self._forward(
                        "/cluster/heartbeat",
                        {
                            "id": self.config.node.id,
                            "version": __version__,
                            "usage": local_resources()[1].model_dump(),
                            "host_id": next(iter(self.own_hosts()), None),
                            "features": FEATURES,
                            "web": await webauthority.report(self),
                            "python": selfupdate.runtime(),
                            "update_result": selfupdate.read_result(),
                            "address_note": self.own_address_note,
                            "restart_waits": self._restart_waits(self.config.node.id),
                            "data_keys": sorted(self.vault.ring),
                            "recovery_copy": next(
                                iter(reversed(state_copies.local_names(self))), None
                            ),
                            "cert_expires": certificates.expires(self.identity).isoformat()
                            if self.identity is not None
                            else None,
                        },
                    )
            except Exception as exc:
                log.debug("heartbeat failed: %s", exc)
            await asyncio.sleep(3 if self.raft.role == Role.LEADER else 10)

    async def _node_update(self, node_id: str, version: str) -> dict[str, Any]:
        """Ask one node to update itself; the coordinated rollout calls this per wave."""
        peers = json.loads(self.store.meta("peers") or "{}")
        if node_id not in peers or self.identity is None:
            raise RuntimeError(f"no cluster address for {node_id}")
        # The node only starts the update and answers; the job waits for the version.
        async with httpx.AsyncClient(
            verify=self.identity.client_context(node_id), timeout=120
        ) as c:
            resp = await c.post(f"{peers[node_id]}/cluster/self-update", json={"version": version})
        resp.raise_for_status()
        result: dict[str, Any] = resp.json()
        return result

    async def issue_join_token(
        self, external: bool = False, trust: str = "", ttl_minutes: int = 30, job: str = ""
    ) -> str:
        ca = self.identity.ca() if self.identity else None
        if ca is None:
            raise RuntimeError("only the node that created the cluster can issue join tokens")
        address = f"{self.my_address()}:{self.config.listen.web.rpartition(':')[2]}"
        issued = ca.issue_token(ttl_minutes=ttl_minutes, address=address)
        secret = ClusterCA.parse_token(issued.token)[1]
        await self.write(
            {
                "op": "put",
                "kind": "join_token",
                "id": ClusterCA.secret_hash(issued.token),
                "data": {
                    "secret": secret.hex(),
                    "expires": issued.expires_at.isoformat(),
                    # Whoever uses this code joins as a node at another site.
                    "external": external,
                    "trust": trust,
                    # Made for a machine this job makes: it ends with the job (#1240).
                    **({"job": job} if job else {}),
                },
            }
        )
        return issued.token

    # -- moving workload data between nodes --------------------------------

    def grant_export(self, volume: str, node_id: str) -> str:
        """Allow `node_id` to copy `volume` from this machine once, within ten minutes."""
        now = time.monotonic()
        for old, (_, _, until) in list(self._exports.items()):
            if until < now:
                del self._exports[old]
        ticket = secrets.token_urlsafe(24)
        self._exports[ticket] = (volume, node_id, now + TICKET_SECONDS)
        return ticket

    def redeem_export(self, ticket: str, volume: str, node_id: str) -> bool:
        found = self._exports.get(ticket)
        if found is None or found[:2] != (volume, node_id) or found[2] < time.monotonic():
            return False
        del self._exports[ticket]
        return True

    async def _export_ticket(self, source: str, volume: str, target: str) -> str:
        if source == target:
            return ""  # a copy on one machine does not cross the network
        if source == self.config.node.id:
            return self.grant_export(volume, target)
        peers = json.loads(self.store.meta("peers") or "{}")
        if source not in peers or self.identity is None:
            raise RuntimeError(f"no cluster address for {source}")
        async with httpx.AsyncClient(verify=self.identity.client_context(source), timeout=30) as c:
            resp = await c.post(
                f"{peers[source]}/cluster/volume/grant", json={"volume": volume, "node": target}
            )
        if resp.status_code == 404:
            return ""  # an older node, which does not ask for tickets yet
        if resp.status_code != 200:
            raise RuntimeError(str(resp.json().get("detail", resp.status_code))[:500])
        return str(resp.json()["ticket"])

    async def pull_volume_here(
        self,
        volume: str,
        source: str,
        export_options: dict[str, Any],
        import_options: dict[str, Any],
        ticket: str = "",
    ) -> dict[str, Any]:
        """Copy a volume from node `source` onto this machine. `volume` is what is read there;
        `into` in the import options names where it goes here, if that differs (backups).
        One try: `copying.BrokenOff` when `source` cannot be reached or is lost on the way.
        """
        from opstend.workloads.stream import export_stream, import_stream

        into = str(import_options.get("into") or volume)
        if source == self.config.node.id:
            chunks = export_stream(volume, export_options)
            return await import_stream(into, import_options, chunks)
        peers = json.loads(self.store.meta("peers") or "{}")
        if source not in peers or self.identity is None:
            raise RuntimeError(f"no cluster address for {source}")
        timeout = httpx.Timeout(30, read=600, write=600)
        try:
            async with (
                httpx.AsyncClient(
                    verify=self.identity.client_context(source), timeout=timeout
                ) as client,
                client.stream(
                    "POST",
                    f"{peers[source]}/cluster/volume/export",
                    json={
                        "volume": volume,
                        "options": export_options,
                        "ticket": ticket,
                        "key": inflight.key(),
                    },
                ) as resp,
            ):
                resp.raise_for_status()
                with self.copies.of(into):
                    return await import_stream(into, import_options, resp.aiter_bytes())
        except httpx.TransportError as exc:
            raise copying.BrokenOff(str(exc) or type(exc).__name__) from exc
        except httpx.HTTPStatusError as exc:  # restarted since: it forgot the ticket
            raise copying.Incomplete(str(exc)) from exc
        except RuntimeError as exc:
            if copying.incomplete(str(exc)):
                raise copying.Incomplete(str(exc)) from exc
            raise

    async def pull_volume(
        self,
        target: str,
        volume: str,
        source: str,
        export_options: dict[str, Any],
        import_options: dict[str, Any],
    ) -> dict[str, Any]:
        """Ask node `target` to copy a volume from node `source`; data goes directly. When
        one of the two is away for a moment, the same copy is made again (`copying`).
        """

        def name(node_id: str) -> str:
            return str((self.store.get("node", node_id) or {}).get("name") or node_id)

        if (commands := inflight.CURRENT.get()) and commands.note is not None:
            # Both ends are sealed should another leader take the job over.
            for node_id in (source, target):
                await commands.note(node_id, COPY_LIMIT)

        try:
            return await copying.persist(
                lambda: self._pull_once(target, volume, source, export_options, import_options),
                lambda minutes: copying.not_copied(name(source), name(target), minutes),
                busy=lambda minutes: copying.still_written(name(source), name(target), minutes),
            )
        except RuntimeError as exc:
            if why := transfer.explained(str(exc)):  # said in each reader's language
                raise RuntimeError(why) from exc
            raise

    async def _pull_once(
        self,
        target: str,
        volume: str,
        source: str,
        export_options: dict[str, Any],
        import_options: dict[str, Any],
    ) -> dict[str, Any]:
        """One try, with a ticket of its own: a ticket is good for one copy."""
        await inflight.ours()  # a copy overwrites what is on the target
        try:
            return await self._pull_with_ticket(
                target, volume, source, export_options, import_options
            )
        except httpx.TransportError as exc:
            raise copying.BrokenOff(str(exc) or type(exc).__name__) from exc

    async def _pull_with_ticket(
        self,
        target: str,
        volume: str,
        source: str,
        export_options: dict[str, Any],
        import_options: dict[str, Any],
    ) -> dict[str, Any]:
        ticket = await self._export_ticket(source, volume, target)
        if target == self.config.node.id:
            return await self.pull_volume_here(
                volume, source, export_options, import_options, ticket
            )
        peers = json.loads(self.store.meta("peers") or "{}")
        if target not in peers or self.identity is None:
            raise RuntimeError(f"no cluster address for {target}")
        async with httpx.AsyncClient(
            verify=self.identity.client_context(target), timeout=7200
        ) as c:
            resp = await c.post(
                f"{peers[target]}/cluster/volume/pull",
                json={
                    "volume": volume,
                    "source": source,
                    "export": export_options,
                    "import": import_options,
                    "ticket": ticket,
                    "key": inflight.key(),
                },
            )
        if resp.status_code != 200:
            detail = str(resp.json().get("detail", resp.status_code))[: transfer.PASSED_ON]
            if resp.status_code == 503:  # it lost the source, or is busy
                busy = copying.BUSY_HEADER in resp.headers
                raise (copying.Busy if busy else copying.BrokenOff)(detail)
            if transfer.from_older_node(detail):

                def name(node_id: str) -> str:
                    return str((self.store.get("node", node_id) or {}).get("name") or node_id)

                raise RuntimeError(
                    tr(
                        "{source} could not read the data, and {target} runs an older version "
                        "of OpsTend that cannot say why. Update {target} and try again, or read "
                        "the reason in the log of OpsTend on {source}.",
                        source=name(source),
                        target=name(target),
                    )
                )
            raise (copying.Incomplete if copying.incomplete(detail) else RuntimeError)(detail)
        result: dict[str, Any] = resp.json()
        return result

    # -- adding hosts, integrations and the site VPN -----------------------

    async def join_token(self, external: bool = False, trust: str = "", *, job: str = "") -> str:
        """A one-time join token; only the founding node can sign, so ask it if needed.
        With `job` it counts only while that job is under way."""
        if self.demo:
            return "opstend1.demo.demo"
        if self.identity is not None and self.identity.ca() is not None:
            return await self.issue_join_token(external, trust, job=job)
        peers = json.loads(self.store.meta("peers") or "{}")
        if self.identity is None:
            raise RuntimeError("this node has no cluster identity")
        for node_id, url in peers.items():
            if node_id == self.config.node.id:
                continue
            with contextlib.suppress(httpx.HTTPError):
                async with httpx.AsyncClient(
                    verify=self.identity.client_context(node_id), timeout=10
                ) as c:
                    resp = await c.post(
                        f"{url}/cluster/join-token",
                        json={"external": external, "trust": trust, "job": job},
                    )
                if resp.status_code == 200:
                    return str(resp.json()["token"])
        raise RuntimeError("the node that created the cluster is not reachable")

    def local_addresses(self) -> list[str]:
        """Addresses of the nodes in your own network (external ones reach them)."""
        out = []
        for n in local_nodes(self.fleet().nodes()):
            with contextlib.suppress(ValueError):
                out.append(str(ipaddress.IPv4Address(n.address)))
        return out

    def web_addresses(self) -> list[str]:
        """Those of them whose web app other machines reach."""
        inside = {str(n.get("address")) for n in self.store.list("node") if _web_inside_only(n)}
        return [a for a in self.local_addresses() if a not in inside]

    def node_names(self, *, exclude: str = "") -> set[str]:
        nodes = [node for node in self.store.list("node") if node["id"] != exclude]
        return {n["name"] for n in nodes} | {n["id"].removeprefix("node-") for n in nodes}

    def node_by_name(self, name: str) -> dict[str, Any] | None:
        return next((n for n in self.store.list("node") if n["id"] == f"node-{name}"), None)

    def runner_for(self, node_id: str) -> Runner:
        """The agent of a cluster node (this one or another over mutual TLS)."""
        if self.demo:
            return self.demo_runner
        if node_id == self.config.node.id:
            from opstend.agent import AgentRunner

            return AgentRunner()
        node = self.store.get("node", node_id)
        if node is None or not node.get("host_id") or node["host_id"] not in self.machines:
            raise ConnectionError(f"{node_id} does not manage its machine")
        return self.machines[node["host_id"]].runner

    def host_runner(self, host_id: str) -> Runner | None:
        """The runner of a managed Linux host, or None where nothing real runs (the demo)
        or OpsTend does not manage the machine."""
        if self.demo or host_id not in self.machines:
            return None
        return self.machines[host_id].runner

    def load_vpn(self) -> Vpn | None:
        doc = self.store.get("vpn", VPN_DOC)
        return Vpn.model_validate(doc) if doc else None

    def vpn(self) -> SiteVpn:
        async def save(doc: Vpn) -> None:
            await self.write(
                {"op": "put", "kind": "vpn", "id": doc.id, "data": doc.model_dump(mode="json")}
            )

        return SiteVpn(
            self.load_vpn,
            save,
            self.vault,
            self.write,
            self.runner_for,
            lambda: self.fleet().nodes(),
            verify_seconds=3 if self.demo else 45,
            psk_verify_seconds=3 if self.demo else 150,
            psk_pause=0.1 if self.demo else 5,
        )

    async def vpn_defaults(self, ping_used: bool = True) -> dict[str, Any]:
        """The best hub, its reasons, a free virtual address and the networks behind it."""
        nodes = self.fleet().nodes()
        local = local_nodes(nodes)
        facts: dict[str, dict[str, Any]] = {}
        for n in local:
            try:
                facts[n.id] = await asyncio.wait_for(link_facts(self.runner_for(n.id)), 15)
            except Exception as exc:
                log.debug("no link facts for %s: %s", n.id, exc)
        ranked = rank_hubs(nodes, facts, list(self.raft.voters))
        usable = [c for c in ranked if c["usable"]]
        if not usable:
            raise RuntimeError("no healthy node in the local network can run the VPN")
        hub = usable[0]
        fleet = self.fleet()
        used = {n.address for n in nodes} | {c.ip for c in fleet.clients() if c.ip}
        used |= {ip for g in fleet.guests() for nic in g.nics for ip in nic.ips}
        hub_lan = lan_of(hub["address"])
        vip = None
        if ping_used:
            check = self._no_ping if self.demo else ping
            vip = f"{await free_address(hub_lan, used, check)}/24"
        networks = sorted({lan_of(n.address) for n in local})
        in_use = networks + [n.subnet for n in fleet.networks() if n.subnet]
        return {
            "hub": hub,
            "candidates": ranked,
            "vip": vip,
            "networks": networks,
            "in_use": in_use,
            "names": {n.id: n.name for n in nodes},
        }

    async def vpn_status(self) -> dict[str, Any]:
        vpn = self.load_vpn()
        if vpn is None:
            return {}
        return await asyncio.wait_for(status_on(self.runner_for(vpn.hub_node)), 20)

    def proxmox_clients(self) -> list[Any]:
        """The API clients of every Proxmox system OpsTend has (for the runtimes that need
        them, `workloads.backends.CONTEXT`)."""
        self.refresh_integrations()
        return list(self.integrations.proxmox)

    def proxmox_adapter(self, cluster_id: str) -> Any:
        self.refresh_integrations()
        return self.integrations.compute.get(f"pve:{cluster_id}:")

    def proxmox_adapter_for(self, host_id: str) -> Any:
        from opstend.adapters.proxmox import Proxmox

        self.refresh_integrations()
        for prefix, adapter in self.integrations.compute.items():
            if host_id.startswith(prefix) and isinstance(adapter, Proxmox):
                return adapter
        # OpsTend on the Proxmox VE server itself: the host is one of the system's nodes.
        if found := pve_on_node.node_of(self.store, host_id):
            system = self.integrations.compute.get(f"pve:{found[0]}:")
            return system if isinstance(system, Proxmox) else None
        return None

    def refresh_integrations(self) -> None:
        if not self.demo:
            self.integrations.refresh(self.store.list("integration"), self.vault.reveal)

    async def _watch_workloads(self) -> None:
        """Check the applications on this node's own machine (see selfmanage.workloads)."""
        if self.island.cut_off:
            return  # the island checks them and keeps the results on this machine
        if self.raft.role == Role.LEADER:
            await self._forget_forwarder_notes()
        mine = set(self.own_hosts())
        wanted = set()
        # Also of applications whose machine this node does not watch: a virtual machine
        # has its forwarders on the server.
        for doc in self.store.list("workload"):
            if doc.get("state") in app_health.WATCHED:
                await self._mend_forwarders(Workload.model_validate(doc), mine)
            if (
                doc.get("runtime") == "proxmox-lxc"
                and doc.get("host_id") in mine
                and doc.get("state") in (*app_health.WATCHED, WorkloadState.STOPPED)
            ):
                await self._mend_secrets(Workload.model_validate(doc))
        history: list[Job] | None = None
        records, present = self._outside_records()
        # A sandbox rests in "testing": there only a job under way means it is worked on.
        working = (JobState.RUNNING, JobState.VERIFYING)
        jobs = [j for j in self.engine.list(open_only=True) if j.state in working]
        touched = {target for j in jobs for target in self._touches(j)}
        for doc in self.store.list("workload"):
            sid = app_health.service_id(str(doc.get("id")))
            resting = doc.get("state") == WorkloadState.TESTING
            if (
                doc.get("host_id") in mine
                and doc.get("state") in BUSY
                and (not resting or f"workload/{doc.get('id')}" in touched)
            ):
                # A job works on it: nothing to check, and no alarm. What its restarts
                # said stays.
                kept = self.store.get("service", sid)
                if kept and (kept.get("restarts") or kept.get("recovered")):
                    wanted.add(sid)
                    quiet = {**kept, "health": Health.MAINTENANCE, "checks": [], "detail": ""}
                    if quiet != kept:
                        await self.write({"op": "put", "kind": "service", "id": sid, "data": quiet})
                continue
            if doc.get("host_id") in mine and doc.get("state") == WorkloadState.STOPPED:
                await self._stopped_but_running(doc)
                continue
            if doc.get("host_id") not in mine or doc.get("state") not in app_health.WATCHED:
                continue
            w = Workload.model_validate(doc)
            wanted.add(sid)
            try:
                found, counts = await app_health.check(
                    w, self.machines[w.host_id or ""].runner, self._restarts.get(w.id, {})
                )
            except Exception as exc:  # the next round tries again
                log.warning("checking %s failed: %s", w.id, exc)
                continue
            self._restarts[w.id] = counts
            if found.unchecked and await self._podman_updates_health(w.host_id or ""):
                found.unchecked = []  # its agent does that in place when it starts
            if self._forwarders_given_up(w):
                said = tr(
                    "Its forwarders do not stay up, although they were made again several times."
                )
                found.detail = i18n.joined([found.detail, said], " ") if found.detail else said
                if found.result == ProbeResult.HEALTHY:
                    found.result = ProbeResult.DEGRADED
            if first_setup.waits(doc):
                await self._look_setup(w)
            previous = self.store.get("service", sid)
            if history is None:  # read once a round, not once for each application
                history = self.engine.list()
            entry = app_health.record(w, found, previous)
            seen = outside_view.of_host(records, self._on_host(w.host_id or ""), present)
            entry.outside = seen.get(w.id, {})
            host = name_of(self.store, w.host_id or "")
            outside_view.tell(entry, self._node_labels(), host, outside_view.all_silent(seen))
            data = self._followed(w, entry, previous, history)
            if data != previous:
                await self.write({"op": "put", "kind": "service", "id": sid, "data": data})
        for old in self.store.list("service"):
            # Stopped, removed or moved away: no stale alarms from this node.
            if old.get("workload_id") and old.get("host_id") in mine and old["id"] not in wanted:
                await self.write({"op": "delete", "kind": "service", "id": old["id"]})
        if self.raft.role == Role.LEADER:
            await self._tell_recovered()
        await self._look_outside(mine, touched)
        await self._look_at_the_way_out()

    def _on_host(self, host_id: str) -> list[str]:
        return [d["id"] for d in self.store.list("workload") if d.get("host_id") == host_id]

    def _node_labels(self) -> dict[str, str]:
        return {n["id"]: str(n.get("name") or n["id"]) for n in self.store.list("node")}

    def _outside_records(self) -> tuple[list[dict[str, Any]], set[str]]:
        """What the nodes saw of published ports, and the nodes whose word counts."""
        present = {n["id"] for n in self.store.list("node") if n.get("state") == NodeState.HEALTHY}
        return self.store.list(outside_view.KIND), present

    def _silent_hosts(self) -> list[Incident]:
        """One incident for a computer of which no published port answers from outside."""
        records, present = self._outside_records()
        found = []
        for host in self.store.list("host"):
            seen = outside_view.of_host(records, self._on_host(host["id"]), present)
            if not outside_view.all_silent(seen):
                continue
            askers = {n for ports in seen.values() for port in ports.values() for n in port["by"]}
            name = name_of(self.store, host["id"])
            found.append(
                Incident(
                    f"outside:{host['id']}",
                    f"host/{host['id']}",
                    tr("Nothing on {host} answers from outside", host=name),
                    tr(
                        "No published port of its applications answers (checked from {node}). "
                        "Check the firewall of {host} and the network in between.",
                        node=", ".join(sorted(self._node_labels().get(n, n) for n in askers)),
                        host=name,
                    ),
                    Severity.MEDIUM,
                    "needs_operator",
                )
            )
        return found

    async def _look_at_the_way_out(self) -> None:
        """Whether anything gets out of the applications of this node's own computer
        (`selfmanage.way_out`); written down when it changes."""
        me = self.config.node.id
        host = str((self.store.get("node", me) or {}).get("host_id") or "")
        if not host:
            return
        watch = self._way_out
        leaving = [
            w
            for d in self.store.list("workload")
            if d.get("host_id") == host
            and (w := Workload.model_validate(d)).state == WorkloadState.RUNNING
            and w.network.egress != Egress.NONE
            and backends.traits_of(w.runtime).shares_host_ports
        ]
        why = []
        if leaving:
            forwards = way_out.ip_forward()
            if watch.held("ip_forward", not forwards):
                why.append("ip_forward")
            # Without ip_forward every bridge is off too: one cause, said once.
            if watch.held("bridge", forwards and bool(await asyncio.to_thread(forwarding.off))):
                why.append("bridge")
            if watch.held("route", not way_out.default_route()):
                why.append("route")
            if watch.read_due():
                watch.read_at = watch.clock()
                machine = self.machines.get(host)
                logs = []
                for w in leaving:
                    if machine is None or w.network.egress != Egress.ALLOWLIST:
                        continue
                    said = await machine.runner.run(
                        ["podman", "logs", "--since", "30m", f"{w.id}-egress"],
                        check=False,
                        timeout=30,
                    )
                    logs.append(f"{said.stdout}\n{said.stderr}")
                watch.proxies_silent = way_out.nothing_reached(logs, time.time())
            if watch.proxies_silent:
                why.append("proxy")
        before = self.store.get(way_out.KIND, host)
        record = {"host_id": host, "node_id": me, "why": why}
        if why and before != record:
            await self.write({"op": "put", "kind": way_out.KIND, "id": host, "data": record})
        elif not why and before:
            await self.write({"op": "delete", "kind": way_out.KIND, "id": host})

    def _no_way_out(self) -> list[Incident]:
        """One incident for a computer of whose applications nothing gets out."""
        present = {n["id"] for n in self.store.list("node") if n.get("state") == NodeState.HEALTHY}
        found = []
        for record in self.store.list(way_out.KIND):
            if record.get("node_id") not in present:
                continue
            host = str(record["host_id"])
            name = name_of(self.store, host)
            said = {
                "ip_forward": tr(
                    "{host} passes nothing on for its containers (net.ipv4.ip_forward is 0).",
                    host=name,
                ),
                "bridge": tr(
                    "A network of applications on {host} does not forward (the forwarding of "
                    "its bridge is off).",
                    host=name,
                ),
                "route": tr("{host} has no default route.", host=name),
                "proxy": tr(
                    "The outbound proxies on {host} have reached nothing for over ten minutes. "
                    "Check its connection and name resolution.",
                    host=name,
                ),
            }
            found.append(
                Incident(
                    f"way_out:{host}",
                    f"host/{host}",
                    tr("Nothing gets out of the applications on {host}", host=name),
                    i18n.joined([said[w] for w in record["why"] if w in said], " "),
                    Severity.MEDIUM,
                    "needs_operator",
                )
            )
        return found

    def _firewalled(self) -> Callable[[Workload], bool]:
        """Whether a firewall of the virtualisation may stand before an application's own
        machine: it does, or the machine's network cards are not known."""
        cards: dict[str, bool] = {}
        for guest in self.fleet().guests():
            for nic in guest.nics:
                if nic.mac:
                    cards[nic.mac.lower()] = nic.firewall
        return lambda w: cards.get(str((w.guest or {}).get("mac") or "").lower(), True)

    async def _look_outside(self, mine: set[str], touched: set[str]) -> None:
        """Ask for the published ports of applications on other computers on this node's
        wires (`selfmanage.outside_view`), and write down what changed."""
        me = self.config.node.id
        held = entry_service.guarded(self.store)
        for host, more in engines.guards(self).items():
            held[host] = [*held.get(host, []), *more]
        guards = {
            host: [(g.address, g.port, g.sources) for g in rules if g.protocol == "tcp"]
            for host, rules in held.items()
        }
        addresses = {
            d["id"]: str(d.get("address") or "")
            for d in self.store.list("host")
            if d["id"] not in mine
        }
        others = [
            Workload.model_validate(d)
            for d in self.store.list("workload")
            if f"workload/{d['id']}" not in touched
        ]
        wanted = outside_view.wanted(
            others,
            addresses,
            self.my_address(),
            guards,
            int(self.config.listen.web.rpartition(":")[2]),
            unsure=self._firewalled(),
        )
        records, present = self._outside_records()
        before = {
            d["workload_id"]: d for d in self.store.list(outside_view.KIND) if d["node_id"] == me
        }
        closed = frozenset(
            (app, port)
            for app, d in before.items()
            for port, state in d["ports"].items()
            if state == "closed"
        )
        heard = outside_view.heard_before(records, me, present)
        looked = await self._observer.look(wanted, closed, heard)
        seen = {app: ports for app, ports in looked.items() if ports}
        for app, ports in seen.items():
            said = {name: state for name, state in ports.items() if state != "unsure"}
            record = {"workload_id": app, "node_id": me, "ports": said}
            if unsure := sorted(ports.keys() - said.keys()):
                record["unsure"] = unsure  # apart: an earlier version knows no such state
            if before.get(app) != record:
                key = f"{app}:{me}"
                await self.write(
                    {"op": "put", "kind": outside_view.KIND, "id": key, "data": record}
                )
        for app in before.keys() - seen.keys():
            await self.write({"op": "delete", "kind": outside_view.KIND, "id": f"{app}:{me}"})

    async def _look_setup(self, w: Workload) -> None:
        """SSH once the first setup is finished (`first_setup.look`), not while a job
        works on the application."""
        target = f"workload/{w.id}"
        working = (JobState.RUNNING, JobState.VERIFYING)
        jobs = [j for j in self.engine.list(open_only=True) if j.state in working]
        if target in self._busy() or any(target in self._touches(j) for j in jobs):
            return
        try:
            doc = self.store.get("workload", w.id)
            runner = self.machines[w.host_id or ""].runner
            if doc and (new := await first_setup.look(w, doc, runner)):
                await self.write({"op": "put", "kind": "workload", "id": w.id, "data": new})
        except Exception as exc:  # the next round tries again
            log.warning("the first setup of %s cannot be looked at: %s", w.id, exc)

    async def _tell_recovered(self) -> None:
        """A crash made good is still a crash: written down once, in the leading node's
        audit log, which is the one people read."""
        known = json.loads(self.store.meta(RECOVERED) or "{}")
        told = dict(known)
        for entry in self.store.list("service"):
            last = entry.get("recovered") or {}
            if last.get("at", 0) > told.get(entry["id"], 0):
                told[entry["id"]] = last["at"]
                self.audit.record(
                    "opstend", "workload.restarted_after_crash", f"workload/{entry['workload_id']}",
                    detail={k: last[k] for k in ("container", "exit_code")},
                )  # fmt: skip
        if told != known:
            await self.write({"op": "meta", "key": RECOVERED, "value": json.dumps(told)})

    def _followed(
        self, w: Workload, entry: Service, previous: dict[str, Any] | None, jobs: list[Job]
    ) -> dict[str, Any]:
        """The service entry with its restarts counted (`selfmanage.restarts`), and, once
        they became rarer, what a person should know about it."""
        now = datetime.now(UTC)
        came_back = []
        for use in w.uses:
            with contextlib.suppress(Exception):  # no such service now: nothing came back
                provider = uses.provided(self, use.slot).workload
                other = self.store.get("service", app_health.service_id(provider)) or {}
                if since := other.get("healthy_since"):
                    came_back.append(datetime.fromisoformat(since))
        entry = restarts.follow(entry, previous, jobs, came_back, now)
        if entry.restarts >= restarts.FREE and entry.health != Health.OK:
            entry.detail = restarts.told(entry)
            entry.remember_texts("detail")
        return entry.model_dump(mode="json")

    async def _mend_forwarders(self, w: Workload, mine: set[str]) -> None:
        """The forwarders of an application in a guest (`guest_reach.mend`), not while a
        job works on it, and no job starts on it meanwhile."""
        target = f"workload/{w.id}"
        working = (JobState.RUNNING, JobState.VERIFYING)
        jobs = [j for j in self.engine.list(open_only=True) if j.state in working]
        if target in self._busy() or any(target in self._touches(j) for j in jobs):
            return
        now = time.monotonic()
        if self._forwarders.waits(w.id, now):
            return
        self._reviving.add(target)
        try:
            if await self._mend(w, mine):
                self._forwarders.made(w.id, now)
                log.warning("the forwarders of %s were made again", w.id)
            else:
                self._forwarders.fine(w.id, now)
        except Exception as exc:  # the next round tries again
            self._forwarders.made(w.id, now)
            log.warning("forwarders of %s not looked after: %s", w.id, exc)
        finally:
            self._reviving.discard(target)
        # A virtual machine's forwarders are on the server, its state is written by the
        # node inside it: that one reads it here.
        forwarded = (w.guest or {}).get("forwarded") or {}
        if guest_reach.publishes_on_host(w) and str(forwarded.get("host") or "") in mine:
            await self._note_forwarders(w.id, str(forwarded.get("host")))

    async def _note_forwarders(self, ident: str, host: str) -> None:
        """Note for the node inside the machine whether `host` gave up on its forwarders.
        A note that cannot be written never stops the round; it is tried again later."""
        gave_up = self._forwarders.gave_up(ident)
        noted = (self.store.get(guest_reach.GIVEN_UP, ident) or {}).get("host") == host
        now = time.monotonic()
        if gave_up == noted or now < self._note_retry.get(ident, 0.0):
            return
        command: dict[str, Any] = {"op": "delete", "kind": guest_reach.GIVEN_UP, "id": ident}
        if gave_up:
            command = {**command, "op": "put", "data": {"id": ident, "host": host}}
        try:
            await self.write(command)
        except Exception as exc:
            self._note_retry[ident] = now + NOTE_AGAIN
            log.warning("what became of the forwarders of %s is not noted: %s", ident, exc)

    def _forwarders_given_up(self, w: Workload) -> bool:
        noted = (self.store.get(guest_reach.GIVEN_UP, w.id) or {}).get("host")
        carrier = ((w.guest or {}).get("forwarded") or {}).get("host")
        return self._forwarders.gave_up(w.id) or (noted is not None and noted == carrier)

    async def _forget_forwarder_notes(self) -> None:
        """Drop the notes about applications that were removed or whose forwarders another
        server carries now."""
        for note in self.store.list(guest_reach.GIVEN_UP):
            ident = str(note.get("id"))
            doc = self.store.get("workload", ident) or {}
            carrier = ((doc.get("guest") or {}).get("forwarded") or {}).get("host")
            here = doc.get("state") not in (None, WorkloadState.REMOVED)
            if here and carrier == note.get("host"):
                continue
            try:
                await self.write({"op": "delete", "kind": guest_reach.GIVEN_UP, "id": ident})
            except Exception as exc:  # the next round tries again
                log.warning("the note about %s stays: %s", ident, exc)
                return

    async def _mend_secrets(self, w: Workload) -> None:
        """The secret files of an application's containers, looked at every ten minutes and
        not while a job works on it."""
        target = f"workload/{w.id}"
        working = (JobState.RUNNING, JobState.VERIFYING)
        jobs = [j for j in self.engine.list(open_only=True) if j.state in working]
        if target in self._busy() or any(target in self._touches(j) for j in jobs):
            return
        now = time.monotonic()
        if now - self._secrets_looked.get(w.id, -SECRETS_EVERY) < SECRETS_EVERY:
            return
        self._secrets_looked[w.id] = now
        self._reviving.add(target)
        try:
            runner = self.machines[w.host_id or ""].runner
            if written := await ProxmoxLxcBackend().mend_secrets(w, runner, self.vault):
                log.warning("secret files of %s were written again", ", ".join(written))
        except Exception as exc:  # the next look tries again
            log.warning("secret files of %s not looked after: %s", w.id, exc)
        finally:
            self._reviving.discard(target)

    async def _mend(self, w: Workload, mine: set[str]) -> bool:
        if not entry_passed.follows_publication(w):
            return await guest_reach.mend(self, w, mine)
        # Its forwarders follow what is published (#1024).
        if str(w.host_id) not in mine:
            return False
        ctx = self.entry_ctx()
        wanted = entry_service.desired(self.store, ctx.adapters()).forwarders
        before = entry_passed.made(self.store)
        if failed := await entry_passed.converge(ctx, wanted, look=w.id):
            raise RuntimeError("; ".join(failed.values()))
        return entry_passed.made(self.store) != before

    async def _podman_updates_health(self, host_id: str) -> bool:
        """Whether Podman on this machine changes a health check interval in place (5.3
        or newer); asked once an hour at most, and only when it matters."""
        known = self._podman_health.get(host_id)
        if known is not None and time.monotonic() - known[1] < 3600:
            return known[0]
        result = await self.machines[host_id].runner.run(
            ["podman", "--version"], check=False, timeout=30
        )
        can = ingress.updates_health(result.stdout) if result.code == 0 else True
        self._podman_health[host_id] = (can, time.monotonic())
        return can

    async def _stopped_but_running(self, doc: dict[str, Any]) -> None:
        """An application stored as stopped whose containers run: record the truth. It is
        never stopped from here; for a system service the reconciler offers a job. Not
        while a job works on it: a host update stores it as stopped before it stops it."""
        w = Workload.model_validate(doc)
        working = (JobState.RUNNING, JobState.VERIFYING)
        jobs = [j for j in self.engine.list(open_only=True) if j.state in working]
        if any(f"workload/{w.id}" in self._touches(j) for j in jobs):
            return
        try:
            if not await app_health.runs_anyway(w, self.machines[w.host_id or ""].runner):
                return
        except Exception as exc:  # the next round looks again
            log.warning("checking %s failed: %s", w.id, exc)
            return
        said = tr(
            "It was stopped, and its containers run again: started outside OpsTend or by a "
            "restart of its machine."
        )
        found = i18n.with_text({**doc, "state": WorkloadState.RUNNING}, "message", said)
        await self.write({"op": "put", "kind": "workload", "id": w.id, "data": found})

    async def _firewall_at_start(
        self, every: float = FIREWALL_RETRY, tries: int = FIREWALL_TRIES
    ) -> bool:
        """Once after this node started: its agent rebuilds the firewall around the
        applications on this machine (`opstend isolate`), from what is there now.

        The agent does the same when it starts itself; this covers a restart of the
        service alone. Nothing changes that a job decided: the table is built anew from
        the networks the jobs made, and building it twice gives the same table. Waits for
        the agent while it is not there (an update restarts it after the service), tries
        again when it fails, and gives up after `tries` rounds; the agent's own watch
        stays.
        """
        from opstend.workloads.plan import OPSTEND

        for _ in range(tries):
            if self.own_hosts():
                try:
                    res = await self.runner_for(self.config.node.id).run(
                        [OPSTEND, "isolate"], check=False, timeout=120
                    )
                except Exception as exc:  # the agent is restarting; try again
                    log.info("rebuilding the workload firewall must wait: %s", exc)
                else:
                    if res.code == 0:
                        log.info("workload firewall rebuilt: %s", res.stdout.strip()[-200:])
                        return True
                    log.warning(
                        "could not rebuild the workload firewall: %s",
                        (res.stderr or res.stdout).strip()[-300:],
                    )
            await asyncio.sleep(every)
        return False

    _dns_problem = ""

    async def _memory_classes(self) -> None:
        from opstend.actions import LiveBackend
        from opstend.api.memory_api import facts_of

        if isinstance(self.backend, LiveBackend):
            runners = {i: m.runner for i, m in self.backend.linux.items()}
            await memory_guard.keep(self.store, runners, self.audit.record, self.write)
            await memory_low.watch(
                self.store, self.write, partial(facts_of, self), datetime.now(UTC)
            )

    async def _memory_events(self) -> None:
        from opstend.actions import LiveBackend

        if isinstance(self.backend, LiveBackend):
            runners = {i: m.runner for i, m in self.backend.linux.items()}
            await memory_events.keep(
                self.store, runners, self.audit.record, self.write, time.time()
            )

    async def _container_dns(self) -> None:
        """On a Proxmox host with applications of its own: the rule that lets their
        containers resolve names follows the networks (`workloads.container_dns`), also
        for those made before this version, and every change is written down."""
        from opstend.workloads.plan import OPSTEND

        if not self.own_hosts():
            return
        res = await self.runner_for(self.config.node.id).run(
            [OPSTEND, "container-dns"], check=False, timeout=200
        )
        if res.code != 0:
            return
        problem = ""
        for line in res.stdout.splitlines():
            if line.startswith(("failed: ", "blocked: ")):
                problem = line
                if line == self._dns_problem:
                    continue  # said once; the same again is not news
            self.audit.record(
                "opstend", "firewall.container_dns", f"node/{self.config.node.id}",
                detail={"changed": line},
            )  # fmt: skip
        self._dns_problem = problem  # gone: the same trouble later is news again

    async def _vpn_watch(self) -> None:
        """Move the VPN when its node fails; re-apply roles that drifted."""
        vpn = self.load_vpn()
        if vpn is None:
            return
        node = self.store.get("node", vpn.hub_node)
        loop = asyncio.get_running_loop()
        if node is None or node.get("state") != "healthy":
            # Fail over quickly, but only when the hub's agent really does not answer.
            if node is not None and node.get("state") != "down":
                try:
                    await asyncio.wait_for(status_on(self.runner_for(vpn.hub_node)), 5)
                    self._vpn_down_since = None
                    return
                except Exception as exc:
                    log.debug("VPN hub check: %s", exc)
            self._vpn_down_since = self._vpn_down_since or loop.time()
            if loop.time() - self._vpn_down_since < 15:
                return
            defaults = await self.vpn_defaults(ping_used=False)
            target = next(
                (c for c in defaults["candidates"] if c["usable"] and c["node_id"] != vpn.hub_node),
                None,
            )
            if target is None:
                return
            decision = self.governor.decide(Category.RESCHEDULE, "vpn", urgent=True)
            if decision.verdict == Verdict.RUN:
                self.governor.spend(Category.RESCHEDULE, "vpn")
                result = await self.vpn().move(target["node_id"], old_reachable=False)
                self.audit.record("opstend", "vpn.failover", "vpn/site", detail=result)
                self._vpn_down_since = None
            elif not any(j.target == "vpn/site" for j in self.engine.list(open_only=True)):
                await self.engine.preview(
                    Job(
                        title="",
                        category="network",
                        target="vpn/site",
                        reason=decision.reason,
                        requested_by="opstend",
                        steps=[
                            Step(
                                action="vpn.move",
                                params={"target": target["node_id"], "dead": True},
                            )
                        ],
                    )
                )
            return
        self._vpn_down_since = None
        if loop.time() - self._vpn_enforced < 30:
            return
        self._vpn_enforced = loop.time()
        fixed = await self.vpn().enforce()
        if fixed:
            self.audit.record("opstend", "vpn.enforce", "vpn/site", detail={"nodes": fixed})
        # Nodes elsewhere that missed the routes to a fleet service (they were down).
        if peers := await self.vpn().check_reach():
            self.audit.record("opstend", "vpn.reach", "vpn/site", detail={"peers": peers})

    def _post_quantum_between_nodes(self) -> bool:
        """Refuse classical key exchange between nodes only while every node can do the
        hybrid one (see tlsgroups); otherwise a node would lose contact.
        """
        features = [
            list(n.get("features") or [])
            for n in self.store.list("node")
            if n.get("state") != NodeState.LEFT
        ]
        return tlsgroups.strict_between(features, self.config.cluster.post_quantum == "required")

    def _without_hybrid(self) -> list[str]:
        """Names of the nodes that keep the cluster port from requiring the hybrid group,
        where it is configured to.
        """
        if self.config.cluster.post_quantum != "required":
            return []
        return [
            # One printable line in the log, whatever a node was called.
            "".join(c for c in str(n.get("name") or n.get("id")) if c.isprintable())[:40]
            for n in self.store.list("node")
            if n.get("state") != NodeState.LEFT
            and tlsgroups.FEATURE not in (n.get("features") or [])
        ]

    async def _tls_policy(self) -> None:
        """Follow the nodes' abilities: strict once all can, relaxed when one cannot."""
        if self.identity is None or getattr(self, "_cluster_config", None) is None:
            return
        strict = self._post_quantum_between_nodes()
        if strict == self.identity.post_quantum:
            return
        self.identity.post_quantum = strict
        for ctx in (*self._peer_contexts(), self._cluster_config.ssl):
            if ctx is not None:
                tlsgroups.cluster(ctx, strict)
        log.info("%s", tlsgroups.describe(strict, self._without_hybrid()))

    async def _vpn_keys(self) -> None:
        """Preshared keys of the site VPN: new ones, daily ones, after a node left."""
        if self.load_vpn() is None:
            return
        try:
            linked = await self.vpn().link_nodes()
        except Exception as exc:
            log.warning("VPN peers and their nodes: %s", exc)
            linked = []
        if linked:
            self.audit.record("opstend", "vpn.link", "vpn/site", detail={"nodes": linked})
        try:
            done = await self.vpn().keep_keys()
        except Exception as exc:  # tried again later with the same key
            log.warning("VPN preshared key: %s", exc)
            return
        if done is not None:
            self.audit.record("opstend", "vpn.psk", "vpn/site", detail=done)

    async def stop(self) -> None:
        beacons = getattr(self, "_beacons", None)
        if beacons is not None:
            beacons.close()
        server = getattr(self, "_cluster_server", None)
        if server is not None:
            server.should_exit = True
            server.force_exit = True
            await asyncio.sleep(0.2)
        for task in [
            *self._tasks,
            *(item[2] for item in self._active.values()),
            *self._views_under_way.values(),
            *self._rescans,
        ]:
            task.cancel()
        self.raft.close()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.gather(*self._tasks, return_exceptions=True), 5)
        # A running build removes its sandbox when it is cancelled.
        # So does the trial of a running review; the next leader goes on with its step.
        building = [t for t in self.builds.tasks.values() if not t.done()]
        building += [t for t in self.reviews.tasks.values() if not t.done()]
        for task in building:
            task.cancel()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.gather(*building, return_exceptions=True), 30)

    async def _loop(
        self,
        fn: Callable[[], Awaitable[None]],
        every: float,
        leader_only: bool = True,
        without_leader: bool = False,
    ) -> None:
        """Run `fn` every `every` seconds: on the leader, or (not `leader_only`) on any node
        that knows a leader; `without_leader` also while no leader is known (a cut-off
        node), for work that has to answer there too.
        """
        # Background work renders texts in English; stored templates translate on read.
        i18n.current.set(i18n.DEFAULT)
        while True:
            ran = False
            try:
                if (
                    self.raft.role == Role.LEADER
                    or without_leader
                    or (not leader_only and (self.raft.leader_id or self.identity is None))
                ):
                    ran = True
                    await fn()
            except NotLeader:  # nothing can be saved just now; the next round tries again
                # A node cut off from the cluster said so once already (selfmanage.island);
                # saying it again every round would bury what it does meanwhile.
                say = log.debug if self.island.cut_off else log.warning
                say("background task %s could not save: no majority", fn.__name__)
            except Exception:
                log.exception("background task %s failed", fn.__name__)
            # Without a leader (or the lead) nothing ran: look again soon, so that the
            # first round does not wait for a whole interval after an election.
            await asyncio.sleep(every if ran else min(every, SOON_SECONDS))

    def _touches(self, job: Job) -> frozenset[str]:
        """What a job works on. Two jobs that share anything never run at the same time."""
        if job.steps and all(
            step.action in OUTSIDE_COPIES and step.params.get("state_only") for step in job.steps
        ):
            # OpsTend's own copy: the application it names only says which node goes
            # first. Nothing of it is read or changed.
            found = set()
            for step in job.steps:
                location = step.params.get("location")
                found.add(f"state:{location}")
                if lane := locations.lane(self.store, step.action, step.params):
                    found.add(lane)
            return frozenset(found)
        found = {job.target}
        for step in job.steps:
            if step.action.startswith(("publication.", "entry.")):
                # Every entry serves every publication, and each change loads them all:
                # none of them is backed up or updated meanwhile.
                entries = entry_service.entries(self.store, dict(self.adapters()))
                found.update(f"workload/{e.id}" for e in entries)
                found.add(directory_dns.TARGET)  # both write the Directory's names
            if step.action.startswith("emergency."):
                found.add("emergency")  # the fleet-wide switch covers all gateway grants
            if workload := step.params.get("workload"):
                found.add(f"workload/{workload}")
            for other in step.params.get("workloads") or []:  # a host update stops them
                found.add(f"workload/{other}")
            if service := step.params.get("service"):
                doc = self.store.get("service", str(service)) or {}
                if doc.get("workload_id"):  # repairing a service of an application
                    found.add(f"workload/{doc['workload_id']}")
            # Internxt rotates its token with every call: one operation at a time there.
            if lane := locations.lane(self.store, step.action, step.params):
                found.add(lane)
        return frozenset(found)

    def _jobs_under_way(self) -> set[str]:
        running = {item for _lane, touched, _task in self._active.values() for item in touched}
        # A review's copy and its backup are in use while it runs, job or not.
        return running | self.reviews.touching()

    def _busy(self) -> set[str]:
        """What no new job may work on now: also what is being brought back."""
        return self._jobs_under_way() | self._reviving

    def _drop_overtaken(self) -> None:
        """Cancel what still waits for a job that another leader has had since: it can
        do nothing any more, and while it is there nothing it touches is brought back."""
        for job_id, (_lane, _touched, task) in self._active.items():
            if self.engine.taken_over(job_id) and not task.done():
                task.cancel()

    def _command_ends(self, job_id: str) -> str | None:
        """When the commands of a running job are over at the latest, in the time of the
        maintenance window; None when none is under way."""
        commands = self.engine._commands.get(job_id)
        left = commands.longest() if commands else 0.0
        if not left:
            return None
        # The next full minute, and the one said before while it still fits: else the
        # message would be written anew at every turn of a minute.
        at = (utcnow() + timedelta(seconds=left + 59)).replace(second=0, microsecond=0)
        said = self._said_end.get(job_id)
        if said and abs(at - said) <= timedelta(minutes=1):
            at = said
        self._said_end[job_id] = at
        return at.astimezone(ZoneInfo(self.policy.window.timezone)).strftime("%H:%M")

    def _interrupted(self) -> list[Job]:
        """What the leader before was running and `_adopt_jobs` has not taken up yet. Its
        target is half made: no other job may work there."""
        return [
            job
            for job in self.engine.list(open_only=True)
            if job.state in (JobState.RUNNING, JobState.VERIFYING)
            and job.term < self.raft.term
            and job.id not in self._active
        ]

    async def dispatch(self) -> None:
        """Start every due job that may run now; this is the only place jobs are started.

        What a person approved runs at once. Automatic jobs run one after another.
        Copying data takes long and holds up nothing, so backups run beside the rest.
        """
        if self.raft.role != Role.LEADER or self.island.active or self.joining():
            return
        await self._follow_policy()
        interrupted = [(job, self._touches(job)) for job in self._interrupted()]
        held = {item for _job, items in interrupted for item in items}
        kept = secretstore.load(self)
        openbao = kept.workload if kept.active and kept.provider == "managed" else ""
        running = [self.engine.get(i) for i in self._active]
        secrets = secrets_wait.Round(self.store, openbao, running, utcnow())
        round_ = computers.Round(
            self.store,
            [(job, self._active[job.id][1], self._ran_before.get(job.id, 0)) for job in running],
            interrupted,
            self.reviews.touching() | self._reviving,
            self._command_ends,
            self.config.node.id,
            self.raft.heard_lately,
        )
        # The oldest first, but before them what a restart interrupted (it has run, `term`),
        # then what people approved: they do not queue behind the rules' own jobs.
        for job in sorted(reversed(self.engine.due()), key=lambda j: (j.term == 0, j.by_policy)):
            if self.policy.kill_switch and job.approved_by == "policy":
                continue
            if job.id in self._active:
                continue
            if self._held_for_restart(job):
                if job.message != _after_restart():
                    await self.engine.retime(job.id, job.not_before, _after_restart())
                continue
            if job.message == _after_restart():
                await self.engine.retime(job.id, job.not_before, "")
            step = job.steps[0] if len(job.steps) == 1 else None
            if step and step.action in HOST_OPERATIONS and step.params.get("request_token"):
                operation = HOST_OPERATIONS[step.action]
                target = step.params.get("address") or step.params["node"]
                if not self.host_changes.granted(step.params["request_token"], operation, target):
                    await self.engine.withdraw(job.id, tr("The host management grant was revoked."))
                    continue
            touched = self._touches(job)
            taken = touched & (self._busy() | held)
            if job.term:  # also when it cannot start in this round
                held |= touched
            if taken:
                blocker = next(
                    (i for i, (_, their, _) in self._active.items() if touched & their), None
                )
                said = _behind(self.engine.get(blocker).stored_text("title") if blocker else None)
                if job.message != said:
                    await self.engine.retime(job.id, job.not_before, said)
                continue
            if _says_behind(job):
                await self.engine.retime(job.id, job.not_before, "")
            # An operation of the web app (on any controller) holds the location's lease.
            if any(
                locations.lane_taken(self.store, lane.removeprefix("storage:"))
                for lane in touched
                if lane.startswith("storage:")
            ):
                continue
            if (
                step
                and (
                    step.action == CATALOG_TRIAL
                    or (
                        step.action in HOST_OPERATIONS
                        and (
                            step.params.get("request_token") or step.action != "cluster.remove_node"
                        )
                    )
                )
                and not self.engine.preview_matches(job)
            ):
                await self.engine.withdraw(
                    job.id, tr("The target changed after the preview. Create a new preview.")
                )
                continue
            assessed = next(
                (
                    step.params
                    for step in job.steps
                    if step.action == "workload.deploy" and step.params.get("assessment")
                ),
                None,
            )
            if assessed:
                app = self.store.get("workload", assessed["workload"]) or {}
                adapter = self.adapters().get(app.get("adapter", ""))
                try:
                    if adapter is None:
                        raise JobError(tr("Adapter not found"))
                    _, selected = approved_images(
                        self.store, adapter, assessed["assessment"], assessed["host"]
                    )
                    if selected != {
                        service["name"]: service.get("image") for service in app.get("services", [])
                    }:
                        raise JobError(
                            tr("The target changed after the preview. Create a new preview.")
                        )
                except JobError as exc:
                    await self.engine.withdraw(job.id, exc.args[0])
                    continue
            if step and step.action == operations.ACTION:
                if not await self.application_operations.pending(job, step.params):
                    continue
                if job.id in self._active or touched & self._busy():
                    continue
            if all(step.action in DATA_ACTIONS for step in job.steps):
                outside = all(step.action in OUTSIDE_COPIES for step in job.steps)
                lane, limit = "outside" if outside else "copy", MAX_COPIES
            elif job.by_policy:
                lane, limit = "automatic", 1
            else:
                lane, limit = "person", MAX_PERSONAL
            lanes = [item[0] for item in self._active.values()]
            if lanes.count(lane) >= limit:
                continue
            if lane in ("copy", "outside"):
                if lanes.count("copy") + lanes.count("outside") > MAX_COPIES:
                    continue
            if why := secrets.holds(job):
                if not secrets_wait.says_waiting(job):
                    await self.engine.retime(job.id, job.not_before, why)
                continue
            if secrets_wait.says_waiting(job):
                await self.engine.retime(job.id, job.not_before, "")
            if touched & self._reviving:  # taken up while this round waited
                continue
            # Last, with no wait from here to the start: do the rules still want it?
            try:
                verdict = start_check.check(self.store, job, lambda: not reviews.old_nodes(self))
            except Exception:
                if job.message != start_check.unreadable():  # said and logged once
                    log.warning("the update rule of job %s cannot be read", job.id, exc_info=True)
                    await self.engine.retime(job.id, job.not_before, start_check.unreadable())
                continue
            if verdict:
                stop = self.engine.ask_again if verdict.ask else self.engine.withdraw
                await stop(job.id, verdict.reason)
                continue
            if job.message == start_check.unreadable():
                # Readable again. It starts in the next round: nothing may be awaited here.
                await self.engine.retime(job.id, job.not_before, "")
                continue
            # Is a computer it works on being restarted or updated, or the other way round?
            # Asked last: only a job that could start keeps a computer from later ones.
            try:
                why = round_.waits(job, touched)
            except Exception:
                if job.message != computers.unknown():
                    log.warning("the computers of job %s cannot be told", job.id, exc_info=True)
                why = computers.unknown()
            if why:
                if job.message != why:
                    await self.engine.retime(job.id, job.not_before, why)
                continue
            round_.started(job, touched)
            if computers.says(job):
                # Free now. It starts in the next round: nothing may be awaited here.
                await self.engine.retime(job.id, job.not_before, "")
                continue
            if job.id in secrets.gave_up:  # in the log, as it starts all the same
                self.audit.record("opstend", "job.secrets_wait_over", job.target, job_id=job.id)
            running.append(job)
            self._ran_before[job.id] = job.term
            task = asyncio.create_task(self.engine.run(job.id))
            self._active[job.id] = (lane, touched, task)
            task.add_done_callback(partial(self._job_done, job.id))

    async def _follow_policy(self) -> None:
        """Jobs the policy approved wait under the policy as it is **now**, not as it was
        when they were made: the kill switch pauses them, a category no longer automatic
        asks a person, and a moved maintenance window moves them.
        """
        policy = self.policy
        now = datetime.now(UTC)
        for job in self.engine.list(open_only=True):
            if job.state != JobState.SCHEDULED or not job.by_policy:
                continue
            if job.id in self._active or job.category not in Category:
                continue
            level = policy.autonomy.get(Category(job.category), Autonomy.PROPOSE)
            host_job = any(
                step.action in HOST_OPERATIONS and step.params.get("request_token")
                for step in job.steps
            )
            app_job = any(step.action == operations.ACTION for step in job.steps)
            # A review of the rule `autonomous` and the takeover of a review stored as
            # passed, with exactly its images: the policy approved them by its narrow
            # rule, which holds unless the category only reports (core.policy,
            # `reviewed`). Anything else asks a person again.
            reviewed = review_store.vouches(self.store, job) and not reviews.old_nodes(self)
            allowed = Autonomy(level) == Autonomy.AUTO or (
                reviewed and Autonomy(level) != Autonomy.OBSERVE
            )
            if (
                not allowed
                or (host_job and not self.host_changes.full_automation)
                or (app_job and not self.application_operations.full_automation)
            ):
                await self.engine.ask_again(
                    job.id, tr("The automation rules changed: this needs your approval now.")
                )
                continue
            not_before, message = job.not_before, ""
            if Category(job.category) in DISRUPTIVE and not job.urgent:
                open_now = policy.window.is_open(now)
                not_before = None if open_now else policy.window.next_open(now)[0]
            due = not_before is None or not_before <= now
            waits = _says_behind(job) or computers.says(job)
            if due and (waits or job.message == start_check.unreadable()):
                message = job.message  # still true or not: `dispatch` looks at it next
            if due and self._held_for_restart(job):
                message = _after_restart()
            if policy.kill_switch:
                message = tr("Paused: the kill switch is on.")
            if not_before != job.not_before or message != job.message:
                await self.engine.retime(job.id, not_before, message)

    def _job_done(self, job_id: str, task: asyncio.Task[Any]) -> None:
        self._active.pop(job_id, None)
        self._ran_before.pop(job_id, None)
        self._said_end.pop(job_id, None)
        if task.cancelled():
            return
        if task.exception() is not None:
            log.warning("job %s ended with an error: %s", job_id, task.exception())
            return
        job = task.result()
        patched = {
            str(step.params.get("host"))
            for step in job.steps
            if step.action == "host.patch" and step.state == StepState.DONE
        }
        # The demo marks the findings itself; real hosts are looked at again.
        if patched and isinstance(self.backend, actions.LiveBackend):
            again = asyncio.create_task(self._scan_hosts(patched))
            self._rescans.add(again)
            again.add_done_callback(self._rescans.discard)

    async def check_app_updates(self, workload_id: str) -> dict[str, Any]:
        """Look for newer versions of one application's images. Changes nothing."""
        w = Workload.model_validate(self.store.get("workload", workload_id))
        if self.demo:
            return dict(self.store.get("app_update", w.id) or {})
        if not w.host_id or w.host_id not in self.machines:
            raise RuntimeError(tr("No managed Linux host for this workload"))
        adapter = self.adapters().get(w.adapter or "")
        running = redefine.definition(w, adapter)
        newer = adapter if adapter is not None and redefine.is_newer(w, adapter) else None
        previous = self.store.get("app_update", w.id)
        found = await app_versions.find(
            w,
            running.update if running else "minor",
            Registry(),
            self.machines[w.host_id].runner,
            app_versions.AppUpdates.model_validate(previous) if previous else None,
            redefine.unpinned_images(newer) if newer else None,
        )
        if running is not None and running.build is not None:
            try:
                tagged = await sources.tags(running.build.repository)
            except (sources.SourceError, httpx.HTTPError) as exc:
                found.error = "; ".join(x for x in (found.error, str(exc)[:200]) if x)
            else:
                found.items += app_versions.from_source(
                    w, running.id, running.build.version, tagged, running.update
                )
        data = found.model_dump(mode="json")
        await self.write({"op": "put", "kind": "app_update", "id": w.id, "data": data})
        candidates.start(self, w.id)
        await self._read_notes(w, found, adapter)
        return data

    async def _read_notes(self, w: Workload, found: app_versions.AppUpdates, adapter: Any) -> None:
        """Release notes of the offered versions and advisories of the running ones (see
        `workloads.upstream`). A failure here never stops looking for new versions."""
        if self._notes_cache is None:
            self._notes_cache = upstream.Cache(
                None if self.demo else self.data_dir / "cache" / "upstream.json"
            )
        try:
            missing = vulndata.gap(self)
            notes = await upstream.lookup(
                w, found, Registry(), adapter, self._notes_cache,
                vulnerabilities=vulndata.client(self), since=missing["since"] if missing else "",
            )  # fmt: skip
            kept = self.store.get(upstream.KIND, w.id)
            notes = upstream.keep_known(
                notes, upstream.AppNotes.model_validate(kept) if kept else None
            )
        except Exception as exc:
            log.exception("could not read the release notes of %s", w.id)
            # What was read before stays; the card says why the offered versions have none.
            kept = self.store.get(upstream.KIND, w.id)
            notes = upstream.AppNotes.model_validate(kept) if kept else upstream.AppNotes(id=w.id)
            notes.problem = upstream.Problem(
                code="unreachable", detail=(str(exc) or type(exc).__name__)[:200]
            )
        data = notes.model_dump(mode="json")
        known = self.store.get(upstream.KIND, w.id)
        # Every write is an entry of the replicated log, and the notes are long: a look that
        # found nothing new writes nothing. Nothing reads the time of the last look from
        # here (the Versions card takes it from `app_update`).
        if known is not None and {**known, "checked_at": None} == {**data, "checked_at": None}:
            return
        await self.write({"op": "put", "kind": upstream.KIND, "id": w.id, "data": data})

    def adapter_update(self, w: Workload) -> tuple[redefine.AdapterUpdate | None, list[Step]]:
        """The adapter update the catalog offers for an application, and the steps of the
        job that installs it (see `workloads.redefine`)."""
        found = self.adapters().get(w.adapter or "")
        if found is None or not redefine.is_newer(w, found):
            return None, []
        doc = self.store.get("app_update", w.id) or {}
        offered = redefine.offer(
            w, found, doc.get("adapter_digests") or {}, *redefine.fleet_of(self.store)
        )
        if offered is None:
            return None, []
        own = vulndata.adapter_update_steps(self, w.id)
        if own:
            if offered.source:  # built from source again: no review vouches for that
                own[0].params["source"] = offered.source
            return offered, own
        params: dict[str, Any] = {
            "workload": w.id,
            "adapter": offered.version,
            "images": offered.images,
        }
        if offered.source:  # for the preview: what is built, from where
            params["source"] = offered.source
        return offered, [Step(action="workload.update", params=params)]

    def _runs_in_old_place(self, record: relocate.Relocation) -> bool:
        """Then "delete the old copy" is not proposed: there is none."""
        doc = self.store.get("workload", record.workload)
        return doc is not None and relocate.in_old_place(record, Workload.model_validate(doc))

    def adapter_updates(self) -> list[dict[str, Any]]:
        """Adapter updates of every application in operation, for self-management."""
        out = []
        for doc in self.store.list("workload"):
            if doc.get("environment", "production") != "production":
                continue
            if doc.get("state") != "running":
                continue
            w = Workload.model_validate(doc)
            offered, steps = self.adapter_update(w)
            if offered is not None:
                found = self.adapters().get(w.adapter or "")
                curated = found is not None and found.status == AdapterStatus.CURATED
                out.append({"workload": w.id, "offer": offered, "steps": steps,
                            "curated": curated})  # fmt: skip
        return out

    def app_check_window(self) -> timedelta | None:
        """How old the last version look of an application may be: the catalog's look
        schedule (`builder.published.LOOK`); None when a person looks only by hand."""
        hours = published.look_settings(self.store).interval_hours
        return timedelta(hours=hours) if hours is not None else None

    def _app_checks(self) -> list[str]:
        """Running production applications whose versions are looked at."""
        return [
            doc["id"]
            for doc in self.store.list("workload")
            if doc.get("environment", "production") == "production"
            and doc.get("state") == "running"
            and doc.get("updates") != "off"
        ]

    async def check_all_app_updates(self) -> None:
        """Look for newer versions of every running application now, one after the other
        (`POST /api/catalog/published/look`). One that cannot be asked does not stop the
        others."""
        for workload_id in self._app_checks():
            try:
                await self.check_app_updates(workload_id)
            except Exception:  # each application on its own; the reason is logged
                log.warning("looking for versions of %s failed", workload_id, exc_info=True)

    async def _check_app_updates(self) -> None:
        """Every application within the look schedule, one per round, to stay within
        registry limits; not at all by itself when a person looks only by hand."""
        window = self.app_check_window()
        if window is None:
            return
        stale = datetime.now(UTC) - window
        for workload_id in self._app_checks():
            known = self.store.get("app_update", workload_id)
            if known and datetime.fromisoformat(known["checked_at"]) > stale:
                continue
            await self.check_app_updates(workload_id)
            return

    def removal_plan(self, node_id: str, leaving: str = "") -> dict[str, list[str]]:
        return retire.plan(
            self.store, node_id, self.raft.voters, self.raft.leader_id, self.raft.weak, leaving
        )

    async def remove_node(self, node_id: str, leaving: str = "") -> dict[str, Any]:
        """Revoke first, so that nothing the node says counts from now on."""
        found = self.removal_plan(node_id, leaving)
        if found["blockers"]:
            raise RuntimeError(" ".join(found["blockers"]))
        await retire.revoke(self.store, self.write, node_id)
        if not self.demo:
            # At most two steps: a half vote becomes a full one before a full voter
            # leaves an even set (see cluster.quorum).
            for _ in range(3):
                if node_id not in self.raft.voters:
                    break
                for _ in range(50):  # the last change of voters may still be under way
                    if self.raft.may_change_voters:
                        break
                    await asyncio.sleep(0.2)
                step = self._voter_step([v for v in self.raft.voters if v != node_id])
                if step is None:
                    break
                await self.raft.change_voters(list(step.voters), step.weak)
        vpn = self.load_vpn()
        if vpn is not None and not self.demo:
            for peer in [p for p in vpn.peers if p.node_id == node_id]:
                await self.vpn().remove_peer(peer.name)
            # The node may know the preshared keys of the others: replace them.
            await self.vpn().renew_psks()
        result = await retire.forget(self.store, self.write, node_id, leaving)
        if isinstance(self.raft.transport, HttpTransport):
            self.raft.transport.peers.pop(node_id, None)
            self.raft.learners = [p for p in self.raft.learners if p != node_id]
        return result

    def _refused(self, reason: str) -> None:
        if reason == REMOVED and not self.removed:
            self.removed = True
            log.warning("this node was removed from its cluster; it no longer takes part")

    def _peer_contexts(self) -> list[ssl.SSLContext]:
        """Those the consensus keeps for its connections to the other nodes."""
        transport = self.raft.transport
        return transport.contexts() if isinstance(transport, HttpTransport) else []

    def reload_tls(self) -> None:
        """Use a renewed certificate for new connections, without a restart."""
        if self.identity is None:
            return
        chain = (str(self.identity.path("node.crt")), str(self.identity.path("node.key")))
        for context in (
            *self._peer_contexts(),
            getattr(getattr(self, "_cluster_config", None), "ssl", None),
        ):
            if context is not None:
                context.load_cert_chain(*chain)

    def reload_web(self) -> None:
        """Serve the web certificate that is chosen now to new connections."""
        own = self.web_certificate_file
        if own is None:
            return
        cert = webtls.served(Path(self.config.data_dir), own)
        self.web_certificate = cert or own
        if self.web_context is not None:
            key = cert.with_name("tls.key") if cert else self.web_key
            self.web_context.load_cert_chain(str(self.web_certificate), str(key))

    async def _certificates(self) -> None:
        await certificates.fetch_ca_key(self)
        await certificates.renew_if_due(self, self.config.cluster.renew_within_days)
        await webauthority.renew_if_due(self, self.config.cluster.renew_within_days)

    async def _save_state(self) -> None:
        """On the leader: a new encrypted copy of OpsTend's state when one is due."""
        if state_copies.due(self):
            await state_copies.make(self)

    async def _fetch_state(self) -> None:
        await state_copies.fetch(self)

    async def _fence(self) -> None:
        """On every node: stop old copies of applications that now run elsewhere."""
        if self.removed or not self.raft.leader_id or self.island.active:
            return  # without the cluster's current word nothing is removed
        # After an island action that is still under way, so that it cannot start again
        # what is stopped here.
        async with self.island.lock:
            for host_id in self.own_hosts():
                if host_id in self.machines:
                    runner = self.machines[host_id].runner
                    await fence.fence(self.store, self.write, host_id, runner)
                    await fence.release(self.store, host_id, runner, self._left_here)

    async def _left_here(self) -> list[str] | None:
        """The leader's current word on what left this computer, None without it."""
        if self.raft.role == Role.LEADER and self.raft.has_quorum:
            return bootgate.moved_from(self.store, self.config.node.id)
        leader = self.raft.leader_id
        peers = json.loads(self.store.meta("peers") or "{}")
        if not leader or leader not in peers or self.identity is None:
            return None
        try:
            context = self.identity.client_context(leader)
            async with httpx.AsyncClient(verify=context, timeout=10) as client:
                answer = await bootgate.question(client, peers[leader], leader)
        except Exception as exc:  # asked again in a moment
            log.warning("cannot ask what left this computer: %s", one_line(exc))
            return None
        return list(answer["apps"]) if answer.get("leader") is True else None

    async def _keep_ai_keys(self) -> None:
        """API keys of people live only as long as their membership (see ai_keys)."""
        from opstend import ai_keys

        if not self.island.active:
            await ai_keys.keep(self)

    async def _keep_person_binding(self) -> None:
        """A person's name stays with its sign-in (see person_binding)."""
        if not self.island.active:
            await person_binding.keep(self)

    async def _keep_sign_in(self) -> None:
        """The sign-in reads the Directory after a change OpsTend made (see identity.sync)."""
        from opstend.identity import sync

        if not self.island.active:
            await sync.keep(self)

    async def _keep_emergency(self) -> None:
        """Exactly one local administrator is the emergency account (see accounts)."""
        if not self.island.cut_off:
            await accounts.ensure(self, settle=2.0)

    async def _local_requests(self) -> None:
        from opstend.api import account

        # Also on a node that is cut off: a request is answered there (it says why it
        # cannot be carried out) instead of waiting for nobody.
        await account.apply_local_requests(self)

    @property
    def notification_channel(self) -> notify.Channel:
        raw = self.store.meta(notify.CONFIG)
        return notify.Channel.model_validate_json(raw) if raw else notify.Channel()

    def notification_token(self) -> str | None:
        try:
            return self.vault.reveal(notify.TOKEN_SECRET)
        except KeyError:
            return None

    def approval_key(self) -> str | None:
        try:
            return self.vault.reveal(approval_links.KEY_SECRET)
        except KeyError:
            return None

    def vapid_key(self) -> str | None:
        try:
            return self.vault.reveal(webpush.VAPID_SECRET)
        except KeyError:
            return None

    @staticmethod
    def linkable(job: Any) -> bool:
        """May this job be approved through a link? Never what needs an administrator."""
        return not actions.admin_only(job.steps)

    async def _notify(self) -> None:
        """On the leader: tell people what newly waits for them - over the channel, and
        in the browsers that asked for it.
        """
        channel = self.notification_channel
        subscriptions = [webpush.Subscription.of(d) for d in self.store.list(webpush.KIND)]
        use_channel = channel.enabled and not channel.problem()
        vapid = self.vapid_key() if subscriptions else None
        if not use_channel and not vapid:
            return
        key = self.approval_key() if channel.approve_links else None
        jobs = self.engine.list(open_only=True)
        saved_since = self.store.meta(notify.JOBS_SINCE)
        since = saved_since or self._jobs_since or datetime.now(UTC).isoformat()
        self._jobs_since = since
        items = self._attention(jobs, channel.language, channel, since)
        stored = json.loads(self.store.meta(notify.SENT) or "{}")
        state = {**stored, **self._unsaved_sent}  # what could not be saved yet counts too
        ready, remembered = notify.due(items, state, datetime.now(UTC))
        self._unsaved_sent = remembered
        ready, covered = notify.fold(items, ready, remembered)
        delivered = True
        if ready and use_channel:
            approve = self._approver(key, channel.approve_as)
            problem = ""
            try:
                for message in notify.messages(
                    notify.naming(ready, covered, items), channel, approve
                ):
                    await notify.deliver(channel, message, self.notification_token())
            except RuntimeError as exc:  # tried again next round
                log.warning("notification not delivered: %s", exc)
                delivered, problem = False, str(exc)
        if ready and vapid:
            await self._push(ready, covered, jobs, subscriptions, vapid, key, channel, since)
        if ready and delivered:
            for ident in [item.id for item in ready] + list(covered):
                remembered[ident]["sent"] = True
        if ready and use_channel:
            outcome = notify.delivery(delivered, channel, problem)
            await self.write({"op": "meta", "key": notify.DELIVERY, "value": outcome})
        if remembered != stored:
            value = json.dumps(remembered, sort_keys=True)
            await self.write({"op": "meta", "key": notify.SENT, "value": value})
        if not saved_since:
            await self.write({"op": "meta", "key": notify.JOBS_SINCE, "value": since})
        self._unsaved_sent = {}

    def _attention(
        self, jobs: list[Job], lang: str, channel: notify.Channel, since: str
    ) -> list[notify.Item]:
        """Everything there is to tell just now, in one language."""
        now = datetime.now(UTC)
        items = notify.together(
            notify.waiting(self.incidents, jobs, lang, self.linkable),
            self._review_items(lang, channel.scheduled_updates),
        )
        items += notify.sandbox_items(self._ended(), lang, now)
        items += notify.thinning_items(self.store, lang, now)
        items += notify.set_aside_items(self.store, lang)
        items += memory_events.messages(self.store, partial(name_of, self.store), lang, now)
        asked = self.store.list(agreements.KIND)
        whose = {  # the question goes to the account that has the name, no other
            name: [
                uid for uid in agreements.accounts(self.store, name)
                if person_binding.person_of(self, self.store.get("user", uid)) == name
            ]
            for name in {d["person"] for d in asked}
        }  # fmt: skip
        items += notify.agreement_items(asked, whose, lang, now)
        waiting = person_binding.waiting(self) if person_binding.enforced(self) else []
        items += notify.binding_items(waiting, person_binding.releases(self), lang, now)
        start = datetime.fromisoformat(since)
        recent = max(start, now - notify.RECENT)  # older ones are told no more
        items += notify.ended_items(self._ended_since(recent, "failed", "rolled_back"),
                                    lang, start, now)  # fmt: skip
        updates = self._ended_since(recent, "succeeded", noted="image_findings")
        if updates:
            names = {d["id"]: str(d.get("name") or d["id"]) for d in self.store.list("workload")}
            items += notify.finding_items(updates, names, lang, start, now)
        return items + notify.succeeded_items(
            self._ended_since(recent, "succeeded", may=self.engine.registry.may_tell_success),
            self.engine.registry.success_notice,
            lang,
            start,
            now,
        )

    def _ended_since(
        self,
        since: datetime,
        *states: str,
        may: Callable[[str], bool] | None = None,
        noted: str = "",
    ) -> list[Job]:
        """The jobs that ended in one of `states` since then, with `may` only those with a
        step of such an action, with `noted` only those with a step whose result holds that.
        Only those are read as jobs: a long history costs no more."""
        return [
            Job.model_validate(d)
            for d in self.store.list("job")
            if d.get("state") in states
            and datetime.fromisoformat(d["updated_at"]) >= since
            and (may is None or any(may(str(s.get("action"))) for s in d.get("steps") or []))
            and (not noted or any((s.get("output") or {}).get(noted) for s in d.get("steps") or []))
        ]

    def _approver(self, key: str | None, user: str) -> Callable[[notify.Item], str] | None:
        if not key or not user:
            return None
        return lambda item: "/approve/" + approval_links.make(key, item.job, item.fingerprint, user)

    def _ended(self) -> list[Job]:
        """The withdrawn jobs: only they can tell of a sandbox that expired unapproved."""
        return [
            Job.model_validate(d) for d in self.store.list("job") if d.get("state") == "cancelled"
        ]

    def _review_items(self, lang: str, scheduled: bool) -> list[notify.Item]:
        told = ("waits", "taken_over", "taken_back", "passed")
        found = [d for d in self.store.list(reviews.KIND) if d.get("state") in told]
        if not found:
            return []
        names = {d["id"]: str(d.get("name") or d["id"]) for d in self.store.list("workload")}
        return notify.review_items(found, names, lang, datetime.now(UTC), scheduled)

    async def _push(
        self,
        ready: list[notify.Item],
        covered: dict[str, str],
        jobs: list[Any],
        subscriptions: list[webpush.Subscription],
        vapid: str,
        key: str | None,
        channel: notify.Channel,
        since: str,
    ) -> None:
        for sub in subscriptions:
            user = self.store.get("user", sub.user)
            if user is None and not self.demo:
                await self.write({"op": "delete", "kind": webpush.KIND, "id": sub.id})
                continue
            lang = (user or {}).get("lang") or channel.language
            # Links lead back to where the person subscribed; they approve as themselves.
            own = channel.model_copy(update={"app_url": sub.origin, "language": lang})
            # The same items, in this person's language.
            wanted = {i.id for i in ready}
            everything = self._attention(jobs, lang, channel, since)
            # What concerns one person is told only in that person's browser.
            items = [
                i
                for i in everything
                if i.id in wanted
                and i.person in ("", sub.user)
                and (i.people is None or sub.user in i.people)
            ]
            items = notify.naming(items, covered, everything)
            approve = (
                self._approver(key, sub.user) if (user or {}).get("role") != "viewer" else None
            )
            for message in notify.messages(items, own, approve):
                body = {
                    "title": message["title"],
                    "body": message["message"],
                    "url": message["approve"] or message["link"] or sub.origin,
                    "urgent": message["urgent"],
                }
                try:
                    await webpush.send(sub, body, vapid)
                except webpush.Gone:
                    await self.write({"op": "delete", "kind": webpush.KIND, "id": sub.id})
                    break
                except RuntimeError as exc:
                    log.warning("push to a browser of %s not delivered: %s", sub.user, exc)
                    break

    async def _own_update(self, nodes: list[Node]) -> list[Proposal]:
        """The proposal to update OpsTend itself, and the note of what is not proposed
        again (see selfmanage.own_update)."""
        if self.demo or not self.config.updates.check:
            return []
        jobs = self.engine.list()
        was = self.store.meta(own_update.SKIP_META) or ""
        skip = own_update.declined(jobs, was)
        if skip != was:
            await self.write({"op": "meta", "key": own_update.SKIP_META, "value": skip})
        weak = self.raft.weak
        host = (self.store.get("node", weak) or {}).get("host_id") if weak else None
        return own_update.propose(
            note=releases.known(self.store.meta(releases.META)),
            nodes=nodes,
            jobs=jobs,
            wait=self.policy.own_update_wait_days,
            skip=skip,
            voters=list(self.raft.voters),
            weak=weak,
            weak_host=host if isinstance(host, str) else None,
            leader=self.raft.leader_id,
            now=datetime.now(UTC),
        )

    async def join_release(self) -> tuple[str, str]:
        """The version a new node is to install, and what to say where that is not the
        leader's."""
        have = next(
            (n.version for n in self.fleet().nodes() if n.id == self.raft.leader_id), ""
        ) or __version__  # fmt: skip
        if self.demo or not self.config.updates.check:
            return have, ""
        version, other = await asyncio.to_thread(releases.join_release, have)
        return version, releases.substituted(have, version) if other else ""

    async def check_releases(self) -> dict[str, Any]:
        """Ask now which OpsTend release is the newest."""
        record = await asyncio.to_thread(
            releases.look,
            self.config.updates.channel,
            since=releases.oldest(n.version for n in self.fleet().nodes()),
            before=releases.known(self.store.meta(releases.META)),
        )
        value = json.dumps(record, sort_keys=True)
        await self.write({"op": "meta", "key": releases.META, "value": value})
        return record

    async def _watch_releases(self) -> None:
        last = releases.known(self.store.meta(releases.META)).get("checked_at")
        if not last or datetime.now(UTC) - datetime.fromisoformat(last) >= RELEASE_CHECK:
            await self.check_releases()

    async def _adopt_jobs(self) -> None:
        """Jobs the previous leader was running when it stopped: carry on where that is
        safe, and say so plainly where it is not. One that cannot be taken up ends, so that
        its target is free again, and keeps none of the others waiting.
        """
        made_machine.resume(self)
        waiting = self._interrupted()
        self._stuck = {j.id: self._stuck[j.id] for j in waiting if j.id in self._stuck}
        self.silent_since = {
            j.id: self.silent_since[j.id] for j in waiting if j.id in self.silent_since
        }

        async def held_still(job: Job) -> bool:
            try:
                said = await silent_machine.tend(self, job)
            except Exception:
                log.exception("job %s: its machine was not looked after", job.id)
                said = None
            return await self.engine.hold(job.id, said)

        # Asked together: a machine that does not answer delays no other job.
        held = await asyncio.gather(*map(held_still, waiting), return_exceptions=True)
        for job, waits in zip(waiting, held, strict=True):
            try:
                if isinstance(waits, BaseException):
                    raise waits
                if waits:
                    continue
                try:
                    adopted = await self.engine.adopt(job.id)
                except NotStored as exc:  # no reason to end it; its target stays taken
                    log.warning("job %s is taken up in the next round: %s", job.id, exc.__cause__)
                    self._not_written(job, exc.__cause__)
                    continue
                except Exception:
                    log.exception("job %s could not be taken up; it ends", job.id)
                    adopted = await self.engine.give_up(job.id)
                self._stuck.pop(job.id, None)
                if adopted.state == JobState.FAILED:
                    await self._update_left_halfway(adopted)
                    await made_machine.look(self, adopted)
            except Exception as exc:  # not even that could be written: the next round tries
                log.exception("job %s could not be ended", job.id)
                self._not_written(job, exc)

    def _node_gone(self, node_id: str) -> bool:
        """Whether a node is down or no longer part of the fleet, so that nothing is
        waited for on it. The leader judges it, the same way it moves a node's roles."""
        if node_id in (self.config.node.id, "ssh"):
            return False
        node = self.store.get("node", node_id)
        return node is None or node.get("state") in (NodeState.DOWN, NodeState.LEFT)

    def _runner_of(self, node_id: str) -> Runner | None:
        """What asks a node about commands from before a restart; None if nothing can (a
        machine reached over SSH, a node that is gone)."""
        try:
            return self.runner_for(node_id)
        except ConnectionError:
            return None

    def _not_written(self, job: Job, why: BaseException | None) -> None:
        rounds = self._stuck.get(job.id, (0, job, ""))[0]
        reason = (str(why) or type(why).__name__)[:200]
        self._stuck[job.id] = (rounds + 1, job, reason)

    def _stuck_incidents(self) -> list[Incident]:
        """An interrupted job whose takeover could not be written for several rounds: it
        stays as it is and keeps its target, so somebody has to hear of it (#779)."""
        return [
            Incident(
                f"job-stuck:{job.id}",
                job.target,
                tr("The job “{job}” is stuck", job=job.stored_text("title")),
                tr(
                    "The node that ran it stopped, and OpsTend cannot save how it goes on: "
                    "{reason}. Until that works, no other job starts on {target}.",
                    reason=reason,
                    target=job.target,
                ),
                Severity.HIGH,
                "needs_operator",
                job.id,
            )
            for rounds, job, reason in self._stuck.values()
            if rounds >= STUCK_ROUNDS
        ]

    async def _update_left_halfway(self, job: Job) -> None:
        """An application whose update stopped with its node (a reboot in the middle) is
        not being updated any more: it shows as failed. Its data may still be closed to its
        containers (`volume_owner`); a start gives it to them first. Self-management makes
        that start (`selfmanage.resume`), unless a person ended the job or had stopped the
        application."""
        doc = self.store.get("workload", job.target.removeprefix("workload/"))
        if not job.target.startswith("workload/") or doc is None:
            return
        if doc.get("state") != WorkloadState.UPDATING:
            return
        said = tr(
            "Its update stopped halfway, when the node that ran it stopped. Start it: its "
            "data is given to its containers first. Then change or update it again."
        )
        mark: dict[str, str] = {}
        if not job.ended_by and not doc.get("keep_stopped"):
            mark = {"job": job.id, "at": datetime.now(UTC).isoformat()}
            said = (
                tr(
                    "Its update stopped halfway, when the node that ran it stopped. OpsTend "
                    "starts it by itself shortly; its data is given to its containers first. "
                    "Then change or update it again."
                )
                if self.governor.policy.autonomy.get(Category.RESTART) == Autonomy.AUTO
                else tr(
                    "Its update stopped halfway, when the node that ran it stopped. A job that "
                    "starts it waits for your approval under Jobs; its data is given to its "
                    "containers first. Then change or update it again."
                )
            )
        failed = {**doc, "state": WorkloadState.FAILED, "cut_off": mark}
        found = i18n.with_text(failed, "message", said)
        await self.write({"op": "put", "kind": "workload", "id": doc["id"], "data": found})
        # An application is only "updating" while it is switched over: any trial on a copy
        # was done by then.
        await self.engine.explain(
            job.id,
            tr(
                "The node stopped while the application was being switched over. See the "
                "application for what happens next, then try the whole job again."
            ),
        )

    async def _say_given_up(self) -> None:
        """An application that was not started by itself after all says so, and no longer
        that it will be."""
        marked = [d for d in self.store.list("workload") if d.get("cut_off")]
        jobs = self.engine.list() if marked else []
        for doc in marked:
            tries = resume.waiting(doc, jobs)
            if tries is None or not tries.exhausted:
                continue
            said = trn(
                "Its update stopped halfway, and OpsTend tried {count} time to start it "
                "without success. See its latest job under Jobs, then start it.",
                "Its update stopped halfway, and OpsTend tried {count} times to start it "
                "without success. See its latest job under Jobs, then start it.",
                by="count",
                count=tries.count,
            )
            found = i18n.with_text(doc, "message", said)
            if found != doc:
                await self.write({"op": "put", "kind": "workload", "id": doc["id"], "data": found})

    async def _send_views(self) -> None:
        """Tell the nodes that only carry out what they may know."""
        if not isinstance(self.raft.transport, HttpTransport) or self.island.active:
            return  # without its majority this leader's word is not the cluster's
        voters = list(self.raft.voters)
        sending = []
        for node in self.store.list("node"):
            before = self._views_under_way.get(node["id"])
            if views.lives_from_views(node, voters) and (before is None or before.done()):
                task = asyncio.create_task(self._send_view(node["id"], voters))
                self._views_under_way[node["id"]] = task
                sending.append(task)
        if sending:  # one behind a slow link goes on by itself; the others do not wait
            await asyncio.wait(sending, timeout=VIEW_TIMEOUT)

    async def _send_view(self, node_id: str, voters: list[str]) -> None:
        assert isinstance(self.raft.transport, HttpTransport)  # noqa: S101 - checked above
        index = self.raft.commit_index  # taken first: the view includes at least this
        request = ViewRequest(
            self.raft.term,
            self.config.node.id,
            index,
            voters,
            views.view_for(self.store, node_id),
            self.raft.history,
        )
        # A larger view gets more time, so that it also arrives over a slow link.
        size = len(json.dumps(request.data))
        try:
            await asyncio.wait_for(
                self.raft.transport.view(node_id, request),
                VIEW_TIMEOUT + size / self.raft.config.slowest,
            )
        except (TimeoutError, httpx.HTTPError, OSError) as exc:
            log.debug("no view reached %s: %s", node_id, exc)

    def keep_only_the_view(self) -> None:
        """This node lives from views now. A copy of the cluster's data and the key to
        its secrets, left from before, go - once.
        """
        if self.identity is None or not self.identity.path("data.key").exists():
            return
        self.identity.path("data.key").unlink()
        shutil.rmtree(self.identity.path("keys"), ignore_errors=True)
        self.vault.reset(DataKey.generate())  # opens nothing; never written
        for copy in (self.store, self.raft.storage):
            copy.scrub()
        log.info("this node now keeps only what it needs; its copy of the cluster's data is gone")
        self.audit.record("opstend", "node.view_only", f"node/{self.config.node.id}")

    def controller_choice(self, node_id: str, may: bool) -> list[str]:
        """What stands in the way of allowing or excluding a node as a controller."""
        nodes = {n.id: n for n in self.fleet().nodes()}
        node = nodes[node_id]
        if may and trust_of(node.labels) == Trust.MANAGED:
            return [
                tr(
                    "{name} is only managed. To let it decide, remove it and add it again "
                    "as fully trusted.",
                    name=node.name,
                )
            ]
        if may and _web_inside_only({"labels": node.labels}):
            return [_cannot_decide(node.name)]
        others = [
            n
            for n in nodes.values()
            if n.id != node_id and n.state == NodeState.HEALTHY and placement.may_vote(n)
        ]
        if not may and not others:
            return [tr("No other healthy node could take over the deciding.")]
        return []

    async def set_controller(self, node_id: str, may: bool) -> None:
        """Allow or exclude a node as a controller; the planner does the rest, one
        voter at a time.
        """
        await self.edit_node(node_id, None, may)

    async def edit_node(self, node_id: str, name: str | None, may: bool | None) -> None:
        """Change the node's display name or controller eligibility without changing its ID."""
        doc = self.store.get("node", node_id)
        if doc is None:
            raise RuntimeError(tr("This node is not part of the cluster any more."))
        if name is not None:
            doc["name"] = name
        if may and _web_inside_only(doc):
            raise RuntimeError(_cannot_decide(doc.get("name") or node_id))
        if may is not None:
            labels = dict(doc.get("labels", {}))
            if may:
                labels.pop("voter", None)
            else:
                labels["voter"] = "no"
            doc["labels"] = labels
        await self.write({"op": "put", "kind": "node", "id": node_id, "data": doc})

    @property
    def data_key(self) -> DataKey:
        """The key stored secrets are sealed with now (see cluster.datakey)."""
        return self.vault.key

    async def secrets_action(self, action: str, p: dict[str, Any]) -> Any:
        """The jobs of the secrets slot (see secretstore), and their checks."""
        if action == "secrets.initialize":
            planned = secretstore.Settings.model_validate(p["settings"])
            return await secretstore.initialize(self, planned)
        if action == "secrets.move":
            return await secretstore.move(self, p["to"])
        if action == "secrets.follow":
            changed = secretstore.follow(self, p["workload"])
            if changed is not None:
                await secretstore.save(self, secretstore.Settings.model_validate(changed))
                self.audit.record("opstend", "secrets.address", secretstore.TARGET,
                                  detail={"address": changed["address"]})  # fmt: skip
            return {"address": (changed or {}).get("address", "")}
        if action == "undo:secrets.initialize":
            await secretstore.undo_initialize(self, p)
            return {}
        if action == "verify:secrets.follow":
            return True
        if action == "verify:secrets.initialize":
            bao = secretstore.client(self)
            if bao is None:
                return False
            status = await asyncio.to_thread(bao.status)
            return status.initialized and not status.sealed
        if action == "verify:secrets.move":
            return secretstore.where(self) in (p["to"], "none")
        raise RuntimeError(f"unknown action {action}")

    def entry_ctx(self) -> entry_service.Ctx:
        """What the public entry needs from this node (see opstend.entry.service)."""

        def runner(host_id: str) -> Runner:
            if self.demo:
                return self.demo_runner
            if host_id not in self.machines:
                raise ConnectionError(f"OpsTend does not manage {host_id}")
            return self.machines[host_id].runner

        async def use_image(workload_id: str, image: str) -> None:
            if isinstance(self.backend, actions.LiveBackend):
                await self.backend.backup_ops().use_image(
                    workload_id, {entry_service.SERVICE: image}
                )
                return
            doc = self.store.get("workload", workload_id)  # the demo: nothing runs
            if doc is not None:
                doc["services"][0]["image"] = image
                doc["pins"] = {}
                await self.write({"op": "put", "kind": "workload", "id": workload_id, "data": doc})

        return entry_service.Ctx(
            store=self.store,
            write=self.write,
            runner=runner,
            adapters=lambda: dict(self.adapters()),
            vpn=self.vpn if self.load_vpn() is not None else None,
            live=not self.demo,
            use_image=use_image,
            guest_ports=self.guest_ports,
            pass_on=self._pass_on_anew,
            ask=lambda action, args: entry_guard.ask(self, action, args),
            own_certificate=self.web_certificate,
            names=directory_dns.Published(self),
        )

    async def entry_action(
        self, what: str, action: str, p: dict[str, Any], result: dict[str, Any]
    ) -> Any:
        """The jobs of the public entry, their checks and their way back."""
        ctx = self.entry_ctx()
        if what == "run":
            return await entry_service.run(ctx, action, p)
        if what == "verify":
            return await entry_service.verify(ctx, action, p, result)
        if what == "undo":
            return await entry_service.undo(ctx, action, p, result)
        if what == "follow":
            return await entry_service.follow(ctx, p["workload"])
        raise RuntimeError(f"unknown request {what}")

    async def _watch_model_table(self) -> None:
        """Bring the model table of this release into the live one (`model_table`)."""
        await model_table.import_suggested(self)

    async def _retract_entry(self) -> None:
        if not self.demo:
            await entry_service.retract(self.entry_ctx(), self.raft.term)

    async def _watch_entry(self) -> None:
        if self.store.list("publication"):
            await entry_service.keep_server_guards(self.entry_ctx())
            await entry_service.observe(self.entry_ctx())

    async def _pass_on_anew(self, workload_id: str) -> None:
        """The server passes the ports of an application in a machine on anew."""
        w = Workload.model_validate(self.store.get("workload", workload_id))
        await guest_reach.reach(self, w)
        now = Workload.model_validate(self.store.get("workload", workload_id))
        now.guest = {**(now.guest or {}), "forwarded": (w.guest or {}).get("forwarded")}
        data = now.model_dump(mode="json")
        await self.write({"op": "put", "kind": "workload", "id": now.id, "data": data})

    async def guest_ports(self, workload_id: str) -> tuple[list[str], list[str]]:
        """The rules of an application's Proxmox containers, fit to what is published
        (`workloads.entry_ports`); what a person should know is kept for its page."""
        if self.demo:
            return [], []
        runner = self.entry_ctx().runner
        try:
            off, said = await entry_ports.apply(self.store, self.adapters(), runner, workload_id)
        except Exception as exc:
            text = tr("The rules of its published ports could not be set: {reason}", reason=exc)
            await entry_ports.keep_note(self.store, self.write, workload_id, [text])
            raise
        hint = [
            tr(
                "Its published ports are not kept to the public entry: {reason} Switch it on "
                "(Security, Proxmox firewall).",
                reason=reason,
            )
            for reason in off
        ]
        await entry_ports.keep_note(self.store, self.write, workload_id, [*hint, *said])
        return off, said

    async def _fit_guest_networks(self) -> None:
        """The way out of Proxmox containers, as their network rules say (`guest_network`).
        A node of an older release cannot be asked yet: tried again, and only logged."""
        if self.demo:
            return
        busy = (
            WorkloadState.DEPLOYING,
            WorkloadState.UPDATING,
            WorkloadState.MOVING,
            WorkloadState.RESTORING,
        )
        for doc in self.store.list("workload"):
            state = doc.get("state")
            if doc.get("runtime") != "proxmox-lxc" or state in (*entry_service.GONE, *busy):
                continue
            wid = str(doc["id"])
            again, failed = self._guest_network.get(wid, (0.0, 0))
            now = time.monotonic()
            if now < again:
                continue
            try:
                runner = self.entry_ctx().runner(str(doc.get("host_id") or ""))
                await guest_network.apply(self.store, self.write, runner, wid)
                self._guest_network[wid] = (now + 600, 0)
            except Exception as exc:
                log.info("the way out of the containers of %s is not set yet: %s", wid, exc)
                self._guest_network[wid] = (now + min(60 * 2**failed, 900), failed + 1)

    async def _fit_guest_ports(self) -> None:
        """The net below publishing: containers from before an update, or changed by hand.
        A failure waits longer each time, up to a quarter of an hour."""
        if self.demo:
            return
        for doc in self.store.list("workload"):
            if doc.get("runtime") != "proxmox-lxc" or doc.get("state") in entry_service.GONE:
                continue
            wid = str(doc["id"])
            wanted = entry_ports.entry_only(self.store, self.adapters(), wid)
            now = time.monotonic()
            last, again, failed = self._guest_fit.get(wid, (None, 0.0, 0))
            if wanted == last and now < again:
                continue
            try:
                off, _ = await self.guest_ports(wid)
                # Switched off: look again soon, so that the warning goes once it is on.
                self._guest_fit[wid] = (wanted, now + (60 if off else 600), 0)
            except Exception as exc:
                log.warning("the rules of the containers of %s are not as published: %s", wid, exc)
                self._guest_fit[wid] = (wanted, now + min(60 * 2**failed, 900), failed + 1)

    async def _heal_guest_images(self) -> None:
        """Proxmox containers from an earlier version that remembered a digest their
        registry does not know (`guest_images`). Once for each application."""
        if self.demo:
            return
        for doc in self.store.list("workload"):
            if doc.get("runtime") != "proxmox-lxc" or doc.get("state") != WorkloadState.RUNNING:
                continue
            wid = str(doc["id"])
            again, failed = self._guest_healed.get(wid, (0.0, 0))
            if time.monotonic() < again:
                continue
            try:
                runner = self.entry_ctx().runner(str(doc.get("host_id") or ""))
                if await guest_images.heal(self.store, self.write, runner, wid):
                    self._guest_healed[wid] = (float("inf"), 0)
                else:
                    wait = min(60 * 2**failed, 6 * 3600)
                    self._guest_healed[wid] = (time.monotonic() + wait, failed + 1)
            except Exception as exc:
                log.info("the images of %s are not looked at yet: %s", wid, exc)
                wait = min(60 * 2**failed, 6 * 3600)
                self._guest_healed[wid] = (time.monotonic() + wait, failed + 1)

    async def _watch_guards(self) -> None:
        """What the sign-in service protects, for the reconciler (`entry.guard`)."""
        if self.demo:
            return
        try:
            await entry_service.look_at_guards(self.entry_ctx())
        except Exception:
            log.warning("the names the sign-in service protects could not be read", exc_info=True)

    async def _secrets_follow_job(self, job: Job) -> None:
        """A node that starts an application gets to read its secrets as the step begins,
        and loses that as it ends (see `secretstore.follow_job`). Only the leader writes
        OpenBao's policies; a failure here is the job's own to find, never a reason to
        stop saving it.
        """
        if self.raft.role != Role.LEADER:
            return
        try:
            await secretstore.follow_job(self, job)
        except Exception:
            log.warning("the access of nodes to secrets could not follow a job", exc_info=True)

    async def _secrets_left_behind(self, job: Job) -> None:
        """Secrets stored for a job that was never run go (`subscribed.left_behind`)."""
        if self.raft.role != Role.LEADER:
            return
        try:
            await subscribed.left_behind(self, job)
        except Exception:
            log.warning("secrets of a withdrawn job could not be removed", exc_info=True)

    async def _declined_draft_goes(self, job: Job) -> None:
        """The draft of an installation a person rejected goes at once (`workloads.declined`)."""
        if self.raft.role != Role.LEADER:
            return
        try:
            await declined.after_rejection(self, job)
        except Exception:
            log.warning("the draft of a rejected installation could not be cleared", exc_info=True)

    async def _watch_secrets(self) -> None:
        await asyncio.to_thread(secretstore.watch_sync, self)
        await secretstore.keep_nodes(self)
        await secretstore.ensure(self)

    async def _advance_data_key(self) -> None:
        await datakey.advance(self)

    async def _follow_data_key(self) -> None:
        if self.keeps_data_key():
            await datakey.follow(self)

    def keeps_data_key(self) -> bool:
        """Nodes that live from views never hold a key to the secrets."""
        if self.identity is None:
            return True  # the demo and a single process
        membership = self.identity.membership()
        return not (membership.get("view_only") or self.restricted)

    async def _recover_backups(self) -> None:
        """Tidy up after a node that stopped in the middle of a backup or restore."""
        if isinstance(self.backend, actions.LiveBackend):
            ops = self.backend.backup_ops()

            def running() -> set[str]:
                # A job of the leader before that is not taken up yet keeps what it
                # works on.
                taken = {x for j in self._interrupted() for x in self._touches(j)}
                return self._jobs_under_way() | taken

            self._drop_overtaken()
            term = self.raft.term

            def leads() -> bool:
                return self.raft.role == Role.LEADER and self.raft.term == term

            with inflight.led(leads, heard=lambda: not self.raft.rival_possible):
                await ops.recover(running(), running=running, held=self._reviving)
                said = await ops.say_what_was_not_written_back()
                if said:
                    await self.engine.explain(*said)

    async def _look_for_data(self) -> None:
        """Installed applications whose volumes are not on their host (`gone_data`)."""

        def runner_of(host_id: str) -> Any:
            host = getattr(self.backend, "linux", {}).get(host_id)
            return host.runner if host else None

        busy = {item.removeprefix("workload/") for item in self._busy()}
        await gone_data.survey(
            self.store,
            lambda doc: self.write({"op": "put", "kind": "workload", "id": doc["id"], "data": doc}),
            runner_of,
            busy,
            self._data_missed,
        )

    async def _survey_backups(self) -> None:
        """Find backups machines keep without a record there, also where no backup is
        made any more; each machine once a day, and all of them after a start."""
        if isinstance(self.backend, actions.LiveBackend):
            ops = self.backend.backup_ops()
            busy = self._busy()
            await ops.adopt_purges(busy)
            await ops.survey(busy, self._surveyed, time.monotonic())

    async def _service_uses(self) -> list[dict[str, Any]]:
        """Keep applications wired to the services they use: old keys switched off, the
        hosts holding the ways their applications need, keys that a service refuses found.
        Returns the applications that have to be connected again."""
        if self.demo:
            return []
        try:
            await engines.refresh(self, self._engines_read)
            await uses.settle(self)
            self._uses_refused = await uses.check_keys(self, self._uses_asked)
            if uses.stale_hosts(self) and not uses.old_nodes(self):
                await uses.sync_hosts(self)
        except Exception:
            log.warning(
                "the services that applications use could not be looked after", exc_info=True
            )
        return uses.due(self, self._uses_refused)

    def _uses_incidents(self) -> list[Incident]:
        """Running applications that do without a service they use, said once and plainly."""
        if self.demo:
            return []
        return [
            Incident(
                f"uses:{w.id}:{use.slot}",
                f"workload/{w.id}",
                tr("{name} runs without a service it uses", name=w.name)
                if not use.required
                else tr("{name} lacks a service it needs", name=w.name),
                exc.text,
                Severity.MEDIUM if use.required else Severity.LOW,
                "needs_operator",
            )
            for w, use, exc in uses.waiting(self)
        ]

    def _storage_incidents(self) -> list[Incident]:
        """Storage locations a person must sign in to again; the others go on."""
        found = []
        for doc in self.store.list(locations.SIGN_IN):
            loc = locations.get(self.store, str(doc.get("id")))
            if loc is None:
                continue
            found.append(
                Incident(
                    f"storage-sign-in:{loc.id}",
                    f"storage/{loc.id}",
                    tr("Sign in to Internxt again"),
                    tr(
                        "Internxt asks for a two-factor code, or the password was changed. "
                        "Until someone signs in again, no copies go to {name}; the other "
                        "storage locations go on.",
                        name=loc.name,
                    ),
                    Severity.HIGH,
                    "needs_operator",
                )
            )
        return found

    async def _observe_directory(self) -> None:
        if not self.island.active:
            await directory.refresh(self)

    async def _reconcile(self) -> None:
        _ = self.policy  # pick up policy changes committed by other nodes
        if self.island.active or self.joining():
            return
        for op in locations.migration(self.store):  # the single storage becomes a location
            await self.write(op)
        if not self.demo:
            await subscribed.seal_names(self)  # account names in the clear move (#888)
            await agreements.settle(self)  # who agreed to which application (#534)
            await refile.refile(self)  # a sandbox's secrets follow the application (#878)
        # A fresh host can still join a fleet whose provider is already running.
        if not self.demo:
            guest_door.tick(self)  # nodes in virtual machines on libvirt (#926)
        configured = self.demo or not self.fresh()
        if configured:
            await vulndata.settle(self)
            await vulndata.learn(self)
        fleet = self.fleet()
        rewires = await self._service_uses()
        await self._watch_guards()
        left_behind, unread = await self.firewall_cleanup.survey() if not self.demo else ([], set())
        backup_targets = locations.push_targets(
            self.store, {n.id for n in fleet.nodes() if outside.may_copy(n)}
        )
        obs = Observations(
            services=fleet.services(),
            probes={
                **{s.id: [ProbeResult(c) for c in s.checks] for s in fleet.services() if s.checks},
                **self.probes,
            },
            nodes=fleet.nodes(),
            backup_targets=backup_targets or None,
            legacy_target=locations.legacy(self.store),
            storage_locations=[
                x
                for x in locations.list_locations(self.store)
                if not self.store.get(locations.SUPERSEDED, x.id)
            ],
            copy_nodes={n.id for n in fleet.nodes() if outside.may_copy(n)},
            data_changed={
                d["id"]: changed
                for d in self.store.list("workload")
                if d.get("adapter") == entry_service.ADAPTER
                and (changed := entry_service.certificates_changed(self.store))
            },
            state_to_verify=state_copies.outside_copies(self.store),
            state_to_outside={
                location_id: state
                for location_id, _, _ in backup_targets
                if (state := state_copies.unsent_outside(self.store, location_id))
            },
            findings=fleet.findings(),
            updates=fleet.updates(),
            publications={p.service_id: p.id for p in fleet.publications()},
            public_entries=entry_service.live_by_workload(self.store),
            entry_stale=not self.demo and entry_service.due(self.store, dict(self.adapters())),
            workloads=self.store.list("workload"),
            backups=self.store.list("backup"),
            app_updates=self.store.list("app_update"),
            update_reviews=self.store.list(reviews.KIND),
            reviews_ok=not reviews.old_nodes(self),
            app_notes=self.store.list(upstream.KIND),
            adapter_updates=self.adapter_updates(),
            hosts=fleet.hosts(),
            rewires=rewires,
            firewall_left=left_behind,
            held=frozenset(str(m["id"]) for m in self.store.list(comeback.RUNTIME)),
            relocations_due=[
                {"workload": r.workload, "from_runtime": r.from_runtime}
                for r in (
                    relocate.Relocation.model_validate(d) for d in self.store.list(relocate.KIND)
                )
                if relocate.due(r) and not self._runs_in_old_place(r)
            ],
            update_modes={
                h.id: host_mode.effective(self.store, h)
                for h in fleet.hosts()
                if h.platform == Platform.LINUX
            },
            way_backs={
                h.id: host_way_back.find(self.store, h.id)
                for h in fleet.hosts()
                if h.platform == Platform.LINUX
            },
            roles=json.loads(self.store.meta("placement") or "{}").get("assignments"),
            system_services=vulndata.wanted(self)
            + directory_setup.wanted(self)
            + pve_on_node.wanted(self)
            + directory_reach.wanted(self)
            + directory_dns.wanted(self)
            + directory_groups.wanted(self)
            + directory_resolver.wanted(self)
            + proxmox_repos.wanted(self.engine.list(), {h.id: h.name for h in fleet.hosts()})
            + directory_hosts.wanted(self)
            + entry_guard.proposal(self.store, dict(self.adapters()))
            + entry_trust.wanted(self.store, dict(self.adapters()))
            + directory_backup.wanted(self)
            + await memory_restart.wanted(self)
            + memory_low.wanted(self.store)
            + audit_archive.wanted(self)
            + webauthority.wanted(self)
            + runtime_resume.wanted(self)
            if configured
            else [],
            own_update=await self._own_update(fleet.nodes()),
            vulnerability_gap=vulndata.gap_sentence(self),
            names={
                **{h.id: h.name for h in fleet.hosts()},
                **{s.id: s.name for s in fleet.services()},
                **{d.id: d.name for d in fleet.devices()},
                **{w["id"]: w["name"] for w in self.store.list("workload")},
            },
        )
        await self._say_given_up()
        # Nothing is proposed that `comeback.refused` would turn away, night after night.
        wanted = [
            p
            for p in self.reconciler.propose(obs)
            if not any(comeback.refused(self.store, s.action, s.params) for s in p.steps)
        ]
        found = await self.reconciler.act(
            wanted,
            busy=self.reconciler.busy(obs) | unread,  # unread: what waits there stays
            gone=self.reconciler.gone(obs, datetime.now(UTC)),
            known={w["id"] for w in obs.workloads},
        )
        found += [
            Incident(
                f"restarts:{svc.id}",
                f"service/{svc.id}",
                tr("{name} keeps failing", name=svc.name),
                svc.stored_text("detail"),
                Severity.HIGH,
                "needs_operator",
            )
            for svc in obs.services
            if svc.workload_id
            and svc.restarts >= restarts.FREE
            and svc.health not in (Health.OK, Health.MAINTENANCE)
        ]
        found += self._silent_hosts()
        found += self._no_way_out()
        if (apps := await asyncio.to_thread(secretstore.waits_for_a_person, self)) is not None:
            found.append(
                Incident(
                    "openbao-sealed",
                    "secrets/openbao",
                    tr("OpenBao is sealed"),
                    trn(
                        "Until a person unseals it under Settings, Secrets, {count} application "
                        "cannot be installed, changed or moved; if it runs, it keeps running: "
                        "{names}.",
                        "Until a person unseals it under Settings, Secrets, {count} applications "
                        "cannot be installed, changed or moved; running ones keep running: "
                        "{names}.",
                        count=len(apps),
                        names=", ".join(apps[:6]) or "-",
                    ),
                    Severity.HIGH,
                    "needs_operator",
                )
            )
        if (stopped := secretstore.attempts_incident(self)) is not None:
            found.append(stopped)
        if (moved := secretstore.carrier_moved(self)) is not None:
            found.append(moved)
        if (down := await asyncio.to_thread(secretstore.trouble, self)) is not None:
            reason, who = down
            texts = {
                "opstend": tr(
                    "{reason}. Running applications keep running; starting or moving one "
                    "that needs a secret waits. OpsTend restarts OpenBao, or starts it on "
                    "another host from its backup.",
                    reason=reason,
                ),
                "stopped": tr(
                    "{reason}. OpenBao was stopped in OpsTend and stays stopped until a person "
                    "starts it again. Running applications keep running; starting or moving "
                    "one that needs a secret waits until then.",
                    reason=reason,
                ),
                "yours": tr(
                    "{reason}. Running applications keep running; starting or moving one "
                    "that needs a secret waits until your OpenBao or Vault answers again.",
                    reason=reason,
                ),
            }
            found.append(
                Incident(
                    "openbao-down",
                    secretstore.TARGET,
                    tr("OpenBao cannot serve the secrets"),
                    texts[who],
                    Severity.HIGH,
                    "handling" if who == "opstend" else "needs_operator",
                )
            )
        found += self._uses_incidents()
        found += self._storage_incidents()
        found += self._stuck_incidents()
        found += self._held_up_incidents()
        if (unchecked := ai_keys.incident(self)) is not None:
            found.append(unchecked)
        if not self.demo:
            found += await emergency.look(self)
        setting_up = any(i.id == vulndata.INSTALL_KEY for i in found)
        if not setting_up and (unreachable := self.vulnerability_data_incident()) is not None:
            # One incident: while self-management sets the service up, its own says it.
            found.append(unreachable)
        if (silent := directory.incident(self)) is not None:
            found.append(silent)
        memory_restart.explain(self, found)
        await self._publish_incidents(found)
        self.publish({"type": "incidents"})

    @property
    def incidents(self) -> list[dict[str, Any]]:
        """What self-management is dealing with; every node can show it."""
        stored = list(json.loads(self.store.meta("incidents") or "[]"))
        if self.raft.role != Role.LEADER:
            return stored
        # What the leader cannot save it still shows: `job-stuck` is about just that.
        since = {i["id"]: i["since"] for i in stored}
        stuck = [self._incident_item(i, since) for i in self._stuck_incidents()]
        return [i for i in stored if not i["id"].startswith("job-stuck:")] + stuck

    def _incident_item(self, incident: Incident, since: dict[str, str]) -> dict[str, Any]:
        texts = i18n.capture({"title": incident.title, "detail": incident.detail})
        return {
            "id": incident.id,
            "target": incident.target,
            "title": str(incident.title),
            "detail": str(incident.detail),
            "severity": str(incident.severity),
            "state": incident.state,
            "job_id": incident.job_id,
            "since": since.get(incident.id, incident.since.isoformat()),
            "i18n": texts,
        }

    async def _publish_incidents(self, found: list[Incident]) -> None:
        """Kept in the replicated store: only the leader works these out, but people open
        the app on any node.
        """
        since = {item["id"]: item["since"] for item in self.incidents}
        items = [self._incident_item(incident, since) for incident in found]
        value = json.dumps(items, sort_keys=True)
        if value != (self.store.meta("incidents") or "[]"):
            await self.write({"op": "meta", "key": "incidents", "value": value})

    async def _membership(self) -> None:
        """Mark silent nodes suspect or down and re-plan roles when membership changes."""
        now = datetime.now(UTC)
        if self._leading is None or self._leading[0] != self.raft.term:
            self._leading = (self.raft.term, now)
        leading = self._leading[1]
        nodes = self.fleet().nodes()
        for node in nodes:
            if node.id == self.config.node.id:
                node.last_seen, node.version = now, __version__
                node.features = FEATURES
                node.web = await webauthority.report(self)
                node.python = selfupdate.runtime()
                node.update_result = selfupdate.read_result()
                node.data_keys = sorted(self.vault.ring)
                node.capacity, node.usage = local_resources()
                if self.identity is not None:
                    node.cert_expires = certificates.expires(self.identity)
            state = NodeState(node.state)
            new = state
            if state not in (NodeState.DRAINING, NodeState.LEFT):
                new = _judged(now - node.last_seen)
                if _RANK[new] > _RANK[state]:
                    # Silence from before this leader took over may be the cluster's own:
                    # without a majority nobody could record a report. A node is judged
                    # worse only on what this leader could have heard itself.
                    heard = _judged(now - max(node.last_seen, leading))
                    new = max(state, heard, key=_RANK.__getitem__)
            if new != state or node.id == self.config.node.id:
                if node.id == self.config.node.id and not self.demo:
                    node.host_id = next(iter(self.own_hosts()), None)
                node.state = new
                await self.write(
                    {
                        "op": "put",
                        "kind": "node",
                        "id": node.id,
                        "data": node.model_dump(mode="json"),
                    }
                )
        if not any(n.id == self.config.node.id for n in nodes) and not self.demo:
            me = Node(
                id=self.config.node.id,
                name=self.config.node.name,
                address=self.my_address(),
                version=__version__,
                state=NodeState.HEALTHY,
                voter=True,
                site=self.config.node.site,
                labels=self.config.node.labels,
                last_seen=now,
                capacity=local_resources()[0],
                usage=local_resources()[1],
                host_id=next(iter(self.own_hosts()), None),
                # From the first record on: an update asked for right after setup
                # otherwise found a node that seemed too old to update itself.
                features=FEATURES,
                python=selfupdate.runtime(),
            )
            await self.write(
                {"op": "put", "kind": "node", "id": me.id, "data": me.model_dump(mode="json")}
            )
        if self.identity is not None:
            peers = json.loads(self.store.meta("peers") or "{}")
            port = self.config.listen.cluster.rpartition(":")[2]
            mine = f"https://{self.my_address()}:{port}"
            if peers.get(self.config.node.id) != mine:
                peers[self.config.node.id] = mine
                await self.write({"op": "meta", "key": "peers", "value": json.dumps(peers)})
        stored = json.loads(self.store.meta("placement") or "{}")
        current = stored.get("assignments", {})
        members = self.fleet().nodes()
        # Controllers whose machine is updated with a way back lend their vote meanwhile
        # (see cluster.lent_votes).
        lent, away = lent_votes.state(self.store)
        basis = placement.inputs(members, self.raft.leader_id or "", lent, away)
        # Compared with what the last plan was made from, not with what this round saw
        # change: a heartbeat may have changed a node before this round looked.
        if not current or stored.get("basis") != basis:
            plan = placement.Planner().plan(
                members, current, self.raft.leader_id or "", lent=lent, away=away
            )
            value = json.dumps({**plan.as_dict(), "basis": basis})
            await self.write({"op": "meta", "key": "placement", "value": value})
        else:
            plan = placement.Placement(
                assignments=current, stand_ins=list(stored.get("stand_ins") or [])
            )
        await self._adjust_voters(lent_votes.voters(plan, away))
        for node_id in lent_votes.ended(self.store, list(self.raft.voters)):
            await self.write({"op": "delete", "kind": lent_votes.KIND, "id": node_id})

    def _voter_step(self, desired: list[str]) -> quorum.Votes | None:
        """The next safe step toward these voters (see cluster.quorum), or None."""
        return quorum.next_step(
            self.raft.votes,
            desired,
            may_add=set(json.loads(self.store.meta("peers") or "{}")),
            keep_last=self.config.node.id,
            newest=quorum.newest_by_arrival(self.store),
            weighted=quorum.understood_by(self.store),
        )

    async def _adjust_voters(self, desired: list[str]) -> None:
        """Move the Raft voter set toward the planned controllers: one member, or who has
        the half vote, per step, each one agreed on before the next (see cluster.quorum).
        """
        if self.demo or not desired:
            return
        step = self._voter_step(desired) if self.raft.may_change_voters else None
        if step is not None:
            await self.raft.change_voters(list(step.voters), step.weak)
            log.info("voters are now %s%s", ", ".join(self.raft.voters),
                     f" ({self.raft.weak} with half a vote)" if self.raft.weak else "")  # fmt: skip
        await self._mark_voters()

    async def _mark_voters(self) -> None:
        """Keep the voter flags on the nodes in line with the Raft voters."""
        votes = self.raft.votes
        for doc in self.store.list("node"):
            flag, half = doc["id"] in votes.voters, doc["id"] == votes.weak
            if doc.get("voter") != flag or bool(doc.get("half_vote")) != half:
                doc["voter"], doc["half_vote"] = flag, half
                await self.write({"op": "put", "kind": "node", "id": doc["id"], "data": doc})

    def vulnerability_data_incident(self) -> Incident | None:
        """While the vulnerability data service does not answer: the same sentences as
        the finding of the scan, as an incident.
        """
        since = security_scan.state(self.store).get("unreachable_since")
        notice = self.store.get("finding", security_scan.UNREACHABLE)
        if not since or notice is None:
            return None
        # The scan wrote it; what is missing now can have changed since (first setup).
        if vulndata.load(self).provider == "none" and (gap := vulndata.gap(self)):
            notice = security_scan.unavailable_notice(
                datetime.fromisoformat(since), gap["reason"], vulndata.pending_job(self) is not None
            ).model_dump(mode="json")
        texts = notice.get("i18n") or {}
        # While the job that sets the service up runs, OpsTend is handling it.
        job = vulndata.pending_job(self)
        state = (
            "needs_operator"
            if job is None
            else "waiting"
            if job["state"] == "awaiting_approval"
            else "handling"
        )
        return Incident(
            "vulnerability-data-unreachable",
            vulndata.TARGET,
            i18n.I18nStr(notice["title"], **_template(texts.get("title"), notice["title"])),
            i18n.I18nStr(notice["detail"], **_template(texts.get("detail"), notice["detail"])),
            Severity(notice.get("severity", "medium")),
            state,
            job_id=job["id"] if job else None,
            since=datetime.fromisoformat(since),
        )

    async def _scan(self) -> None:
        """Security scans of every managed Linux host and of the images of applications,
        prioritised by threat data and exposure (see security.fleet).
        """
        async with self._scan_lock:
            await vulndata.settle(self)
            await vulndata.tidy(self)
            await security_scan.run(self)
        self.publish({"type": "tick"})

    async def _scan_when_asked(self) -> None:
        """A person asked for a scan (`POST /api/security/scan`): the leader runs it."""
        if security_scan.requested(self.store) and not self._scan_lock.locked():
            await self._scan()

    async def _core_move_watch(self) -> None:
        """A controller that was just moved into its container proves that it is well."""
        await core_move.watch(self)

    async def _recheck_service(self) -> None:
        """While the vulnerability data service did not answer: scan as soon as it does."""
        await vulndata.recheck(self)

    async def _scan_hosts(self, hosts: set[str]) -> None:
        """Look at these hosts again, so that what an update fixed does not stay on the
        page until the next full scan.
        """
        try:
            async with self._scan_lock:
                await security_scan.run(self, only=hosts)
            self.publish({"type": "tick"})
        except Exception:
            log.exception("could not scan %s again", ", ".join(sorted(hosts)))

    async def _discover(self) -> None:
        """Scan the configured private subnets for systems that are not managed yet."""
        found = await discovery.Prober().scan(self.config.discovery_subnets)
        known = {h.address.split("//")[-1].split(":")[0] for h in self.fleet().hosts()}
        known |= {d.address for d in self.fleet().devices() if d.address}
        current = {f"{c['kind']}:{c['address']}": c for c in self.store.list("candidate")}
        merged = discovery.merge(current, found, known)
        await self.write({"op": "replace", "kind": "candidate", "docs": merged})

    def _on_beacon(self, cand: discovery.Candidate) -> None:
        if self.raft.role == Role.LEADER:
            task = asyncio.ensure_future(
                self.write({"op": "put", "kind": "candidate", "id": cand.key, "data": asdict(cand)})
            )
            self._tasks.append(task)

    @property
    def restricted(self) -> bool:
        """This node only carries out: it is only managed and has no vote."""
        if self.demo or self.identity is None:
            return False
        me = self.config.node.id
        node = self.store.get("node", me) or {"labels": self.config.node.labels}
        return trust_of(node.get("labels", {})) == Trust.MANAGED and me not in self.raft.voters

    def controller_urls(self) -> list[str]:
        """Where the web app that decides things runs."""
        port = self.config.listen.web.rpartition(":")[2]
        return [
            f"https://{n['address']}:{port}"
            for n in self.store.list("node")
            if n["id"] in self.raft.voters and n.get("address")
        ]

    def own_hosts(self) -> list[str]:
        """This node's machine, once its agent is running."""
        from opstend.agent import SOCKET

        try:
            running = SOCKET.exists()
        except OSError:
            running = False
        return sorted(self.integrations.local) if running else []

    def before_exec(self, argv: list[str], data: bytes | None) -> bytes | None:
        """What a command sent by the leader gets as its input on this machine."""
        return callers.kept_closed(self.store, argv, data)

    CONFIGURED = "inventory.configured."
    ASKED = "inventory.asked"  # store meta: host id -> when a person wanted it read now

    def _asked(self) -> dict[str, str]:
        return {str(k): str(v) for k, v in json.loads(self.store.meta(self.ASKED) or "{}").items()}

    async def ask_to_read(self, host_id: str) -> None:
        """A person wants a machine read now (`POST /api/hosts/{id}/read`)."""
        hour = datetime.now(UTC) - timedelta(hours=1)
        kept = {k: v for k, v in self._asked().items() if datetime.fromisoformat(v) > hour}
        value = {**kept, host_id: datetime.now(UTC).isoformat()}
        await self.write(
            {"op": "meta", "key": self.ASKED, "value": json.dumps(value, sort_keys=True)}
        )

    async def _read_when_asked(self) -> None:
        """Every node: read a machine a person asked about, if it is this node that reads
        it (its own, or as the leader one it manages from afar)."""
        asked = self._asked()
        own = set(self.own_hosts())
        leader = self.raft.role == Role.LEADER
        mine = {
            host: when
            for host, when in asked.items()
            if self._read.get(host) != when
            and host in self.integrations.linux
            and (host in own or (leader and host not in self.integrations.local))
        }
        if not mine:
            return
        self._read.update(mine)
        for host in mine:
            self.integrations.linux[host].forget_reach()
        if own & set(mine):
            await self._collect_own()
        if set(mine) - own:
            await self._collect()

    def _tell_reach(self) -> None:
        """What hosts are asked to reach: what the catalog and the applications require."""
        wanted = requirements.reach_names(
            [
                a
                for a in self.adapters().values()
                if a.status in (AdapterStatus.CURATED, AdapterStatus.APPROVED)
            ],
            [Workload.model_validate(d) for d in self.store.list("workload")],
        )
        for machine in self.integrations.linux.values():
            machine.reach_names = wanted
        for node in self.store.list("node"):
            if (able := self.integrations.linux.get(node.get("host_id") or "")) is not None:
                able.can_widen = hostprep.WIDEN_FEATURE in (node.get("features") or [])

    def configured_collectors(self) -> dict[str, str]:
        """Which node reads each Proxmox cluster that is set up in configuration files:
        the leader if its own file has it, else the first healthy node that has it.
        A leader without the entry must not make the cluster's machines disappear.
        """
        healthy = {
            n["id"]
            for n in self.store.list("node")
            if n.get("state") in ("healthy", None) and not n.get("removed")
        }
        healthy.add(self.config.node.id)
        candidates: dict[str, list[str]] = {}
        for node_id in sorted(healthy):
            for prefix in json.loads(self.store.meta(self.CONFIGURED + node_id) or "{}"):
                candidates.setdefault(prefix, []).append(node_id)
        for prefix in self.integrations.configured:
            candidates.setdefault(prefix, [])
            if self.config.node.id not in candidates[prefix]:
                candidates[prefix].append(self.config.node.id)
        leader = self.raft.leader_id
        return {
            prefix: leader if leader in nodes else min(nodes)
            for prefix, nodes in candidates.items()
            if nodes
        }

    async def _announce_configured(self) -> None:
        """Tell the cluster which Proxmox clusters this node's configuration file holds."""
        value = json.dumps(self.integrations.configured, sort_keys=True)
        key = self.CONFIGURED + self.config.node.id
        if (self.store.meta(key) or "{}") != value:
            await self.write({"op": "meta", "key": key, "value": value})

    async def _collect(self) -> None:
        """Leader: read the shared integrations; machines reported by their nodes stay, and
        so do those of a Proxmox cluster another node reads or that did not answer."""
        self.refresh_integrations()
        self._tell_reach()
        collectors = self.configured_collectors()
        elsewhere = {p for p, node in collectors.items() if node != self.config.node.id}
        snapshot = await self.integrations.collect(skip=elsewhere)
        await network_modules.collect(self, snapshot)
        await self._add_vpn_tunnels(snapshot)
        keep = sorted({n["host_id"] for n in self.store.list("node") if n.get("host_id")})
        keep += sorted(p.rstrip(":") for p in elsewhere | self.integrations.missed)
        for kind, docs in snapshot.items():
            await self.write({"op": "replace", "kind": kind, "docs": docs, "keep": keep})
        self.publish({"type": "tick"})

    async def _add_vpn_tunnels(self, snapshot: dict[str, dict[str, Any]]) -> None:
        """Put the site VPN's tunnels next to those of the network sources; a hub that does
        not answer leaves their state unknown."""
        tunnels = snapshot.setdefault("tunnel", {})
        vpn = self.load_vpn()
        if vpn is None:
            return
        try:
            status = await asyncio.wait_for(status_on(self.runner_for(vpn.hub_node)), 10)
        except Exception as exc:
            log.debug("VPN status for the tunnels: %s", exc)
            status = None
        now = int(datetime.now(UTC).timestamp())
        for t in vpn_tunnels.derive(vpn, status, self.fleet().nodes(), now):
            tunnels[t.id] = t.model_dump(mode="json")

    async def _collect_own(self) -> None:
        """Every node: report its own machine, replacing only that machine's documents;
        and read the Proxmox clusters of its configuration file that it is chosen for."""
        await self._announce_configured()
        if self.raft.role != Role.LEADER:
            await self._collect_configured()
        scope = self.own_hosts()
        if not scope:
            return
        self._tell_reach()
        own_address.report(self)
        snapshot = await self.integrations.collect_own()
        me = self.store.get("node", self.config.node.id) or {}
        labels = me.get("labels", self.config.node.labels)
        for doc in snapshot.get("host", {}).values():
            if doc.get("facts") is not None:  # placement reads a node's labels from its host
                doc["facts"]["labels"] = dict(labels)
        for kind, docs in snapshot.items():
            await self.write({"op": "replace", "kind": kind, "docs": docs, "scope": scope})

    async def _collect_configured(self) -> None:
        mine = {
            prefix
            for prefix, node in self.configured_collectors().items()
            if node == self.config.node.id and prefix in self.integrations.configured
        }
        if not mine:
            return
        snapshot = await self.integrations.collect_proxmox(mine)
        scope = sorted(p.rstrip(":") for p in mine - self.integrations.missed)
        if not scope:
            return
        for kind, docs in snapshot.items():
            await self.write({"op": "replace", "kind": kind, "docs": docs, "scope": scope})
        self.publish({"type": "tick"})

    async def _demo_tick(self) -> None:
        """Keep the demo alive: nodes report, usage moves, the sensor keeps failing."""
        now = datetime.now(UTC)
        for doc in self.store.list("node"):
            doc["last_seen"] = now.isoformat()
            self.store.put("node", doc["id"], doc)
        for doc in self.store.list("host"):
            if doc["usage"].get("cpu_pct") is not None:
                base = doc["usage"]["cpu_pct"]
                doc["usage"]["cpu_pct"] = round(min(98, max(2, base + random.uniform(-4, 4))), 1)  # noqa: S311
                self.store.put("host", doc["id"], doc)
        sensor = self.store.get("service", "sensors")
        result = (
            ProbeResult.HEALTHY
            if sensor and sensor.get("health") == "ok"
            else ProbeResult.UNHEALTHY
        )
        self.probes.setdefault("sensors", []).append(result)
        self.probes["sensors"] = self.probes["sensors"][-10:]
        self.publish({"type": "tick"})

    async def _seed_demo_jobs(self) -> None:
        if self.store.meta("demo.seeded"):
            return
        self.store.set_meta("demo.seeded", "1")
        fleet = self.fleet()
        for insight in fleet.insights:
            if insight.fix and insight.fix["action"] in self.registry.names():
                params = {k: v for k, v in insight.fix.items() if k not in ("summary", "action")}
                await self.engine.preview(
                    Job(
                        title=insight.fix["summary"],
                        category="network",
                        target=insight.objects[0],
                        reason=insight.title,
                        requested_by="zorec",
                        steps=[Step(action=insight.fix["action"], params=params)],
                    )
                )
                break
        await self.engine.preview(
            Job(
                title="Firmware 7.2.123 on sw-workshop",
                category="upgrade",
                target="unifi:sw",
                reason="New firmware fixes PoE shutdowns under load",
                requested_by="zorec",
                steps=[Step(action="network.device_upgrade", params={"device": "unifi:sw"})],
            )
        )
        for _ in range(3):
            self.probes.setdefault("sensors", []).append(ProbeResult.UNHEALTHY)
        await self._reconcile()
