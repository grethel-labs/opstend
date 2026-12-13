"""Copies of application backups outside the fleet, made with restic.

This half runs as root on a node that keeps a backup (`opstend offsite`, through the
agent). restic encrypts everything before it leaves the machine and sends only what is
new. A request arrives as JSON on standard input, secrets included, so that they never
appear on a command line; the answer is JSON on standard output.

Every value that reaches restic or ssh is checked against a strict pattern first. A
repository is an S3 bucket or a directory reached over SFTP with a pinned host key.

On a fresh machine the same command finds OpsTend's own copies there and brings one
back (`states`, `state-fetch`): what comes back is untrusted, so its size is bounded
and only a file with the name of a copy is read.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from opstend.disaster import archive
from opstend.workloads import hostprep, transfer

OPERATIONS = (
    "check", "push", "list", "fetch", "forget", "state", "states", "state-fetch", "verify"
)  # fmt: skip
HOST_TAG = "opstend"  # restic's "host": the same everywhere, so any node continues
AGENT = "agent.sock"
RECORD = "opstend-backup.json"  # the backup's record, travelling with its files
STATE_TAG = "opstend-state"  # OpsTend's own encrypted state, next to the applications
VERIFIED = "opstend-verified"  # on the newest copy that was read back and checked; pruning keeps it
STATE_KEEP = 7
STATE_NAME = re.compile(r"opstend-state-\d{8}T\d{6}Z\.opr")
STATES_SHOWN = 20  # the newest ones; OpsTend keeps STATE_KEEP
CONFIG = "/etc/opstend/opstend.yaml"
TIMEOUT = 6 * 3600
LOCK_WAIT = "30m"

_HOSTNAME = re.compile(r"[A-Za-z0-9]([A-Za-z0-9-]{0,62}[A-Za-z0-9])?(\.[A-Za-z0-9-]{1,63})*")
_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
_PREFIX = re.compile(r"[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*")
_REGION = re.compile(r"[a-z0-9-]{1,40}")
_USER = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
_PATH = re.compile(r"/?[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*")
_HOSTKEY = re.compile(
    r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)) [A-Za-z0-9+/=]{20,1200}"
)
_SNAPSHOT = re.compile(r"[0-9a-f]{8,64}")
_FULL = re.compile(r"[0-9a-f]{64}")  # a restore names the copy exactly, never by a prefix
_SHA256 = re.compile(r"[0-9a-f]{64}")


class OffsiteError(RuntimeError):
    """`kind` names a refusal the caller explains in its own words: "password" (the
    repository password is wrong), "missing" (no repository there), "large" (the copy is
    larger than the caller takes), "gone" (no such copy of the state)."""

    def __init__(self, message: str, kind: str = "") -> None:
        super().__init__(message)
        self.kind = kind


def _last_lines(text: str) -> str:
    return " ".join(text.strip().splitlines()[-3:])[:600]


def _need(pattern: re.Pattern[str], value: Any, what: str) -> str:
    text = str(value or "")
    if not pattern.fullmatch(text) or ".." in text:
        raise OffsiteError(f"{what} is not usable: {text[:80]!r}")
    return text


def _host(value: Any) -> str:
    text = str(value or "")
    if len(text) > 253 or not (_HOSTNAME.fullmatch(text) or re.fullmatch(r"[0-9a-fA-F:.]+", text)):
        raise OffsiteError(f"the server name is not usable: {text[:80]!r}")
    return text


def _port(value: Any, default: int) -> int:
    port = int(value or default)
    if not 0 < port < 65536:
        raise OffsiteError("the port is not usable")
    return port


def repository(
    target: dict[str, Any], secrets: dict[str, str], private: Path
) -> tuple[str, dict[str, str], list[str]]:
    """The repository restic is given, its environment and extra options. For SFTP the
    pinned host key goes into `private`, and ssh takes its login key from the agent
    listening there (see `login_agent`): the key itself is never written anywhere.
    """
    env = {"RESTIC_PASSWORD": str(secrets.get("password", ""))}
    if not env["RESTIC_PASSWORD"]:
        raise OffsiteError("the repository password is missing")
    kind = target.get("kind")
    if kind == "s3":
        url = urlsplit(str(target.get("endpoint", "")))
        if url.scheme not in ("https", "http") or url.path.strip("/") or url.query or url.username:
            raise OffsiteError("the S3 address must look like https://server[:port]")
        netloc = _host(url.hostname) + (f":{_port(url.port, 443)}" if url.port else "")
        bucket = _need(_BUCKET, target.get("bucket"), "the bucket name")
        prefix = str(target.get("prefix") or "").strip("/")
        if prefix:
            prefix = "/" + _need(_PREFIX, prefix, "the folder")
        if region := str(target.get("region") or ""):
            env["AWS_DEFAULT_REGION"] = _need(_REGION, region, "the region")
        env["AWS_ACCESS_KEY_ID"] = str(secrets.get("access_key", ""))
        env["AWS_SECRET_ACCESS_KEY"] = str(secrets.get("secret_key", ""))
        return f"s3:{url.scheme}://{netloc}/{bucket}{prefix}", env, []
    if kind == "sftp":
        host, port = _host(target.get("host")), _port(target.get("port"), 22)
        user = _need(_USER, target.get("user"), "the user name")
        path = _need(_PATH, str(target.get("path") or "").rstrip("/"), "the folder")
        hostkey = _need(_HOSTKEY, target.get("host_key"), "the server's host key")
        known = private / "known_hosts"
        named = host if port == 22 else f"[{host}]:{port}"
        known.write_text(f"{named} {hostkey}\n")
        arguments = (
            f"-o IdentityAgent={private / AGENT} -o IdentityFile=none "
            f"-o UserKnownHostsFile={known} -o StrictHostKeyChecking=yes "
            "-o BatchMode=yes -o ConnectTimeout=20"
        )
        address = f"[{host}]" if ":" in host else host
        slash = "/" if path.startswith("/") else ""
        return (
            f"sftp://{user}@{address}:{port}/{slash}{path.lstrip('/')}",
            env,
            ["-o", f"sftp.args={arguments}"],
        )
    raise OffsiteError("a repository is S3 or SFTP")


@contextlib.contextmanager
def login_agent(
    private: Path, key: str, start: Callable[..., Any] = subprocess.Popen
) -> Iterator[None]:
    """An ssh-agent of its own that holds the login key in memory for one operation.
    The key reaches it on standard input.
    """
    socket = private / AGENT
    agent = start(
        ["ssh-agent", "-D", "-a", str(socket)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            if socket.exists():
                break
            time.sleep(0.05)
        added = subprocess.run(
            ["ssh-add", "-t", str(TIMEOUT), "-"],  # noqa: S607
            input=key.strip() + "\n",
            env={"SSH_AUTH_SOCK": str(socket), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if added.returncode != 0:
            raise OffsiteError(
                "the SSH key could not be read; it must be a private key without a passphrase"
            )
        yield
    finally:
        agent.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            agent.wait(10)


def ensure_restic() -> None:
    if shutil.which("restic"):
        return
    for tool, argv in hostprep.INSTALL:
        if shutil.which(tool):
            if tool == "apt-get":
                hostprep._run(["apt-get", "update", "-q"])
            hostprep._run([*argv, "restic"])
            return
    raise OffsiteError("restic is not installed, and no known package manager can add it")


class Restic:
    def __init__(
        self,
        repo: str,
        env: dict[str, str],
        options: list[str],
        run: Callable[..., Any] = subprocess.run,
    ) -> None:
        # Several copies can run at once, and thinning out locks the whole repository:
        # wait for it instead of failing.
        self.base = ["restic", "--repo", repo, "--retry-lock", LOCK_WAIT, *options]
        self.env = {
            "PATH": os.environ.get("PATH", "/usr/sbin:/usr/bin:/sbin:/bin"),
            "HOME": "/root",
            "LC_ALL": "C",
            **env,
        }
        self.run = run

    def __call__(self, *args: str, check: bool = True) -> Any:
        done = self.run(
            [*self.base, *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )
        if check and done.returncode != 0:
            # restic names the cause in its last lines; it never prints the password.
            raise OffsiteError(_last_lines(done.stderr))
        return done

    def open(self) -> None:
        """A repository that is there and opens with this password. Never creates one."""
        found = self("cat", "config", check=False)
        if found.returncode == 0:
            return
        # Exit codes since restic 0.17: 10 no repository, 12 wrong password.
        if found.returncode == 12 or "wrong password" in found.stderr:
            raise OffsiteError("the repository password is wrong", kind="password")
        if found.returncode == 10 or "does not exist" in found.stderr:
            raise OffsiteError(
                f"there is no repository here: {_last_lines(found.stderr)}", kind="missing"
            )
        raise OffsiteError(_last_lines(found.stderr))

    def open_or_create(self) -> bool:
        """Whether the repository had to be created. Any other trouble is reported."""
        found = self("cat", "config", check=False)
        if found.returncode == 0:
            return False
        # Exit code 10: there is no repository here yet.
        if found.returncode == 10 or "does not exist" in found.stderr:
            self("init")
            return True
        raise OffsiteError(_last_lines(found.stderr))

    def snapshots(self, *tags: str) -> list[dict[str, Any]]:
        args = ["snapshots", "--json", "--host", HOST_TAG]
        if tags:
            args += ["--tag", ",".join(tags)]
        found = json.loads(self(*args).stdout or "[]")
        out = []
        for item in found or []:
            marks = dict(t.split("=", 1) for t in item.get("tags") or [] if "=" in t)
            if "app" in marks and "backup" in marks:
                out.append(
                    {
                        "snapshot": item["id"],
                        "time": item["time"],
                        "workload": marks["app"],
                        "backup": marks["backup"],
                        # The folder it was taken of: the backup's own one, or the working
                        # copy of the application's backups (see `backup_store`).
                        "path": (item.get("paths") or [""])[0],
                        "verified": VERIFIED in (item.get("tags") or []),
                    }
                )
        return out


def _full_id(restic: Restic, given: str) -> str:
    """The whole name of a snapshot restic confirmed (older versions print a short one)."""
    if _FULL.fullmatch(given):
        return given
    _need(_SNAPSHOT, given, "the copy")
    found = json.loads(restic("snapshots", "--json", given).stdout or "[]")
    if len(found) != 1 or not _FULL.fullmatch(str(found[0].get("id", ""))):
        raise OffsiteError("restic did not confirm the copy")
    return str(found[0]["id"])


def push(restic: Restic, request: dict[str, Any]) -> dict[str, Any]:
    workload, backup = str(request.get("workload")), str(request.get("backup"))
    found = transfer.backup_source(workload, backup)
    if found is None:
        raise OffsiteError("this backup is not on this machine")
    directory = Path(found)
    # The working copy is the same folder every time, so restic reads only what changed.
    working = directory.name == transfer.MIRROR
    record = directory / RECORD
    record.write_text(json.dumps(request.get("record") or {}))
    record.chmod(0o600)
    record_sha256 = hashlib.sha256(record.read_bytes()).hexdigest()
    try:
        restic.open_or_create()
        # Removes only locks that no running restic holds any more (a node that died).
        restic("unlock", check=False)
        tags = f"opstend,app={workload},backup={backup}"
        done = restic("backup", "--json", "--host", HOST_TAG, "--tag", tags, str(directory))
    finally:
        if working:  # the record belongs to this copy, not to the next backup
            record.unlink(missing_ok=True)
    summary: dict[str, Any] = {}
    for line in done.stdout.splitlines():
        if line.startswith("{") and '"summary"' in line:
            summary = json.loads(line)
    if not summary.get("snapshot_id"):
        raise OffsiteError("restic did not confirm the copy")
    return {
        "snapshot": _full_id(restic, summary["snapshot_id"]),
        "record_sha256": record_sha256,
        "added_bytes": int(summary.get("data_added", 0)),
        "total_bytes": int(summary.get("total_bytes_processed", 0)),
    }


def _chosen(restic: Restic, request: dict[str, Any]) -> dict[str, Any]:
    """The one copy a restore is about: the snapshot named exactly (never by a prefix),
    and it must be the application and backup the caller expects. A copy that was marked
    verified got a new name when it was marked; if the caller still holds the old one, the
    copy is found by the application and backup it was made of, which must be unique."""
    snapshot = _need(_FULL, request.get("snapshot"), "the copy")
    expect = dict(request.get("expect") or {})
    everything = restic.snapshots()
    found = [s for s in everything if s["snapshot"] == snapshot]
    if not found and expect.get("workload") and expect.get("backup"):
        found = [
            s
            for s in everything
            if s["workload"] == expect["workload"] and s["backup"] == expect["backup"]
        ]
    if len(found) != 1:
        raise OffsiteError("there is no such copy", kind="gone")
    item = found[0]
    for field in ("workload", "backup"):
        if expect.get(field) and expect[field] != item[field]:
            raise OffsiteError(f"this copy is of another {field} than expected", kind="mismatch")
    return item


def fetch(restic: Restic, request: dict[str, Any]) -> dict[str, Any]:
    """Bring a copy back into this machine's backup folder; returns its record. With
    `as`, the copy becomes the backup of that id, beside the one it was made of. The copy
    is named exactly and checked against what the caller expects of it (see `_chosen`).
    """
    item = _chosen(restic, request)
    expect = dict(request.get("expect") or {})
    stored_as = str(request.get("as") or item["backup"])
    directory = Path(transfer.backup_directory(item["workload"], stored_as))
    original = transfer.backup_directory(item["workload"], item["backup"])
    if directory.exists():
        raise OffsiteError("this backup is on this machine already")
    os.makedirs(transfer.BACKUP_ROOT, mode=0o700, exist_ok=True)
    os.chmod(transfer.BACKUP_ROOT, 0o700)
    directory.mkdir(parents=True, mode=0o700)
    try:
        taken = str(item.get("path") or "")
        if not taken.startswith(transfer.BACKUP_ROOT + "/") or ".." in taken:
            taken = original  # copies of version 1.0 name the backup's own folder
        source = f"{item['snapshot']}:{taken}"
        restic("restore", source, "--target", str(directory))
        text = (directory / RECORD).read_bytes()
        if (
            expect.get("record_sha256")
            and hashlib.sha256(text).hexdigest() != expect["record_sha256"]
        ):
            raise OffsiteError(
                "the record of this copy is not the one that was saved", kind="mismatch"
            )
        record = json.loads(text)
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return {**item, "record": record, "stored_as": stored_as}


def forget(restic: Restic, request: dict[str, Any]) -> dict[str, Any]:
    """Thin out the copies of one application: so many days, weeks and months."""
    workload = str(request.get("workload"))
    transfer.backup_directory(workload, "0" * 12)  # checks the name
    keep = request.get("keep") or {}
    # The newest copy that was read back and checked stays however old it gets.
    rules: list[str] = ["--keep-last", "2", "--keep-tag", VERIFIED]
    for name in ("daily", "weekly", "monthly"):
        count = int(keep.get(name, 0))
        if not 0 <= count <= 1000:
            raise OffsiteError("the retention is not usable")
        if count:
            rules += [f"--keep-{name}", str(count)]
    restic(
        "forget", "--host", HOST_TAG, "--tag", f"app={workload}", "--group-by", "host",
        *rules, "--prune",
    )  # fmt: skip
    return {"kept": restic.snapshots(f"app={workload}")}


def push_state(restic: Restic, request: dict[str, Any]) -> dict[str, Any]:
    """OpsTend's own newest copy, already encrypted for the recovery code, next to the
    copies of the applications: when the whole site is lost, both are outside."""
    from opstend.config import Config

    name = str(request.get("name"))
    if not STATE_NAME.fullmatch(name):
        raise OffsiteError("not a copy of OpsTend's state")
    path = Path(Config.load(CONFIG).data_dir) / "recovery" / name
    if not path.is_file():
        raise OffsiteError("this copy is not on this machine")
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    restic.open_or_create()
    restic("unlock", check=False)
    done = restic(
        "backup", "--json", "--host", HOST_TAG, "--tag", f"opstend,{STATE_TAG}", str(path)
    )
    summary: dict[str, Any] = {}
    for line in done.stdout.splitlines():
        if line.startswith("{") and '"summary"' in line:
            summary = json.loads(line)
    if not summary.get("snapshot_id"):
        raise OffsiteError("restic did not confirm the copy")
    restic(
        "forget", "--host", HOST_TAG, "--tag", STATE_TAG, "--group-by", "host",
        "--keep-last", str(STATE_KEEP), "--keep-tag", VERIFIED, "--prune",
    )  # fmt: skip
    return {
        "snapshot": _full_id(restic, summary["snapshot_id"]),
        "name": name,
        "sha256": sha256,
        "bytes": path.stat().st_size,
    }


def _when(item: dict[str, Any]) -> datetime:
    try:
        return datetime.fromisoformat(str(item.get("time"))).astimezone(UTC)
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)


def _state_file(restic: Restic, snapshot: str) -> dict[str, Any] | None:
    """The one copy of the state in a snapshot: its name, path and size."""
    found = []
    for line in restic("ls", "--json", snapshot).stdout.splitlines():
        try:
            node = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(node, dict)
            and node.get("type") == "file"
            and STATE_NAME.fullmatch(str(node.get("name", "")))
        ):
            found.append(node)
    if len(found) != 1:
        return None
    path = PurePosixPath(str(found[0].get("path", "")))
    if not path.is_absolute() or ".." in path.parts or path.name != found[0]["name"]:
        return None
    return {"name": path.name, "path": str(path), "bytes": int(found[0].get("size") or 0)}


def list_states(restic: Restic) -> dict[str, Any]:
    """OpsTend's own copies in this repository, newest first."""
    restic.open()
    listed = restic("snapshots", "--json", "--host", HOST_TAG, "--tag", STATE_TAG).stdout
    items = [i for i in json.loads(listed or "[]") or [] if isinstance(i, dict)]
    items.sort(key=_when, reverse=True)
    out = []
    for item in items[:STATES_SHOWN]:
        snapshot = _need(_SNAPSHOT, item.get("id"), "the copy")
        found = _state_file(restic, snapshot)
        if found is not None:
            out.append(
                {
                    "snapshot": snapshot,
                    "time": _when(item).isoformat(),
                    "name": found["name"],
                    "bytes": found["bytes"],
                    "verified": VERIFIED in (item.get("tags") or []),
                }
            )
    return {"copies": out}


DELIVERED = "outside-copy.opr"  # in the join staging folder, for the service to read
CHUNK = 1024 * 1024


def _too_large(limit: int) -> OffsiteError:
    return OffsiteError(f"the copy is larger than {limit} bytes", kind="large")


def _staging_folder() -> int:
    """The join staging folder in OpsTend's data directory, opened without following a
    link, and the service's (the owner of the data directory). The service may have made
    it already; root never writes through a name the service could have replaced."""
    from opstend.config import Config
    from opstend.setup import STAGING

    data = os.open(Config.load(CONFIG).data_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        owner = os.fstat(data)
        with contextlib.suppress(FileExistsError):
            os.mkdir(STAGING, 0o700, dir_fd=data)
        folder = os.open(STAGING, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=data)
    finally:
        os.close(data)
    os.fchown(folder, owner.st_uid, owner.st_gid)
    os.fchmod(folder, 0o700)
    return folder


def _deliver(source: Any, limit: int) -> int:
    """Copy the restored file into the staging folder, readable by the service only."""
    folder = _staging_folder()
    try:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(DELIVERED, dir_fd=folder)  # never follows a link
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(DELIVERED, flags, 0o600, dir_fd=folder)
        owner = os.fstat(folder)
        os.fchown(fd, owner.st_uid, owner.st_gid)
        written = 0
        with os.fdopen(fd, "wb") as out:
            while chunk := source.read(CHUNK):
                written += len(chunk)
                if written > limit:
                    break
                out.write(chunk)
        if written > limit:
            os.unlink(DELIVERED, dir_fd=folder)
            raise _too_large(limit)
        return written
    finally:
        os.close(folder)


def fetch_state(restic: Restic, request: dict[str, Any], folder: Path) -> dict[str, Any]:
    """Bring one copy of OpsTend's state back. It is checked the way `opstend recovery
    restore` checks a file before it is opened, and bounded in size. With `deliver` it
    goes into the join staging folder for the service (`DELIVERED`); otherwise it is
    base64 in the answer (the command line, which runs as root itself)."""
    # The copy is named exactly, as `states` listed it, never by a prefix.
    snapshot = _need(_FULL, request.get("snapshot"), "the copy")
    expect = dict(request.get("expect") or {})
    limit = min(int(request.get("limit") or archive.MAX_ARCHIVE), archive.MAX_ARCHIVE)
    restic.open()
    listed = restic("snapshots", "--json", "--host", HOST_TAG, "--tag", STATE_TAG).stdout
    ids = [str(i.get("id", "")) for i in json.loads(listed or "[]") or [] if isinstance(i, dict)]
    if snapshot not in ids:
        raise OffsiteError("there is no such copy of OpsTend's state", kind="gone")
    found = _state_file(restic, snapshot)
    if found is None:
        raise OffsiteError("this snapshot holds no copy of OpsTend's state", kind="gone")
    if expect.get("name") and expect["name"] != found["name"]:
        raise OffsiteError("this is not the copy that was expected", kind="mismatch")
    if found["bytes"] > limit:
        raise _too_large(limit)
    target = folder / "copy"
    target.mkdir(mode=0o700)
    restic("restore", snapshot, "--target", str(target), "--include", found["path"])
    relative = found["path"].lstrip("/")
    restored = target / relative
    # Only the file restic wrote below the private folder; never through a link.
    if os.path.realpath(restored) != os.path.join(os.path.realpath(target), relative):
        raise OffsiteError("the copy came back in an unexpected place")
    fd = os.open(restored, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        try:
            archive.facts(handle.read(64 * 1024))  # its first line says what it is
        except archive.ArchiveError as exc:
            raise OffsiteError(str(exc)) from exc
        handle.seek(0)
        if expect.get("sha256") and _digest(handle) != expect["sha256"]:
            raise OffsiteError("this is not the copy that was saved", kind="mismatch")
        handle.seek(0)
        answer: dict[str, Any] = {"snapshot": snapshot, "name": found["name"]}
        if request.get("deliver"):
            return {**answer, "bytes": _deliver(handle, limit), "delivered": DELIVERED}
        blob = handle.read(limit + 1)
    if len(blob) > limit:
        raise _too_large(limit)
    return {**answer, "bytes": len(blob), "copy": base64.b64encode(blob).decode()}


def _digest(handle: Any) -> str:
    whole = hashlib.sha256()
    while chunk := handle.read(CHUNK):
        whole.update(chunk)
    return whole.hexdigest()


def _restored_file(folder: Path, relative: str) -> Path:
    """The one file restic wrote below the private folder; never through a link."""
    path = folder / relative.lstrip("/")
    if os.path.realpath(path) != os.path.join(os.path.realpath(folder), relative.lstrip("/")):
        raise OffsiteError("the copy came back in an unexpected place", kind="corrupt")
    if not path.is_file() or path.is_symlink():
        raise OffsiteError("the copy came back without the file that was asked for", kind="corrupt")
    return path


def _mark_verified(restic: Restic, snapshot: str, group: str) -> str:
    """Mark the copy verified and take the mark off the older ones of its group, so that
    pruning keeps exactly one. restic gives a re-tagged snapshot a new name; it is returned."""
    items = json.loads(restic("snapshots", "--json", "--host", HOST_TAG, "--tag", group).stdout)
    current = next((i for i in items if i.get("id") == snapshot), None)
    new = snapshot
    if current is not None and VERIFIED not in (current.get("tags") or []):
        done = restic("tag", "--json", "--add", VERIFIED, snapshot)
        for line in done.stdout.splitlines():
            if line.startswith("{") and '"new_snapshot_id"' in line:
                new = str(json.loads(line)["new_snapshot_id"])
    older = [
        str(i["id"]) for i in items if i.get("id") != snapshot and VERIFIED in (i.get("tags") or [])
    ]
    if older:
        restic("tag", "--remove", VERIFIED, *older)
    return _need(_FULL, new, "the copy")


def verify(restic: Restic, request: dict[str, Any], folder: Path) -> dict[str, Any]:
    """Read a copy back and check it against what the caller recorded of it. `what` is
    "app" (an application's backup: the record that travels with it, its structure) or
    "state" (OpsTend's own copy: its size, its checksum and its format). restic reads
    back `sample` percent of the repository's data and checks every hash (a copy of the
    state is always read whole). A copy that passes is marked verified, which pruning
    keeps; one that does not passes nothing and is reported with the reason. Names the
    copy exactly; a copy renamed by an earlier marking is found by what it was made of.
    The restore step reads every blob it needs back and checks its hash (`--verify`).
    """
    what = request.get("what")
    if what not in ("app", "state"):
        raise OffsiteError("verify an application's backup or OpsTend's own state")
    expect = dict(request.get("expect") or {})
    sample = min(100, max(1, int(request.get("sample") or 100)))
    snapshot = _need(_FULL, request.get("snapshot"), "the copy")
    restic.open()
    group = STATE_TAG if what == "state" else f"app={request.get('workload')}"
    if what == "app":
        transfer.backup_directory(str(request.get("workload")), "0" * 12)  # checks the name
    items = json.loads(restic("snapshots", "--json", "--host", HOST_TAG, "--tag", group).stdout)
    items = [i for i in items or [] if isinstance(i, dict)]
    found = [i for i in items if i.get("id") == snapshot]
    if not found and what == "app":
        found = [i for i in items if f"backup={request.get('backup')}" in (i.get("tags") or [])]
    if not found and what == "state" and expect.get("name"):
        found = [i for i in items if _holds(restic, str(i.get("id")), str(expect["name"]))]
    if len(found) != 1:
        raise OffsiteError("the copy is not in the storage any more", kind="gone")
    item = found[0]
    snapshot = _need(_FULL, item.get("id"), "the copy")
    checked: list[str] = []
    # 1. the storage itself: the repository's structure, and for a backup `sample` percent
    # of its data, every hash checked. A copy of the state is read whole below, by restore.
    subset: list[str] = []
    if what == "app":
        subset = ["--read-data"] if sample >= 100 else [f"--read-data-subset={sample}%"]
    done = restic("check", *subset, check=False)
    if done.returncode != 0:
        raise OffsiteError(_last_lines(done.stderr or done.stdout), kind="corrupt")
    checked.append("repository" if not subset else f"repository, data {sample}%")
    target = folder / "verify"
    target.mkdir(mode=0o700)
    # 2. the copy itself against what was recorded of it
    if what == "app":
        tags = item.get("tags") or []
        if (
            f"app={request.get('workload')}" not in tags
            or f"backup={request.get('backup')}" not in tags
        ):
            raise OffsiteError("the copy is of another backup than expected", kind="mismatch")
        taken = str((item.get("paths") or [""])[0])
        if ".." in taken or not taken.startswith("/"):
            raise OffsiteError("the copy names an unexpected folder", kind="corrupt")
        wanted = f"{taken.rstrip('/')}/{RECORD}"
        restic("restore", snapshot, "--target", str(target), "--include", wanted, "--verify")
        text = _restored_file(target, wanted).read_bytes()
        if (
            expect.get("record_sha256")
            and hashlib.sha256(text).hexdigest() != expect["record_sha256"]
        ):
            raise OffsiteError("the record of the copy is not the one saved", kind="mismatch")
        try:
            record = json.loads(text)
            same = record["id"] == request.get("backup") and record["workload_id"] == request.get(
                "workload"
            )
        except (ValueError, KeyError, TypeError):
            same = False
        if not same:
            raise OffsiteError("the record of the copy does not belong to it", kind="corrupt")
        checked.append("record")
        files, size = 0, 0
        for line in restic("ls", "--json", snapshot).stdout.splitlines():
            try:
                node = json.loads(line)
            except ValueError:
                continue
            if isinstance(node, dict) and node.get("type") == "file" and node.get("name") != RECORD:
                files += 1
                size += int(node.get("size") or 0)
        if int(expect.get("bytes") or 0) > 0 and files == 0:
            raise OffsiteError("the copy holds none of the files that were saved", kind="corrupt")
        checked.append(f"{files} files")
    else:
        state = _state_file(restic, snapshot)
        if state is None:
            raise OffsiteError("this snapshot holds no copy of OpsTend's state", kind="corrupt")
        if expect.get("name") and expect["name"] != state["name"]:
            raise OffsiteError("this is not the copy that was expected", kind="mismatch")
        restic("restore", snapshot, "--target", str(target), "--include", state["path"], "--verify")
        with open(_restored_file(target, state["path"]), "rb") as handle:
            head = handle.read(64 * 1024)
            handle.seek(0)
            digest = _digest(handle)
        if expect.get("sha256") and digest != expect["sha256"]:
            raise OffsiteError("the copy is not the one that was saved", kind="mismatch")
        if expect.get("bytes") and int(expect["bytes"]) != state["bytes"]:
            raise OffsiteError("the copy has not the size that was saved", kind="mismatch")
        try:
            archive.facts(head)
        except archive.ArchiveError as exc:
            raise OffsiteError(str(exc), kind="corrupt") from exc
        checked += ["checksum", "format"]
        size = state["bytes"]
    marked = _mark_verified(restic, snapshot, group)
    return {
        "snapshot": marked,
        "verified_at": datetime.now(UTC).isoformat(),
        "sample": sample if what == "app" else 100,
        "checked": checked,
        "bytes": size,
    }


def _holds(restic: Restic, snapshot: str, name: str) -> bool:
    found = _state_file(restic, snapshot)
    return found is not None and found["name"] == name


def handle(
    request: dict[str, Any],
    run: Callable[..., Any] = subprocess.run,
    agent: Callable[[Path, str], contextlib.AbstractContextManager[None]] = login_agent,
) -> dict[str, Any]:
    """One request as the service sends it: the secrets travel inside it."""
    rest = {k: v for k, v in request.items() if k not in ("target", "secrets")}
    target = dict(request.get("target") or {})
    secrets = dict(request.get("secrets") or {})
    return perform(target, secrets, rest, run, agent)


def perform(
    target: dict[str, Any],
    secrets: dict[str, str],
    request: dict[str, Any],
    run: Callable[..., Any] = subprocess.run,
    agent: Callable[[Path, str], contextlib.AbstractContextManager[None]] = login_agent,
) -> dict[str, Any]:
    """Run one operation (`request["op"]`). The secrets are kept apart from everything
    that is written to a file."""
    operation = request.get("op")
    if operation not in OPERATIONS:
        raise OffsiteError("unknown operation")
    with tempfile.TemporaryDirectory(prefix="opstend-offsite-") as folder:
        repo, env, options = repository(target, secrets, Path(folder))
        sftp = target.get("kind") == "sftp"
        key = str(secrets.get("ssh_key", ""))
        with agent(Path(folder), key) if sftp else contextlib.nullcontext():
            restic = Restic(repo, env, options, run)
            if operation == "state-fetch":
                return fetch_state(restic, request, Path(folder))
            if operation == "verify":
                return verify(restic, request, Path(folder))
            return _operate(restic, str(operation), request)


def _operate(restic: Restic, operation: str, request: dict[str, Any]) -> dict[str, Any]:
    if operation == "check":
        created = restic.open_or_create()
        return {"created": created, "copies": len(restic.snapshots())}
    if operation == "push":
        return push(restic, request)
    if operation == "list":
        return {"copies": restic.snapshots()}
    if operation == "fetch":
        return fetch(restic, request)
    if operation == "state":
        return push_state(restic, request)
    if operation == "states":
        return list_states(restic)
    return forget(restic, request)


def cli() -> int:
    """`opstend offsite`: one request as a line of JSON on stdin."""
    try:
        request = json.loads(sys.stdin.readline())
        ensure_restic()
        answer = handle(request)
    except (OffsiteError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print(str(exc)[:600], file=sys.stderr)
        if kind := getattr(exc, "kind", ""):
            print(json.dumps({"refused": kind}))
        return 1
    print(json.dumps(answer))
    return 0
