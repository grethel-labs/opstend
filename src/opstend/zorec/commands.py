"""Which shell commands Zorec may run on its own.

Every command Zorec proposes is classified before anything runs:

* ``blocked``: destroys data or the machine, disables security, or runs downloaded
  code. Never runs, not even after confirmation. This is a safety net on the parsed
  words (any spelling of ``rm -rf /``, ``reboot`` behind ``sudo`` or ``sh -c`` ...), not a
  guarantee: a command can always be written in a way no list foresees.
* ``read_only``: only looks (processes, files, logs, status, network state) and reads
  no secret. This is an allowlist: every part of the command line is a program in a
  form listed here, with no redirection to a file, no substitution, no background job
  and no file under the paths that hold keys and secrets.
* ``change``: everything else. It runs after a click, as before.

The settings decide per mode (console, chat) what runs without asking:
``off`` (chat only: no commands), ``confirm`` (each one after a click or Enter),
``read_only`` (read-only ones run automatically) or ``auto`` (everything that is
not blocked runs automatically). The kill switch turns automatic runs off.

Command output can still hold a secret (a key printed by a command after a click).
`redact` takes keys and tokens out of what goes back to the model, and the values of
the secrets of the applications the console reaches.
"""

from __future__ import annotations

import fnmatch
import itertools
import posixpath
import re
import shlex
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum


class Kind(StrEnum):
    BLOCKED = "blocked"
    READ_ONLY = "read_only"
    CHANGE = "change"


class Decision(StrEnum):
    RUN = "run"
    CONFIRM = "confirm"
    BLOCKED = "blocked"


def classify(command: str) -> Kind:
    text = command.strip()
    if not text:
        return Kind.BLOCKED
    if _blocked(text):
        return Kind.BLOCKED
    return Kind.READ_ONLY if _read_only(text) else Kind.CHANGE


def decide(mode: str, kind: Kind, kill_switch: bool = False) -> Decision:
    if kind == Kind.BLOCKED or mode == "off":
        return Decision.BLOCKED
    if kill_switch or mode == "confirm":
        return Decision.CONFIRM
    if mode == "auto" or (mode == "read_only" and kind == Kind.READ_ONLY):
        return Decision.RUN
    return Decision.CONFIRM


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# --- blocked -------------------------------------------------------------------------

# Patterns on the whole text, for what is not a single program name.
BLOCKED = [
    r"\bdd\b.*\bof=/dev/",
    r">\s*/dev/(sd|nvme|vd|hd|mmcblk)",
    r":\(\)\s*\{",
    r"\bchmod\s+(-[a-zA-Z]*\s+)*[0-7]*777\s+/(\s|$)",
    r"\bchown\s+-R\s+\S+\s+/(\s|$)",
    r"(curl|wget)\b[^|;&]*\|\s*(sudo\s+)?(ba|z|da)?sh\b",
    r"\b(iptables|ip6tables)\s+-F\b",
    r"\bnft\s+flush\s+ruleset\b",
    r"\bsetenforce\s+0\b",
    r"\bpodman\s+system\s+reset\b",
    r"/etc/(shadow|sudoers)",
]
# Programs that are blocked wherever they run: directly, behind a wrapper, in `sh -c`.
BLOCKED_PROGRAMS = _words(
    "shutdown poweroff halt reboot kexec wipefs fdisk sfdisk cfdisk parted sgdisk gdisk "
    "blkdiscard userdel passwd chpasswd visudo"
)
SYSTEMCTL_BLOCKED = _words(
    "poweroff halt reboot kexec soft-reboot isolate rescue emergency switch-root"
)
# `rm -r` of these takes the machine with it.
SYSTEM_FOLDERS = _words(
    "/bin /boot /dev /etc /home /lib /lib32 /lib64 /opt /proc /root /sbin /srv /sys /usr /var"
)
# When a shell reads its commands from a pipe, only the text can be searched.
PIPED_KEYWORDS = re.compile(
    r"\b(shutdown|poweroff|halt|reboot|kexec|mkfs(\.\w+)?|wipefs|fdisk|sfdisk|parted|sgdisk|"
    r"userdel|passwd|chpasswd|visudo)\b|\brm\s+(-\S+\s+)*/(\s|$|\*)"
)
SHELLS = _words("sh bash dash zsh ksh ash mksh fish")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.S)
# Programs that run the program named after their own options: name -> (options that
# take a value, how many plain words come before that program).
WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    "sudo": (_words("-u -g -C -D -h -p -r -t -U -T -R"), 0),
    "doas": (_words("-u -C"), 0),
    "env": (_words("-u -C --unset --chdir"), 0),
    "nice": (_words("-n --adjustment"), 0),
    "nohup": (frozenset(), 0),
    "setsid": (frozenset(), 0),
    "exec": (_words("-a"), 0),
    "command": (frozenset(), 0),
    "builtin": (frozenset(), 0),
    "time": (_words("-f -o --format --output"), 0),
    "stdbuf": (_words("-i -o -e"), 0),
    "ionice": (_words("-c -n -p --class --classdata"), 0),
    "chrt": (frozenset(), 1),
    "taskset": (frozenset(), 1),
    "timeout": (_words("-s -k --signal --kill-after"), 1),
    "xargs": (
        _words(
            "-a -d -E -I -L -n -P -s --arg-file --delimiter --eof --replace --max-lines "
            "--max-args --max-procs --max-chars --process-slot-var"
        ),
        0,
    ),
    "nsenter": (_words("-t --target -S -G --setuid --setgid"), 0),
    "chroot": (_words("--userspec --groups"), 1),
    "systemd-run": (
        _words(
            "-p -E -M -H --unit --property --setenv --uid --gid --slice --description "
            "--working-directory"
        ),
        0,
    ),
    "flock": (_words("-w -E --timeout --conflict-exit-code"), 1),
    "unbuffer": (frozenset(), 0),
}


def _blocked(text: str, depth: int = 0) -> bool:
    if depth > 4:
        return True  # shells inside shells inside shells: nothing to look at any more
    if any(re.search(p, text) for p in BLOCKED):
        return True
    commands = _loose_commands(text)
    if any(_blocked_argv(c, depth) for c in commands):
        return True
    # `echo reboot | sh`: the program a shell runs is only in the text.
    piped = any(_reads_commands_from_input(c) for c in commands)
    return piped and bool(PIPED_KEYWORDS.search(text))


LOOSE_PUNCTUATION = ";&|()<>`{}"


def _loose_commands(text: str) -> list[list[str]]:
    """The words of each simple command, also those inside `$( )` and backticks."""
    flat = text.replace("\r", "\n").replace("\n", ";")
    try:
        lex = shlex.shlex(flat, posix=True, punctuation_chars=LOOSE_PUNCTUATION)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        tokens = re.sub(r"([;&|()<>`{}])", r" \1 ", flat).split()
    commands: list[list[str]] = [[]]
    for part in tokens:
        if part and all(ch in LOOSE_PUNCTUATION for ch in part):
            commands.append([])
        elif part != "$":
            commands[-1].append(part.removesuffix("$"))
    return [c for c in commands if c]


def _base(word: str) -> str:
    return word.rsplit("/", 1)[-1]


def _unwrap(words: list[str]) -> list[str]:
    """The command a chain of wrappers (`sudo`, `env`, `timeout 5` ...) finally runs."""
    for _ in range(8):
        while words and ASSIGNMENT.fullmatch(words[0]):
            words = words[1:]
        if not words:
            return words
        prog = _base(words[0])
        if prog == "env":
            split = next((i for i, w in enumerate(words) if w in ("-S", "--split-string")), None)
            if split is not None and split + 1 < len(words):
                try:
                    inner = shlex.split(words[split + 1])
                except ValueError:
                    inner = words[split + 1].split()
                words = [*inner, *words[split + 2 :]]
                continue
        if prog == "busybox" and len(words) > 1:
            words = words[1:]
            continue
        if prog not in WRAPPERS:
            return words
        values, plain = WRAPPERS[prog]
        rest = words[1:]
        while rest and rest[0].startswith("-") and rest[0] != "-":
            option = rest.pop(0)
            if option == "--":
                break
            if option in values:
                rest = rest[1:]
        while rest and ASSIGNMENT.fullmatch(rest[0]):
            rest = rest[1:]
        words = rest[plain:]
    return words


def _shell_script(args: list[str]) -> str | None:
    """The command text of `sh -c TEXT` (also `bash -lc`, `su -c`), if any."""
    command = False
    for i, a in enumerate(args):
        if a == "--":
            return args[i + 1] if command and i + 1 < len(args) else None
        if a.startswith(("-", "+")) and len(a) > 1:
            if a in ("-c", "--command") or (not a.startswith("--") and "c" in a[1:]):
                command = True
            continue
        return a if command else None
    return None


def _reads_commands_from_input(words: list[str]) -> bool:
    words = _unwrap(words)
    if not words:
        return False
    prog = _base(words[0])
    if prog in ("xargs", "source", "."):
        return True
    return prog in SHELLS and _shell_script(words[1:]) is None


def _blocked_argv(words: list[str], depth: int) -> bool:
    words = _unwrap(words)
    if not words:
        return False
    prog, args = _base(words[0]), words[1:]
    if prog in SHELLS or prog in ("su", "runuser"):
        script = _shell_script(args)
        if script is not None and _blocked(script, depth + 1):
            return True
    if prog == "watch":
        plain = [a for a in args if not a.startswith("-")]
        if plain and _blocked(" ".join(plain), depth + 1):
            return True
    if prog == "find" and _find_runs_blocked(args, depth):
        return True
    if prog in BLOCKED_PROGRAMS or prog.startswith("mkfs"):
        return True
    return _blocked_form(prog, args)


def _find_runs_blocked(args: list[str], depth: int) -> bool:
    for i, a in enumerate(args):
        if a in ("-exec", "-execdir", "-ok", "-okdir"):
            inner = []
            for w in args[i + 1 :]:
                if w in (";", "+", "\\;"):
                    break
                inner.append(w)
            if _blocked_argv(inner, depth):
                return True
    return False


def _blocked_form(prog: str, args: list[str]) -> bool:
    """Programs that are fine, except in one form."""
    if prog in ("init", "telinit"):
        return any(a in ("0", "6") for a in args)
    if prog == "systemctl":
        return any(a in SYSTEMCTL_BLOCKED for a in args)
    if prog == "rm":
        return _rm_blocked(args)
    if prog in ("chmod", "chown", "chgrp") and _recursive(args):
        return any(_root(a) for a in args if not a.startswith("-"))
    if prog == "dd":
        return any(a.startswith("of=/dev/") for a in args)
    if prog in ("iptables", "ip6tables", "iptables-legacy", "iptables-nft"):
        return any(a in ("-F", "--flush") for a in args)
    if prog == "nft":
        return "flush" in args and "ruleset" in args
    if prog in ("podman", "docker"):
        return any(a == "system" and b == "reset" for a, b in itertools.pairwise(args))
    if prog == "setenforce":
        return any(a in ("0", "Permissive", "permissive") for a in args)
    return False


def _recursive(args: list[str]) -> bool:
    for a in args:
        if a == "--":
            break
        if a == "--recursive" or (a.startswith("-") and not a.startswith("--") and "R" in a):
            return True
        if a.startswith("-") and not a.startswith("--") and "r" in a:
            return True
    return False


def _root(target: str) -> bool:
    if target in ("~", "~/", "~/*", "$HOME", "${HOME}", "$HOME/", "$HOME/*", "${HOME}/"):
        return True
    path = posixpath.normpath(re.sub(r"/+", "/", target)) if target.startswith("/") else ""
    return path in ("/", "/*", "/.*")


def _rm_blocked(args: list[str]) -> bool:
    options, targets, ended = [], [], False
    for a in args:
        if not ended and a == "--":
            ended = True
        elif not ended and a.startswith("-") and a != "-":
            options.append(a)
        else:
            targets.append(a)
    if "--no-preserve-root" in options or any(_root(t) for t in targets):
        return True
    if not _recursive(options):
        return False
    return any(
        posixpath.normpath(re.sub(r"/+", "/", t)).removesuffix("/*") in SYSTEM_FOLDERS
        for t in targets
        if t.startswith("/")
    )


# --- the command line, as the shell reads it --------------------------------------------


class _Unsafe(Exception):
    """The command line has something that is never read-only."""


@dataclass
class _Word:
    text: str  # what the program receives
    pattern: str  # as a glob pattern: every name the shell may turn it into
    plain: bool  # no globs, braces or `~` for the shell to expand


@dataclass
class _Redirect:
    fd: str
    op: str


GLOB_CHARS = "*?["


class _Scanner:
    """Words, redirections and operators of a command line. Raises `_Unsafe` for what
    makes the shell run or expand something on its own: substitutions, variables,
    subshells, groups, here-documents."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens: list[_Word | _Redirect | str] = []
        self.chars: list[str] = []
        self.pattern: list[str] = []
        self.started = False
        self.plain = True
        self.quoted = False

    def add(self, ch: str, quoted: bool) -> None:
        self.started = True
        self.quoted = self.quoted or quoted
        self.chars.append(ch)
        self.pattern.append(f"[{ch}]" if quoted and ch in GLOB_CHARS else ch)
        if not quoted and ch in GLOB_CHARS:
            self.plain = False

    def expanded(self, text: str, pattern: str) -> None:
        self.started = True
        self.plain = False
        self.chars.append(text)
        self.pattern.append(pattern)

    def reset(self) -> None:
        self.chars.clear()
        self.pattern.clear()
        self.started, self.plain, self.quoted = False, True, False

    def end(self) -> None:
        if self.started:
            self.tokens.append(_Word("".join(self.chars), "".join(self.pattern), self.plain))
        self.reset()

    def scan(self) -> list[_Word | _Redirect | str]:
        text, i, n = self.text, 0, len(self.text)
        while i < n:
            c = text[i]
            if c in " \t":
                self.end()
                i += 1
            elif c in "\n\r":
                self.end()
                self.tokens.append(";")
                i += 1
            elif c == "#" and not self.started:
                while i < n and text[i] not in "\n\r":
                    i += 1
            elif c == "'":
                i = self.single(i)
            elif c == '"':
                i = self.double(i)
            elif c == "\\":
                if i + 1 >= n:
                    raise _Unsafe
                self.add(text[i + 1], True)
                i += 2
            elif c in "$`()":
                raise _Unsafe
            elif c == "{":
                i = self.brace(i)
            elif c == "~" and not self.started:
                i = self.tilde(i)
            elif c in "<>":
                i = self.redirect(i)
            elif c in "&|;":
                i = self.operator(i)
            else:
                self.add(c, False)
                i += 1
        self.end()
        return self.tokens

    def single(self, i: int) -> int:
        j = self.text.find("'", i + 1)
        if j < 0:
            raise _Unsafe
        self.started = True
        for ch in self.text[i + 1 : j]:
            self.add(ch, True)
        return j + 1

    def double(self, i: int) -> int:
        text, n = self.text, len(self.text)
        j = i + 1
        self.started = True
        while j < n and text[j] != '"':
            ch = text[j]
            if ch in "$`":
                raise _Unsafe
            if ch == "\\" and j + 1 < n and text[j + 1] in '$`"\\\n':
                self.add(text[j + 1], True)
                j += 2
                continue
            self.add(ch, True)
            j += 1
        if j >= n:
            raise _Unsafe
        return j + 1

    def brace(self, i: int) -> int:
        text = self.text
        if not self.started and (i + 1 >= len(text) or text[i + 1] in " \t"):
            raise _Unsafe  # a group of commands
        close = text.find("}", i)
        if close < 0:
            raise _Unsafe
        self.expanded(text[i : close + 1], "*")  # brace expansion: any of several names
        return close + 1

    def tilde(self, i: int) -> int:
        m = re.match(r"~([A-Za-z0-9_.-]*)(?=/|$|[ \t;&|<>])", self.text[i:])
        if not m:
            self.add("~", False)
            return i + 1
        user = m.group(1)
        home = "/root" if user in ("", "root") else f"/home/{user}"
        self.expanded(home, home)
        return i + len(m.group(0))

    def redirect(self, i: int) -> int:
        digits = "".join(self.chars)
        fd = digits if digits.isdigit() and not self.quoted and self.plain else ""
        if fd:
            self.reset()
        else:
            self.end()
        m = re.match(r"<<<|<<-?|<>|<&|<|>>|>&|>\||>", self.text[i:])
        op = m.group(0) if m else self.text[i]
        i += len(op)
        if op.startswith("<<") or (i < len(self.text) and self.text[i] == "("):
            raise _Unsafe  # here-documents and process substitution
        self.tokens.append(_Redirect(fd, op))
        return i

    def operator(self, i: int) -> int:
        self.end()
        text = self.text
        two = text[i : i + 2]
        if two in ("&&", "||"):
            self.tokens.append(two)
            return i + 2
        if two == "&>":
            op = ">>" if text[i + 2 : i + 3] == ">" else ">"
            self.tokens.append(_Redirect("&", op))
            return i + 1 + len(op)
        if two == "|&":
            self.tokens.append("|")
            return i + 2
        if two == ";;":
            raise _Unsafe
        self.tokens.append(text[i])
        return i + 1


def _harmless_redirect(r: _Redirect, target: _Word) -> bool:
    """Only output thrown away, or stderr joined with stdout."""
    if r.op in (">", ">>") and r.fd in ("", "1", "2", "&"):
        return target.plain and target.text == "/dev/null"
    if r.op == ">&":
        return (r.fd, target.text) in (("2", "1"), ("1", "2"), ("", "2"))
    return False


def _read_only(text: str) -> bool:
    try:
        tokens = _Scanner(text).scan()
    except _Unsafe:
        return False
    commands: list[list[_Word]] = [[]]
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if isinstance(t, _Redirect):
            target = tokens[i + 1] if i + 1 < len(tokens) else None
            if not isinstance(target, _Word) or not _harmless_redirect(t, target):
                return False
            i += 2
            continue
        if isinstance(t, str):
            if t not in ("|", "&&", "||", ";"):
                return False  # `&`: a job in the background outlives the command
            commands.append([])
        else:
            commands[-1].append(t)
        i += 1
    found = [c for c in commands if c]
    return bool(found) and all(_command_read_only(c) for c in found)


# Variables that may be set for one command: none of them makes a program run another.
SAFE_VARIABLES = _words("LANG LC_ALL LC_MESSAGES LC_TIME LC_NUMERIC TZ TERM COLUMNS NO_COLOR")
PROGRAM_FOLDERS = _words("/bin /usr/bin /sbin /usr/sbin /usr/local/bin /usr/local/sbin")


def _command_read_only(words: list[_Word]) -> bool:
    while words and ASSIGNMENT.fullmatch(words[0].text):
        if words[0].text.split("=", 1)[0] not in SAFE_VARIABLES:
            return False
        words = words[1:]
    if not words:
        return True
    first = words[0]
    if not first.plain:
        return False
    folder, slash, prog = first.text.rpartition("/")
    if slash and folder not in PROGRAM_FOLDERS:
        return False
    if prog == "timeout":
        # `timeout 10 journalctl -f`: the plain form only, then the command itself.
        if len(words) < 3 or not re.fullmatch(r"\d+(\.\d+)?[smhd]?", words[1].text):
            return False
        return _command_read_only(words[2:])
    rule = PROGRAMS.get(prog)
    return rule is not None and rule(words[1:])


# --- secrets -----------------------------------------------------------------------------

# Where keys and secrets live. Reading these is never read-only: it needs a click.
SECRET_PATHS = [
    "/etc/opstend/secrets",
    "/etc/opstend/tls.key",
    "/var/lib/opstend",
    "/var/lib/containers/storage/volumes",
    "/run/credentials",
    "/run/secrets",
    "/etc/ssl/private",
    "/etc/ssh/ssh_host_*_key",
    "/etc/wireguard",
    "/etc/pve/priv",
    "/etc/pve/local/pve-ssl.key",
    "/etc/pve/nodes/*/pve-ssl.key",
    "/var/lib/pve-cluster",
    "/etc/letsencrypt",
    "/etc/NetworkManager/system-connections",
    "/etc/ipsec.secrets",
    "/etc/krb5.keytab",
    "/etc/shadow",
    "/etc/gshadow",
    "/etc/shadow-",
    "/etc/gshadow-",
    "/etc/security/opasswd",
    "/root/.ssh",
    "/root/.gnupg",
    "/home/*/.ssh",
    "/home/*/.gnupg",
    "/proc/*/environ",
    "/proc/*/mem",
    "/proc/*/root",
    "/proc/*/cwd",
    "/proc/*/fd",
    "/proc/*/map_files",
    "/proc/kcore",
    "/dev/*",  # raw devices: disks, memory, endless streams
]
SECRET_NAMES = _words(
    "*.key id_rsa id_dsa id_ecdsa id_ed25519 id_ecdsa_sk id_ed25519_sk *.p12 *.pfx *.keytab "
    ".netrc .pgpass .git-credentials"
)
HARMLESS_DEVICES = _words("/dev/null /dev/stdin")


def _example(pattern: str) -> str:
    """One name a glob pattern matches."""
    one = re.sub(r"\[([^\]]*)\]", lambda m: m.group(1)[:1] or "x", pattern)
    return one.replace("*", "x").replace("?", "x")


def _meet(a: str, b: str) -> bool:
    """Whether two path components, either of them a glob, can name the same thing."""
    glob_a, glob_b = bool(re.search(r"[*?[]", a)), bool(re.search(r"[*?[]", b))
    if not glob_a and not glob_b:
        return a == b
    if not glob_a:
        return fnmatch.fnmatchcase(a, b)
    if not glob_b:
        return fnmatch.fnmatchcase(b, a)
    return fnmatch.fnmatchcase(_example(a), b) or fnmatch.fnmatchcase(_example(b), a)


def _candidates(word: _Word) -> list[str]:
    """The paths a word may name. A relative path counts from `/` and from root's home:
    commands run in a login shell of root."""
    p = word.pattern
    if p.startswith("--"):
        parts = [p.split("=", 1)[1]] if "=" in p else []
    elif p.startswith("-"):
        parts = [p[2:]] if len(p) > 2 else []
    else:
        parts = [p]
    parts += [x.split("=", 1)[1] for x in parts if "=" in x]
    paths = []
    for x in (x.removeprefix("@") for x in parts):
        if x.startswith("/"):
            paths.append(x)
        elif x:
            paths += ["/" + x, "/root/" + x]
    return [posixpath.normpath(re.sub(r"/+", "/", x)) for x in paths]


def _secret(path: str, recursive: bool) -> bool:
    if path in HARMLESS_DEVICES:
        return False
    parts = [x for x in path.split("/") if x]
    for root in SECRET_PATHS:
        want = [x for x in root.split("/") if x]
        k = min(len(parts), len(want))
        if all(_meet(parts[i], want[i]) for i in range(k)) and (
            len(parts) >= len(want) or recursive
        ):
            return True
    return bool(parts) and any(_meet(parts[-1], name) for name in SECRET_NAMES)


def _reads_secret(args: Iterable[_Word], recursive: bool = False) -> bool:
    return any(_secret(p, recursive) for w in args for p in _candidates(w))


# --- programs ---------------------------------------------------------------------------

Rule = Callable[[list[_Word]], bool]


@dataclass(frozen=True)
class _Options:
    """Options a program accepts: flags, and options that take a value."""

    flags: frozenset[str]
    values: frozenset[str]

    def parse(self, args: list[_Word]) -> tuple[list[tuple[str, str]], list[_Word]] | None:
        """(option, value) pairs and the plain words, or None for an option not listed."""
        options: list[tuple[str, str]] = []
        plain: list[_Word] = []
        i = 0
        while i < len(args):
            a = args[i].text
            if a == "--":
                plain += args[i + 1 :]
                break
            if a.startswith("--"):
                name, eq, value = a.partition("=")
                if name in self.values and not eq:
                    i += 1
                    if i >= len(args):
                        return None
                    value = args[i].text
                elif name not in self.values and (name not in self.flags or eq):
                    return None
                options.append((name, value))
            elif a.startswith("-") and len(a) > 1:
                found = self.short(a, args[i + 1].text if i + 1 < len(args) else None)
                if found is None:
                    return None
                pairs, took_next = found
                options += pairs
                i += took_next
            else:
                plain.append(args[i])
            i += 1
        return options, plain

    def short(self, a: str, following: str | None) -> tuple[list[tuple[str, str]], int] | None:
        """Combined short options (`-sSLo FILE`): the pairs, and whether the value was the
        next word."""
        pairs: list[tuple[str, str]] = []
        for j in range(1, len(a)):
            name = "-" + a[j]
            if name in self.flags:
                pairs.append((name, ""))
                continue
            if name not in self.values:
                return None
            if a[j + 1 :]:
                return [*pairs, (name, a[j + 1 :])], 0
            if following is None:
                return None
            return [*pairs, (name, following)], 1
        return pairs, 0


def _opts(flags: str = "", values: str = "") -> _Options:
    return _Options(_words(flags), _words(values))


def _refuses(args: list[_Word], refused: frozenset[str]) -> bool:
    """Whether any of these options is given, also inside combined short options."""
    short = {n[1] for n in refused if len(n) == 2}
    for w in args:
        a = w.text
        if a == "--":
            return False
        if a.startswith("--"):
            if a.partition("=")[0] in refused:
                return True
        elif a.startswith("-") and len(a) > 1 and set(a[1:]) & short:
            return True
    return False


def _free(refused: str = "", reads: bool = False, plain: int | None = None) -> Rule:
    """A program whose options cannot change anything, except those in `refused`. With
    `reads`, it shows what is in the files it is given."""
    names = _words(refused)

    def rule(args: list[_Word]) -> bool:
        if _refuses(args, names):
            return False
        if plain is not None and len([a for a in args if not a.text.startswith("-")]) > plain:
            return False
        return not (reads and _reads_secret(args))

    return rule


def _strict(options: _Options, plain: int | None = None) -> Rule:
    """A program with only the listed options."""

    def rule(args: list[_Word]) -> bool:
        parsed = options.parse(args)
        return parsed is not None and (plain is None or len(parsed[1]) <= plain)

    return rule


def _verbs(
    read: frozenset[str], options: _Options | None = None, changes: frozenset[str] | None = None
) -> Rule:
    """A program with a verb: only verbs that read ("": no verb). With `changes`, none of
    those verbs may appear anywhere."""

    def rule(args: list[_Word]) -> bool:
        if options is not None:
            parsed = options.parse(args)
            if parsed is None:
                return False
            plain = [w.text for w in parsed[1]]
        else:
            plain = [w.text for w in args if not w.text.startswith("-")]
        if (plain[0] if plain else "") not in read:
            return False
        return not (changes and any(w in changes for w in plain))

    return rule


def _grep(always_recursive: bool = False) -> Rule:
    def rule(args: list[_Word]) -> bool:
        texts = [w.text for w in args]
        recursive = always_recursive or any(
            a in ("--recursive", "--dereference-recursive", "--directories=recurse")
            or (a.startswith("-") and not a.startswith("--") and bool(set(a[1:]) & {"r", "R"}))
            or (a == "-d" and b == "recurse")
            or a == "-drecurse"
            for a, b in zip(texts, [*texts[1:], ""], strict=True)
        )
        return not _reads_secret(args, recursive)

    return rule


SED = _opts(
    "-n --quiet --silent -E -r --regexp-extended -s --separate -z --null-data -u --unbuffered "
    "--posix --debug --sandbox",
    "-e --expression -l --line-length",
)
_SED_ADDRESS = r"(?:\d+(?:~\d+)?|\$|/(?:[^/\\\n]|\\.)*/[IM]*)"
_SED_DELIMITED = r"(?:(?!(?P={0}))[^\\\n]|\\.)*(?P={0})"
_SED_PART = re.compile(
    rf"\s*(?:{_SED_ADDRESS}(?:\s*,\s*(?:{_SED_ADDRESS}|[+~]\d+))?)?\s*!?\s*"
    r"(?:[pdDnNPgGhHxz=]|[qQl]\s*\d*"
    r"|s(?P<d>[^\\\s\w])" + _SED_DELIMITED.format("d") * 2 + r"[gpiIm0-9]*"
    r"|y(?P<e>[^\\\s\w])" + _SED_DELIMITED.format("e") * 2 + r")?\s*"
)


def _sed_script(script: str) -> bool:
    """Only commands that print, delete or substitute: no `e`, `w`, `r` or their flags."""
    return all(_SED_PART.fullmatch(part) for part in re.split(r"[;\n{}]", script))


def _sed(args: list[_Word]) -> bool:
    parsed = SED.parse(args)
    if parsed is None:
        return False
    options, plain = parsed
    scripts = [v for n, v in options if n in ("-e", "--expression")]
    files = plain
    if not scripts:
        if not plain:
            return False
        scripts, files = [plain[0].text], plain[1:]
    return all(_sed_script(s) for s in scripts) and not _reads_secret(files)


AWK = _opts("", "-F -v --field-separator --assign")
# Words of an awk program that run commands, write files or load code.
AWK_UNSAFE = re.compile(r"system|getline|[|>@]")


def _awk(args: list[_Word]) -> bool:
    parsed = AWK.parse(args)
    if parsed is None or not parsed[1]:
        return False
    program, files = parsed[1][0], parsed[1][1:]
    return not AWK_UNSAFE.search(program.text) and not _reads_secret(files)


FIND_ACTIONS = _words("-delete -exec -execdir -ok -okdir -fprint -fprint0 -fprintf -fls")


def _find(args: list[_Word]) -> bool:
    return not any(w.text in FIND_ACTIONS for w in args)


CURL = _opts(
    "-s --silent -S --show-error -L --location -I --head -i --include -k --insecure -f --fail "
    "--fail-with-body -v --verbose -4 -6 --compressed -g --globoff -N --no-buffer --http1.1 "
    "--http2 --no-progress-meter -q",
    "-m --max-time --connect-timeout -H --header -A --user-agent -w --write-out --resolve "
    "--retry --retry-delay -e --referer -o --output",
)
URL = re.compile(r"https?://\S+", re.I)


def _curl(args: list[_Word]) -> bool:
    """GET of an http(s) address, its answer to the output: nothing sent, nothing saved."""
    parsed = CURL.parse(args)
    if parsed is None or not parsed[1]:
        return False
    options, plain = parsed
    for name, value in options:
        if name in ("-o", "--output") and value not in ("/dev/null", "-"):
            return False
        if name in ("-H", "--header", "-w", "--write-out") and value.startswith("@"):
            return False
    return all(URL.fullmatch(w.text) for w in plain)


WGET = _opts(
    "-q --quiet -S --server-response --spider --no-check-certificate -4 -6",
    "-O --output-document -T --timeout -t --tries -U --user-agent",
)


def _wget(args: list[_Word]) -> bool:
    parsed = WGET.parse(args)
    if parsed is None or not parsed[1]:
        return False
    options, plain = parsed
    to_output = [v for n, v in options if n in ("-O", "--output-document")]
    if any(v != "-" for v in to_output):
        return False
    if not to_output and ("--spider", "") not in options:
        return False
    return all(URL.fullmatch(w.text) for w in plain)


def _date(args: list[_Word]) -> bool:
    i = 0
    while i < len(args):
        a = args[i].text
        if a in ("-d", "--date", "-r", "--reference"):
            i += 2
            continue
        ok = (
            a.startswith("+")
            or a in ("-u", "--utc", "--universal", "-R", "--rfc-email")
            or re.fullmatch(r"-I\w*|--iso-8601(=\w+)?|--rfc-3339=\w+|--(date|reference)=.*", a)
        )
        if not ok:
            return False  # a plain word sets the clock
        i += 1
    return True


JOURNALCTL = _opts(
    "--no-pager -r --reverse -x --catalog -e --pager-end -k --dmesg -q --quiet --list-boots "
    "--disk-usage --system --user -a --all --utc --no-hostname -l --full --no-full -m --merge "
    "-f --follow -b --boot --no-tail",
    "-u --unit --user-unit -n --lines -p --priority --since -S --until -U -o --output -g --grep "
    "-t --identifier --output-fields -F --field -M --machine -T --exclude-identifier "
    "--facility --case-sensitive",
)


def _journalctl(args: list[_Word]) -> bool:
    # `-b` takes an optional boot: `-b`, `-b -1`, `-b 0`.
    joined: list[_Word] = []
    for w in args:
        if (
            joined
            and joined[-1].text in ("-b", "--boot")
            and re.fullmatch(r"[+-]?\d+|[0-9a-f]{32}|all", w.text)
        ):
            continue
        joined.append(w)
    return JOURNALCTL.parse(joined) is not None


SYSTEMCTL_READ = _words(
    "status show cat list-units list-unit-files list-timers list-sockets list-dependencies "
    "list-jobs list-paths list-automounts list-machines is-active is-enabled is-failed "
    "is-system-running get-default show-environment"
) | {""}
SYSTEMCTL_CHANGES = _words(
    "start stop restart reload try-restart reload-or-restart try-reload-or-restart "
    "condrestart force-reload enable disable reenable mask unmask kill clean freeze thaw "
    "isolate link revert preset preset-all set-default set-property edit daemon-reload "
    "daemon-reexec reset-failed bind mount-image add-wants add-requires set-environment "
    "unset-environment import-environment default rescue emergency halt poweroff reboot "
    "soft-reboot kexec exit switch-root suspend hibernate hybrid-sleep suspend-then-hibernate "
    "log-level log-target service-watchdogs service-log-level service-log-target"
)
SYSTEMCTL = _opts(
    "--failed --no-pager --no-legend --plain -a --all -l --full -q --quiet --value -r "
    "--recursive --reverse --before --after --no-ask-password --system --show-types "
    "--with-dependencies",
    "-t --type --state -p --property -n --lines -o --output -P",
)

# Verbs of podman that only look; for groups, their verbs that only look.
PODMAN_READ: dict[str, frozenset[str] | None] = {
    **dict.fromkeys(
        _words("ps logs inspect images stats top port version info events diff history search")
    ),
    "healthcheck": _words("run"),
    "network": _words("ls list inspect exists"),
    "volume": _words("ls list inspect exists"),
    "pod": _words("ps ls list inspect exists top stats logs"),
    "image": _words("ls list inspect exists history tree diff"),
    "container": _words("ls list ps inspect exists logs top port stats diff"),
    "system": _words("df info events"),
    "secret": _words("ls list"),
}
PODMAN_CHANGES = _words(
    "rm rmi prune kill stop start restart exec run create pause unpause reload connect "
    "disconnect mount unmount umount cp commit import export load save push pull tag untag "
    "build update rename attach checkpoint restore init reset migrate renumber clone cleanup "
    "sign trust generate play kube unshare --sync --showsecret"
)


def _podman(args: list[_Word]) -> bool:
    texts = [w.text for w in args]
    if not texts or texts[0] not in PODMAN_READ:
        return False  # also options of podman itself: other machines, folders, programs
    subverbs = PODMAN_READ[texts[0]]
    if subverbs is not None and (len(texts) < 2 or texts[1] not in subverbs):
        return False
    return not any(t.partition("=")[0] in PODMAN_CHANGES for t in texts)


IP_OPTIONS = _words(
    "4 6 B 0 s stats statistics d details h human human-readable iec j json p pretty o "
    "oneline r resolve c color br brief t timestamp ts tshort a all"
)
IP_OBJECTS = _words(
    "a ad addr address l li lin link r ro rou rout route ru rul rule n ne nei neigh neighbor "
    "neighbour maddr maddress mroute netns netconf nexthop nh tunnel tuntap monitor stats vrf"
)
IP_READ = _words("show list lst ls get")
IP_CHANGES = _words(
    "add del delete set change replace flush append prepend save restore exec attach detach "
    "identify test update"
)


def _ip(args: list[_Word]) -> bool:
    texts = [w.text for w in args]
    i = 0
    while i < len(texts) and texts[i].startswith("-"):
        name = texts[i].lstrip("-").partition("=")[0]
        if name in ("n", "netns"):
            i += 2
            continue
        if name not in IP_OPTIONS:
            return False  # also -batch and -force
        i += 1
    if i >= len(texts) or texts[i] not in IP_OBJECTS:
        return False
    rest = texts[i + 1 :]
    if rest and not rest[0].startswith("-") and rest[0] not in IP_READ:
        # `ip link s` is `ip link set`: abbreviations of commands do not count.
        return False
    return not any(t in IP_CHANGES for t in rest)


WG_FIELDS = _words(
    "public-key listen-port fwmark peers endpoints allowed-ips latest-handshakes transfer "
    "persistent-keepalive"
)


def _wg(args: list[_Word]) -> bool:
    """`wg show` hides private keys; its fields `private-key`, `preshared-keys` and
    `dump` do not."""
    texts = [w.text for w in args]
    if not texts:
        return True
    if texts[0] != "show" or len(texts) > 3:
        return False
    return len(texts) < 3 or texts[2] in WG_FIELDS


def _getent(args: list[_Word]) -> bool:
    plain = [w.text for w in args if not w.text.startswith("-")]
    return bool(plain) and plain[0] not in ("shadow", "gshadow")


def _top(args: list[_Word]) -> bool:
    return any(w.text.startswith("-") and "b" in w.text for w in args)


def _env(args: list[_Word]) -> bool:
    return not args  # with arguments it runs a program


RPM = _opts(
    "-q -a -i -l -f -c -d -R -s -V --query --all --info --list --file --configfiles "
    "--docfiles --requires --provides --changelog --whatprovides --whatrequires --last "
    "--verify --state"
)


def _rpm(args: list[_Word]) -> bool:
    parsed = RPM.parse(args)
    return parsed is not None and bool(
        {n for n, _ in parsed[0]} & {"-q", "--query", "-V", "--verify"}
    )


DNF = _verbs(
    _words("list info check-update repolist search provides repoquery"),
    _opts(
        "-q --quiet -C --cacheonly --installed --available --updates --upgrades --all --enabled "
        "--disabled --security --refresh -v",
        "--repo --repoid",
    ),
)

PROGRAMS: dict[str, Rule] = {
    # Programs that only show things about the machine.
    **dict.fromkeys(
        _words(
            "ls stat du df free uptime ps pgrep id whoami uname lsblk lscpu lsusb lspci lsmod "
            "which type dig nslookup host netstat readlink realpath echo true test vmstat "
            "iostat last w who nproc arch printenv"
        ),
        _free(),
    ),
    "ping": _free("-f"),
    # Programs that show what is in files: never a secret, never a device.
    **dict.fromkeys(
        _words("cat head tail wc cut tr column md5sum sha1sum sha256sum sha512sum jq"),
        _free(reads=True),
    ),
    "sort": _free(
        "-o --output --compress-program -T --temporary-directory --files0-from", reads=True
    ),
    "uniq": _free(reads=True, plain=1),  # a second file is where it writes
    **dict.fromkeys(_words("grep egrep fgrep zgrep"), _grep()),
    "rgrep": _grep(always_recursive=True),
    "sed": _sed,
    **dict.fromkeys(_words("awk gawk mawk"), _awk),
    "find": _find,
    "tree": _free("-o -R --fromfile"),
    "file": _free("-C --compile"),
    "ss": _free("-K --kill -D --diag -F --filter"),
    "env": _env,
    "date": _date,
    "hostname": _strict(
        _opts(
            "-f --fqdn --long -i --ip-address -I --all-ip-addresses -s --short -d --domain "
            "-A --all-fqdns -a --alias"
        ),
        plain=0,
    ),
    "hostnamectl": _verbs(
        _words("status") | {""}, _opts("--static --transient --pretty --no-pager", "--json")
    ),
    "timedatectl": _verbs(
        _words("status show timesync-status show-timesync list-timezones") | {""},
        _opts("-a --all --value --no-pager", "-p --property"),
    ),
    "resolvectl": _verbs(
        _words("status query statistics") | {""},
        _opts("--no-pager -4 -6", "-i --interface -t --type -c --class -p --protocol"),
    ),
    "loginctl": _verbs(
        _words(
            "list-sessions list-users list-seats show-session show-user show-seat "
            "session-status user-status seat-status"
        )
        | {""},
        _opts(
            "--no-pager --no-legend -a --all --value -l --full",
            "-p --property -n --lines -o --output",
        ),
    ),
    "journalctl": _journalctl,
    "dmesg": _strict(
        _opts(
            "-T --ctime -H --human -k --kernel -x --decode -t --notime -P --nopager -r --raw "
            "-u --userspace -w --follow -W --follow-new -e --reltime -d --show-delta -L",
            "-l --level -f --facility --time-format --color",
        ),
        plain=0,
    ),
    "top": _top,
    "systemctl": _verbs(SYSTEMCTL_READ, SYSTEMCTL, SYSTEMCTL_CHANGES),
    "podman": _podman,
    "docker": _podman,
    "ip": _ip,
    "wg": _wg,
    "getent": _getent,
    "curl": _curl,
    "wget": _wget,
    "sensors": _strict(_opts("-A -u -j --no-adapter -f --fahrenheit")),
    "nvidia-smi": _strict(
        _opts(
            "-L --list-gpus -q --query -x --xml-format",
            "-i --id -d --display --query-gpu --query-compute-apps --format -l --loop",
        ),
        plain=0,
    ),
    "smartctl": _strict(
        _opts(
            "-a -H -i -x -A -c -j --all --health --info --xall --attributes --capabilities --json",
            "-d --device -l --log",
        )
    ),
    "apt": _verbs(
        _words("list show policy search depends rdepends"),
        _opts(
            "--installed --upgradable --upgradeable -a --all-versions --manual-installed "
            "--full --names-only -q --quiet"
        ),
    ),
    "apt-cache": _verbs(
        _words("policy show search depends rdepends showpkg madison pkgnames stats"),
        _opts("-q --quiet --names-only -n --full -i --important --recurse --installed"),
    ),
    "dpkg": _strict(
        _opts(
            "-l --list -L --listfiles -s --status -S --search -p --print-avail "
            "--get-selections --print-architecture --print-foreign-architectures "
            "-C --audit -V --verify --no-pager"
        )
    ),
    "dpkg-query": _strict(
        _opts(
            "-l --list -L --listfiles -s --status -S --search -W --show --no-pager",
            "-f --showformat",
        )
    ),
    "rpm": _rpm,
    "dnf": DNF,
    "yum": DNF,
    "qm": _verbs(_words("list status config pending showcmd listsnapshot") | {""}),
    "pct": _verbs(_words("list status config pending listsnapshot df")),
    "pvesh": _verbs(_words("get ls usage")),
    "zpool": _verbs(_words("status list iostat get history")),
    "zfs": _verbs(_words("list get")),
}


# --- what goes back to the model -------------------------------------------------------

REDACTED = "[redacted]"
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?"
    r"(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.S,
)
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")  # before the web tokens
_TOKENS = [
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bhv[sbr]\.[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
]
# The two patterns below are read as whole words first and judged once per word: one
# expression for the whole would try every position of a long word again (#735).
# A signed web token: `eyJ….eyJ….signature`.
_WORD = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]+")
_TOKEN_START = re.compile(r"\beyJ(?=[A-Za-z0-9_-]{5})")
_TOKEN_REST = re.compile(r"\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")
# `password: x`, `"api_key": "x"`, `PrivateKey = x`: the value goes.
_NAME = re.compile(r"[\w.-]+")
_SECRET_NAME = re.compile(
    r"""(?ix) password|passwd|secret|token|api[_-]?key|private[_-]?key|access[_-]?key
    |preshared[_-]?key|credentials?"""
)
_BLANKS = re.compile(r"[ \t]*")
_VALUE = re.compile(r""""[^"\n]*"|'[^'\n]*'|[^\s,;}]+""")
_NOT_A_VALUE = _words("null none true false (hidden) [redacted]") | {""}


# A known value shorter than this is left: taking out every "1" or "on" would leave
# nothing readable, and so short a value is no secret worth the name.
KNOWN_MIN = 4


def redact(text: str, known: Iterable[str] = ()) -> str:
    """Private keys, tokens and the values of fields named like secrets, taken out; and
    every `known` value (an application's secrets) wherever it stands, whatever its name."""
    for v in sorted({v for v in known if len(v) >= KNOWN_MIN}, key=len, reverse=True):
        text = text.replace(v, REDACTED)
    text = _PRIVATE_KEY.sub(REDACTED, text)
    text = _BEARER.sub(REDACTED, text)
    text = _without_web_tokens(text)
    for pattern in _TOKENS:
        text = pattern.sub(REDACTED, text)
    return _without_named_values(text)


def _without_web_tokens(text: str) -> str:
    kept: list[str] = []
    done = 0
    for word in _WORD.finditer(text):
        if word.start() < done or not (rest := _TOKEN_REST.match(text, word.end())):
            continue
        if start := _TOKEN_START.search(text, word.start(), word.end()):
            kept += [text[done : start.start()], REDACTED]
            done = rest.end()
    return "".join([*kept, text[done:]])


def _assigned(text: str, at: int) -> re.Match[str] | None:
    """The value given to the name that ends at `at`: an optional quote, `:` or `=` with
    blanks around it, the value. Read step by step, so that no run of blanks is read twice."""
    if text.startswith(('"', "'"), at):
        at += 1
    at = _BLANKS.match(text, at).end()  # type: ignore[union-attr]  # it may be empty
    if not text.startswith((":", "="), at):
        return None
    return _VALUE.match(text, _BLANKS.match(text, at + 1).end())  # type: ignore[union-attr]


def _without_named_values(text: str) -> str:
    kept: list[str] = []
    done = seen = 0
    for name in _NAME.finditer(text):
        if name.start() < seen or not _SECRET_NAME.search(text, name.start(), name.end()):
            continue
        if not (value := _assigned(text, name.end())):
            continue
        seen = value.end()
        if value[0].strip("\"'").lower() not in _NOT_A_VALUE:
            kept += [text[done : value.start()], REDACTED]
            done = value.end()
    return "".join([*kept, text[done:]])
