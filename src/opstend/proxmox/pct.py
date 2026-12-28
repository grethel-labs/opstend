"""What `pct` needs around it when a program that keeps its files to itself calls it."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator
from pathlib import Path


@contextlib.contextmanager
def usual_umask() -> Iterator[None]:
    """The umask a shell has, for making what a guest must reach: its users are ordinary
    users to the server. What holds secrets is written with its own mode."""
    before = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(before)


@contextlib.contextmanager
def open_to_guest(lxc_dir: Path, vmid: int) -> Iterator[None]:
    """For `pct create` and `pct restore` of an unprivileged container. pct makes
    `<lxc_dir>/<vmid>`, where it mounts the new root file system, with the caller's umask
    and unpacks there as the container's root, which is an ordinary user to the server.
    Under the agent's umask 0077 that user cannot enter, and the folder stays behind and
    spoils the number for later tries. The usual umask is set for this call only."""
    left = lxc_dir / str(vmid)
    if left.is_dir() and not left.stat().st_mode & 0o001:
        left.chmod(0o755)
    with usual_umask():
        yield
