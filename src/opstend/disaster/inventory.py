"""The recovery inventory: for every slot of a system service, what durable state its
provider holds, how a consistent copy is taken, where it goes, what is made again, and
who owns backup and restore. Next to it, what the cluster knows now: the latest backup,
the latest copy outside the fleet and the latest restore test, each told apart.

The inventory is data, not prose, so that a test can insist on it: a slot without an
entry fails the build (`tests/test_recovery_inventory.py`), and an application that
fills a slot but keeps state its adapter does not mark for backup is reported as a gap.
A new stateful provider needs its entry before it can be enabled.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from opstend.disaster import copies, drills
from opstend.i18n import tr
from opstend.system_services import Provider, Slot
from opstend.workloads import locations, outside_damage
from opstend.workloads.backups import Backup, BackupKind
from opstend.workloads.models import Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.runtime import Runtime

STATEFUL = "stateful"
STATELESS = "stateless"
OPERATOR = "operator"  # somebody else's: OpsTend holds no state of it and cannot restore it
PLANNED = "planned"

# Where each kind of state is taken care of.
CONTROLLER_COPY = "OpsTend's own state copy (encrypted for the recovery code)"
APP_BACKUP = "Application backup (restic repository on the keeping host)"
OFFSITE = "Storage outside the fleet (restic, S3 or SFTP, encrypted)"


@dataclass(frozen=True)
class Spec:
    kind: str
    state: tuple[str, ...]  # what must survive
    backup: str  # how a consistent copy is taken
    destination: str  # where it goes, and for how long
    regenerated: tuple[str, ...]  # what is made again or downloaded, not backed up
    owner: str  # who owns backup and restore
    restore: str  # how it comes back, in order
    # Whether the slot's provider is an application with volumes of its own.
    volumes: bool = False


def _controller(*state: str, regenerated: tuple[str, ...] = ()) -> Spec:
    return Spec(
        STATEFUL,
        state,
        "A consistent dump of the cluster's replicated store, written by the leader at most "
        "ten minutes after a change and at least daily; sealed for the recovery code.",
        f"{CONTROLLER_COPY}: newest 7 on every node; the newest also goes to {OFFSITE.lower()}.",
        regenerated,
        "OpsTend, restored by the administrator with the recovery code",
        "opstend recovery restore, or Restore my OpsTend on a fresh machine",
    )


_THE_STORAGE = Spec(
    STATEFUL,
    (
        "Repository location, host-key or CA pin, repository passwords and access keys "
        "(sealed in OpsTend's state, so they travel in the state copy)",
        "The repository itself, held by the provider of the storage",
    ),
    "restic writes a snapshot atomically after each backup; the repository can be checked "
    "and opened without OpsTend.",
    "S3 or SFTP, per application a number of daily, weekly and monthly copies "
    "(7, 4, 6); the two newest always stay; OpsTend's own state: the newest 7.",
    ("Nothing: without the repository password, the copies cannot be opened",),
    "The administrator, who keeps the repository password and the recovery code outside the "
    "fleet; the operator of the storage keeps the objects",
    "opstend recovery fetch --list, then restore from the file or the first screen",
)

# What the standard slots hold, by slot and provider kind ("*": any).
SPECS: dict[Slot, dict[str, Spec]] = {
    Slot.REMOTE_ACCESS: {
        "builtin": _controller(
            "Hub identity (key and address), peers and the keys OpsTend holds for them, "
            "routes and access policy",
            regenerated=(
                "Keys held only by a peer stay with that peer; the peer joins again with them",
            ),
        ),
        "*": Spec(
            OPERATOR,
            ("The VPN you run yourself: its keys, users and routes",),
            "Not taken by OpsTend.",
            "Wherever you keep it.",
            (),
            "The operator of that VPN",
            "As documented by that VPN",
        ),
    },
    Slot.SECRETS: {
        "managed": Spec(
            STATEFUL,
            (
                "OpenBao's raft storage: secrets and versions, mounts, auth methods, roles, "
                "policies, audit settings",
                "OpsTend's way in (AppRole), the unseal keys in automatic mode and OpenBao's "
                "TLS key: in OpsTend's own state copy, never in OpenBao itself",
            ),
            "The application backup stops OpenBao briefly after a first copy while it runs, "
            "copies what changed and starts it again.",
            f"{APP_BACKUP}, nightly, newest 3 plus the newest tested; {OFFSITE.lower()}.",
            (
                "Short-lived leases and tokens are issued again; audit history follows its own "
                "retention (the audit file is in the volume)",
            ),
            "OpsTend backs it up and restores it; for human unseal the administrator keeps "
            "the shares",
            "Controller first, then the OpenBao backup, then dependent jobs",
            volumes=True,
        ),
        "external": Spec(
            OPERATOR,
            ("Your own OpenBao or Vault: its storage, unseal material and policies",),
            "Not taken by OpsTend. Raft snapshots (bao operator raft snapshot save) are yours.",
            "Wherever you keep them.",
            (),
            "The operator of that OpenBao or Vault",
            "As documented by OpenBao or Vault",
        ),
        "builtin": _controller("The built-in secret store: every stored secret, sealed"),
        "none": _controller("The built-in secret store: every stored secret, sealed"),
    },
    Slot.IDENTITY: {
        "builtin": _controller("Accounts, second factors, API token keys and revocations"),
        "managed": Spec(
            STATEFUL,
            (
                "The identity provider's database and media (an application of its own)",
                "OpsTend's accounts stay the way in meanwhile: they are in the state copy",
            ),
            "As any application: stop briefly, copy, start.",
            f"{APP_BACKUP}; {OFFSITE.lower()}.",
            ("Sessions",),
            "OpsTend backs it up; the identity service's own issue tracks its restore test",
            "Directory and OpenBao first; verify sign-in before enabling dependants",
            volumes=True,
        ),
        "*": Spec(
            OPERATOR,
            ("The identity provider you use: its users and clients",),
            "Not taken by OpsTend.",
            "Wherever you keep it.",
            (),
            "The operator of that provider",
            "As documented by that provider",
        ),
    },
    Slot.CERTIFICATES: {
        "*": _controller(
            "The cluster's certificate authority and its signing key",
            regenerated=("Node certificates are issued again from the authority",),
        ),
    },
    Slot.DIRECTORY: {
        "managed": Spec(
            STATEFUL,
            ("The directory's database, keys and DNS zone (an application of its own)",),
            "As any application: stop briefly, copy, start.",
            f"{APP_BACKUP}; {OFFSITE.lower()}.",
            ("Kerberos tickets and caches",),
            "OpsTend backs it up; the directory service's own issue tracks its restore test",
            "After OpenBao; verify LDAP and OIDC before VPN enrolment",
            volumes=True,
        ),
        "*": Spec(
            OPERATOR,
            ("Your own FreeIPA or directory, or none",),
            "Not taken by OpsTend.",
            "Wherever you keep it.",
            (),
            "The operator of the directory",
            "As documented by that directory",
        ),
    },
    Slot.TIME: {
        "*": Spec(
            STATELESS,
            ("Each host's own time service; fleet-owned settings are node configuration",),
            "Nothing to back up beyond node configuration in OpsTend's state copy.",
            "Not applicable.",
            ("The time itself: checked before Kerberos or certificate services start",),
            "The operator of each host",
            "Verify time before starting Kerberos or certificate services",
        ),
    },
    Slot.NOTIFICATIONS: {
        "*": _controller(
            "Routing, endpoint credential references, the Web Push identity and subscriptions",
            regenerated=("Transient notifications; the mail or push server is not covered",),
        ),
    },
    Slot.AI_MODEL: {
        "managed": Spec(
            STATEFUL,
            ("Provider settings and keys (in OpsTend's state)", "Model files: downloaded again"),
            "Settings travel in the state copy; the inference service's own volumes are "
            "backed up as an application.",
            f"{CONTROLLER_COPY}; {APP_BACKUP}.",
            ("Models and caches are downloaded again",),
            "OpsTend; the inference service's own issue tracks its restore test",
            "After the controller; models download again",
            volumes=True,
        ),
        "*": _controller("Provider settings and keys"),
    },
    Slot.AI_ENGINE: {
        "*": Spec(
            STATELESS,
            ("Engines hold no state of their own; models are downloaded again",),
            "Nothing to back up.",
            "Not applicable.",
            ("Models and caches",),
            "OpsTend",
            "Install the adapter again",
        ),
    },
    Slot.PEOPLE_VAULT: {
        "managed": Spec(
            STATEFUL,
            (
                "The password manager's data",
                "OpsTend's sign-in to it (in the secrets service)",
                "The client's own data: it signs in again",
            ),
            "The password manager is backed up as an application.",
            f"{APP_BACKUP}.",
            ("What was read from it is read again",),
            "OpsTend",
            "After the secrets service",
            volumes=True,
        ),
        "*": _controller("Which password manager OpsTend is connected to"),
    },
    Slot.CREDENTIAL_BROKER: {
        "*": Spec(
            PLANNED,
            (
                "Needs a state and recovery policy when it is implemented: permanent grants, "
                "issuer trust and independent custody",
            ),
            "Not implemented yet.",
            "Not implemented yet.",
            (
                "Short-lived credentials are issued again; later revocations are carried "
                "forward by the state copy",
            ),
            "To be decided with the implementation",
            "Not implemented yet",
        ),
    },
    Slot.BACKUPS: {"*": _THE_STORAGE},
    Slot.VULNERABILITY_DATA: {
        "managed": Spec(
            STATELESS,
            (
                "The advisory mirror (about 2 GB): downloaded again, so left out of backups",
                "Not recovered: keys made by hand or for an application, and the service's "
                "own authority; clients take the new connection data after a recovery",
            ),
            "Nothing to back up; the adapter marks no volume on purpose.",
            "Not applicable.",
            ("The mirror downloads again (about 1.4 GB); the authority is made anew",),
            "OpsTend installs it again; the advisories service's own issue tracks keys",
            "Install the adapter again, wait for the first refresh, take the connection data",
        ),
        "*": Spec(
            STATELESS,
            ("The built-in data is downloaded again",),
            "Nothing to back up.",
            "Not applicable.",
            ("Everything",),
            "OpsTend",
            "Nothing to restore",
        ),
    },
    Slot.STORAGE: {
        "*": Spec(
            PLANNED,
            ("Planned shared storage: its inventory is required before it can be enabled",),
            "Not implemented yet.",
            "Not implemented yet.",
            (),
            "To be decided with the implementation",
            "Not implemented yet",
        ),
    },
    Slot.PUBLIC_ENTRY: {
        "managed": Spec(
            STATEFUL,
            (
                "Caddy's /data: ACME account keys and issued certificates with their private "
                "keys; /config: the configuration loaded last",
                "The approved routes, withdrawals, allowed networks and targets: in "
                "OpsTend's state copy",
            ),
            "As any application: stop briefly, copy, start. The routes are in the state copy.",
            f"{APP_BACKUP}; {OFFSITE.lower()}; access logs are not backed up (own retention).",
            ("The container image comes from its recorded version and digest",),
            "OpsTend backs up and restores both parts; the operator of the DNS and router "
            "does the upstream cutover",
            "Controller first, then the entry's backup, reconcile with the approved routes, "
            "then cut over",
            volumes=True,
        ),
        "*": _controller("The approved routes, withdrawals and allowed networks"),
    },
}


def spec_for(slot: Slot, provider: str) -> Spec | None:
    found = SPECS.get(slot, {})
    return found.get(provider) or found.get("*")


def missing() -> list[str]:
    """Slots that have no inventory entry at all: the build fails on any."""
    return [str(s) for s in Slot if s not in SPECS]


# -- what the cluster knows now ----------------------------------------------------------

DAY = timedelta(days=1)


def _when(value: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


@dataclass
class Status:
    """The newest facts, each kept apart: a backup is not a copy outside, and a copy
    outside is not a restore from outside."""

    latest_backup: str | None = None
    latest_offsite_copy: str | None = None
    latest_offsite_verified: str | None = None
    latest_restore_test: str | None = None
    latest_restore_test_ok: bool | None = None
    latest_restore_from_offsite: str | None = None  # a copy brought back and restored
    latest_offsite_verify_failed: str | None = None  # the newest check that did not pass
    latest_drill: dict[str, Any] | None = None  # with the recovery point and time it reached
    problems: list[str] = field(default_factory=list)  # overdue or failed steps

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _newest(*times: Any) -> str | None:
    found = [t for t in (_when(x) for x in times) if t is not None]
    return max(found).isoformat() if found else None


def _workload_status(rt: Runtime, workload: Workload, places: list[locations.Location]) -> Status:
    out = Status()
    now = datetime.now(UTC)
    records = [
        Backup.model_validate(d)
        for d in rt.store.list("backup")
        if d.get("workload_id") == workload.id
    ]
    complete = [b for b in records if b.good]
    own = [b for b in complete if b.kind != BackupKind.FETCHED]
    if own:
        out.latest_backup = max(b.created_at for b in own).isoformat()
    failed = [b for b in records if b.state == "failed"]
    if failed and (not own or max(b.created_at for b in failed) > max(b.created_at for b in own)):
        out.problems.append(tr("the newest backup failed"))
    if workload.backup.enabled:
        due = timedelta(hours=workload.backup.every_hours) * 2
        if not own:
            out.problems.append(tr("there is no backup yet"))
        elif now - max(b.created_at for b in own) > due:
            out.problems.append(tr("the newest backup is overdue"))
    tested = [(b.restore_test, b) for b in complete if b.restore_test is not None]
    if tested:
        newest, _ = max(tested, key=lambda pair: pair[0].at)
        out.latest_restore_test = newest.at.isoformat()
        out.latest_restore_test_ok = newest.ok
        if not newest.ok:
            out.problems.append(tr("the newest restore test failed"))
    if not places:
        out.problems.append(tr("no storage outside the fleet is set up"))
        return out
    # Each backup's copy in each location the backups go to.
    copies_out = [
        (b, locations.copy_state(b.model_dump(mode="json"), loc)) for loc in places for b in own
    ]
    sent = [(b, c) for b, c in copies_out if c.get("state") == "copied"]
    if sent:
        out.latest_offsite_copy = _newest(*(c.get("at") for _, c in sent))
        checked = _newest(*((c.get("verified") or {}).get("at") for _, c in sent))
        out.latest_offsite_verified = checked
    elif own:
        out.problems.append(tr("no copy outside the fleet yet"))
    for loc in places:
        mine = [(b, locations.copy_state(b.model_dump(mode="json"), loc)) for b in own]
        failed_at = [b.created_at for b, c in mine if c.get("state") == "failed"]
        copied_at = [b.created_at for b, c in mine if c.get("state") == "copied"]
        if failed_at and (not copied_at or max(failed_at) > max(copied_at)):
            out.problems.append(tr("the newest copy outside the fleet failed"))
            break
    if sent and not any(outside_damage.whole(c) for _, c in sent):
        out.problems.append(tr("no complete copy outside the fleet"))
    if sent and not out.latest_offsite_verified:
        out.problems.append(tr("the copy outside the fleet was never verified"))
    for loc in places:
        here = [(b, locations.copy_state(b.model_dump(mode="json"), loc)) for b in own]
        copied = [(b, c) for b, c in here if c.get("state") == "copied"]
        if copied:
            _verification(out, max(copied, key=lambda pair: pair[0].created_at)[1])
    brought = [t.at for t, b in tested if b.kind == BackupKind.FETCHED and t.ok]
    if brought:
        out.latest_restore_from_offsite = max(brought).isoformat()
    _drill(out, drills.latest_for(rt, workload.id))
    return out


def _verification(out: Status, copy: dict[str, Any]) -> None:
    """A check that failed or is overdue, apart from the copy that was never checked."""
    failed = copy.get("verify_failed") or {}
    passed = (copy.get("verified") or {}).get("at")
    if failed and (not passed or str(failed.get("at")) > str(passed)):
        out.latest_offsite_verify_failed = _newest(
            out.latest_offsite_verify_failed, failed.get("at")
        )
        problem = tr("the last check of the copy outside the fleet failed")
        if problem not in out.problems:
            out.problems.append(problem)
    elif passed:
        age = datetime.now(UTC) - (_when(passed) or datetime.now(UTC))
        if age > VERIFIED_FOR:
            problem = tr("the copy outside the fleet was not checked lately")
            if problem not in out.problems:
                out.problems.append(problem)


def _drill(out: Status, drill: dict[str, Any] | None) -> None:
    """The newest recorded drill: it counts as the newest restore test when it is newer."""
    if not drill:
        return
    out.latest_drill = drill
    if out.latest_restore_test is None or str(drill.get("at")) > str(out.latest_restore_test):
        out.latest_restore_test = drill.get("at")
        out.latest_restore_test_ok = bool(drill.get("ok"))
    if drill.get("from") == "offsite" and drill.get("ok"):
        newest = out.latest_restore_from_offsite
        if newest is None or str(drill.get("at")) > newest:
            out.latest_restore_from_offsite = drill.get("at")
    if not drill.get("ok"):
        out.problems.append(tr("the newest drill failed"))


def _controller_status(rt: Runtime, places: list[locations.Location]) -> Status:
    out = Status()
    # A drill counts whatever else is missing: it is what was actually restored.
    previous = json.loads(rt.store.meta("disaster.drill") or "{}")
    _drill(out, drills.latest_for(rt, drills.CONTROLLER, drills.FLEET) or previous)
    kit, last = copies.kit(rt), copies.latest(rt)
    if not kit:
        out.problems.append(tr("no recovery code has been created"))
        return out
    if not last:
        out.problems.append(tr("no copy of the state has been made yet"))
        return out
    out.latest_backup = last.get("created")
    age = datetime.now(UTC) - (_when(last["created"]) or datetime.now(UTC))
    if age > DAY + timedelta(hours=2):
        out.problems.append(tr("the newest copy of the state is overdue"))
    if not places:
        out.problems.append(tr("no storage outside the fleet is set up"))
        return out
    found = copies.outside_copies(rt.store)
    each = [found.get(loc.id) or {} for loc in places]
    sent = [c for c in each if c.get("state") == "copied"]
    if sent:
        out.latest_offsite_copy = _newest(*(c.get("at") for c in sent))
        out.latest_offsite_verified = _newest(*((c.get("verified") or {}).get("at") for c in sent))
        if not any(c.get("name") == last.get("name") for c in sent):
            out.problems.append(tr("the newest copy of the state is not outside the fleet yet"))
        if not out.latest_offsite_verified:
            out.problems.append(tr("the copy outside the fleet was never verified"))
    if any(c.get("state") == "failed" for c in each):
        out.problems.append(tr("the newest copy outside the fleet failed"))
    elif not sent:
        out.problems.append(tr("no copy of the state outside the fleet yet"))
    for sent_copy in sent:
        _verification(out, sent_copy)
    return out


VERIFIED_FOR = timedelta(days=14)  # a check older than this is overdue (it runs weekly)


def gaps(workload: Workload, spec: Spec) -> list[str]:
    """State an application keeps that its adapter does not mark for backup."""
    if spec.volumes and not any(v.backup for s in workload.services for v in s.volumes):
        return [tr("no volume of this application is marked for backup")]
    return []


def overview(rt: Runtime) -> list[dict[str, Any]]:
    """One row per slot: the inventory entry for the provider that fills it now, and the
    status of each application behind it."""
    from opstend import system_services

    places = [loc for loc, _ in locations.targets(rt.store)]
    workloads = {
        w.id: w
        for w in (Workload.model_validate(d) for d in rt.store.list("workload"))
        if w.state != WorkloadState.REMOVED
    }
    rows = []
    for row in system_services.overview(rt):
        slot = Slot(row["slot"])
        provider = Provider(row["provider"])
        spec = spec_for(slot, provider.value)
        entry: dict[str, Any] = {
            "slot": slot.value,
            "title": row["title"],
            "provider": provider.value,
            "inventory": None,
            "status": None,
            "providers": [],
            "problems": [],
        }
        if spec is None:
            entry["problems"].append(tr("this slot has no recovery inventory entry"))
            rows.append(entry)
            continue
        entry["inventory"] = {
            "kind": spec.kind,
            "state": list(spec.state),
            "backup": spec.backup,
            "destination": spec.destination,
            "regenerated": list(spec.regenerated),
            "owner": spec.owner,
            "restore": spec.restore,
        }
        if spec.kind == STATEFUL:
            apps = [workloads[a["id"]] for a in row["applications"] if a["id"] in workloads]
            in_use = {a["id"] for a in row["applications"] if a["in_use"]}
            used = [w for w in apps if w.id in in_use]
            if spec.volumes and used:
                for w in used:
                    status = _workload_status(rt, w, places)
                    status.problems += gaps(w, spec)
                    entry["providers"].append(
                        {"application": w.id, "name": w.name, "status": status.as_dict()}
                    )
                    entry["problems"] += [
                        tr("{name}: {problem}", name=w.name, problem=p) for p in status.problems
                    ]
            elif not spec.volumes:
                status = _controller_status(rt, places)
                entry["status"] = status.as_dict()
                entry["problems"] += status.problems
            else:
                entry["problems"].append(tr("no application fills this slot yet"))
        rows.append(entry)
    return rows
