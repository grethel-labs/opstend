"""OpsTend updates itself.

The release pipeline publishes the wheel, `SHA256SUMS` and a Sigstore bundle for
`SHA256SUMS`, signed keylessly by the release workflow of grethel-labs/opstend.
`opstend self-update` (run as root through the agent):

1. finds the newest release for the channel,
2. verifies the Sigstore signature of SHA256SUMS against the release workflow
   identity (fails closed), then the wheel's SHA-256,
3. installs the wheel into a fresh environment `releases/<version>`, on OpsTend's
   Python (`PYTHON`) if this node runs on one OpsTend brought (otherwise, and if that
   Python or a dependency for it cannot be had, on the interpreter it runs on now);
   earlier Pythons stay, so that the previous release still starts,
4. announces the restart for `ANNOUNCE_SECONDS` (five minutes; the web app shows it to
   everyone signed in), then lets the jobs finish that a restart would break, for up
   to `JOB_GRACE` (the leading node holds new ones meanwhile, see `hold`). If one
   still runs then, it stops here and the node stays as it is. Otherwise it
   switches the `current` link atomically and restarts the service,
5. waits until the new version answers, otherwise switches back and restarts again,
6. restarts the host agent, so that it runs the new version too; a starting agent
   rebuilds the workload firewall with the new release (see `workloads.isolation`).

The result is written to `update-result.json`, which the node reports to the leader.
From the web app an update runs in the background (`--background`): it restarts the
very service that asked for it.

Across the fleet the rollout planner orders the nodes, so voters update one at
a time, the leader last, and the control plane keeps its majority.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from opstend import __version__

REPO = "grethel-labs/opstend"
IDENTITY = f"https://github.com/{REPO}/.github/workflows/release.yml@refs/heads/main"
ISSUER = "https://token.actions.githubusercontent.com"
MAX_WHEEL = 64 * 1024 * 1024
COMMAND = "/opt/opstend/current/bin/opstend"
# The Python releases run on: python-build-standalone, fetched and checked (SHA-256) by
# the installed uv. Keep in step with packaging/install.sh (PYTHON).
PYTHON = "3.15.2"
# From this version on a node moves itself onto `PYTHON` when asked to update to the
# version it already runs (see `runtime`): a node updated by an earlier version's code
# arrives on that version's interpreter.
RUNTIME_FEATURE = "python-move"
RESULT = "update-result.json"
# Before the service restarts into a new version, it says so five minutes ahead: the web
# app tells everyone signed in (see `announce`). Only a test setting shortens it
# (`updates.announce_seconds`).
ANNOUNCED = "restart-announced.json"
ANNOUNCE_SECONDS = 300
# Then jobs that a restart would break may finish: the service lists them in its data
# directory (`hold`); the update waits for them up to `JOB_GRACE`, looking every
# `JOB_POLL` seconds. If one still runs then, the update stops and changes nothing.
HOLDS = "restart-holds.json"
JOB_GRACE = 1800
JOB_POLL = 5
HOLDS_FRESH = 30.0
# Pauses before a release's file is asked for again after a failure that may pass (no
# answer, a transfer that broke off, one of `PASSING` or any 5xx); a 404 never is.
DOWNLOAD_PAUSES = (5, 20)
PASSING = (403, 408, 429)
UNIT = "opstend-self-update"
SYSTEMD = Path("/run/systemd/system")


class UpdateError(RuntimeError):
    pass


class JobsStillRun(UpdateError):
    """The restart would have cut these jobs off, so it did not happen."""

    def __init__(self, version: str, jobs: list[str]) -> None:
        super().__init__(
            f"not restarted into {version}: still running after {JOB_GRACE // 60} minutes: "
            + "; ".join(jobs)
        )
        self.jobs = jobs


# Build metadata after "+" (a build of your own, such as 1.2.3+mine.1) is part of the
# version but does not change its order (SemVer 2.0.0, section 10).
_SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")


def parse_version(text: str) -> tuple[int, int, int, tuple[Any, ...]]:
    m = _SEMVER.match(text.strip())
    if not m:
        raise ValueError(f"not a version: {text!r}")
    pre = m.group(4)
    # A release sorts after its pre-releases.
    pre_key: tuple[Any, ...] = (
        (1,)
        if pre is None
        else (0, *((0, int(p)) if p.isdigit() else (1, p) for p in pre.split(".")))
    )
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), pre_key


def newer(candidate: str, current: str) -> bool:
    return parse_version(candidate) > parse_version(current)


def _numbers(version: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in version.split("."))
    except ValueError:
        return (0,)


def piwheels_builds_for(venv: Path) -> bool:
    """piwheels builds for armv7 only for the Pythons of Raspberry Pi OS (3.13 and older
    so far). For a newer one, PyPI has armv7 wheels for nearly everything, and the rest
    (cffi, PyYAML) builds on the node with the tools the installer put there.
    """
    try:
        cfg = (venv / "pyvenv.cfg").read_text()
    except OSError:
        return True
    found = re.search(r"^version(?:_info)?\s*=\s*([\d.]+)", cfg, re.M)
    return found is None or _numbers(found.group(1))[:2] < (3, 14)


# python-build-standalone builds Python 3.15 for armv7 with clang, and its build flags
# hold two that GCC does not know on 32-bit ARM (-mno-thumb is GCC's default with
# -marm; the other only keeps leaf frame pointers). Builds from 20261123 on leave them
# out. Until then, the compiler call goes without them (packaging/install.sh does the
# same).
CLANG_ONLY = ("-mno-omit-leaf-frame-pointer", "-mno-thumb")


def arm_compiler(directory: Path) -> str:
    """A `cc` that leaves out `CLANG_ONLY`, for building packages on armv7."""
    script = directory / "cc"
    script.write_text(
        "#!/bin/sh\n"
        f'for a do shift; case "$a" in {"|".join(CLANG_ONLY)}) ;; *) set -- "$@" "$a" ;; '
        "esac; done\n"
        'exec cc "$@"\n'
    )
    script.chmod(0o755)
    return str(script)


def brought(root: Path = Path("/opt/opstend")) -> bool:
    """Whether this process runs on a Python OpsTend brought along (not the
    distribution's, which is used where no standalone build exists).
    """
    current = str(getattr(sys, "_base_executable", "") or sys.executable)
    managed = root / "python"
    return any(Path(p).is_relative_to(managed) for p in (current, os.path.realpath(current)))


def runtime(root: Path = Path("/opt/opstend")) -> dict[str, Any]:
    """What this node runs on, as it reports it to the leader."""
    return {"version": ".".join(str(n) for n in sys.version_info[:3]), "own": brought(root)}


def should_move(info: Any) -> bool:
    """Whether a node with this `runtime()` can move onto OpsTend's current Python."""
    return (
        isinstance(info, dict)
        and info.get("own") is True
        and _numbers(str(info.get("version", "0"))) < _numbers(PYTHON)
    )


LIST_PAGES = 5  # pages of 100 releases read to see how far a node lags
# An installation updates itself only within this major version.
# (An unstamped build of the source counts as the first, 1.x.)
OWN_MAJOR = max(1, int(__version__.split(".")[0]))
TAG_TRIES = 10  # tags asked for their release before giving up
MAX_REFS = 4 * 1024 * 1024  # bytes of the repository's list of refs


@dataclass
class Release:
    version: str
    wheel_url: str
    sums_url: str
    sums_bundle_url: str
    prerelease: bool
    published: str = ""  # ISO time, "" where the answer named none

    @property
    def wheel_name(self) -> str:
        return f"opstend-{self.version}-py3-none-any.whl"


def limited(resp: httpx.Response) -> bool:
    """GitHub's API refused because too many questions came from this address."""
    return resp.status_code == 429 or (
        resp.status_code == 403
        and (resp.headers.get("x-ratelimit-remaining") == "0" or "rate limit" in resp.text.lower())
    )


def pick_release(
    releases: list[dict[str, Any]], channel: str = "stable", any_major: bool = False
) -> Release | None:
    """The newest of these releases; without `any_major`, none beyond our own major."""
    best: Release | None = None
    for rel in releases:
        if rel.get("draft") or (rel.get("prerelease") and channel == "stable"):
            continue
        version = str(rel.get("tag_name", "")).lstrip("v")
        try:
            major = parse_version(version)[0]
        except ValueError:
            continue
        if major > OWN_MAJOR and not any_major:
            continue
        assets = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}
        wheel = f"opstend-{version}-py3-none-any.whl"
        if not {wheel, "SHA256SUMS", "SHA256SUMS.sigstore.json"} <= set(assets):
            continue
        cand = Release(
            version,
            assets[wheel],
            assets["SHA256SUMS"],
            assets["SHA256SUMS.sigstore.json"],
            bool(rel.get("prerelease")),
            str(rel.get("published_at") or ""),
        )
        if best is None or newer(cand.version, best.version):
            best = cand
    return best


LOCKED = "opstend/service/locked/"


def tested_versions(wheel: Path, work: Path, uv: str, env: dict[str, str]) -> list[str]:
    """`-c <file>` naming every dependency at the version the release was tested with
    (its uv.lock travels in the package); nothing for an older package without one.
    """
    with zipfile.ZipFile(wheel) as z:
        if LOCKED + "uv.lock" not in z.namelist():
            return []
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        for name in ("uv.lock", "pyproject.toml"):
            (work / name).write_bytes(z.read(LOCKED + name))
    out = work / "constraints.txt"
    subprocess.run(
        [uv, "export", "-q", "--frozen", "--no-dev", "--no-emit-project", "--no-hashes",
         "--extra", "signing", "--project", str(work), "-o", str(out)],
        check=True,
        env=env,
    )  # fmt: skip
    return ["-c", str(out)]


def two_weeks_ago() -> str:
    return (datetime.now(UTC) - timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")


def expected_hash(sums: str, name: str) -> str:
    for line in sums.splitlines():
        parts = line.split()
        if (
            len(parts) == 2
            and parts[1].lstrip("*") == name
            and re.fullmatch(r"[0-9a-f]{64}", parts[0])
        ):
            return parts[0]
    raise UpdateError(f"{name} is not listed in SHA256SUMS")


def _same_major(wheel: bytes, version: str) -> None:
    """The package must be of the major version its name says."""
    if not zipfile.is_zipfile(io.BytesIO(wheel)):
        return
    with zipfile.ZipFile(io.BytesIO(wheel)) as z:
        for name in z.namelist():
            found = re.fullmatch(r"opstend-((\d+)[^/]*)\.dist-info/METADATA", name)
            if found and int(found.group(2)) != parse_version(version)[0]:
                raise UpdateError(f"the package holds {found.group(1)}, not {version}")


def verify_signature(data: bytes, bundle: bytes) -> None:
    """Verify with Sigstore against the release workflow identity. Fails closed."""
    try:
        from sigstore.models import Bundle
        from sigstore.verify import Verifier, policy
    except ImportError as exc:  # pragma: no cover - depends on installation
        raise UpdateError("sigstore is not installed; refusing an unverified update") from exc
    Verifier.production().verify_artifact(
        data, Bundle.from_json(bundle), policy.Identity(identity=IDENTITY, issuer=ISSUER)
    )


@dataclass
class Layout:
    root: Path = Path("/opt/opstend")

    @property
    def releases(self) -> Path:
        return self.root / "releases"

    @property
    def current(self) -> Path:
        return self.root / "current"

    def active_version(self) -> str | None:
        try:
            return os.readlink(self.current).rstrip("/").rsplit("/", 1)[-1]
        except OSError:
            return None

    def link_command(self, sudoers: Path = Path("/etc/sudoers"), bins: Path = Path("/usr")) -> None:
        """The command `opstend` on the path, as the installer sets it up; installations
        from before it did get it with their next update.
        """
        try:
            rules = [
                line
                for line in sudoers.read_text().splitlines()
                if line.startswith("Defaults") and "secure_path" in line
            ]
        except OSError:
            rules = []
        narrow = bool(rules) and not any("/usr/local/bin" in line for line in rules)
        link = bins / ("sbin" if narrow else "local/bin") / "opstend"
        if link.is_symlink() or not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.unlink(missing_ok=True)
            link.symlink_to(self.current / "bin" / "opstend")

    def switch(self, version: str) -> str | None:
        """Point `current` at a release atomically. Returns the previous version."""
        target = self.releases / version
        if not target.is_dir():
            raise UpdateError(f"release {version} is not installed")
        previous = self.active_version()
        tmp = self.root / f".current-{version}"
        if tmp.is_symlink():
            tmp.unlink()
        tmp.symlink_to(target)
        os.replace(tmp, self.current)
        return previous

    def prune(self, keep: int = 3) -> None:
        active = self.active_version()
        versions = sorted(
            (p.name for p in self.releases.iterdir() if p.is_dir()), key=parse_version, reverse=True
        )
        for old in versions[keep:]:
            if old != active:
                shutil.rmtree(self.releases / old)


def restart_service(name: str = "opstend") -> None:
    if SYSTEMD.is_dir():
        subprocess.run(["systemctl", "restart", f"{name}.service"], check=True)  # noqa: S607
    else:
        subprocess.run(["rc-service", name, "restart"], check=True)  # noqa: S607


def install_units(release: Path, units: Path = Path("/etc/systemd/system")) -> None:
    """The service definitions of this release, as the installer puts them there. A
    unit changed to run the demo stays that way.
    """
    if not SYSTEMD.is_dir():
        return
    install_dropin(release, units)
    changed = False
    for source in sorted(release.glob("lib/python3*/site-packages/opstend/service/systemd")):
        # The boot unit too: it rebuilds the workload firewall before containers start.
        for name in ("opstend.service", "opstend-agent.service", "opstend-vpn.service"):
            target = units / name
            if not (source / name).is_file() or not target.is_file():
                continue
            text = (source / name).read_text()
            if "serve --demo --config" in target.read_text():
                text = text.replace("serve --config", "serve --demo --config")
            if text != target.read_text():
                target.write_text(text)
                changed = True
    if changed:
        subprocess.run(["systemctl", "daemon-reload"], check=True)  # noqa: S607


def install_dropin(release: Path, units: Path = Path("/etc/systemd/system")) -> None:
    """Our drop-in of the distribution's `podman-restart.service` (`workloads.bootgate`),
    beside whatever else is there, and the unit that goes with it. Only reloaded, never
    restarted: stopping such a unit stops every container.
    """
    changed = False
    for source in sorted(release.glob("lib/python3*/site-packages/opstend/service/systemd")):
        for name in ("podman-restart.service.d/opstend.conf", "opstend-boot-containers.service"):
            if not (source / name).is_file():
                continue
            text, target = (source / name).read_text(), units / name
            if target.is_file() and target.read_text() == text:
                continue
            target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            target.write_text(text)
            target.chmod(0o644)
            changed = True
    if changed:
        subprocess.run(["systemctl", "daemon-reload"], check=True)  # noqa: S607


def install_scripts(release: Path, scripts: Path = Path("/etc/init.d")) -> None:
    """What the agent brings up to date when it starts, as the updater that switches to
    a release is the one of the release before: OpenRC's scripts, or with systemd the
    drop-in that release added.
    """
    if SYSTEMD.is_dir():
        install_dropin(release)
        return
    for source in sorted(release.glob("lib/python3*/site-packages/opstend/service/openrc")):
        for name in ("opstend", "opstend-agent"):
            target = scripts / name
            if not (source / name).is_file() or not target.is_file():
                continue
            text = (source / name).read_text()
            if "serve --demo --config" in target.read_text():
                text = text.replace("serve --config", "serve --demo --config")
            if text != target.read_text():
                _replace(target, text)


def _replace(target: Path, text: str) -> None:
    """Write beside it and rename: a cut-off write leaves the script as it was, never
    half a script. Mode and owner stay."""
    was = target.stat()
    part = target.with_name(f".{target.name}.new")
    try:
        part.write_text(text)
        os.chmod(part, was.st_mode & 0o7777)
        if os.geteuid() == 0:
            os.chown(part, was.st_uid, was.st_gid)
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def read_result(root: Path = Path("/opt/opstend")) -> dict[str, Any] | None:
    """How the last update on this machine went."""
    try:
        found = json.loads((root / RESULT).read_text())
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def lost_by_going_back(release: Path, version: str, run: Any = subprocess.run) -> list[list[str]]:
    """What the release in `release` stored that `version` will not keep, as it says
    itself (`opstend newer-settings`); empty where it cannot tell. Never raises: the way
    back is taken whatever this says."""
    try:
        done = run(
            [str(release / "bin" / "opstend"), "newer-settings", "--than", version, "--json"],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return [[str(n)[:200], str(c)[:40]] for n, c in json.loads(done.stdout)][:50]
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return []


def write_result(
    root: Path,
    version: str,
    ok: bool,
    message: str = "",
    jobs: list[str] | None = None,
    lost: list[list[str]] | None = None,
) -> None:
    """`jobs`: what still ran, so that OpsTend was not restarted (see `JobsStillRun`).
    `lost`: what the earlier version no longer keeps after going back to it."""
    record = {
        "version": version,
        "ok": ok,
        "message": message[:500],
        "at": datetime.now(UTC).isoformat(),
        **({"jobs": jobs[:20]} if jobs else {}),
        **({"lost": lost} if lost else {}),
    }
    path = root / RESULT
    part = path.with_suffix(".part")
    part.write_text(json.dumps(record))
    part.chmod(0o644)  # the unprivileged service reads it
    part.replace(path)


def announce(
    root: Path, version: str, seconds: float, at: datetime | None = None, grace: float = JOB_GRACE
) -> datetime:
    """Say that the service restarts into `version` in `seconds` (or at `at`, while it
    waits for jobs), at the latest `grace` seconds later. The service reads it
    (`announced`) and tells the web app, which shows it and reconnects by itself."""
    now = datetime.now(UTC)
    at = at or now + timedelta(seconds=seconds)
    record = {
        "version": version,
        "at": at.isoformat(),
        "latest": (at + timedelta(seconds=grace)).isoformat(),
        "checked": now.isoformat(),
    }
    path = root / ANNOUNCED
    part = path.with_suffix(".part")
    part.write_text(json.dumps(record))
    part.chmod(0o644)  # the unprivileged service reads it
    part.replace(path)
    return at


def announced(root: Path = Path("/opt/opstend"), stale: float = 120.0) -> dict[str, str] | None:
    """The restart announced on this machine, if one is under way: its version, when (ISO
    time) and when at the latest. One left behind by an update that stopped half-way is
    not: the update confirms it while it waits for jobs (`checked`)."""
    try:
        found = json.loads((root / ANNOUNCED).read_text())
        version, at = str(found["version"]), datetime.fromisoformat(found["at"])
        latest = datetime.fromisoformat(found.get("latest") or found["at"])
        checked = datetime.fromisoformat(found.get("checked") or found["at"])
        parse_version(version)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if at.tzinfo is None or latest.tzinfo is None or checked.tzinfo is None:
        return None
    if datetime.now(UTC) - max(at, checked) > timedelta(seconds=stale):
        return None
    return {"version": version, "at": at.isoformat(), "latest": latest.isoformat()}


def hold(path: Path, jobs: list[dict[str, str]]) -> None:
    """The service: the jobs running now that a restart would break (see `apply`)."""
    record = {"at": datetime.now(UTC).isoformat(), "jobs": jobs}
    part = path.with_suffix(".part")
    with contextlib.suppress(FileNotFoundError):
        part.unlink()
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(record, f)
    part.replace(path)


TITLE_CUT = 200  # characters of a job's title that are read back


def running_jobs(path: Path, fresh: float = HOLDS_FRESH) -> list[str]:
    """The titles of the jobs the service said run, if it said so just now. Read as root
    from a file the service writes: small, and nothing but titles is taken from it."""
    try:
        with path.open("rb") as f:
            found = json.loads(f.read(256 * 1024))
        at = datetime.fromisoformat(found["at"])
        jobs = [str(j["title"])[:TITLE_CUT] for j in found["jobs"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []
    if at.tzinfo is None or abs(datetime.now(UTC) - at) > timedelta(seconds=fresh):
        return []
    return jobs


def start_in_background(version: str, run: Any = subprocess.run) -> str:
    """Run the update on its own, apart from the service and the agent it restarts."""
    command = [COMMAND, "self-update", "--version", version]
    if SYSTEMD.is_dir():
        run(["systemctl", "reset-failed", f"{UNIT}.service"], check=False, capture_output=True)
        started = run(
            ["systemd-run", "--collect", "--quiet", f"--unit={UNIT}", *command],
            check=False,
            capture_output=True,
            text=True,
        )
        if started.returncode != 0:
            if "already" in started.stderr:
                return "an update is running already"
            raise UpdateError(f"could not start the update: {started.stderr.strip()[:300]}")
    else:
        with open("/var/log/opstend-self-update.log", "ab") as log:
            subprocess.Popen(
                command, start_new_session=True, stdin=subprocess.DEVNULL, stdout=log, stderr=log
            )
    return "update started"


def healthy(
    url: str, timeout: float = 90.0, cert: Path = Path("/etc/opstend/tls.crt"), version: str = ""
) -> bool:
    """Wait until the local web app answers (with `version`, if given), trusting
    exactly this node's certificates: its own and the one of the web authority.
    """
    import ssl

    from opstend import webtls

    own = cert
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # Read in every round: the new process may renew or fall back while we wait.
        verify: Any = True
        if own.exists():
            verify = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            verify.check_hostname = False
            verify.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
            for file in webtls.presented(own):
                with contextlib.suppress(OSError, ssl.SSLError):
                    verify.load_verify_locations(cafile=str(file))
        try:
            answer = httpx.get(url, verify=verify, timeout=3)
            if answer.status_code == 200 and (
                not version or answer.json().get("version") == version
            ):
                return True
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(2)
    return False


class SelfUpdater:
    def __init__(
        self,
        layout: Layout,
        current: str,
        client: httpx.Client | None = None,
        verify: Any = verify_signature,
    ) -> None:
        self.layout = layout
        self.current = current
        self.client = client or httpx.Client(timeout=60.0, follow_redirects=True)
        self.verify = verify
        self.wait: Callable[[float], None] = time.sleep
        self.clock: Callable[[], float] = time.monotonic
        self.announce_seconds: float = ANNOUNCE_SECONDS
        # The service's list of running jobs (`hold`); without it, nothing is waited for.
        self.holds: Path | None = None
        # The newest release of a later major version the last look came across.
        self.newer_major = ""

    def check(self, channel: str = "stable") -> Release | None:
        """The release to update to, or None where nothing newer is published. Raises
        where that cannot be told."""
        self.newer_major = ""
        rel = None
        for page in range(1, LIST_PAGES + 1):
            resp = self.client.get(
                f"https://api.github.com/repos/{REPO}/releases",
                params={"per_page": 100, "page": page},
            )
            if limited(resp):
                rel = self._newest_without_api(channel)
                break
            resp.raise_for_status()
            batch = resp.json()
            self._note_major(batch, channel)
            rel = pick_release(batch, channel)
            if rel or len(batch) < 100:
                break
        else:
            rel = self._newest_without_api(channel)
        return rel if rel and newer(rel.version, self.current) else None

    def _note_major(self, releases: list[dict[str, Any]], channel: str) -> None:
        found = pick_release(releases, channel, any_major=True)
        if found is not None:
            self._saw(found.version)

    def _saw(self, version: str) -> None:
        if parse_version(version)[0] > OWN_MAJOR and (
            not self.newer_major or newer(version, self.newer_major)
        ):
            self.newer_major = version

    def listed(self, since: str, channel: str = "stable") -> list[Release] | None:
        """Every release newer than `since`, with when it was published, newest first;
        None where GitHub's API refuses the question (too many from this address), whose
        other pages name no dates. At most `LIST_PAGES` pages of 100 are read."""
        found: list[Release] = []
        for page in range(1, LIST_PAGES + 1):
            resp = self.client.get(
                f"https://api.github.com/repos/{REPO}/releases",
                params={"per_page": 100, "page": page},
            )
            if limited(resp):
                return None
            resp.raise_for_status()
            batch = resp.json()
            self._note_major(batch, channel)
            older = False
            for entry in batch:
                rel = pick_release([entry], channel)
                if rel is None:
                    continue
                if newer(rel.version, since):
                    found.append(rel)
                else:
                    older = True
            if older or len(batch) < 100:
                break
        return found

    def _newest_without_api(self, channel: str) -> Release | None:
        """GitHub's API allows 60 questions an hour per address without an account -
        quickly used up where many machines share one. The release pages have no such
        limit: `releases/latest` points to the newest stable release, the Atom feed
        lists the last ones, newest first. Where those name a later major version, the
        repository's tags tell what there is of ours. The signature check stays the same.
        """
        if channel == "stable":
            resp = self.client.get(
                f"https://github.com/{REPO}/releases/latest", follow_redirects=False
            )
            tag = resp.headers.get("location", "").rpartition("/tag/")[2]
        else:
            resp = self.client.get(f"https://github.com/{REPO}/releases.atom")
            resp.raise_for_status()
            found = re.search(r'/releases/tag/(v[^"/<]+)"', resp.text)
            tag = found.group(1) if found else ""
        version = tag.lstrip("v")
        try:
            major = parse_version(version)[0]
        except ValueError:
            return self._newest_tag(channel)
        if major > OWN_MAJOR:
            self._saw(version)
            return self._newest_tag(channel)
        return self.published(version) or self._newest_tag(channel)

    def _newest_tag(self, channel: str) -> Release | None:
        """The newest published release of our major among the repository's tags. A tag
        alone is no release (still being built, withdrawn, a draft), so each is asked."""
        data = bytearray()
        with self.client.stream(
            "GET",
            f"https://github.com/{REPO}.git/info/refs",
            params={"service": "git-upload-pack"},
        ) as resp:
            resp.raise_for_status()
            for chunk in resp.iter_bytes():
                data += chunk
                if len(data) > MAX_REFS:
                    raise UpdateError("the list of the repository's tags is too long")
        own: list[str] = []
        for raw in re.findall(rb" refs/tags/v([0-9A-Za-z.+-]+)\n", bytes(data)):
            version = raw.decode()
            try:
                key = parse_version(version)
            except ValueError:
                continue
            if key[0] <= OWN_MAJOR and (channel != "stable" or key[3] == (1,)):
                own.append(version)
        if not own:
            raise UpdateError("could not look up the releases of this major version")
        ahead = sorted((v for v in own if newer(v, self.current)), key=parse_version, reverse=True)
        for version in ahead[:TAG_TRIES]:
            rel = self.published(version)
            if rel is not None:
                return rel
        if len(ahead) > TAG_TRIES:
            raise UpdateError("could not look up the releases: none of the newest tags has one")
        return None

    def published(self, version: str) -> Release | None:
        """The release of this version by its download addresses, if all files exist."""
        base = f"https://github.com/{REPO}/releases/download/v{version}"
        rel = Release(
            version,
            f"{base}/opstend-{version}-py3-none-any.whl",
            f"{base}/SHA256SUMS",
            f"{base}/SHA256SUMS.sigstore.json",
            "-" in version,
        )
        for url in (rel.sums_url, rel.sums_bundle_url, rel.wheel_url):
            resp = self.client.head(url)
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
        return rel

    def find(self, version: str) -> Release | None:
        """Exactly this release, if it is newer than what runs. Naming a version
        includes previews and later major versions.
        """
        parse_version(version)
        resp = self.client.get(f"https://api.github.com/repos/{REPO}/releases/tags/v{version}")
        if resp.status_code == 404:
            return None
        if limited(resp):
            rel = self.published(version)
        else:
            resp.raise_for_status()
            rel = pick_release([resp.json()], "preview", any_major=True)
        return rel if rel and self._wanted(rel.version) else None

    def _wanted(self, version: str) -> bool:
        """A newer version, or the same one onto OpsTend's current Python."""
        if newer(version, self.current):
            return True
        return version == self.current and should_move(runtime(self.layout.root))

    def _get(self, url: str, limit: int) -> bytes:
        """One file of a release. What may pass is tried again (`DOWNLOAD_PAUSES`); the
        failure names the address without its query, which may hold a key."""
        attempts = len(DOWNLOAD_PAUSES) + 1
        where = str(httpx.URL(url).copy_with(query=None, fragment=None))
        for pause in (*DOWNLOAD_PAUSES, None):
            try:
                with self.client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    data = bytearray()
                    for chunk in resp.iter_bytes():
                        data += chunk
                        if len(data) > limit:
                            raise UpdateError("download exceeds the size limit")
                return bytes(data)
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status == 404:
                    why = "HTTP 404; check that this version's release has the file"
                elif status not in PASSING and status < 500:
                    why = f"HTTP {status}; check this node's way to the address (proxy, firewall)"
                else:
                    why = (
                        f"HTTP {status} after {attempts} attempts; try the update again "
                        "in a few minutes"
                    )
                    if pause is not None:
                        self.wait(pause)
                        continue
                raise UpdateError(f"download of {where} failed: {why}") from exc
            except httpx.TransportError as exc:
                if pause is None:
                    raise UpdateError(
                        f"download of {where} failed: no answer after {attempts} attempts "
                        f"({type(exc).__name__}); check this node's network, DNS and proxy, "
                        "then try the update again"
                    ) from exc
                self.wait(pause)
        raise AssertionError("unreachable")

    def stage(self, rel: Release) -> Path:
        sums = self._get(rel.sums_url, 64 * 1024)
        self.verify(sums, self._get(rel.sums_bundle_url, 1024 * 1024))
        wheel = self._get(rel.wheel_url, MAX_WHEEL)
        if hashlib.sha256(wheel).hexdigest() != expected_hash(sums.decode(), rel.wheel_name):
            raise UpdateError("checksum mismatch; the download was altered or incomplete")
        _same_major(wheel, rel.version)
        work = self.layout.root / "downloads"
        work.mkdir(parents=True, exist_ok=True)
        path = work / rel.wheel_name
        path.write_bytes(wheel)
        dest = self.layout.releases / rel.version
        moving = dest.exists() and dest.resolve() == self.layout.current.resolve()
        if moving:
            # The same version onto another Python: beside the running one, which stays
            # for going back.
            dest = self.layout.releases / f"{rel.version}+python{PYTHON}"
        uv = str(self.layout.root / "bin" / "uv")
        env = {
            **os.environ,
            "UV_PYTHON_INSTALL_DIR": str(self.layout.root / "python"),
            "UV_CACHE_DIR": str(self.layout.root / "cache"),
        }
        # Every dependency at the version the release was tested with; a package that came
        # out an hour ago never reaches a node.
        pins = tested_versions(path, work / "locked", uv, env)
        self.build(uv, env, dest, path, pins, moving)
        # Keep the package: hosts added through this node get exactly this version.
        (dest / "wheel").mkdir(exist_ok=True)
        shutil.copy2(path, dest / "wheel" / rel.wheel_name)
        return dest

    def build(
        self,
        uv: str,
        env: dict[str, str],
        dest: Path,
        wheel: Path,
        pins: list[str],
        moving: bool = False,
    ) -> str:
        """The environment of a release at `dest`; returns the Python it runs on."""
        pythons = self.interpreters(uv, env)
        if moving and pythons[0] != PYTHON:
            raise UpdateError(
                f"Python {PYTHON} cannot be installed here; this node stays on "
                f"{runtime(self.layout.root)['version']}"
            )
        for python in pythons:
            try:
                self._environment(uv, env, python, dest, wheel, pins)
                return python
            except subprocess.CalledProcessError:
                if python == pythons[-1] or moving:
                    raise
                # E.g. a dependency that cannot be built for it here: the release runs on
                # the interpreter the node has now.
                print(f"could not install for Python {python}; using {pythons[-1]}")
        raise UpdateError("no Python to install the release with")

    def interpreters(self, uv: str, env: dict[str, str]) -> list[str]:
        """The Pythons to try for a new release, best first: OpsTend's own (`PYTHON`)
        where the node runs on one OpsTend brought, then the one it runs on now.
        """
        current = str(getattr(sys, "_base_executable", "") or sys.executable)
        if not brought(self.layout.root):
            # The distribution's Python, where no standalone build exists (32-bit x86).
            return [current]
        if not should_move(runtime(self.layout.root)):
            return [current]
        try:
            # Checked against the SHA-256 the installed uv knows for this build.
            subprocess.run(
                [uv, "python", "install", "-q", PYTHON], check=True, env=env, timeout=1800
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            print(f"Python {PYTHON} could not be installed ({exc}); staying on {current}")
            return [current]
        return [PYTHON, current]

    def _environment(
        self, uv: str, env: dict[str, str], python: str, dest: Path, wheel: Path, pins: list[str]
    ) -> None:
        if dest.exists():
            shutil.rmtree(dest)
        venv = [uv, "venv", "-q", "--python", python, str(dest)]
        if python == PYTHON:
            venv[2:2] = ["--managed-python"]
        subprocess.run(venv, check=True, env=env)
        armv7 = platform.machine().startswith("armv7")
        extra = (
            ["--extra-index-url", "https://www.piwheels.org/simple"]
            if armv7 and piwheels_builds_for(dest)
            else []
        )
        install = [uv, "pip", "install", "-q", *extra]
        with tempfile.TemporaryDirectory() as tools:
            target = {**env, "VIRTUAL_ENV": str(dest)}
            if armv7 and not extra:
                target["CC"] = arm_compiler(Path(tools))
            try:
                subprocess.run([*install, *pins, f"{wheel}[signing]"], check=True, env=target)
            except subprocess.CalledProcessError:
                # piwheels builds for armv7 can lag behind: there, versions at least two
                # weeks old.
                if not (extra and pins):
                    raise
                subprocess.run(
                    [*install, "--exclude-newer", two_weeks_ago(), f"{wheel}[signing]"],
                    check=True,
                    env=target,
                )

    def _let_jobs_finish(self, version: str, at: datetime) -> None:
        """Wait while the service runs jobs that a restart would break, up to `JOB_GRACE`;
        the announcement stays up and says until when at the latest. Raises
        `JobsStillRun` when one runs even then: nothing was switched yet."""
        if self.holds is None:
            return
        start = self.clock()
        while jobs := running_jobs(self.holds):
            if self.clock() - start >= JOB_GRACE:
                raise JobsStillRun(version, jobs)
            announce(self.layout.root, version, 0, at=at)  # still waiting
            self.wait(JOB_POLL)

    def apply(self, rel: Release, health_url: str) -> str:
        """Install, switch, restart and confirm. Returns the active version afterwards."""
        os.umask(0o022)  # the unprivileged service must be able to read the release
        installed = self.layout.root == Path("/opt/opstend")
        healthy_now = False
        lost: list[list[str]] = []
        try:
            dest = self.stage(rel)
            # Installed and ready: say so, let running jobs finish, then restart.
            at = announce(self.layout.root, rel.version, self.announce_seconds)
            self.wait(self.announce_seconds)
            self._let_jobs_finish(rel.version, at)
            previous = self.layout.switch(dest.name)
            if installed:
                install_units(dest)
            restart_service()
            if not healthy(health_url, version=rel.version):
                if previous:
                    lost = lost_by_going_back(dest, previous)
                    self.layout.switch(previous)
                    if installed:
                        install_units(self.layout.releases / previous)
                    restart_service()
                raise UpdateError(f"{rel.version} did not become healthy; returned to {previous}")
            # The announcement stays, confirmed, until the agent has restarted too: the new
            # service starts no job meanwhile that the agent's restart would cut off.
            announce(self.layout.root, rel.version, 0, at=at)
            healthy_now = True
        except Exception as exc:
            jobs = exc.jobs if isinstance(exc, JobsStillRun) else None
            write_result(self.layout.root, rel.version, False, str(exc), jobs, lost)
            raise
        finally:
            if not healthy_now:
                (self.layout.root / ANNOUNCED).unlink(missing_ok=True)
        try:
            write_result(self.layout.root, rel.version, True)
            self.layout.prune()
            if installed:
                with contextlib.suppress(OSError):  # the update itself is done
                    self.layout.link_command()
            # Last: it may end whatever started this update (then the announcement goes
            # stale by itself, see `announced`).
            restart_service("opstend-agent")
        finally:
            (self.layout.root / ANNOUNCED).unlink(missing_ok=True)
        return rel.version
