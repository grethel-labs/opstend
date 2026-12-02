"""Copies of application backups outside the fleet, made with restic.

This half runs as root on a node that keeps a backup (`opstend offsite`, through the
agent). restic encrypts everything before it leaves the machine and sends only what is
new. A request arrives as JSON on standard input, secrets included, so that they never
appear on a command line; the answer is JSON on standard output.

Every value that reaches restic or ssh is checked against a strict pattern first. A
repository is an S3 bucket or a directory reached over SFTP with a pinned host key.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from opstend.workloads import hostprep, transfer

OPERATIONS = ("check", "push", "list", "fetch", "forget", "state")
HOST_TAG = "opstend"  # restic's "host": the same everywhere, so any node continues
AGENT = "agent.sock"
RECORD = "opstend-backup.json"  # the backup's record, travelling with its files
STATE_TAG = "opstend-state"  # OpsTend's own encrypted state, next to the applications
STATE_KEEP = 7
STATE_NAME = re.compile(r"opstend-state-\d{8}T\d{6}Z\.opr")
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


class OffsiteError(RuntimeError):
    pass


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
            raise OffsiteError(" ".join(done.stderr.strip().splitlines()[-3:])[:600])
        return done

    def open_or_create(self) -> bool:
        """Whether the repository had to be created. Any other trouble is reported."""
        found = self("cat", "config", check=False)
        if found.returncode == 0:
            return False
        # Exit code 10: there is no repository here yet.
        if found.returncode == 10 or "does not exist" in found.stderr:
            self("init")
            return True
        raise OffsiteError(" ".join(found.stderr.strip().splitlines()[-3:])[:600])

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
                    }
                )
        return out


def push(restic: Restic, request: dict[str, Any]) -> dict[str, Any]:
    workload, backup = str(request.get("workload")), str(request.get("backup"))
    directory = Path(transfer.backup_directory(workload, backup))
    if not directory.is_dir():
        raise OffsiteError("this backup is not on this machine")
    record = directory / RECORD
    record.write_text(json.dumps(request.get("record") or {}))
    record.chmod(0o600)
    restic.open_or_create()
    # Removes only locks that no running restic holds any more (a node that died).
    restic("unlock", check=False)
    tags = f"opstend,app={workload},backup={backup}"
    done = restic("backup", "--json", "--host", HOST_TAG, "--tag", tags, str(directory))
    summary: dict[str, Any] = {}
    for line in done.stdout.splitlines():
        if line.startswith("{") and '"summary"' in line:
            summary = json.loads(line)
    if not summary.get("snapshot_id"):
        raise OffsiteError("restic did not confirm the copy")
    return {
        "snapshot": summary["snapshot_id"],
        "added_bytes": int(summary.get("data_added", 0)),
        "total_bytes": int(summary.get("total_bytes_processed", 0)),
    }


def fetch(restic: Restic, request: dict[str, Any]) -> dict[str, Any]:
    """Bring a copy back into this machine's backup folder; returns its record."""
    snapshot = _need(_SNAPSHOT, request.get("snapshot"), "the copy")
    found = [s for s in restic.snapshots() if s["snapshot"].startswith(snapshot)]
    if len(found) != 1:
        raise OffsiteError("there is no such copy")
    item = found[0]
    directory = Path(transfer.backup_directory(item["workload"], item["backup"]))
    if directory.exists():
        raise OffsiteError("this backup is on this machine already")
    os.makedirs(transfer.BACKUP_ROOT, mode=0o700, exist_ok=True)
    os.chmod(transfer.BACKUP_ROOT, 0o700)
    directory.mkdir(parents=True, mode=0o700)
    try:
        source = f"{item['snapshot']}:{directory}"
        restic("restore", source, "--target", str(directory))
        record = json.loads((directory / RECORD).read_text())
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return {**item, "record": record}


def forget(restic: Restic, request: dict[str, Any]) -> dict[str, Any]:
    """Thin out the copies of one application: so many days, weeks and months."""
    workload = str(request.get("workload"))
    transfer.backup_directory(workload, "0" * 12)  # checks the name
    keep = request.get("keep") or {}
    rules: list[str] = ["--keep-last", "2"]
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
        "--keep-last", str(STATE_KEEP), "--prune",
    )  # fmt: skip
    return {"snapshot": summary["snapshot_id"], "name": name}


def handle(
    request: dict[str, Any],
    run: Callable[..., Any] = subprocess.run,
    agent: Callable[[Path, str], contextlib.AbstractContextManager[None]] = login_agent,
) -> dict[str, Any]:
    operation = request.get("op")
    if operation not in OPERATIONS:
        raise OffsiteError("unknown operation")
    with tempfile.TemporaryDirectory(prefix="opstend-offsite-") as folder:
        target = dict(request.get("target") or {})
        secrets = dict(request.get("secrets") or {})
        repo, env, options = repository(target, secrets, Path(folder))
        sftp = target.get("kind") == "sftp"
        key = str(secrets.get("ssh_key", ""))
        with agent(Path(folder), key) if sftp else contextlib.nullcontext():
            return _operate(Restic(repo, env, options, run), operation, request)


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
    return forget(restic, request)


def cli() -> int:
    """`opstend offsite`: one request as a line of JSON on stdin."""
    try:
        request = json.loads(sys.stdin.readline())
        ensure_restic()
        answer = handle(request)
    except (OffsiteError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print(str(exc)[:600], file=sys.stderr)
        return 1
    print(json.dumps(answer))
    return 0
