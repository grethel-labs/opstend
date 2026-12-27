"""Automation policy: how much OpsTend may do on its own.

Autonomy is set per action category. Budgets and cooldowns stop retry loops.
The kill switch pauses every automatic change while observation continues.
"""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, SkipValidation, field_validator

from opstend.core.models import Model
from opstend.core.windows import Window
from opstend.i18n import tr


class Autonomy(StrEnum):
    OBSERVE = "observe"  # record only
    PROPOSE = "propose"  # prepare a job and wait for approval
    AUTO = "auto"  # run automatically within budgets and windows


class Category(StrEnum):
    RESTART = "restart"  # restart an unhealthy service or guest
    RESCHEDULE = "reschedule"  # move a role or workload off a failed node
    PATCH = "patch"  # security updates of OS packages
    UPGRADE = "upgrade"  # feature updates (OpsTend, Proxmox, firmware, apps)
    QUARANTINE = "quarantine"  # withdraw exposure of a critically vulnerable service
    NETWORK = "network"  # changes on switches, VLANs, firewall
    HARDENING = "hardening"  # changes that fix a security finding
    DEPLOY = "deploy"  # create or change workloads
    BACKUP = "backup"  # run backups and restore tests
    POWER = "power"  # start/stop/reboot guests and hosts
    SANDBOX = "sandbox"  # remove expired sandboxes
    # Install and repair OpsTend's own system services (the vulnerability data service).
    SYSTEM = "system"
    # Settings of the containers OpsTend runs beside applications (such as the port
    # forwarders) that cannot change in place: made anew, in the maintenance window.
    MAINTENANCE = "maintenance"
    # The update of OpsTend itself to a newer release. Its own area, so that a fleet
    # which installs feature updates by itself is not asked nothing about its own
    # controllers.
    OPSTEND = "opstend"
    # Following a machine of the fleet to its new address (see cluster.follow).
    ADDRESS = "address"


DISRUPTIVE = {
    Category.PATCH,
    Category.UPGRADE,
    Category.POWER,
    Category.NETWORK,
    Category.HARDENING,
    Category.MAINTENANCE,
    Category.OPSTEND,
}


class Budget(Model):
    max_actions: int = 3
    per_minutes: int = 60
    cooldown_minutes: int = 10


# Where the replicated store keeps the setting below, apart from the policy.
SECURITY_UPDATES = "security_updates"
# Apart for the same reason: whether a node cut off from the cluster backs up.
ISLAND_BACKUPS = "island_backups"
# Settings kept apart from the stored policy: a node of an earlier version reads the
# policy strictly and, during a rollout, must still read the one it knows.
OWN_UPDATE_WAIT = "own_update_wait_days"
APART = frozenset({SECURITY_UPDATES, ISLAND_BACKUPS, OWN_UPDATE_WAIT})


class SecurityTiming(StrEnum):
    """When security updates (of hosts, and of applications that fix a security finding or
    advisory) install."""

    AT_ONCE = "at_once"  # every security update when it is found
    EXPLOITED_AT_ONCE = "exploited_at_once"  # known exploited at once, the rest in the window
    IN_WINDOW = "in_window"  # all in the window, even known exploited ones


class SecurityUpdates(Model):
    """When security updates run. It changes only *when* an update runs that the autonomy
    level allows, never *whether*; budgets, cooldowns and the kill switch still apply.
    Withdrawing or closing off an exposed application with a known exploited flaw is
    protection, not an update, and does not depend on it."""

    timing: SecurityTiming = Field(
        default=SecurityTiming.EXPLOITED_AT_ONCE,
        description="`at_once`: every security update runs when it is found. "
        "`exploited_at_once` (default): those that fix a known exploited flaw run at once, "
        "the rest in the maintenance window. `in_window`: all wait for the maintenance "
        "window, even fixes of known exploited flaws.",
    )
    min_severity: Literal["high", "critical"] | None = Field(
        default=None,
        description="With `exploited_at_once`, also at once: updates that fix a flaw of at "
        "least this severity (`critical` or `high`). Empty: off.",
    )
    min_epss: float | None = Field(
        default=None,
        gt=0,
        le=1,
        description="With `exploited_at_once`, also at once: updates that fix a flaw whose "
        "EPSS probability of being exploited soon is at least this (0 to 1, for example "
        "0.1). Empty: off.",
    )


class Policy(Model):
    autonomy: dict[str, Autonomy] = Field(
        default_factory=lambda: {  # type: ignore[arg-type,unused-ignore]
            Category.RESTART: Autonomy.AUTO,
            Category.RESCHEDULE: Autonomy.AUTO,
            Category.PATCH: Autonomy.AUTO,
            Category.UPGRADE: Autonomy.PROPOSE,
            Category.QUARANTINE: Autonomy.PROPOSE,
            Category.NETWORK: Autonomy.PROPOSE,
            Category.HARDENING: Autonomy.PROPOSE,
            Category.DEPLOY: Autonomy.PROPOSE,
            Category.BACKUP: Autonomy.AUTO,
            Category.POWER: Autonomy.PROPOSE,
            Category.SANDBOX: Autonomy.AUTO,
            Category.SYSTEM: Autonomy.AUTO,
            Category.MAINTENANCE: Autonomy.AUTO,
            Category.OPSTEND: Autonomy.PROPOSE,
            Category.ADDRESS: Autonomy.AUTO,
        }
    )
    budget: Budget = Field(default_factory=Budget)
    window: Window = Field(default_factory=Window)
    kill_switch: bool = False

    @field_validator("autonomy", mode="after")
    @classmethod
    def _system_like_recovery(cls, autonomy: dict[str, Autonomy]) -> dict[str, Autonomy]:
        """A policy stored before the category `system` existed: OpsTend's own system
        services are set up and repaired as freely as applications are recovered."""
        if Category.SYSTEM.value not in autonomy and autonomy:
            autonomy = {
                **autonomy,
                Category.SYSTEM.value: autonomy.get(Category.RESCHEDULE.value, Autonomy.PROPOSE),
            }
        # One stored before `maintenance` existed: OpsTend's own helper containers are
        # kept up as freely as services are restarted.
        if Category.MAINTENANCE.value not in autonomy and autonomy:
            autonomy = {
                **autonomy,
                Category.MAINTENANCE.value: autonomy.get(Category.RESTART.value, Autonomy.PROPOSE),
            }
        # One stored before `hardening` existed: these changes ran under `network`, and
        # its rule keeps holding for them until somebody sets theirs.
        if Category.HARDENING.value not in autonomy and autonomy:
            autonomy = {
                **autonomy,
                Category.HARDENING.value: autonomy.get(Category.NETWORK.value, Autonomy.PROPOSE),
            }
        # One stored before `opstend` existed: a person approves, whatever the rule for
        # feature updates says. An update of OpsTend never turns that on by itself.
        if Category.OPSTEND.value not in autonomy and autonomy:
            autonomy = {**autonomy, Category.OPSTEND.value: Autonomy.PROPOSE}
        # One stored before `address` existed: as free as recovery was there.
        if Category.ADDRESS.value not in autonomy and autonomy:
            autonomy = {
                **autonomy,
                Category.ADDRESS.value: autonomy.get(Category.RESCHEDULE.value, Autonomy.PROPOSE),
            }
        return autonomy

    require_backup_before_disruptive: bool = True
    # While a node is cut off from the cluster, back up its applications to the same
    # machine at their usual schedule (see selfmanage.island). Off by default: such a
    # copy does not survive the loss of the machine, and it takes room on it.
    island_backups: bool = False
    own_update_wait_days: float = Field(
        default=1,
        ge=0,
        le=14,
        description="How long a release of OpsTend has been published before OpsTend "
        "proposes it (days; 0: at once). The button on Updates always takes the newest.",
    )
    # Absent in policies saved before it existed: today's rule (known exploited at once).
    security_updates: SecurityUpdates = Field(
        default_factory=SecurityUpdates,
        description="When security updates install: at once, known exploited at once and "
        "the rest in the maintenance window (default), or all in the window.",
    )


def stored(
    policy: str | None,
    security_updates: str | None,
    island_backups: str | None = None,
    own_update_wait: str | None = None,
) -> Policy:
    """The policy as the replicated store keeps it: the policy, and apart from it the
    settings for security updates (`SECURITY_UPDATES`) and for backups while cut off
    (`ISLAND_BACKUPS`). Missing parts are the defaults."""
    found = Policy.model_validate_json(policy) if policy else Policy()
    if security_updates:
        found.security_updates = SecurityUpdates.model_validate_json(security_updates)
    if island_backups:
        found.island_backups = island_backups == "true"
    if own_update_wait:
        found.own_update_wait_days = float(own_update_wait)
    return found


class Verdict(StrEnum):
    RUN = "run"
    WAIT_APPROVAL = "wait_approval"
    WAIT_WINDOW = "wait_window"
    RECORD_ONLY = "record_only"
    BLOCKED = "blocked"


class Decision(Model):
    verdict: Verdict
    # Kept as given: validating would turn a translatable text into a plain string.
    reason: Annotated[str, SkipValidation]


class Governor:
    """Applies a policy to proposed automatic actions and tracks budgets."""

    def __init__(self, policy: Policy) -> None:
        self.policy = policy
        self._history: dict[str, deque[datetime]] = defaultdict(deque)

    def decide(
        self,
        category: Category,
        target: str,
        *,
        urgent: bool = False,
        now: datetime | None = None,
        reviewed: bool = False,
    ) -> Decision:
        """`reviewed`: a job of the update rule `autonomous` (a review, or the takeover of
        a review that passed). The rule approves it where its category waits for approval;
        everything else of its category applies (`workloads.reviews`)."""
        now = now or datetime.now(UTC)
        level = Autonomy(self.policy.autonomy.get(category, Autonomy.PROPOSE))
        if level is Autonomy.OBSERVE:
            return Decision(
                verdict=Verdict.RECORD_ONLY,
                reason=tr("Policy: report only."),
            )
        if level is Autonomy.PROPOSE and not reviewed:
            return Decision(
                verdict=Verdict.WAIT_APPROVAL,
                reason=tr("Policy: needs approval."),
            )
        if self.policy.kill_switch:
            return Decision(
                verdict=Verdict.WAIT_APPROVAL,
                reason=tr("The kill switch is on."),
            )
        key = f"{category}:{target}"
        history = self._history[key]
        budget = self.policy.budget
        while history and now - history[0] > timedelta(minutes=budget.per_minutes):
            history.popleft()
        if history and now - history[-1] < timedelta(minutes=budget.cooldown_minutes):
            return Decision(
                verdict=Verdict.BLOCKED,
                reason=tr("Cooldown active."),
            )
        if len(history) >= budget.max_actions:
            return Decision(
                verdict=Verdict.BLOCKED,
                reason=tr("Retry budget used up."),
            )
        if category in DISRUPTIVE and not urgent and not self.policy.window.is_open(now):
            start, _ = self.policy.window.next_open(now)
            return Decision(
                verdict=Verdict.WAIT_WINDOW,
                reason=tr("Waits for the window on {start:%a %H:%M}.", start=start),
            )
        if reviewed and level is Autonomy.PROPOSE:
            return Decision(
                verdict=Verdict.RUN,
                reason=tr("Approved by the policy: the update rule autonomous and its review."),
            )
        return Decision(verdict=Verdict.RUN, reason=tr("Within policy."))

    def spend(self, category: Category, target: str, now: datetime | None = None) -> None:
        self._history[f"{category}:{target}"].append(now or datetime.now(UTC))


PRESETS: dict[str, dict[str, Autonomy]] = {
    # Prepare everything, change nothing without a person.
    "careful": {c.value: Autonomy.PROPOSE for c in Category}
    | {Category.SANDBOX.value: Autonomy.AUTO},
    # The default: self-healing, security patches and backups run on their own.
    "balanced": dict(Policy().autonomy),
    # Full automation: everything runs within budgets, windows and the kill switch.
    "full": {c.value: Autonomy.AUTO for c in Category},
}


def preset(name: str, current: Policy) -> Policy:
    """`current` with the autonomy of a preset; budgets, window and kill switch stay."""
    updated = current.model_copy(deep=True)
    updated.autonomy = dict(PRESETS[name])
    return updated
