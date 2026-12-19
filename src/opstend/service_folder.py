"""Files root writes into a folder the service user owns (the data directory).

If the service user were taken over, it could leave a symbolic link where root later
writes, and root would then write, hand over or remove a file of the attacker's choice
(`/etc/passwd`, `/etc`). So root never follows a link there: it opens each folder
without following links and works relative to that open folder, creates files new
(``O_EXCL``), and sets owner and rights on the open file, never by path.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import stat
from pathlib import Path
from types import TracebackType

FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class Unsafe(Exception):
    """A link or a stranger's file where root is about to write."""


def _trusted_above(path: str) -> None:
    """Every folder above `path` belongs to root (or to whoever runs this) and nobody
    else may rename what is in it, so no link on the way can be swapped."""
    trusted = {0, os.getuid()}
    parent = os.path.dirname(path)
    while True:
        found = os.lstat(parent)
        mode = found.st_mode
        if (
            not stat.S_ISDIR(mode)
            or found.st_uid not in trusted
            or (mode & 0o022 and not mode & stat.S_ISVTX)
        ):
            raise Unsafe(f"{parent} may be changed by another user")
        if parent == "/":
            return
        parent = os.path.dirname(parent)


class Folder:
    """An open folder; what root creates in it belongs to the folder's owner."""

    def __init__(self, fd: int, uid: int, gid: int, path: str) -> None:
        self.fd, self.uid, self.gid, self.path = fd, uid, gid, path

    @classmethod
    def data_dir(cls, path: str | Path) -> Folder:
        """The data directory. Its configured path may be a link, made by root; above
        it, only folders nobody else may change."""
        real = os.path.realpath(path)
        _trusted_above(real)
        try:
            fd = os.open(real, FOLDER)
        except OSError as exc:
            raise Unsafe(f"{real} is not a folder: {exc.strerror}") from exc
        found = os.fstat(fd)
        return cls(fd, found.st_uid, found.st_gid, real)

    def folder(self, name: str, mode: int = 0o700) -> Folder:
        """A folder in this one, made if missing: never a link, never someone else's."""
        with contextlib.suppress(FileExistsError):
            os.mkdir(name, mode, dir_fd=self.fd)
        where = f"{self.path}/{name}"
        try:
            fd = os.open(name, FOLDER, dir_fd=self.fd)
        except OSError as exc:
            raise Unsafe(f"{where} is a link or not a folder") from exc
        try:
            found = os.fstat(fd)
            if not stat.S_ISDIR(found.st_mode) or found.st_uid not in (self.uid, 0):
                raise Unsafe(f"{where} belongs to someone else")
            os.fchown(fd, self.uid, self.gid)
            os.fchmod(fd, mode)
        except BaseException:
            os.close(fd)
            raise
        return Folder(fd, self.uid, self.gid, where)

    def write_new(self, name: str, data: bytes, mode: int = 0o600) -> None:
        """A new file; a file or link of that name already there is an error."""
        fd = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=self.fd
        )
        try:
            os.fchown(fd, self.uid, self.gid)
            os.fchmod(fd, mode)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
        finally:
            os.close(fd)

    def put(self, name: str, data: bytes, mode: int = 0o600) -> None:
        """Write a file whole under its name, replacing what was there (also a link,
        never what it points to)."""
        scratch = f".{name}.{secrets.token_hex(4)}.new"
        self.write_new(scratch, data, mode)
        try:
            self.replace(scratch, name)
        except BaseException:
            self.unlink(scratch, missing_ok=True)
            raise

    def replace(self, source: str, target: str) -> None:
        os.replace(source, target, src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def unlink(self, name: str, missing_ok: bool = False) -> None:
        try:
            os.unlink(name, dir_fd=self.fd)
        except FileNotFoundError:
            if not missing_ok:
                raise

    def exists(self, name: str) -> bool:
        try:
            os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return True

    def read(self, name: str, limit: int = 1 << 20) -> bytes | None:
        """A plain file in this folder, or None (missing, a link, a pipe ...)."""
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        except OSError:
            return None
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            data = b""
            while len(data) < limit and (part := os.read(fd, limit - len(data))):
                data += part
            return data
        finally:
            os.close(fd)

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def __enter__(self) -> Folder:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def no_links(root: str | Path, names: list[str], owner: int) -> None:
    """Refuse a link, or a file of another user, at these names in `root` or anywhere
    below them: root is about to write there by path."""
    base = Path(root)
    for name in names:
        top = base / name
        if not os.path.lexists(top):
            continue
        for path in [top, *(top.rglob("*") if top.is_dir() and not top.is_symlink() else [])]:
            found = path.lstat()
            if stat.S_ISLNK(found.st_mode):
                raise Unsafe(f"{path} is a link; remove it before going on")
            if found.st_uid not in (owner, 0):
                raise Unsafe(f"{path} belongs to someone else")
