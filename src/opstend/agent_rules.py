"""What the root agent accepts, program by program.

The service user asks the agent to run programs as root. If that user were taken over,
it must still not be able to run code of its choosing as root, nor read or write any
file it likes: on a host whose consoles are turned off (`agent: {consoles: false}`),
this list is the boundary. So each program is allowed only in the forms OpsTend uses,
and every form that turns it into a way out is refused: a program given by a path,
package files instead of package names, options that run hooks or name other
binaries, containers with the host's file system, devices or namespaces, and so on.

What remains possible on purpose: what OpsTend itself does with a host - start, stop and
update applications, install updates of packages from the configured sources, change
its own firewall, network and VPN through its own validated commands.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from collections.abc import Callable
from typing import Literal

log = logging.getLogger(__name__)

Rule = Callable[[list[str]], None]

# OpsTend's own command; it and everything below it belong to root.
OWN_COMMAND = "/opt/opstend/current/bin/opstend"

# Exactly the files OpsTend reads with `cat`.
READABLE = {
    "/etc/os-release",
    "/proc/meminfo",
    "/proc/loadavg",
    "/proc/1/comm",
    "/proc/sys/kernel/random/boot_id",
    "/var/run/reboot-required",
    "/run/reboot-required",
    "/proc/stat",  # when the machine started: a kernel installed since waits for a reboot
    "/var/lib/misc/dnsmasq.leases",  # the clients of a router (network.router)
    "/run/systemd/container",  # which container this machine is, if any
    "/etc/pacman.conf",  # whether pacman's download sandbox is turned off (Arch Linux)
    "/proc/cpuinfo",  # the instruction sets of the processor, for placement
    "/etc/opstend/role",  # what the machine is reserved for (the Directory's own VM)
    # Which user ids the machine has, and which of them containers may be given.
    "/proc/self/uid_map",
    "/proc/self/gid_map",
    "/etc/subuid",
    "/etc/subgid",
}
# Variables a caller may set for a command, with the values they may have.
ENVIRONMENT: dict[str, frozenset[str]] = {
    "DEBIAN_FRONTEND": frozenset({"noninteractive"}),
    "LC_ALL": frozenset({"C", "C.UTF-8"}),
    "LANG": frozenset({"C", "C.UTF-8"}),
    # checkupdates keeps its copy of the lists here; nowhere else.
    "CHECKUPDATES_DB": frozenset({"/var/cache/opstend/checkupdates"}),
}


def allowed_env(env: dict[str, str]) -> dict[str, str]:
    """The variables of a request that may reach the command. The others are dropped, and
    the log names them, without their values."""
    given = {k: v for k, v in env.items() if v in ENVIRONMENT.get(k, ())}
    if left := sorted(k if NAME.fullmatch(k) else "?" for k in env if k not in given):
        log.warning("agent left out variables of a request: %s", ", ".join(left)[:200])
    return given


NET_FACT = re.compile(r"/sys/class/net/[A-Za-z0-9_][A-Za-z0-9_.:@-]{0,31}/[a-z_]{1,32}")
# How much memory a GPU has and uses (amdgpu), for sizing a model to it.
GPU_MEMORY = re.compile(
    r"/sys/class/drm/renderD[0-9]{1,4}/device/mem_info_(?:vram|gtt)_(?:total|used)"
)

# Names of packages, services, containers, volumes: never a path or an address.
NAME = re.compile(r"[A-Za-z0-9_@][A-Za-z0-9_.:=+~@-]{0,254}")

# Not available through the agent at all: OpsTend talks to Proxmox over its API, and
# these would hand out whole guests and hosts.
REFUSED = {"env", "qm", "pct", "pvesh", "pvecm", "proxmox-backup-client"}


def refuse(reason: str) -> PermissionError:
    return PermissionError(reason)


def pathlike(value: str) -> bool:
    """A file of the host or an address elsewhere."""
    return value.startswith(("/", "~", ".")) or ".." in value or "://" in value


def _option(arg: str) -> tuple[str, str | None]:
    name, eq, value = arg.partition("=")
    return (name, value) if eq and arg.startswith("--") else (arg, None)


Check = Callable[[str, str], None]


def _parse(
    args: list[str],
    prog: str,
    options: dict[str, bool],
    value: Check | None = None,
    names: bool = True,
    paths: frozenset[str] = frozenset(),
) -> list[str]:
    """Refuse every option not listed (name -> takes a value); return the other
    arguments, which must be names unless `names` is off. No value of an option is a
    path or an address, except for the options in `paths`.
    """
    plain: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-") and a != "-":
            name, given = _option(a)
            if name not in options:
                raise refuse(f"{prog} {name[:40]} is not allowed through the agent")
            if options[name] and given is None:
                i += 1
                if i >= len(args):
                    raise refuse(f"{prog} {name} needs a value")
                given = args[i]
            elif not options[name] and given is not None:
                raise refuse(f"{prog} {name} takes no value")
            if given is not None and name not in paths and pathlike(given):
                raise refuse(f"{prog} {name} accepts no path or address here")
            if given is not None and value is not None:
                value(name, given)
        else:
            if names and not NAME.fullmatch(a):
                raise refuse(f"{prog} accepts names here, not {a[:60]!r}")
            plain.append(a)
        i += 1
    return plain


def _verb(prog: str, plain: list[str], allowed: set[str]) -> None:
    if plain and plain[0] not in allowed:
        raise refuse(f"{prog} {plain[0][:40]} is not allowed through the agent")


def _rule(prog: str, options: dict[str, bool], verbs: set[str] | None = None) -> Rule:
    def rule(args: list[str]) -> None:
        plain = _parse(args, prog, options)
        if verbs is not None:
            _verb(prog, plain, verbs)

    return rule


FLAGS = dict.fromkeys

# --- reading facts ----------------------------------------------------------------------


BUILD_EMULATORS = {
    "amd64": "/proc/sys/fs/binfmt_misc/qemu-x86_64",
    "arm64": "/proc/sys/fs/binfmt_misc/qemu-aarch64",
}


def _cat(args: list[str]) -> None:
    if not args or not all(
        a in READABLE
        or a in BUILD_EMULATORS.values()
        or NET_FACT.fullmatch(a)
        or GPU_MEMORY.fullmatch(a)
        for a in args
    ):
        raise refuse("cat may only read system facts")


def _exactly(prog: str, *forms: list[str]) -> Rule:
    def rule(args: list[str]) -> None:
        if args not in forms:
            raise refuse(f"{prog} is allowed only as OpsTend uses it")

    return rule


def _systemctl(args: list[str]) -> None:
    if args != RESTART_ANYWAY:
        _rule("systemctl", SYSTEMCTL_OPTIONS, SYSTEMCTL)(args)


def _nft(args: list[str]) -> None:
    if args[:1] != ["list"] or not all(NAME.fullmatch(a) for a in args[1:]):
        raise refuse("nft may only list rules through the agent; changes are jobs")


def _ss(args: list[str]) -> None:
    if not all(re.fullmatch(r"-[Htlnpua46]+", a) for a in args):
        raise refuse("ss may only list sockets")


# --- package managers -------------------------------------------------------------------

# The last one only forbids: apt removes nothing for an update nobody approved removals of.
APT_SETTINGS = {
    "APT::Update::Error-Mode=any",
    "Dpkg::Options::=--force-confold",
    "APT::Get::Remove=false",
}
APT_VERBS = {"update", "upgrade", "install", "dist-upgrade", "full-upgrade", "check"}


def _apt_setting(name: str, value: str) -> None:
    if value not in APT_SETTINGS:
        raise refuse("apt-get accepts only OpsTend's own -o settings")


def _apt(args: list[str]) -> None:
    options = {
        **FLAGS(["-q", "-qq", "-y", "-s", "--only-upgrade", "--no-install-recommends",
                 "--assume-yes", "--quiet", "--simulate"], False),
        "-o": True,
    }  # fmt: skip
    _verb("apt-get", _parse(args, "apt-get", options, _apt_setting), APT_VERBS)


DPKG_QUERY_OPTIONS = {**FLAGS(["-W", "--show", "-l", "--list", "-s", "--status"], False),
                      **FLAGS(["-f", "--showformat"], True)}  # fmt: skip
# The only patterns: the kernels installed (adapters.linux.KERNEL_QUERY).
KERNEL_PATTERNS = {"linux-image-*", "proxmox-kernel-*", "pve-kernel-*"}


def _dpkg_query(args: list[str]) -> None:
    for a in _parse(args, "dpkg-query", DPKG_QUERY_OPTIONS, names=False):
        if a not in KERNEL_PATTERNS and not NAME.fullmatch(a):
            raise refuse("dpkg-query may only ask for packages by name")


def _rpm_value(name: str, value: str) -> None:
    if "%(" in value or "%{lua" in value:
        raise refuse("rpm query formats may not run commands")


def _rpm(args: list[str]) -> None:
    options = {**FLAGS(["-q", "-qa", "-qi", "-ql", "--last"], False), "--qf": True,
               "--queryformat": True}  # fmt: skip
    _parse(args, "rpm", options, _rpm_value)
    if not args or not args[0].startswith("-q"):
        raise refuse("rpm may only query packages")


def _pacman(args: list[str]) -> None:
    for a in args:
        # -Qm: what no repository has; -Sl: what a repository holds (both only read)
        if re.fullmatch(r"-[SQyuq]+", a) or a in ("--noconfirm", "--needed", "-Qm", "-Sl"):
            continue
        if a.startswith("-") or not NAME.fullmatch(a):
            raise refuse(f"pacman {a[:40]} is not allowed through the agent")


# --- services ---------------------------------------------------------------------------

SYSTEMCTL = {
    "start", "stop", "restart", "reload", "try-restart", "reload-or-restart", "enable",
    "disable", "is-active", "is-enabled", "is-failed", "status", "show", "cat",
    "list-units", "list-unit-files", "list-timers", "daemon-reload", "reset-failed",
    "reboot", "kill",
}  # fmt: skip
# The restart a person insists on, past systemd's inhibitor locks: only in this form, and
# only for a request that says so (`agent`).
RESTART_ANYWAY = ["--no-block", "-i", "reboot"]
SYSTEMCTL_OPTIONS = {
    **FLAGS(["--no-block", "--now", "-q", "--quiet", "--no-pager", "--all", "-a", "--failed",
             "--plain", "--no-legend", "--value"], False),
    **FLAGS(["-p", "--property", "-t", "--type", "--state", "-o", "--output", "-n",
             "--lines"], True),
}  # fmt: skip
JOURNALCTL_OPTIONS = {
    **FLAGS(["--no-pager", "-r", "--reverse", "-q", "--quiet", "-k", "--dmesg", "--utc", "-x",
             "-b", "--boot", "-a", "--all", "-e"], False),
    **FLAGS(["-u", "--unit", "-n", "--lines", "-o", "--output", "--since", "-S", "--until",
             "-U", "-p", "--priority", "-g", "--grep", "-t", "--identifier",
             "--output-fields"], True),
}  # fmt: skip

# --- network ----------------------------------------------------------------------------

IP_OPTIONS = FLAGS(
    ["-j", "-json", "-4", "-6", "-d", "-details", "-s", "-stats", "-br", "-brief", "-c",
     "-o", "-oneline", "-p", "-pretty"], False
)  # fmt: skip
IP_OBJECTS = {"addr", "link", "route", "neigh"}


def _ip(args: list[str]) -> None:
    # Addresses and routes contain slashes; never a namespace, batch file or command.
    plain = _parse(args, "ip", IP_OPTIONS, names=False)
    if not plain or plain[0] not in IP_OBJECTS or plain[1:2] not in ([], ["show"], ["get"]):
        raise refuse("ip may only show addresses, links, routes and neighbours")
    for a in plain:
        if a in ("netns", "exec") or pathlike(a) or not re.fullmatch(r"[A-Za-z0-9_.:/@-]{1,64}", a):
            raise refuse(f"ip {a[:40]} is not allowed through the agent")


def _bridge(args: list[str]) -> None:
    plain = _parse(args, "bridge", FLAGS(["-j", "-d", "-s", "-c"], False))
    if not plain or plain[0] not in ("link", "vlan", "fdb") or plain[1:2] not in ([], ["show"]):
        raise refuse("bridge may only show links, VLANs and addresses")


def _wg(args: list[str]) -> None:
    if args[:1] != ["show"] or not all(NAME.fullmatch(a) for a in args[1:]):
        raise refuse("wg may only show interfaces through the agent")


# --- virtual machines -------------------------------------------------------------------

VIRSH = {
    "list", "dominfo", "domiflist", "domblklist", "domstate", "domifaddr", "domstats",
    "snapshot-list", "snapshot-create-as", "snapshot-revert", "snapshot-delete", "start",
    "shutdown", "destroy", "reboot", "suspend", "resume", "migrate", "version", "nodeinfo",
}  # fmt: skip
VIRSH_OPTIONS = {
    **FLAGS(["--all", "--name", "--details", "--atomic", "--live", "--persistent",
             "--undefinesource", "--offline", "--inactive", "--state-running"], False),
    "--description": True,
}  # fmt: skip


def _virsh(args: list[str]) -> None:
    if args == ["--version"]:
        return
    if "--description" in args[:-1]:  # a snapshot's description is free text
        at = args.index("--description")
        args = [*args[:at], *args[at + 2 :]]
    plain = _parse(args, "virsh", VIRSH_OPTIONS, names=False)
    if not plain or plain[0] not in VIRSH:
        raise refuse(f"virsh {(plain or ['?'])[0][:40]} is not allowed through the agent")
    for a in plain[1:]:
        # Only a migration names another host, over SSH; `+ext` would run a command.
        if not NAME.fullmatch(a) and not (
            plain[0] == "migrate" and re.fullmatch(r"qemu\+ssh://[A-Za-z0-9_.:-]+/system", a)
        ):
            raise refuse(f"virsh accepts names here, not {a[:60]!r}")


# --- backups and scans ------------------------------------------------------------------

RESTIC = {"backup", "snapshots", "stats", "forget", "prune", "check", "ls", "version"}
# Where container volumes and VM disks live.
GUEST_DATA = ("/var/lib/containers/storage/volumes/", "/var/lib/libvirt/images/")
RESTIC_PATHS = frozenset({"-r", "--repo", "--exclude"})
RESTIC_OPTIONS = {
    **FLAGS(["--json", "-q", "--quiet", "--prune", "--dry-run", "--no-lock"], False),
    **FLAGS(["-r", "--repo", "--tag", "--host", "--keep-last", "--keep-daily",
             "--keep-weekly", "--keep-monthly", "--retry-lock", "--group-by",
             "--exclude"], True),
}  # fmt: skip


# How the address of these two kinds of repository is written: a host, or the plain name of
# a remote in rclone's own configuration, and a folder there.
RESTIC_FORMS = {
    "sftp": re.compile(
        r"sftp:(?:[\w.+][\w.+@-]*@)?\w[\w.-]*:.*"
        r"|sftp://(?:[\w.+][\w.+-]*(?::[^@/?#]*)?@)?(?:\w[\w.-]*|\[[0-9A-Fa-f:.]+\])(?::[0-9]+)?/.*"
    ),
    "rclone": re.compile(r"rclone:\w[\w .+@-]*:[^:]*"),
}


def restic_place(given: str) -> bool:
    """Whether the address of a restic repository has a form the agent takes."""
    form = RESTIC_FORMS.get(given.partition(":")[0].strip().lower())
    return not given.startswith("-") and (form is None or form.fullmatch(given) is not None)


def _restic_value(name: str, given: str) -> None:
    # The repositories of application backups are opened by `opstend backup-store` only,
    # which checks every value itself; through the agent nothing reaches into them.
    if name in ("-r", "--repo") and "opstend-backups" in given:
        raise refuse("the backups of applications are kept by `opstend backup-store` only")
    if name in ("-r", "--repo") and not restic_place(given):
        raise refuse("the address of the restic repository is not one OpsTend uses")


def _restic(args: list[str]) -> None:
    # Repositories and backed-up folders are paths; reading them back is not possible
    # through the agent (no dump, restore, mount or init), nor any other password.
    plain = _parse(args, "restic", RESTIC_OPTIONS, _restic_value, names=False, paths=RESTIC_PATHS)
    if not plain or plain[0] not in RESTIC:
        raise refuse("restic may only back up and list through the agent")
    for a in plain[1:]:
        if os.path.normpath(a) != a or not a.startswith(GUEST_DATA):
            raise refuse(f"restic backs up the data of guests, not {a[:60]!r}")


def _trivy(args: list[str]) -> None:
    options = {**FLAGS(["--quiet", "-q", "--offline-scan", "--skip-db-update"], False),
               **FLAGS(["--scanners", "--format", "-f", "--severity", "-s", "--timeout"],
                       True)}  # fmt: skip
    if args[:1] in (["version"], ["--version"]) and len(args) == 1:
        return
    plain = _parse(args, "trivy", options, names=False)
    if plain != ["rootfs", "/"]:
        raise refuse("trivy may only scan this machine's files")


# --- containers -------------------------------------------------------------------------

# Options of podman itself that name other programs, directories or machines.
PODMAN_GLOBAL = {
    "--runtime", "--runtime-flag", "--conmon", "--hooks-dir", "--module", "--root",
    "--runroot", "--network-cmd-path", "--storage-opt", "--storage-driver", "--imagestore",
    "--cni-config-dir", "--network-config-dir", "--tmpdir", "--volumepath", "--url",
    "--remote", "--connection", "--identity", "--ssh", "--db-backend", "--config",
    "--cgroup-manager", "--events-backend", "-H", "--host",
}  # fmt: skip
PODMAN = {
    "run": None, "create": None, "start": set(), "stop": set(), "restart": set(),
    "kill": set(), "pause": set(), "unpause": set(), "rm": set(), "ps": set(),
    "inspect": set(), "logs": set(), "pull": set(), "port": set(), "stats": set(),
    "top": set(), "version": set(), "info": set(), "wait": set(), "update": set(),
    "healthcheck": {"run"}, "rename": set(),
    "image": {"inspect", "exists", "ls", "list", "rm", "prune", "save"},
    "images": set(),
    "network": {"create", "rm", "connect", "disconnect", "inspect", "ls", "exists", "reload"},
    "volume": {"create", "rm", "exists", "inspect", "ls", "import"},
    "secret": {"create", "rm", "exists", "inspect", "ls"},
    "container": {"exists", "inspect", "ls", "list", "rm", "start", "stop",
                  "restart"},
}  # fmt: skip
# The one group a container may be put into (`memory_guard.throwaway`).
THROWAWAY_SLICE = "opstend-throwaway.slice"
# Options of `podman run` and `create` OpsTend uses: name -> takes a value.
RUN_OPTIONS = {
    "--detach": False, "-d": False, "--replace": False, "--rm": False, "--read-only": False,
    "--init": False, "--quiet": False, "-q": False, "-i": False, "-t": False,
    "--interactive": False, "--tty": False,
    "--name": True, "--label": True, "-l": True, "--env": True, "-e": True,
    "--secret": True, "--publish": True, "-p": True, "--restart": True, "--memory": True,
    "-m": True, "--cpus": True, "--pids-limit": True, "--log-opt": True, "--tmpfs": True,
    "--sysctl": True, "--hostname": True, "--entrypoint": True, "--user": True, "-u": True,
    "--workdir": True, "-w": True, "--health-cmd": True, "--health-interval": True,
    "--health-retries": True, "--health-timeout": True, "--health-start-period": True,
    "--stop-timeout": True, "--pull": True, "--ulimit": True, "--add-host": True,
    "--dns": True, "--tz": True, "--network-alias": True, "--shm-size": True,
    "--stop-signal": True, "--expose": True, "--group-add": True, "--network": True,
    "--net": True, "--cap-add": True, "--cap-drop": True, "--security-opt": True,
    "--userns": True, "--uidmap": True, "--gidmap": True, "--volume": True, "-v": True, "--mount": True,
    "--volumes-from": True, "--device": True, "--log-driver": True, "--umask": True,
    "--timeout": True,  # seconds after which Podman stops the container
    "--cgroup-parent": True,  # one value only, see `_run_value`
}  # fmt: skip
# The one masked-path change: see `_nested_stays_sealed` and `plan.NESTED_CONTAINERS`.
NESTED_UNMASK = "unmask=/proc/*"
NESTED_MODULE = "opstend-nested.conf"  # `hostprep.NESTED_MODULE`
SAFE_CAPS = {"CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE", "KILL", "NET_BIND_SERVICE"}
VOLUME_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
DISKS = re.compile(
    r"/dev/(sd|vd|hd|xvd|nvme|mmcblk|dm-|md|loop|nbd|rbd|zd|sg|mapper/|disk/|mem$|kmem$|port$|"
    r"zram|bcache|ubi|mtd|vhost-|kvm$|fuse$|cpu/|nvram$|snapshot$|watchdog)"
)


# Devices never given to a container, whatever the path to them: disks, input (also a
# way to type into the host's consoles), the host's consoles, NVMe and SCSI passthrough.
DEVICE_NAMES = re.compile(
    r"/dev/(block/|char/|disk/|mapper/|bsg/|input/|input$|uinput$|uhid$|hidraw|ng[0-9]|"
    r"tty[0-9]*$|console$|vcs|vhci$)"
)
# Character devices by (major, minor): memory, ports, uinput, device-mapper and loop
# control, KVM, FUSE, uhid, /dev/tty, /dev/console.
CHAR_REFUSED = {
    *((1, minor) for minor in (1, 2, 4)),
    *((10, minor) for minor in (223, 229, 232, 236, 237, 239)),
    *((5, minor) for minor in (0, 1)),
}
# Character devices by their driver (/proc/devices): raw disks and input of any kind.
DRIVERS_REFUSED = {
    "mem",
    "nvme-generic",
    "nvme",
    "hidraw",
    "bsg",
    "sg",
    "input",
    "vcs",
    "ubi",
    "mtd",
    "watchdog",
}


class Devices:
    """The host's devices as the rules look at them (a test gives others)."""

    def realpath(self, path: str) -> str:
        return os.path.realpath(path)

    def lstat(self, path: str) -> os.stat_result:
        return os.lstat(path)

    def stat(self, path: str) -> os.stat_result:
        return os.stat(path)

    def rdev(self, path: str) -> tuple[int, int]:
        found = os.stat(path).st_rdev
        return os.major(found), os.minor(found)

    def listdir(self, path: str) -> list[str]:
        return os.listdir(path)

    def char_drivers(self) -> dict[int, str]:
        drivers: dict[int, str] = {}
        try:
            with open("/proc/devices") as listed:
                lines = listed.read().splitlines()
        except OSError:
            return drivers
        for line in lines[1:]:
            if not line.strip():
                break  # the block devices follow
            major, _, name = line.strip().partition(" ")
            if major.isdigit():
                drivers[int(major)] = name.strip()
        return drivers


DEVICES = Devices()


def _named_safely(path: str) -> None:
    if (
        not path.startswith("/dev/")
        or os.path.normpath(path) != path
        or DISKS.match(path)
        or DEVICE_NAMES.match(path)
    ):
        raise refuse(f"the device {path[:40]} may not be given to a container")


def _sealed_folders(path: str) -> None:
    """Every folder from /dev down to `path` is root's alone: nobody else can put a link
    there, or swap one after it was looked at."""
    folder = os.path.dirname(path)
    while folder.startswith("/dev"):
        try:
            found = DEVICES.lstat(folder)
        except FileNotFoundError:
            found = None
        if found is not None and (
            not stat.S_ISDIR(found.st_mode) or found.st_uid != 0 or found.st_mode & 0o022
        ):
            raise refuse(f"the device {path[:40]} lies in a folder others may change")
        if folder == "/dev":
            return
        folder = os.path.dirname(folder)


def _device_node(path: str, depth: int = 0) -> None:
    """The device itself, after all links: never a block device or a refused character
    device; a folder of devices is looked at device by device."""
    try:
        found = DEVICES.stat(path)
    except FileNotFoundError:
        return  # podman refuses it itself
    mode = found.st_mode
    if stat.S_ISBLK(mode):
        raise refuse(f"the disk {path[:40]} may not be given to a container")
    if stat.S_ISCHR(mode):
        major, minor = DEVICES.rdev(path)
        if (
            (major, minor) in CHAR_REFUSED
            or (major == 4 and minor < 64)  # the host's virtual consoles; serial ports follow
            or major in (7, 13, 21)  # vcs, input, sg
            or DEVICES.char_drivers().get(major) in DRIVERS_REFUSED
        ):
            raise refuse(f"the device {path[:40]} may not be given to a container")
        return
    if not stat.S_ISDIR(mode) or depth > 3:
        raise refuse(f"{path[:40]} is not a device")
    for name in DEVICES.listdir(path):
        entry = f"{path}/{name}"
        _named_safely(entry)
        real = DEVICES.realpath(entry)
        _named_safely(real)
        _device_node(real, depth + 1)


def _device(value: str) -> None:
    if re.fullmatch(r"[a-z0-9.-]+/[a-z0-9-]+=[A-Za-z0-9_.-]+", value):
        return  # a CDI device (nvidia.com/gpu=all): its runtime describes it
    source = value.split(":", 1)[0]
    _named_safely(source)
    _sealed_folders(source)
    real = DEVICES.realpath(source)
    if real != source:
        _named_safely(real)
        _sealed_folders(real)
    _device_node(real)


NETWORK_OPTIONS = {"alias", "ip", "ip6", "mac", "interface_name"}


def _network(value: str) -> None:
    """A network of podman, none, or another container's: never the host's, and no mode
    (pasta, slirp4netns) whose options go to a program on the host."""
    mode, colon, rest = value.partition(":")
    lowered = mode.lower()
    if lowered in ("none", "private") and not colon:
        return
    if lowered == "container" and VOLUME_NAME.fullmatch(rest):
        return
    if lowered in ("host", "ns", "pasta", "slirp4netns", "container", "none", "private"):
        raise refuse("containers may not use the host's network or pass options to its programs")
    if not VOLUME_NAME.fullmatch(mode):
        raise refuse(f"the network {mode[:40]} is not allowed through the agent")
    for item in rest.split(",") if colon else []:
        key, eq, given = item.partition("=")
        if key not in NETWORK_OPTIONS or not eq or not re.fullmatch(r"[A-Za-z0-9_.:-]+", given):
            raise refuse(f"the network option {key[:40]} is not allowed through the agent")


def _volumes_from(value: str) -> None:
    name, colon, options = value.partition(":")
    if not VOLUME_NAME.fullmatch(name) or (
        colon and not set(options.split(",")) <= {"ro", "rw", "z", "Z"}
    ):
        raise refuse("--volumes-from names a container")


def volume_sources(argv: list[str]) -> list[str]:
    """The containers a `podman run` or `create` takes volumes from. The agent looks at
    each before running it (`check_volume_source`): only named volumes may come along."""
    args = argv[1:]
    if args[:2] == ["--module", NESTED_MODULE]:
        args = args[2:]
    elif args[:1] == [f"--module={NESTED_MODULE}"]:
        args = args[1:]
    if not args or args[0] not in ("run", "create"):
        return []
    found = []
    i = 1
    while i < len(args) and args[i].startswith("-"):
        name, value = _option(args[i])
        if RUN_OPTIONS.get(name) and value is None:
            i += 1
            value = args[i] if i < len(args) else None
        if name == "--volumes-from" and value:
            found.append(value.split(":", 1)[0])
        i += 1
    return found


def _seen_as_by(volume: str, ids: dict[str, list[str]]) -> str:
    """A named volume as another user namespace sees it: mounted with the original's ID
    mapping (`ids`, from `.HostConfig.IDMappings`), so both use the same files and no
    owner changes on disk. `U` of the original stays behind: in the copy it would give
    the files to the copy's range and take them from the original."""
    name, _, rest = volume.partition(":")
    path, _, options = rest.partition(":")
    if "U" in options.split(","):
        options = ",".join(o for o in options.split(",") if o != "U")
        volume = ":".join(filter(None, (name, path, options)))
    idmap = _idmap(ids)
    if not path or not idmap or "idmap" in options:
        return volume  # a copy of a copy already carries it
    return f"{name}:{path}:{options + ',' if options else ''}{idmap}"


def _idmap(ids: dict[str, list[str]]) -> str:
    """The `idmap=` option for these mappings, "" when they say nothing."""
    uids, gids = (
        "#".join(
            "@{1}-{0}-{2}".format(*m.split(":"))
            for m in ids.get(key) or []
            if re.fullmatch(r"[0-9]+:[0-9]+:[0-9]+", m)
        )
        for key in ("UidMap", "GidMap")
    )
    return f"idmap=uids={uids};gids={gids}" if uids and gids else ""


def _mounted_as_by(mount: str, ids: dict[str, list[str]]) -> str:
    """`_seen_as_by` for a named volume given with `--mount`. A quoted value stays as it
    is: the rules refuse it."""
    fields = mount.split(",")
    said = dict(f.partition("=")[::2] for f in fields)
    named = said.get("source") or said.get("src")
    if '"' in mount or said.get("type", "volume") != "volume" or not named:
        return mount
    kept = [f for f in fields if f.partition("=")[0] not in ("U", "chown")]
    idmap = _idmap(ids)
    if idmap and "idmap" not in said:
        kept.append(idmap)
    return ",".join(kept)


_MOUNTING = {"--volume": _seen_as_by, "-v": _seen_as_by, "--mount": _mounted_as_by}


_PROPAGATION = {"shared", "rshared", "slave", "rslave"}


def copy_obstacle(command: list[str]) -> str:
    """What about a volume of `command` (as `copy_of` writes it) no copy can keep:
    "idmap" (a user mapping made by hand), "propagation" (mounts passed on), or ""."""
    for i, arg in enumerate(command):
        option, value = _option(arg)
        if option not in _MOUNTING:
            continue
        value = value if value is not None else command[i + 1] if i + 1 < len(command) else ""
        if option == "--mount":
            fields = value.split(",")
        else:
            parts = value.split(":")
            fields = parts[2].split(",") if len(parts) > 2 else []
        for field in fields:
            name, _, given = field.partition("=")
            if name == "idmap" and not _copy_mapping(given):
                return "idmap"
            if name in _PROPAGATION or (name == "bind-propagation" and given in _PROPAGATION):
                return "propagation"
    return ""


def copy_of(
    made: list[str], name: str, restart: str = "", ids: dict[str, list[str]] | None = None
) -> list[str] | None:
    """`podman create` for a copy of a container, from the command that made it: the
    same options under a new name, so the agent judges it like every other new container.
    `podman container clone` would drop the user namespace, the dropped capabilities and
    no-new-privileges. `restart`: the policy the original has now; `ids`: its ID mapping,
    for the volumes both use. None when the command cannot be read. It guards nothing by
    itself: what protection the copy must have, the agent's rules say."""
    args = made[1:]
    head = ["podman"]
    if args[:1] == ["--module"] and args[1:2] == [NESTED_MODULE]:
        head, args = head + args[:2], args[2:]
    if not made or os.path.basename(made[0]) != "podman" or args[:1] not in (["run"], ["create"]):
        return None
    own = _copied_range(args)
    if own is False:
        return None
    kept: list[str] = [f"--userns=auto:size={own[1]}"] if own else []
    i = 1
    while i < len(args) and args[i].startswith("-"):
        option, value = _option(args[i])
        if option not in RUN_OPTIONS:
            return None
        width = 1
        if RUN_OPTIONS[option] and value is None:
            if i + 1 >= len(args):
                return None
            value, width = args[i + 1], 2
        if option not in ("--name", "--replace", "--detach", "-d", "--uidmap", "--gidmap") and not (
            restart and option == "--restart"
        ):
            rewrite = _MOUNTING.get(option)
            if rewrite and value:
                relative = _shifted(value, own[0], to_fixed=False) if own else value
                seen = rewrite(relative, ids or {})
                kept += [option, seen] if seen != value else args[i : i + width]
            else:
                kept += args[i : i + width]
        i += width
    if i >= len(args):
        return None
    if restart:
        kept.append(f"--restart={restart}")
    return [*head, "create", "--name", name, *kept, *args[i:]]


# Podman before 5 cannot read the original's mapping relative to the new container's own
# range (`@H-0-N`): measured with 4.3 and 4.9, it takes "relative" for the other side. The
# same mount is written there with both ranges spelled out, `H-B-N`, and the container is
# given the range B by `--uidmap`. It is as separate as with `--userns=auto`.
_IDMAP = re.compile(r"(?<=idmap=)uids=([^,:;]+);gids=([^,:;]+)")
_PIECE = re.compile(r"(@?)([0-9]{1,10})-([0-9]{1,10})-([0-9]{1,10})")
_OWN = re.compile(r"0:([0-9]{1,10}):([0-9]{1,10})")


def _options(args: list[str]) -> list[tuple[int, int, str, str | None]]:
    """(where, how many arguments, option, value) of each option up to the image."""
    found: list[tuple[int, int, str, str | None]] = []
    i = 0
    while i < len(args) and args[i].startswith("-"):
        option, value = _option(args[i])
        width = 1
        if RUN_OPTIONS.get(option) and value is None:
            value, width = (args[i + 1] if i + 1 < len(args) else None), 2
        found.append((i, width, option, value))
        i += width
    return found


def _after_create(command: list[str]) -> int:
    """Where the options of a `podman create` or `run` start."""
    return next(i for i, a in enumerate(command) if a in ("create", "run")) + 1


def _shifted(value: str, own: int, *, to_fixed: bool) -> str:
    """The `idmap=` of one mount, written for a container whose range starts at `own`:
    relative (`@H-C-N`) to fixed (`H-own+C-N`), or back. Anything else stays."""

    def side(text: str) -> str:
        out = []
        for part in text.split("#"):
            found = _PIECE.fullmatch(part)
            if not found or bool(found[1]) != to_fixed:
                return text
            host, inside, size = (int(n) for n in found.groups()[1:])
            if to_fixed:
                out.append(f"{host}-{own + inside}-{size}")
            elif inside < own:
                return text
            else:
                out.append(f"@{host}-{inside - own}-{size}")
        return "#".join(out)

    return _IDMAP.sub(lambda m: f"uids={side(m[1])};gids={side(m[2])}", value)


def _copied_range(args: list[str]) -> tuple[int, int] | Literal[False] | None:
    """The range a copy of this command was given by `--uidmap` (start, size). None when
    it has none, False when it has one OpsTend did not write."""
    after = _options(args[1:])
    uid = [v for *_, o, v in after if o == "--uidmap"]
    gid = [v for *_, o, v in after if o == "--gidmap"]
    if not uid and not gid:
        return None
    found = _OWN.fullmatch(uid[0] or "") if len(uid) == 1 and uid == gid else None
    if not found or int(found[1]) < HOST_IDS:
        return False
    own = int(found[1]), int(found[2])
    values = [v or "" for *_, o, v in after if o in _MOUNTING]
    ours = any(_shifted(v, own[0], to_fixed=False) != v for v in values)
    return own if ours else False


def shared_ids(command: list[str]) -> int:
    """How many IDs a `podman create` needs to mount the original's volumes: 0 when it
    mounts none through the original's mapping."""
    at = _after_create(command)
    needed = 0
    for *_, option, value in _options(command[at:]):
        for sides in _IDMAP.findall(value or "") if option in _MOUNTING else []:
            for part in "#".join(sides).split("#"):
                found = _PIECE.fullmatch(part)
                if found and found[1]:
                    needed = max(needed, int(found[3]) + int(found[4]))
    return needed


def userns_of(command: list[str]) -> str:
    """The `--userns` value of a `podman create`, "auto" when it says nothing."""
    values = [v for *_, o, v in _options(command[_after_create(command) :]) if o == "--userns"]
    return values[-1] or "auto" if values else "auto"


def image_of(command: list[str]) -> str:
    at = _after_create(command)
    options = _options(command[at:])
    return command[at + (options[-1][0] + options[-1][1] if options else 0)]


def with_own_range(command: list[str], start: int, size: int) -> list[str]:
    """`command` of `copy_of` for Podman before 5: the range given by hand instead of
    `--userns=auto`, and the original's mapping spelled out against it."""
    at = _after_create(command)
    options = _options(command[at:])
    end = at + (options[-1][0] + options[-1][1] if options else 0)
    out: list[str] = []
    for where, width, option, value in options:
        words = command[at + where : at + where + width]
        if option == "--userns":
            continue
        if option in _MOUNTING and value:
            fixed = _shifted(value, start, to_fixed=True)
            words = [option, fixed] if fixed != value else words
        out += words
    mine = f"0:{start}:{size}"
    name = out.index("--name") + 2
    out[name:name] = ["--uidmap", mine, "--gidmap", mine]
    return [*command[:at], *out, *command[end:]]


def check_volume_source(name: str, code: int, mounts: str) -> None:
    """`podman container inspect --format '{{json .Mounts}}'` of a container whose volumes
    a new one takes: a container someone made by hand with folders of the host lends none."""
    if code != 0:
        raise refuse(f"the container {name[:60]} could not be looked at")
    try:
        found = json.loads(mounts or "null")
    except ValueError as exc:
        raise refuse(f"the container {name[:60]} could not be looked at") from exc
    if found is None:
        return
    if not isinstance(found, list) or not all(
        isinstance(m, dict) and m.get("Type") in ("volume", "tmpfs", "image") for m in found
    ):
        raise refuse(f"the container {name[:60]} has folders of the host; it lends no volumes")


# The host's own users and groups. A copy's ID mapping never reaches them: it maps to the
# range Podman gave the original's user namespace.
HOST_IDS = 65536
_RANGE = re.compile(r"@([0-9]{1,10})-([0-9]{1,10})-([0-9]{1,10})")
_FIXED = re.compile(r"([0-9]{1,10})-([0-9]{1,10})-([0-9]{1,10})")


def _copy_ids(ranges: str) -> bool:
    """`@H-0-N[#@H2-N-M]`: ranges of the original's IDs, in its order from 0. Or the same
    with the container's own range spelled out, `H-B-N[#H2-B+N-M]` (`_own_ids`)."""
    fixed = not ranges.startswith("@")
    start: int | None = None if fixed else 0
    for part in ranges.split("#"):
        found = (_FIXED if fixed else _RANGE).fullmatch(part)
        if not found:
            return False
        host, inside, size = (int(n) for n in found.groups())
        if start is None:
            if inside < HOST_IDS:
                return False
            start = inside
        if inside != start or not size or host < HOST_IDS or host + size >= 2**32:
            return False
        start += size
    return True


def _copy_mapping(value: str) -> bool:
    """`uids=…;gids=…` of an `idmap=` option, as `_seen_as_by` writes it."""
    uids, semicolon, gids = value.partition(";")
    return bool(
        semicolon
        and uids.startswith("uids=")
        and gids.startswith("gids=")
        and _copy_ids(uids.removeprefix("uids="))
        and _copy_ids(gids.removeprefix("gids="))
    )


# What OpsTend asks of a named volume (read-only or not, the SELinux label, for a copy
# the original's ID mapping), and what only narrows the mount, which a copy of a container
# made by hand may carry. Never `U` (gives the files to the new container).
VOLUME_OPTIONS = {"ro", "rw", "z", "Z", "noexec", "nodev", "nosuid", "nocopy"}


def _volume_option(option: str) -> bool:
    name, eq, given = option.partition("=")
    if name == "idmap":
        return _copy_mapping(given)
    return not eq and name in VOLUME_OPTIONS


def _mounted_volume(value: str) -> None:
    """`--mount` of a named volume, with the options `--volume` takes, each once."""
    seen: set[str] = set()
    for field in value.split(","):
        name, eq, given = field.partition("=")
        name = {"src": "source", "dst": "target", "destination": "target"}.get(name, name)
        allowed = name in ("type", "source", "target")
        if name in ("ro", "readonly", "rw"):
            allowed = not eq or given in ("true", "false")
        elif name == "relabel":
            allowed = given in ("shared", "private")
        elif not allowed:
            allowed = _volume_option(field)
        if not allowed or name in seen:
            raise refuse(f"the volume option {field[:40]} is not allowed through the agent")
        seen.add(name)


# `podman rename` only sets a container aside and brings it back: no other name is ever
# given, so none is taken from another container.
SET_ASIDE = "-opstend-aside"


def starts(argv: list[str]) -> tuple[list[str], list[str]] | None:
    """What a command would start: (the containers it names, the words of a `run`, by which
    a volume it mounts is named). None: it starts nothing. "*" stands for all containers."""
    if argv[:1] not in (["podman"], ["docker"]):
        return None
    args = argv[1:]
    if args[:1] == ["--module"]:
        args = args[2:]
    elif args and args[0].startswith("--module="):
        args = args[1:]
    if args[:1] == ["container"]:
        args = args[1:]
    command, rest = (args[0], args[1:]) if args else ("", [])
    if command == "run":
        words = [w for a in rest for w in re.split(r"[=:,]", a)]
        return volume_sources(argv), words
    if command not in ("start", "restart"):
        return None
    if any(a in ("-a", "--all") or (a.startswith("--all=") and a != "--all=false") for a in rest):
        return ["*"], []
    names = [
        a
        for i, a in enumerate(rest)
        if not a.startswith("-")
        and (i == 0 or rest[i - 1] not in ("-t", "--time", "-s", "--signal"))
    ]
    return names, []


def lxc_starts(stdin: bytes) -> set[str]:
    """The containers an `opstend lxc-guest` request starts, or gives other data volumes
    (a deploy, whether it starts them or not). "*" stands for all of them."""
    try:
        found = json.loads(stdin)
        action = found["action"]
        if action == "deploy":
            return {str(u["name"]) for u in found.get("units") or []}
        if action != "power" or found.get("verb", "start") not in ("start", "restart"):
            return set()
        return {str(n) for n in found.get("names") or []} or {"*"}
    except (ValueError, KeyError, TypeError, AttributeError):
        return set()  # the helper refuses what it cannot read


def no_such_container(stderr: str) -> bool:
    """Podman and Docker say clearly that there is no container of that name."""
    said = stderr.lower()
    return "no such container" in said or "no such object" in said


def renamed(argv: list[str]) -> str | None:
    """The container a `podman rename` renames. The agent looks at its labels before
    running it (`check_renamed`)."""
    return argv[2] if len(argv) == 4 and argv[1] == "rename" else None


def check_renamed(name: str, code: int, labels: str) -> None:
    """`podman container inspect --format '{{json .Config.Labels}}'` of a container to be
    renamed: only one of an application."""
    try:
        found = json.loads(labels) if code == 0 else None
    except ValueError:
        found = None
    if not isinstance(found, dict) or not found.get("opstend.workload"):
        raise refuse(f"the container {name[:60]} is not one of an application")


def _rename(args: list[str]) -> None:
    if len(args) != 2 or not all(VOLUME_NAME.fullmatch(a) for a in args):
        raise refuse("podman rename sets one container aside, or brings it back")
    if args[1] != args[0] + SET_ASIDE and args[0] != args[1] + SET_ASIDE:
        raise refuse("podman rename sets one container aside, or brings it back")


def _run_value(name: str, value: str) -> None:
    if name == "--cgroup-parent" and value != THROWAWAY_SLICE:
        raise refuse("a container is put into OpsTend's slice for throwaway work only")
    lowered = value.lower()
    if name in ("--network", "--net"):
        _network(value)
    if name == "--volumes-from":
        _volumes_from(value)
    if name == "--cap-add":
        caps = {c.strip().upper().removeprefix("CAP_") for c in value.split(",")}
        if not caps <= SAFE_CAPS:
            raise refuse(f"containers may not get {', '.join(sorted(caps - SAFE_CAPS))}")
    if name == "--timeout" and not re.fullmatch(r"[0-9]{1,5}", value):
        raise refuse("--timeout takes seconds")
    if name == "--security-opt" and value not in (
        "no-new-privileges",
        "no-new-privileges=true",
        NESTED_UNMASK,
    ):
        raise refuse(f"--security-opt {value[:40]} is not allowed through the agent")
    if name == "--userns" and not value.startswith(("auto", "container:")):
        raise refuse("containers keep their own user namespace")
    if name in ("--volume", "-v"):
        source, *rest = value.split(":")
        if not VOLUME_NAME.fullmatch(source):
            raise refuse("containers may use named volumes, not folders of the host")
        options = rest[1].split(",") if len(rest) == 2 else []
        if len(rest) > 2 or not all(map(_volume_option, options)):
            raise refuse(f"the volume options {':'.join(rest[1:])[:40]} are not allowed")
    if name == "--mount":
        # Podman reads it as CSV: a quoted field would be read differently here.
        if '"' in value:
            raise refuse("a mount is written without quotes")
        fields = dict(f.partition("=")[::2] for f in value.split(","))
        kind = fields.get("type", "volume")
        source = fields.get("source") or fields.get("src") or ""
        if kind == "image":
            # Only for the scanner: a built image's files, read-only, at one fixed place.
            if set(fields) != {"type", "source", "target"} or not (
                re.fullmatch(r"[0-9a-f]{64}", source) and fields["target"] == SCANNED_IMAGE
            ):
                raise refuse("an image is mounted only by its ID, for the scanner")
            return
        if kind not in ("volume", "tmpfs") or (source and not VOLUME_NAME.fullmatch(source)):
            raise refuse("containers may use named volumes, not folders of the host")
        if kind == "volume":
            _mounted_volume(value)
    if name == "--device":
        _device(value)
    if name == "--log-opt" and lowered.startswith("path"):
        raise refuse("container logs stay where podman keeps them")
    if name == "--log-driver" and value not in ("journald", "k8s-file", "none", "passthrough"):
        raise refuse(f"the log driver {value[:40]} is not allowed through the agent")


class SubIds:
    """The ranges of IDs this host gives to containers (a test gives others)."""

    def ranges(self, path: str) -> list[tuple[int, int]]:
        try:
            with open(path, encoding="ascii", errors="replace") as fh:
                lines = [line.strip().split(":") for line in fh]
        except OSError:
            return []
        return [
            (int(f[1]), int(f[2]))
            for f in lines
            if len(f) == 3 and f[0] == "containers" and f[1].isdigit() and f[2].isdigit()
        ]


SUBIDS = SubIds()


def _own_ids(seen: list[tuple[str, str | None]]) -> tuple[int, int] | None:
    """The range `--uidmap` and `--gidmap` give (start, size), None without them. Only
    one range, the same for both, from the root of the container on, inside what the host
    keeps for containers; every mapping spelled out by hand stays within it."""
    uid = [v for n, v in seen if n == "--uidmap"]
    gid = [v for n, v in seen if n == "--gidmap"]
    own: tuple[int, int] | None = None
    if uid or gid:
        found = _OWN.fullmatch(uid[0] or "") if len(uid) == 1 and uid == gid else None
        if not found or any(n == "--userns" for n, _ in seen):
            raise refuse("a container takes one user range, the same for users and groups")
        own = int(found[1]), int(found[2])
        for path in ("/etc/subuid", "/etc/subgid"):
            if not own[1] or not any(
                start <= own[0] and own[0] + own[1] <= start + count
                for start, count in SUBIDS.ranges(path)
            ):
                raise refuse("the user range is not one this host keeps for containers")
    for name, value in seen:
        for sides in _IDMAP.findall(value or "") if name in _MOUNTING else []:
            for part in "#".join(sides).split("#"):
                found = _FIXED.fullmatch(part)
                if found and not (
                    own and own[0] <= int(found[2]) and int(found[2]) + int(found[3]) <= sum(own)
                ):
                    raise refuse("a mapping written out fits the container's own user range")
    return own


def _nested_stays_sealed(seen: list[tuple[str, str | None]], module: bool) -> None:
    """A container that starts containers of its own sees the paths under /proc that
    Podman masks, and with the module its profile allows the mounts of its inner
    containers. Only inside its own user namespace and without capabilities: there
    they show what the namespace may see, never the host's."""
    if ("--security-opt", NESTED_UNMASK) not in seen:
        if module:
            raise refuse("the module for nested containers is only for such a part")
        return
    userns = [v for n, v in seen if n == "--userns"]
    own = _own_ids(seen) is not None
    if not own and (
        not userns or not all(v and v.startswith(("auto", "container:")) for v in userns)
    ):
        raise refuse("a container that starts containers keeps its own user namespace")
    if ("--cap-drop", "ALL") not in seen and ("--cap-drop", "all") not in seen:
        raise refuse("a container that starts containers drops all capabilities first")


NO_NEW_PRIVILEGES = ("no-new-privileges", "no-new-privileges=true")
# What OpsTend 1.111.4 and earlier sent without the full floor: the port forwarders and
# the outbound proxy (no --userns), and the probes (no --userns, no no-new-privileges). A
# node that already updated still takes them from a leader that has not, for the time a
# rollout lasts. Bound to the exact shape: their images, no capabilities beyond the
# proxy's, no volumes, no devices.
EARLIER_FORWARDER = {"--detach", "--replace", "--name", "--label", "--network", "--dns",
                     "--cap-drop", "--cap-add", "--sysctl", "--security-opt", "--read-only",
                     "--memory", "--restart", "--publish", "--secret", "--health-cmd",
                     "--health-interval", "--health-retries", "--health-timeout",
                     "--health-start-period", "--ulimit", "--add-host", "--log-opt",
                     "--entrypoint"}  # fmt: skip
EARLIER_PROBE = {"--rm", "--interactive", "--network", "--cap-drop"}
EARLIER_IMAGES = {
    "forwarder": re.compile(r"docker\.io/library/haproxy:[0-9][0-9a-z.-]{0,40}"),
    "proxy": re.compile(r"docker\.io/ubuntu/squid:[0-9][0-9a-z._-]{0,40}"),
    "probe": re.compile(
        r"docker\.io/curlimages/curl(:[0-9][0-9a-z.-]{0,40})?(@sha256:[0-9a-f]{64})?"
    ),
}


def _earlier_form(seen: list[tuple[str, str | None]], image: str, nnp: bool) -> bool:
    """A forwarder, outbound proxy or probe as OpsTend 1.111.4 and earlier sent it."""
    names = {n for n, _ in seen}
    if "--userns" in names:
        return False
    if not nnp:
        return (
            names <= EARLIER_PROBE
            and "--rm" in names
            and bool(EARLIER_IMAGES["probe"].fullmatch(image))
        )
    caps = {
        c.strip().upper().removeprefix("CAP_")
        for n, v in seen
        if n == "--cap-add"
        for c in (v or "").split(",")
    }
    entry = {v for n, v in seen if n == "--entrypoint"}
    if not names <= EARLIER_FORWARDER or not entry <= {'["haproxy"]'}:
        return False
    if EARLIER_IMAGES["forwarder"].fullmatch(image):
        return not caps
    return bool(EARLIER_IMAGES["proxy"].fullmatch(image)) and caps <= {"SETUID", "SETGID"}


def _hardened(seen: list[tuple[str, str | None]], image: str) -> None:
    """Every container the agent starts has its own user namespace (root inside is an
    unprivileged ID of the host), drops all capabilities first and cannot gain new
    privileges: the floor OpsTend gives each one."""
    userns = [v for n, v in seen if n == "--userns"]
    own = bool(userns) and all(v and v.startswith(("auto", "container:")) for v in userns)
    own = (_own_ids(seen) is not None) or own  # judged first: it also reads the mappings
    drops = any(n == "--cap-drop" and (v or "").upper() == "ALL" for n, v in seen)
    nnp = any(n == "--security-opt" and v in NO_NEW_PRIVILEGES for n, v in seen)
    if own and drops and nnp:
        return
    if drops and _earlier_form(seen, image, nnp):
        return
    if not drops:
        raise refuse("a container drops all capabilities first (--cap-drop=ALL)")
    if not own:
        raise refuse("a container keeps its own user namespace (--userns=auto)")
    raise refuse("a container cannot gain new privileges (--security-opt=no-new-privileges)")


def _run(args: list[str], module: bool = False) -> None:
    """Options up to the image; what follows it runs inside the container."""
    seen: list[tuple[str, str | None]] = []
    i = 0
    while i < len(args):
        a = args[i]
        if not a.startswith("-"):
            if not IMAGE.fullmatch(a) or pathlike(a):
                raise refuse(f"podman runs images, not {a[:60]!r}")
            _nested_stays_sealed(seen, module)
            if "aquasec/trivy" in a and not SCANNER.fullmatch(a):
                raise refuse("the scanner runs only as the image OpsTend pinned by its digest")
            if SCANNER.fullmatch(a):
                if module:
                    raise refuse("the scanner never gets the module for nested containers")
                _scanner_run(args)
                return
            _hardened(seen, a)
            return  # what follows belongs to the container
        name, value = _option(a)
        if name not in RUN_OPTIONS:
            raise refuse(f"podman option {name[:40]} is not allowed through the agent")
        if RUN_OPTIONS[name] and value is None:
            i += 1
            if i >= len(args):
                raise refuse(f"podman option {name} needs a value")
            value = args[i]
        if value is not None:
            _run_value(name, value)
        seen.append((name, value))
        i += 1
    raise refuse("podman run needs an image")


# The public entry: Caddy says its version, checks a configuration and loads it, both
# from standard input and inside its own container. Nothing else is ever run inside a
# container.
ENTRY_ADMIN = "unix//tmp/caddy-admin.sock"
ENTRY_COMMANDS = (
    ["caddy", "version"],
    ["caddy", "validate", "--config", "-"],
    ["caddy", "reload", "--config", "-", "--address", ENTRY_ADMIN],
)
CONTAINER_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,80}")


# Images OpsTend builds from source (see opstend.builder.image): what `podman build` may
# be given. Each build has its own folder for the source, a network namespace that only
# reaches its outbound proxy, IDs of its own and no capabilities beyond a container's.
SCANNED_IMAGE = "/opstend-image"
# The name commands give the folder of the sources. Where a host keeps them: `agent_places`.
BUILD_ROOT = "/var/lib/opstend/builds"
BUILD_IDS = (1879048192, 65536)
BUILD_CAPS = {"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETUID", "SETGID"}
BUILD_FLAGS = {
    "--pull=never", "--http-proxy=false", "--cap-drop=ALL", "--security-opt=no-new-privileges",
    "--layers=false", "--rm", "--force-rm", "--format=oci", "--no-hosts", "--cpu-period=100000",
}  # fmt: skip
BUILD_PROXY_ARGS = {"HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"}
BUILD_NO_PROXY = {"NO_PROXY", "no_proxy"}
BUILD_LABELS = {
    "org.opencontainers.image.source", "org.opencontainers.image.revision",
    "org.opencontainers.image.version", "opstend.build",
}  # fmt: skip
BUILD_SOURCE = re.compile(re.escape(BUILD_ROOT) + r"/([a-z0-9][a-z0-9-]{0,40})/src(/[\w.@+-]+)*")
BUILT_IMAGE = re.compile(
    r"localhost/opstend-built/[a-z0-9][a-z0-9-]{0,80}:[a-z0-9][a-z0-9_.-]{0,127}"
)


# The scanner (Trivy, by digest) reads untrusted images and build inputs. It runs only in
# one constrained form, which `opstend.security.isolated` writes: no network, no sockets,
# no host folders, a read-only root, no capabilities but one to read files of other
# owners, limits on memory, processes and time. The target is one image mounted
# read-only by its ID, or an archive of it in a volume made for this scan. Anything else
# given to the scanner's image is refused here.
SCANNER = re.compile(
    r"docker\.io/aquasec/trivy:[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}@sha256:[0-9a-f]{64}"
)
SCAN_VOLUME = re.compile(r"opstend-trivy-[0-9a-f]{12,32}")
# A container lives on apart from `podman run`: ended with its job by this name.
SCAN_NAME = re.compile(r"opstend-scan-[0-9a-f]{16}")


def scanner_name(name: str) -> str:
    """`name` if it is a scanner's, else nothing: never a pattern, never another one."""
    return name if SCAN_NAME.fullmatch(name) else ""


def scan_container(argv: list[str]) -> str:
    """The name of the scanner this command starts, "" for every other command."""
    if argv[:2] != ["podman", "run"]:
        return ""
    for arg in argv[2:]:
        if not arg.startswith("-"):
            break
        if arg.startswith("--name="):
            return scanner_name(arg.removeprefix("--name="))
    return ""


def scanner_removal(name: str) -> list[str]:
    """Removes exactly this container; one that is gone already is no error."""
    return ["podman", "rm", "--force", "--ignore", "--time=0", name]


SCAN_ARCHIVE = re.compile(r"/scan/[0-9a-f]{64}\.tar")
SAVED_ARCHIVE = re.compile(
    r"/var/lib/containers/storage/volumes/(opstend-trivy-[0-9a-f]{12,32})/_data/([0-9a-f]{64})\.tar"
)
SCAN_RUN: dict[str, str | re.Pattern[str] | None] = {
    "--rm": None, "--pull": "never", "--read-only": None, "--network": "none",
    "--cap-drop": "ALL", "--cap-add": "DAC_OVERRIDE", "--log-driver": "none", "--security-opt": "no-new-privileges",
    "--memory": re.compile(r"[1-9][0-9]{2,4}m"), "--cpus": re.compile(r"[1-4]"),
    "--name": SCAN_NAME,
    "--cgroup-parent": THROWAWAY_SLICE,
    "--pids-limit": re.compile(r"[1-9][0-9]{2,3}"), "--timeout": re.compile(r"[1-9][0-9]{1,4}"),
    "--tmpfs": re.compile(r"/root/\.cache:rw,noexec,nosuid,size=[1-9][0-9]{1,3}m"),
    "--mount": re.compile(r"type=image,source=[0-9a-f]{64},target=" + re.escape(SCANNED_IMAGE)),
    "--volume": re.compile(r"opstend-trivy-[0-9a-f]{12,32}:/scan:ro"),
}  # fmt: skip
SCAN_NEEDED = {"--rm", "--pull", "--read-only", "--network", "--cap-drop", "--security-opt",
               "--log-driver",
               "--memory", "--cpus", "--pids-limit", "--timeout", "--tmpfs"}  # fmt: skip
SCAN_FLAGS = {"--quiet", "--skip-version-check", "--offline-scan", "--skip-db-update",
              "--skip-check-update", "--skip-java-db-update", "--license-full", "--no-progress"}  # fmt: skip
SCAN_VALUES = {
    "--format": {"cyclonedx", "json"},
    "--scanners": {"secret", "license", "misconfig", "secret,misconfig", "misconfig,secret"},
    "--misconfig-scanners": {"dockerfile"},
    "--image-config-scanners": {"secret", "misconfig", "secret,misconfig", "misconfig,secret"},
}  # fmt: skip


def _scanner_run(args: list[str]) -> None:
    """`podman run` of the scanner exactly as `opstend.security.isolated` writes it."""
    given: dict[str, str | None] = {}
    i = 0
    while not SCANNER.fullmatch(args[i]):
        name, value = _option(args[i])
        if value is None and name not in ("--rm", "--read-only"):
            raise refuse("the scanner takes its options as --name=value")
        if name not in SCAN_RUN or name in given:
            raise refuse(f"the scanner is not run with {name[:40]}")
        want = SCAN_RUN[name]
        if want is None:
            if value is not None:
                raise refuse(f"the scanner's {name} takes no value")
        elif isinstance(want, str):
            if value != want:
                raise refuse(f"the scanner runs with {name}={want}, not {str(value)[:40]!r}")
        elif value is None or not want.fullmatch(value):
            raise refuse(f"the scanner's {name} has a value OpsTend does not use")
        given[name] = value
        i += 1
    if not given.keys() >= SCAN_NEEDED:
        raise refuse("the scanner runs only with all of its limits")
    if ("--mount" in given) == ("--volume" in given):
        raise refuse("the scanner reads one image or one archive of it")
    tool = args[i + 1 :]
    if tool[:1] == ["rootfs"] and "--mount" in given:
        rest, target = tool[1:-1], tool[-1:]
        if target != [SCANNED_IMAGE]:
            raise refuse("the scanner reads the mounted image only")
    elif tool[:1] == ["image"] and "--volume" in given:
        rest, target = tool[1:], []
    elif tool[:1] == ["config"] and "--volume" in given:
        rest, target = tool[1:-1], tool[-1:]
        if target != ["/scan"]:
            raise refuse("the scanner reads the files of its volume only")
    else:
        raise refuse("the scanner reads a mounted image or an archive of one")
    seen: set[str] = set()
    j = 0
    while j < len(rest):
        name, value = _option(rest[j])
        if name in seen:
            raise refuse(f"the scanner is not run twice with {name[:40]}")
        seen.add(name)
        if name in SCAN_FLAGS and value is None:
            j += 1
            continue
        if value is None and j + 1 < len(rest):
            value = rest[j + 1]
            j += 1
        j += 1
        if name in SCAN_VALUES and value in SCAN_VALUES[name]:
            continue
        if name == "--input" and value and SCAN_ARCHIVE.fullmatch(value) and not target:
            continue
        raise refuse(f"the scanner is not run with {name[:40]}")
    if tool[:1] == ["config"] and "--misconfig-scanners" not in seen:
        raise refuse("the scanner is told what kind of file to check")
    if ("--input" in seen) != (not target and tool[:1] == ["image"]):
        raise refuse("the scanner reads an archive only through --input")


def _save(args: list[str]) -> None:
    """An image written as an archive into the volume of one scan, for the scanner to
    read its configuration too: `podman image save` in this one form."""
    found = SAVED_ARCHIVE.fullmatch(_option(args[1])[1] or "") if len(args) == 3 else None
    if (
        len(args) != 3
        or args[0] != "--format=docker-archive"
        or not args[1].startswith("--output=")
        or not found
        or args[2] != found.group(2)
    ):
        raise refuse("podman image save writes an archive of one image for the scanner only")


def _in_build(path: str, build: str) -> None:
    found = BUILD_SOURCE.fullmatch(path)
    if not found or found.group(1) != build or os.path.normpath(path) != path:
        raise refuse("podman build reads only the source OpsTend fetched for it")


def build_environment(argv: list[str]) -> dict[str, str]:
    # The overlay driver's ID-mapped mounts can commit host UIDs into image layers.
    # Keep the fixed user namespace and let storage translate ownership at commit.
    if argv[:2] == ["podman", "build"]:
        return {"_CONTAINERS_OVERLAY_DISABLE_IDMAP": "yes"}
    return {}


def _build(args: list[str]) -> None:
    """`podman build` exactly as `opstend.builder.image.build_command` writes it."""
    context = args[-1] if args else ""
    found = BUILD_SOURCE.fullmatch(context)
    if not found:
        raise refuse("podman build reads only the source OpsTend fetched for it")
    build = found.group(1)
    _in_build(context, build)
    first, size = BUILD_IDS
    seen: set[str] = set()
    for a in args[:-1]:
        if a in BUILD_FLAGS:
            seen.add(a)
            continue
        name, value = _option(a)
        if value is None or "\n" in value:
            raise refuse(f"podman build {name[:40]} is not allowed through the agent")
        if name == "--network":
            if not re.fullmatch(r"ns:/run/netns/netns-[0-9a-f-]{8,64}", value):
                raise refuse("a build runs only in the network OpsTend opened for it")
        elif name == "--cap-add":
            if not set(value.split(",")) <= BUILD_CAPS:
                raise refuse("a build gets no capabilities beyond those of every container")
        elif name in ("--userns-uid-map", "--userns-gid-map"):
            if value != f"0:{first}:{size}":
                raise refuse("a build runs with the IDs OpsTend keeps for builds")
        elif name == "--cgroup-parent":
            if value != THROWAWAY_SLICE:
                raise refuse("a container is put into OpsTend's slice for throwaway work only")
        elif name == "--memory":
            if not re.fullmatch(r"[1-9][0-9]{1,5}m", value):
                raise refuse("--memory takes megabytes")
        elif name == "--cpu-quota":
            if not re.fullmatch(r"[1-9][0-9]{3,6}", value):
                raise refuse("--cpu-quota takes a number")
        elif name == "--build-arg":
            key, _, given = value.partition("=")
            proxy = key in BUILD_PROXY_ARGS and re.fullmatch(
                r"http://\d{1,3}(\.\d{1,3}){3}:3128", given
            )
            if not (proxy or (key in BUILD_NO_PROXY and given == "localhost,127.0.0.1")):
                raise refuse("a build gets no build arguments but its proxy's address")
        elif name == "--label":
            key, _, given = value.partition("=")
            if key not in BUILD_LABELS or len(given) > 300:
                raise refuse(f"podman build --label {key[:40]} is not allowed through the agent")
        elif name == "--tag":
            if not BUILT_IMAGE.fullmatch(value):
                raise refuse("a built image is named under localhost/opstend-built/")
        elif name == "--file":
            _in_build(value, build)
        elif name == "--target":
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value):
                raise refuse("--target names a stage")
        elif name == "--platform":
            if value not in ("linux/amd64", "linux/arm64") or name in seen:
                raise refuse("a build targets one supported Linux platform")
        elif name == "--build-context":
            ref, _, context = value.partition("=")
            if not IMAGE.fullmatch(ref) or not re.fullmatch(
                r"container-image://[0-9a-f]{64}", context
            ):
                raise refuse("a cross-platform build can use only a local base image ID")
        else:
            raise refuse(f"podman build {name[:40]} is not allowed through the agent")
        seen.add(name)
    needed = {"--pull=never", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--network",
              "--userns-uid-map", "--userns-gid-map", "--memory", "--tag", "--file"}  # fmt: skip
    if not needed <= seen:
        missing = ", ".join(sorted(needed - seen))
        raise refuse(f"podman build needs {missing} through the agent")
    if "--build-context" in seen and "--platform" not in seen:
        raise refuse("a base image override needs a build platform")


def _exec(args: list[str]) -> None:
    if len(args) < 3 or args[0] != "-i" or not CONTAINER_NAME.fullmatch(args[1]):
        raise refuse("podman exec is not allowed through the agent")
    if args[2:] not in ENTRY_COMMANDS:
        raise refuse("inside a container only the public entry checks and loads its configuration")


def _podman(args: list[str]) -> None:
    nested = False
    if args[:2] == ["--module", NESTED_MODULE] or args[:1] == [f"--module={NESTED_MODULE}"]:
        # The one module: the profile of a part with containers of its own, written by
        # `opstend prepare-containers`. Only for starting such a part (see `_run`).
        args = args[2:] if args[0] == "--module" else args[1:]
        if args[:1] not in (["run"], ["create"]):
            raise refuse("the module for nested containers is only for starting a container")
        nested = True
    if args[:1] == ["exec"]:
        _exec(args[1:])
        return
    # `run` and `create` accept only the options listed above; what follows their
    # image belongs to the container.
    command = next((a for a in args if not a.startswith("-")), "")
    for a in args if command not in ("run", "create") else args[: args.index(command)]:
        if _option(a)[0] in PODMAN_GLOBAL or a.startswith("--privileged"):
            raise refuse(f"podman {_option(a)[0]} is not allowed through the agent")
    if args in (["--version"], ["version"]):
        return
    if args[:1] == ["build"]:
        _build(args[1:])
        return
    if not args or args[0] not in PODMAN:
        raise refuse(f"podman {(args or ['?'])[0][:40]} is not allowed through the agent")
    command, rest = args[0], args[1:]
    subcommands = PODMAN[command]
    if subcommands is None:
        _run(rest, nested)
        return
    if command == "rename":
        _rename(rest)
        return
    if command == "container" and rest[:1] == ["clone"]:
        # An OpsTend older than this one still asks for it (`copy_of` is what it does now).
        raise refuse(
            "a copy made by Podman's own clone loses its protection; update OpsTend and "
            "copy the container again"
        )
    key = command
    if subcommands:
        if not rest or rest[0] not in subcommands:
            sub = (rest or ["?"])[0][:40]
            raise refuse(f"podman {command} {sub} is not allowed through the agent")
        key, rest = f"{command} {rest[0]}", rest[1:]
    if key == "volume import":
        # Files for one scan, from standard input into the volume made for it.
        if len(rest) != 2 or rest[1] != "-" or not SCAN_VOLUME.fullmatch(rest[0]):
            raise refuse("podman volume import fills the volume of one scan from standard input")
        return
    if key == "image save":
        _save(rest)
        return
    if key == "secret create":
        # From standard input only: a file would be read as root, other drivers run
        # commands.
        if rest[-1:] != ["-"]:
            raise refuse("podman secrets come from standard input")
        rest = rest[:-1]
    options = PODMAN_OPTIONS.get(key, PODMAN_OPTIONS.get(command, {}))
    for a in _parse(rest, f"podman {key}", options, _podman_value, names=False):
        if not IMAGE.fullmatch(a) or pathlike(a):
            raise refuse(f"podman {key} accepts names here, not {a[:60]!r}")


IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@+-]{0,511}")
_LIST = {**FLAGS(["-a", "--all", "-q", "--quiet", "--no-trunc", "-n", "--noheading"], False),
         **FLAGS(["--format", "--filter", "-f"], True)}  # fmt: skip
_SHOW = {**_LIST, "--no-stream": False}
_INSPECT = {**FLAGS(["-s", "--size"], False), **FLAGS(["--format", "-f", "--type"], True)}
_LIFE = {**FLAGS(["-f", "--force", "-a", "--all", "-i", "--ignore", "-v", "--volumes", "--depend"], False),
         **FLAGS(["-t", "--time", "-s", "--signal"], True)}  # fmt: skip
PODMAN_OPTIONS: dict[str, dict[str, bool]] = {
    **dict.fromkeys(["start", "stop", "restart", "kill", "pause", "unpause", "rm", "wait",
                     "container rm", "container start", "container stop",
                     "container restart", "image rm", "image prune", "network rm",
                     "volume rm", "secret rm"], _LIFE),
    **dict.fromkeys(["ps", "images", "image ls", "image list", "container ls",
                     "container list", "network ls", "volume ls", "secret ls", "stats",
                     "top", "port", "info"], _SHOW),
    **dict.fromkeys(["inspect", "image inspect", "container inspect", "network inspect",
                     "volume inspect", "secret inspect", "image exists", "container exists",
                     "network exists", "volume exists", "secret exists", "network reload",
                     "healthcheck run"], _INSPECT),
    "logs": {**FLAGS(["-t", "--timestamps", "-n", "--names"], False),
             **FLAGS(["--tail", "--since", "--until"], True)},
    "pull": {**FLAGS(["-q", "--quiet"], False),
             **FLAGS(["--arch", "--os", "--platform", "--retry"], True)},
    "network create": {**FLAGS(["--internal", "--ipv6", "--disable-dns", "--ignore"], False),
                       **FLAGS(["--label", "-d", "--driver", "--subnet", "--gateway",
                                "--ip-range", "--opt", "-o", "--interface-name", "--dns"],
                               True)},
    "network connect": {**FLAGS(["--alias", "--ip", "--ip6", "--mac-address"], True)},
    "network disconnect": FLAGS(["-f", "--force"], False),
    "volume create": {"--label": True, "-l": True, "--ignore": False},
    "secret create": {"--replace": False, "--label": True, "-l": True},
    # Only the restart policy: whether a container a person stopped starts at boot.
    "update": {"--restart": True},
}  # fmt: skip

RESTART_POLICIES = {"no", "always"}


def _podman_value(name: str, value: str) -> None:
    if name == "--restart" and value not in RESTART_POLICIES:
        raise refuse(f"the restart policy {value[:40]} is not allowed through the agent")
    if name in ("-d", "--driver") and value not in ("bridge", "macvlan", "ipvlan"):
        raise refuse(f"the network driver {value[:40]} is not allowed through the agent")


DNF_OPTIONS = {**FLAGS(["-q", "-y", "--refresh", "--security", "--assumeyes", "--quiet", "-C",
                        "--cacheonly"], False)}  # fmt: skip
DNF_VERBS = {"makecache", "check-update", "upgrade", "update", "install", "updateinfo",
             "list", "info", "needs-restarting"}  # fmt: skip
ZYPPER_OPTIONS = {**FLAGS(["-n", "-q", "--non-interactive", "--quiet", "--dry-run"], False),
                  "--category": True}  # fmt: skip
ZYPPER_VERBS = {"refresh", "update", "up", "patch", "install", "in", "list-updates", "lu",
                "list-patches", "lp", "needs-rebooting", "patch-check"}  # fmt: skip
APK_OPTIONS = FLAGS(
    ["-q", "-u", "-v", "--no-cache", "--quiet", "--upgrade", "-U", "--installed"], False
)
APK_VERBS = {"update", "upgrade", "add", "info", "list", "version"}
FACTS = FLAGS(["-a", "-n", "-m", "-r", "-s", "-v", "-p", "-i", "-o", "-J", "-b", "-d", "-h",
               "-l", "-e", "-x", "--json", "--bytes", "--human"], False)  # fmt: skip

SNAPSHOT_NUMBER = re.compile(r"[1-9][0-9]{0,8}")


def _snapper(args: list[str]) -> None:
    """The way back of a host update: OpsTend's own pre and post snapshots of the root
    configuration, going back to one, and removing them. Nothing else: no other
    configuration, no changes of settings, no files restored one by one."""
    number = SNAPSHOT_NUMBER.fullmatch
    rest = args[1:] if args[:1] == ["-q"] else []
    common = ["--cleanup-algorithm", "number", "--print-number", "--description",
              "OpsTend update"]  # fmt: skip
    if rest == ["list-configs"]:
        return
    if rest[:3] == ["create", "--type", "pre"] and rest[3:] == common:
        return
    if (
        rest[:5] == ["create", "--type", "post", "--pre-number", rest[4] if len(rest) > 4 else ""]
        and number(rest[4])
        and rest[5:] == common
    ):
        return
    if len(rest) == 2 and rest[0] == "rollback" and number(rest[1]):
        return
    if 2 <= len(rest) <= 3 and rest[0] == "delete" and all(number(n) for n in rest[1:]):
        return
    raise refuse("snapper is allowed only for OpsTend's own snapshots of updates")


RULES: dict[str, Rule] = {
    "cat": _cat,
    "apt-get": _apt,
    "apt": _apt,
    "dpkg-query": _dpkg_query,
    "dnf": _rule("dnf", DNF_OPTIONS, DNF_VERBS),
    "yum": _rule("yum", DNF_OPTIONS, DNF_VERBS),
    "needs-restarting": _rule("needs-restarting", FLAGS(["-r"], False)),
    "zypper": _rule("zypper", ZYPPER_OPTIONS, ZYPPER_VERBS),
    "apk": _rule("apk", APK_OPTIONS, APK_VERBS),
    "pacman": _pacman,
    "checkupdates": _rule("checkupdates", FLAGS(["--nosync"], False)),
    "snapper": _snapper,
    "rpm": _rpm,
    "systemctl": _systemctl,
    "systemd-inhibit": _exactly("systemd-inhibit", ["--list", "--no-pager"]),
    "rc-service": _rule("rc-service", {}),
    "rc-update": _rule("rc-update", {}),
    "journalctl": _rule("journalctl", JOURNALCTL_OPTIONS),
    "loginctl": _rule("loginctl", {"--no-pager": False},
                      {"list-sessions", "list-users", "show-session", "show-user"}),
    "hostnamectl": _rule("hostnamectl", {"--json": True, "--static": False}, {"status"}),
    "ip": _ip,
    "wg": _wg,
    "nft": _nft,
    "ss": _ss,
    "udevadm": _exactly("udevadm", ["info", "--export-db"]),
    "find": _exactly("find", ["/dev", "-maxdepth", "4", "-type", "c"]),  # device files
    "sshd": _exactly("sshd", ["-T"]),
    "reboot": _exactly("reboot", []),  # OpenRC; systemd machines use systemctl
    "bridge": _bridge,
    "ethtool": _rule("ethtool", FLAGS(["-i", "-S", "-P", "-k", "--json"], False)),
    "lldpctl": _rule("lldpctl", {"-f": True}),
    "nvidia-smi": _rule("nvidia-smi", {**FLAGS(["-L", "-q", "--list-gpus"], False),
                                       **FLAGS(["--query-gpu", "--format"], True)}),
    "uname": _rule("uname", FACTS),
    "nproc": _rule("nproc", {"--all": False}),
    "free": _rule("free", FACTS),
    "lscpu": _rule("lscpu", FACTS),
    "lsblk": _rule("lsblk", {**FACTS, "-o": True, "--output": True}),
    "df": _rule("df", {**FACTS, "--output": True}),
    "virsh": _virsh,
    # Only asked whether they are installed (before a VM is offered).
    "qemu-img": _exactly("qemu-img", ["--version"]),
    "genisoimage": _exactly("genisoimage", ["--version"]),
    "xorriso": _exactly("xorriso", ["-version"]),
    "mkisofs": _exactly("mkisofs", ["--version"]),
    "virt-clone": _rule("virt-clone", {**FLAGS(["--original", "--name", "-n", "-o"], True),
                                       "--auto-clone": False}),
    "restic": _restic,
    "trivy": _trivy,
    "podman": _podman,
    "docker": _podman,
}  # fmt: skip


def check(prog: str, args: list[str]) -> None:
    """Every program on the allowlist has a rule here; one without is refused."""
    rule = RULES.get(prog)
    if rule is None or prog in REFUSED:
        raise refuse(f"{prog} is not allowed through the agent")
    rule(args)
