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
    # The scanner reports a value once for each place it appears in the configuration
    # (environment, history, labels): one finding per rule and place.
    secrets = list({(d["rule"], d["location"]): d for d in secrets}.values())
    config = list({d["id"]: d for d in config}.values())
    return {
        "image_id": str(meta.get("ImageID") or raw.get("ArtifactID") or "").removeprefix("sha256:"),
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
                title=tr("Secret embedded in an image: {rule}", rule=s["title"]),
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
