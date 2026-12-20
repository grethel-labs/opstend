"""The security of Proxmox VE itself, as findings: is its firewall on, do its users sign
in with a second factor, which API tokens have all the rights of their user, and is
anything backed up.

`gather` reads the facts over the API with the token of the integration (`Sys.Audit` on
`/` is enough). Which guests are backed up comes from the jobs that are turned on, each
read with `/cluster/backup/{id}/included_volumes`: Proxmox's own list of guests not backed
up (`/cluster/backup-info/not-backed-up`) counts turned-off jobs too. Proxmox filters `/access/users` and `/access/tfa` silently: without
`Sys.Audit` or `User.Modify` on `/access/groups` they answer with the own user only. So
that is checked first; without either, users and second factors are a gap, never "all
fine". `findings` is pure. Findings that hold for the whole cluster are given once, on
its first node (`cluster_target`).
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from opstend.adapters.proxmox import Proxmox, ProxmoxError, guest_id
from opstend.core.models import Finding, FindingKind, Severity
from opstend.i18n import tr, trn
from opstend.onboarding.proxmox import ROLE, USER, own_token
from opstend.proxmox import firewall
from opstend.proxmox.firewall import FirewallView
from opstend.proxmox.role import missing
from opstend.security import scanner

HARDENING = FindingKind.HARDENING.value
CONFIGURATION = FindingKind.CONFIGURATION.value
_SKIPPED = (ProxmoxError, httpx.HTTPStatusError)


@dataclass
class Facts:
    """What `gather` read. None: could not be read."""

    cluster: str
    nodes: list[str]
    guests: dict[str, str]  # guest id -> name
    firewall: FirewallView
    users: list[dict[str, Any]] | None
    tfa: list[dict[str, Any]] | None
    backup_jobs: list[dict[str, Any]] | None
    # Guest ids a backup job that is turned on selects; None when a job could not be read.
    backed_up: set[str] | None
    role: dict[str, Any] | None = None  # GET /access/roles/OpsTend
    # Whether the role OpsTend is OpsTend's to keep: a Proxmox system added in the web app
    # with OpsTend's own token. One from the configuration file has a role of its owner's.
    own_role: bool = True
    # The guests OpsTend manages (the pool or the tag `opstend`), by id.
    managed: set[str] = field(default_factory=set)


async def gather(pve: Proxmox, own_role: bool = False) -> Facts:
    """Read everything the checks need. Raises when the cluster does not answer at all.
    `own_role`: the role OpsTend is OpsTend's to keep (`fleet.proxmox` decides), so it is
    read and checked."""
    resources = [r for r in await pve.get("/cluster/resources") or [] if isinstance(r, dict)]
    nodes = sorted({str(r["node"]) for r in resources if r.get("type") == "node"})
    guests = {
        guest_id(pve.cluster, r["vmid"]): str(r.get("name") or r["vmid"])
        for r in resources
        if r.get("type") in ("qemu", "lxc") and r.get("vmid") is not None
    }
    view = await firewall.read(pve, resources)

    async def optional(url: str, **params: Any) -> Any:
        try:
            return await pve.get(url, **params)
        except _SKIPPED:
            return None

    users = tfa = None
    # `path` is also the name of the argument of `Proxmox.get`: in the URL itself.
    allowed = await optional("/access/permissions?" + urlencode({"path": "/access/groups"}))
    privileges = allowed.get("/access/groups") if isinstance(allowed, dict) else None
    privileges = privileges if isinstance(privileges, dict) else {}
    if any(privileges.get(p) for p in ("Sys.Audit", "User.Modify")):
        users = _rows(await optional("/access/users", full=1))
        tfa = _rows(await optional("/access/tfa"))
    role = await optional(f"/access/roles/{ROLE}") if own_role else None
    jobs = _rows(await optional("/cluster/backup"))
    return Facts(
        cluster=pve.cluster,
        nodes=nodes,
        guests=guests,
        firewall=view,
        users=users,
        tfa=tfa,
        backup_jobs=jobs,
        backed_up=await _backed_up(pve, jobs, optional),
        role=role if isinstance(role, dict) else None,
        own_role=own_role,
        managed={
            guest_id(pve.cluster, r["vmid"])
            for r in resources
            if r.get("type") in ("qemu", "lxc")
            and r.get("vmid") is not None
            and (r.get("pool") == "opstend" or "opstend" in str(r.get("tags") or "").split(";"))
        },
    )


async def _backed_up(
    pve: Proxmox,
    jobs: list[dict[str, Any]] | None,
    optional: Callable[..., Awaitable[Any]],
) -> set[str] | None:
    """The guests that a job that is turned on selects (by id, all, pool, node or
    exclusion, as Proxmox works it out). None when any such job could not be read."""
    if jobs is None:
        return None
    out: set[str] = set()
    for job in jobs:
        if not _on(job.get("enabled")) or not job.get("id"):
            continue
        found = await optional(f"/cluster/backup/{quote(str(job['id']), safe='')}/included_volumes")
        guests = found.get("children") if isinstance(found, dict) else None
        if not isinstance(guests, list):
            return None
        out |= {
            guest_id(pve.cluster, g["id"])
            for g in guests
            if isinstance(g, dict) and g.get("id") is not None
        }
    return out


def _rows(value: Any) -> list[dict[str, Any]] | None:
    if not isinstance(value, list):
        return None
    return [dict(v) for v in value if isinstance(v, dict)]


def cluster_target(facts: Facts) -> str:
    """Where findings about the whole cluster go: its first node by name."""
    if not facts.nodes:
        return f"pve:{facts.cluster}"
    return f"pve:{facts.cluster}:node:{min(facts.nodes)}"


def targets(facts: Facts) -> set[str]:
    """Everything these checks looked at: each node and each guest."""
    return {f"pve:{facts.cluster}:node:{n}" for n in facts.nodes} | set(facts.guests)


def _id(code: str, key: str) -> str:
    digest = hashlib.sha256(key.encode()).hexdigest()[:8]
    return f"pve-{code}-{digest}"


def _finding(
    code: str, target: str, severity: Severity, title: str, detail: str, advice: str, key: str = ""
) -> Finding:
    return Finding(
        id=_id(code, f"{target}|{key}" if key else target),
        target=target,
        kind=FindingKind.HARDENING,
        severity=severity,
        title=title,
        detail=detail,
        recommendation=advice,
    )


def _on(value: Any, default: int = 1) -> bool:
    try:
        return int(default if value is None else value) == 1
    except (TypeError, ValueError):
        return False


def findings(facts: Facts) -> list[Finding]:
    first = cluster_target(facts)
    out: list[Finding] = []
    out += _firewall(facts, first)
    out += _users(facts, first)
    out += _backups(facts, first)
    out += _role(facts, first)
    out += _gaps(facts, first)
    return out


def lacking(facts: Facts) -> list[str] | None:
    """The privileges OpsTend's role lacks; None when that is not known or not OpsTend's
    to keep."""
    if not facts.own_role or facts.role is None:
        return None
    return sorted(missing(facts.role))


def _role(facts: Facts, first: str) -> list[Finding]:
    if not (absent := lacking(facts)):
        return []
    found = _finding(
        "role", first, Severity.MEDIUM,
        tr("OpsTend's role in Proxmox lacks privileges"),
        tr("Missing: {privileges}. OpsTend cannot manage everything the owner allowed.",
           privileges=", ".join(absent)),
        tr("Approve the job that updates the role, or add the Proxmox system again with the "
           "root login."),
    )  # fmt: skip
    found.kind = FindingKind.CONFIGURATION
    return [found]


def _firewall(facts: Facts, first: str) -> list[Finding]:
    scopes = facts.firewall.scopes
    if not scopes or scopes[0].kind != "cluster":
        return []
    if not scopes[0].enabled:
        managed = sorted(facts.managed)
        offered = (
            [
                _finding(
                    "firewall-managed", first, Severity.HIGH,
                    tr("The Proxmox firewall is off, so the rules of OpsTend's guests do nothing"),
                    trn(
                        "{count} guest that OpsTend manages relies on firewall rules that "
                        "Proxmox does not apply while the datacenter firewall is off.",
                        "{count} guests that OpsTend manages rely on firewall rules that "
                        "Proxmox does not apply while the datacenter firewall is off.",
                        count=len(managed), by="count",
                    ),
                    tr("Open Hosts → Proxmox clusters → Firewall and choose \"Turn on safely\": "
                       "OpsTend keeps the web interface, SSH and its own ports open, turns the "
                       "firewall on with a deadline, and the host takes it back by itself unless "
                       "OpsTend confirms. You approve the preview first."),
                )
            ]
            if managed
            else []
        )  # fmt: skip
        return [
            *offered,
            _finding(
                "firewall", first, Severity.HIGH,
                tr("The Proxmox firewall is off"),
                tr("No firewall rule of cluster {cluster} is applied: every guest and the web "
                   "interface on port 8006 are reachable from all networks.",
                   cluster=facts.cluster),
                tr("Turn it on under Hosts → Proxmox clusters → Firewall: OpsTend keeps SSH, "
                   "port 8006 and its own ports open, and the host takes it back by itself if "
                   "OpsTend loses contact."),
            )
        ]  # fmt: skip
    return [
        _finding(
            "guest-firewall", s.name, Severity.LOW,
            tr("The firewall of {guest} is off", guest=facts.guests.get(s.name, s.name)),
            tr("Its rules are not applied.") if not s.enabled
            else tr("Its firewall is on, but none of its network cards uses it, so its rules "
                    "are not applied."),
            tr("Turn on the firewall in the guest's firewall options and on its network card."),
        )
        for s in scopes
        if s.kind == "guest" and not (s.enabled and s.nic)
    ]  # fmt: skip


def _second_factor(entries: list[dict[str, Any]]) -> bool:
    """A usable second factor: recovery keys alone are none."""
    return any(e.get("type") != "recovery" and _on(e.get("enable")) for e in entries)


# Realms whose passwords Proxmox itself keeps (`pve`) or the host's PAM checks.
OWN_REALMS = ("pve", "pam")


def _realm_type(user: dict[str, Any]) -> str:
    """The type of the user's realm (`realm-type` of `/access/users?full=1`); the built-in
    realms `pve` and `pam` by name when it is missing."""
    found = user.get("realm-type")
    if isinstance(found, str) and found:
        return found
    realm = str(user.get("userid") or "").rpartition("@")[2]
    return realm if realm in OWN_REALMS else ""


def _users(facts: Facts, first: str) -> list[Finding]:
    out: list[Finding] = []
    if facts.users is None:
        return out
    users = [u for u in facts.users if u.get("userid") and _on(u.get("enable"))]
    if facts.tfa is not None:
        protected = {
            str(t.get("userid"))
            for t in facts.tfa
            if isinstance(t.get("entries"), list) and _second_factor(t["entries"])
        }
        for u in users:
            name = str(u["userid"])
            if name == USER or name in protected:
                continue
            if name == "root@pam":
                out.append(_finding(
                    "root-tfa", first, Severity.HIGH,
                    tr("root can sign in to Proxmox without a second factor"),
                    tr("Whoever has the root password controls every guest."),
                    tr("Add a second factor (TOTP or WebAuthn) for root@pam under Datacenter → "
                       "Permissions → Two Factor."),
                    key=name,
                ))  # fmt: skip
            elif (kind := _realm_type(u)) == "openid":
                continue  # no password in Proxmox; the identity provider asks for more
            elif kind in OWN_REALMS:
                # Proxmox does not show whether a user of its own realms has a password; a
                # user that only holds API tokens has none and cannot sign in.
                out.append(_finding(
                    "user-tfa", first, Severity.LOW,
                    tr("{user} has no second factor in Proxmox", user=name),
                    tr("Proxmox does not show whether it has a password. If it has one, a "
                       "guessed or leaked password is enough to sign in."),
                    tr("Add a second factor for {user}. A user that only holds API tokens and "
                       "has no password cannot sign in; then nothing needs to be done.",
                       user=name),
                    key=name,
                ))  # fmt: skip
            else:
                out.append(_finding(
                    "user-tfa", first, Severity.MEDIUM,
                    tr("{user} can sign in to Proxmox without a second factor", user=name),
                    tr("A guessed or leaked password is enough."),
                    tr("Add a second factor for {user}.", user=name),
                    key=name,
                ))  # fmt: skip
    for u in users:
        name = str(u["userid"])
        for t in u.get("tokens") or []:
            if not isinstance(t, dict) or _on(t.get("privsep")):
                continue
            token = f"{name}!{t.get('tokenid')}"
            if own_token(token):
                continue  # OpsTend's own: its role has what it needs (onboarding.proxmox)
            if name == "root@pam":
                out.append(_finding(
                    "token-root", first, Severity.HIGH,
                    tr("API token {token} has all of root's rights", token=token),
                    tr("It has no privilege separation, so it can do everything root@pam can."),
                    tr("Replace it with a token with privilege separation and only the "
                       "privileges it needs."),
                    key=token,
                ))  # fmt: skip
            else:
                out.append(_finding(
                    "token-privsep", first, Severity.MEDIUM,
                    tr("API token {token} has all of its user's rights", token=token),
                    tr("It has no privilege separation."),
                    tr("Turn on privilege separation and give the token only what it needs."),
                    key=token,
                ))  # fmt: skip
    return out


def _backups(facts: Facts, first: str) -> list[Finding]:
    if facts.backup_jobs is None:
        return []
    if not any(_on(j.get("enabled")) for j in facts.backup_jobs):
        return [
            _finding(
                "no-backup", first, Severity.MEDIUM,
                tr("Proxmox backs up nothing"),
                tr("Cluster {cluster} has no backup job.", cluster=facts.cluster),
                tr("Add a backup job under Datacenter → Backup, or let OpsTend back up its "
                   "applications."),
            )
        ]  # fmt: skip
    if facts.backed_up is None:
        return []  # a gap (_gaps)
    return [
        _finding(
            "guest-backup", gid, Severity.LOW,
            tr("{guest} is in no Proxmox backup job", guest=name),
            tr("If its disk fails, its data is lost."),
            tr("Add it to a backup job that is turned on."),
        )
        for gid, name in sorted(facts.guests.items())
        if gid not in facts.backed_up
    ]  # fmt: skip


def _gaps(facts: Facts, first: str) -> list[Finding]:
    out = []
    if facts.users is None:
        out.append(scanner.coverage_gap(
            first,
            tr("OpsTend may not read the users of Proxmox cluster {cluster}, so their API "
               "tokens were not checked.", cluster=facts.cluster),
            part="proxmox-users",
            advice=tr("Give OpsTend's role Sys.Audit on /access/groups, or add the Proxmox "
                      "system again with the root login."),
        ))  # fmt: skip
    if facts.tfa is None:
        out.append(scanner.coverage_gap(
            first,
            tr("OpsTend may not read the second factors of Proxmox cluster {cluster}, so it "
               "does not know who signs in with a password alone.", cluster=facts.cluster),
            part="proxmox-tfa",
            advice=tr("Give OpsTend's role Sys.Audit on /access/groups, or add the Proxmox "
                      "system again with the root login."),
        ))  # fmt: skip
    if facts.backup_jobs is None or facts.backed_up is None:
        out.append(scanner.coverage_gap(
            first,
            tr("The backup jobs of Proxmox cluster {cluster} could not be read.",
               cluster=facts.cluster),
            part="proxmox-backup",
        ))  # fmt: skip
    if facts.own_role and facts.role is None:
        out.append(scanner.coverage_gap(
            first,
            tr("The privileges of OpsTend's role in Proxmox cluster {cluster} could not be "
               "read.", cluster=facts.cluster),
            part="proxmox-role",
        ))  # fmt: skip
    if facts.firewall.gaps:
        out.append(scanner.coverage_gap(
            first,
            tr("Parts of the firewall of Proxmox cluster {cluster} could not be read: {parts}.",
               cluster=facts.cluster, parts=", ".join(facts.firewall.gaps)),
            part="proxmox-firewall",
        ))  # fmt: skip
    return out


def unknown(facts: Facts) -> set[tuple[str, str]]:
    """(target, kind) whose check did not complete: their findings stay as they were."""
    first = cluster_target(facts)
    out: set[tuple[str, str]] = set()
    if facts.users is None or facts.tfa is None:
        out.add((first, HARDENING))
    if facts.backup_jobs is None or facts.backed_up is None:
        out |= {(t, HARDENING) for t in (first, *facts.guests)}
    if facts.own_role and facts.role is None:
        out.add((first, CONFIGURATION))
    for gap in facts.firewall.gaps:
        if gap == "resources":  # which guests there are was not read: none was checked
            out |= {(g, HARDENING) for g in facts.guests}
        if gap.startswith("guest "):
            out.add((gap.removeprefix("guest "), HARDENING))
    return out
