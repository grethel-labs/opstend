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

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from opstend.adapters.runner import Result
from opstend.agent_rules import SCANNED_IMAGE
from opstend.core import inflight, journal
from opstend.i18n import tr
from opstend.memory_guard import throwaway
from opstend.workloads import pulling

log = logging.getLogger("opstend.security")

BUILT = "built:"  # an image OpsTend built from source: in no registry, named by its ID
IMAGE_ID = re.compile(r"[0-9a-f]{64}")
# What one scan may use. The root file system of the scanner is read-only; its scratch
# space is memory, limited, and gone with the container.
MEMORY_MB = 2048
MEMORY = f"{MEMORY_MB}m"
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
    # Files given to the scanner instead of an image (a Containerfile before the build):
    # `misconfig` names the kind of file it may check.
    misconfig: str | None = None

    @property
    def files(self) -> bool:
        return self.misconfig is not None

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


_RUN = [
    "podman", "run", "--rm", "--pull=never", "--network=none", "--read-only",
    "--cap-drop=ALL", "--cap-add=DAC_OVERRIDE", "--security-opt=no-new-privileges",
    "--log-driver=none",  # the report goes to OpsTend, not into the host's journal
    f"--memory={MEMORY}", f"--cpus={CPUS}", f"--pids-limit={PIDS}",
    f"--tmpfs=/root/.cache:rw,noexec,nosuid,size={SCRATCH}",
]  # fmt: skip


def scan_command(
    trivy: str,
    mode: Mode,
    *,
    image_id: str,
    volume: str | None = None,
    seconds: int = SCAN_SECONDS,
    name: str | None = None,
) -> list[str]:
    """The one form in which the scanner runs; see `agent_rules._scanner_run`."""
    target = (
        [f"--volume={volume}:/scan:ro"]
        if (mode.archive or mode.files) and volume
        else [f"--mount=type=image,source={image_id},target={SCANNED_IMAGE}"]
    )
    run = [*_RUN, f"--name={name}"] if name else _RUN
    if mode.files:
        tool = ["config", "--quiet", "--skip-version-check", "--skip-check-update"]
        tool += ["--format", mode.fmt, "--misconfig-scanners", mode.misconfig or "", "/scan"]
        return [
            *run, f"--timeout={seconds}", *target, trivy, *tool,
        ]  # fmt: skip
    tool = ["image" if mode.archive else "rootfs", "--quiet", "--skip-version-check"]
    tool += ["--offline-scan", "--format", mode.fmt]
    if mode.scanners:
        tool += ["--scanners", mode.scanners]
    if mode.config:
        tool += ["--image-config-scanners", mode.config]
    tool += list(mode.extra)
    tool += ["--input", f"/scan/{image_id}.tar"] if mode.archive else [SCANNED_IMAGE]
    return [*run, f"--timeout={seconds}", *target, trivy, *tool]


def save_command(image_id: str, volume: str) -> list[str]:
    path = f"{VOLUME_ROOT}/{volume}/_data/{image_id}.tar"
    return ["podman", "image", "save", "--format=docker-archive", f"--output={path}", image_id]


def _last(text: str) -> str:
    return (text.strip().splitlines() or ["no answer"])[-1][:200]


async def _run(
    runner: Any, argv: list[str], seconds: float, stdin: bytes | None = None
) -> tuple[int, str, str]:
    """(exit code, standard output, standard error). 124: out of time; 126: refused."""
    try:
        if stdin is None:
            result = await runner.run(argv, check=False, timeout=seconds)
        else:
            result = await runner.run(argv, check=False, timeout=seconds, input_data=stdin)
    except PermissionError as exc:
        return 126, "", str(exc)
    except Exception as exc:
        text = str(exc)
        return (124 if "timed out" in text else 1), "", text
    return result.code, result.stdout, result.stderr


async def _scan_run(runner: Any, argv: Callable[[str | None], list[str]]) -> tuple[int, str, str]:
    """Run the scanner under a name of its own, by which the agent ends and removes it
    when its job is ended. An agent of an earlier version does not know the name."""
    name = f"opstend-scan-{uuid.uuid4().hex[:16]}"
    runner = throwaway.grouped(runner, MEMORY_MB)
    started = time.monotonic()
    with inflight.stoppable():
        done = await _run(runner, argv(name), SCAN_SECONDS + 60)
    if done[0] == 126:
        done = await _run(runner, argv(None), SCAN_SECONDS + 60)
    # Podman ends a container that runs out of `--timeout` with 255, as for other
    # failures: only the time that passed says which it was.
    if done[0] == 255 and time.monotonic() - started >= SCAN_SECONDS:
        return 124, done[1], done[2]
    return done


async def _clear(runner: Any, argv: list[str], seconds: int) -> None:
    """Remove what a scan made, also when its job was ended and starts nothing more."""

    async def remove() -> None:
        with inflight.apart():
            await _run(runner, argv, seconds)

    await asyncio.shield(remove())


async def _pull(runner: Any, ref: str, seconds: int, out: Outcome) -> tuple[int, str]:
    """(exit code, standard error) of downloading `ref`, tried again where that may help."""
    argv = ["podman", "pull", "--quiet", ref]

    async def once() -> Result:
        return Result(argv, *await _run(runner, argv, seconds))

    with journal.collect() as told:
        result = await pulling.retried(ref, argv, once)
    out.steps.extend(told)
    return result.code, result.stderr


async def _scanner(runner: Any, trivy: str) -> Outcome:
    """The scanner's image on this machine, by digest."""
    out = Outcome(scanner=trivy)
    if (await _run(runner, ["podman", "image", "exists", trivy], 60))[0] != 0:
        code, err = await _pull(runner, trivy, 900, out)
        if code != 0:
            out.kind = "refused" if code == 126 else "missing"
            out.reason = tr("the scanner could not be downloaded: {error}", error=_last(err))
            return out
        out.steps.append("pulled the scanner")
    return out


async def acquire(runner: Any, trivy: str, ref: str) -> Outcome:
    """The scanner and the image on this machine, by immutable identity. The only step
    that uses the network."""
    out = await _scanner(runner, trivy)
    if out.kind:
        return out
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
            code, err = await _pull(runner, ref, 1800, out)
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
    scan did; `Outcome.kind` says what went wrong. One scan at a time on one machine
    (memory), whoever asks.
    """
    lock = getattr(runner, "_scan_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        runner._scan_lock = lock
    async with lock:
        return await _scan(runner, trivy, ref, mode, known)


async def scan_leaving_nothing(
    runner: Any,
    trivy: str,
    ref: str,
    mode: Mode,
    known: Callable[[str], dict[str, Any] | None] | None = None,
    keep: Callable[[], bool] = lambda: False,
) -> Outcome:
    """`scan` of an image that only has to be read: what was loaded for it does not stay
    on the machine. Without `--force`, Podman keeps an image that any container uses;
    `keep`, asked right before removing, says that something is about to make one."""
    had = await runner.run(["podman", "image", "exists", ref], check=False, timeout=60)
    try:
        return await scan(runner, trivy, ref, mode, known)
    finally:
        if had.code != 0 and not keep():
            await _clear(runner, ["podman", "image", "rm", ref], 120)


async def _scan(
    runner: Any,
    trivy: str,
    ref: str,
    mode: Mode,
    known: Callable[[str], dict[str, Any] | None] | None,
) -> Outcome:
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
        code, text, err = await _scan_run(
            runner,
            lambda name: scan_command(trivy, mode, image_id=out.image_id, volume=volume, name=name),
        )
    finally:
        if volume:
            await _clear(runner, ["podman", "volume", "rm", "--force", volume], 60)
    _classify(out, mode, code, text, err)
    if out.kind:
        log.warning("scan %s of %s: %s", mode.name, ref, out.reason)
    return out


def _classify(out: Outcome, mode: Mode, code: int, text: str, err: str) -> None:
    """What a finished scanner run came to; the scanner's own messages are not kept."""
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


async def scan_files(
    runner: Any, trivy: str, files: dict[str, bytes], mode: Mode, name: str = "files"
) -> Outcome:
    """Check files that are not in an image (a Containerfile, before it is built): they
    go into a volume made for this scan, which the scanner reads without network."""
    out = await _scanner(runner, trivy)
    if out.kind:
        return out
    volume = f"opstend-trivy-{uuid.uuid4().hex[:16]}"
    try:
        made = await _run(
            runner, ["podman", "volume", "create", "--label", "opstend.scan=trivy", volume], 60
        )
        put = (
            await _run(runner, ["podman", "volume", "import", volume, "-"], 120, _tar(files))
            if made[0] == 0
            else made
        )
        if put[0] != 0:
            out.kind = "refused" if put[0] == 126 else "failed"
            out.reason = tr("the files could not be prepared: {error}", error=_last(put[2]))
            return out
        code, text, err = await _scan_run(
            runner,
            lambda name: scan_command(trivy, mode, image_id="", volume=volume, name=name),
        )
    finally:
        await _clear(runner, ["podman", "volume", "rm", "--force", volume], 60)
    _classify(out, mode, code, text, err)
    if out.kind:
        log.warning("scan %s of %s: %s", mode.name, name, out.reason)
    return out


def _tar(files: dict[str, bytes]) -> bytes:
    import io
    import tarfile

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o444, 0
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()
