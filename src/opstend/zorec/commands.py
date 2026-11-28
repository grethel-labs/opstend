"""Which shell commands Zorec may run on its own.

Every command Zorec proposes is classified before anything runs:

* ``blocked``: destroys data or the machine, disables security, or runs downloaded
  code. Never runs, not even after confirmation.
* ``read_only``: only looks (processes, files, logs, status, network state).
* ``change``: everything else.

The settings decide per mode (console, chat) what runs without asking:
``off`` (chat only: no commands), ``confirm`` (each one after a click or Enter),
``read_only`` (read-only ones run automatically) or ``auto`` (everything that is
not blocked runs automatically). The kill switch turns automatic runs off.
"""

from __future__ import annotations

import re
import shlex
from enum import StrEnum


class Kind(StrEnum):
    BLOCKED = "blocked"
    READ_ONLY = "read_only"
    CHANGE = "change"


class Decision(StrEnum):
    RUN = "run"
    CONFIRM = "confirm"
    BLOCKED = "blocked"


BLOCKED = [
    r"\brm\s+(-[a-zA-Z]*\s+)*(/|/\*|~|\$HOME)(\s|$)",
    r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*\s+.*--no-preserve-root",
    r"\bmkfs(\.\w+)?\b",
    r"\bwipefs\b",
    r"\b(fdisk|sfdisk|parted|sgdisk)\b",
    r"\bdd\b.*\bof=/dev/",
    r">\s*/dev/(sd|nvme|vd|hd|mmcblk)",
    r":\(\)\s*\{",
    r"\bchmod\s+(-[a-zA-Z]*\s+)*[0-7]*777\s+/(\s|$)",
    r"\bchown\s+-R\s+\S+\s+/(\s|$)",
    r"(curl|wget)\b[^|;&]*\|\s*(sudo\s+)?(ba|z|da)?sh\b",
    r"\b(shutdown|poweroff|halt)\b",
    r"\binit\s+[06]\b",
    r"\bsystemctl\s+(poweroff|halt|kexec)\b",
    r"\b(userdel|passwd|chpasswd|visudo)\b",
    r"\b(iptables|ip6tables)\s+-F\b",
    r"\bnft\s+flush\s+ruleset\b",
    r"\bsetenforce\s+0\b",
    r"\bpodman\s+system\s+reset\b",
    r"/etc/(shadow|sudoers)",
]

READ_ONLY = {
    "ls",
    "cat",
    "head",
    "tail",
    "less",
    "grep",
    "egrep",
    "zgrep",
    "wc",
    "sort",
    "uniq",
    "cut",
    "tr",
    "stat",
    "file",
    "du",
    "df",
    "free",
    "uptime",
    "ps",
    "pgrep",
    "id",
    "whoami",
    "hostname",
    "hostnamectl",
    "uname",
    "date",
    "lsblk",
    "lscpu",
    "lsusb",
    "lspci",
    "lsmod",
    "env",
    "printenv",
    "which",
    "type",
    "dig",
    "nslookup",
    "host",
    "ping",
    "ss",
    "netstat",
    "sensors",
    "nvidia-smi",
    "readlink",
    "realpath",
    "md5sum",
    "sha256sum",
    "tree",
    "echo",
    "true",
    "test",
    "vmstat",
    "iostat",
    "dmesg",
    "last",
    "w",
    "who",
    "timedatectl",
    "resolvectl",
    "getent",
    "nproc",
    "arch",
    "jq",
    "column",
    "loginctl",
    "journalctl",
}
SUBCOMMANDS = {
    "systemctl": {
        "status",
        "is-active",
        "is-enabled",
        "is-failed",
        "list-units",
        "list-timers",
        "list-unit-files",
        "show",
        "cat",
        "--failed",
    },
    "podman": {
        "ps",
        "logs",
        "inspect",
        "images",
        "stats",
        "top",
        "port",
        "version",
        "info",
        "network",
        "volume",
        "healthcheck",
        "pod",
        "events",
    },
    "docker": {"ps", "logs", "inspect", "images", "stats", "top", "port", "version", "info"},
    "ip": {"a", "addr", "address", "r", "route", "link", "neigh", "-br", "-s", "-c", "-j", "rule"},
    "apt": {"list", "show", "policy", "search"},
    "apt-cache": {"policy", "show", "search", "depends"},
    "dpkg": {"-l", "-L", "-s", "--list", "--status"},
    "rpm": {"-q", "-qa", "-qi", "-ql"},
    "dnf": {"list", "info", "check-update", "repolist"},
    "qm": {"list", "status", "config", "pending"},
    "pct": {"list", "status", "config"},
    "pvesh": {"get", "ls"},
    "zpool": {"status", "list", "iostat"},
    "zfs": {"list", "get"},
    "smartctl": {"-a", "-H", "-i", "-x"},
    "wg": {"show"},
    "find": set(),  # handled below
    "sed": set(),
    "awk": set(),
    "curl": set(),
    "wget": set(),
    "top": set(),
}
SPLIT = re.compile(r"\|\||&&|;|\|")


def _segment_read_only(seg: str) -> bool:
    try:
        words = shlex.split(seg)
    except ValueError:
        return False
    while words and re.fullmatch(r"\w+=\S*", words[0]):  # VAR=x cmd
        words = words[1:]
    if words and words[0] in ("sudo", "nice", "timeout", "time"):
        words = words[1:] if words[0] != "timeout" else words[2:]
    if not words:
        return True
    prog = words[0].rsplit("/", 1)[-1]
    args = words[1:]
    if prog in READ_ONLY:
        return True
    if prog == "find":
        return not any(a in ("-delete", "-exec", "-execdir", "-ok", "-fprint") for a in args)
    if prog == "sed":
        return not any(a.startswith("-i") or a == "--in-place" for a in args)
    if prog == "awk":
        return "system(" not in seg and ">" not in " ".join(args)
    if prog == "top":
        return "-b" in args
    if prog == "curl":
        unsafe = (
            "-d",
            "--data",
            "-X",
            "--request",
            "-T",
            "--upload-file",
            "-F",
            "--form",
            "-o",
            "--output",
            "-O",
        )
        return not any(a in unsafe or a.startswith(("--data", "-d")) for a in args)
    if prog == "wget":
        return (
            "-O-" in args or "--spider" in args or ("-O" in args and "-" in args) or "-qO-" in args
        )
    allowed = SUBCOMMANDS.get(prog)
    if allowed:
        first = next((a for a in args if not a.startswith("-") or a in allowed), "")
        return first in allowed or (not args and prog in ("qm", "pct"))
    return False


def classify(command: str) -> Kind:
    text = command.strip()
    if not text:
        return Kind.BLOCKED
    if any(re.search(p, text) for p in BLOCKED):
        return Kind.BLOCKED
    if re.search(r"(^|[^2&])>{1,2}\s*[^&\s]", text) or "$(" in text or "`" in text:
        return Kind.CHANGE  # writes files or runs nested commands
    segments = [s for s in SPLIT.split(text) if s.strip()]
    return Kind.READ_ONLY if all(_segment_read_only(s) for s in segments) else Kind.CHANGE


def decide(mode: str, kind: Kind, kill_switch: bool = False) -> Decision:
    if kind == Kind.BLOCKED or mode == "off":
        return Decision.BLOCKED
    if kill_switch or mode == "confirm":
        return Decision.CONFIRM
    if mode == "auto" or (mode == "read_only" and kind == Kind.READ_ONLY):
        return Decision.RUN
    return Decision.CONFIRM
