"""Where the root agent keeps files of its own, next to the names commands give them.

The folders lie beside the service's data folder, not in it, and belong to root. A leading
controller names the source of a build as it always has (`agent_rules.BUILD_ROOT`), so hosts
and controllers of different versions understand each other; the agent of each host puts its
own folder in its place.
"""

from __future__ import annotations

import contextlib
import os
import shutil
from collections.abc import Iterator

from opstend import agent_rules

BUILDS = "/var/lib/opstend-builds"
# Where versions before this one kept them. What an update found there is removed.
FORMER_BUILDS = agent_rules.BUILD_ROOT
_FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def with_own_folders(argv: list[str]) -> list[str]:
    """A `podman build` the rules accepted, with this host's folder for its source."""
    if argv[:2] != ["podman", "build"]:
        return argv
    named, own = f"{agent_rules.BUILD_ROOT}/", f"{BUILDS}/"
    out = []
    for arg in argv:
        option = "--file=" if arg.startswith("--file=") else ""
        path = arg.removeprefix(option)
        if path.startswith(named):
            path = own + path.removeprefix(named)
        out.append(option + path)
    return out


@contextlib.contextmanager
def ready(argv: list[str]) -> Iterator[list[str]]:
    """`argv`, which the rules accepted, as it is run here. The archive of an image for the
    scanner is a new file the agent makes, for root alone (the scanner runs as root), and
    Podman writes into that file."""
    if argv[:3] != ["podman", "image", "save"]:
        yield with_own_folders(argv)
        return
    option = "--output="
    path = next(a for a in argv if a.startswith(option)).removeprefix(option)
    folder, name = os.path.split(path)
    try:
        inside = os.open(folder, _FOLDER)
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
            made = os.open(name, flags, 0o600, dir_fd=inside)
        finally:
            os.close(inside)
    except OSError as exc:
        raise agent_rules.refuse(
            f"the archive for the scanner could not be made: {exc.strerror}"
        ) from exc
    try:
        file = f"{option}/proc/{os.getpid()}/fd/{made}"
        yield [file if a.startswith(option) else a for a in argv]
    finally:
        os.close(made)


def drop_former_builds(former: str = FORMER_BUILDS) -> None:
    """Remove the sources an earlier version left. The folder above belongs to the service:
    no link is followed, and what cannot be removed stays."""
    parent, name = os.path.split(former)
    with contextlib.suppress(OSError):
        above = os.open(parent, _FOLDER)
        try:
            shutil.rmtree(name, dir_fd=above)
        finally:
            os.close(above)
