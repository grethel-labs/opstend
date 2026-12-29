"""Versioned document store on SQLite.

The controller applies committed log entries to this store. Every node keeps
a full copy, so any voter can take over when the leader fails. Writes use
optimistic concurrency: a caller that read version N can only write N + 1.
"""

from __future__ import annotations

import builtins
import copy
import json
import sqlite3
import threading
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel

from opstend.core import sqlfiles

DATA_KEY_META = "datakey"  # which key secrets are sealed with (see secrets)


class StaleKey(ValueError):
    """A secret sealed with a key that was replaced."""


class ConflictError(RuntimeError):
    """The document changed since the caller read it."""


def _own[M: BaseModel](model: M) -> M:
    """A copy that shares nothing that can be changed with the model."""
    mutable = (dict, builtins.list, set, BaseModel)
    held = {k: copy.deepcopy(v) for k, v in model.__dict__.items() if v and isinstance(v, mutable)}
    return model.model_copy(update=held)


# The fields of a job the database keeps an index of, so that the history of one thing, or
# what is not over, is read without the rest: the statement that makes the index, the one
# that asks it for a value and the one that asks it for several. Written out, because SQLite
# uses an index on an expression only for a question that says the very same expression.
_INDEXED = {
    ("job", "target"): (
        "CREATE INDEX IF NOT EXISTS docs_job_target "
        "ON docs(COALESCE(json_extract(data,'$.target'),'')) WHERE kind='job'",
        "SELECT data FROM docs INDEXED BY docs_job_target "
        "WHERE kind='job' AND COALESCE(json_extract(data,'$.target'),'')=? ORDER BY id",
        "SELECT data FROM docs INDEXED BY docs_job_target WHERE kind='job' "
        "AND COALESCE(json_extract(data,'$.target'),'') IN (SELECT value FROM json_each(?)) "
        "ORDER BY id",
    ),
    ("job", "idempotency_key"): (
        "CREATE INDEX IF NOT EXISTS docs_job_key "
        "ON docs(COALESCE(json_extract(data,'$.idempotency_key'),'')) WHERE kind='job'",
        "SELECT data FROM docs INDEXED BY docs_job_key "
        "WHERE kind='job' AND COALESCE(json_extract(data,'$.idempotency_key'),'')=? ORDER BY id",
        "SELECT data FROM docs INDEXED BY docs_job_key WHERE kind='job' "
        "AND COALESCE(json_extract(data,'$.idempotency_key'),'') IN (SELECT value FROM json_each(?)) "
        "ORDER BY id",
    ),
    ("job", "state"): (
        "CREATE INDEX IF NOT EXISTS docs_job_state "
        "ON docs(COALESCE(json_extract(data,'$.state'),'')) WHERE kind='job'",
        "SELECT data FROM docs INDEXED BY docs_job_state "
        "WHERE kind='job' AND COALESCE(json_extract(data,'$.state'),'')=? ORDER BY id",
        "SELECT data FROM docs INDEXED BY docs_job_state WHERE kind='job' "
        "AND COALESCE(json_extract(data,'$.state'),'') IN (SELECT value FROM json_each(?)) "
        "ORDER BY id",
    ),
}


def _sharing_texts[M: BaseModel](models: list[M]) -> list[M]:
    """`models`, with equal texts held once: many findings say the same words."""
    texts: dict[str, str] = {}
    for model in models:
        held = model.__dict__
        for name, value in held.items():
            if type(value) is str:
                held[name] = texts.setdefault(value, value)
    return models


class Store:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self._path = str(path)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self._path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        sqlfiles.open_cleared(self._db)
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS docs (
                kind TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
                data TEXT NOT NULL, PRIMARY KEY (kind, id))"""
        )
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        for create, _one, _several in _INDEXED.values():
            self._db.execute(create)
        self._watch_kinds()

    def _watch_kinds(self) -> None:
        """Count the changes of each kind of document, for `models`. The database counts
        them, so that no way of writing through this connection is missed."""
        self._changes: Counter[str] = Counter()
        self._parsed: dict[tuple[str, type], tuple[tuple[int, int], builtins.list[BaseModel]]] = {}

        def changed(kind: str) -> None:
            self._changes[kind] += 1

        self._db.create_function("opstend_changed", 1, changed)
        for event, row in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
            self._db.execute(
                f"CREATE TEMP TRIGGER opstend_{event.lower()} AFTER {event} ON main.docs "
                f"BEGIN SELECT opstend_changed({row}.kind); END"
            )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    # -- documents -------------------------------------------------------

    def get(self, kind: str, doc_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM docs WHERE kind=? AND id=?", (kind, doc_id)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def version(self, kind: str, doc_id: str) -> int:
        with self._lock:
            row = self._db.execute(
                "SELECT version FROM docs WHERE kind=? AND id=?", (kind, doc_id)
            ).fetchone()
        return int(row[0]) if row else 0

    def list(self, kind: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT data FROM docs WHERE kind=? ORDER BY id", (kind,)
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def models[M: BaseModel](self, kind: str, model: type[M]) -> builtins.list[M]:
        """`list(kind)` read as `model`, parsed once and remembered until a document of
        this kind changes, here or through another connection. Every call gets objects of
        its own, so that nothing a caller does to them is seen by the next one."""
        return [_own(m) for m in self.remembered_never_change(kind, model)]

    def remembered_never_change[M: BaseModel](self, kind: str, model: type[M]) -> builtins.list[M]:
        """The remembered objects of `models` themselves, without the cost of a copy. They
        are shared by everyone who asks: only read and count them, never change one and
        never hand one on. Anything else asks `models`."""
        with self._lock:
            now = self.revision(kind)
            kept = self._parsed.get((kind, model))
            docs = None if kept and kept[0] == now else self.list(kind)
        if kept is None or docs is not None:
            kept = (now, _sharing_texts([model.model_validate(d) for d in docs or []]))
            self._parsed[kind, model] = kept
        return [cast("M", m) for m in kept[1]]

    def revision(self, kind: str) -> tuple[int, int]:
        """A mark of the documents of one kind as they are: another one after any change,
        here or through another connection. It says nothing across a restart."""
        with self._lock:
            other = self._db.execute("PRAGMA data_version").fetchone()[0]
            return int(other), self._changes[kind]

    def where_in(
        self, kind: str, field: str, values: Sequence[str]
    ) -> builtins.list[dict[str, Any]]:
        """The documents of one kind whose field has one of these values; "" also stands
        for a field that is not there. The database picks them: the others are not read."""
        given = json.dumps(list(values))
        with self._lock:
            if indexed := _INDEXED.get((kind, field)):
                rows = self._db.execute(indexed[2], (given,)).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT data FROM docs WHERE kind=? AND COALESCE(json_extract(data, ?), '') "
                    "IN (SELECT value FROM json_each(?)) ORDER BY id",
                    (kind, f"$.{field}", given),
                ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def where(self, kind: str, field: str, value: str) -> builtins.list[dict[str, Any]]:
        """The documents of one kind whose field has this value. The database picks them:
        the others are not read, however many there are. For the fields in `_INDEXED` it
        does not even look at them."""
        with self._lock:
            if indexed := _INDEXED.get((kind, field)):
                rows = self._db.execute(indexed[1], (value,)).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT data FROM docs WHERE kind=? AND json_extract(data, ?)=? ORDER BY id",
                    (kind, f"$.{field}", value),
                ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def put(
        self,
        kind: str,
        doc_id: str,
        data: dict[str, Any] | BaseModel,
        expect_version: int | None = None,
    ) -> int:
        if isinstance(data, BaseModel):
            data = data.model_dump(mode="json")
        payload = json.dumps(data, sort_keys=True, separators=(",", ":"))
        with self.transaction() as db:
            row = db.execute(
                "SELECT version FROM docs WHERE kind=? AND id=?", (kind, doc_id)
            ).fetchone()
            current = int(row[0]) if row else 0
            if expect_version is not None and expect_version != current:
                raise ConflictError(f"{kind}/{doc_id} is at version {current}")
            db.execute(
                "INSERT INTO docs(kind,id,version,data) VALUES(?,?,?,?) "
                "ON CONFLICT(kind,id) DO UPDATE SET version=excluded.version, data=excluded.data",
                (kind, doc_id, current + 1, payload),
            )
        return current + 1

    def delete(self, kind: str, doc_id: str) -> bool:
        with self.transaction() as db:
            cur = db.execute("DELETE FROM docs WHERE kind=? AND id=?", (kind, doc_id))
        return cur.rowcount > 0

    def replace_kind(
        self,
        kind: str,
        docs: dict[str, dict[str, Any]],
        scope: Sequence[str] | None = None,
        keep: Sequence[str] | None = None,
    ) -> None:
        """Replace the documents of one kind, e.g. a fresh inventory snapshot.

        `scope`: only documents of these hosts are replaced (a node reporting its own
        machine). `keep`: documents of these hosts stay (the leader's snapshot of the
        remaining integrations leaves node-reported machines alone).
        """
        from opstend.cluster.remote import scoped

        with self.transaction() as db:
            existing = {
                r[0]: int(r[1])
                for r in db.execute("SELECT id, version FROM docs WHERE kind=?", (kind,))
            }
            for doc_id in set(existing) - set(docs):
                if scope is not None and not scoped(doc_id, scope):
                    continue
                if keep and scoped(doc_id, keep):
                    continue
                db.execute("DELETE FROM docs WHERE kind=? AND id=?", (kind, doc_id))
            for doc_id, data in docs.items():
                payload = json.dumps(data, sort_keys=True, separators=(",", ":"))
                db.execute(
                    "INSERT INTO docs(kind,id,version,data) VALUES(?,?,?,?) "
                    "ON CONFLICT(kind,id) DO UPDATE SET version=excluded.version, "
                    "data=excluded.data",
                    (kind, doc_id, existing.get(doc_id, 0) + 1, payload),
                )

    # -- metadata --------------------------------------------------------

    def meta(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.transaction() as db:
            db.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    # -- replication -----------------------------------------------------

    def apply(self, command: dict[str, Any]) -> Any:
        """Apply one committed log command. Must be deterministic."""
        op = command.get("op")
        if op == "put":
            if command["kind"] == "secret":
                self._sealed_with_the_current_key(command["data"])
            try:
                return self.put(
                    command["kind"], command["id"], command["data"], command.get("expect_version")
                )
            except ConflictError:
                return 0
        if op == "rekey":
            return self.rekey(command.get("secrets", {}), command.get("meta"))
        if op == "delete":
            return self.delete(command["kind"], command["id"])
        if op == "replace":
            self.replace_kind(
                command["kind"], command["docs"], command.get("scope"), command.get("keep")
            )
            return None
        if op == "meta":
            self.set_meta(command["key"], command["value"])
            return None
        if op == "noop":
            return None
        raise ValueError(f"unknown store command {op!r}")

    def _sealed_with_the_current_key(self, data: dict[str, Any]) -> None:
        """Once the data key was replaced, nothing sealed with another one is taken: a
        node that had not heard of the change yet could not bring the old key back.
        """
        current = json.loads(self.meta(DATA_KEY_META) or "{}").get("current")
        if not current:
            return
        # A secret held in OpenBao has no ciphertext here, only where it is.
        if "sealed" not in data and data.get("held") == "openbao" and data.get("path"):
            return
        if (data.get("sealed") or {}).get("kid") != current:
            raise StaleKey("sealed with an earlier key; save it again")

    def rekey(self, secrets: dict[str, Any], meta: str | None) -> int:
        """Seal secrets anew, and with `meta` switch the current key, in one step. A
        secret changed or removed since it was read keeps what it has now.
        """
        done = 0
        with self.transaction() as db:
            for doc_id, change in secrets.items():
                row = db.execute(
                    "SELECT data FROM docs WHERE kind='secret' AND id=?", (doc_id,)
                ).fetchone()
                if row is None:
                    continue
                doc = json.loads(row[0])
                if doc.get("sealed") != change["from"]:
                    continue
                doc["sealed"] = change["sealed"]
                db.execute(
                    "UPDATE docs SET data=?, version=version+1 WHERE kind='secret' AND id=?",
                    (json.dumps(doc, sort_keys=True, separators=(",", ":")), doc_id),
                )
                done += 1
            if meta is not None:
                db.execute(
                    "INSERT INTO meta(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (DATA_KEY_META, meta),
                )
        return done

    def dump(self) -> dict[str, Any]:
        with self._lock:
            docs = self._db.execute("SELECT kind, id, data FROM docs").fetchall()
            meta = self._db.execute("SELECT key, value FROM meta").fetchall()
        out: dict[str, Any] = {"docs": {}, "meta": dict(meta)}
        for kind, doc_id, data in docs:
            out["docs"].setdefault(kind, {})[doc_id] = json.loads(data)
        return out

    def restore(self, snapshot: dict[str, Any]) -> None:
        with self.transaction() as db:
            db.execute("DELETE FROM docs")
            db.execute("DELETE FROM meta")
            for kind, docs in snapshot.get("docs", {}).items():
                for doc_id, data in docs.items():
                    db.execute(
                        "INSERT INTO docs(kind,id,version,data) VALUES(?,?,1,?)",
                        (kind, doc_id, json.dumps(data, sort_keys=True, separators=(",", ":"))),
                    )
            for key, value in snapshot.get("meta", {}).items():
                db.execute("INSERT INTO meta(key,value) VALUES(?,?)", (key, value))

    def scrub(self) -> None:
        """Rewrite the file so that deleted documents do not linger in it."""
        sqlfiles.rewrite(self._db, self._lock)

    def checkpoint(self) -> None:
        """Empty the write-ahead log, which still holds pages as they were."""
        sqlfiles.empty_log(self._db, self._lock)

    def clear_old(self) -> bool | None:
        """What was deleted before deleted rows were cleared goes, once."""
        return sqlfiles.vacuum_once(self._db, self._lock, self._path)

    def close(self) -> None:
        with self._lock:
            self._db.close()
