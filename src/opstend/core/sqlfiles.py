"""What OpsTend does with its database files so that a deleted value does not stay in them.

`secure_delete` clears deleted rows as they go; the write-ahead log still holds the pages
as they were until it is emptied (`empty_log`); and what was deleted before that setting
goes by rewriting the file once (`vacuum_once`).
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
import threading
from contextlib import AbstractContextManager
from pathlib import Path

log = logging.getLogger("opstend")

CLEARED = 1  # `PRAGMA user_version`: nothing deleted is left from before `secure_delete`


def open_cleared(db: sqlite3.Connection) -> None:
    """Right after opening: clear what is deleted from now on."""
    db.execute("PRAGMA secure_delete=ON")
    if db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0:
        db.execute(f"PRAGMA user_version={CLEARED}")  # a new file has nothing to rewrite


def empty_log(db: sqlite3.Connection, lock: AbstractContextManager[object]) -> None:
    """Move the write-ahead log into the file and empty it."""
    with lock:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def rewrite(db: sqlite3.Connection, lock: AbstractContextManager[object]) -> None:
    """Rewrite the file, so that nothing deleted lingers in it. A rewrite cut off in the
    middle leaves the file as it was, and it stays marked as due."""
    with lock:
        db.execute("PRAGMA user_version=0")
        db.execute("VACUUM")
        db.execute(f"PRAGMA user_version={CLEARED}")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def vacuum_once(
    db: sqlite3.Connection, lock: threading.Lock | AbstractContextManager[object], path: str | Path
) -> bool | None:
    """`rewrite` a file written before deleted rows were cleared, once; whether it did.
    Only with room for twice the file; None: no room, or it failed - try later."""
    if str(path) == ":memory:":
        return False
    with lock:
        if db.execute("PRAGMA user_version").fetchone()[0] >= CLEARED:
            return False
    try:
        size = sum(
            Path(f"{path}{s}").stat().st_size for s in ("", "-wal") if Path(f"{path}{s}").exists()
        )
        if shutil.disk_usage(Path(path).parent).free < 2 * size:
            log.warning("not enough room to clear deleted values out of %s yet", path)
            return None
        rewrite(db, lock)
    except (OSError, sqlite3.Error):
        log.warning("could not clear deleted values out of %s yet", path, exc_info=True)
        return None
    return True
