"""Any Linux server on any architecture.

The adapter detects the distribution, CPU architecture, package manager and
init system, then offers the same functions as Proxmox where the host can
provide them: Podman containers and libvirt VMs with power actions, snapshots
(libvirt), backups, clones and live migration (libvirt), plus package
inventory and updates for apt, dnf/yum, zypper, apk and pacman.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import platform as pyplatform
import re
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from typing import Any

from opstend import agent_rules
from opstend.adapters.base import Bridge, Capability, GuestAction, Inventory, Unsupported
from opstend.adapters.runner import CommandError, Runner
from opstend.core.models import (
    Facts,
    Guest,
    GuestKind,
    GuestState,
    Health,
    Host,
    HostDevice,
    Nic,
    Observed,
    Platform,
    Resources,
    Snapshot,
    Update,
    Usage,
)
from opstend.i18n import tr
from opstend.updates import zfs_boot
from opstend.updates.host_way_back import SNAPPER_OS, parse_snapper_configs
from opstend.workloads import hostprep

log = logging.getLogger("opstend.linux")

ARCH_ALIASES = {
    "x86_64": "amd64",
    "amd64": "amd64",
    "aarch64": "arm64",
    "arm64": "arm64",
    "armv7l": "armv7",
    "armv7": "armv7",
    "armv6l": "armv6",
    "i686": "386",
    "i386": "386",
    "ppc64le": "ppc64le",
    "s390x": "s390x",
    "riscv64": "riscv64",
    "loongarch64": "loong64",
}

# What a machine is reserved for, written when OpsTend made it for one purpose.
ROLE_FILE = "/etc/opstend/role"
ROLE = re.compile(r"^[a-z][a-z-]{0,31}$")


def normalize_arch(machine: str) -> str:
    return ARCH_ALIASES.get(machine.strip().lower(), machine.strip().lower())


def parse_os_release(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip().strip('"').strip("'")
    return out


SEED_TOOLS = ("genisoimage", "xorriso", "mkisofs")


def package_manager_for(os_release: dict[str, str]) -> str:
    ids = {os_release.get("ID", "")} | set(os_release.get("ID_LIKE", "").split())
    if ids & {"debian", "ubuntu", "raspbian", "linuxmint", "pop"}:
        return "apt"
    if ids & {"alpine"}:
        return "apk"
    if ids & {"arch", "manjaro", "endeavouros"}:
        return "pacman"
    if ids & {"opensuse", "suse", "sles", "opensuse-leap", "opensuse-tumbleweed"}:
        return "zypper"
    if ids & {"fedora", "rhel", "centos", "rocky", "almalinux", "ol", "amzn"}:
        return "dnf"
    return "unknown"


class UpdatesUnknown(RuntimeError):
    """Nobody can tell which updates there are; `why` as in `Host.update_problem`."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


# --- update parsers ---------------------------------------------------------


# The packages of a kernel itself and the ones that pull in each new kernel (Debian,
# Ubuntu, Proxmox VE): installing one takes effect only after a reboot. Not the helper
# scripts, nor debug symbols.
KERNEL_PACKAGE = re.compile(
    r"(?:linux-image|proxmox-kernel|pve-kernel)-(?!helper$)\S+?(?<!-dbg)(?<!-dbgsym)"
)
# The kernels themselves, as `dpkg-query` lists them: `linux-image-6.12.48+deb13-amd64`,
# `proxmox-kernel-7.0.14-33-pve-signed`; never a package that only depends on one.
KERNEL_IMAGE = re.compile(
    r"linux-image-(?:unsigned-)?\d\S*?(?<!-dbg)(?<!-dbgsym)|(?:proxmox|pve)-kernel-\d\S*-pve(?:-signed)?"
)
# Exactly the patterns the agent lets `dpkg-query` look for (agent_rules.KERNEL_PATTERNS).
KERNEL_QUERY = [
    "dpkg-query", "-W", "-f", "${Package}\t${db:Status-Abbrev}\t${db-fsys:Last-Modified}\n",
    "linux-image-*", "proxmox-kernel-*", "pve-kernel-*",
]  # fmt: skip


def parse_apt_simulate(text: str) -> list[dict[str, Any]]:
    """`apt-get -s full-upgrade`: `Inst pkg [old] (new Origin:release [arch])`. A package
    without `[old]` is new: a dependency an update needs, such as a new kernel."""
    out = []
    for m in re.finditer(r"^Inst (\S+) (?:\[(\S+)\] )?\((\S+) ([^\[)]*)", text, re.M):
        name, old, new, origin = m.groups()
        out.append(
            {
                "name": name,
                "current": old or "",
                "available": new,
                "security": "security" in origin.lower(),
                "reboot": bool(KERNEL_PACKAGE.fullmatch(name)),
            }
        )
    return out


def parse_apt_removals(text: str) -> list[str]:
    """`apt-get -s …`: the packages it would remove (`Remv pkg [version]`), sorted."""
    return sorted({m.group(1) for m in re.finditer(r"^Remv (\S+)", text, re.M)})


def kernel_installed_since(text: str, boot: int) -> bool:
    """`KERNEL_QUERY`: whether a kernel was installed or changed after the machine
    started (`boot`, seconds since 1970). After the reboot it no longer counts, even when
    the machine starts an older kernel on purpose."""
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 3 or not KERNEL_IMAGE.fullmatch(parts[0]):
            continue
        if parts[1].strip() == "ii" and parts[2].strip().isdigit() and int(parts[2]) > boot:
            return True
    return False


def parse_boot_time(text: str) -> int | None:
    """`/proc/stat`: when the machine started (`btime`), in seconds since 1970."""
    m = re.search(r"^btime (\d+)$", text, re.M)
    return int(m.group(1)) if m else None


def _apt_security_names(found: list[dict[str, Any]]) -> list[str]:
    """The installed packages whose new version comes from a security archive. A new
    package (a new kernel) comes along with the one that needs it."""
    names = sorted({u["name"] for u in found if u["security"] and u["current"]})
    if not all(APT_PACKAGE.fullmatch(n) for n in names):
        raise CommandError(["apt-get"], 1, "unexpected package name")
    return names


def _apt_install(names: list[str], *options: str) -> list[str]:
    return ["apt-get", *options, "-q", "install", "--only-upgrade", *names]


def parse_dnf_check_update(text: str, security: set[str]) -> list[dict[str, Any]]:
    out = []
    for line in text.splitlines():
        parts = line.split()
        if (
            len(parts) != 3
            or "." not in parts[0]
            or line.startswith(("Last metadata", "Obsoleting"))
        ):
            continue
        name = parts[0].rsplit(".", 1)[0]
        out.append(
            {"name": name, "current": "", "available": parts[1], "security": name in security}
        )
    return out


def parse_dnf_security(text: str) -> set[str]:
    """`dnf updateinfo list --security`. dnf 4 writes "ID Important/Sec. package",
    dnf 5 (Fedora 41 and later) "ID security Important package issued".
    """
    names = set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 3 and "/Sec" in parts[1]:
            package = parts[2]
        elif len(parts) >= 4 and parts[1] == "security":
            package = parts[3]
        else:
            continue
        names.add(re.sub(r"-[^-]+-[^-]+$", "", package))
    return names


def parse_zypper_lu(text: str) -> list[dict[str, Any]]:
    out = []
    for line in text.splitlines():
        cols = [c.strip() for c in line.split("|")]
        if len(cols) >= 6 and cols[0] == "v":
            out.append(
                {"name": cols[2], "current": cols[3], "available": cols[4], "security": False}
            )
    return out


def parse_apk_upgradable(text: str) -> list[dict[str, Any]]:
    """`apk -u list`: `name-new arch {origin} (license) [upgradable from: name-old]`. The
    origin is the source package, which Alpine's advisories name."""
    out = []
    for m in re.finditer(
        r"^(\S+?)-(\d\S*-r\d+) (?:\S+ \{([^}\s]+)\} )?.*\[upgradable from: \S+?-(\d\S*-r\d+)\]",
        text,
        re.M,
    ):
        out.append(
            {
                "name": m.group(1),
                "current": m.group(4),
                "available": m.group(2),
                "security": False,
                "source": m.group(3) or "",
            }
        )
    return out


ZYPPER_UPGRADED = re.compile(r"^The following (?:\d+ )?packages? (?:is|are) going to be upgraded:$")


def parse_zypper_summary(text: str) -> set[str] | None:
    """The packages `zypper patch --dry-run` would upgrade. None when the answer is
    neither a summary nor "Nothing to do": then nobody knows."""
    names: set[str] = set()
    inside, understood = False, False
    for line in text.splitlines():
        if ZYPPER_UPGRADED.match(line.strip()):
            inside = understood = True
            continue
        if inside and line.startswith(" ") and line.strip():
            # A name carries its architecture when that changes (name.arch).
            names.update(re.sub(r"\.(noarch|x86_64|aarch64|i[3-6]86|ppc64le|s390x)$", "", n)
                         for n in line.split())  # fmt: skip
            continue
        inside = False
        if line.strip() == "Nothing to do." or re.match(r"^\d+ packages? to ", line.strip()):
            understood = True
    return names if understood else None


def parse_checkupdates(text: str) -> list[dict[str, Any]]:
    out = []
    for m in re.finditer(r"^(\S+) (\S+) -> (\S+)$", text, re.M):
        out.append(
            {"name": m.group(1), "current": m.group(2), "available": m.group(3), "security": False}
        )
    return out


# --- installed packages (security scans) --------------------------------------

INSTALLED = {
    # Debian, Ubuntu and Alpine keep their advisories under the source package: libssl3t64
    # is fixed as openssl. The lists name the source package and its version.
    "apt": [
        "dpkg-query",
        "-W",
        "-f",
        "${Package}\t${Version}\t${Architecture}\t${source:Package}\t${source:Version}\n",
    ],
    "dnf": ["rpm", "-qa", "--qf", "%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{ARCH}\n"],
    "zypper": ["rpm", "-qa", "--qf", "%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{ARCH}\n"],
    "apk": ["apk", "list", "--installed"],
    "pacman": ["pacman", "-Q"],
}
APK_LINE = re.compile(r"^(\S+?)-(\d[^-\s]*-r\d+)\s+\S+\s+\{([^}]+)\}")

# Arch Linux ARM builds most packages from the recipes of Arch Linux, with the same
# versions: the Arch Linux security tracker speaks for those. What it does not speak for:
# the repositories only Arch Linux ARM has, packages no repository has, and the kernels
# and boot files of the boards, which sit in `core` with names Arch Linux does not know.
ARM_ONLY_REPOS = ("alarm", "aur")
ARM_ONLY_NAMES = re.compile(
    r"linux-(?:aarch64|armv7|rpi|gru|oak|odroid|espressobin)(?:-.+)?|archlinuxarm-keyring"
)
SYNC_LINE = re.compile(r"^(\S+) (\S+) (\S+)( \[installed.*)?$")

ECOSYSTEM = {"apt": "Debian", "dnf": "Red Hat", "zypper": "SUSE", "apk": "Alpine", "pacman": "Arch"}


def parse_installed(manager: str, text: str) -> list[tuple[str, str]]:
    """(name, version) of what is installed, as the advisories of the distribution name it:
    source packages on Debian, Ubuntu and Alpine, each once."""
    pkgs: list[tuple[str, str]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if manager in ("apt", "dnf", "zypper"):
            parts = line.split("\t")
            if len(parts) >= 5 and parts[3].strip():
                name, version = parts[3].strip(), parts[4].strip() or parts[1]
            elif len(parts) >= 2:
                name, version = parts[0], parts[1]
            else:
                continue
            version = version[2:] if version.startswith("0:") else version
            if (name, version) not in pkgs:
                pkgs.append((name, version))
        elif manager == "apk":
            m = APK_LINE.match(line.strip())
            if m and (m.group(3), m.group(2)) not in pkgs:
                pkgs.append((m.group(3), m.group(2)))
            elif not m:
                plain = re.match(r"^(.+?)-(\d[^-]*-r\d+)$", line.strip())
                if plain and (plain.group(1), plain.group(2)) not in pkgs:
                    pkgs.append((plain.group(1), plain.group(2)))
        elif manager == "pacman":
            parts = line.split()
            if len(parts) == 2:
                pkgs.append((parts[0], parts[1]))
    return pkgs


# Fetch the package lists; without this, "no updates" may only mean that nobody looked.
# Not every distribution does it by itself. checkupdates syncs a copy of its own, since
# syncing pacman's without upgrading would invite partial upgrades. Its copy lives in
# /tmp by default, which a reboot empties; this place survives one.
CHECKUPDATES_DB = "/var/cache/opstend/checkupdates"  # the agent allows only this one
CHECKUPDATES_ENV = {"CHECKUPDATES_DB": CHECKUPDATES_DB}
REFRESH = {
    "apt": ["apt-get", "-q", "-o", "APT::Update::Error-Mode=any", "update"],
    "dnf": ["dnf", "-q", "--refresh", "makecache"],
    "zypper": ["zypper", "-n", "-q", "refresh"],
    "apk": ["apk", "update", "-q"],
    "pacman": ["checkupdates"],
}
REFRESH_EVERY = 6 * 3600.0
RETRY_AFTER = 3600.0
RETRY_BUSY = 60.0  # another program held the package manager's lock
STALE_AFTER = 24 * 3600.0  # a failure is only worth telling when the lists are this old
ZYPPER_LOCKED = 7  # somebody else is using the package manager right now

# apt: `full-upgrade`, as Proxmox VE requires. A plain `upgrade` holds back every update
# that needs a new package (a new kernel, a new dependency of pve-manager) and never says
# so. It may remove packages, though: those were shown and approved (`APT_NO_REMOVAL`).
APT_SIMULATE = ["apt-get", "-s", "-q", "full-upgrade"]
APT_FULL_UPGRADE = ["apt-get", "-y", "-q", "-o", "Dpkg::Options::=--force-confold", "full-upgrade"]
# apt then refuses to remove anything itself, whatever it found meanwhile.
APT_NO_REMOVAL = ["-o", "APT::Get::Remove=false"]
UPGRADE = {
    "apt": [["apt-get", "update", "-q"], APT_FULL_UPGRADE],
    "dnf": [["dnf", "-y", "-q", "upgrade"]],
    "zypper": [["zypper", "-n", "-q", "update"]],
    "apk": [["apk", "update", "-q"], ["apk", "upgrade", "-q"]],
    "pacman": [["pacman", "-Syu", "--noconfirm"]],
}
APT_PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]+(:[a-z0-9]+)?")
PACKAGE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+@-]{0,200}")
SECURITY_ONLY = {
    "dnf": [["dnf", "-y", "-q", "upgrade", "--security"]],
    "zypper": [["zypper", "-n", "-q", "patch", "--category", "security"]],
}
# What `zypper patch --category security` would upgrade, without changing anything.
ZYPPER_SECURITY_DRY_RUN = ["zypper", "-n", "patch", "--dry-run", "--category", "security"]
ZYPPER_DONE = {0, 100, 101, 102, 103}  # zypper's "fine, and something to tell"
OPSTEND = "/opt/opstend/current/bin/opstend"  # the agent runs the probe through it
REACH_EVERY = 600.0  # seconds a probe of a name counts


@dataclass
class HostFacts:
    hostname: str = ""
    os: dict[str, str] = field(default_factory=dict)
    arch: str = ""
    kernel: str = ""
    manager: str = "unknown"
    init: str = "unknown"
    cpus: int = 0
    memory_mb: int = 0
    podman: bool = False
    podman_version: str = ""
    id_ranges: bool | None = None  # see `core.models.Facts.id_ranges`
    id_widening: dict[str, list[int]] | None = None
    id_widening_waits: bool = False
    libvirt: bool = False
    kvm: bool = False  # the processor can virtualise (vmx or svm)
    vm_missing: list[str] | None = None  # see `core.models.Facts.vm_missing`
    # The version of Proxmox VE (its package pve-manager); "" when it is none, None when
    # it was not read (not a dpkg system, or an agent of an earlier version).
    proxmox: str | None = None

    zfs_boot: bool = False
    snapper: bool = False  # a snapper configuration covers the btrfs root (openSUSE)
    # Arch Linux: what keeps pacman from working here, as in `Host.update_problem`
    # ("tools": fakeroot or checkupdates missing; "sandbox": its download sandbox
    # cannot work in this container).
    pacman_problem: str = ""
    # What the machine is reserved for (`/etc/opstend/role`, e.g. "directory"); "" for none.
    role: str = ""

    @property
    def security(self) -> str:
        """Where its knowledge of security updates comes from (updates.host_security)."""
        from opstend.updates.host_security import source_for

        return source_for(self.manager, self.os.get("ID", ""))


def pacman_sandbox_off(conf: str) -> bool:
    """Whether /etc/pacman.conf turns pacman's download sandbox off."""
    return any(line.strip() == "DisableSandbox" for line in conf.splitlines())


def refresh_failure(stderr: str) -> str:
    """Why fetching the package lists failed, as in `Host.update_problem`."""
    text = stderr.lower()
    if "fakeroot" in text:
        return "tools"
    if "sandbox" in text or "landlock" in text:
        return "sandbox"
    return "refresh"


def parse_meminfo(text: str) -> tuple[int, int]:
    values = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if rest.strip():
            values[key] = int(rest.split()[0])
    total = values.get("MemTotal", 0) // 1024
    available = values.get("MemAvailable", values.get("MemFree", 0)) // 1024
    return total, total - available


def df_row(text: str, path: str = "/var/lib") -> tuple[int, int, int] | None:
    """Size, used and available space in 1K blocks of the file system `path` is on,
    from plain `df` (GNU and BusyBox print the same columns). BusyBox puts a long device
    name on a line of its own, so its numbers continue on the next line.
    """
    best: tuple[int, int, int, int] | None = None  # length of mount point, size, used, free
    words: list[str] = []
    for line in text.splitlines()[1:]:
        words += line.split()
        if len(words) < 6:
            continue
        size, used, free, mount = words[1], words[2], words[3], " ".join(words[5:])
        words = []
        if not (size.isdigit() and used.isdigit() and free.isdigit()):
            continue
        inside = path == mount or path.startswith(mount.rstrip("/") + "/")
        if inside and (best is None or len(mount) > best[0]):
            best = (len(mount), int(size), int(used), int(free))
    return best[1:] if best is not None else None


def parse_df(text: str, path: str = "/var/lib") -> tuple[int, int] | None:
    """Size and used space in GB of the file system `path` is on, from plain `df`."""
    row = df_row(text, path)
    return (row[0] // 1024**2, row[1] // 1024**2) if row is not None else None


# The instruction sets an adapter can ask for, and what /proc/cpuinfo calls each (x86
# `flags`, Arm `Features`).
CPU_FEATURES: dict[str, tuple[str, ...]] = {
    "sse4_2": ("sse4_2",),
    "avx": ("avx",),
    "avx2": ("avx2",),
    "fma": ("fma",),
    "f16c": ("f16c",),
    "avx512f": ("avx512f",),
    "avx512vnni": ("avx512_vnni",),
    "aes": ("aes",),
    "neon": ("asimd", "neon"),
    "dotprod": ("asimddp",),
    "sve": ("sve",),
    "i8mm": ("i8mm",),
}
# The device files of the machine, to tell its devices from those udev only knows of.
DEVICE_NODES = ["find", "/dev", "-maxdepth", "4", "-type", "c"]
# Where rootful Podman keeps images and volumes.
CONTAINER_STORAGE = "/var/lib/containers/storage"


def parse_cpuinfo(text: str) -> list[str] | None:
    """The instruction sets of `CPU_FEATURES` that every core has, or None when the file
    lists none (as on architectures that describe their processor otherwise)."""
    cores = []
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if key.strip() in ("flags", "Features"):
            cores.append(set(value.split()))
    if not cores:
        return None
    shared = set.intersection(*cores)
    return sorted(name for name, spelled in CPU_FEATURES.items() if shared.intersection(spelled))


# Whether pve-manager is installed, and its version (dpkg-query exits 1 when unknown).
PVE_QUERY = ["dpkg-query", "-W", "-f", "${db:Status-Status} ${Version}", "pve-manager"]


def parse_pve_manager(text: str) -> str:
    """`installed 9.2.2` -> `9.2.2`; anything else (removed, unknown) -> ``."""
    state, _, version = text.strip().partition(" ")
    return version.strip() if state == "installed" else ""


def parse_podman_version(text: str) -> str:
    found = re.search(r"version\s+(\d+(?:\.\d+)+)", text)
    return found.group(1) if found else ""


# What `podman-restart.service` starts at boot.
ALWAYS_STARTED = ["podman", "ps", "--all", "--filter", "restart-policy=always",
                  "--format", "json"]  # fmt: skip


def parse_always_started(text: str) -> dict[str, tuple[bool, int]]:
    """The containers of `ALWAYS_STARTED` that are not OpsTend's own (it looks after
    those itself), by name: whether each runs, and when it was last started."""
    return {
        str((c.get("Names") or [c.get("Id", "")[:12]])[0]): (
            c.get("State") == "running",
            int(c.get("StartedAt") or 0),
        )
        for c in json.loads(text or "[]")
        if "opstend.workload" not in (c.get("Labels") or {})
    }


async def with_files(runner: Runner, devices: list[HostDevice]) -> list[HostDevice]:
    """Only the devices that have their file here: in a container udev lists those of the
    machine underneath. Unchanged when the files cannot be listed (an agent of an earlier
    version).
    """
    if not devices:
        return devices
    try:
        listed = await runner.run(DEVICE_NODES, check=False, timeout=30)
    except (CommandError, OSError):
        return devices
    files = set(listed.stdout.split())
    return [d for d in devices if d.path in files] if files else devices


GPU_MEMORY_FILES = {
    "vram_total_mb": "mem_info_vram_total",
    "vram_used_mb": "mem_info_vram_used",
    "gtt_total_mb": "mem_info_gtt_total",
    "gtt_used_mb": "mem_info_gtt_used",
}


async def with_gpu_memory(runner: Runner, devices: list[HostDevice]) -> list[HostDevice]:
    """The memory of each GPU as its driver says it (amdgpu, in bytes); a value it does
    not say, or an agent of an earlier version refuses to read, stays unknown."""
    for d in devices:
        node = re.fullmatch(r"/dev/dri/(renderD[0-9]{1,4})", d.path or "")
        if d.kind != "gpu" or node is None:
            continue
        for attribute, name in GPU_MEMORY_FILES.items():
            try:
                found = await runner.run(
                    ["cat", f"/sys/class/drm/{node.group(1)}/device/{name}"], check=False
                )
            except (CommandError, OSError):
                continue
            text = found.stdout.strip()
            if found.code == 0 and text.isdigit():
                setattr(d, attribute, int(text) // 2**20)
    return devices


def _env_values(command: list[str]) -> list[str]:
    """The values given to a container's environment: a secret must not reach a message
    or the job's record."""
    given = [b for a, b in itertools.pairwise(command) if a in ("--env", "-e")]
    given += [a.split("=", 1)[1] for a in command if a.startswith(("--env=", "-e="))]
    values = (g.partition("=")[2] for g in given)
    return sorted((v for v in values if len(v) > 2), key=len, reverse=True)


def parse_podman_ps(text: str, host_id: str) -> list[Guest]:
    guests = []
    for c in json.loads(text or "[]"):
        name = (c.get("Names") or [c.get("Id", "")[:12]])[0]
        state = str(c.get("State", "")).lower()
        guests.append(
            Guest(
                id=f"{host_id}:podman:{name}",
                host_id=host_id,
                kind=GuestKind.CONTAINER,
                native_id=name,
                name=name,
                image=c.get("Image"),
                state=GuestState.RUNNING
                if state == "running"
                else (GuestState.PAUSED if state == "paused" else GuestState.STOPPED),
                nics=[Nic(name=n, ips=[]) for n in (c.get("Networks") or [])],
                tags=[
                    f"{k}={v}"
                    for k, v in sorted((c.get("Labels") or {}).items())
                    if k.startswith("opstend.")
                ],
                observed=Observed(source="podman"),
            )
        )
    return guests


def parse_virsh_list(text: str) -> list[tuple[str, str]]:
    out = []
    for line in text.splitlines()[2:]:
        parts = line.split(None, 2)
        if len(parts) == 3:
            out.append((parts[1], parts[2].strip()))
    return out


def parse_virsh_domiflist(text: str) -> list[Nic]:
    nics = []
    for line in text.splitlines()[2:]:
        parts = line.split()
        if len(parts) == 5:
            nics.append(
                Nic(name=parts[0], bridge=parts[2] if parts[2] != "-" else None, mac=parts[4])
            )
    return nics


@dataclass(frozen=True)
class Unprotected:
    name: str
    original: str  # the container it was copied from, by the command; "" if it is none
    original_stands: bool  # that one still exists, with its protection
    # Of a copy whose original is gone (`workloads.protect_orphan`): who moves with it and
    # which volumes, or why it cannot be created anew; and that doing so was begun.
    members: tuple[str, ...] = field(default=(), compare=False)
    volumes: tuple[str, ...] = field(default=(), compare=False)
    blocked: str = field(default="", compare=False)
    unfinished: bool = field(default=False, compare=False)


def _named(command: list[str]) -> str:
    for i, arg in enumerate(command):
        if arg == "--name" and i + 1 < len(command):
            return str(command[i + 1])
        if str(arg).startswith("--name="):
            return str(arg).split("=", 1)[1]
    return ""


def _protected(data: dict[str, Any]) -> bool:
    """Its own user namespace, dropped capabilities and no-new-privileges, as Podman
    says they are now (not as the command asked)."""
    ids = data.get("ids") or {}
    own = bool(ids.get("UidMap")) or str(data.get("userns", "")).startswith("container:")
    no_more = any(str(o).startswith("no-new-privileges") for o in data.get("security") or [])
    return own and no_more and bool(data.get("dropped"))


class Linux:
    settle_seconds: float = 5  # how long a new container has to keep running
    name = "linux"

    def __init__(
        self, host_id: str, address: str, runner: Runner | None = None, site: str = "default"
    ) -> None:
        self.host_id = host_id
        self.address = address
        self.runner = runner or Runner()
        self.site = site
        self.facts = HostFacts()
        self.clock: Callable[[], float] = time.monotonic
        self._refresh_due = 0.0
        self._refreshed_at: float | None = None
        self._refresh_failed = False
        self._refresh_why = ""  # why the last fetch failed, as in `Host.update_problem`
        self._refreshing: asyncio.Task[None] | None = None
        self._needs_reboot = False
        self._known_updates: list[dict[str, Any]] = []
        # apt: what installing all updates, or only the security updates, would remove
        self._removes: tuple[list[str], list[str]] = ([], [])
        self._listed: list[dict[str, Any]] = []
        self._macs: list[str] = []
        # Names an application requires this machine to reach (set by the runtime), and
        # what it answered for each, with when it was asked.
        self.reach_names: list[str] = []
        # Whether its OpsTend can widen a range of user ids (set by the runtime).
        self.can_widen = True
        self.id_widening_waits = False
        self._reached: dict[str, tuple[bool, float]] = {}
        # zypper on Leap: the waiting updates, and which of them security patches bring
        self._patched: tuple[tuple[tuple[str, str], ...], set[str]] | None = None

    async def _out(self, argv: list[str], check: bool = True) -> str:
        return (await self.runner.run(argv, check=check)).stdout

    async def _id_ranges(self) -> tuple[bool | None, hostprep.Widening | None]:
        """`hostprep.gives_id_ranges` and `hostprep.widenings` as the machine has it;
        None when it cannot be read (also an older agent, which refuses the question)."""
        found: list[str] = []
        try:
            for path in ("/proc/self/uid_map", "/proc/self/gid_map", "/etc/subuid", "/etc/subgid"):
                said = await self.runner.run(["cat", path], check=False)
                if said.code and path.startswith("/proc/"):
                    return None, None
                found.append(said.stdout if not said.code else "")
        except (CommandError, PermissionError, OSError):
            return None, None
        try:
            uid_map, gid_map, subuid, subgid = found
            widening = hostprep.widenings(subuid, subgid, uid_map, gid_map) or None
            self.id_widening_waits = bool(widening) and not self.can_widen
            return (
                hostprep.gives_id_ranges(*found),
                widening if self.can_widen else None,
            )
        except ValueError:
            return None, None

    async def _vm_missing(self) -> list[str]:
        async def there(argv: list[str]) -> bool:
            try:
                return (await self.runner.run(argv, check=False)).code != 127  # not installed
            except FileNotFoundError:
                return False

        missing = [] if await there(["qemu-img", "--version"]) else ["qemu-img"]
        for tool in SEED_TOOLS:
            if await there([tool, "-version" if tool == "xorriso" else "--version"]):
                return missing
        return [*missing, "seed-tool"]

    async def detect(self) -> HostFacts:
        f = HostFacts()
        f.os = parse_os_release(await self._out(["cat", "/etc/os-release"]))
        uname = (await self._out(["uname", "-n", "-m", "-r"])).split()
        f.hostname, f.kernel, f.arch = uname[0], uname[1], normalize_arch(uname[2])
        f.manager = package_manager_for(f.os)
        f.cpus = int((await self._out(["nproc"])).strip() or 0)
        f.memory_mb, _ = parse_meminfo(await self._out(["cat", "/proc/meminfo"]))
        comm = (await self._out(["cat", "/proc/1/comm"], check=False)).strip()
        f.init = (
            "systemd"
            if comm == "systemd"
            else ("openrc" if comm in ("init", "openrc-init") else comm or "unknown")
        )
        podman = await self.runner.run(["podman", "--version"], check=False)
        f.podman = podman.code == 0
        f.podman_version = parse_podman_version(podman.stdout) if f.podman else ""
        f.libvirt = (await self.runner.run(["virsh", "--version"], check=False)).code == 0
        f.id_ranges, f.id_widening = await self._id_ranges()
        f.id_widening_waits = self.id_widening_waits
        if f.libvirt:
            # An older agent refuses the question: not known.
            with contextlib.suppress(CommandError, PermissionError, OSError):
                f.vm_missing = await self._vm_missing()
        if f.manager == "apt":
            with contextlib.suppress(CommandError, PermissionError, OSError):
                pve = await self.runner.run(PVE_QUERY, check=False)
                f.proxmox = parse_pve_manager(pve.stdout) if pve.code in (0, 1) else None
        if f.os.get("ID") in SNAPPER_OS:
            configs = await self.runner.run(["snapper", "-q", "list-configs"], check=False)
            f.snapper = configs.code == 0 and parse_snapper_configs(configs.stdout)
        if f.os.get("ID") == "ubuntu" and f.os.get("VERSION_ID") == "24.04":
            with contextlib.suppress(CommandError, PermissionError):
                f.zfs_boot = bool((await zfs_boot.remote(self.runner, "probe")).get("root"))
        if f.manager == "pacman":
            f.pacman_problem = await self._pacman_problem()
        role = (await self.runner.run(["cat", ROLE_FILE], check=False)).stdout.strip()
        f.role = role if ROLE.fullmatch(role) else ""
        self.facts = f
        return f

    async def _pacman_problem(self) -> str:
        """checkupdates needs fakeroot, which pacman-contrib does not bring. pacman's
        download sandbox fails in an unprivileged LXC container unless it is turned off."""
        tools = await self.runner.run(["pacman", "-Q", "pacman-contrib", "fakeroot"], check=False)
        if tools.code != 0:
            return "tools"
        container = await self.runner.run(["cat", "/run/systemd/container"], check=False)
        if container.stdout.strip().startswith("lxc"):
            conf = await self.runner.run(["cat", "/etc/pacman.conf"], check=False)
            if not pacman_sandbox_off(conf.stdout):
                return "sandbox"
        return ""

    def forget_reach(self) -> None:
        """Ask again at the next look: a person wants to know now."""
        self._reached.clear()

    async def reaches(self) -> dict[str, bool] | None:
        """Which of `reach_names` this machine reaches; None when it was not asked."""
        now = self.clock()
        due = [
            n for n in self.reach_names
            if n not in self._reached or now - self._reached[n][1] >= REACH_EVERY
        ]  # fmt: skip
        if due:
            # Not known by an agent of an earlier version: then it stays unknown.
            with contextlib.suppress(CommandError, OSError, ValueError, TimeoutError):
                answer = await self.runner.run(
                    [OPSTEND, "reach-probe"],
                    input_data=json.dumps({"hosts": due[:64]}).encode(),
                    check=False,
                    timeout=120,
                )
                if answer.code == 0:
                    for name, ok in json.loads(answer.stdout).items():
                        if name in due:
                            self._reached[name] = (bool(ok), now)
        known = {n: self._reached[n][0] for n in self.reach_names if n in self._reached}
        return known or None

    async def inventory(self) -> Inventory:
        inv = Inventory()
        try:
            f = await self.detect()
        except (CommandError, OSError) as exc:
            inv.hosts.append(
                Host(
                    id=self.host_id,
                    name=self.address,
                    platform=Platform.LINUX,
                    address=self.address,
                    site=self.site,
                    health=Health.CRITICAL,
                )
            )
            inv.errors.append(f"{self.address}: {exc}")
            return inv
        total, used = parse_meminfo(await self._out(["cat", "/proc/meminfo"]))
        load = (await self._out(["cat", "/proc/loadavg"])).split()
        cpu_pct = min(100.0, float(load[0]) / max(1, f.cpus) * 100) if load else None
        # Where applications and their containers keep their data. Plain `df`: the agent
        # takes no path, and a hanging network mount must not hold up the inventory.
        storage = None
        try:
            table = (await self.runner.run(["df"], check=False, timeout=15)).stdout
            disk = parse_df(table)
            storage = parse_df(table, CONTAINER_STORAGE)
        except CommandError:
            disk = None
        features = None
        # Refused by an agent of an earlier version: then they stay unknown.
        with contextlib.suppress(CommandError, OSError):
            cpuinfo = await self.runner.run(["cat", "/proc/cpuinfo"], check=False)
            features = parse_cpuinfo(cpuinfo.stdout)
            f.kvm = any(
                {"vmx", "svm"} & set(v.split())
                for k, _, v in (ln.partition(":") for ln in cpuinfo.stdout.splitlines())
                if k.strip() == "flags"
            )
        reach = await self.reaches()
        inv.hosts.append(
            Host(
                id=self.host_id,
                name=f.hostname,
                platform=Platform.LINUX,
                address=self.address,
                site=self.site,
                os=f"{f.os.get('PRETTY_NAME', 'Linux')} ({f.arch})",
                version=f.kernel,
                health=Health.OK,
                capacity=Resources(
                    cpu_cores=f.cpus, memory_mb=total, disk_gb=disk[0] if disk else 0
                ),
                usage=Usage(
                    cpu_pct=round(cpu_pct, 1) if cpu_pct is not None else None,
                    memory_mb=used,
                    disk_gb=disk[1] if disk else None,
                ),
                observed=Observed(source="linux-agent"),
                facts=Facts(
                    cpu_features=features,
                    podman=f.podman_version if f.podman_version or not f.podman else None,
                    storage_free_gb=storage[0] - storage[1] if storage else None,
                    reach=reach,
                    proxmox=f.proxmox,
                    libvirt=f.libvirt,
                    kvm=f.kvm,
                    vm_missing=f.vm_missing,
                    id_ranges=f.id_ranges,
                    id_widening=f.id_widening,
                    id_widening_waits=f.id_widening_waits,
                ),
                tags=[
                    f"arch={f.arch}",
                    f"pkg={f.manager}",
                    f"init={f.init}",
                    *([f"security={f.security}"] if f.security else []),
                    *(["rollback=snapper"] if f.snapper else []),
                    *([f"rollback={zfs_boot.WAY}"] if f.zfs_boot else []),
                    *([f"role={f.role}"] if f.role else []),
                ],
            )
        )
        udev = await self.runner.run(["udevadm", "info", "--export-db"], check=False)
        if udev.code == 0:
            from opstend.workloads.plan import parse_udev

            found_devices = await with_files(self.runner, parse_udev(udev.stdout))
            inv.hosts[-1].devices = await with_gpu_memory(self.runner, found_devices)
        if f.podman:
            inv.hosts[-1].tags.append("podman")
        inv.bridges += await self._bridges()
        inv.hosts[-1].macs = self._macs
        if f.podman:
            inv.guests += parse_podman_ps(
                await self._out(["podman", "ps", "-a", "--format", "json"]), self.host_id
            )
        if f.libvirt:
            for name, _state in parse_virsh_list(await self._out(["virsh", "list", "--all"])):
                inv.guests.append(await self._vm(name))
        # When listing fails, what was listed last still waits: shown with the reason,
        # never as "no updates", so that a planned update is not withdrawn meanwhile.
        found: list[dict[str, Any]] = self._known_updates
        try:
            found = self._known_updates = await self.updates()
        except UpdatesUnknown as exc:
            inv.hosts[-1].update_problem = exc.why
        except (CommandError, OSError) as exc:  # the rest of the report still counts
            log.warning("could not list the updates of %s: %s", f.hostname, exc)
            inv.hosts[-1].update_problem = "list"
        else:
            inv.hosts[-1].update_problem = self._lists_problem()
        with contextlib.suppress(CommandError, OSError):
            inv.hosts[-1].needs_reboot = await self.reboot_required()
        inv.hosts[-1].update_removes = self.update_removes()
        inv.hosts[-1].security_update_removes = self.update_removes(security_only=True)
        for upd in found:
            inv.updates.append(
                Update(
                    id=f"{self.host_id}:{upd['name']}",
                    target=self.host_id,
                    kind="package",
                    current=upd["current"],
                    available=upd["available"],
                    security=upd["security"],
                    reboot=upd.get("reboot", False),
                    source=upd.get("source", ""),
                )
            )
        return inv

    async def _bridges(self) -> list[Bridge]:
        try:
            links = json.loads(await self._out(["ip", "-j", "-d", "link", "show"]))
            addrs = json.loads(await self._out(["ip", "-j", "addr", "show"]))
        except (CommandError, ValueError):
            return []
        self._macs = sorted(
            {
                str(link["address"]).lower()
                for link in links
                if link.get("link_type") == "ether"
                and re.fullmatch(r"[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}", str(link.get("address")))
                and str(link.get("address")) != "00:00:00:00:00:00"
            }
        )
        cidr = {
            a["ifname"]: next(
                (
                    f"{i['local']}/{i['prefixlen']}"
                    for i in a.get("addr_info", [])
                    if i.get("family") == "inet"
                ),
                None,
            )
            for a in addrs
        }
        bridges = {
            link["ifname"]: Bridge(
                host_id=self.host_id,
                name=link["ifname"],
                address=cidr.get(link["ifname"]),
                mac=link.get("address"),
                vlan_aware=bool(
                    link.get("linkinfo", {}).get("info_data", {}).get("vlan_filtering")
                ),
            )
            for link in links
            if link.get("linkinfo", {}).get("info_kind") == "bridge"
        }
        for link in links:
            master = link.get("master")
            if master in bridges and link.get("linkinfo", {}).get("info_kind") in (
                None,
                "vlan",
                "bond",
            ):
                bridges[master].ports.append(link["ifname"])
        return list(bridges.values())

    async def _vm(self, name: str) -> Guest:
        info = await self._out(["virsh", "dominfo", name])
        fields = {
            k.strip(): v.strip() for k, _, v in (ln.partition(":") for ln in info.splitlines())
        }
        state = fields.get("State", "")
        snaps = [
            Snapshot(name=s)
            for s in (
                await self._out(["virsh", "snapshot-list", "--name", name], check=False)
            ).split()
        ]
        return Guest(
            id=f"{self.host_id}:libvirt:{name}",
            host_id=self.host_id,
            kind=GuestKind.VM,
            native_id=name,
            name=name,
            state=GuestState.RUNNING
            if state == "running"
            else (GuestState.PAUSED if state == "paused" else GuestState.STOPPED),
            capacity=Resources(
                cpu_cores=float(fields.get("CPU(s)", 0) or 0),
                memory_mb=int(fields.get("Max memory", "0 KiB").split()[0]) // 1024,
            ),
            nics=parse_virsh_domiflist(await self._out(["virsh", "domiflist", name], check=False)),
            snapshots=snaps,
            observed=Observed(source="libvirt"),
        )

    # -- packages --------------------------------------------------------

    def _fetching(self) -> bool:
        return self._refreshing is not None and not self._refreshing.done()

    def _keep_lists_fresh(self) -> None:
        """Start fetching the package lists when that is due, without waiting for it:
        through the agent on this machine, or over SSH."""
        command = REFRESH.get(self.facts.manager)
        if command is None or self._fetching() or self.clock() < self._refresh_due:
            return
        self._refreshing = asyncio.create_task(self._refresh(command))

    async def _refresh(self, command: list[str]) -> None:
        pacman = command == ["checkupdates"]
        try:
            result = await self.runner.run(
                command, check=False, timeout=900, env=CHECKUPDATES_ENV if pacman else None
            )
            # checkupdates says 2 when there is nothing to upgrade.
            ok = result.code == 0 or (pacman and result.code == 2)
            why = result.stderr.strip()[-300:]
            kind = "tools" if result.code == 127 else refresh_failure(why)
            if command[0] == "zypper" and result.code == ZYPPER_LOCKED:
                # Somebody else uses zypper right now: no news, ask again soon.
                self._refresh_due = self.clock() + RETRY_BUSY
                return
        except (CommandError, OSError) as exc:
            ok, why, kind = False, str(exc), "refresh"
        self._refresh_failed = not ok
        self._refresh_why = "" if ok else kind
        if ok:
            self._refreshed_at = self.clock()
        else:
            log.warning("could not fetch the package lists: %s", why)
        self._refresh_due = self.clock() + (REFRESH_EVERY if ok else RETRY_AFTER)

    def _lists_problem(self) -> str:
        """A single failure, such as a busy package manager, is no news; a missing
        program or a sandbox that cannot work is. So are lists never fetched."""
        if self.facts.manager == "pacman" and self.facts.pacman_problem:
            return self.facts.pacman_problem
        if self._refresh_failed and self._refresh_why in ("tools", "sandbox"):
            return self._refresh_why
        recent = self._refreshed_at is not None and self.clock() - self._refreshed_at < STALE_AFTER
        return "refresh" if self._refresh_failed and not recent else ""

    async def updates(self) -> list[dict[str, Any]]:
        """The waiting updates. Package managers dislike two calls at once (zypper
        refuses), so the lists are fetched after looking, and while that runs the last
        answer stands.
        """
        if self._fetching():
            return list(self._listed)
        try:
            self._listed = await self._list_updates()
        except CommandError as exc:
            if not (self.facts.manager == "zypper" and exc.code == ZYPPER_LOCKED):
                raise
        finally:
            self._keep_lists_fresh()
        return list(self._listed)

    async def _list_updates(self) -> list[dict[str, Any]]:
        m = self.facts.manager
        if m == "apt":
            text = await self._out(APT_SIMULATE)
            found = parse_apt_simulate(text)
            removes = parse_apt_removals(text)
            only_security: list[str] = []
            if removes and (names := _apt_security_names(found)):
                # Only the security updates may well remove less, or nothing.
                only_security = parse_apt_removals(await self._out(_apt_install(names, "-s")))
            self._removes = (removes, only_security)
            return found
        if m == "dnf":
            sec = parse_dnf_security(
                await self._out(["dnf", "-q", "updateinfo", "list", "--security"], check=False)
            )
            res = await self.runner.run(["dnf", "-q", "check-update"], check=False)
            return parse_dnf_check_update(res.stdout, sec)
        if m == "zypper":
            found = parse_zypper_lu(await self._out(["zypper", "-q", "list-updates"]))
            if self.facts.security == "marked" and found:
                key = tuple(sorted((u["name"], u["available"]) for u in found))
                if self._patched is None or self._patched[0] != key:  # ask once per list
                    self._patched = (key, await self._zypper_security())
                security = self._patched[1]
                for u in found:
                    u["security"] = u["name"] in security
            return found
        if m == "apk":
            return parse_apk_upgradable(await self._out(["apk", "-u", "list"]))
        if m == "pacman":
            res = await self.runner.run(
                ["checkupdates", "--nosync"], check=False, env=CHECKUPDATES_ENV
            )
            if res.code == 127:
                raise UpdatesUnknown("tools")
            if res.code not in (0, 2):
                # Say why, never "no updates": what is missing first, then the lists.
                if self.facts.pacman_problem:
                    raise UpdatesUnknown(self.facts.pacman_problem)
                said = refresh_failure(res.stderr)
                if said in ("tools", "sandbox"):
                    raise UpdatesUnknown(said)
                if self._refreshed_at is None:
                    if self._refresh_failed:
                        raise UpdatesUnknown(self._refresh_why or "refresh")
                    raise UpdatesUnknown("fetching")
                raise UpdatesUnknown("list")
            return parse_checkupdates(res.stdout)
        return []

    async def _zypper_security(self) -> set[str]:
        """openSUSE Leap and SUSE Linux Enterprise: the packages the security patches
        upgrade, as `zypper patch --category security` would install them."""
        res = await self.runner.run(ZYPPER_SECURITY_DRY_RUN, check=False, timeout=900)
        if res.code not in ZYPPER_DONE:
            raise CommandError(ZYPPER_SECURITY_DRY_RUN, res.code, res.stderr[-300:])
        names = parse_zypper_summary(res.stdout)
        if names is None:
            raise CommandError(ZYPPER_SECURITY_DRY_RUN, res.code, "unexpected answer")
        return names

    async def installed(self) -> tuple[str, list[tuple[str, str]]]:
        argv = INSTALLED.get(self.facts.manager)
        if not argv:
            return ("", [])
        return (
            ECOSYSTEM[self.facts.manager],
            parse_installed(self.facts.manager, await self._out(argv)),
        )

    async def uncovered(self) -> dict[str, str]:
        """Arch Linux ARM: the installed packages the Arch Linux security tracker cannot
        speak for, name -> why (a repository only Arch Linux ARM has, no repository at all,
        or a kernel or boot package of the boards). Empty on every other system. Asked
        from the package databases of the host: when they cannot be read, every package
        counts as uncovered, never as clean."""
        if self.facts.manager != "pacman" or self.facts.os.get("ID") != "archarm":
            return {}
        found: dict[str, str] = {}
        for repo in ARM_ONLY_REPOS:
            res = await self.runner.run(["pacman", "-Sl", repo], check=False)
            for line in res.stdout.splitlines():
                m = SYNC_LINE.match(line.strip())
                if m and m.group(4) and m.group(1) == repo:
                    found[m.group(2)] = f"repository {repo}"
        res = await self.runner.run(["pacman", "-Qm"], check=False)
        everything = parse_installed("pacman", await self._out(INSTALLED["pacman"]))
        if res.code not in (0, 1):  # 1: a package that no repository has... or none such
            return {name: "not known" for name, _ in everything}
        for line in res.stdout.splitlines():
            if line.split():
                found.setdefault(line.split()[0], "no repository")
        for name, _ in everything:
            if ARM_ONLY_NAMES.fullmatch(name):
                found.setdefault(name, "Arch Linux ARM only")
        return found

    def update_removes(self, security_only: bool = False) -> list[str]:
        """apt: the packages installing the waiting updates (or only the security
        updates) would remove, as last listed."""
        return list(self._removes[1 if security_only else 0])

    async def upgrade(
        self,
        security_only: bool = False,
        pick: Callable[[list[dict[str, Any]]], list[str]] | None = None,
        removes: Collection[str] = (),
    ) -> list[str]:
        """Install the updates, or only those that fix security issues. Where the package
        manager does not mark them (Alpine, openSUSE Tumbleweed, Arch Linux), `pick`
        names them from a fresh list (see `updates.host_security.picker`). Returns what
        was installed for security, when only that was asked for.

        apt may remove packages for an update; only those in `removes` (shown in the
        preview and approved), never others: then nothing is installed.
        """
        m = self.facts.manager
        data = security_only and self.facts.security == "data"
        if data and pick is None:
            raise Unsupported(f"Linux ({m})", "telling security updates apart without data")
        if security_only and not data and m not in SECURITY_ONLY and m != "apt":
            # Installing everything instead would be more than was asked for.
            raise Unsupported(f"Linux ({m})", "installing only security updates")
        steps = SECURITY_ONLY.get(m) if security_only else UPGRADE.get(m)
        if not steps and not (security_only and (m == "apt" or data)):
            raise Unsupported(f"Linux ({m})", "package upgrades")
        env = {"DEBIAN_FRONTEND": "noninteractive"} if m == "apt" else {}
        if self._refreshing is not None and not self._refreshing.done():
            await asyncio.shield(self._refreshing)  # one package manager call at a time
        chosen: list[str] = []
        if m == "apt":
            steps = await self._apt_steps(security_only, set(removes))
        elif data and pick is not None:
            chosen, steps = await self._picked_steps(pick)
        for argv in steps or []:
            await self.runner.run(argv, timeout=3600, env=env)
        return chosen

    async def _picked_steps(
        self, pick: Callable[[list[dict[str, Any]]], list[str]]
    ) -> tuple[list[str], list[list[str]]]:
        """Fetch the lists, then install exactly the updates `pick` names. Arch Linux
        supports only complete upgrades: when one fixes a security issue, all come."""
        m = self.facts.manager
        if m == "apk":
            await self.runner.run(["apk", "update", "-q"], timeout=900)
        elif m == "zypper":
            await self.runner.run(["zypper", "-n", "-q", "refresh"], timeout=900)
        else:
            res = await self.runner.run(
                ["checkupdates"], check=False, timeout=900, env=CHECKUPDATES_ENV
            )
            if res.code not in (0, 2):  # 2: nothing to upgrade
                raise CommandError(["checkupdates"], res.code, res.stderr[-300:])
            self._refreshed_at = self.clock()
        names = pick(await self._list_updates())
        if not names:
            return [], []
        if not all(PACKAGE.fullmatch(n) for n in names):
            raise CommandError([m], 1, "unexpected package name")
        if m == "apk":
            return names, [["apk", "upgrade", "-q", *names]]
        if m == "zypper":
            return names, [["zypper", "-n", "-q", "update", *names]]
        return names, [["pacman", "-Syu", "--noconfirm"]]

    async def _apt_steps(self, security_only: bool, removes: set[str]) -> list[list[str]]:
        """Fetch the lists, then upgrade everything (`full-upgrade`) or exactly the
        packages whose new version comes from a security archive: apt has no "security
        only" switch; what they need comes along. First apt shows what it would remove:
        a package that was not approved stops the update before it changes anything.
        """
        await self.runner.run(["apt-get", "update", "-q"], timeout=900)
        text = await self._out(APT_SIMULATE)
        if security_only:
            names = _apt_security_names(parse_apt_simulate(text))
            if not names:
                return []
            text = await self._out(_apt_install(names, "-s"))
            argv = _apt_install(names, "-y", "-o", "Dpkg::Options::=--force-confold")
        else:
            argv = list(APT_FULL_UPGRADE)
        unapproved = sorted(set(parse_apt_removals(text)) - removes)
        if unapproved:
            raise RuntimeError(
                tr(
                    "Nothing was installed: the update would also remove {packages}, which "
                    "was not approved. Prepare the update again to see and approve it.",
                    packages=", ".join(unapproved),
                )
            )
        if not removes:
            argv[1:1] = APT_NO_REMOVAL
        return [argv]

    async def reboot_required(self) -> bool:
        m = self.facts.manager
        if m == "apt":
            if (await self.runner.run(["cat", "/var/run/reboot-required"], check=False)).code == 0:
                return True  # Ubuntu, Proxmox VE
            return await self._new_kernel()
        if m in ("dnf",):
            return (await self.runner.run(["needs-restarting", "-r"], check=False)).code == 1
        if m == "zypper":
            # zypper refuses a second call while the lists are fetched; that would make
            # the fetch fail, so the last answer stands meanwhile.
            if not self._fetching():
                res = await self.runner.run(["zypper", "needs-rebooting"], check=False)
                if res.code != ZYPPER_LOCKED:
                    self._needs_reboot = res.code == 102
            return self._needs_reboot
        return False

    async def _new_kernel(self) -> bool:
        """Debian says nothing when it installs a kernel: one installed after the machine
        started waits for a reboot. Never in a container: it runs the kernel of the
        machine underneath, whatever packages it has."""
        container = await self.runner.run(["cat", "/run/systemd/container"], check=False)
        if container.code == 0 and container.stdout.strip():
            return False
        boot = parse_boot_time(await self._out(["cat", "/proc/stat"], check=False))
        if boot is None:
            return False
        res = await self.runner.run(KERNEL_QUERY, check=False)
        return kernel_installed_since(res.stdout, boot)

    # -- guests ----------------------------------------------------------

    def capabilities(self, guest: Guest) -> set[Capability]:
        if guest.kind == GuestKind.VM:
            return {
                Capability.POWER,
                Capability.SNAPSHOT,
                Capability.BACKUP,
                Capability.CLONE,
                Capability.MIGRATE,
            }
        return {Capability.POWER, Capability.BACKUP, Capability.CLONE}

    async def power(self, guest: Guest, action: GuestAction) -> None:
        if guest.kind == GuestKind.CONTAINER:
            verb = {
                GuestAction.START: "start",
                GuestAction.STOP: "kill",
                GuestAction.SHUTDOWN: "stop",
                GuestAction.REBOOT: "restart",
                GuestAction.SUSPEND: "pause",
                GuestAction.RESUME: "unpause",
            }[GuestAction(action)]
            await self.runner.run(["podman", verb, guest.native_id])
            return
        verb = {
            GuestAction.START: "start",
            GuestAction.STOP: "destroy",
            GuestAction.SHUTDOWN: "shutdown",
            GuestAction.REBOOT: "reboot",
            GuestAction.SUSPEND: "suspend",
            GuestAction.RESUME: "resume",
        }[GuestAction(action)]
        await self.runner.run(["virsh", verb, guest.native_id])

    async def snapshot(self, guest: Guest, name: str, description: str = "") -> None:
        if guest.kind != GuestKind.VM:
            raise Unsupported("Podman", "snapshots")
        await self.runner.run(
            [
                "virsh",
                "snapshot-create-as",
                guest.native_id,
                name,
                "--description",
                description or "OpsTend snapshot",
                "--atomic",
            ]
        )

    async def delete_snapshot(self, guest: Guest, name: str) -> None:
        if guest.kind != GuestKind.VM:
            raise Unsupported("Podman", "snapshots")
        await self.runner.run(["virsh", "snapshot-delete", guest.native_id, name])

    async def rollback_snapshot(self, guest: Guest, name: str) -> None:
        if guest.kind != GuestKind.VM:
            raise Unsupported("Podman", "snapshots")
        await self.runner.run(["virsh", "snapshot-revert", guest.native_id, name])

    async def backup(self, guest: Guest, destination: str) -> str:
        """Back up into a restic repository. Credentials come from the agent's environment."""
        if not agent_rules.restic_place(destination):  # not shown: it may hold a password
            raise RuntimeError(
                tr(
                    "The address of the backup target cannot be used. Write it as "
                    "sftp:user@host:/folder or rclone:remote:folder. For rclone, name a remote "
                    "of its configuration without options, and a folder without a colon."
                )
            )
        tag = f"opstend-guest={guest.id}"
        if guest.kind == GuestKind.CONTAINER:
            mounts = json.loads(
                await self._out(
                    ["podman", "inspect", "--format", "{{json .Mounts}}", guest.native_id]
                )
                or "[]"
            )
            paths = [m["Source"] for m in mounts if m.get("Source")]
            if not paths:
                return "nothing to back up: the container has no volumes"
            res = await self.runner.run(
                ["restic", "-r", destination, "backup", "--tag", tag, "--json", *paths],
                timeout=6 * 3600,
            )
        else:
            disks = await self._out(["virsh", "domblklist", guest.native_id, "--details"])
            paths = [
                ln.split()[3]
                for ln in disks.splitlines()[2:]
                if len(ln.split()) == 4 and ln.split()[1] == "disk"
            ]
            res = await self.runner.run(
                ["restic", "-r", destination, "backup", "--tag", tag, "--json", *paths],
                timeout=6 * 3600,
            )
        return res.stdout.strip().splitlines()[-1] if res.stdout.strip() else ""

    async def clone(self, template: Guest, name: str, target_host: str | None = None) -> str:
        if target_host and target_host != self.host_id:
            raise Unsupported("Linux", "cloning to another host")
        if template.kind == GuestKind.CONTAINER:
            await self._copy_container(template.native_id, name)
        else:
            await self.runner.run(
                ["virt-clone", "--original", template.native_id, "--name", name, "--auto-clone"],
                timeout=3600,
            )
        return name

    async def _made_from(self, container: str) -> dict[str, Any] | None:
        """How a container was made and how it stands now. None when it cannot be read.
        `.Config.Env` is not read."""
        look = (
            '{"id":{{json .ID}},"command":{{json .Config.CreateCommand}},'
            '"networks":{{json .NetworkSettings.Networks}},'
            '"restart":{{json .HostConfig.RestartPolicy.Name}},'
            '"ids":{{json .HostConfig.IDMappings}},"running":{{json .State.Running}}}'
        )
        seen = await self.runner.run(
            ["podman", "container", "inspect", "--format", look, container], check=False
        )
        try:
            found: Any = json.loads(seen.stdout) if seen.code == 0 else None
            found["command"] = [str(a) for a in found["command"]]
            found["networks"] = dict(found["networks"] or {})
        except (ValueError, TypeError, KeyError):
            return None
        return dict(found)

    async def _copy_container(self, source: str, name: str) -> None:
        """A second container like `source`, not started: created anew from the command
        that made it (`agent_rules.copy_of`), with the networks and the restart policy it
        has now; volumes are shared, seen with the original's ID mapping. Values given
        with `--env` are part of that command, go on to the copy and are removed from
        error messages."""
        made = await self._made_from(source)
        command = self._command_for(made, name, made["ids"]) if made else None
        if made is None or command is None:
            raise RuntimeError(
                tr(
                    "{name} was not copied: the way it was made cannot be read.",
                    name=source,
                )
            )
        if obstacle := self._obstacle(command):
            raise RuntimeError(tr("{name} was not copied: {why}", name=source, why=obstacle))
        try:
            await self._create(made, command, name)
        except (CommandError, PermissionError) as exc:
            why = str(exc)
            for value in _env_values(command):
                why = why.replace(value, "…")
            raise RuntimeError(tr("{name} was not copied: {why}", name=source, why=why)) from None

    @staticmethod
    def _obstacle(command: list[str]) -> str:
        """Why no copy can be made of the volumes this command mounts, "" when it can."""
        match agent_rules.copy_obstacle(command):
            case "idmap":
                return tr(
                    "One of its volumes has a user mapping of its own (idmap), which a "
                    "copy cannot keep. Create the container without it, or copy it by hand."
                )
            case "propagation":
                return tr(
                    "One of its volumes passes mounts on to the host or to other "
                    "containers (shared or slave), which a copy may not do. Create the "
                    "container without it, or copy it by hand."
                )
        return ""

    @staticmethod
    def _command_for(
        made: dict[str, Any], name: str, ids: dict[str, list[str]] | None
    ) -> list[str] | None:
        try:
            return agent_rules.copy_of(
                made["command"], name, str(made["restart"] or ""), dict(ids or {})
            )
        except (ValueError, TypeError, KeyError):
            return None

    async def _create(self, made: dict[str, Any], command: list[str], name: str) -> None:
        """Create the container and join the networks the other one joined later."""
        networks = made["networks"]
        given = {
            a.split(":", 1)[0]
            for flag, value in itertools.pairwise(command)
            for a in ([value] if flag in ("--network", "--net") else [])
        }
        given |= {
            a.split("=", 1)[1].split(":", 1)[0] for a in command if a.startswith("--network=")
        }
        later = [n for n in networks if n not in (given or {"podman"})]
        if agent_rules.shared_ids(command) and await self._spells_ranges_out():
            await self._create_with_own_range(command, name)
        else:
            await self.runner.run(command, timeout=900)
        for network in later:
            aliases = (networks[network] or {}).get("Aliases") or []
            extra = [
                x
                for alias in aliases
                if not str(made["id"]).startswith(alias)
                for x in ("--alias", alias)
            ]
            try:
                await self.runner.run(["podman", "network", "connect", *extra, network, name])
            except (CommandError, PermissionError):
                await self.runner.run(["podman", "rm", name], check=False)
                raise

    async def _spells_ranges_out(self) -> bool:
        """Whether this Podman cannot mount a shared volume through the original's range
        relative to the new container's own, and takes both written out: 4.3 up to 5
        (measured with 4.3 and 4.9)."""
        said = await self.runner.run(["podman", "--version"], check=False)
        found = parse_podman_version(said.stdout) if said.code == 0 else ""
        parts = found.split(".")
        if len(parts) < 2 or not (parts[0].isdigit() and parts[1].isdigit()):
            return False
        return (4, 3) <= (int(parts[0]), int(parts[1])) < (5, 0)

    async def _create_with_own_range(self, command: list[str], name: str) -> None:
        """`podman create` with a user range of its own that Podman chose but OpsTend
        writes down, so the shared volumes can be spelled out against it. Between asking
        and creating, another container may take the range: looked at before the new one
        ever starts, then chosen again."""
        for _ in range(3):
            start, size = await self._free_range(command)
            try:
                await self.runner.run(agent_rules.with_own_range(command, start, size), timeout=900)
            except PermissionError as exc:
                raise RuntimeError(self._update_first()) from exc
            try:
                taken = await self._range_taken(name, start, size)
            except BaseException:
                await self.runner.run(["podman", "rm", name], check=False)
                raise
            if not taken:
                return
            await self.runner.run(["podman", "rm", name])
        raise RuntimeError(
            tr(
                "Other containers on this host took each user range before {name} could "
                "have it. Try again when no other containers are being created there.",
                name=name,
            )
        )

    async def _free_range(self, command: list[str]) -> tuple[int, int]:
        """The range Podman would give a container made now: asked with one that never
        runs and is removed at once."""
        userns = agent_rules.userns_of(command)
        if userns == "auto":
            userns = f"auto:size={max(65536, agent_rules.shared_ids(command))}"
        head = command[: command.index("create")]
        made = await self.runner.run(
            [*head, "create", f"--userns={userns}", "--cap-drop=all",
             "--security-opt=no-new-privileges", agent_rules.image_of(command), "true"],
            timeout=900,
        )  # fmt: skip
        probe = made.stdout.split()[-1]
        try:
            seen = await self.runner.run(
                ["podman", "container", "inspect", "--format",
                 "{{json .HostConfig.IDMappings}}", probe]
            )  # fmt: skip
            _, start, size = str(json.loads(seen.stdout)["UidMap"][0]).split(":")
            return int(start), int(size)
        finally:
            await self.runner.run(["podman", "rm", probe], check=False)

    async def _range_taken(self, name: str, start: int, size: int) -> bool:
        """Whether any other container of this host, running or not, holds part of it."""
        listed = await self.runner.run(["podman", "ps", "--all", "--quiet", "--no-trunc"])
        ids = listed.stdout.split()
        if not ids:
            return False
        seen = await self.runner.run(
            ["podman", "container", "inspect", "--format",
             '{"name":{{json .Name}},"ids":{{json .HostConfig.IDMappings}}}', *ids],
            check=False,
        )  # fmt: skip
        found = [json.loads(line) for line in seen.stdout.splitlines() if line.startswith("{")]
        if seen.code != 0 and not found:
            raise CommandError(seen.argv, seen.code, seen.stderr)
        for other in found:
            if other["name"] == name:
                continue
            maps = other["ids"] or {}
            for entry in [*(maps.get("UidMap") or []), *(maps.get("GidMap") or [])]:
                _, host, count = (int(n) for n in str(entry).split(":"))
                if host < start + size and start < host + count:
                    return True
        return False

    # -- containers without protection (#689) ---------------------------------

    async def unprotected_containers(self) -> list[Unprotected]:
        """Containers of applications that run without one of the three protections,
        although every one OpsTend makes has them: copies made by `podman container
        clone` before #652, or made by hand."""
        listed = await self.runner.run(
            ["podman", "ps", "-a", "--filter", "label=opstend.workload", "--format",
             "{{.Names}}"],
            check=False,
        )  # fmt: skip
        if listed.code == 127:
            return []  # no Podman here
        if listed.code != 0:
            raise CommandError(listed.argv, listed.code, listed.stderr)
        names = listed.stdout.split()
        if not names:
            return []
        look = (
            '{"name":{{json .Name}},"command":{{json .Config.CreateCommand}},'
            '"ids":{{json .HostConfig.IDMappings}},"userns":{{json .HostConfig.UsernsMode}},'
            '"security":{{json .HostConfig.SecurityOpt}},"dropped":{{json .HostConfig.CapDrop}}}'
        )
        seen = await self.runner.run(
            ["podman", "container", "inspect", "--format", look, *names], check=False
        )
        found: dict[str, dict[str, Any]] = {}
        for line in seen.stdout.splitlines():
            with contextlib.suppress(ValueError, TypeError, KeyError):
                data = json.loads(line)
                found[str(data["name"])] = data
        if seen.code != 0 and not found:
            raise CommandError(seen.argv, seen.code, seen.stderr)
        out = []
        for name, data in found.items():
            if _protected(data):
                continue
            original = _named(data.get("command") or [])
            if original == name:
                original = ""
            source = found.get(original)
            stands = bool(source and _protected(source))
            item = Unprotected(name, original, stands)
            if original and not stands:
                item = await self._orphan(item)
            out.append(item)
        return out

    async def _orphan(self, item: Unprotected) -> Unprotected:
        from opstend.workloads import protect_orphan

        begun = item.name.endswith(agent_rules.SET_ASIDE)
        try:
            found = await protect_orphan.check(self, item.name)
        except (RuntimeError, PermissionError) as exc:
            # `args[0]` keeps the sentence translatable (`str` would fix its language).
            return replace(item, blocked=exc.args[0] if exc.args else str(exc), unfinished=begun)
        return replace(
            item,
            members=tuple(found["members"]),
            volumes=tuple(found["volumes"]),
            unfinished=begun,
        )

    async def _unprotected(self, name: str) -> Unprotected:
        for item in await self.unprotected_containers():
            if item.name == name and item.original:
                return item
        raise RuntimeError(
            tr(
                "{name} is not a copy without protection (any more); nothing was changed.",
                name=name,
            )
        )

    async def protect_copy(self, name: str) -> dict[str, Any]:
        """Create a copy without protection anew, as `_copy_container` does, under its
        own name. The old one is set aside and removed only when the new one stands as
        it stood; if a step fails it comes back as it was. The original keeps running."""
        from opstend.workloads import volume_owner

        item = await self._unprotected(name)
        if not item.original_stands:
            raise RuntimeError(
                tr(
                    "{name} cannot be created anew: its original {original} is gone. "
                    "Nothing was changed.",
                    name=name, original=item.original,
                )
            )  # fmt: skip
        made = await self._made_from(name)
        source = await self._made_from(item.original)
        command = self._command_for(made, name, source["ids"]) if made and source else None
        if made is None or command is None:
            raise RuntimeError(
                tr("{name} was not copied: the way it was made cannot be read.", name=name)
            )
        if obstacle := self._obstacle(command):
            raise RuntimeError(
                tr(
                    "{name} cannot be created anew. {why} Nothing was changed.",
                    name=name, why=obstacle,
                )
            )  # fmt: skip
        aside = name + agent_rules.SET_ASIDE
        try:
            await self.runner.run(["podman", "rename", name, aside])
        except PermissionError as exc:
            # An agent that does not know the step refuses it.
            raise RuntimeError(self._update_first()) from exc
        created = False
        taken: dict[str, Any] = {}
        try:
            if made["running"]:
                await self.runner.run(["podman", "stop", aside], timeout=300)
            request = {"action": "reclaim", "container": item.original, "copy": aside}
            done = await self.runner.run(
                [OPSTEND, "volume-owner"], check=False,
                input_data=(json.dumps(request) + "\n").encode(), timeout=3600,
            )  # fmt: skip
            if done.code != 0:
                if '"request"' in done.stderr:
                    raise RuntimeError(self._update_first())
                raise RuntimeError(volume_owner.explain(done.stderr, name))
            taken = json.loads(done.stdout.strip().splitlines()[-1])
            await self._create(made, command, name)
            created = True
            if made["running"]:
                await self.runner.run(["podman", "start", name], timeout=300)
                await asyncio.sleep(self.settle_seconds)
                now = await self._made_from(name)
                if not now or not now["running"]:
                    raise RuntimeError(tr("The new container stopped right after its start."))
        except BaseException as exc:
            if created:
                await self.runner.run(["podman", "rm", "-f", name], check=False)
            await self.runner.run(["podman", "rename", aside, name], check=False)
            if made["running"]:
                await self.runner.run(["podman", "start", name], check=False, timeout=300)
            if not isinstance(exc, Exception):
                raise
            why = str(exc)
            for value in _env_values(command):
                why = why.replace(value, "…")
            raise RuntimeError(
                tr(
                    "{name} was not created anew; the old copy is back as it was. {why}",
                    name=name, why=why,
                )
            ) from None  # fmt: skip
        await self.runner.run(["podman", "rm", aside])
        return taken

    async def podman(self, *args: str, **how: Any) -> Any:
        """One Podman command on this host, for `workloads.protect_orphan`."""
        return await self.runner.run(["podman", *args], **how)

    async def adopt_copy(
        self, name: str, approved: list[str], volumes: list[str] | None = None
    ) -> dict[str, Any]:
        """Create a copy anew whose original is gone, or finish doing so."""
        from opstend.workloads import protect_orphan

        first = name.removesuffix(agent_rules.SET_ASIDE)
        names = {i.name for i in await self.unprotected_containers() if not i.original_stands}
        if not names & {first, first + agent_rules.SET_ASIDE}:
            await self._unprotected(first)  # says that there is nothing to do
        return await protect_orphan.run(self, first, approved, volumes or [])

    async def remove_copy(self, name: str) -> None:
        """Remove a copy without protection; its volumes stay."""
        await self._unprotected(name)
        await self.runner.run(["podman", "rm", "-f", name], timeout=300)

    def _update_first(self) -> str:
        return tr(
            "Nothing was changed: OpsTend on this host has to be updated first. The "
            "version there cannot create the copy anew."
        )

    async def migrate(self, guest: Guest, target_host: str, online: bool = True) -> None:
        if guest.kind != GuestKind.VM:
            raise Unsupported("Podman", "live migration; redeploy the service instead")
        flags = (
            ["--live", "--persistent", "--undefinesource"]
            if online
            else ["--offline", "--persistent", "--undefinesource"]
        )
        await self.runner.run(
            ["virsh", "migrate", *flags, guest.native_id, f"qemu+ssh://{target_host}/system"],
            timeout=3600,
        )

    def console_url(self, guest: Guest) -> str | None:
        return None


def local_arch() -> str:
    return normalize_arch(pyplatform.machine())
