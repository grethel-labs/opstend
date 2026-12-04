"""OpsTend updates itself.

The release pipeline publishes the wheel, `SHA256SUMS` and a Sigstore bundle for
`SHA256SUMS`, signed keylessly by the release workflow of grethel-labs/opstend.
`opstend self-update` (run as root through the agent):

1. finds the newest release for the channel,
2. verifies the Sigstore signature of SHA256SUMS against the release workflow
   identity (fails closed), then the wheel's SHA-256,
3. installs the wheel into a fresh environment `releases/<version>`,
4. switches the `current` link atomically and restarts the service,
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
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

REPO = "grethel-labs/opstend"
IDENTITY = f"https://github.com/{REPO}/.github/workflows/release.yml@refs/heads/main"
ISSUER = "https://token.actions.githubusercontent.com"
MAX_WHEEL = 64 * 1024 * 1024
COMMAND = "/opt/opstend/current/bin/opstend"
RESULT = "update-result.json"
UNIT = "opstend-self-update"
SYSTEMD = Path("/run/systemd/system")


class UpdateError(RuntimeError):
    pass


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


@dataclass
class Release:
    version: str
    wheel_url: str
    sums_url: str
    sums_bundle_url: str
    prerelease: bool

    @property
    def wheel_name(self) -> str:
        return f"opstend-{self.version}-py3-none-any.whl"


def limited(resp: httpx.Response) -> bool:
    """GitHub's API refused because too many questions came from this address."""
    return resp.status_code == 429 or (
        resp.status_code == 403
        and (resp.headers.get("x-ratelimit-remaining") == "0" or "rate limit" in resp.text.lower())
    )


def pick_release(releases: list[dict[str, Any]], channel: str = "stable") -> Release | None:
    best: Release | None = None
    for rel in releases:
        if rel.get("draft") or (rel.get("prerelease") and channel == "stable"):
            continue
        version = str(rel.get("tag_name", "")).lstrip("v")
        try:
            parse_version(version)
        except ValueError:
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


def read_result(root: Path = Path("/opt/opstend")) -> dict[str, Any] | None:
    """How the last update on this machine went."""
    try:
        found = json.loads((root / RESULT).read_text())
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def write_result(root: Path, version: str, ok: bool, message: str = "") -> None:
    record = {
        "version": version,
        "ok": ok,
        "message": message[:500],
        "at": datetime.now(UTC).isoformat(),
    }
    path = root / RESULT
    part = path.with_suffix(".part")
    part.write_text(json.dumps(record))
    part.chmod(0o644)  # the unprivileged service reads it
    part.replace(path)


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
    exactly this node's certificate.
    """
    verify: Any = True
    if cert.exists():
        import ssl

        ctx = ssl.create_default_context(cafile=str(cert))
        ctx.check_hostname = False
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        verify = ctx
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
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

    def check(self, channel: str = "stable") -> Release | None:
        resp = self.client.get(
            f"https://api.github.com/repos/{REPO}/releases", params={"per_page": 20}
        )
        if limited(resp):
            rel = self._newest_without_api(channel)
        else:
            resp.raise_for_status()
            rel = pick_release(resp.json(), channel)
        return rel if rel and newer(rel.version, self.current) else None

    def _newest_without_api(self, channel: str) -> Release | None:
        """GitHub's API allows 60 questions an hour per address without an account -
        quickly used up where many machines share one. The release pages have no such
        limit: `releases/latest` points to the newest stable release, the Atom feed
        lists all of them, newest first. The signature check stays the same.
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
            parse_version(version)
        except ValueError:
            return None
        return self._published(version)

    def _published(self, version: str) -> Release | None:
        """The release of this version by its download addresses, if they exist."""
        base = f"https://github.com/{REPO}/releases/download/v{version}"
        rel = Release(
            version,
            f"{base}/opstend-{version}-py3-none-any.whl",
            f"{base}/SHA256SUMS",
            f"{base}/SHA256SUMS.sigstore.json",
            "-" in version,
        )
        resp = self.client.head(rel.sums_url)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return rel

    def find(self, version: str) -> Release | None:
        """Exactly this release, if it is newer than what runs. Naming a version
        includes previews.
        """
        parse_version(version)
        resp = self.client.get(f"https://api.github.com/repos/{REPO}/releases/tags/v{version}")
        if resp.status_code == 404:
            return None
        if limited(resp):
            rel = self._published(version)
            return rel if rel and newer(rel.version, self.current) else None
        resp.raise_for_status()
        rel = pick_release([resp.json()], "preview")
        return rel if rel and newer(rel.version, self.current) else None

    def _get(self, url: str, limit: int) -> bytes:
        with self.client.stream("GET", url) as resp:
            resp.raise_for_status()
            data = bytearray()
            for chunk in resp.iter_bytes():
                data += chunk
                if len(data) > limit:
                    raise UpdateError("download exceeds the size limit")
        return bytes(data)

    def stage(self, rel: Release) -> Path:
        sums = self._get(rel.sums_url, 64 * 1024)
        self.verify(sums, self._get(rel.sums_bundle_url, 1024 * 1024))
        wheel = self._get(rel.wheel_url, MAX_WHEEL)
        if hashlib.sha256(wheel).hexdigest() != expected_hash(sums.decode(), rel.wheel_name):
            raise UpdateError("checksum mismatch; the download was altered or incomplete")
        work = self.layout.root / "downloads"
        work.mkdir(parents=True, exist_ok=True)
        path = work / rel.wheel_name
        path.write_bytes(wheel)
        dest = self.layout.releases / rel.version
        if dest.exists():
            shutil.rmtree(dest)
        uv = str(self.layout.root / "bin" / "uv")
        env = {
            **os.environ,
            "UV_PYTHON_INSTALL_DIR": str(self.layout.root / "python"),
            "UV_CACHE_DIR": str(self.layout.root / "cache"),
        }
        # The same interpreter as now: on some architectures none can be downloaded.
        python = str(getattr(sys, "_base_executable", "") or "3.13")
        subprocess.run([uv, "venv", "-q", "--python", python, str(dest)], check=True, env=env)
        extra = (
            ["--extra-index-url", "https://www.piwheels.org/simple"]
            if platform.machine().startswith("armv7")
            else []
        )
        # Every dependency at the version the release was tested with; a package that came
        # out an hour ago never reaches a node.
        pins = tested_versions(path, work / "locked", uv, env)
        target = {**env, "VIRTUAL_ENV": str(dest)}
        install = [uv, "pip", "install", "-q", *extra]
        try:
            subprocess.run([*install, *pins, f"{path}[signing]"], check=True, env=target)
        except subprocess.CalledProcessError:
            # piwheels builds for armv7 can lag behind: there, versions at least two weeks old.
            if not (extra and pins):
                raise
            subprocess.run(
                [*install, "--exclude-newer", two_weeks_ago(), f"{path}[signing]"],
                check=True,
                env=target,
            )
        # Keep the package: hosts added through this node get exactly this version.
        (dest / "wheel").mkdir(exist_ok=True)
        shutil.copy2(path, dest / "wheel" / rel.wheel_name)
        return dest

    def apply(self, rel: Release, health_url: str) -> str:
        """Install, switch, restart and confirm. Returns the active version afterwards."""
        os.umask(0o022)  # the unprivileged service must be able to read the release
        installed = self.layout.root == Path("/opt/opstend")
        try:
            dest = self.stage(rel)
            previous = self.layout.switch(rel.version)
            if installed:
                install_units(dest)
            restart_service()
            if not healthy(health_url, version=rel.version):
                if previous:
                    self.layout.switch(previous)
                    if installed:
                        install_units(self.layout.releases / previous)
                    restart_service()
                raise UpdateError(f"{rel.version} did not become healthy; returned to {previous}")
        except Exception as exc:
            write_result(self.layout.root, rel.version, False, str(exc))
            raise
        write_result(self.layout.root, rel.version, True)
        self.layout.prune()
        if installed:
            with contextlib.suppress(OSError):  # the update itself is done
                self.layout.link_command()
        # Last: it may end whatever started this update.
        restart_service("opstend-agent")
        return rel.version
