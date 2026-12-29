"""What is inside an image besides packages: embedded secrets, and the image's own
configuration (user, health check, environment...).

One constrained scan of an archive of the image (`opstend.security.isolated`, no network)
answers both. It needs no vulnerability data, so it runs with the Advisories service
offline, too.

**Sanitized at the scan boundary.** Trivy's report quotes what it found: the masked
match, the lines around it, the command that made the layer (which contains the secret
in clear when it was set with `ENV` or `RUN`), and the whole image configuration. None of
that leaves `reduce`: it keeps an allowlist - the rule, a sanitized location, the severity
and Trivy's fixed text of the rule - and the raw report is dropped before `isolated.scan`
returns it. So no log, job, API response, AI context or replicated store ever holds a
matched value, a snippet or a raw report.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from opstend.core.models import Finding, FindingKind, Severity
from opstend.i18n import tr
from opstend.security import isolated, scanner

# Where in an image a finding is, if it is in no file.
CONFIGURATION = "image configuration"
REUSE_SECONDS = 24 * 3600.0
SEVERITY = {
    "CRITICAL": Severity.CRITICAL,
    "HIGH": Severity.HIGH,
    "MEDIUM": Severity.MEDIUM,
    "LOW": Severity.LOW,
}
RULE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
INSTRUCTION = re.compile(r"[A-Z]{3,12}")


def location(target: str) -> str:
    """A place in an image that is safe to show. The archive the scanner read stands for
    the image's configuration; a file's path loses everything that is not plain text, and
    a long segment (a token used as a file name) is cut."""
    if target.startswith("/scan/"):
        return CONFIGURATION
    plain = "".join(c if " " <= c <= "~" else "?" for c in target)
    parts = [p if len(p) <= 48 else p[:12] + "..." for p in plain.split("/")]
    return "/".join(parts)[:200]


def title(secret: dict[str, str]) -> str:
    """What a finding is called, in the reader's language."""
    if secret.get("keyless"):
        return tr("Names a service account; no private key found in this file")
    return secret["title"]


def same_place(location: str) -> str:
    """A location as it compares across versions of an image: without the dotted version
    numbers of directories and the interpreter tag of compiled files."""
    return re.sub(r"cpython-\d+", "cpython", re.sub(r"\d+(?:\.\d+)+", "", location))


# Settings rules that are about secrets in the image's configuration: never "as before".
ALWAYS_NEW = frozenset({"DS-0031"})


def since_running(
    secrets: list[dict[str, str]], config: list[dict[str, str]], had: Any
) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]], list[dict[str, str]]]:
    """An offered image's findings split against the check of the running one (`had`, None
    without one): new secrets, those found there too, new settings, those there too.

    Values are never kept, so "found there too" only means: the same rule in the same file,
    no more often. What is in the image configuration is always new: there a changed value
    cannot be told from the old one and is what matters."""

    def counted(found: list[dict[str, str]]) -> Counter[tuple[str, str]]:
        out: Counter[tuple[str, str]] = Counter()
        for s in found:
            out[s["rule"], same_place(s["location"])] += int(s.get("count") or 1)
        return out

    before = counted(had.secrets if had else [])
    now = counted(secrets)
    new: list[dict[str, str]] = []
    old: list[dict[str, str]] = []
    for s in secrets:
        key = s["rule"], same_place(s["location"])
        known = s["location"] != CONFIGURATION and now[key] <= before[key]
        (old if known else new).append(s)
    rules = {c["id"] for c in had.config} - ALWAYS_NEW if had else set()
    return (
        new,
        old,
        [c for c in config if c["id"] not in rules],
        [c for c in config if c["id"] in rules],
    )


def _instruction(misconfig: dict[str, Any]) -> str:
    """The Dockerfile instruction a configuration finding is about (`USER`), nothing else
    of the line: it can contain values."""
    lines = ((misconfig.get("CauseMetadata") or {}).get("Code") or {}).get("Lines") or []
    for line in lines:
        if line.get("IsCause"):
            word = str(line.get("Content") or "").strip().split(" ")[0]
            return word if INSTRUCTION.fullmatch(word) else ""
    return ""


def reduce(raw: dict[str, Any]) -> dict[str, Any]:
    """The allowlist: what stays of Trivy's report. Everything else is dropped here."""
    secrets: list[dict[str, str]] = []
    config: list[dict[str, str]] = []
    for result in raw.get("Results") or []:
        for s in result.get("Secrets") or []:
            rule = str(s.get("RuleID") or "")
            if not RULE.fullmatch(rule):
                rule = "unknown"
            severity = str(s.get("Severity") or "HIGH").upper()
            secrets.append(
                {
                    "rule": rule,
                    "category": str(s.get("Category") or "")[:40],
                    "title": str(s.get("Title") or rule)[:80],
                    "severity": severity if severity in SEVERITY else "HIGH",
                    "location": location(str(result.get("Target") or "")),
                }
            )
        for m in result.get("Misconfigurations") or []:
            if m.get("Status") not in (None, "FAIL"):
                continue
            ident = str(m.get("ID") or "")
            severity = str(m.get("Severity") or "LOW").upper()
            config.append(
                {
                    "id": ident if RULE.fullmatch(ident) else "unknown",
                    "title": str(m.get("Title") or "")[:120],
                    "severity": severity if severity in SEVERITY else "LOW",
                    "resolution": str(m.get("Resolution") or "")[:300],
                    "instruction": _instruction(m),
                }
            )
    meta = raw.get("Metadata") or {}
    hits = Counter((d["rule"], d["location"]) for d in secrets)
    # The scanner reports a value once for each place it appears in the configuration
    # (environment, history, labels): one finding per rule and place.
    secrets = list({(d["rule"], d["location"]): d for d in secrets}.values())
    for d in secrets:
        if hits[d["rule"], d["location"]] > 1:
            d["count"] = str(hits[d["rule"], d["location"]])
    # The rule for Google service accounts matches the type field alone, also in a text
    # about it; a real key file holds a private key, which its own rule finds.
    keyed = {d["location"] for d in secrets if d["rule"] == "private-key"}
    for d in secrets:
        if d["rule"] == "gcp-service-account" and d["location"] not in keyed:
            d["keyless"] = "yes"
    config = list({d["id"]: d for d in config}.values())
    return {
        "image_id": str(meta.get("ImageID") or raw.get("ArtifactID") or "").removeprefix("sha256:"),
        # Trivy rebuilds a Dockerfile from the image's history. An image without one
        # (imported from an archive, squashed) has nothing to check: that is a gap.
        "history": bool((meta.get("ImageConfig") or {}).get("history") or []),
        "secrets": sorted(secrets, key=lambda d: (d["rule"], d["location"])),
        "config": sorted(config, key=lambda d: d["id"]),
    }


CHECKS = isolated.Mode("image-checks", scanners="secret", config="secret,misconfig", reduce=reduce)


@dataclass
class Checks:
    """The sanitized answer for one image: the same for every application that runs it."""

    image_id: str
    secrets: list[dict[str, str]] = field(default_factory=list)
    config: list[dict[str, str]] = field(default_factory=list)
    history: bool = True  # whether the image carries the history its settings are read from


_reused: dict[str, tuple[float, Checks]] = {}


def remembered(image_id: str, now: float | None = None) -> Checks | None:
    """A result for the same artifact identity (an image ID is the digest of its
    configuration, so it names one platform's image), if it is recent."""
    found = _reused.get(image_id)
    if found is None or (now or time.time()) - found[0] > REUSE_SECONDS:
        return None
    return found[1]


def remember(checks: Checks, now: float | None = None) -> None:
    _reused[checks.image_id] = (now or time.time(), checks)
    for key in [k for k, (at, _) in _reused.items() if (now or time.time()) - at > REUSE_SECONDS]:
        del _reused[key]


def from_report(report: dict[str, Any]) -> Checks:
    return Checks(
        image_id=str(report.get("image_id") or ""),
        secrets=list(report.get("secrets") or []),
        config=list(report.get("config") or []),
        history=bool(report.get("history", True)),
    )


def _id(prefix: str, *parts: str) -> str:
    return prefix + hashlib.sha256("\0".join(parts).encode()).hexdigest()[:20]


def secret_findings(checks: Checks, target: str, ref: str) -> list[Finding]:
    """One finding per rule and place, with the artifact it is in."""
    out = []
    for s in checks.secrets:
        out.append(
            Finding(
                id=_id("sec-", target, checks.image_id, s["rule"], s["location"]),
                target=target,
                kind=FindingKind.CONFIGURATION,
                severity=SEVERITY[s["severity"]],
                title=tr("Secret embedded in an image: {rule}", rule=title(s)),
                detail=tr(
                    "Rule {rule} matched in {where} of image {image} (ID {id}). The value "
                    "is not shown or kept.",
                    rule=s["rule"],
                    where=s["location"],
                    image=ref,
                    id=checks.image_id[:12],
                ),
                recommendation=tr(
                    "Treat the credential as exposed to everyone who can pull this image: "
                    "replace it, then build or pull an image without it. Give secrets to "
                    "the application at run time, not in the image."
                ),
            )
        )
    return out


def not_checked(target: str, ref: str, out: isolated.Outcome) -> Finding:
    """The check did not complete: unknown is not clean."""
    return scanner.coverage_gap(
        target,
        tr(
            "Secrets and configuration of image {image} not checked: {reason}",
            image=ref,
            reason=out.reason,
        ),
        part=f"image-checks:{ref}",
        advice=tr(
            "The next scan tries again. A clean result needs the scan to complete; until "
            "then nothing is known about secrets inside this image."
        ),
    )


# --- the image's own settings, and what the deployment does about them --------------------

# OpsTend runs every application with `--userns=auto` (root in the container is an
# unprivileged ID on the host), `--cap-drop=ALL` with a short list added back and
# `no-new-privileges`, and checks health from outside, with the adapter's own tests (see
# workloads.plan.service_args). Some defaults of an image therefore do not apply as the
# check assumes. Nothing here relaxes a runtime check: this only says what is true.
OVERRIDDEN = "overridden"  # the setting is not used by the deployment
LIMITED = "limited"  # the setting is as the image has it, but contained by the deployment
UNCHANGED = "unchanged"  # the deployment does not change it
DEPLOYMENT = {"DS-0026": OVERRIDDEN, "DS-0002": LIMITED}  # rule -> what the deployment does


def deployment(rule: str) -> tuple[str, str] | None:
    """How OpsTend's deployment treats the default an image rule is about, if it does:
    the status and the reason, in the reader's language."""
    status = DEPLOYMENT.get(rule)
    if status is None:
        return None
    if status == OVERRIDDEN:  # DS-0026: no HEALTHCHECK defined
        return status, tr(
            "OpsTend does not use the image's HEALTHCHECK: it checks health from outside, "
            "with the tests of the adapter."
        )
    return status, tr(  # DS-0002: the image's user is root
        "OpsTend runs it in its own user namespace, so root in the container is an "
        "unprivileged user of the host, with all capabilities dropped but a short list, "
        "and no new privileges. The image still runs as root inside."
    )


def reduce_file(raw: dict[str, Any]) -> dict[str, Any]:
    """The same allowlist for a Containerfile: the rule, the instruction and its line."""
    found: list[dict[str, str]] = []
    for result in raw.get("Results") or []:
        for m in result.get("Misconfigurations") or []:
            if m.get("Status") not in (None, "FAIL"):
                continue
            ident = str(m.get("ID") or "")
            severity = str(m.get("Severity") or "LOW").upper()
            cause = m.get("CauseMetadata") or {}
            line = cause.get("StartLine")
            found.append(
                {
                    "id": ident if RULE.fullmatch(ident) else "unknown",
                    "title": str(m.get("Title") or "")[:120],
                    "severity": severity if severity in SEVERITY else "LOW",
                    "resolution": str(m.get("Resolution") or "")[:300],
                    "instruction": _instruction(m),
                    "line": str(line) if isinstance(line, int) else "",
                }
            )
    return {"config": sorted(found, key=lambda d: (d["id"], d["line"]))}


CONTAINERFILE = isolated.Mode(
    "containerfile", fmt="json", misconfig="dockerfile", reduce=reduce_file
)
MAX_CONTAINERFILE = 256 * 1024


def describe(item: dict[str, str]) -> dict[str, str]:
    """A finding of the image's settings with what the deployment does about it."""
    how = deployment(item["id"])
    return {**item, "deployment": how[0] if how else ""}


def config_findings(checks: Checks, target: str, ref: str) -> list[Finding]:
    """The image's own settings that a check rule dislikes. Where OpsTend's deployment
    does not use or contains the default, the finding says so and is only low."""
    out = []
    for item in checks.config:
        how = deployment(item["id"])
        status = how[0] if how else ""
        where = (
            tr(
                "the {instruction} instruction of its configuration",
                instruction=item["instruction"],
            )
            if item.get("instruction")
            else tr("its configuration")
        )
        detail = tr(
            "Rule {rule} applies to {where} (image {image}, ID {id}).",
            rule=item["id"], where=where, image=ref, id=checks.image_id[:12],
        )  # fmt: skip
        if how:
            detail = tr(
                "Rule {rule} applies to {where} (image {image}, ID {id}). {status} {note}",
                rule=item["id"], where=where, image=ref, id=checks.image_id[:12],
                status=_status_text(status), note=how[1],
            )  # fmt: skip
        out.append(
            Finding(
                id=_id("cfg-", target, checks.image_id, item["id"]),
                target=target,
                kind=FindingKind.CONFIGURATION,
                severity=Severity.LOW if status == OVERRIDDEN else SEVERITY[item["severity"]],
                title=tr("Image setting: {title}", title=item["title"]),
                detail=detail,
                recommendation=tr(
                    "In the Containerfile of the image (or its adapter), or by choosing "
                    "another image: {resolution}",
                    resolution=item["resolution"] or item["title"],
                ),
            )
        )
    return out


def _status_text(status: str) -> str:
    return (
        tr("Overridden by the deployment.")
        if status == OVERRIDDEN
        else tr("Limited by the deployment.")
        if status == LIMITED
        else ""
    )


def no_history(target: str, ref: str) -> Finding:
    return scanner.coverage_gap(
        target,
        tr(
            "The configuration of image {image} was checked only in part: it carries no "
            "build history, so the instructions that made it cannot be read.",
            image=ref,
        ),
        part=f"image-config:{ref}",
        advice=tr(
            "The files and the secrets of the image were checked. Build or pull an image "
            "that keeps its history to have its settings checked, too."
        ),
    )
