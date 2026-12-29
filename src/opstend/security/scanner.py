"""Independent security scans: what OpsTend decides itself.

* Packages and images: the vulnerability data service answers (security.advisories),
  with CISA KEV (known exploited) and FIRST EPSS (exploit probability); here they
  raise the priority of findings.
* Hardening: SSH, firewall, automatic updates and listening services.
* Exposure: OpsTend knows which services are published, so it can tell an
  exploitable service on the internet from the same package in a closed VLAN.

Coverage gaps are reported as findings too. A scan that could not run is
never shown as "no vulnerabilities".
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from opstend import __version__, agent_rules
from opstend.core.models import Finding, FindingKind, Severity
from opstend.i18n import I18nStr, joined, tr, trn
from opstend.memory_guard.inspect import tuned as own_setup
from opstend.updates import versions

# Who asks: the public services can tell OpsTend apart and limit it on its own.
AGENT = f"OpsTend/{__version__} (+https://github.com/grethel-labs/opstend)"
# Distributions for which neither OSV nor Trivy has data (checked on 3 December 2026:
# the list of OSV ecosystems, and the operating systems Trivy 0.76 covers).
NO_SOURCE = {"fedora": "Fedora"}


def osv_ecosystem(manager_ecosystem: str, os_release: dict[str, str]) -> str | None:
    vid = os_release.get("VERSION_ID", "")
    os_id = os_release.get("ID", "")
    if os_id == "ubuntu" and vid:
        return (
            f"Ubuntu:{vid}:LTS"
            if vid.split(".")[1:2] == ["04"] and int(vid.split(".")[0]) % 2 == 0
            else f"Ubuntu:{vid}"
        )
    if os_id in ("debian", "raspbian") and vid:
        return f"Debian:{vid}"
    if os_id == "alpine" and vid:
        return "Alpine:v" + ".".join(vid.split(".")[:2])
    if os_id == "rocky" and vid:
        return f"Rocky Linux:{vid.split('.')[0]}"
    if os_id == "almalinux" and vid:
        return f"AlmaLinux:{vid.split('.')[0]}"
    if os_id in ("arch", "archarm"):
        # Not an OSV ecosystem: the vulnerability data service mirrors the Arch Linux
        # security tracker under this name. Arch Linux ARM builds the same versions of most
        # of its packages (13,000 of 13,500 in core and extra on 13 December 2026), so the
        # tracker speaks for those; `Linux.uncovered` names the packages it cannot speak for.
        return "Arch Linux"
    if os_id == "opensuse-tumbleweed":
        # Its own records: the fixed versions of Leap and SLES do not apply to it.
        return "openSUSE:Tumbleweed"
    if os_id == "opensuse-leap" and vid:
        # Its own release. The plain name would also select the records of Tumbleweed
        # and other Leap releases, whose versions say nothing about Leap's packages:
        # SUSE fixes flaws in its own builds without raising the upstream version.
        return f"openSUSE:Leap {vid}"
    if os_id == "sle-micro" and vid:
        return f"SUSE:Linux Enterprise Micro {vid}"
    if manager_ecosystem == "SUSE" or os_id.startswith("opensuse"):
        # The records name the products and modules of a release, which a host cannot
        # name for each package: asked by the plain name, checked by `own_release`.
        return "openSUSE" if os_id.startswith("opensuse") else "SUSE"
    if os_id in ("rhel",):
        return "Red Hat"  # likewise: per stream and repository, see `own_release`
    return None


# The products of Red Hat Enterprise Linux in the vulnerability data: the main stream
# (named with the major release, or with major and minor), and streams that keep one
# minor release (EUS and the like), which count only on that minor release.
RHEL_MAIN = re.compile(r"^Red Hat:enterprise_linux:(\d+)(?:\.\d+)?(?:::.*)?$")
RHEL_MINOR = re.compile(
    r"^Red Hat:(?:enterprise_linux_eus|rhel_eus|rhel_e4s|rhel_aus|rhel_tus|rhel_els)"
    r":(\d+\.\d+)(?:::.*)?$"
)


def own_release(os_release: dict[str, str]) -> Callable[[str], bool] | None:
    """For a distribution whose release the query cannot name (see `osv_ecosystem`):
    whether an ecosystem a record names is this release. A record that names no
    ecosystem of this release says nothing about its packages: its versions are those
    of another release, and a distribution backports fixes without raising the
    upstream version. None when the query names the release itself.
    """
    os_id = os_release.get("ID", "")
    vid = os_release.get("VERSION_ID", "")
    if os_id == "opensuse-tumbleweed" or (os_id in ("opensuse-leap", "sle-micro") and vid):
        return None
    if os_id.startswith("opensuse"):
        # Other openSUSE variants: only records that name the variant and its release.
        name = (os_release.get("NAME") or "").removeprefix("openSUSE ").strip()
        wanted = f"openSUSE:{name} {vid}".strip()
        return lambda ecosystem: bool(name) and ecosystem == wanted
    if os_id.startswith(("sles", "sle_", "sle-", "sl-micro")) or os_id == "sled":
        major, _, minor = vid.partition(".")
        if not major.isdigit():
            return lambda ecosystem: False
        if os_id == "sl-micro":
            mark = re.compile(rf"^SUSE:Linux Micro {re.escape(vid)}$")
        else:
            # Every product and module of the same service pack (LTSS included): they
            # share its builds.
            sp = f" SP{minor}" if minor and minor != "0" else ""
            mark = re.compile(rf"^SUSE:Linux Enterprise .* {major}{sp}(?:-[A-Z]+)?$")
        return lambda ecosystem: bool(mark.match(ecosystem))
    if os_id == "rhel":
        major, _, minor = vid.partition(".")

        def rhel(ecosystem: str) -> bool:
            main = RHEL_MAIN.match(ecosystem)
            if main:
                return main.group(1) == major
            kept = RHEL_MINOR.match(ecosystem)
            return kept is not None and kept.group(1) == f"{major}.{minor}"

        return rhel
    return None


def rpm_affected(version: str, events: list[dict[str, str]]) -> bool:
    """Whether an RPM version lies in an OSV range (`introduced`, `fixed`,
    `last_affected` events, in the order of their versions)."""
    marks = [
        (kind, str(ev[kind]))
        for ev in events
        for kind in ("introduced", "fixed", "last_affected")
        if kind in ev
    ]
    if not any(kind == "introduced" for kind, _ in marks):
        marks.insert(0, ("introduced", "0"))  # kept by an earlier version without it
    affected = False
    for kind, at in sorted(marks, key=lambda m: _Rpm(m[1])):
        if kind == "introduced" and (at == "0" or versions.rpm(version, at) >= 0):
            affected = True
        elif (kind == "fixed" and versions.rpm(version, at) >= 0) or (
            kind == "last_affected" and versions.rpm(version, at) > 0
        ):
            affected = False
    return affected


class _Rpm:
    """Sort key for RPM versions; "0" (from the beginning) comes first."""

    def __init__(self, value: str) -> None:
        self.value = value

    def __lt__(self, other: _Rpm) -> bool:
        if self.value == "0" or other.value == "0":
            return self.value == "0" and other.value != "0"
        return versions.rpm(self.value, other.value) < 0


def applies(
    v: dict[str, Any], package: str, version: str, own: Callable[[str], bool]
) -> bool | None:
    """Whether a record says that this version of a package of this release is
    affected: True or False by its entries for this release, None when it names none
    (it says nothing about this release)."""
    entries = [
        a
        for a in v.get("affected", []) or []
        if (a.get("package") or {}).get("name") == package
        and own(str((a.get("package") or {}).get("ecosystem", "")))
    ]
    if not entries:
        return None
    return any(
        rpm_affected(version, rng.get("events", []) or [])
        for a in entries
        for rng in a.get("ranges", []) or []
    )


def severity_from_cvss(score: float | None) -> Severity:
    if score is None:
        return Severity.MEDIUM
    if score >= 9.0:
        return Severity.CRITICAL
    if score >= 7.0:
        return Severity.HIGH
    if score >= 4.0:
        return Severity.MEDIUM
    return Severity.LOW


def _fid(*parts: str) -> str:
    return "vul-" + hashlib.sha1("|".join(parts).encode(), usedforsecurity=False).hexdigest()[:14]


def cvss3_base(vector: str) -> float | None:
    """The base score of a CVSS 3.0 or 3.1 vector (FIRST's formula), or None."""
    parts = dict(p.split(":", 1) for p in vector.split("/")[1:] if ":" in p)
    try:
        scope = parts["S"] == "C"
        av = {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}[parts["AV"]]
        ac = {"L": 0.77, "H": 0.44}[parts["AC"]]
        pr = {"N": 0.85, "L": 0.68 if scope else 0.62, "H": 0.5 if scope else 0.27}[parts["PR"]]
        ui = {"N": 0.85, "R": 0.62}[parts["UI"]]
        c, i, a = ({"H": 0.56, "L": 0.22, "N": 0.0}[parts[k]] for k in ("C", "I", "A"))
    except KeyError:
        return None
    iss = 1 - (1 - c) * (1 - i) * (1 - a)
    impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if scope else 6.42 * iss
    if impact <= 0:
        return 0.0
    total = impact + 8.22 * av * ac * pr * ui
    # "Round up" to one decimal as the specification defines it.
    return math.ceil(min(1.08 * total if scope else total, 10) * 10 - 1e-9) / 10


WORDS = {
    "negligible": Severity.LOW,
    "low": Severity.LOW,
    "medium": Severity.MEDIUM,
    "moderate": Severity.MEDIUM,
    "high": Severity.HIGH,
    "important": Severity.HIGH,
    "critical": Severity.CRITICAL,
}


def osv_severity(v: dict[str, Any]) -> Severity:
    """What the database says in words, else the CVSS 3 score, else medium."""
    said = [str((v.get("database_specific") or {}).get("severity", "")).lower()]
    score = None
    for s in v.get("severity", []) or []:
        kind, value = str(s.get("type", "")), str(s.get("score", ""))
        if kind == "CVSS_V3" or value.startswith("CVSS:3"):
            score = cvss3_base(value) if score is None else score
        elif not kind.startswith("CVSS"):
            said.append(value.lower())  # a distribution's own rating, e.g. Ubuntu's
    for word in said:
        if word in WORDS:
            return WORDS[word]
    return severity_from_cvss(score)


def fixed_in(
    v: dict[str, Any],
    package: str,
    ecosystem: str | None = None,
    own_release: Callable[[str], bool] | None = None,
) -> str | None:
    """The version that fixes this package: for its own distribution when the entry
    names one (its release, by `own_release`, when the query could not name it), else
    whatever the entry says.
    """
    found: dict[bool, str | None] = {}
    mine = own_release or (lambda e: ecosystem is None or e == ecosystem)
    for aff in v.get("affected", []) or []:
        named = aff.get("package") or {}
        own = bool(named) and named.get("name") == package and mine(str(named.get("ecosystem")))
        found.setdefault(own, None)
        for rng in aff.get("ranges", []) or []:
            for ev in rng.get("events", []) or []:
                if "fixed" in ev:
                    found[own] = ev["fixed"]
    # An entry for its own distribution without a fix means: not fixed there yet,
    # even when a newer release of the distribution has one.
    if True in found:
        return found[True]
    return found.get(False)


def update_advice(package: str | None, fixed: str | None) -> str:
    if fixed:
        return tr("Update {package} to {version}", package=package or "?", version=fixed)
    return tr("No fix released yet; reduce exposure")


def other_releases(target: str, count: int, system: str) -> list[Finding]:
    """Entries that matched packages by name but name no fix for this release: unknown,
    said once, low. They never count as flaws, so they never make an update urgent."""
    if not count:
        return []
    return [
        Finding(
            id="note-" + gap_id(target, "packages:other-releases").removeprefix("gap-"),
            target=target,
            kind=FindingKind.CONFIGURATION,
            severity=Severity.LOW,
            title=tr("Advisories of other releases not applied"),
            detail=trn(
                "{count} advisory matched packages of {system} by name but is about "
                "another release. The distribution fixes flaws in its own builds without "
                "raising the upstream version, so its versions say nothing about this "
                "system: it is not counted as a flaw.",
                "{count} advisories matched packages of {system} by name but are about "
                "other releases. The distribution fixes flaws in its own builds without "
                "raising the upstream version, so their versions say nothing about this "
                "system: they are not counted as flaws.",
                count=count,
                system=system,
            ),
            recommendation=tr(
                "Nothing to do. Keep the security updates of this system installed; "
                "advisories for its own release are checked as usual."
            ),
        )
    ]


@dataclass
class Exposure:
    """Which targets are reachable from outside, from publications and firewall data."""

    public: set[str]
    lan: set[str]


def _stored(f: Finding, field: str) -> str:
    """A text of a finding with its template again, so that it can become part of
    another sentence and still follow the reader's language.
    """
    value = getattr(f, field) or ""
    meta = f.i18n.get(field)
    if not (value and meta):
        return value
    return I18nStr(value, meta["t"], meta.get("p", {}), meta.get("one"), meta.get("by"))


def prioritize(findings: list[Finding], exposure: Exposure) -> list[Finding]:
    """Raise severity for known exploitation and exposure; lower it for closed targets.
    KEV and EPSS come with each finding from the vulnerability data service."""
    for f in findings:
        f.exposed = f.target in exposure.public
        if f.kev and f.exposed:
            f.severity = Severity.CRITICAL
            f.recommendation = tr(
                "{advice}. Known exploited and reachable from the internet: act now.",
                advice=_stored(f, "recommendation") or tr("No fix released yet; reduce exposure"),
            )
            f.remember_texts("recommendation")
        elif f.kev or (f.epss or 0) >= 0.2:
            if f.severity in (Severity.LOW, Severity.MEDIUM):
                f.severity = Severity.HIGH
    order = {Severity.CRITICAL: 0, Severity.HIGH: 1, Severity.MEDIUM: 2, Severity.LOW: 3}
    return sorted(findings, key=lambda f: (order[Severity(f.severity)], -(f.epss or 0)))


# --- hardening ---------------------------------------------------------------


def parse_sshd_t(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        if key:
            out[key.lower()] = value.strip().lower()
    return out


def unprotected_findings(target: str, items: list[Any]) -> list[Finding]:
    """A finding per container of an application that runs without protection (#689).
    A copy comes with the job that fixes it; nothing is changed without a person."""
    out = []
    for item in items:
        action, params, other = "", {}, ""
        if not item.original:
            title = tr("{name} runs without protection", name=item.name)
            detail = tr(
                "It lacks its own user namespace, dropped capabilities or "
                "no-new-privileges, which every container of an application has."
            )
            fix = tr("Deploy the application again: its containers are made with protection.")
        else:
            title = tr("{name} is a copy without protection", name=item.name)
            detail = tr(
                "It was copied from {original} by an earlier version. Root inside it is "
                "root on this host.",
                original=item.original,
            )
            params = {"host": target, "name": item.name}
            if item.original_stands:
                action = "container.protect"
                fix = tr(
                    "Create the copy anew with protection. The original keeps running; "
                    "what the copy wrote as root is given to the original's users."
                )
            elif item.unfinished:
                name = item.name.removesuffix(agent_rules.SET_ASIDE)
                title = tr("{name} is not created anew yet", name=name)
                begun = tr(
                    "Creating it anew has begun and is not finished; the application stands."
                )
                detail = joined([begun, item.blocked] if item.blocked else [begun], " ")
                action = "container.adopt"
                params = {"host": target, "name": name, **_moving(item)}
                fix = tr("Finish it.")
            elif item.members:
                action = "container.adopt"
                params |= _moving(item)
                other = "container.remove_unprotected"
                fix = tr(
                    "Its original is gone. Create it anew with protection and a user range "
                    "of its own; its data moves there. Or remove it and keep the volumes."
                )
            else:
                action = "container.remove_unprotected"
                detail = joined([detail, item.blocked], " ")
                fix = tr(
                    "Its original is gone, so it cannot be created anew. Remove it: its "
                    "volumes stay on the host with their data (podman volume ls) and can "
                    "be attached to a new container or removed by hand."
                )
        key = hashlib.sha1(f"{target}/{item.name}".encode(), usedforsecurity=False)
        out.append(
            Finding(
                id=f"hard-unprotected-{key.hexdigest()[:12]}",
                target=target,
                kind=FindingKind.HARDENING,
                severity=Severity.HIGH,
                title=title,
                detail=detail,
                recommendation=fix,
                action=action,
                other_action=other,
                params=params,
            )
        )
    return out


def _moving(item: Any) -> dict[str, str]:
    return {"members": " ".join(item.members), "volumes": " ".join(item.volumes)}


def memory_guard_findings(target: str, found: dict[str, Any]) -> list[Finding]:
    """A machine without an order for running out of memory, or with the order and nothing
    that acts before the kernel: `found` is what `opstend memory-guard-apply --inspect`
    says there."""
    tuned = (found.get("earlyoom") or {}).get("settings")
    if not found.get("systemd") or found.get("writers") or own_setup(tuned):
        return []
    digest = hashlib.sha1(target.encode(), usedforsecurity=False).hexdigest()[:8]

    def finding(code: str, title: str, detail: str, fix: str, params: dict[str, str]) -> Finding:
        return Finding(
            id=f"hard-memory-{code}-{digest}",
            target=target,
            kind=FindingKind.HARDENING,
            severity=Severity.LOW,
            title=title,
            detail=detail,
            recommendation=fix,
            action="host.memory_guard",
            params=params,
        )

    if not found.get("ours"):
        return [
            finding(
                "order",
                "Nothing says what is ended first when memory runs out",
                "The kernel then ends what it likes, for example a required service.",
                "Set OpsTend's order: required services last, throwaway work first",
                {},
            )
        ]
    about = found.get("about")
    if found.get("other") or (found.get("earlyoom") or {}).get("own"):
        return []  # something else decides when to act there
    if found.get("early") is not False or not about:
        return []
    return [
        finding(
            "early",
            "Nothing acts before memory runs out",
            "The kernel acts only when nothing is left, and the machine stalls until then.",
            "Let earlyoom end what is ended first a little before that",
            {"early": "yes", **{k: str(about[k]) for k in ("soft_mb", "hard_mb")}},
        )
    ]


def hardening_findings(
    target: str,
    sshd: dict[str, str],
    nft_rules: str,
    listening: list[tuple[str, int, str]],
    auto_updates: bool,
) -> list[Finding]:
    out = []

    def add(code: str, sev: Severity, title: str, detail: str, fix: str, action: str = "") -> None:
        out.append(
            Finding(
                id=f"hard-{code}-{hashlib.sha1(target.encode(), usedforsecurity=False).hexdigest()[:8]}",
                target=target,
                kind=FindingKind.HARDENING,
                severity=sev,
                title=title,
                detail=detail,
                recommendation=fix,
                action=action,
            )
        )

    if sshd.get("passwordauthentication") == "yes":
        add(
            "ssh-password",
            Severity.HIGH,
            "SSH accepts passwords",
            "Password logins can be brute-forced.",
            "Use keys only: PasswordAuthentication no",
            "host.ssh_keys_only",
        )
    if sshd.get("permitrootlogin") in ("yes",):
        add(
            "ssh-root",
            Severity.MEDIUM,
            "SSH allows root login with a password",
            "Root should log in with a key at most.",
            "PermitRootLogin prohibit-password",
        )
    if "chain input" not in nft_rules or "policy drop" not in nft_rules:
        add(
            "firewall",
            Severity.HIGH,
            "No default-deny host firewall",
            "Every listening service is reachable from all networks.",
            "Enable the OpsTend host firewall profile",
        )
    if not auto_updates:
        add(
            "auto-updates",
            Severity.MEDIUM,
            "Automatic security updates are off",
            "Security fixes wait for manual action.",
            "Let OpsTend apply security updates in the window",
        )
    risky = {
        23: "telnet",
        21: "ftp",
        111: "rpcbind",
        2375: "docker (unencrypted)",
        6379: "redis",
        27017: "mongodb",
        9200: "elasticsearch",
    }
    for addr, port, proc in listening:
        if port in risky and addr in ("0.0.0.0", "::", "*"):  # noqa: S104
            add(
                f"listen-{port}",
                Severity.HIGH,
                f"{risky[port]} listens on all interfaces",
                f"{proc or 'A process'} accepts connections on port {port} from any network.",
                "Bind it to localhost or a service network",
            )
    return out


def directory_open(target: str) -> Finding:
    """The Directory lets every account sign in on every host (FreeIPA's `allow_all`)."""
    return Finding(
        id="hard-directory-allow-all",
        target=target,
        kind=FindingKind.HARDENING,
        severity=Severity.HIGH,
        title=tr("Every account of the Directory may sign in on every host"),
        detail=tr(
            "The Directory rule allow_all is on: every account may sign in to every host "
            "that belongs to the Directory, also over SSH."
        ),
        recommendation=tr(
            "In the Directory, first add rules per group of hosts (administrators "
            "everywhere, everyone else only where they work), then turn allow_all off"
        ),
    )


def parse_ss(text: str) -> list[tuple[str, int, str]]:
    """`ss -Htlnp`: State Recv-Q Send-Q Local:Port Peer:Port Process."""
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        local = parts[3]
        addr, _, port = local.rpartition(":")
        proc = parts[5] if len(parts) > 5 else ""
        name = proc.split('"')[1] if '"' in proc else ""
        try:
            out.append((addr.strip("[]"), int(port), name))
        except ValueError:
            continue
    return out


def gap_id(target: str, part: str) -> str:
    digest = hashlib.sha1(f"{target}|{part}".encode(), usedforsecurity=False).hexdigest()
    return f"gap-{digest[:12]}"


def coverage_gap(target: str, reason: str, *, part: str = "", advice: str | None = None) -> Finding:
    """Something that could not be checked, as a finding. `part` names what was not
    checked (the packages, the hardening, one image): two gaps of one target are two
    findings, and the same gap keeps its id from run to run. `advice` says what to do.
    """
    return Finding(
        id=gap_id(target, part or str(reason)),
        target=target,
        kind=FindingKind.CONFIGURATION,
        severity=Severity.MEDIUM,
        title=tr("Security scan incomplete"),
        detail=reason,
        recommendation=advice
        or tr(
            "Look at the reason above. Until it is solved, nothing is known about this "
            "part: it is not clean."
        ),
    )


def no_source(target: str, os_release: dict[str, str]) -> Finding:
    """A distribution nobody publishes checkable data for."""
    name = NO_SOURCE.get(os_release.get("ID", "")) or os_release.get("PRETTY_NAME") or "this OS"
    return coverage_gap(
        target,
        tr(
            "No vulnerability source for {os}: OSV has no data for it, and Trivy does not "
            "check it.",
            os=name,
        ),
        part="packages",
        advice=tr(
            "Keep its updates installed: OpsTend installs them, but cannot tell which "
            "known flaws its packages have."
        ),
    )


def load_trivy_json(text: str) -> dict[str, Any]:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("unexpected Trivy output")
    return data
