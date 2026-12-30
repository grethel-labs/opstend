"""Prepare a Linux host for isolated containers (run as root by the agent).

Idempotent: installs Podman when it is missing, creates the unprivileged
``containers`` system user and gives it a subordinate ID range, so every
container runs in its own user namespace (``--userns=auto``) and root inside a
container is an unprivileged user on the host.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Iterator, Sequence
from enum import IntEnum
from pathlib import Path

from opstend import packages

USER = "containers"
# 2^31 .. 2^32-1: far above regular users; --userns=auto carves per-container slices from it.
RANGE = (2147483647, 2147483648)

# Podman and the name service for its networks. Without aardvark-dns the containers of
# one application cannot find each other by name - and some distributions only
# recommend it, so it is asked for by name.
PACKAGES = ["podman", "aardvark-dns"]
INSTALL = [
    ("apt-get", ["apt-get", "install", "-y", "--no-install-recommends"]),
    ("dnf", ["dnf", "install", "-y"]),
    ("zypper", ["zypper", "--non-interactive", "install"]),
    ("apk", ["apk", "add", "--no-cache"]),
    ("pacman", ["pacman", "-S", "--noconfirm", "--needed"]),
]
# How long apt waits for the package manager's lock: right after a machine's first boot
# unattended-upgrades often holds it for minutes (seen on Ubuntu 24.04). Older apt ignores
# the option.
LOCK_WAIT_S = 600
APT_LOCK = ["-o", f"DPkg::Lock::Timeout={LOCK_WAIT_S}"]
# Where distributions put it.
DNS_PATHS = [
    Path(p) / "aardvark-dns"
    for p in ("/usr/lib/podman", "/usr/libexec/podman", "/usr/local/lib/podman", "/usr/bin")
]


# APT's line for a refused Proxmox enterprise repository (401 without a subscription).
PROXMOX_REFUSED = re.compile(
    rb"https://enterprise\.proxmox\.com/\S*\s+401\s+Unauthorized", re.IGNORECASE
)


class PackageFailure(IntEnum):
    """Exit statuses carried through the root agent for prepare-containers only."""

    REPOSITORY_ACCESS = 20
    REPOSITORY_REFRESH = 21
    INSTALL = 22
    NO_MANAGER = 23
    # Proxmox's enterprise repository refused: a Proxmox VE without a subscription.
    PROXMOX_SUBSCRIPTION = 24
    # Not a package: AppArmor refuses containers network sockets under every profile.
    SOCKETS_REFUSED = 25
    # nft (the firewall around applications) is missing and could not be installed.
    FIREWALL = 26
    # Another installation holds the package manager: it is waited for, nothing is wrong.
    BUSY = 27


class PackagePreparationError(RuntimeError):
    def __init__(self, failure: PackageFailure) -> None:
        super().__init__(failure.name)
        self.failure = failure


PACKAGE_LIMIT = 3600.0  # seconds one of these package runs may take


def _run(argv: list[str]) -> None:
    """Run a command; its error output stays with the error (`CalledProcessError.stderr`)."""
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C"}
    if argv[0] == "apt-get":
        argv = [argv[0], *APT_LOCK, *argv[1:]]
    if os.geteuid() == 0 and packages.changes_packages(argv):
        # As the agent's own runs: not cut off by a restart of the agent that started
        # this command, and a computer left half installed is finished first.
        if (done := packages.run_to_end(argv, env, PACKAGE_LIMIT)) is not None:
            if done.code:
                raise subprocess.CalledProcessError(done.code, argv, stderr=done.stderr.encode())
            return
    subprocess.run(argv, check=True, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


# One preparation of this computer at a time: `apt-get update` does not wait for the
# lock of a second one. The kernel drops it with the process, however that ends.
PREPARE_LOCK = Path("/run/opstend-packages.lock")
# What the package managers say (in the C locale) when somebody else holds their lock.
# zypper says it with its exit status; dnf waits by itself.
BUSY_SAID = re.compile(
    rb"Could not get lock|Unable to acquire the dpkg frontend lock|[Uu]nable to lock database"
    rb"|Failed to obtain the transaction lock|can't create transaction lock"
)
ZYPPER_LOCKED = 7
BUSY_PAUSE = 5.0
# What rpm locks while it changes packages. dnf 5 fails at once on it and says why only
# in its own log, so the lock itself is looked at.
RPM_LOCKS = (Path("/usr/lib/sysimage/rpm/.rpm.lock"), Path("/var/lib/rpm/.rpm.lock"))


def rpm_writing(locks: Sequence[Path] = RPM_LOCKS) -> bool:
    """Whether somebody changes rpm packages. Only looks, and only for a writer: a
    query holds a read lock."""
    asked = struct.pack("hhqqi0q", fcntl.F_RDLCK, os.SEEK_SET, 0, 0, 0)
    for path in locks:
        try:
            with path.open("rb") as f:
                answer = fcntl.fcntl(f, fcntl.F_GETLK, asked)
        except OSError:
            continue
        if struct.unpack_from("h", answer)[0] != fcntl.F_UNLCK:
            return True
    return False


def in_use() -> bool:
    """Whether dpkg, apk or rpm is at work on this computer right now."""
    return packages.lock_held() or rpm_writing()


@contextlib.contextmanager
def only_one() -> Iterator[None]:
    """Change this computer's packages only when nobody else does: not another
    preparation by OpsTend, not the system's own updates or a person (`BUSY`). No lock
    is ever removed."""
    try:
        held = PREPARE_LOCK.open("a")
    except OSError:  # no /run to write to: the package manager's own locks still hold
        held = None
    try:
        if held is not None:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise PackagePreparationError(PackageFailure.BUSY) from None
        if in_use():
            raise PackagePreparationError(PackageFailure.BUSY)
        yield
    finally:
        if held is not None:
            held.close()


def patiently[T](call: Callable[[], T], limit: float = LOCK_WAIT_S) -> T:
    """`call`, again for as long as somebody else is installing, at most `limit` seconds.
    For callers with no job to tell; a job waits in `workloads.manager`."""
    deadline = time.monotonic() + limit
    while True:
        try:
            return call()
        except PackagePreparationError as exc:
            if exc.failure != PackageFailure.BUSY or time.monotonic() >= deadline:
                raise
        time.sleep(BUSY_PAUSE)


def _locked_out(tool: str, exc: Exception) -> bool:
    if not isinstance(exc, subprocess.CalledProcessError):
        return False
    if tool == "zypper" and exc.returncode == ZYPPER_LOCKED:
        return True
    return bool(BUSY_SAID.search(exc.stderr or b""))


def has_container_dns() -> bool:
    return any(path.exists() for path in DNS_PATHS) or bool(shutil.which("aardvark-dns"))


def install(wanted: list[str], failure: PackageFailure = PackageFailure.INSTALL) -> str:
    """Install `wanted` with the host's package manager (`INSTALL`). A failed install
    raises `failure`; a host without a known package manager `NO_MANAGER`."""
    for tool, argv in INSTALL:
        if shutil.which(tool):
            with only_one():
                if tool == "apt-get":
                    try:
                        _run(["apt-get", "update", "-q"])
                    except subprocess.CalledProcessError as exc:
                        if _locked_out(tool, exc):
                            raise PackagePreparationError(PackageFailure.BUSY) from None
                        # apt runs in the C locale. Keep only the classification: stderr
                        # can contain private repository URLs and authentication details.
                        denied = re.search(
                            rb"\b(?:401\s+Unauthorized|403\s+Forbidden)\b",
                            exc.stderr or b"",
                            re.IGNORECASE,
                        )
                        reason = (
                            PackageFailure.PROXMOX_SUBSCRIPTION
                            if denied and PROXMOX_REFUSED.search(exc.stderr or b"")
                            else PackageFailure.REPOSITORY_ACCESS
                            if denied
                            else PackageFailure.REPOSITORY_REFRESH
                        )
                        raise PackagePreparationError(reason) from None
                    except OSError:
                        raise PackagePreparationError(PackageFailure.REPOSITORY_REFRESH) from None
                try:
                    _run([*argv, *wanted])
                except (subprocess.CalledProcessError, OSError) as exc:
                    if _locked_out(tool, exc) or (tool == "dnf" and rpm_writing()):
                        raise PackagePreparationError(PackageFailure.BUSY) from None
                    raise PackagePreparationError(failure) from None
                return f"{' and '.join(wanted)} installed"
    raise PackagePreparationError(PackageFailure.NO_MANAGER)


def ensure_podman() -> str:
    present = bool(shutil.which("podman"))
    if present and has_container_dns():
        return "podman present"
    return install(["aardvark-dns"] if present else PACKAGES)


# Commands OpsTend runs on a host with containers, and the package that brings each on
# every supported distribution. Minimal images lack them (openSUSE Leap's has no nft).
TOOLS = {"nft": "nftables"}


def ensure_tools() -> str:
    """Install the packages of the `TOOLS` the host lacks. Raises `FIREWALL` when they
    cannot be installed or are still missing afterwards."""
    missing = [package for command, package in TOOLS.items() if not shutil.which(command)]
    if not missing:
        return f"{', '.join(TOOLS)} present"
    try:
        said = install(missing, PackageFailure.FIREWALL)
    except PackagePreparationError as exc:
        if exc.failure == PackageFailure.NO_MANAGER:
            raise PackagePreparationError(PackageFailure.FIREWALL) from None
        raise
    if any(not shutil.which(command) for command in TOOLS):
        raise PackagePreparationError(PackageFailure.FIREWALL)
    return said


def ensure_user() -> str:
    try:
        import pwd

        pwd.getpwnam(USER)
        return "user present"
    except KeyError:
        pass
    if shutil.which("useradd"):
        _run(["useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin", USER])
    else:  # busybox (Alpine)
        _run(["adduser", "-S", "-D", "-H", "-s", "/sbin/nologin", USER])
    return "user created"


def gives_id_ranges(uid_map: str, gid_map: str, subuid: str, subgid: str) -> bool:
    """Whether Podman can give a container user ids of its own here. It cannot on a
    machine that is itself a container with only some of the ids (an unprivileged LXC)
    unless root was given a range among them in /etc/subuid and /etc/subgid."""

    def one(mapping: str, ranges: str) -> bool:
        mapped = [(int(a), int(n)) for a, _b, n in (ln.split() for ln in mapping.splitlines())]
        if not mapped or (0, 4294967295) in mapped:  # every id there is: a whole machine
            return True
        for line in ranges.splitlines():
            parts = line.strip().split(":")
            if (
                len(parts) != 3
                or parts[0] not in ("root", "0")
                or not all(x.isdigit() for x in parts[1:])
            ):
                continue
            first, last = int(parts[1]), int(parts[1]) + int(parts[2]) - 1
            if all(any(a <= i < a + n for a, n in mapped) for i in (first, last)):
                return True
        return False

    return one(uid_map, subuid) and one(gid_map, subgid)


# The least ids application containers need, and what a range that is widened gets where
# there is room: several containers, without taking what later accounts may be given.
ENOUGH_IDS = 65536
WIDENED_IDS = 16 * ENOUGH_IDS
ALL_IDS = 4294967295  # the last id there is, plus one (4294967295 itself is no id)

WIDEN_FEATURE = "id-range-widen"  # this OpsTend has that command

Widening = dict[str, list[int]]  # "subuid"/"subgid" -> [first id, old count, new count]


class RangeChanged(Exception):
    """The files are not as they were when the change was approved."""


def _entries(text: str) -> list[tuple[str, int, int]] | None:
    """The lines of /etc/subuid or /etc/subgid; None when one of them cannot be read."""
    found = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(":")
        if len(parts) != 3 or not (parts[1].isdecimal() and parts[2].isdecimal()):
            return None
        found.append((parts[0], int(parts[1]), int(parts[2])))
    return found


def widenings(subuid: str, subgid: str, uid_map: str, gid_map: str) -> Widening:
    """What would make a too small range of the containers user large enough. A range
    keeps its first id (the files of applications belong to ids counted from it) and
    reaches into no other line of either file, nor out of the ids the machine has.
    Empty when nothing is too small, or when it cannot be done safely: then a person
    has to look."""
    files = {"subuid": _entries(subuid), "subgid": _entries(subgid)}
    others = [e for entries in files.values() for e in entries or [] if e[0] != USER]
    found: Widening = {}
    for (name, entries), mapping in zip(files.items(), (uid_map, gid_map), strict=True):
        if entries is None or None in files.values():
            return {}
        own = [e for e in entries if e[0] == USER]
        if sum(count for _, _, count in own) >= ENOUGH_IDS:
            continue
        if len(own) != 1:
            return {}
        _, first, count = own[0]
        have = [(int(a), int(n)) for a, _b, n in (ln.split() for ln in mapping.splitlines())]
        # Where the ids the machine has end, from the first one on.
        end = next((min(a + n, ALL_IDS) for a, n in have if a <= first < a + n), 0)
        if any(start <= first < start + n for _, start, n in others):
            return {}
        end = min([end, *(start for _, start, n in others if start > first and n)])
        wanted = RANGE[1] if first == RANGE[0] else WIDENED_IDS
        new = min(wanted, end - first)
        if new < ENOUGH_IDS:
            return {}
        found[name] = [first, count, new]
    return found


def _accounts() -> list[int]:
    """Every user and group id that belongs to an account this computer knows."""
    import grp
    import pwd

    return [u.pw_uid for u in pwd.getpwall()] + [g.gr_gid for g in grp.getgrall()]


def widen(
    expected: Widening,
    etc: Path = Path("/etc"),
    proc: Path = Path("/proc/self"),
    accounts: Callable[[], list[int]] = _accounts,
) -> list[str]:
    """Write the approved widening, and only that: it is worked out again from the files
    as they are now."""
    texts = {
        name: (etc / name).read_text() if (etc / name).exists() else ""
        for name in ("subuid", "subgid")
    }
    maps = [(proc / name).read_text() for name in ("uid_map", "gid_map")]
    now = widenings(texts["subuid"], texts["subgid"], *maps)
    changes: dict[str, str] = {}
    ids: list[int] | None = None
    for name, change in expected.items():
        if name not in texts or len(change) != 3:
            raise RangeChanged(name)
        first, old, new = change
        lines = texts[name].splitlines(keepends=True)
        if any(line.strip() == f"{USER}:{first}:{new}" for line in lines):
            continue  # already so
        if now.get(name) != change:
            raise RangeChanged(name)
        ids = accounts() if ids is None else ids
        if any(first + old <= i < first + new for i in ids):
            raise RangeChanged(name)
        changes[name] = "".join(
            f"{USER}:{first}:{new}\n" if line.strip() == f"{USER}:{first}:{old}" else line
            for line in lines
        )
    for name, text in changes.items():
        temporary = etc / f"{name}.opstend"
        temporary.write_text(text)
        temporary.chmod(0o644)
        os.replace(temporary, etc / name)
    return [f"{name} widened" for name in changes] or ["ranges as wanted"]


def ensure_range(path: Path) -> str:
    lines = path.read_text().splitlines() if path.exists() else []
    if any(line.split(":", 1)[0] == USER for line in lines):
        return f"{path.name} present"
    with path.open("a") as fh:
        fh.write(f"{USER}:{RANGE[0]}:{RANGE[1]}\n")
    path.chmod(0o644)
    return f"{path.name} added"


PROFILE = "opstend-containers"
APPARMOR_DIR = Path("/etc/apparmor.d")
APPARMOR_ENABLED = Path("/sys/module/apparmor/parameters/enabled")
CONTAINERS_CONF = Path("/etc/containers/containers.conf.d/50-opstend-apparmor.conf")


# The policy ABI the profile is written for. Without one, the parser compiles against
# the features its distribution pins (Debian 13: /usr/share/apparmor-features), and a
# newer kernel (7.0, as Proxmox VE ships it) then mediates AF_UNIX sockets that such a
# profile cannot allow: every socketpair() in a container fails with EACCES.
ABI = "abi/4.0"


def apparmor_profile(abi: bool = True, entered: bool = False) -> str:
    """Podman's default container profile plus the signals it forgets.

    Where the runtime has an AppArmor profile of its own (Debian 13, Ubuntu 24.04 and
    newer), containers started with no-new-privileges carry both labels. Podman's
    profile only allows signals to itself, so tools that switch users by signalling
    their threads (gosu, used by Postgres, MariaDB and many others) wait forever.
    The two extra rules name exactly that combined label. Nothing else is relaxed.
    AppArmor writes the parts of a combined label in alphabetical order.

    `abi` names the policy ABI 4.0 (`ABI`), so that "network," and "unix," allow local
    sockets on kernels that mediate them; ABI 4.0 also mediates POSIX message queues,
    which "mqueue," allows as before. A parser older than 4.0 knows neither.
    """
    combined = [f"crun//&{PROFILE}", f"{PROFILE}//&runc"]
    if entered:  # see RUNTIME_PROFILE; the runtime itself is in it, without a stack
        combined.append(f"{PROFILE}//&{RUNTIME_PROFILE}")
    extra = "".join(
        f"  signal (send,receive) peer={label},\n  ptrace (trace,read) peer={label},\n"
        for label in combined
    )
    head = f"abi <{ABI}>,\n" if abi else ""
    queues = "  mqueue,\n" if abi else ""
    runtime = f"  signal (receive) peer={RUNTIME_PROFILE},\n" if entered else ""
    return f"""# Written by OpsTend (opstend prepare-containers). Changes are overwritten.
{head}#include <tunables/global>

profile {PROFILE} flags=(attach_disconnected,mediate_deleted) {{
  #include <abstractions/base>

  network,
  unix,
{queues}  capability,
  file,
  umount,

  signal (receive) peer=unconfined,
{runtime}  signal (send,receive) peer={PROFILE},
  ptrace (trace,read) peer={PROFILE},
{extra}  signal (receive) peer={{/usr/bin/,/usr/sbin/,}}runc,
  signal (receive) peer={{/usr/bin/,/usr/sbin/,}}crun*,
  signal (receive) set=(int, quit, kill, term) peer={{/usr/bin/,/usr/sbin/,}}podman,

  deny @{{PROC}}/* w,
  deny @{{PROC}}/{{[^1-9],[^1-9][^0-9],[^1-9s][^0-9y][^0-9s],[^1-9][^0-9][^0-9][^0-9]*}}/** w,
  deny @{{PROC}}/sys/[^k]** w,
  deny @{{PROC}}/sys/kernel/{{?,??,[^s][^h][^m]**}} w,
  deny @{{PROC}}/sysrq-trigger rwklx,
  deny @{{PROC}}/kcore rwklx,

  deny mount,

  deny /sys/[^f]*/** wklx,
  deny /sys/f[^s]*/** wklx,
  deny /sys/fs/[^c]*/** wklx,
  deny /sys/fs/c[^g]*/** wklx,
  deny /sys/fs/cg[^r]*/** wklx,
  deny /sys/firmware/** rwklx,
  deny /sys/kernel/security/** rwklx,
}}
"""


# The runtimes that may have a profile of their own in the apparmor package. Containers
# start with no-new-privileges, so the kernel stacks that profile with OpsTend's.
RUNTIMES = ("crun", "runc")
# The exit status of `SOCKET_PROBE` when the kernel refused a socket.
REFUSED = 13
# Run under a container's label: may it open the sockets applications need (streams, and
# datagrams for name lookups)? Families the host lacks (IPv6 switched off) are no refusal.
SOCKET_PROBE = f"""import socket, sys
try:
    for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            try:
                socket.socket(family, kind).close()
            except PermissionError:
                raise
            except OSError:
                pass
    for end in socket.socketpair():
        end.close()
except PermissionError:
    sys.exit({REFUSED})
"""
# Enters the label for the next program, then runs the check as that program.
_ENTER = """import os, sys
path = "/proc/self/attr/apparmor/exec"
if not os.path.exists(path):
    path = "/proc/self/attr/exec"
with open(path, "w") as fh:
    fh.write("exec " + sys.argv[1])
os.execv(sys.executable, [sys.executable, "-I", "-S", "-c", sys.argv[2]])
"""


def sockets_allowed(label: str) -> bool | None:
    """Whether a process under the AppArmor `label` may open inet, inet6 and local
    sockets: the label a container gets, tried with this host's own Python before any
    container starts. None when it cannot be checked (no such label, no AppArmor)."""
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-S", "-c", _ENTER, label, SOCKET_PROBE],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode == 0:
        return True
    return False if done.returncode == REFUSED else None


def container_labels(apparmor_dir: Path, profile: str) -> list[str]:
    """The labels containers under `profile` carry: stacked with the runtime's own profile
    where the apparmor package has one."""
    return [f"{rt}//&{profile}" for rt in RUNTIMES if (apparmor_dir / rt).exists()] or [profile]


def kernel_release() -> str:
    return os.uname().release


def _load_working(
    path: Path,
    write: Callable[[bool], str],
    labels: list[str],
    abi_known: bool,
    load: Callable[[list[str]], None],
    probe: Callable[[str], bool | None],
) -> bool | None:
    """Write and load the profile at `path`, first for ABI 4.0 where the parser knows it,
    then without an ABI, and keep the first under which every label may open sockets.

    Ubuntu 24.04's kernel (6.8) refuses inet sockets to the stack of `crun` and a profile
    written for ABI 4.0, and allows them without an ABI; Debian 13 with a 7.0 kernel
    needs ABI 4.0 for local sockets (Debian pins older features for profiles without
    one). Returns whether ABI 4.0 was kept, None when no profile lets containers open
    sockets (the last one tried stays loaded). Raises OSError or CalledProcessError when
    the parser refuses the profile.

    Every refused attempt leaves a denial in the kernel log, and this runs before every
    deployment: a profile written without ABI 4.0 says under which kernel ABI 4.0 was
    refused, and on that kernel it is tried first."""
    refused = f"# ABI 4.0 refused sockets to containers under kernel {kernel_release()}.\n"
    remembered = abi_known and path.exists() and path.read_text().startswith(refused)
    order = ([False, True] if remembered else [True, False]) if abi_known else [False]
    for abi in order:
        path.write_text((refused if remembered and not abi else "") + write(abi))
        path.chmod(0o644)
        load(["apparmor_parser", "--replace", str(path)])
        if all(probe(label) is not False for label in labels):
            return abi
        remembered = remembered or abi
    return None


def ensure_confinement(
    apparmor_dir: Path = APPARMOR_DIR,
    enabled: Path = APPARMOR_ENABLED,
    config: Path = CONTAINERS_CONF,
    load: Callable[[list[str]], None] = _run,
    probe: Callable[[str], bool | None] = sockets_allowed,
) -> str:
    """Give containers on affected hosts a profile under which user switching works, and
    under which they may open network sockets (`_load_working`)."""
    affected = any((apparmor_dir / runtime).exists() for runtime in RUNTIMES)
    if not (enabled.exists() and enabled.read_text().startswith("Y") and affected):
        return "container confinement unchanged"
    profile = apparmor_dir / PROFILE
    before = profile.read_text() if profile.exists() else None
    abi_known = (apparmor_dir / ABI).exists()
    try:
        # Also after every boot: apparmor.service loads the directory before containers start.
        kept = _load_working(
            profile,
            lambda abi: apparmor_profile(abi=abi, entered=entry_wanted(apparmor_dir)),
            container_labels(apparmor_dir, PROFILE),
            abi_known,
            load,
            probe,
        )
    except (OSError, subprocess.CalledProcessError):
        profile.unlink(missing_ok=True)
        config.unlink(missing_ok=True)
        return "AppArmor profile could not be loaded; Podman's default stays"
    if kept is None:
        raise PackagePreparationError(PackageFailure.SOCKETS_REFUSED)
    unchanged = before == profile.read_text() and config.exists()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.parent.chmod(0o755)  # the agent's umask would hide it from rootless Podman
    config.write_text(
        "# Written by OpsTend (opstend prepare-containers).\n"
        f'[containers]\napparmor_profile = "{PROFILE}"\n'
    )
    config.chmod(0o644)
    said = "AppArmor profile present" if unchanged else "AppArmor profile installed"
    if abi_known and not kept:
        said += " without ABI 4.0, under which this kernel refuses sockets to containers"
    return said


NESTED_PROFILE = "opstend-nested"
NESTED_MODULE = "opstend-nested.conf"
MODULES_DIR = Path("/etc/containers/containers.conf.modules")
# File systems the kernel lets a process mount inside a user namespace of its own; a
# container's own namespace without capabilities cannot mount at all.
NESTED_FILESYSTEMS = "tmpfs,proc,sysfs,devpts,mqueue,cgroup2"
NESTED_FLAGS = "rw,ro,nosuid,nodev,noexec,relatime,strictatime,noatime,nodiratime,silent"


def nested_profile(abi: bool = True, entered: bool = False) -> str:
    """The profile of a part that starts containers of its own
    (`ServiceSpec.nested_containers`): that of every container, plus what its inner
    containers need. It may make user namespaces, and mount inside them what a
    container is made of: its own /proc, /sys, /dev/pts and tmpfs, bind mounts and their
    propagation, and its root (pivot_root). The rules without a file system type also
    let it mount any other kind the kernel allows there (docs/security.md). Writes to /proc and /sys of the part
    itself, the kernel's memory and the sysrq trigger stay denied. The kernel allows
    these mounts only in a user namespace of the part's own, never on the host.
    """
    text = apparmor_profile(abi, entered).replace(PROFILE, NESTED_PROFILE)
    allowed = (
        "  # The inner containers: their user namespaces and what they mount in them.\n"
        + ("  userns,\n" if abi else "")
        + f"  mount fstype=({NESTED_FILESYSTEMS}) options in ({NESTED_FLAGS}),\n"
        f"  mount options in ({NESTED_FLAGS},bind,rbind),\n"
        f"  mount options in ({NESTED_FLAGS},remount,bind),\n"
        "  mount options in (rw,move),\n"
        # "silent" only keeps the kernel's log quiet; bubblewrap sets it with every mount.
        "  mount options in (rw,silent,rprivate,private,rslave,slave,rshared,shared,"
        "unbindable,runbindable),\n"
        "  pivot_root,\n"
    )
    return text.replace("  deny mount,\n", allowed)


def ensure_nested_confinement(
    apparmor_dir: Path = APPARMOR_DIR,
    enabled: Path = APPARMOR_ENABLED,
    modules: Path = MODULES_DIR,
    load: Callable[[list[str]], None] = _run,
    probe: Callable[[str], bool | None] = sockets_allowed,
) -> str:
    """The Podman module that parts with containers of their own start with
    (`podman --module opstend-nested.conf run`): with AppArmor it names
    `NESTED_PROFILE`, without it changes nothing. Written on every host, so that such
    a start never fails for a missing module. Its profile is chosen as that of every
    container (`_load_working`)."""
    module = modules / NESTED_MODULE
    head = "# Written by OpsTend (opstend prepare-containers).\n[containers]\n"
    content, said = head, "nested containers need no profile here"
    if enabled.exists() and enabled.read_text().startswith("Y"):
        profile = apparmor_dir / NESTED_PROFILE
        try:
            kept = _load_working(
                profile,
                lambda abi: nested_profile(abi=abi, entered=entry_wanted(apparmor_dir)),
                container_labels(apparmor_dir, NESTED_PROFILE),
                (apparmor_dir / ABI).exists(),
                load,
                probe,
            )
        except (OSError, subprocess.CalledProcessError):
            profile.unlink(missing_ok=True)
            module.unlink(missing_ok=True)
            return "AppArmor profile for nested containers could not be loaded"
        content += f'apparmor_profile = "{NESTED_PROFILE}"\n'
        said = "AppArmor profile for nested containers present"
        if kept is None:
            # Only parts with containers of their own: the others are not held up.
            said = "AppArmor refuses network sockets under the profile for nested containers"
    modules.mkdir(parents=True, exist_ok=True)
    modules.chmod(0o755)  # the agent's umask would hide it from Podman
    module.write_text(content)
    module.chmod(0o644)
    return said


# A profile of the host attaches to a program by its path also inside a container: the
# runtime runs in the package's profile `crun`, which only names it (`unconfined`), and
# with no-new-privileges the kernel stacks that with OpsTend's. Such a part of a stack
# picks, at every start of a program, the host's profile for that path (mosquitto, gs,
# on Ubuntu 26.04: opstend#845). So the runtime enters a profile that allows everything
# but is enforced, which attaches nothing: containers are left with OpsTend's profile
# alone, and the host's programs keep theirs.
RUNTIME_PROFILE = "opstend-runtime"
# Outside every folder of a release: an older or newer OpsTend finds it where it was.
RUNTIME_WRAPPER = Path("/usr/local/libexec/opstend-crun")
# Only the path of the runtime `crun` changes, so containers keep its name and stay
# manageable without this file.
RUNTIME_CONF = Path("/etc/containers/containers.conf.d/51-opstend-runtime.conf")
CRUN = Path("/usr/bin/crun")
# Where a process says which profile the next program it starts is to get.
ONEXEC = Path("/proc/self/attr/apparmor/exec")


def entry_wanted(apparmor_dir: Path, crun: Path = CRUN) -> bool:
    """Whether the host's AppArmor is one that brings path profiles for programs that run
    in containers (AppArmor 5, Ubuntu 26.04) and has what entering needs."""
    return (
        (apparmor_dir / "abi" / "5.0").exists()
        and (apparmor_dir / "crun").exists()
        and crun.exists()
    )


def runtime_profile(abi: bool = True) -> str:
    head = f"abi <{ABI}>,\n" if abi else ""
    newer = "  userns,\n  mqueue,\n  io_uring,\n" if abi else ""
    return f"""# Written by OpsTend (opstend prepare-containers). Changes are overwritten.
# For the container runtime only: it allows everything. What a container may do is said
# by the profile of the container, which the kernel stacks with this one.
{head}#include <tunables/global>

profile {RUNTIME_PROFILE} flags=(attach_disconnected,mediate_deleted) {{
  capability,
  network,
  unix,
  dbus,
  signal,
  ptrace,
  mount,
  remount,
  umount,
  pivot_root,
  change_profile,
{newer}  / rw,
  /{{,**}} mrwlkix,
}}
"""


def runtime_wrapper(
    crun: Path = CRUN,
    onexec: Path = ONEXEC,
    uid: int = 0,
    apparmor_dir: Path = APPARMOR_DIR,
) -> str:
    """What Podman runs as `crun`. Only a container under OpsTend's profile is made, or
    entered, under `RUNTIME_PROFILE`; everything else (rootless Podman, privileged or
    otherwise confined containers) and every doubt goes to crun as before. It replaces
    itself with what it runs: arguments, open files and the exit status are crun's. It
    needs nothing of an OpsTend release, which may be another one by then, or gone."""
    return f"""#!/usr/bin/python3 -IS
# Written by OpsTend (opstend prepare-containers). Changes are overwritten.
import json
import os
import signal
import sys

CRUN, ONEXEC = {str(crun)!r}, {str(onexec)!r}
APPARMOR_DIR = {str(apparmor_dir)!r}
OURS = ("{PROFILE}", "{NESTED_PROFILE}")


def described():
    \"\"\"The file that says how the program to be started is confined: the bundle of a
    new container, or the process of an `exec`.\"\"\"
    said = None
    args = sys.argv[1:]
    for i, arg in enumerate(args):
        name, equals, value = arg.partition("=")
        if name in ("--bundle", "-b", "--process"):
            value = value if equals else args[i + 1] if i + 1 < len(args) else ""
            said = value if name == "--process" else os.path.join(value, "config.json")
    return said


def ours():
    \"\"\"OpsTend's profile the program is to be confined by, if it is one of its.\"\"\"
    path = described()
    if path is None or os.getuid() != {uid}:
        return None
    with open(path, "rb") as handle:
        doc = json.load(handle)
    process = doc.get("process", doc)  # config.json holds it, a process file is it
    name = process.get("apparmorProfile")
    return name if name in OURS else None


def knows_the_entry(name):
    \"\"\"Whether that profile has the rules for an entered container: an earlier
    OpsTend writes it without, and then programs in the container could not signal
    each other.\"\"\"
    with open(os.path.join(APPARMOR_DIR, name)) as handle:
        return "peer={RUNTIME_PROFILE}," in handle.read()


def enter():
    \"\"\"Have crun start under the entry profile. The kernel refuses this while the
    profile is not loaded. (The list of loaded profiles is no help: where Podman starts a
    container from, securityfs is not mounted.)\"\"\"
    with open(ONEXEC, "w") as handle:
        handle.write("exec {RUNTIME_PROFILE}")


def journal():
    try:
        import syslog

        syslog.openlog("opstend-crun")
        syslog.syslog(
            syslog.LOG_WARNING,
            "cannot enter the profile {RUNTIME_PROFILE}: crun runs as without it, and a "
            "profile of this host may refuse a program inside the container",
        )
    except Exception:
        pass


run = [CRUN, *sys.argv[1:]]
# Python ignores these two; what is started must not inherit that.
for ignored in (signal.SIGPIPE, signal.SIGXFSZ):
    signal.signal(ignored, signal.SIG_DFL)
try:
    name = ours()
    if name and knows_the_entry(name):
        try:
            enter()
        except OSError:
            journal()
except Exception:
    pass  # in doubt, as without this
os.execv(CRUN, run)
"""


def own_crun_setting(files: list[Path] | None = None, ours: Path = RUNTIME_CONF) -> Path | None:
    """The file in which somebody else says which program `crun` is, if one does."""
    if files is None:
        base = Path("/etc/containers")
        files = [base / "containers.conf", *sorted((base / "containers.conf.d").glob("*.conf"))]
    for path in files:
        if path == ours or not path.is_file():
            continue
        try:
            engine = tomllib.loads(path.read_text()).get("engine", {})
        except (OSError, ValueError):
            return path  # not understood: nothing is added to it
        if "crun" in engine.get("runtimes", {}):
            return path
    return None


def drop_runtime_entry(wrapper: Path = RUNTIME_WRAPPER, config: Path = RUNTIME_CONF) -> None:
    """Take the wrapper out again: first the setting that names it, then the program, so
    that Podman is never told of one that is gone."""
    config.unlink(missing_ok=True)
    wrapper.unlink(missing_ok=True)


def ensure_runtime_entry(
    apparmor_dir: Path = APPARMOR_DIR,
    enabled: Path = APPARMOR_ENABLED,
    wrapper: Path = RUNTIME_WRAPPER,
    config: Path = RUNTIME_CONF,
    load: Callable[[list[str]], None] = _run,
    probe: Callable[[str], bool | None] = sockets_allowed,
    wanted: Callable[[Path], bool] = entry_wanted,
    others: Callable[[], Path | None] = own_crun_setting,
) -> str:
    """Start containers through `runtime_wrapper` where path profiles of the host would
    reach into them, and only where containers may still open sockets then; else crun
    stays as it is."""
    if not (enabled.exists() and enabled.read_text().startswith("Y") and wanted(apparmor_dir)):
        drop_runtime_entry(wrapper, config)
        return "container runtime unchanged"
    if found := others():
        drop_runtime_entry(wrapper, config)
        return (
            f"{found} says which program crun is, so it stays; profiles of the host may "
            "reach into containers"
        )
    profile = apparmor_dir / RUNTIME_PROFILE
    labels = [
        f"{name}//&{RUNTIME_PROFILE}"
        for name in (PROFILE, NESTED_PROFILE)
        if (apparmor_dir / name).exists()
    ]
    try:
        profile.write_text(runtime_profile((apparmor_dir / ABI).exists()))
        profile.chmod(0o644)
        load(["apparmor_parser", "--replace", str(profile)])
        usable = bool(labels) and all(probe(label) is True for label in labels)
    except (OSError, subprocess.CalledProcessError):
        usable = False
    if not usable:
        drop_runtime_entry(wrapper, config)
        return "profiles of the host may reach into containers; crun stays as it is"
    if not wrapper.parent.is_dir():
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.parent.chmod(0o755)  # the agent's umask would hide it from rootless Podman
    fresh = wrapper.with_name(wrapper.name + ".new")
    fresh.write_text(runtime_wrapper())
    fresh.chmod(0o755)
    fresh.replace(wrapper)  # a container may be starting through it right now
    config.parent.mkdir(parents=True, exist_ok=True)
    config.parent.chmod(0o755)
    config.write_text(
        "# Written by OpsTend (opstend prepare-containers).\n"
        # The real program second: should the first be gone, Podman takes it.
        f'[engine.runtimes]\ncrun = ["{wrapper}", "{CRUN}"]\n'
    )
    config.chmod(0o644)
    return "containers start without the host's path profiles"


def ensure_restart() -> str:
    """Start containers with --restart=always again after a reboot."""
    if shutil.which("systemctl") and Path("/run/systemd/system").exists():
        subprocess.run(
            ["systemctl", "enable", "podman-restart.service"],  # noqa: S607
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        release = Path("/opt/opstend/current")
        if release.is_dir():  # our rules come before the containers it starts
            from opstend.updates import selfupdate

            selfupdate.install_dropin(release)
        return "restart after boot via podman-restart.service"
    if shutil.which("rc-update"):
        subprocess.run(
            ["rc-update", "add", "podman", "default"],  # noqa: S607
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return "restart after boot via OpenRC"
    return "no init system to restart containers after boot"


def prepare() -> list[str]:
    if os.geteuid() != 0:
        raise PermissionError("must run as root")
    return [
        ensure_podman(),
        ensure_tools(),
        ensure_user(),
        ensure_range(Path("/etc/subuid")),
        ensure_range(Path("/etc/subgid")),
        ensure_confinement(),
        ensure_nested_confinement(),
        ensure_runtime_entry(),
        ensure_restart(),
    ]
