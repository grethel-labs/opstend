"""Complete AppArmor profiles that a distribution ships too narrow for its own tools.

Ubuntu 26.04 confines `who` (uutils coreutils) with a profile that does not let it read
the user database (`/etc/nsswitch.conf`, `/etc/passwd`). Ubuntu's own programs run `who`
as root: the login message (landscape-sysinfo, on an SSH login) and needrestart (after a
package installation). Each run leaves denials in the kernel log - also when OpsTend logs
in to add the host or installs updates, although OpsTend never runs `who` itself.

The agent adds the missing read rules through the profile's own extension point,
`/etc/apparmor.d/local/<profile>`, and loads the profile again. The profile stays in force
and still refuses everything else; the distribution's file is not touched, so a fixed
profile from a later package update takes over, and this module then leaves it alone.
Only read rules from AppArmor's own abstractions are added: never capabilities, network
access, writes or execution.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

APPARMOR_DIR = Path("/etc/apparmor.d")
APPARMOR_ENABLED = Path("/sys/module/apparmor/parameters/enabled")
MARK = "# Added by OpsTend"


@dataclass(frozen=True)
class Completion:
    profile: str  # file name under /etc/apparmor.d
    abstraction: str  # the abstraction under /etc/apparmor.d/abstractions it lacks
    covered_by: str  # text in a profile that already grants it
    why: str

    @property
    def rules(self) -> str:
        return f"include <abstractions/{self.abstraction}>\n"

    @property
    def block(self) -> str:
        return f"{MARK} ({self.why}).\n{self.rules}"


COMPLETIONS = (
    Completion(
        "who",
        "nameservice-strict",
        "<abstractions/nameservice",
        "who looks up user names; Ubuntu 26.04's profile does not let it read the user "
        "database, so the login message and needrestart leave denials in the kernel log",
    ),
)


def _load(argv: list[str]) -> None:
    parser = shutil.which(argv[0], path="/usr/sbin:/sbin:/usr/bin:/bin") or argv[0]
    subprocess.run([parser, *argv[1:]], check=True, capture_output=True, timeout=60)


def _read(path: Path) -> str | None:
    """The file's text, None when there is none. Never follows a link."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, encoding="utf-8") as fh:
        return fh.read()


def _write(path: Path, text: str) -> None:
    """Only root reads profiles (apparmor_parser): a new file is root's alone, an
    existing one keeps its mode."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def _complete(
    completion: Completion, apparmor_dir: Path, load: Callable[[list[str]], None]
) -> str | None:
    profile = apparmor_dir / completion.profile
    if (
        not profile.is_file()
        or not (apparmor_dir / "abstractions" / completion.abstraction).exists()
    ):
        return None
    shipped = profile.read_text(encoding="utf-8", errors="replace")
    if f"include if exists <local/{completion.profile}>" not in shipped:
        return None
    if completion.covered_by in shipped:
        return None
    local = apparmor_dir / "local" / completion.profile
    if local.is_symlink() or (local.exists() and not local.is_file()):
        return f"AppArmor profile {completion.profile} left as it was: its local file is not a plain file"
    try:
        before = _read(local)
    except OSError as exc:  # a link put in place meanwhile, or unreadable
        log.warning("could not read %s: %s", local, exc)
        return f"AppArmor profile {completion.profile} left as it was: its local file is not a plain file"
    if before is not None and (completion.rules in before or completion.covered_by in before):
        return None
    kept = before or ""
    joined = kept + ("\n" if kept and not kept.endswith("\n") else "") + completion.block
    try:
        _write(local, joined)
        load(["apparmor_parser", "--replace", str(profile)])
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("AppArmor refused the addition to %s: %s", profile, exc)
        try:
            if before is None:
                local.unlink(missing_ok=True)
            else:
                _write(local, before)
        except OSError as undo:
            log.warning("could not take back the addition to %s: %s", local, undo)
        return (
            f"AppArmor profile {completion.profile} left as it was: the parser refused the addition"
        )
    return f"AppArmor profile {completion.profile} completed"


def complete_profiles(
    apparmor_dir: Path = APPARMOR_DIR,
    enabled: Path = APPARMOR_ENABLED,
    load: Callable[[list[str]], None] = _load,
) -> list[str]:
    """Add what each known-incomplete profile lacks; what was done, one line each.
    Nothing where AppArmor is off, the profile is missing or already complete."""
    try:
        if not enabled.read_text().startswith("Y"):
            return []
    except OSError:
        return []
    done = []
    for completion in COMPLETIONS:
        said = _complete(completion, apparmor_dir, load)
        if said:
            done.append(said)
    return done
