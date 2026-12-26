"""Append-only audit log with a hash chain.

Each entry includes the hash of the previous one. Editing or removing an
entry breaks the chain, which `verify()` detects.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

GENESIS = "0" * 64
BATCH = 2000  # rows read under the lock at a time: writing goes on in between


class Moved(RuntimeError):
    """The log is no longer what a part of it was taken from; nothing was removed."""


def _year_of(at: str) -> int:
    return datetime.fromisoformat(at).year


def _digest(prev: str, record: dict[str, Any]) -> str:
    body = json.dumps(record, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{prev}\n{body}".encode()).hexdigest()


class AuditLog:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS audit (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
                actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL,
                job_id TEXT, outcome TEXT NOT NULL, detail TEXT NOT NULL,
                prev TEXT NOT NULL, hash TEXT NOT NULL)"""
        )
        self._listeners: list[Callable[[dict[str, Any]], None]] = []

    def subscribe(self, listener: Callable[[dict[str, Any]], None]) -> None:
        self._listeners.append(listener)

    def record(
        self,
        actor: str,
        action: str,
        target: str,
        outcome: str = "ok",
        job_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            entry = self._append(actor, action, target, outcome, job_id, detail)
        self._tell(entry)
        return entry

    def _append(
        self,
        actor: str,
        action: str,
        target: str,
        outcome: str,
        job_id: str | None,
        detail: dict[str, Any] | None,
    ) -> dict[str, Any]:
        row = self._db.execute("SELECT hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        prev = row[0] if row else self._anchor()
        entry: dict[str, Any] = {
            "at": datetime.now(UTC).isoformat(),
            "actor": actor,
            "action": action,
            "target": target,
            "job_id": job_id,
            "outcome": outcome,
            "detail": detail or {},
        }
        digest = _digest(prev, entry)
        cur = self._db.execute(
            "INSERT INTO audit(at,actor,action,target,job_id,outcome,detail,prev,hash) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (
                entry["at"],
                actor,
                action,
                target,
                job_id,
                outcome,
                json.dumps(entry["detail"], sort_keys=True),
                prev,
                digest,
            ),
        )
        return {"seq": cur.lastrowid, **entry, "hash": digest}

    def _tell(self, entry: dict[str, Any]) -> None:
        for listener in list(self._listeners):
            listener(entry)

    def _anchor(self) -> str:
        """What the oldest entry here follows: the start, or the last one that was moved
        out or left out of a restored copy."""
        if self._db.execute("SELECT name FROM sqlite_master WHERE name='anchor'").fetchone():
            row = self._db.execute("SELECT hash FROM anchor").fetchone()
            if row:
                return str(row[0])
        return GENESIS

    def finished_year(self, now: datetime | None = None) -> int | None:
        """The year of the oldest entry, when that year is over."""
        with self._lock:
            row = self._db.execute("SELECT at FROM audit ORDER BY seq LIMIT 1").fetchone()
        year = _year_of(row[0]) if row else None
        return year if year is not None and year < (now or datetime.now(UTC)).year else None

    def segment(self, year: int) -> tuple[list[list[Any]], bool]:
        """The unbroken start of the log up to the end of `year`, and whether entries of
        that time also stand behind a later one (they are left for the next file)."""
        found: list[list[Any]] = []
        for row in self._rows():
            if _year_of(row[1]) <= year:
                found.append(row)
                continue
            with self._lock:
                later = self._db.execute(
                    "SELECT 1 FROM audit WHERE seq > ? AND at < ? LIMIT 1",
                    (row[0], f"{year + 1}-01-01"),
                ).fetchone()
            return found, later is not None
        return found, False

    def trim(
        self,
        rows: list[list[Any]],
        actor: str,
        detail: dict[str, Any],
        *,
        job_id: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Remove `rows`, the start of this log as `segment` gave it, and write down that
        it was done, in one step. Refuses (`Moved`) when the log no longer starts like
        that, or one of them is of the running year."""
        running = (now or datetime.now(UTC)).year
        follows, last, ends = rows[0][8], rows[-1][0], rows[-1][9]
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                held = self._db.execute("SELECT at,hash FROM audit WHERE seq<=?", (last,))
                there = held.fetchall()
                newest = self._db.execute("SELECT hash FROM audit WHERE seq=?", (last,)).fetchone()
                if (
                    self._anchor() != follows
                    or newest != (ends,)
                    or len(there) != len(rows)
                    or any(_year_of(at) >= running for at, _hash in there)
                ):
                    raise Moved("the log does not start like the part that was written out")
                note = self._append(actor, "audit.archived", "audit", "ok", job_id, detail)
                self._db.execute("CREATE TABLE IF NOT EXISTS anchor (hash TEXT NOT NULL)")
                self._db.execute("DELETE FROM anchor")
                self._db.execute("INSERT INTO anchor VALUES(?)", (ends,))
                self._db.execute("DELETE FROM audit WHERE seq<=?", (last,))
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
        self._tell(note)

    def entries(
        self, limit: int = 200, target: str | None = None, job_id: str | None = None
    ) -> list[dict[str, Any]]:
        query = "SELECT seq,at,actor,action,target,job_id,outcome,detail,hash FROM audit"
        clauses: list[str] = []
        params: list[Any] = []
        if target:
            clauses.append("target LIKE ?")
            params.append(f"{target}%")
        if job_id:
            clauses.append("job_id = ?")
            params.append(job_id)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY seq DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._db.execute(query, params).fetchall()
        keys = ("seq", "at", "actor", "action", "target", "job_id", "outcome", "detail", "hash")
        out = []
        for r in rows:
            item = dict(zip(keys, r, strict=True))
            item["detail"] = json.loads(item["detail"])
            out.append(item)
        return out

    def verify(self) -> bool:
        with self._lock:
            prev = self._anchor()
        return chain_holds(self._rows(), prev)

    def _rows(self, after: int = 0) -> Iterator[list[Any]]:
        """Every entry after `after`, oldest first. The log only grows, so what is read
        in batches is one state of it."""
        while True:
            with self._lock:
                rows = self._db.execute(
                    "SELECT seq,at,actor,action,target,job_id,outcome,detail,prev,hash "
                    "FROM audit WHERE seq > ? ORDER BY seq LIMIT ?",
                    (after, BATCH),
                ).fetchall()
            yield from (list(r) for r in rows)
            if len(rows) < BATCH:
                return
            after = rows[-1][0]

    def size(self) -> int:
        with self._lock:
            return int(self._db.execute("PRAGMA page_count").fetchone()[0]) * int(
                self._db.execute("PRAGMA page_size").fetchone()[0]
            )

    def export(self, limit: int) -> bytes:
        return self.export_cut(limit)[0]

    def export_cut(self, limit: int) -> tuple[bytes, bool]:
        """The entries, compressed, one a line: all of them, or the newest `limit` bytes
        (uncompressed) if there are more. The first line's `prev` says what it follows."""
        kept, after = 0, 0
        with self._lock:
            sizes = self._db.execute(
                "SELECT seq, length(at)+length(actor)+length(action)+length(target)"
                "+length(detail)+200 FROM audit ORDER BY seq DESC"
            )
            for seq, size in sizes:
                kept += size
                if kept > limit:
                    after = seq
                    break
        out = io.BytesIO()
        with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as packed:
            for row in self._rows(after):
                packed.write(json.dumps(row).encode() + b"\n")
        return out.getvalue(), after > 0

    def load(self, rows: Iterable[list[Any]]) -> None:
        """Fill an empty log with entries from `export`, numbers and hashes as they were."""
        with self._lock:
            self._db.execute("BEGIN")
            first = True
            for row in rows:
                if first and row[8] != GENESIS:  # older entries are not in it
                    self._db.execute("CREATE TABLE anchor (hash TEXT NOT NULL)")
                    self._db.execute("INSERT INTO anchor VALUES(?)", (row[8],))
                first = False
                self._db.execute(
                    "INSERT INTO audit(seq,at,actor,action,target,job_id,outcome,detail,prev,hash) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    row,
                )
            self._db.execute("COMMIT")

    def head(self) -> tuple[int, str]:
        """The number and hash of the newest entry."""
        with self._lock:
            row = self._db.execute(
                "SELECT seq,hash FROM audit ORDER BY seq DESC LIMIT 1"
            ).fetchone()
        return (int(row[0]), str(row[1])) if row else (0, GENESIS)

    def close(self) -> None:
        with self._lock:
            self._db.close()


def read_export(packed: bytes) -> Iterator[list[Any]]:
    with gzip.GzipFile(fileobj=io.BytesIO(packed)) as lines:
        for line in lines:
            yield json.loads(line)


def chain_holds(rows: Iterable[list[Any]], prev: str | None = None) -> bool:
    """Whether every entry follows the one before; `prev`: what the first one must follow
    (None: whatever it says it follows)."""
    for _seq, at, actor, action, target, job_id, outcome, detail, stored_prev, digest in rows:
        record = {
            "at": at,
            "actor": actor,
            "action": action,
            "target": target,
            "job_id": job_id,
            "outcome": outcome,
            "detail": json.loads(detail),
        }
        prev = stored_prev if prev is None else prev
        if stored_prev != prev or _digest(prev, record) != digest:
            return False
        prev = digest
    return True


# One finished year of one controller's log, moved out as a file of its own: gzip, one
# JSON object a line; the first line says what the file is and what it follows.
YEAR_FORMAT = 1
YEAR_NAME = re.compile(r"opstend-audit-[A-Za-z0-9._-]{1,80}-\d{4}-[0-9a-f]{12}\.jsonl\.gz")
_FIELDS = ("seq", "at", "actor", "action", "target", "job_id", "outcome", "detail", "prev", "hash")


def year_name(node: str, year: int, ends: str) -> str:
    return f"opstend-audit-{re.sub(r'[^A-Za-z0-9._-]', '-', node)[:80]}-{year}-{ends[:12]}.jsonl.gz"


def pack_year(rows: list[list[Any]], node: str, year: int) -> bytes:
    """The same rows always give the same bytes."""
    head = {
        "opstend_audit_log": YEAR_FORMAT,
        "node": node,
        "year": year,
        "entries": len(rows),
        "first": rows[0][0],
        "last": rows[-1][0],
        "follows": rows[0][8],
        "ends": rows[-1][9],
    }
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as packed:
        packed.write(json.dumps(head).encode() + b"\n")
        for row in rows:
            item = dict(zip(_FIELDS, row, strict=True))
            item["detail"] = json.loads(item["detail"])
            packed.write(json.dumps(item).encode() + b"\n")
    return out.getvalue()


def check_year(packed: bytes) -> dict[str, Any]:
    """The first line of a year's file, once every entry in it follows the one before and
    the file is whole. Raises `ValueError`."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(packed)) as lines:
            head = json.loads(next(iter(lines)))
            rows = []
            for line in lines:
                item = json.loads(line)
                item["detail"] = json.dumps(item["detail"])
                rows.append([item[k] for k in _FIELDS])
        whole = (
            head["opstend_audit_log"] == YEAR_FORMAT
            and len(rows) == head["entries"]
            and bool(rows)
            and rows[-1][9] == head["ends"]
            and chain_holds(rows, head["follows"])
        )
    except (OSError, EOFError, KeyError, TypeError, StopIteration) as exc:
        raise ValueError("this is not a whole file of the audit log") from exc
    if not whole:
        raise ValueError("the chain of this file of the audit log does not hold")
    return dict(head)


TOOL_CALL = "ai.tool"
TOOLS_USED = "ai.tools"


def condensed(entries: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """The newest `limit` entries (newest first) as the dashboard shows them: the tool
    calls of one Zorec answer, or calls of an AI program one after another, as one entry
    ("Zorec used 6 tools"). The log itself keeps every call."""
    out: list[dict[str, Any]] = []
    for entry in entries:
        if entry["action"] != TOOL_CALL:
            if len(out) == limit:
                break
            out.append(entry)
            continue
        answer = (entry.get("detail") or {}).get("answer", "")
        tool = str(entry["target"]).removeprefix("tool/")
        last = out[-1] if out else None
        if (
            last is not None
            and last["action"] == TOOLS_USED
            and last["actor"] == entry["actor"]
            and last["detail"]["answer"] == answer
        ):
            last["detail"]["count"] += 1
            last["detail"]["tools"].append(tool)
            if entry["outcome"] != "ok":
                last["outcome"] = entry["outcome"]
            continue
        if len(out) == limit:
            break
        out.append(
            {
                **entry,
                "action": TOOLS_USED,
                "detail": {"answer": answer, "count": 1, "tools": [tool]},
            }
        )
    for entry in out:
        if entry["action"] == TOOLS_USED:
            _describe(entry)
    return out


def _describe(entry: dict[str, Any]) -> None:
    from opstend.i18n import trn

    detail = entry["detail"]
    count = detail["count"]
    detail["title"] = (
        trn("Zorec used {count} tool", "Zorec used {count} tools", count=count)
        if str(entry["actor"]).startswith("zorec:")
        else trn("An AI program used {count} tool", "An AI program used {count} tools", count=count)
    )
    # Oldest first, each once.
    names = list(dict.fromkeys(reversed(detail["tools"])))
    detail["tools"] = names
    entry["target"] = ", ".join(names[:3]) + (" …" if len(names) > 3 else "")
