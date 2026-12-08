"""What the built-in lookup keeps between runs, so that it asks the public services
for as little as possible.

* OSV entries by id, valid as long as osv.dev reports the same `modified` time.
* The CISA KEV catalog with its ETag, for conditional requests.
* EPSS scores per CVE, for a day.

One SQLite file in the node's data directory, on the node that scans (the leader). It is
not replicated: it holds nothing that cannot be downloaded again, and megabytes of it
have no place in the cluster's log. Entries nobody used for two weeks are dropped. The
demo and tests keep it in memory only.

It is a database and not one document on purpose: the entries of a distribution name
every package of every release, so a few thousand of them are over a hundred megabytes
as text and more than a gigabyte as objects. Only the entries a run asks for are read, one
at a time, so what the process holds does not grow with what is kept.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("opstend.security")

UNUSED_AFTER = 14 * 86400.0
MAX_ENTRIES = 60_000
OLD_FILE = "vulnerabilities.json"  # up to 1.9: the whole cache as one document


class Cache:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.hits = 0
        self.misses = 0
        self._db = self._open(path)

    def _open(self, path: Path | None) -> sqlite3.Connection:
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            # The earlier format was read as a whole; nothing in it is lost that
            # cannot be downloaded again, and loading it is what used the memory.
            with contextlib.suppress(OSError):
                path.with_name(OLD_FILE).unlink()
        db = sqlite3.connect(
            ":memory:" if path is None else str(path),
            timeout=30,
            check_same_thread=False,
            isolation_level=None,
        )
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute(
            "CREATE TABLE IF NOT EXISTS osv (id TEXT PRIMARY KEY, modified TEXT NOT NULL, "
            "used REAL NOT NULL, doc TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS epss (cve TEXT PRIMARY KEY, score REAL NOT NULL, "
            "at REAL NOT NULL)"
        )
        db.execute("CREATE TABLE IF NOT EXISTS kev (k INTEGER PRIMARY KEY, doc TEXT NOT NULL)")
        return db

    def close(self) -> None:
        self._db.close()

    # -- OSV entries -----------------------------------------------------

    def vuln(self, vuln_id: str, modified: str) -> dict[str, Any] | None:
        """The kept entry, if osv.dev still reports the same `modified` time for it."""
        row = self._db.execute("SELECT modified, doc FROM osv WHERE id=?", (vuln_id,)).fetchone()
        if row is None or not modified or row[0] != modified:
            self.misses += 1
            return None
        self._db.execute("UPDATE osv SET used=? WHERE id=?", (time.time(), vuln_id))
        self.hits += 1
        doc: dict[str, Any] = json.loads(row[1])
        return doc

    def set_vuln(self, vuln_id: str, modified: str, doc: dict[str, Any]) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO osv(id, modified, used, doc) VALUES(?,?,?,?)",
            (vuln_id, modified, time.time(), json.dumps(doc, separators=(",", ":"))),
        )

    def entries(self) -> int:
        """How many OSV entries are kept."""
        return int(self._db.execute("SELECT COUNT(*) FROM osv").fetchone()[0])

    # -- KEV -------------------------------------------------------------

    def kev(self) -> dict[str, Any] | None:
        row = self._db.execute("SELECT doc FROM kev WHERE k=1").fetchone()
        kept = json.loads(row[0]) if row else None
        return kept if isinstance(kept, dict) and "ids" in kept and "at" in kept else None

    def set_kev(self, ids: list[str], etag: str, at: float) -> None:
        doc = json.dumps({"ids": ids, "etag": etag, "at": at}, separators=(",", ":"))
        self._db.execute("INSERT OR REPLACE INTO kev(k, doc) VALUES(1, ?)", (doc,))

    # -- EPSS ------------------------------------------------------------

    def epss(self, cve: str, not_before: float) -> float | None:
        """The kept score (-1: FIRST has none), or None when it must be asked for."""
        row = self._db.execute("SELECT score, at FROM epss WHERE cve=?", (cve,)).fetchone()
        if row is None or row[1] < not_before:
            return None
        return float(row[0])

    def set_epss(self, scores: dict[str, float], at: float) -> None:
        self._db.executemany(
            "INSERT OR REPLACE INTO epss(cve, score, at) VALUES(?,?,?)",
            [(cve, score, at) for cve, score in scores.items()],
        )

    # -- keeping ---------------------------------------------------------

    def save(self) -> None:
        """Drop what nobody used for two weeks, and what exceeds the limit (the most
        recently used entries stay). Everything else is already in the file."""
        now = time.time()
        try:
            self._db.execute("DELETE FROM osv WHERE ? - used >= ?", (now, UNUSED_AFTER))
            self._db.execute("DELETE FROM epss WHERE ? - at >= ?", (now, UNUSED_AFTER))
            self._db.execute(
                "DELETE FROM osv WHERE id IN "
                "(SELECT id FROM osv ORDER BY used DESC LIMIT -1 OFFSET ?)",
                (MAX_ENTRIES,),
            )
        except sqlite3.Error as exc:
            log.warning("the vulnerability cache was not tidied: %s", exc)
