"""Self-management: compare what should be with what is, then act within policy.

Every cycle the reconciler turns observations into proposals:

* a service fails its probe repeatedly -> restart it; after the budget is
  spent, escalate to the operator,
* a node is down -> move its roles and restartable workloads elsewhere,
* a known exploited vulnerability is reachable from outside -> withdraw the
  exposure (quarantine) and patch urgently,
* security updates are pending -> patch in the next maintenance window,
* an application's backup is due or untested -> run it (see selfmanage.backups),
* a system service OpsTend needs is missing or moved -> set it up or reconnect it
  (see selfmanage.system_services); while there is no vulnerability data, what is
  known stays known and the decisions that rest on it say since when data is missing.

The governor decides per proposal whether it runs now, waits for the window,
waits for approval or is only recorded. Each outcome is visible as an incident
or decision in the UI, with the reason in plain words.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from opstend import i18n, ssh_keys
from opstend.builder.causes import Cause
from opstend.core.jobs import PERSON, Engine, Job, JobError, JobState, Step
from opstend.core.models import (
    Finding,
    FindingKind,
    Host,
    Node,
    NodeState,
    Service,
    Severity,
    Update,
)
from opstend.core.policy import Category, Decision, Governor, SecurityTiming, Verdict
from opstend.i18n import I18nStr, tr, trn
from opstend.proxmox.firewall_left import KEY as LEFT_KEY
from opstend.security import candidates
from opstend.selfmanage import (
    app_updates,
    backups,
    known_causes,
    own_update,
    recovery,
    restarts,
    resume,
    retry,
    security_timing,
    service_uses,
    storage,
    system_services,
)
from opstend.selfmanage.health import ProbeResult
from opstend.selfmanage.proposal import Proposal
from opstend.updates import host_mode
from opstend.updates.host_way_back import Way
from opstend.updates.host_way_back import steps as update_steps
from opstend.workloads import gone_data
from opstend.workloads.locations import Location
from opstend.workloads.models import WorkloadState
from opstend.workloads.plan import RUNNING_STATES

# Renewal starts at least 30 days before the end; this late something is wrong.
CERT_WARNING = timedelta(days=14)


# A declined or ended job that gives data back is not offered again sooner for the same data.
OFFER_AGAIN = timedelta(days=1)
KEYS_ONLY_KEY = "ssh-keys-only:"
MEMORY_KEY = "memory-guard:"
EARLY_KEY = "memory-early:"


@dataclass
class Incident:
    id: str
    target: str
    title: str
    detail: str
    severity: Severity
    state: str  # handling | waiting | needs_operator | resolved
    job_id: str | None = None
    since: datetime = field(default_factory=lambda: datetime.now(UTC))


# Applications that do not run this moment only because OpsTend works on them.
BUSY = frozenset(RUNNING_STATES - {WorkloadState.RUNNING})
# What a job does that needs its application, or would make it again: such a job of an
# application that is gone waits for nothing. Removing it, a restore or a recovery from a
# backup, and the work on its backups and copies outside stay: they make sense for (or
# are the way back of) an application that is gone.
NEEDS_THE_APPLICATION = frozenset({
    "workload.deploy", "workload.first_start", "workload.update", "workload.redefine",
    "workload.configure", "workload.rewire", "workload.power", "workload.move",
    "workload.relocate", "workload.relocate_back", "workload.relocate_resume", "workload.test", "workload.run_action",
    "workload.close", "workload.reopen", "workload.network", "workload.forwarders",
    "workload.backup",
    "workload.own_data",
    "app.update.review",
})  # fmt: skip


@dataclass
class Observations:
    services: list[Service] = field(default_factory=list)
    probes: dict[str, list[ProbeResult]] = field(default_factory=dict)  # newest last
    nodes: list[Node] = field(default_factory=list)
    # The storage locations backups go to: (id, name, the nodes that may copy there and
    # reach it); None without storage outside the fleet.
    backup_targets: list[tuple[str, str, set[str]]] | None = None
    # The location the single storage of earlier versions became: (id, description).
    legacy_target: tuple[str, str] | None = None
    # Every storage location and the machines that may copy to them, to test them.
    storage_locations: list[Location] = field(default_factory=list)
    copy_nodes: set[str] = field(default_factory=set)
    # Application -> when its data last changed in a way its next backup should not wait for
    # (a public entry: a certificate was obtained).
    data_changed: dict[str, datetime] = field(default_factory=dict)
    # Name of OpsTend's own newest state copy when it is not in that storage yet.
    state_to_outside: dict[str, str] | None = None
    state_to_verify: dict[str, dict[str, Any]] | None = None
    findings: list[Finding] = field(default_factory=list)
    updates: list[Update] = field(default_factory=list)
    backups: list[dict[str, Any]] = field(default_factory=list)
    app_updates: list[dict[str, Any]] = field(default_factory=list)
    # Reviews of the update rule `autonomous`, and whether every node can read them.
    update_reviews: list[dict[str, Any]] = field(default_factory=list)
    reviews_ok: bool = False
    # Release notes and advisories of applications (see workloads.upstream).
    app_notes: list[dict[str, Any]] = field(default_factory=list)
    # Newer adapter versions: {"workload", "offer" (AdapterUpdate), "steps", "curated"}.
    adapter_updates: list[dict[str, Any]] = field(default_factory=list)
    hosts: list[Host] = field(default_factory=list)
    # Applications to connect to the services they use again: {"workload", "reason"}.
    rewires: list[dict[str, Any]] = field(default_factory=list)
    # Applications moved to another runtime whose old copy has been kept long enough:
    # {"workload", "from_runtime"} (see workloads.relocate).
    relocations_due: list[dict[str, Any]] = field(default_factory=list)
    # Applications a cut-off change of the runtime left held (see workloads.comeback).
    held: frozenset[str] = frozenset()
    # What unfinished firewall jobs left on Proxmox systems (`proxmox.firewall_left`).
    firewall_left: list[dict[str, Any]] = field(default_factory=list)
    # role -> nodes it is assigned to; None when no placement is known
    roles: dict[str, list[str]] | None = None
    publications: dict[str, str] = field(default_factory=dict)  # service id -> publication id
    # application -> its public entries that are live (see opstend.entry)
    public_entries: dict[str, list[str]] = field(default_factory=dict)
    # The public entry was given something else than what is stored now.
    entry_stale: bool = False
    names: dict[str, str] = field(default_factory=dict)  # object id -> display name
    workloads: list[dict[str, Any]] = field(default_factory=list)
    # Linux machine -> which updates OpsTend installs by itself (see updates.host_mode).
    update_modes: dict[str, str] = field(default_factory=dict)
    # Linux machine -> the way back of its updates (see updates.host_way_back).
    way_backs: dict[str, Way] = field(default_factory=dict)
    # What OpsTend's own system services need (see selfmanage.system_services).
    system_services: list[dict[str, Any]] = field(default_factory=list)
    # OpsTend's own update (see selfmanage.own_update): none or one.
    own_update: list[Proposal] = field(default_factory=list)
    # While there is no usable vulnerability data: since when and why, in one sentence
    # (vulndata.gap_sentence). Decisions that rest on the data say it.
    vulnerability_gap: str = ""

    def name(self, oid: str) -> str:
        return self.names.get(oid, oid.split(":")[-1].split("/")[-1])


def both(what: str, then: str) -> str:
    """Why something is proposed and what happens now, still translatable as a whole."""
    return tr("{what}. {then}", what=what, then=then)


def _removing(reason: str, removes: list[str]) -> str:
    """The reason of an update that would remove packages: which, and who decides."""
    if not removes:
        return reason
    return both(
        reason,
        tr(
            "The update would remove {packages}: a person has to approve that",
            packages=", ".join(removes),
        ),
    )


def _ours(text: str) -> str:
    """A text of OpsTend's own, in each reader's language; a raw message (an error from
    elsewhere) becomes the details of one."""
    if isinstance(text, I18nStr) or not text:
        return text
    return tr("Details: {details}", details=text)


def _forgotten(workload_id: str, jobs: list[Job]) -> str:
    """Why the jobs of an application that was forgotten end: its jobs still tell whether
    it was a sandbox that expired (its removal "sandbox:<id>") and whether it ever started."""
    target = f"workload/{workload_id}"
    done = [j for j in jobs if j.target == target and j.state == JobState.SUCCEEDED]
    if not any(j.idempotency_key == f"sandbox:{workload_id}" for j in done):
        return tr("The application was removed.")
    if any(s.action == "workload.deploy" for j in done for s in j.steps):
        return tr("The time of the sandbox is over.")
    return tr("The sandbox expired before it was approved.")


def _incident(
    p: Proposal, ident: str, then: str, state: str, urgent_only: bool = False
) -> Incident:
    """An incident for a proposal; `then` says what happens now. That it needs a person
    is the incident's state, shown beside it, not part of the text."""
    return Incident(
        id=ident,
        target=p.target,
        title=p.title,
        detail=both(p.reason, then) if then else _ours(p.reason),
        severity=Severity.MEDIUM if urgent_only else Severity.HIGH,
        state=state,
    )


def _fixes(obs: Observations, target: str) -> list[Finding]:
    """The flaws of a machine that its updates close: those known to be exploited (as
    ever), and the others for which a fix is released."""
    return [
        f
        for f in obs.findings
        if f.target == target
        and (f.kev or (f.fixed and FindingKind(f.kind) == FindingKind.VULNERABILITY))
    ]


def _holds_roles(obs: Observations, node_id: str) -> bool:
    """Whether a role that can move is still assigned to the node. A vote stays until
    a healthy node can take it over, so that the cluster keeps its majority.
    """
    if obs.roles is None:
        return True
    return any(node_id in nodes for role, nodes in obs.roles.items() if role != "controller")


class Reconciler:
    def __init__(self, governor: Governor, engine: Engine, failures_before_action: int = 3) -> None:
        self.governor = governor
        self.engine = engine
        self.failures = failures_before_action
        self._retries = retry.Retries(engine)
        # The keys of what was proposed last: a waiting job with one of them is made again
        # once withdrawn.
        self.offered: set[str] = set()

    def _why(self, target: str) -> str:
        """Failed checks, and what the last repair said when it failed: that is what a
        person needs ("its data is not on its host any more ... restore it")."""
        failed = trn(
            "{failures} health check failed",
            "{failures} health checks in a row failed",
            failures=self.failures,
            by="failures",
        )
        try:
            last = next(iter(self.engine.list(target=target)), None)
        except Exception:  # only an addition to the text
            return failed
        failed_step = next((s for s in last.steps if s.error), None) if last else None
        error = failed_step.stored_text("error") if failed_step else None
        if not error or last is None or last.state != JobState.FAILED:
            return failed
        return tr(
            "{failed}. The last repair: {error}",
            failed=failed,
            error=error if isinstance(error, i18n.I18nStr) else error.rstrip("."),
        )

    def _at_once(self) -> bool:
        timing = self.governor.policy.security_updates.timing
        return SecurityTiming(timing) is SecurityTiming.AT_ONCE

    def _reboot_note(self, way: Way) -> str:
        """What happens with a reboot a host's security update needs. Without a way back
        the update never reboots; the reboot is a job of its own. With one, the check
        after the update reboots, unless the update ran at once outside the window and
        the setting is not "install at once" (security_timing.reboot_waits)."""
        if way.way and self._at_once():
            return tr(
                "A reboot it needs follows within this job, also outside the maintenance "
                "window, unless it would leave too few controllers to decide; then it is "
                "proposed for the window"
            )
        if way.way:
            return tr(
                "A reboot it needs follows within this job in the maintenance window; when "
                "the job runs at once outside the window, the reboot is proposed for the window"
            )
        if self._at_once():
            return tr(
                "A reboot it needs is proposed at once as well, unless it would leave too few "
                "controllers to decide; then it waits for the maintenance window"
            )
        return tr("A reboot it needs is proposed for the maintenance window")

    def _patched_at_once(self, host_id: str) -> bool:
        """Whether the last update installed on the machine ran at once (urgent)."""
        try:
            done = [
                j
                for j in self.engine.list(target=host_id)
                if j.state == JobState.SUCCEEDED and any(s.action == "host.patch" for s in j.steps)
            ]
        except Exception:  # without the jobs, the reboot waits as before
            return False
        return bool(done) and done[0].urgent

    def _reboot(self, h: Host, obs: Observations) -> Proposal:
        """A machine waits for a reboot. Only with "install at once", after a security
        update that ran at once, the reboot does not wait for the window either, and only
        when it leaves enough controllers to decide; the reboot job checks that again
        before it starts (hostpower)."""
        why, urgent = tr("An installed update takes effect only after a reboot"), False
        if self._at_once() and self._patched_at_once(h.id):
            short = security_timing.controllers_short(obs.nodes, h.id)
            if short is None:
                why, urgent = (
                    tr(
                        "A security update that was installed at once takes effect only after a "
                        "reboot; your setting installs security updates at once, so the reboot "
                        "does not wait for the window either"
                    ),
                    True,
                )
            else:
                why = trn(
                    "A security update that was installed at once takes effect only after a "
                    "reboot. Rebooting now would leave {left} of {needed} needed controller, so "
                    "the reboot waits for the maintenance window",
                    "A security update that was installed at once takes effect only after a "
                    "reboot. Rebooting now would leave {left} of {needed} needed controllers, "
                    "so the reboot waits for the maintenance window",
                    left=short[0],
                    needed=short[1],
                    by="needed",
                )
        return Proposal(
            Category.POWER,
            h.id,
            tr("Reboot {name}", name=h.name),
            why,
            [Step(action="host.reboot", params={"host": h.id})],
            urgent=urgent,
            key=f"reboot:{h.id}",
        )

    @staticmethod
    def _forwarders(svc: Service) -> Proposal:
        """Forwarders made before they had a health check interval, on a Podman that
        cannot give them one in place (older than 5.3): made anew, as a job in the
        maintenance window - their ports are away for a moment."""
        names = sorted(svc.unchecked_forwarders)
        return Proposal(
            Category.MAINTENANCE,
            f"workload/{svc.workload_id}",
            tr("Make the port forwarders of {name} anew with a health check", name=svc.name),
            trn(
                "Podman on its machine is older than 5.3 and cannot give its running "
                "forwarder ({names}) a health check interval, so it shows as starting "
                "for good. Making it anew interrupts its port for a moment",
                "Podman on its machine is older than 5.3 and cannot give its {count} running "
                "forwarders ({names}) a health check interval, so they show as starting "
                "for good. Making them anew interrupts their ports for a moment",
                count=len(names),
                names=", ".join(names),
            ),
            [
                Step(
                    action="workload.forwarders",
                    params={"workload": svc.workload_id, "names": names},
                )
            ],
            key=f"forwarders:{svc.workload_id}",
        )

    def _firewall_left(self, obs: Observations) -> list[Proposal]:
        """What an unfinished firewall job left behind: offered as a job a person approves,
        one per job. Declined, it is not offered again; after a failure not for a day."""
        out = []
        for offer in obs.firewall_left:
            key = LEFT_KEY + offer["note"]
            ended = [
                j for j in self.engine.list(key=key)
                if j.state in (
                    JobState.REJECTED, JobState.FAILED, JobState.ROLLED_BACK)
            ]  # fmt: skip
            now = datetime.now(UTC)
            if any(j.state == JobState.REJECTED or now - j.updated_at < OFFER_AGAIN for j in ended):
                continue
            out.append(
                Proposal(
                    Category.NETWORK,
                    offer["target"],
                    tr("Take away what turning the firewall on left behind"),
                    tr(
                        "A job that turned on the firewall of {cluster} did not finish, and "
                        "rules or lists it wrote are still there. The preview names each one. "
                        "Decline this job to keep them.",
                        cluster=offer["cluster"],
                    ),
                    [
                        Step(
                            action="proxmox.firewall_cleanup",
                            params={"note": offer["note"], PERSON: True},
                        )
                    ],
                    key=key,
                    ask=True,
                )
            )
        return out

    def _own_data(self, svc: Service, now: datetime) -> Proposal | None:
        """Data an earlier container left in its range, whose owner can be told: offered
        as a job a person approves, whatever the policy says (it changes the data's
        owner). Once such a job ended (declined, failed or done), the same finding is not
        offered again for a day; a changed one is."""
        volumes = {k: v for k, v in sorted(svc.lost_data.items()) if v.get("known")}
        key = f"own-data:{svc.workload_id}"
        ended = [
            j for j in self.engine.list(key=key)
            if j.state in (
                JobState.REJECTED, JobState.FAILED, JobState.ROLLED_BACK, JobState.SUCCEEDED)
        ]  # fmt: skip
        if ended:
            last = max(ended, key=lambda j: j.updated_at)
            same = last.steps and last.steps[0].params.get("volumes") == volumes
            if same and now - last.updated_at < OFFER_AGAIN:
                return None
        return Proposal(
            Category.DEPLOY,
            f"workload/{svc.workload_id}",
            tr("Give {name} its data back", name=svc.name),
            tr(
                "{name} cannot write its data: it belongs to the user range of an earlier "
                "container (made again by an OpsTend before this was fixed). The files move "
                "to its range, each keeping its user inside the container",
                name=svc.name,
            ),
            [
                Step(
                    action="workload.own_data",
                    params={"workload": svc.workload_id, "volumes": volumes, PERSON: True},
                )
            ],
            key=key,
        )

    def _memory_guard(self, f: Finding, obs: Observations, now: datetime) -> Proposal | None:
        """The order for running out of memory, offered once per host as a job a person
        approves. A "no" stays a no; after a failure or a success it is not offered again
        for a day."""
        early = bool(f.params.get("early"))
        key = (EARLY_KEY if early else MEMORY_KEY) + f.target
        ended = [
            j for j in self.engine.list(key=key)
            if j.state in (
                JobState.REJECTED, JobState.FAILED, JobState.ROLLED_BACK, JobState.SUCCEEDED)
        ]  # fmt: skip
        mark = "keep_early" if early else "keep_order"
        kept = (self.engine.store.get(host_mode.KIND, f.target) or {}).get(mark)
        # The early guard is not tried again by itself after a failure either: a package
        # that is not there will not be there tomorrow. The page of the machine offers it.
        no = (JobState.REJECTED, JobState.FAILED) if early else (JobState.REJECTED,)
        if kept or any(j.state in no or now - j.updated_at < OFFER_AGAIN for j in ended):
            return None
        name = next((h.name for h in obs.hosts if h.id == f.target), f.target)
        if early:
            step = {"host": f.target, "on": True, "early": True, PERSON: True,
                    "soft_mb": int(f.params["soft_mb"]), "hard_mb": int(f.params["hard_mb"])}  # fmt: skip
            return Proposal(
                Category.HARDENING,
                f.target,
                tr("Act before the memory of {name} is gone", name=name),
                tr(
                    "On {name} only the kernel acts, when nothing is left. earlyoom would "
                    "act a little before, in the order that is set. Decline this job to "
                    "leave it as it is",
                    name=name,
                ),
                [Step(action="host.memory_guard", params=step)],
                key=key,
                ask=True,
            )
        return Proposal(
            Category.HARDENING,
            f.target,
            tr("Protect the memory of {name}", name=name),
            tr(
                "When memory runs out on {name}, the kernel ends what it likes. This sets "
                "the order: required services last, throwaway work first. Decline this job "
                "to leave it as it is",
                name=name,
            ),
            [Step(action="host.memory_guard", params={"host": f.target, "on": True, PERSON: True})],
            key=key,
            ask=True,
        )

    def _keys_only(self, f: Finding, obs: Observations, now: datetime) -> Proposal | None:
        """A host the internet reaches should allow SSH keys only: offered as a job a
        person approves. Declining it sets "keep passwords" for the host, which a person
        can change on its page; after a failure or a success it is not offered again for a
        day."""
        key = KEYS_ONLY_KEY + f.target
        ended = [
            j for j in self.engine.list(key=key)
            if j.state in (
                JobState.REJECTED, JobState.FAILED, JobState.ROLLED_BACK, JobState.SUCCEEDED)
        ]  # fmt: skip
        setting = self.engine.store.get(host_mode.KIND, f.target) or {}
        no = next((j for j in ended if j.state == JobState.REJECTED), None)  # the newest
        if setting.get("keep_passwords") or (no and no.id != setting.get("declined_job")):
            return None
        if any(j.state != JobState.REJECTED and now - j.updated_at < OFFER_AGAIN for j in ended):
            return None
        name = next((h.name for h in obs.hosts if h.id == f.target), f.target)
        return Proposal(
            Category.HARDENING,
            f.target,
            tr("Allow SSH keys only on {name}", name=name),
            tr(
                "The internet reaches {name}, and it accepts passwords over SSH, so they can "
                "be guessed. Decline this job to keep passwords here",
                name=name,
            ),
            [Step(action=ssh_keys.ACTION, params={"host": f.target})],
            key=key,
            ask=True,
        )

    def propose(self, obs: Observations, now: datetime | None = None) -> list[Proposal]:
        now = now or datetime.now(UTC)
        out: list[Proposal] = []
        out += self._firewall_left(obs)
        gone = {f"wl-{w['id']}" for w in obs.workloads if w.get("data_gone")}
        for svc in obs.services:
            history = obs.probes.get(svc.id, [])
            recent = history[-self.failures :]
            if (
                len(recent) == self.failures
                and all(r == ProbeResult.UNHEALTHY for r in recent)
                and not (svc.workload_id and restarts.held(svc, now))
                and svc.id not in gone  # nothing starts it without its data
            ):
                out.append(
                    Proposal(
                        Category.RESTART,
                        f"service/{svc.id}",
                        tr("Restart {svc_name}", svc_name=svc.name),
                        self._why(f"service/{svc.id}"),
                        [Step(action="service.restart", params={"service": svc.id})],
                        key=f"restart:{svc.id}",
                    )
                )
            if svc.unchecked_forwarders and svc.workload_id:
                out.append(self._forwarders(svc))
            if svc.workload_id and any(v.get("known") for v in svc.lost_data.values()):
                if (offer := self._own_data(svc, now)) is not None:
                    out.append(offer)
        for node in obs.nodes:
            if NodeState(node.state) == NodeState.DOWN and not _holds_roles(obs, node.id):
                # Nothing left to move: it is simply down, until it returns or goes.
                out.append(
                    Proposal(
                        Category.RESCHEDULE,
                        f"node/{node.id}",
                        tr("{node_name} is down", node_name=node.name),
                        tr(
                            "It has not reported since {node_last_seen:%H:%M}; its roles have moved. If it will not return, remove it under Cluster and roles",
                            node_last_seen=node.last_seen,
                        ),
                        [],
                        urgent=True,
                        key=f"reschedule:{node.id}",
                    )
                )
            elif NodeState(node.state) == NodeState.DOWN:
                out.append(
                    Proposal(
                        Category.RESCHEDULE,
                        f"node/{node.id}",
                        tr("Move roles off {node_name}", node_name=node.name),
                        tr(
                            "{node_name} has not reported since {node_last_seen:%H:%M}",
                            node_name=node.name,
                            node_last_seen=node.last_seen,
                        ),
                        [Step(action="cluster.replace_node", params={"node": node.id})],
                        urgent=True,
                        key=f"reschedule:{node.id}",
                    )
                )
        for f in obs.findings:
            if f.action == "host.memory_guard" and f.resolved_at is None:
                if (order := self._memory_guard(f, obs, now)) is not None:
                    out.append(order)
            if f.action == ssh_keys.ACTION and f.exposed and f.resolved_at is None:
                if (keys := self._keys_only(f, obs, now)) is not None:
                    out.append(keys)
        closing: set[str] = set()
        for f in obs.findings:
            if f.kev and f.exposed and f.resolved_at is None and f.target.startswith("workload/"):
                app = f.target.removeprefix("workload/")
                if app in closing:
                    continue
                closing.add(app)
                if obs.public_entries.get(app):
                    # The entry is how the internet reaches it: closing that door is
                    # enough, and the application keeps working inside.
                    out.append(
                        Proposal(
                            Category.QUARANTINE,
                            f.target,
                            tr("Withdraw public access to {obs_name_service}",
                               obs_name_service=obs.name(app)),
                            tr(
                                "{cve} is known to be exploited, and the internet reaches the "
                                "application",
                                cve=f.cve,
                            ),
                            [
                                Step(action="publication.withdraw", params={"publication": pub})
                                for pub in obs.public_entries[app]
                            ],
                            urgent=True,
                            key=f"quarantine:{f.target}",
                        )
                    )  # fmt: skip
                    continue
                out.append(
                    Proposal(
                        Category.QUARANTINE,
                        f.target,
                        tr("Close {name} off", name=obs.name(app)),
                        tr(
                            "{cve} is known to be exploited, and the internet reaches the "
                            "application",
                            cve=f.cve,
                        ),
                        [Step(action="workload.close", params={"workload": app})],
                        urgent=True,
                        key=f"quarantine:{f.target}",
                    )
                )
        for f in obs.findings:
            if f.kev and f.exposed and f.resolved_at is None:
                service = f.target.removeprefix("service/")
                if service in obs.publications:
                    out.append(
                        Proposal(
                            Category.QUARANTINE,
                            f.target,
                            tr(
                                "Withdraw public access to {obs_name_service}",
                                obs_name_service=obs.name(service),
                            ),
                            tr(
                                "{f_cve} is known to be exploited and the service is reachable from the internet",
                                f_cve=f.cve,
                            ),
                            [
                                Step(
                                    action="publication.withdraw",
                                    params={"publication": obs.publications[service]},
                                )
                            ],
                            urgent=True,
                            key=f"quarantine:{service}",
                        )
                    )
        if obs.entry_stale:
            out.append(
                Proposal(
                    Category.RESTART,
                    "entry/public",
                    tr("Bring the public entry up to date"),
                    tr("What the entry serves no longer matches the public entries"),
                    [Step(action="entry.apply", params={})],
                    key="entry:apply",
                )
            )
        for h in obs.hosts:
            if h.needs_reboot and h.platform == "linux":
                out.append(self._reboot(h, obs))
        security_by_target: dict[str, list[Update]] = defaultdict(list)
        all_by_target: dict[str, list[Update]] = defaultdict(list)
        for u in obs.updates:
            if u.kind != "package":
                continue
            mode = obs.update_modes.get(u.target, "security")
            if mode == "all":
                all_by_target[u.target].append(u)
            elif mode == "security" and u.security:
                security_by_target[u.target].append(u)
        hosts = {h.id: h for h in obs.hosts}
        for target, ups in all_by_target.items():
            removes = hosts[target].update_removes if target in hosts else []
            out.append(
                Proposal(
                    Category.PATCH,
                    target,
                    trn(
                        "Install {count} update on {name}",
                        "Install {count} updates on {name}",
                        count=len(ups),
                        name=obs.name(target),
                    ),
                    _removing(tr("This machine installs all updates by itself"), removes),
                    update_steps(target, False, obs.way_backs.get(target, Way()), removes),
                    key=f"patch:{target}",
                    ask=bool(removes),
                    security=any(u.security for u in ups) or bool(_fixes(obs, target)),
                    fixes=_fixes(obs, target),
                    note=self._reboot_note(obs.way_backs.get(target, Way())),
                )
            )
        for target, ups in security_by_target.items():
            removes = hosts[target].security_update_removes if target in hosts else []
            out.append(
                Proposal(
                    Category.PATCH,
                    target,
                    trn(
                        "Install {len_ups} security update on {obs_name_target}",
                        "Install {len_ups} security updates on {obs_name_target}",
                        len_ups=len(ups),
                        obs_name_target=obs.name(target),
                        by="len_ups",
                    ),
                    _removing(tr("Security updates are available"), removes),
                    update_steps(target, True, obs.way_backs.get(target, Way()), removes),
                    key=f"patch:{target}",
                    ask=bool(removes),
                    security=True,
                    fixes=_fixes(obs, target),
                    note=self._reboot_note(obs.way_backs.get(target, Way())),
                )
            )
        for wl in obs.workloads:
            expires = wl.get("expires_at")
            if (
                wl.get("environment") == "sandbox"
                and expires
                and wl.get("state") not in ("removed", "expired")
                and datetime.fromisoformat(expires) <= now
            ):
                out.append(
                    Proposal(
                        Category.SANDBOX,
                        f"workload/{wl['id']}",
                        tr("Remove expired sandbox {name}", name=wl["name"]),
                        tr(
                            "The sandbox was meant to run until {time}",
                            time=expires[:16].replace("T", " "),
                        ),
                        [
                            Step(
                                action="workload.remove",
                                params={"workload": wl["id"], "purge": True},
                            )
                        ],
                        key=f"sandbox:{wl['id']}",
                    )
                )
        for wl in obs.workloads:
            # A system service a person stopped that runs anyway (see
            # Runtime._stopped_but_running): only ever with a person's approval.
            if not (
                wl.get("keep_stopped")
                and wl.get("state") == "running"
                and (wl.get("definition") or {}).get("provides")
            ):
                continue
            out.append(
                Proposal(
                    Category.POWER,
                    f"workload/{wl['id']}",
                    tr("Stop {name} again", name=wl["name"]),
                    tr(
                        "A person stopped this system service, and it runs again: started "
                        "outside OpsTend or by a restart of its machine. Start it in OpsTend "
                        "to keep it running"
                    ),
                    [
                        Step(
                            action="workload.power",
                            params={"workload": wl["id"], "action": "stop"},
                        )
                    ],
                    key=f"keep-stopped:{wl['id']}",
                    ask=True,
                )
            )
        for node in obs.nodes:
            end = node.cert_expires
            if end is not None and end - now < CERT_WARNING:
                out.append(
                    Proposal(
                        Category.UPGRADE,
                        f"node/{node.id}",
                        tr("The certificate of {name} runs out soon", name=node.name),
                        tr(
                            "It ends on {end:%Y-%m-%d}; after that the node drops out of the cluster. Check that it can reach a node that can renew it",
                            end=end,
                        ),
                        [],
                        urgent=True,
                        key=f"certificate:{node.id}",
                    )
                )
        out += recovery.propose(
            obs.workloads, obs.backups, obs.nodes, obs.hosts, now, obs.name, obs.held
        )
        # What installs a new image waits until that was checked (security.candidates),
        # so that the job somebody approves says what is inside it.
        unchecked = candidates.awaited(obs.app_updates, now)
        out += [
            p for p in app_updates.propose(
                obs.workloads, obs.app_updates, obs.name, obs.adapter_updates,
                obs.app_notes, obs.findings, obs.update_reviews, obs.reviews_ok,
            )
            if p.target.removeprefix("workload/") not in unchecked
            or all(step.action != "workload.update" for step in p.steps)
        ]  # fmt: skip
        out += gone_data.proposals(obs.workloads, obs.name)
        # The setting for security updates decides which of them run at once.
        out += service_uses.propose(obs.rewires, obs.name)
        for kept in obs.relocations_due:
            name = obs.name(kept["workload"])
            out.append(
                Proposal(
                    Category.DEPLOY,
                    f"workload/{kept['workload']}",
                    tr("Delete the old copy of {name}", name=name),
                    tr(
                        "{name} runs in its new place, and the old copy ({old}) has been kept "
                        "for the hold time. Deleting it frees its space; after this there is "
                        "no way back",
                        name=name,
                        old=kept["from_runtime"],
                    ),
                    [Step(action="workload.relocate_clean", params={"workload": kept["workload"]})],
                    key=f"relocate-clean:{kept['workload']}",
                    ask=True,
                )
            )
        security_timing.apply(out, self.governor.policy.security_updates)
        out += backups.propose(
            obs.workloads,
            obs.backups,
            now,
            self.governor.policy.window.timezone,
            obs.name,
            obs.backup_targets,
            obs.legacy_target,
            data_changed=obs.data_changed,
            state_to_outside=obs.state_to_outside,
            state_to_verify=obs.state_to_verify,
        )
        out += storage.propose(
            obs.storage_locations,
            obs.copy_nodes,
            now,
            {t[0] for t in obs.backup_targets or []},
            obs.backups,
            obs.legacy_target,
        )
        out += system_services.propose(obs.system_services)
        out += obs.own_update
        if any(w.get("cut_off") for w in obs.workloads):
            marked = any(d.get("cut_off") for d in obs.workloads)
            jobs = self.engine.list() if marked else []
            out += resume.propose(obs.workloads, jobs, obs.nodes, now, obs.name)
        if obs.vulnerability_gap:
            out = self._without_data(out, obs.vulnerability_gap)
        return out

    @staticmethod
    def _without_data(proposals: list[Proposal], gap: str) -> list[Proposal]:
        """While there is no usable vulnerability data. What is known stays known: the
        scan resolves no finding and the advisories of applications are kept, so the
        protective steps that rest on them (withdrawing exposure, an urgent patch, an
        update that fixes a known advisory) go ahead, and nothing is decided because a
        finding seems to be gone. Every decision that rests on the data says since when
        it is missing and why."""
        for p in proposals:
            if p.category in (Category.PATCH, Category.QUARANTINE) or p.key.startswith(
                ("app-update:", "app-update-advisory:", "adapter-update:")
            ):
                p.reason = both(p.reason, gap)
        return proposals

    @staticmethod
    def busy(obs: Observations) -> set[str]:
        """The applications busy for a moment (a backup, an update, a restore, a move, a
        test): they make no proposals until they run again, which says nothing about
        whether what waits for them is still needed."""
        out = {f"workload/{w['id']}" for w in obs.workloads if w.get("state") in BUSY}
        return out | Reconciler._behind(obs)

    @staticmethod
    def _behind(obs: Observations) -> set[str]:
        """The applications whose stored news still names an image that no longer runs
        (an update just finished): they make no proposals until the next look, which
        says nothing about whether what waits for them is still needed (#478)."""
        running = {
            w["id"]: {s.get("name"): s.get("image") for s in w.get("services") or []}
            for w in obs.workloads
            if w.get("state") == WorkloadState.RUNNING
        }
        return {
            f"workload/{doc['id']}"
            for doc in obs.app_updates
            if doc.get("id") in running
            and any(
                running[doc["id"]].get(i.get("service")) != i.get("current")
                for i in doc.get("items") or []
            )
        }

    @staticmethod
    def gone(obs: Observations, now: datetime) -> dict[str, str]:
        """The applications that were removed or ran out of time, with why their jobs
        end: a sandbox past its time expired before its approval if it never started
        (no `started_at`), else its time is over; anything else was removed."""
        out = {}
        for w in obs.workloads:
            if w.get("state") not in (WorkloadState.REMOVED, WorkloadState.EXPIRED):
                continue
            end = w.get("expires_at")
            expired = (
                w.get("environment") == "sandbox"
                and end is not None
                and datetime.fromisoformat(str(end)) <= now
            )
            if not expired:
                out[f"workload/{w['id']}"] = tr("The application was removed.")
            elif w.get("started_at") is None:
                out[f"workload/{w['id']}"] = tr("The sandbox expired before it was approved.")
            else:
                out[f"workload/{w['id']}"] = tr("The time of the sandbox is over.")
        return out

    async def _keep_declined(self) -> None:
        """A no to "SSH keys only" or to OpsTend's memory order becomes the host's own
        setting, once: it then no longer depends on the job staying in the list. Also the
        ones declined before this."""
        rejected = sorted(  # the database picks them: the rest of the history is not read
            (
                Job.model_validate(d)
                for d in self.engine.store.where("job", "state", JobState.REJECTED)
            ),
            key=lambda j: j.created_at,
            reverse=True,
        )
        for prefix, kept, said_to in (
            (KEYS_ONLY_KEY, "keep_passwords", "declined_job"),
            (MEMORY_KEY, "keep_order", "declined_order_job"),
            (EARLY_KEY, "keep_early", "declined_early_job"),
        ):
            newest: dict[str, str] = {}
            for job in rejected:  # newest first
                key = job.idempotency_key or ""
                if key.startswith(prefix):
                    newest.setdefault(key.removeprefix(prefix), job.id)
            for host_id, job_id in newest.items():
                doc = self.engine.store.get(host_mode.KIND, host_id) or {}
                if doc.get(said_to) != job_id:
                    await self._keep_setting({**doc, "id": host_id, kept: True, said_to: job_id})

    async def _keep_setting(self, doc: dict[str, Any]) -> None:
        """Write a host's settings the way the engine writes its jobs: replicated."""
        writer = self.engine._writer
        if writer is None:
            self.engine.store.put(host_mode.KIND, doc["id"], doc)
        else:
            await writer({"op": "put", "kind": host_mode.KIND, "id": doc["id"], "data": doc})

    async def act(
        self,
        proposals: list[Proposal],
        now: datetime | None = None,
        busy: Collection[str] = (),
        gone: Mapping[str, str] | None = None,
        known: Collection[str] | None = None,
    ) -> list[Incident]:
        """Turn proposals into jobs; one that cannot be previewed is left to a person.
        `busy`: targets whose jobs stay as they are, whether proposed now or not. `gone`:
        applications that are gone, with why the jobs that need them end. `known`: the
        ids of every application there is; one not among them was forgotten (removed
        with its data, nothing left of it) and is gone as well."""
        now = now or datetime.now(UTC)
        self.offered = {p.key for p in proposals if p.key and p.steps}
        await self._keep_declined()
        await self._withdraw_for_gone(gone or {}, known)
        await self._withdraw_outdated(proposals, now, busy)
        incidents: list[Incident] = []
        for p in proposals:
            try:
                incidents.append(await self._act_on(p, now))
            except JobError as exc:
                reason = str(exc.args[0]) if exc.args else ""
                incidents.append(_incident(p, p.key or p.target, reason, "needs_operator"))
        return incidents

    async def _withdraw_for_gone(
        self, gone: Mapping[str, str], known: Collection[str] | None = None
    ) -> None:
        """A job waiting to work on an application that is gone ends, whoever asked for
        it: approved, it would make the application again or fail (a sandbox started for
        a moment after its time). Removing it and the ways back stay."""
        for job in self.engine.list(open_only=True):
            if job.state not in (JobState.AWAITING_APPROVAL, JobState.SCHEDULED):
                continue
            if not any(s.action in NEEDS_THE_APPLICATION for s in job.steps):
                continue
            why = gone.get(job.target)
            wid = job.target.removeprefix("workload/")
            if why is None and known is not None and job.target != wid and wid not in known:
                why = _forgotten(wid, self.engine.list(target=job.target))
            if why is not None:
                await self.engine.withdraw(job.id, why)

    async def _withdraw_outdated(
        self, proposals: list[Proposal], now: datetime, busy: Collection[str] = ()
    ) -> None:
        """An offer whose reason is gone (the host is back, the version is installed) must
        not keep waiting for an approval. `proposals` is everything wanted right now. A job
        of an application busy for a moment stays: withdrawn, it would be made again once
        the application runs, with a new message and its approval links void (#478).
        """
        from opstend.workloads.subscribed import FOLLOWED

        wanted = {p.key for p in proposals if p.key}
        for job in self.engine.list(open_only=True):
            if not job.idempotency_key or job.idempotency_key in wanted:
                continue
            if job.target in busy:
                continue
            if job.requested_by != "system":
                continue  # a person prepared it (with the key, so that it is not made twice)
            if job.idempotency_key.startswith(FOLLOWED):
                continue  # a subscription's follow-up: made by its sync, not offered here
            if job.idempotency_key.startswith(own_update.KEY):
                # An approved or planned rollout of OpsTend is never taken back.
                if job.state == JobState.AWAITING_APPROVAL:
                    await self.engine.withdraw(job.id, tr("No longer needed."))
                continue
            waiting = job.state == JobState.AWAITING_APPROVAL or (
                job.state == JobState.SCHEDULED
                and job.not_before is not None
                and job.not_before > now
            )
            if waiting:
                await self.engine.withdraw(job.id, tr("No longer needed."))

    def _explained(self, p: Proposal, verdict: Verdict, now: datetime) -> tuple[str, bool]:
        """The reason of a proposal with the rule that decided when it runs. True when that
        rule also says what happens now (runs now, waits for the window)."""
        rule, text = None, None
        if p.timing is not None:
            start = None
            if verdict == Verdict.WAIT_WINDOW:
                start = self.governor.policy.window.next_open(now)[0]
            rule = security_timing.says(p.timing, verdict, start)
            text = rule or (security_timing.urgency(p.timing) if p.urgent else None)
        reason = both(p.reason, text) if text else p.reason
        if p.note:
            reason = both(reason, p.note)
        return reason, rule is not None

    def _open(self, p: Proposal) -> list[Job]:
        """The open jobs made earlier for the same thing."""
        if not p.key:
            return []
        return self.engine.list(open_only=True, key=p.key)

    def _known_cause(self, p: Proposal, now: datetime) -> tuple[Job, Cause] | None:
        """The last job for the same thing, if it failed for a cause that has not changed
        since (`known_causes`)."""
        if not p.key:
            return None
        earlier = self.engine.list(key=p.key)
        if not earlier:
            return None
        last = max(earlier, key=lambda job: job.created_at)
        if last.state not in (JobState.FAILED, JobState.ROLLED_BACK):
            return None
        cause = known_causes.last_cause(last)
        if cause is None or not known_causes.unchanged(
            cause, self.engine.store, last.updated_at, now
        ):
            return None
        return last, cause

    def _held_back(self, p: Proposal, now: datetime) -> Incident | None:
        """The incident of a job that failed and is not started again yet (`retry`)."""
        cooldown = self.governor.policy.budget.cooldown_minutes
        if (held := self._retries.held(p, cooldown, now)) is None:
            return None
        state, then = held
        return _incident(p, p.key, then, state)

    def _asked(self, p: Proposal) -> bool:
        """Whether a job for the same thing already waits for a person's approval."""
        return any(job.state == JobState.AWAITING_APPROVAL for job in self._open(p))

    def _under_way(self, p: Proposal, now: datetime) -> Job | None:
        """A job for the same thing that runs, or that the rules started and that only
        waits for its turn."""
        for job in self._open(p):
            if job.state in (JobState.RUNNING, JobState.VERIFYING):
                return job
            due = job.not_before is None or job.not_before <= now
            if job.state == JobState.SCHEDULED and job.by_policy and due:
                return job
        return None

    async def _follow(
        self, job: Job, p: Proposal, reason: str, verdict: Verdict, now: datetime
    ) -> Job:
        """A job made earlier for the same thing, which has not started, follows how it is
        judged now: the setting for security updates, a newly known exploited flaw or the
        controllers may have changed since."""
        if job.urgent == p.urgent and (p.timing is None or str(job.reason) == str(reason)):
            return job
        not_before = job.not_before
        if verdict == Verdict.RUN:
            not_before = None
        elif verdict == Verdict.WAIT_WINDOW:
            not_before = self.governor.policy.window.next_open(now)[0]
        return await self.engine.reconsider(
            job.id, urgent=p.urgent, reason=reason, not_before=not_before
        )

    async def _act_on(self, p: Proposal, now: datetime) -> Incident:
        if not p.steps:  # something only a person can sort out
            return _incident(p, p.key or p.target, "", "needs_operator")
        budget = p.budget or p.target
        under_way = self._under_way(p, now)
        if under_way is not None:
            # Started already: the rules said their part then. Asked again, the cooldown
            # of that start would call it blocked and send "needs you" while it runs.
            return Incident(
                id=p.key or under_way.id,
                target=p.target,
                title=p.title,
                detail=under_way.stored_text("reason"),
                severity=Severity.HIGH if p.urgent else Severity.MEDIUM,
                state="handling",
                job_id=under_way.id,
            )
        if (known := self._known_cause(p, now)) is not None:
            # The last attempt failed for a reason that still holds: another one would
            # fail the same way. Name the reason and what helps, and wait for a change.
            failed, cause = known
            return Incident(
                id=p.key or failed.id,
                target=p.target,
                title=p.title,
                detail=tr(
                    "The last attempt did not work, and its cause has not changed: {cause}. "
                    "{next}.",
                    cause=cause.text(),
                    next=cause.next_step(),
                ),
                severity=Severity.HIGH,
                state="needs_operator",
                job_id=failed.id,
            )
        if held := self._held_back(p, now):
            return held
        decision = self.governor.decide(
            p.category, budget, urgent=p.urgent, now=now, reviewed=p.reviewed
        )
        verdict = Verdict(decision.verdict)
        if p.ask and verdict in (Verdict.RUN, Verdict.WAIT_WINDOW, Verdict.BLOCKED):
            # Cooldown and budget bound what runs by itself; a job that waits for a
            # person spends nothing, so a spent budget does not hold the question back.
            verdict = Verdict.WAIT_APPROVAL
            decision = Decision(verdict=verdict, reason=tr("Policy: needs approval."))
        if verdict in (Verdict.RUN, Verdict.WAIT_WINDOW) and self._asked(p):
            # It waits for a person already: the rules neither start it nor spend for it.
            verdict = Verdict.WAIT_APPROVAL
            decision = Decision(verdict=verdict, reason=tr("Policy: needs approval."))
        reason, told = self._explained(p, verdict, now)
        if verdict == Verdict.BLOCKED:
            return _incident(
                replace(p, reason=reason), p.key or p.target, decision.reason, "needs_operator"
            )
        if verdict not in (Verdict.RUN, Verdict.WAIT_WINDOW, Verdict.WAIT_APPROVAL):
            return _incident(
                replace(p, reason=reason), p.key or p.target, decision.reason, "waiting",
                urgent_only=True,
            )  # fmt: skip
        made = Job(
            title=p.title,
            category=p.category,
            target=p.target,
            reason=reason,
            steps=p.steps,
            idempotency_key=p.key or None,
            urgent=p.urgent,
        )
        state = "waiting"
        if verdict == Verdict.RUN:
            job = await self.engine.preview(made, auto_approve=True)
            state = "handling"
        elif verdict == Verdict.WAIT_WINDOW:
            made.not_before = self.governor.policy.window.next_open(now)[0]
            job = await self.engine.preview(made, auto_approve=True)
        else:
            job = await self.engine.preview(made)
        started = job.id == made.id
        if not started:
            waited = job.not_before is not None
            job = await self._follow(job, p, reason, verdict, now)
            started = waited and job.not_before is None  # moved forward just now
        if verdict == Verdict.RUN and started:
            # Spent once, when the rules start it; not again each round until it runs.
            self.governor.spend(p.category, budget, now)
        severity = Severity.HIGH if p.urgent else Severity.MEDIUM
        return Incident(
            id=p.key or job.id,
            target=p.target,
            title=p.title,
            detail=reason if told else both(reason, decision.reason),
            severity=severity,
            state=state,
            job_id=job.id,
        )
