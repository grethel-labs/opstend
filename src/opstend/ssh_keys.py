"""`opstend ssh-keys-only`: sign-in over SSH with keys only (#394), run as root.

The settings go into a file that sorts before the ones of cloud-init and the distribution:
in OpenSSH the first value wins. Nothing is written unless a key has really signed in here,
so nobody is locked out; whatever fails afterwards, the old state is put back.
"""

from __future__ import annotations

import json
import pwd
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from opstend.i18n import tr, trn

ACTION = "host.ssh_keys_only"

DROP_IN = Path("/etc/ssh/sshd_config.d/01-opstend-ssh.conf")
SETTINGS = """# Written by OpsTend: sign-in over SSH with keys only. Delete this file and reload
# SSH to allow passwords again.
PasswordAuthentication no
KbdInteractiveAuthentication no
"""
DAYS = 90  # how long a sign-in with a key proves that someone holds one
UNITS = ("ssh.service", "sshd.service")
LOGS = (Path("/var/log/auth.log"), Path("/var/log/messages"), Path("/var/log/secure"))
ACCEPTED = re.compile(r"Accepted (?:publickey|gssapi-with-mic|gssapi-keyex) for (\S+) from ")
# What is refused, as a short word the service turns into a sentence.
NO_KEY = "no-key"
NO_KEYS_ALLOWED = "keys-off"
NOT_USED = "not-used"  # sshd does not read the folder, or another file came first
BROKEN = "broken"  # sshd does not accept its configuration with the file

Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=60)


def _settings(run: Run) -> dict[str, str] | None:
    found = run(["sshd", "-T"])
    if found.returncode != 0:
        return None
    return dict(line.partition(" ")[::2] for line in found.stdout.lower().splitlines())


def _known_user(name: str) -> bool:
    try:
        pwd.getpwnam(name)
    except KeyError:
        return False
    return True


def key_used(run: Run, known: Callable[[str], bool] = _known_user) -> bool:
    """Whether somebody who still has an account signed in with a key in the last `DAYS`
    days, as sshd's own units (or the system's log files) say."""
    command = ["journalctl", "-q", "--no-pager", "-o", "cat", "--since", f"-{DAYS}days",
               *(x for unit in UNITS for x in ("-u", unit)), "-g", "^Accepted "]  # fmt: skip
    try:
        lines = run(command).stdout.splitlines()
    except FileNotFoundError:  # no journal: the log files
        lines = []
        for log in LOGS:
            if log.is_file():
                lines += [x for x in log.read_text(errors="replace").splitlines() if "sshd" in x]
    return any(known(m.group(1)) for m in map(ACCEPTED.search, lines) if m)


def _reload(run: Run) -> None:
    """A running server reads the file anew; one started per connection reads it then."""
    try:
        for unit in UNITS:
            if run(["systemctl", "is-active", "--quiet", unit]).returncode == 0:
                run(["systemctl", "reload", unit])
    except FileNotFoundError:  # Alpine
        run(["rc-service", "--ifstarted", "sshd", "reload"])


def keys_only(
    drop_in: Path = DROP_IN,
    run: Run = _run,
    known: Callable[[str], bool] = _known_user,
    separation: Path = Path("/run/sshd"),
) -> str:
    """Allow keys only. "" when done, else why not; then nothing has changed."""
    before = drop_in.read_text() if drop_in.exists() else None
    if not key_used(run, known):
        return NO_KEY
    now = _settings(run) or {}
    if now.get("pubkeyauthentication") == "no":
        return NO_KEYS_ALLOWED
    if now.get("passwordauthentication") == now.get("kbdinteractiveauthentication") == "no":
        return ""
    separation.mkdir(mode=0o755, exist_ok=True)  # `sshd -t` needs it where ssh starts on demand
    drop_in.parent.mkdir(parents=True, exist_ok=True)
    drop_in.write_text(SETTINGS)
    drop_in.chmod(0o644)
    why = ""
    try:
        if run(["sshd", "-t"]).returncode != 0:
            why = BROKEN
        else:
            after = _settings(run) or {}
            if not (
                after.get("passwordauthentication") == "no"
                and after.get("kbdinteractiveauthentication") == "no"
                and after.get("pubkeyauthentication") != "no"
            ):
                why = NOT_USED
    finally:
        if why:
            _restore(drop_in, before)
    if not why:
        _reload(run)
    return why


def _restore(drop_in: Path, before: str | None) -> None:
    if before is None:
        drop_in.unlink(missing_ok=True)
    else:
        drop_in.write_text(before)


def refusal(why: str) -> str:
    """The plain sentence for one of the words above."""
    said = {
        NO_KEY: trn(
            "Nothing was changed: no one has signed in to this host over SSH with a key in "
            "the last {days} day, so turning passwords off could lock everyone out. Sign in "
            "with your key once, then try again.",
            "Nothing was changed: no one has signed in to this host over SSH with a key in "
            "the last {days} days, so turning passwords off could lock everyone out. Sign in "
            "with your key once, then try again.",
            by="days",
            days=DAYS,
        ),
        NO_KEYS_ALLOWED: tr(
            "Nothing was changed: SSH on this host does not accept keys "
            "(PubkeyAuthentication no), so turning passwords off would lock everyone out."
        ),
        NOT_USED: tr(
            "Nothing was changed: SSH does not use OpsTend's file, because another setting "
            "comes first or the folder sshd_config.d is not read."
        ),
        BROKEN: tr(
            "Nothing was changed: SSH does not accept its configuration with OpsTend's file."
        ),
    }
    return str(said.get(why, why))


def main() -> int:
    print(json.dumps({"refused": keys_only()}))
    return 0
