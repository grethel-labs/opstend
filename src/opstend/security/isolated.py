"""The scanner on a managed host, constrained: images and build inputs are untrusted.

Trivy parses what is inside an image, which anyone may have made. So it never runs
with more than it needs, and what it needs is fetched first, by other commands:

1. **Acquire** (network on, by digest): the scanner's own image and the image to look at
   are pulled by their immutable identity, or found where they already are. A built
   image is named by its ID and is never pulled.
2. **Scan** (network off): the scanner runs in a container without network, sockets,
   host folders or credentials, with a read-only root, no capabilities but one to read
   files of other owners, and limits on memory, processes, scratch space and time. The
   target is the image's files, mounted read-only by its ID, or - where the image's
   configuration is looked at too - an archive of it in a volume made for this one scan.

The root agent accepts the scanner only in exactly this form (`agent_rules`): a command
with any other argument is refused, so a taken-over service user cannot use the scanner
as a way to read files or reach the network.

Every way a check fails is told apart: an input the scanner does not support, an artifact
that is not there, a timeout, a failed scanner, a refusal. Each becomes a coverage gap of
that target and scanner, never "nothing found".
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from opstend.agent_rules import SCANNED_IMAGE
from opstend.i18n import tr

log = logging.getLogger("opstend.security")

BUILT = "built:"  # an image OpsTend built from source: in no registry, named by its ID
IMAGE_ID = re.compile(r"[0-9a-f]{64}")
# What one scan may use. The root file system of the scanner is read-only; its scratch
# space is memory, limited, and gone with the container.
MEMORY = "2048m"
CPUS = "2"
PIDS = "512"
SCRATCH = "512m"
SCAN_SECONDS = 900
VOLUME_ROOT = "/var/lib/containers/storage/volumes"


@dataclass(frozen=True)
class Mode:
    """What to look for: which scanner of Trivy, and how it reads the image."""

    name: str  # for coverage gaps and reuse of results
    scanners: str | None = None  # --scanners
    config: str | None = None  # --image-config-scanners (needs the archive)
    fmt: str = "json"
    extra: tuple[str, ...] = ()
    # What stays of the report. Applied at once, before anything else sees it: a report
    # can quote what it read (matched values, commands, the image's configuration).
    reduce: Callable[[dict[str, Any]], dict[str, Any]] | None = None

    @property
    def archive(self) -> bool:
        """The configuration of an image is not in its files: read the whole image."""
        return self.config is not None


# The list of contents of an image (SBOM); the vulnerability data service says what is
# known about it. The scanner downloads no vulnerability database for this.
SBOM = Mode("components", fmt="cyclonedx")


@dataclass
class Outcome:
    """What one scan of one image came to: a report, or why there is none."""

    report: dict[str, Any] | None = None
    reason: str = ""
    # "" (a report), or why not: unsupported | missing | timeout | failed | refused
    kind: str = ""
    image_id: str = ""  # the immutable identity that was scanned
    scanner: str = ""  # the scanner image, by digest
    steps: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.report is not None


def scan_command(
    trivy: str,
    mode: Mode,
    *,
    image_id: str,
    volume: str | None = None,
    seconds: int = SCAN_SECONDS,
) -> list[str]:
    """The one form in which the scanner runs; see `agent_rules._scanner_run`."""
    target = (
        [f"--volume={volume}:/scan:ro"]
        if mode.archive and volume
        else [f"--mount=type=image,source={image_id},target={SCANNED_IMAGE}"]
    )
    tool = ["image" if mode.archive else "rootfs", "--quiet", "--skip-version-check"]
    tool += ["--offline-scan", "--format", mode.fmt]
    if mode.scanners:
        tool += ["--scanners", mode.scanners]
    if mode.config:
        tool += ["--image-config-scanners", mode.config]
    tool += list(mode.extra)
    tool += ["--input", f"/scan/{image_id}.tar"] if mode.archive else [SCANNED_IMAGE]
    return [
        "podman", "run", "--rm", "--pull=never", "--network=none", "--read-only",
        "--cap-drop=ALL", "--cap-add=DAC_OVERRIDE", "--security-opt=no-new-privileges",
        "--log-driver=none",  # the report goes to OpsTend, not into the host's journal
        f"--memory={MEMORY}", f"--cpus={CPUS}", f"--pids-limit={PIDS}", f"--timeout={seconds}",
        f"--tmpfs=/root/.cache:rw,noexec,nosuid,size={SCRATCH}",
        *target, trivy, *tool,
    ]  # fmt: skip


def save_command(image_id: str, volume: str) -> list[str]:
    path = f"{VOLUME_ROOT}/{volume}/_data/{image_id}.tar"
    return ["podman", "image", "save", "--format=docker-archive", f"--output={path}", image_id]


def _last(text: str) -> str:
    return (text.strip().splitlines() or ["no answer"])[-1][:200]


async def _run(runner: Any, argv: list[str], seconds: float) -> tuple[int, str, str]:
    """(exit code, standard output, standard error). 124: out of time; 126: refused."""
    try:
        result = await runner.run(argv, check=False, timeout=seconds)
    except PermissionError as exc:
        return 126, "", str(exc)
    except Exception as exc:
        text = str(exc)
        return (124 if "timed out" in text else 1), "", text
    return result.code, result.stdout, result.stderr


async def acquire(runner: Any, trivy: str, ref: str) -> Outcome:
    """The scanner and the image on this machine, by immutable identity. The only step
    that uses the network."""
    out = Outcome(scanner=trivy)
    if (await _run(runner, ["podman", "image", "exists", trivy], 60))[0] != 0:
        code, _, err = await _run(runner, ["podman", "pull", "--quiet", trivy], 900)
        if code != 0:
            out.kind = "refused" if code == 126 else "missing"
            out.reason = tr("the scanner could not be downloaded: {error}", error=_last(err))
            return out
        out.steps.append("pulled the scanner")
    if ref.startswith(BUILT):
        known = ref.removeprefix(BUILT)
        if (
            not IMAGE_ID.fullmatch(known)
            or (await _run(runner, ["podman", "image", "exists", known], 60))[0] != 0
        ):
            out.kind = "missing"
            out.reason = tr("the built image is no longer on this machine")
            return out
        name = known
    else:
        if (await _run(runner, ["podman", "image", "exists", ref], 60))[0] != 0:
            code, _, err = await _run(runner, ["podman", "pull", "--quiet", ref], 1800)
            if code != 0:
                out.kind = "refused" if code == 126 else "missing"
                out.reason = tr("the image could not be downloaded: {error}", error=_last(err))
                return out
            out.steps.append("pulled the image")
        name = ref
    code, text, err = await _run(
        runner,
        ["podman", "image", "inspect", "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", name],
        60,
    )
    fields = text.split()
    if code != 0 or len(fields) != 2 or not IMAGE_ID.fullmatch(fields[0].removeprefix("sha256:")):
        out.kind = "missing"
        out.reason = tr("the image could not be identified: {error}", error=_last(err or text))
        return out
    out.image_id = fields[0].removeprefix("sha256:")
    if not fields[1].startswith("linux/"):
        out.kind = "unsupported"
        out.reason = tr(
            "the scanner reads Linux images, this one is for {platform}", platform=fields[1][:40]
        )
    return out


async def scan(
    runner: Any,
    trivy: str,
    ref: str,
    mode: Mode = SBOM,
    known: Callable[[str], dict[str, Any] | None] | None = None,
) -> Outcome:
    """Acquire what is needed, then scan with the network off. Never raises for what a
    scan did; `Outcome.kind` says what went wrong.
    """
    out = await acquire(runner, trivy, ref)
    if out.kind:
        log.warning("could not get %s ready for a scan (%s): %s", ref, mode.name, out.reason)
        return out
    if known is not None and (again := known(out.image_id)) is not None:
        # The same artifact identity (one image ID is one platform's image) was checked
        # recently: its result stands, and nothing is read again.
        out.report, out.steps = again, [*out.steps, "reused a result"]
        return out
    volume = f"opstend-trivy-{uuid.uuid4().hex[:16]}" if mode.archive else None
    try:
        if volume:
            made = await _run(
                runner, ["podman", "volume", "create", "--label", "opstend.scan=trivy", volume], 60
            )
            saved = (
                await _run(runner, save_command(out.image_id, volume), 900)
                if made[0] == 0
                else made
            )
            if saved[0] != 0:
                out.kind = "refused" if saved[0] == 126 else "failed"
                out.reason = tr("the image could not be prepared: {error}", error=_last(saved[2]))
                return out
        code, text, err = await _run(
            runner,
            scan_command(trivy, mode, image_id=out.image_id, volume=volume),
            SCAN_SECONDS + 60,
        )
    finally:
        if volume:
            await _run(runner, ["podman", "volume", "rm", "--force", volume], 60)
    if code == 126:
        out.kind, out.reason = "refused", tr("the agent refused: {error}", error=_last(err))
    elif code in (124, 137) or "timed out" in err:
        out.kind = "timeout"
        out.reason = tr("the scan did not finish in time")
    elif code != 0 or not text.strip():
        # The scanner's messages can quote what it read: only the exit code is kept.
        out.kind = "failed"
        out.reason = tr("the scanner failed (exit code {code})", code=code)
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        text = ""
        if isinstance(data, dict):
            out.report = mode.reduce(data) if mode.reduce else data
        else:
            out.kind, out.reason = "failed", tr("the scanner's report cannot be read")
    if out.kind:
        log.warning("scan %s of %s: %s", mode.name, ref, out.reason)
    return out
