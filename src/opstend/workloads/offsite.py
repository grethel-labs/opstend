"""Copies of application backups outside the fleet, made with restic.

This half runs as root on a node that keeps a backup (`opstend offsite`, through the
agent). restic encrypts everything before it leaves the machine and sends only what is
new. A request arrives as JSON on standard input, secrets included, so that they never
appear on a command line; the answer is JSON on standard output.

Every value that reaches restic, rclone or ssh is checked against a strict pattern first.
A repository is an S3 bucket, a directory reached over SFTP with a pinned host key, a
restic REST server, or a folder reached through OpsTend's pinned rclone (WebDAV, Internxt
or a pasted rclone remote). For rclone the one remote is written into the operation's
private folder; when rclone changes it (a rotated token), the new section goes back in
the answer under `remote` and is never logged.

On a fresh machine the same command finds OpsTend's own copies there and brings one
back (`states`, `state-fetch`): what comes back is untrusted, so its size is bounded
and only a file with the name of a copy is read.
"""

from __future__ import annotations

import base64
import contextlib
import ctypes
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from opstend.disaster import archive
from opstend.workloads import hostprep, rclone_remote, transfer

OPERATIONS = (
    "check",
    "push",
    "list",
    "fetch",
    "forget",
    "sound",
    "state",
    "states",
    "state-fetch",
    "sign-in",
    "about",
    "verify",
    "audit",
    "reach",
)
HOST_TAG = "opstend"  # restic's "host": the same everywhere, so any node continues
AGENT = "agent.sock"
RECORD = "opstend-backup.json"  # the backup's record, travelling with its files
UNREAD = 3  # `restic backup`: a snapshot was written, but not all files are in it
INCOMPLETE_TAG = "incomplete"  # names a snapshot that misses files (see `_backup`)
NOTE_TAG = "opstend-incomplete"  # the small snapshot that does so
STATE_TAG = "opstend-state"  # OpsTend's own encrypted state, next to the applications
VERIFIED = "opstend-verified"  # on the newest copy that was read back and checked; pruning keeps it
STATE_KEEP = 7
AUDIT_TAG = "opstend-audit"  # finished years of the audit log; never thinned out
AUDIT_FOLDER = "audit-archive"  # under the data folder: a file on its way out
STATE_NAME = re.compile(r"opstend-state-\d{8}T\d{6}Z\.opr")
STATES_SHOWN = 20  # the newest ones; OpsTend keeps STATE_KEEP
CONFIG = "/etc/opstend/opstend.yaml"
TIMEOUT = 6 * 3600
LOCK_MINUTES = 30
LOCK_WAIT = "2m"  # what restic waits at a time, within `LOCK_MINUTES` altogether
RCLONE_KINDS = ("webdav", "rclone", "internxt")  # reached through the pinned rclone
REMOTE_NAME = "opstend"  # the one section of the private rclone config
RCLONE_CONF = "rclone.conf"
CA_FILE = "ca.pem"
PACK_SIZE = "64"  # MiB: cloud drives are slow with many small files
SIGN_IN_TIMEOUT = 120
ABOUT_TIMEOUT = 100  # seconds; the controller waits 120 for the whole check
# A check ends here before the controller stops waiting (`backup_ops.CHECK_TIMEOUT`), so
# that a token rclone rotated meanwhile still reaches it in the answer.
CHECK_DEADLINE = 100
_clock = time.monotonic
_sleep = time.sleep
# rclone's words for a token that is lost or cannot be refreshed: every such message of
# rclone 1.76.1 (Internxt, OAuth) asks to "run: rclone config reconnect".
_SIGNIN_SIGNS = ("config reconnect", "failed to get token")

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
_VENDORS = ("nextcloud", "owncloud", "infinitescale", "sharepoint-ntlm", "rclone", "other")
_DAV_USER = re.compile(r"[^\s:]{1,128}")
_URL_PATH = re.compile(r"(/[A-Za-z0-9_.~@+-]*)*")  # no "%": an encoded ".." stays out
_REST_USER = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_EMAIL = re.compile(r"[^\s@]{1,64}@[A-Za-z0-9.-]{1,253}")
_CODE = re.compile(r"\d{6}")
_CERT_START = "-----BEGIN CERTIFICATE-----"
_CERT_MAX = 8 * 1024


_FULL = re.compile(r"[0-9a-f]{64}")  # a restore names the copy exactly, never by a prefix
_SHA256 = re.compile(r"[0-9a-f]{64}")


class OffsiteError(RuntimeError):
    """`kind` names a refusal the caller explains in its own words: "password" (the
    repository password is wrong), "missing" (no repository there), "large" (the copy is
    larger than the caller takes), "gone" (no such copy of the state), "absent" (this machine has not fetched that copy
    of the state yet), "code" (Internxt
    asks for a two-factor code to sign in), "signin" (the remote's token is lost or can
    no longer be refreshed: sign in again), "damaged" (what was read back is not what was
    stored). `remote` is the rclone section when rclone
    changed it before the operation failed, so that a rotated token is not lost."""

    def __init__(self, message: str, kind: str = "") -> None:
        super().__init__(message)
        self.kind = kind
        self.remote = ""
        self.gone = ""  # what restic found missing or changed (`_gone`), "" if nothing
        self.damage: dict[str, Any] | None = None  # which copies a failed check touches
        self.code, self.stdout = 0, ""  # restic's exit code and answer, where it ran


# Who holds the lock in the way, as restic names it.
_HOLDER = re.compile(r"already locked.*?by PID (\d+) on (\S+) by ")


def _gone_here(host: str, pid: int) -> bool:
    """Whether a process was on this machine and is certainly gone."""
    if host != socket.gethostname() or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _left_by_a_dead_run(text: str) -> bool:
    """Whether the lock restic names as in the way is left over. A lock of another machine
    is never judged, whatever its age says: a clock that is wrong makes a living lock
    look old."""
    found = _HOLDER.search(text)
    return found is not None and _gone_here(found[2], int(found[1]))


# What restic says when data a snapshot needs is gone or not what was stored. Looked for
# in all it wrote: with many files gone, the end names only what followed from it.
DATA_GONE = re.compile(
    r"<data/|<tree/|repository/data/|ciphertext verification failed|Pack ID does not match"
    r"|hash mismatch|blob .{0,80}not found"
)


def _gone(text: str) -> str:
    """The first line that names data gone or changed, and how many errors there were."""
    lines = text.splitlines()
    first = next((line for line in lines if DATA_GONE.search(line)), "")
    if not first:
        return ""
    count = next((line for line in lines if line.startswith("Fatal: There were")), "")
    return f"{first[:400]} {count}".strip()


# A frame of a Go stack, as restic 0.20 ends a failure: the function, then where.
_FRAME = re.compile(r"(?m)^[^\s:]+\n\t\S+\.(?:go|s):\d+.*\n?")


def _last_lines(text: str) -> str:
    return " ".join(_FRAME.sub("", text).strip().splitlines()[-3:])[:600]


_USERINFO = re.compile(r"://[^/\s@]*@")
# What restic says when it got data, and the data is not what was stored.
_NOT_WHAT_WAS_STORED = re.compile(
    r"ciphertext verification failed|hash mismatch|invalid data returned|may be damaged"
)


_LOOSE_MASK = 6  # a login this long is masked wherever it appears; a shorter one would
# garble ports and words, so it is masked only where it stands as a URL's login


def _masked(text: str, hidden: tuple[str, ...]) -> str:
    """`text` without any login: each hidden value as a URL's `user:login@`, a long one
    anywhere, then whatever stands before `@` in any URL."""
    for value in hidden:
        text = text.replace(f":{value}@", ":***@")
        if len(value) >= _LOOSE_MASK:
            text = text.replace(value, "***")
    return _USERINFO.sub("://***@", text)


def _without_logins(text: str, secrets: dict[str, str]) -> str:
    """`text` without any line or setting of a storage's secrets, for a message that a
    person reads: a program is not trusted to keep them to itself."""
    values: list[str] = []
    for secret in secrets.values():
        for line in str(secret).splitlines():
            values += [line.strip(), line.partition("=")[2].strip()]
    for value in sorted(values, key=len, reverse=True):
        if len(value) >= _LOOSE_MASK and not value.startswith("-----"):
            text = text.replace(value, "***")
    return _masked(text, ())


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


def _private_file(path: Path, text: str) -> None:
    """A file only root reads, written without following a link."""
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)


def _address(url: Any, default_port: int) -> str:
    """`server[:port]` of a split address, both checked; an IPv6 address in brackets."""
    try:
        port = url.port
    except ValueError as exc:
        raise OffsiteError("the port is not usable") from exc
    host = _host(url.hostname)
    named = f"[{host}]" if ":" in host else host
    if port is None:
        return named
    if not 0 < port < 65536:
        raise OffsiteError("the port is not usable")
    return f"{named}:{port}"


def _webdav(target: dict[str, Any], secrets: dict[str, str]) -> dict[str, str]:
    """The checked WebDAV remote, still without its obscured password."""
    url = urlsplit(str(target.get("url", "")))
    if url.scheme not in ("https", "http") or url.query or url.fragment or "@" in url.netloc:
        raise OffsiteError("the WebDAV address must look like https://server[:port]/folder")
    path = url.path
    if not _URL_PATH.fullmatch(path) or ".." in path:
        raise OffsiteError(f"the WebDAV address is not usable: {path[:80]!r}")
    vendor = str(target.get("vendor") or "other")
    if vendor not in _VENDORS:
        raise OffsiteError(f"the WebDAV server kind is not usable: {vendor[:40]!r}")
    user = _need(_DAV_USER, target.get("user"), "the user name")
    if not secrets.get("login"):
        raise OffsiteError("the WebDAV password is missing")
    return {
        "type": "webdav",
        "url": f"{url.scheme}://{_address(url, 443)}{path}",
        "vendor": vendor,
        "user": user,
    }


def _through_rclone(
    target: dict[str, Any],
    secrets: dict[str, str],
    env: dict[str, str],
    private: Path,
    run: Callable[..., Any],
    pinned: Callable[[], str],
) -> tuple[str, dict[str, str], list[str]]:
    """WebDAV, Internxt or a pasted remote: one checked section named `REMOTE_NAME` in a
    private config file. Only the parsed remote counts; `target["type"]` is for display.
    Everything is checked before `pinned` gives the rclone program (it may fetch it).
    """
    kind = target.get("kind")
    path = _need(_PATH, str(target.get("path") or "").rstrip("/"), "the folder")
    try:
        if kind == "webdav":
            remote = _webdav(target, secrets)
        else:
            remote = rclone_remote.parse(str(secrets.get("remote") or ""))
        if kind == "internxt" and remote.get("type") != "internxt":
            raise OffsiteError("the Internxt remote is not of type internxt; sign in again")
        rclone_remote.render(REMOTE_NAME, remote)  # refused before anything is fetched
        program = pinned()
        if kind == "webdav":
            login = str(secrets.get("login", ""))
            remote["pass"] = rclone_remote.obscure(login, run=run, program=program)
        text = rclone_remote.render(REMOTE_NAME, remote)
    except rclone_remote.RemoteError as exc:
        raise OffsiteError(str(exc)) from exc
    conf = private / RCLONE_CONF
    _private_file(conf, text)
    env["RCLONE_CONFIG"] = str(conf)
    return (
        f"rclone:{REMOTE_NAME}:{path}",
        env,
        ["-o", f"rclone.program={program}", "--pack-size", PACK_SIZE],
    )


def _rest(
    target: dict[str, Any], secrets: dict[str, str], env: dict[str, str], private: Path
) -> tuple[str, dict[str, str], list[str]]:
    """A restic REST server over https. The repository, login included and URL-encoded,
    travels only in restic's environment (`RESTIC_REPOSITORY`; restic reads it when no
    `--repo` is given, in every version a distribution ships), never on a command line.
    """
    url = urlsplit(str(target.get("url", "")))
    if url.scheme != "https" or url.path.strip("/") or url.query or url.fragment:
        raise OffsiteError("the REST server address must look like https://server[:port]/")
    if "@" in url.netloc:
        raise OffsiteError("the REST server address must not hold a user name")
    address = _address(url, 443)
    folder = str(target.get("path") or "").strip("/")
    if folder:
        folder = _need(_PATH, folder, "the folder")
    user, login = str(target.get("user") or ""), str(secrets.get("login", ""))
    credentials = ""
    if user or login:
        user = _need(_REST_USER, user, "the user name")
        if not login:
            raise OffsiteError("the REST server's password is missing")
        credentials = f"{quote(user, safe='')}:{quote(login, safe='')}@"
    env["RESTIC_REPOSITORY"] = f"rest:https://{credentials}{address}/{folder}"
    options: list[str] = []
    if cacert := str(target.get("cacert") or ""):
        if len(cacert.encode()) > _CERT_MAX or not cacert.startswith(_CERT_START):
            raise OffsiteError("the CA certificate must be a PEM certificate of 8 KB at most")
        ca = private / CA_FILE
        _private_file(ca, cacert)
        options = ["--cacert", str(ca)]
    return "", env, options


def repository(
    target: dict[str, Any],
    secrets: dict[str, str],
    private: Path,
    *,
    run: Callable[..., Any] = subprocess.run,
    program: str = rclone_remote.PROGRAM,
    ensure: Callable[[], str] | None = None,
) -> tuple[str, dict[str, str], list[str]]:
    """The repository restic is given ("" when it is in the environment as
    `RESTIC_REPOSITORY`, as for REST servers), its environment and extra options. For SFTP the
    pinned host key goes into `private`, and ssh takes its login key from the agent
    listening there (see `login_agent`): the key itself is never written anywhere. For
    the rclone kinds the remote goes into `private` (`RCLONE_CONF`, mode 0600) and
    `program` is the pinned rclone (or what `ensure` returns, asked only once the target
    is found usable); a WebDAV password is obscured through it on stdin.
    """
    env = {"RESTIC_PASSWORD": str(secrets.get("password", ""))}
    if not env["RESTIC_PASSWORD"]:
        raise OffsiteError("the repository password is missing")
    kind = target.get("kind")
    if kind in RCLONE_KINDS:
        pinned = ensure or (lambda: program)
        return _through_rclone(target, secrets, env, private, run, pinned)
    if kind == "rest":
        return _rest(target, secrets, env, private)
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
            # The whole command, not `sftp.args`: restic before 0.15 does not know that.
            ["-o", f"sftp.command=ssh {arguments} -p {port} -l {user} {host} -s sftp"],
        )
    raise OffsiteError("a repository is S3, SFTP, WebDAV, rclone, Internxt or a REST server")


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


# The shortest of those who ask for restic wait a minute for their whole answer.
RESTIC_WAIT_S = 30


def ensure_restic() -> None:
    if shutil.which("restic"):
        return
    try:
        hostprep.patiently(lambda: hostprep.install(["restic"]), limit=RESTIC_WAIT_S)
    except hostprep.PackagePreparationError as exc:
        failed = hostprep.PackageFailure
        why = {
            failed.BUSY: "another program is installing software on this computer. "
            "Try again when it is done",
            failed.NO_MANAGER: "no known package manager can add it",
            failed.INSTALL: "the package manager could not add it. Install restic on "
            "this computer, then try again",
        }.get(
            exc.failure,
            "the package lists could not be fetched. Check the package sources and the "
            "network of this computer",
        )
        raise OffsiteError(f"restic is not installed: {why}") from None


def _no_repository(found: Any) -> bool:
    """Exit code 10 since restic 0.17; older ones say it in words only."""
    said = str(found.stderr)
    missing = "unable to open config file" in said and "no such file or directory" in said
    return found.returncode == 10 or "does not exist" in said or missing


class Restic:
    def __init__(
        self,
        repo: str,
        env: dict[str, str],
        options: list[str],
        run: Callable[..., Any] = subprocess.run,
        rclone: bool = False,
        deadline: float | None = None,
    ) -> None:
        # Several copies can run at once, and thinning out locks the whole repository:
        # wait for it instead of failing.
        located = ["--repo", repo] if repo else []  # else RESTIC_REPOSITORY in `env`
        self.base = ["restic", *located, "--retry-lock", LOCK_WAIT, *options]
        self.env = {
            "PATH": os.environ.get("PATH", "/usr/sbin:/usr/bin:/sbin:/bin"),
            "HOME": "/root",
            "LC_ALL": "C",
            **env,
        }
        self.run = run
        self.rclone = rclone  # through rclone: a lost token means signing in again
        self.deadline = deadline  # `_clock()` by which every call has ended, if any
        self.old = False  # found out: a restic older than 0.16 (Debian 12 has 0.14)
        # restic may echo the repository: its login never leaves the node in a message.
        secret = urlsplit(env.get("RESTIC_REPOSITORY", "").removeprefix("rest:")).password
        self.hidden = tuple(v for v in {secret or "", unquote(secret or "")} if v)

    def _tail(self, text: str) -> str:
        return _last_lines(_masked(text, self.hidden))

    def _token_lost(self, text: str) -> bool:
        lowered = text.lower()
        return self.rclone and any(sign in lowered for sign in _SIGNIN_SIGNS)

    def _failed(self, text: str) -> OffsiteError:
        if self._token_lost(text):
            return OffsiteError(self._tail(text), kind="signin")
        return OffsiteError(self._tail(text))

    def __call__(self, *args: str, check: bool = True) -> Any:
        """One restic command. Where another one holds a lock, restic waits for it
        (`--retry-lock`) and the command is asked again, for `LOCK_MINUTES` and never
        past the deadline; an older restic does not know `--retry-lock`, so only this
        waits. Where every lock there is belongs to a process of this machine that is
        gone, `unlock` removes them between two waits."""
        until = _clock() + LOCK_MINUTES * 60
        if self.deadline is not None:
            until = min(until, self.deadline)
        pause = 5.0
        while True:
            done = self._once(args)
            if done.returncode != 0 and "unknown flag: --retry-lock" in done.stderr:
                self.old = True
                at = self.base.index("--retry-lock")
                del self.base[at : at + 2]
                continue
            locked = done.returncode != 0 and "already locked" in done.stderr
            if not (locked and _clock() + pause < until):
                break
            if _left_by_a_dead_run(done.stderr) and self._only_dead_locks():
                self._once(("unlock",))
            _sleep(pause)  # ending the job ends this process, asleep or not
            pause = min(pause * 2, 60.0)
        if check and done.returncode != 0:
            # restic names the cause in its last lines; it never prints the password.
            failed = self._failed(done.stderr)
            failed.gone = _gone(done.stderr)
            failed.code, failed.stdout = done.returncode, done.stdout
            if not failed.kind and _NOT_WHAT_WAS_STORED.search(done.stderr):
                failed.kind = "damaged"  # read here in full: what is passed on is its end
            raise failed
        return done

    def _only_dead_locks(self) -> bool:
        """Whether every lock of the repository was left by a process of this machine
        that is gone. `unlock` cannot be told which lock to take: it also removes any
        that looks old, such as the living one of a machine whose clock is wrong."""
        listed = self._once(("list", "locks", "--no-lock"))
        ids = listed.stdout.split() if listed.returncode == 0 else []
        for found in ids:
            shown = self._once(("cat", "lock", found, "--no-lock"))
            try:
                lock = json.loads(shown.stdout) if shown.returncode == 0 else {}
                if not _gone_here(str(lock["hostname"]), int(lock["pid"])):
                    return False
            except (ValueError, KeyError, TypeError):
                return False
        return bool(ids)

    def _once(self, args: tuple[str, ...]) -> Any:
        timeout: float = TIMEOUT
        if self.deadline is not None:
            timeout = min(timeout, self.deadline - _clock())
            if timeout <= 0:
                raise subprocess.TimeoutExpired([*self.base[:1], *args[:1]], 0)
        return self.run(
            [*self.base, *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def restore_folder(self, snapshot: str, folder: str, target: Path) -> None:
        """What `folder` held, directly into `target`. restic before 0.16 cannot
        restore from a folder of a snapshot: it restores the whole path below a folder
        inside `target`, and the contents are moved up from there (nothing is copied).
        """
        if not self.old:  # found out by the calls that came before
            self("restore", f"{snapshot}:{folder}", "--target", str(target))
            return
        aside = Path(tempfile.mkdtemp(prefix=".restore-", dir=target))
        relative = folder.strip("/")
        # `--include` takes a pattern: no character of the folder's name may act as one.
        try:
            literal = "/" + re.sub(r"([\\*?\[])", r"\\\1", relative)
            self("restore", snapshot, "--target", str(aside), "--include", literal)
            found = aside / relative
            # Only what restic wrote below the private folder; never through a link.
            if os.path.realpath(found) != os.path.join(os.path.realpath(aside), relative):
                raise OffsiteError("the copy came back in an unexpected place")
            if not found.is_dir():
                raise OffsiteError("this folder is not in the copy")
            for entry in os.listdir(found):
                os.rename(found / entry, target / entry)
        finally:
            shutil.rmtree(aside, ignore_errors=True)

    def open(self) -> None:
        """A repository that is there and opens with this password. Never creates one."""
        found = self("cat", "config", check=False)
        if found.returncode == 0:
            return
        if self._token_lost(found.stderr):
            raise self._failed(found.stderr)
        # Exit codes since restic 0.17: 10 no repository, 12 wrong password.
        if found.returncode == 12 or "wrong password" in found.stderr:
            raise OffsiteError("the repository password is wrong", kind="password")
        if _no_repository(found):
            raise OffsiteError(
                f"there is no repository here: {self._tail(found.stderr)}", kind="missing"
            )
        raise self._failed(found.stderr)

    def open_or_create(self) -> bool:
        """Whether the repository had to be created. Any other trouble is reported."""
        found = self("cat", "config", check=False)
        if found.returncode == 0:
            return False
        if self._token_lost(found.stderr):
            raise self._failed(found.stderr)
        # Exit code 10: there is no repository here yet.
        if _no_repository(found):
            self("init")
            return True
        if found.returncode == 12 or "wrong password" in found.stderr:
            raise OffsiteError("the repository password is wrong", kind="password")
        raise self._failed(found.stderr)

    def listed(self, *tags: str) -> list[dict[str, Any]]:
        """The snapshots with all of `tags`, without the incomplete ones: those are no
        copy of anything."""
        return _listed(self, *tags)

    def snapshots(self, *tags: str) -> list[dict[str, Any]]:
        out = []
        for item in _whole(_with_notes(self, *tags), tags):
            marks = _marks(item)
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


def _marks(item: dict[str, Any]) -> dict[str, str]:
    return dict(t.split("=", 1) for t in item.get("tags") or [] if "=" in t)


def _with_notes(restic: Callable[..., Any], *tags: str) -> list[dict[str, Any]]:
    """The snapshots with all of `tags` (all without any), and the notes that name
    incomplete ones: restic takes a second `--tag` as "or"."""
    args = ["snapshots", "--json", "--host", HOST_TAG]
    if tags:
        args += ["--tag", ",".join(tags), "--tag", NOTE_TAG]
    return json.loads(restic(*args).stdout or "[]") or []


def _listed(restic: Callable[..., Any], *tags: str) -> list[dict[str, Any]]:
    """The snapshots with all of `tags`, without the incomplete ones."""
    return _whole(_with_notes(restic, *tags), tags)


def _incomplete(found: list[dict[str, Any]]) -> set[str]:
    """The snapshots the list itself names as missing files (see `_backup`)."""
    return {m for i in found if (m := _marks(i).get(INCOMPLETE_TAG))}


def _whole(found: list[dict[str, Any]], tags: tuple[str, ...]) -> list[dict[str, Any]]:
    skip = _incomplete(found)
    return [i for i in found if i.get("id") not in skip and set(tags) <= set(i.get("tags") or [])]


# What says that the storage was not reached or is busy: that is no finding about the data.
_NOT_REACHED = re.compile(
    r"already locked|unable to create lock|dial tcp|i/o timeout|timed? ?out|broken pipe|ssh: "
    r"|connection (refused|reset|closed|lost)|no route to host|unexpected HTTP response",
    re.IGNORECASE,
)


# What `check` says of a damaged repository: all versions the first; 0.14 (Debian 12) only
# the second when it cannot read an index; "damaged" is restic's own word for it too.
# Anything else counts as "not checked".
_DAMAGED = re.compile(
    r"repository contains errors|load <index/[0-9a-f]+>: invalid data returned|\bdamaged\b"
)


def unsound(restic: Restic) -> dict[str, Any] | None:
    """Why nothing may be removed from the repository just now: its check (structure and
    presence of the data, nothing is read back) found it damaged, or could not be made.
    None: it passed."""
    try:
        found = restic("check", check=False)
    except (OffsiteError, OSError, subprocess.TimeoutExpired) as exc:
        return {"kind": "unchecked", "reason": str(exc)[:300]}
    if found.returncode == 0:
        return None
    said = f"{found.stdout}\n{found.stderr}"  # the errors last: they are the reason
    damaged = bool(_DAMAGED.search(said)) and not _NOT_REACHED.search(said)
    why: dict[str, Any] = {
        "kind": "damaged" if damaged else "unchecked",
        "reason": restic._tail(said)[:300],
    }
    if damaged:
        why["affected"] = affected(restic, said)
    return why


# A pack `check` finds missing, of another size or not what was stored.
_BAD_PACK = re.compile(r"(?:\bpack |want )([0-9a-f]{64})(?!: not referenced)")
# Damage that no pack stands for: what it touches cannot be told from the packs.
_UNPLACED = re.compile(r"error loading index|load <index/|load <snapshot/|failed to load snapshot")


def affected(restic: Restic, said: str) -> list[str] | None:
    """The snapshots that hold data of the packs `check` found bad, or None where that
    cannot be told. A snapshot not named was not touched by what was found; whether its
    data reads back the structure check does not say."""
    packs = sorted(set(_BAD_PACK.findall(said)))
    if not packs or _UNPLACED.search(said):
        return None
    try:
        done = restic("find", "--pack", "--json", *packs)
        out = done.stdout
        if "Unable to load tree" in f"{out}{done.stderr or ''}":
            return None  # what lies below that folder was not looked at
        found = json.loads(out[out.index("[{") :]) if "[{" in out else []
        hit = sorted({str(item["snapshot"]) for item in found})
    except (OffsiteError, OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return None
    return hit or None  # a bad pack that nothing names: not told either


def _would_remove(restic: Restic, rule: list[str]) -> bool:
    done = restic("forget", *rule, "--dry-run", "--json", check=False)
    try:
        return done.returncode != 0 or any(g.get("remove") for g in json.loads(done.stdout))
    except (ValueError, AttributeError, TypeError):
        return True


def thin(
    restic: Restic, rule: list[str], held: bool = False, first: Callable[[], None] | None = None
) -> dict[str, str] | None:
    """Remove what `rule` (arguments of `forget`) no longer keeps, only while the
    repository passes its check: in a damaged one restic removes the snapshots before it
    fails to prune, and newer copies may miss data that only look whole (#1128). With
    `held` (nothing was removed the last time) it is checked even when nothing is due.
    Returns why nothing was removed, or None."""
    if not held and not _would_remove(restic, rule):
        return None
    if why := unsound(restic):
        return why
    if first:
        first()
    restic("forget", *rule, "--prune")
    return None


def ready(restic: Restic, request: dict[str, Any]) -> bool:
    """Open the repository, or create it when the request allows (`create`, default
    true for controllers of an earlier version); whether it was created. The controller
    lets exactly one machine create a repository, in the check: two machines creating
    one in the same place at once leave keys of two master keys behind, and from then on
    restic cannot open it anywhere."""
    if request.get("create", True) is False:
        restic.open()
        return False
    return restic.open_or_create()


def _full_id(restic: Restic, given: str) -> str:
    """The whole name of a snapshot restic confirmed (older versions print a short one)."""
    if _FULL.fullmatch(given):
        return given
    _need(_SNAPSHOT, given, "the copy")
    found = json.loads(restic("snapshots", "--json", given).stdout or "[]")
    if len(found) != 1 or not _FULL.fullmatch(str(found[0].get("id", ""))):
        raise OffsiteError("restic did not confirm the copy")
    return str(found[0]["id"])


def _backup(restic: Restic, tags: str, path: str) -> Any:
    """One `restic backup` into a storage. Where restic could not read all of it, the
    snapshot it wrote all the same is taken out, or, where nothing can be removed, named
    as incomplete by a snapshot of its own: in the storage, so that it is known also
    after every machine is lost."""
    try:
        return restic("backup", "--json", "--host", HOST_TAG, "--tag", tags, path)
    except OffsiteError as exc:
        if exc.code != UNREAD:
            raise
        said = f"the copy is incomplete: {_unread(str(exc))}"
        written = ""
        for line in exc.stdout.splitlines():
            if line.startswith("{") and '"summary"' in line:
                written = str(json.loads(line).get("snapshot_id") or "")
        if written and not _taken_out(restic, _full_id(restic, written)):
            said = f"{said}. It stays in the storage, marked, and is never offered"
        raise OffsiteError(said) from exc


def _unread(said: str) -> str:
    """restic's own sentence about it and the first file it names, out of its JSON lines:
    the whole of them crowds out what a person needs to read."""
    item = re.search(r'"item":"([^"]+)"', said)
    named = f" ({item[1]})" if item else ""
    return f"at least one source file could not be read{named}"


def _taken_out(restic: Restic, snapshot: str) -> bool:
    """Whether the incomplete `snapshot` is gone; where it is not, it is marked. Asked
    of the list: restic before 0.17 ends well although it removed nothing."""
    restic("forget", snapshot, check=False)
    if all(i.get("id") != snapshot for i in _listed(restic)):
        return True
    with tempfile.TemporaryDirectory(prefix="opstend-mark-") as folder:
        note = Path(folder) / "incomplete"
        note.write_text(f"{snapshot}\n")
        tags = f"opstend,{NOTE_TAG},{INCOMPLETE_TAG}={snapshot}"
        restic("backup", "--host", HOST_TAG, "--tag", tags, str(note))
    return False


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
        ready(restic, request)
        # Removes only locks that no running restic holds any more (a node that died).
        restic("unlock", check=False)
        tags = f"opstend,app={workload},backup={backup}"
        done = _backup(restic, tags, str(directory))
    finally:
        if working:  # the record belongs to this copy, not to the next backup
            record.unlink(missing_ok=True)
    summary: dict[str, Any] = {}
    for line in done.stdout.splitlines():
        if line.startswith("{") and '"summary"' in line:
            summary = json.loads(line)
    if not summary.get("snapshot_id"):
        raise OffsiteError("restic did not confirm the copy")
    snapshot = _full_id(restic, summary["snapshot_id"])
    return {
        "snapshot": snapshot,
        "tree": _tree(restic, snapshot),
        "record_sha256": record_sha256,
        "added_bytes": int(summary.get("data_added", 0)),
        "total_bytes": int(summary.get("total_bytes_processed", 0)),
    }


def _tree(restic: Restic, snapshot: str) -> str:
    """The id of what a snapshot holds; "" when it cannot be asked just now, and then a
    later check does not compare it."""
    found = restic("snapshots", "--json", snapshot, check=False)
    try:
        return str(json.loads(found.stdout)[0]["tree"])
    except (ValueError, LookupError, TypeError):
        return ""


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
        if not found and snapshot in _incomplete(_with_notes(restic)):
            raise OffsiteError("this copy is incomplete", kind="incomplete")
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
        restic.restore_folder(item["snapshot"], taken, directory)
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
    rule = ["--host", HOST_TAG, "--tag", f"app={workload}", "--group-by", "host", *rules]
    # Where something is to go, incomplete copies go before the rule counts what it is
    # given: one of them would take the place of a whole copy.
    first = partial(_clear_incomplete, restic, f"app={workload}")
    held = thin(restic, rule, bool(request.get("held")), first)
    return {"kept": restic.snapshots(f"app={workload}"), "held": held}


def _clear_incomplete(restic: Restic, tag: str) -> None:
    """Remove the incomplete copies with `tag` that stayed."""
    found = _with_notes(restic, tag)
    marked = _incomplete(found)
    if stayed := [i["id"] for i in found if i.get("id") in marked]:
        restic("forget", *stayed, check=False)


def push_state(restic: Restic, request: dict[str, Any]) -> dict[str, Any]:
    """OpsTend's own newest copy, already encrypted for the recovery code, next to the
    copies of the applications: when the whole site is lost, both are outside."""
    from opstend.config import Config

    name = str(request.get("name"))
    if not STATE_NAME.fullmatch(name):
        raise OffsiteError("not a copy of OpsTend's state")
    path = Path(Config.load(CONFIG).data_dir) / "recovery" / name
    if not path.is_file():
        raise OffsiteError("this copy is not on this machine", kind="absent")
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    ready(restic, request)
    restic("unlock", check=False)
    done = _backup(restic, f"opstend,{STATE_TAG}", str(path))
    summary: dict[str, Any] = {}
    for line in done.stdout.splitlines():
        if line.startswith("{") and '"summary"' in line:
            summary = json.loads(line)
    if not summary.get("snapshot_id"):
        raise OffsiteError("restic did not confirm the copy")
    held: dict[str, Any] = {}
    if request.get("thin", True) is not False:
        rule = [
            "--host", HOST_TAG, "--tag", STATE_TAG, "--group-by", "host",
            "--keep-last", str(STATE_KEEP), "--keep-tag", VERIFIED,
        ]  # fmt: skip
        first = partial(_clear_incomplete, restic, STATE_TAG)
        why = thin(restic, rule, bool(request.get("held")), first)
        if why or request.get("held"):
            held = {"held": why}
    return {
        **held,
        "snapshot": _full_id(restic, summary["snapshot_id"]),
        "name": name,
        "sha256": sha256,
        "bytes": path.stat().st_size,
    }


def push_audit(restic: Restic, request: dict[str, Any], folder: Path) -> dict[str, Any]:
    """A finished year of this node's audit log into the storage, then read back from
    there and compared with what was written: only then may the node remove the entries.
    A copy that is there already (after a restore) is read back and no second one made."""
    from opstend.config import Config
    from opstend.core import audit

    name = str(request.get("name"))
    if not audit.YEAR_NAME.fullmatch(name):
        raise OffsiteError("not a file of the audit log")
    path = Path(Config.load(CONFIG).data_dir) / AUDIT_FOLDER / name
    if not path.is_file():
        raise OffsiteError("this file is not on this machine", kind="absent")
    written = path.read_bytes()
    sha256 = hashlib.sha256(written).hexdigest()
    audit.check_year(written)
    ready(restic, request)
    restic("unlock", check=False)
    found = _listed(restic, f"{AUDIT_TAG}", f"file={name}")
    for number, item in enumerate(found):
        snapshot = _need(_FULL, item.get("id"), "the copy")
        parent = str(PurePosixPath(str((item.get("paths") or [""])[0])).parent)
        try:
            there = _read_back(restic, snapshot, parent, name, folder / f"there-{number}")
        except OffsiteError:
            continue  # a damaged copy: another one, or a new one, is read back below
        if there == written:
            return {"snapshot": snapshot, "sha256": sha256, "existing": True}
    done = _backup(restic, f"{AUDIT_TAG},file={name}", str(path))
    summary: dict[str, Any] = {}
    for line in done.stdout.splitlines():
        if line.startswith("{") and '"summary"' in line:
            summary = json.loads(line)
    if not summary.get("snapshot_id"):
        raise OffsiteError("restic did not confirm the copy")
    snapshot = _full_id(restic, summary["snapshot_id"])
    try:
        back = _read_back(restic, snapshot, str(path.parent), name, folder / "back")
    except OffsiteError as exc:
        if _NOT_WHAT_WAS_STORED.search(str(exc)):
            raise OffsiteError(str(exc), kind="damaged") from exc
        raise
    if back != written:
        raise OffsiteError(
            "the file read back from the storage is not the one written", kind="damaged"
        )
    return {"snapshot": snapshot, "sha256": sha256, "existing": False}


def _read_back(restic: Restic, snapshot: str, parent: str, name: str, into: Path) -> bytes:
    if not parent.startswith("/") or ".." in PurePosixPath(parent).parts:
        raise OffsiteError("the copy does not say where it was taken from")
    into.mkdir(mode=0o700)
    restic.restore_folder(snapshot, parent, into)
    found = into / name
    return found.read_bytes() if found.is_file() and not found.is_symlink() else b""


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
    items = _listed(restic, STATE_TAG)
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
    ids = [str(i.get("id", "")) for i in _listed(restic, STATE_TAG)]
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


def _rclone_env(conf: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/sbin:/usr/bin:/sbin:/bin"),
        "HOME": "/root",
        "LC_ALL": "C",
        "RCLONE_CONFIG": str(conf),
    }


def _config_step(run: Callable[..., Any], argv: list[str], conf: Path) -> dict[str, Any]:
    """One step of rclone's configuration; it answers JSON with `State` and `Option`."""
    done = run(
        argv,
        env=_rclone_env(conf),
        capture_output=True,
        text=True,
        timeout=SIGN_IN_TIMEOUT,
        check=False,
    )
    if done.returncode != 0:
        raise OffsiteError(_last_lines(done.stderr))
    try:
        out = json.loads(done.stdout)
    except ValueError:
        out = None
    if not isinstance(out, dict):
        raise OffsiteError("rclone gave no readable answer to the sign-in")
    return out


def _read_remote(conf: Path) -> dict[str, str]:
    try:
        return rclone_remote.parse(conf.read_text())
    except (OSError, rclone_remote.RemoteError) as exc:
        raise OffsiteError(f"rclone left no usable Internxt remote: {exc}") from exc


def sign_in(
    target: dict[str, Any],
    secrets: dict[str, str],
    private: Path,
    run: Callable[..., Any],
    ensure: Callable[[], str],
) -> dict[str, Any]:
    """Sign in to Internxt with rclone's own login and return the new remote section.

    Nothing secret reaches a command line: the email and the obscured password are
    written into the private config file first, and rclone's state machine reads them
    from there (`rclone config update opstend --non-interactive`). When Internxt wants a
    two-factor code, the code goes into the same file as `2fa_code` and rclone goes on at
    its `login` state, which reads it from there. The code is never kept.
    """
    if target.get("kind") != "internxt":
        raise OffsiteError("only an Internxt location signs in")
    email = _need(_EMAIL, target.get("email"), "the email address")
    login = str(secrets.get("login", ""))
    if not login:
        raise OffsiteError("the Internxt password is missing")
    code = str(secrets.get("code") or "")
    if code and not _CODE.fullmatch(code):
        raise OffsiteError("the two-factor code must be six digits")
    program = _pinned(ensure)
    conf = private / RCLONE_CONF
    try:
        hidden = rclone_remote.obscure(login, run=run, program=program)
        start = {"type": "internxt", "email": email, "pass": hidden}
        _private_file(conf, rclone_remote.render(REMOTE_NAME, start))
    except rclone_remote.RemoteError as exc:
        raise OffsiteError(str(exc)) from exc
    step = [program, "config", "update", REMOTE_NAME, "--non-interactive"]
    out = _config_step(run, step, conf)
    if out.get("State") == "2fa":
        if not code:
            raise OffsiteError("Internxt asks for a two-factor code", kind="code")
        with_code = {**_read_remote(conf), "2fa_code": code}
        _private_file(conf, rclone_remote.render(REMOTE_NAME, with_code))
        out = _config_step(run, [*step, "--continue", "--state", "login"], conf)
    if out.get("State") or out.get("Error"):
        said = str(out.get("Error") or out.get("State"))[:200]
        raise OffsiteError(f"rclone could not sign in to Internxt: {said}")
    signed = {k: v for k, v in _read_remote(conf).items() if k != "2fa_code"}
    if signed.get("type") != "internxt" or not signed.get("token") or not signed.get("mnemonic"):
        raise OffsiteError("rclone did not keep the Internxt sign-in")
    return {"remote": rclone_remote.render(REMOTE_NAME, signed)}


def _pinned(ensure: Callable[[], str]) -> str:
    try:
        return ensure()
    except rclone_remote.RemoteError as exc:
        raise OffsiteError(str(exc)) from exc


def _remote_now(private: Path) -> dict[str, str] | None:
    try:
        return rclone_remote.parse((private / RCLONE_CONF).read_text())
    except (OSError, rclone_remote.RemoteError):
        return None


def _changed(private: Path, given: dict[str, str] | None) -> str:
    """The remote section when rclone changed it during the operation, else ""."""
    if given is None:
        return ""
    now = _remote_now(private)
    if now is None or now == given:
        return ""
    try:
        return rclone_remote.render(REMOTE_NAME, now)
    except rclone_remote.RemoteError:
        return ""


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
    """Keep the newest successfully checked snapshot protected within this repository.

    Retagging changes a snapshot's ID, so return the ID of the copy that was checked.
    """
    items = json.loads(restic("snapshots", "--json", "--host", HOST_TAG, "--tag", group).stdout)
    current = next((i for i in items if i.get("id") == snapshot), None)
    if current is None:
        raise OffsiteError("the copy is not in the storage any more", kind="gone")
    if any(VERIFIED in (item.get("tags") or []) and _when(item) > _when(current) for item in items):
        return snapshot
    new = snapshot
    if VERIFIED not in (current.get("tags") or []):
        done = restic("tag", "--json", "--add", VERIFIED, snapshot)
        for line in done.stdout.splitlines():
            if line.startswith("{") and '"new_snapshot_id"' in line:
                new = str(json.loads(line)["new_snapshot_id"])
        if new == snapshot:
            new = _renamed(restic, current, group)
    older = [
        str(i["id"]) for i in items if i.get("id") != snapshot and VERIFIED in (i.get("tags") or [])
    ]
    if older:
        restic("tag", "--remove", VERIFIED, *older)
    return _need(_FULL, new, "the copy")


def _renamed(restic: Restic, current: dict[str, Any], group: str) -> str:
    """The new name of a snapshot just marked, where `tag` does not say it (restic
    before 0.16): the marked one that was made of the same first snapshot."""
    first = current.get("original") or current.get("id")
    listed = restic("snapshots", "--json", "--host", HOST_TAG, "--tag", group).stdout
    found = [
        str(i["id"])
        for i in json.loads(listed)
        if i.get("original") == first
        and VERIFIED in (i.get("tags") or [])
        and _when(i) == _when(current)
    ]
    if len(found) != 1:
        raise OffsiteError("restic did not confirm the copy")
    return found[0]


# A restore that failed for this says nothing of the copy.
_SAYS_NOTHING = re.compile(r"no space left|already locked|cannot allocate memory", re.I)


def _read_whole(restic: Restic, snapshot: str, size: int) -> None:
    """Restore all of one copy beside the backups, compare it with what restic read, and
    drop it again. Without the cache of this machine, which holds the folder listings:
    what counts is what the storage gives back. Unlike the check of the repository it
    speaks of this copy alone."""
    root = Path(transfer.BACKUP_ROOT)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if shutil.disk_usage(root).free < size * 1.1:
        raise OffsiteError(
            "not enough room on this machine to read the whole copy back", kind="room"
        )
    with tempfile.TemporaryDirectory(prefix=".readback-", dir=root) as target:
        done = restic(
            "restore", snapshot, "--target", target, "--verify", "--no-cache", check=False
        )
    if done.returncode == 0:
        return
    said = str(done.stderr)
    failed = restic._failed(said)
    if (
        not failed.kind
        and done.returncode > 0
        and not _NOT_REACHED.search(said)
        and not _SAYS_NOTHING.search(said)
    ):
        raise OffsiteError(f"the copy may be damaged: {restic._tail(said)}", kind="corrupt")
    raise failed


def _read_copy(
    restic: Restic,
    request: dict[str, Any],
    item: dict[str, Any],
    what: str,
    expect: dict[str, Any],
    folder: Path,
    checked: list[str],
) -> int:
    """The copy itself against what was recorded of it; returns its size."""
    snapshot = str(item["id"])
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
        if size < int(expect.get("bytes") or 0):  # also of copies without a recorded tree
            raise OffsiteError("the copy lacks data it was saved with", kind="lacking")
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
    return size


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
    items = _listed(restic, group)
    found = [i for i in items if i.get("id") == snapshot]
    if not found and what == "app":
        found = [i for i in items if f"backup={request.get('backup')}" in (i.get("tags") or [])]
    if not found and what == "state" and expect.get("name"):
        found = [i for i in items if _holds(restic, str(i.get("id")), str(expect["name"]))]
    if len(found) != 1:
        raise OffsiteError("the copy is not in the storage any more", kind="gone")
    item = found[0]
    snapshot = _need(_FULL, item.get("id"), "the copy")
    # A repair writes the copy anew without what was lost: another tree than the one sent.
    tree = str(expect.get("tree") or "")
    if tree and item.get("tree") != tree:
        raise OffsiteError("the copy lacks data it was saved with", kind="lacking")
    checked: list[str] = []
    # 1. the storage itself: the repository's structure, and for a backup `sample` percent
    # of its data, every hash checked. A copy of the state is read whole below, by restore.
    subset: list[str] = []
    if what == "app":
        subset = ["--read-data"] if sample >= 100 else [f"--read-data-subset={sample}%"]
    done = restic("check", *subset, check=False)
    store: list[str] | None = None
    damaged = False
    if done.returncode != 0:
        said = f"{done.stdout}\n{done.stderr}"
        refused = OffsiteError(_last_lines(done.stderr or done.stdout), kind="corrupt")
        if not (_DAMAGED.search(said) and not _NOT_REACHED.search(said)):
            raise refused
        # The storage is damaged; whether this copy is, only reading all of it says.
        damaged, store = True, affected(restic, said)
    else:
        checked.append("repository" if not subset else f"repository, data {sample}%")
    try:
        if damaged and what == "app":
            if snapshot in (store or []):  # its data is what was found bad: no need to try
                raise OffsiteError("its data was found bad", kind="corrupt")
            _read_whole(restic, snapshot, int(expect.get("bytes") or 0))
            checked.append("every file read")
        size = _read_copy(restic, request, item, what, expect, folder, checked)
    except OffsiteError as exc:
        if not damaged or not (exc.kind in ("corrupt", "damaged") or exc.gone):
            raise
        said = str(exc).removeprefix("the copy may be damaged: ")
        refused = OffsiteError(f"the copy may be damaged: {said}", kind="corrupt")
        refused.damage = {"affected": sorted({*(store or []), snapshot})}
        raise refused from exc
    marked = _mark_verified(restic, snapshot, group) if request.get("protect", True) else snapshot
    return {
        "snapshot": marked,
        "verified_at": datetime.now(UTC).isoformat(),
        "sample": sample if what == "app" else 100,
        "checked": checked,
        "bytes": size,
        **({"store_damaged": {"affected": store}} if damaged else {}),
    }


def _holds(restic: Restic, snapshot: str, name: str) -> bool:
    found = _state_file(restic, snapshot)
    return found is not None and found["name"] == name


def handle(
    request: dict[str, Any],
    run: Callable[..., Any] | None = None,
    agent: Callable[[Path, str], contextlib.AbstractContextManager[None]] = login_agent,
) -> dict[str, Any]:
    """One request as the service sends it: the secrets travel inside it."""
    rest = {k: v for k, v in request.items() if k not in ("target", "secrets")}
    target = dict(request.get("target") or {})
    secrets = dict(request.get("secrets") or {})
    return perform(target, secrets, rest, run or _RUN.get(), agent)


REACH_S = 15
_ASKED_AGAIN_S = (5, 5)  # a server being restarted is not given up at once
# What copies to or from a location: not begun where it does not answer.
_NEEDS_AN_ANSWER = ("push", "state", "verify", "fetch")
_PORTS = {"sftp": 22, "https": 443, "http": 80}


def reach(target: dict[str, Any]) -> bool | None:
    """Whether the server of a location answers at its address. One connection that is
    closed again: no sign-in, so no provider locks an account over it, and no restic,
    so nothing of a running copy is touched. None where that says nothing: the address
    is inside a sealed remote, or web traffic goes through a proxy."""
    kind = target.get("kind")
    if kind == "sftp":
        host, port = target.get("host"), target.get("port") or _PORTS["sftp"]
    elif kind in ("s3", "rest", "webdav"):
        if any(
            os.environ.get(n) for n in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
        ):
            return None
        url = urlsplit(str(target.get("endpoint") or target.get("url") or ""))
        host, port = url.hostname, url.port or _PORTS.get(url.scheme, 443)
    else:
        return None
    try:
        with socket.create_connection((_host(host), _port(port, 0)), timeout=REACH_S):
            return True
    except OSError:
        return False


def _must_answer(target: dict[str, Any]) -> None:
    """Give a location that does not answer up within a minute, before restic is asked:
    restic goes on trying a silent server for a quarter of an hour."""
    for pause in (*_ASKED_AGAIN_S, None):
        if reach(target) is not False:
            return
        if pause:
            _sleep(pause)
    raise OffsiteError("the storage does not answer", kind="unreachable")


def perform(
    target: dict[str, Any],
    secrets: dict[str, str],
    request: dict[str, Any],
    run: Callable[..., Any] = subprocess.run,
    agent: Callable[[Path, str], contextlib.AbstractContextManager[None]] = login_agent,
    ensure: Callable[[], str] = rclone_remote.ensure,
) -> dict[str, Any]:
    """Run one operation (`request["op"]`). The secrets are kept apart from everything
    that is written to a file, except the private rclone config of this operation. When
    rclone changed that remote, the answer (or the refusal) carries it as `remote`."""
    operation = request.get("op")
    if operation not in OPERATIONS:
        raise OffsiteError("unknown operation")
    if operation == "reach":
        return {"reached": reach(target)}
    if operation in _NEEDS_AN_ANSWER:
        _must_answer(target)
    deadline = _clock() + CHECK_DEADLINE if operation == "check" else None
    kind = target.get("kind")
    with tempfile.TemporaryDirectory(prefix="opstend-offsite-") as folder:
        private = Path(folder)
        if operation == "sign-in":
            return sign_in(target, secrets, private, run, ensure)
        through_rclone = kind in RCLONE_KINDS
        if operation == "about" and not through_rclone:
            raise OffsiteError("free space is known only for storage reached through rclone")
        repo, env, options = repository(
            target, secrets, private, run=run, ensure=lambda: _pinned(ensure)
        )
        given = _remote_now(private) if through_rclone else None
        key = str(secrets.get("ssh_key", ""))
        try:
            with agent(private, key) if kind == "sftp" else contextlib.nullcontext():
                restic = Restic(repo, env, options, run, rclone=through_rclone, deadline=deadline)
                if operation == "state-fetch":
                    answer = fetch_state(restic, request, private)
                elif operation == "audit":
                    try:
                        answer = push_audit(restic, request, private)
                    except OffsiteError as exc:  # its words reach a job's page
                        message = _without_logins(str(exc), secrets)
                        raise OffsiteError(message, kind=exc.kind) from None
                elif operation == "verify":
                    answer = verify(restic, request, private)
                elif operation == "about":
                    answer = about(options, private, run)
                else:
                    answer = _operate(restic, str(operation), request)
        except OffsiteError as exc:
            exc.remote = _changed(private, given)
            raise
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            # A long push can time out after rclone rotated the token: keep it.
            if not (remote := _changed(private, given)):
                raise
            failed = OffsiteError(str(exc)[:600])
            failed.remote = remote
            raise failed from exc
        if remote := _changed(private, given):
            answer = {**answer, "remote": remote}
        return answer


def about(options: list[str], private: Path, run: Callable[..., Any]) -> dict[str, Any]:
    """Free and total space of the remote, as `rclone about --json` tells. The program is
    the pinned one `repository` put into the options; the config is the private file."""
    program = next(o for o in options if o.startswith("rclone.program=")).split("=", 1)[1]
    done = run(
        [program, "about", "--json", f"{REMOTE_NAME}:"],
        env=_rclone_env(private / RCLONE_CONF),
        capture_output=True,
        text=True,
        timeout=ABOUT_TIMEOUT,
        check=False,
    )
    if done.returncode != 0:
        kind = "signin" if any(s in done.stderr.lower() for s in _SIGNIN_SIGNS) else ""
        raise OffsiteError(_last_lines(done.stderr), kind=kind)
    try:
        found = json.loads(done.stdout)
        total = int(found["total"])
        free = int(found["free"]) if "free" in found else total - int(found["used"])
    except (ValueError, KeyError, TypeError) as exc:
        raise OffsiteError("this storage does not tell how much space is free") from exc
    return {"free_bytes": max(free, 0), "total_bytes": total}


def _operate(restic: Restic, operation: str, request: dict[str, Any]) -> dict[str, Any]:
    if operation == "check":
        created = ready(restic, request)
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
    if operation == "sound":
        return {"held": unsound(restic)}
    return forget(restic, request)


# Seconds restic and rclone get to end by themselves (they remove their lock at the
# storage) before they are killed. The agent kills everything after 10 seconds
# (`agent_commands.GRACE`), which would lose a token renewed meanwhile.
END_WITHIN = 5.0


def _alone() -> None:
    """In the started program, before it begins: it ends with this command also when that
    is killed, and hears the interrupt."""
    ctypes.CDLL(None).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
    signal.signal(signal.SIGINT, signal.SIG_DFL)


class Ending:
    """An operation that SIGTERM ends: the job that wanted it was ended. Nothing new
    starts, what runs is given `END_WITHIN` seconds, and the operation then fails as any
    other does: the private folder goes, and a renewed remote goes back."""

    def __init__(self) -> None:
        self.asked = False
        self.running: list[Any] = []
        self.under: list[int] = []  # what they had started when asked

    def ask(self, *_: Any) -> None:
        if self.asked:
            return  # a second one changes nothing: the end is under way
        self.asked = True
        for process in self.running:
            # Noted now: once its parent is gone, a process no longer says whose it was.
            self.under += _descendants(process.pid)
            process.send_signal(signal.SIGINT)
        signal.setitimer(signal.ITIMER_REAL, END_WITHIN)

    def kill(self, *_: Any) -> None:
        under = [*self.under]
        for process in self.running:
            under += _descendants(process.pid)
        for pid in under:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        for process in self.running:
            process.kill()

    def run(
        self,
        argv: list[str],
        *,
        capture_output: bool = False,
        input: str | None = None,
        timeout: float | None = None,
        check: bool = False,
        **kw: Any,
    ) -> subprocess.CompletedProcess[Any]:
        """`subprocess.run`, for a program that `ask` can end."""
        if self.asked:
            return subprocess.CompletedProcess(argv, 130, "", "ended")
        if capture_output:
            kw |= {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
        if input is not None:
            kw["stdin"] = subprocess.PIPE
        # A group of its own: what the agent sends the command's group would end the ssh
        # under restic too, and restic could not remove its lock. Only restic is told,
        # with SIGINT: restic 0.16 takes its lock away on that one alone.
        with subprocess.Popen(argv, process_group=0, preexec_fn=_alone, **kw) as process:
            self.running.append(process)
            try:
                if self.asked:  # asked while it started
                    process.send_signal(signal.SIGINT)
                out, err = process.communicate(input, timeout=timeout)
            except BaseException:
                process.kill()
                process.wait()
                raise
            finally:
                self.running.remove(process)
        code = process.returncode
        if self.asked and code == 0:
            code = 130
        if check and code:
            raise subprocess.CalledProcessError(code, argv, out, err)
        return subprocess.CompletedProcess(argv, code, out, err)


def _descendants(pid: int) -> list[int]:
    """The processes started by `pid`, and by those: restic starts rclone."""
    children: dict[int, list[int]] = {}
    for entry in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError, ValueError, IndexError):
            parent = int((entry / "stat").read_text().rpartition(")")[2].split()[1])
            children.setdefault(parent, []).append(int(entry.name))
    found: list[int] = []
    todo = [pid]
    while todo:
        for child in children.get(todo.pop(), []):
            found.append(child)
            todo.append(child)
    return found


# How `handle` runs programs: the command puts `Ending.run` here.
_RUN: ContextVar[Callable[..., Any]] = ContextVar("offsite_run", default=subprocess.run)


def cli() -> int:
    """`opstend offsite`: one request as a line of JSON on stdin."""
    if threading.current_thread() is not threading.main_thread():
        return _answer()  # no signals there; the command itself runs in the main one
    ending = Ending()
    before = (
        signal.signal(signal.SIGTERM, ending.ask),
        signal.signal(signal.SIGALRM, ending.kill),
    )
    token = _RUN.set(ending.run)
    try:
        return _answer()
    finally:
        _RUN.reset(token)
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGTERM, before[0])
        signal.signal(signal.SIGALRM, before[1])


def _answer() -> int:
    try:
        request = json.loads(sys.stdin.readline())
        if request.get("op") != "sign-in":  # signing in needs rclone only
            ensure_restic()
        answer = handle(request)
    except (OffsiteError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print(str(exc)[:600], file=sys.stderr)
        kind, remote = getattr(exc, "kind", ""), getattr(exc, "remote", "")
        if kind or remote:
            refusal: dict[str, Any] = {"refused": kind}
            if damage := getattr(exc, "damage", None):
                refusal["damage"] = damage
            if remote:  # a rotated token, kept even though the operation failed
                refusal["remote"] = remote
            print(json.dumps(refusal))
        return 1
    print(json.dumps(answer))
    return 0
