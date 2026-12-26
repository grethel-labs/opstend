"""The audit logs of the controllers go into the copy of OpsTend's state (#586)."""

import base64
import gzip
import json
import stat

import httpx
import pytest

from opstend import setup
from opstend.cluster.enrollment import ClusterCA
from opstend.core.audit import AuditLog, chain_holds, read_export
from opstend.core.store import Store
from opstend.disaster import auditlogs, rebuild
from test_disaster import NOBODY, a_payload


def log_with(count, path=":memory:", who="ada"):
    audit = AuditLog(path)
    for n in range(count):
        audit.record(who, "job.approve", f"job/{n}", detail={"n": n, "pad": "x" * 100})
    return audit


def test_a_log_goes_out_and_comes_back_with_its_chain(tmp_path):
    packed = log_with(30).export(auditlogs.LIMIT)
    assert chain_holds(read_export(packed))
    back = AuditLog(tmp_path / "a.db")
    back.load(read_export(packed))
    assert back.verify()
    seq, head = back.head()
    assert seq == 30
    added = back.record("opstend", "cluster.restore", "node/x")
    assert added["seq"] == 31 and back.verify() and head != added["hash"]


def test_a_log_over_the_limit_keeps_its_newest_part_and_still_checks_out(tmp_path):
    packed = log_with(200).export(5000)
    rows = list(read_export(packed))
    assert rows[0][0] > 1 and rows[-1][0] == 200 and chain_holds(iter(rows))
    back = AuditLog(tmp_path / "a.db")
    back.load(read_export(packed))
    assert back.verify()
    back._db.execute("DELETE FROM audit WHERE seq = ?", (rows[0][0],))
    assert not back.verify(), "the oldest entry kept cannot be taken away either"


def test_a_restore_gives_back_its_own_log_and_files_the_others(tmp_path):
    log_with(3, tmp_path / "audit.db", who="fresh-installation").close()
    changed = list(read_export(log_with(4).export(auditlogs.LIMIT)))
    changed[1][2] = "somebody else"
    broken = gzip.compress(b"".join(json.dumps(r).encode() + b"\n" for r in changed))
    found = {
        "logs": {
            "node-a": {"gz": base64.b64encode(log_with(5).export(auditlogs.LIMIT)).decode()},
            "node-b": {"gz": base64.b64encode(broken).decode()},
        },
        "missing": {"node-c": "unreachable"},
    }
    done = auditlogs.restore(tmp_path, found, "node-a")
    assert done["broken"] == ["node-b"] and done["missing"] == ["node-c"]
    assert done["chain_ended_at"]["seq"] == 5
    assert AuditLog(tmp_path / "audit.db").head()[0] == 5
    kept = list(tmp_path.glob("audit-before-restore-*.db"))
    assert len(kept) == 1 and AuditLog(kept[0]).head()[0] == 3, "nothing is deleted"
    other = tmp_path / auditlogs.OTHERS / "node-b.db"
    assert other.exists() and not AuditLog(other).verify()
    for path in (tmp_path / "audit.db", other, *kept):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(other.parent.stat().st_mode) == 0o700
    assert any("node-b" in line for line in auditlogs.in_words(done))


class Controllers:
    """A leader with its peers answering as `answers` says."""

    def __init__(self, answers):
        self.answers = answers
        self.audit = log_with(2)
        self.demo = False
        self.config = type("C", (), {"node": type("N", (), {"id": "node-a"})()})()
        self.raft = type("R", (), {"voters": ["node-a", *answers], "learners": []})()


@pytest.fixture
def answering(monkeypatch):
    async def ask(rt, node_id, size_only=False):
        answer = rt.answers[node_id]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(auditlogs, "ask", ask)


async def test_a_controller_that_cannot_give_its_log_is_named_and_the_copy_goes_on(answering):
    rt = Controllers(
        {
            "node-b": httpx.Response(200, content=log_with(3).export(auditlogs.LIMIT)),
            "node-c": httpx.ConnectTimeout("slow"),
            "node-d": httpx.Response(404),
            "node-e": httpx.Response(200, content=b"not a log"),
        }
    )
    found = await auditlogs.collect(rt)
    assert set(found["logs"]) == {"node-a", "node-b"}
    assert found["missing"] == {
        "node-c": "unreachable", "node-d": "older version", "node-e": "unreachable",
    }  # fmt: skip
    assert auditlogs.summary(found) == {"missing": ["node-c", "node-d", "node-e"], "cut": []}


def test_a_large_log_or_little_room_beside_it_is_worth_a_word():
    gib = 1024**3
    assert not auditlogs.worrying({"bytes": 10 * 1024**2, "free": gib // 2})
    assert not auditlogs.worrying({"bytes": 100 * 1024**2, "free": 50 * gib})
    assert auditlogs.worrying({"bytes": 100 * 1024**2, "free": gib})
    assert auditlogs.worrying({"bytes": 600 * 1024**2, "free": 500 * gib})


def test_the_word_about_a_large_log_names_the_node():
    store = Store()
    store.put("node", "node-b", {"id": "node-b", "name": "cellar"})
    store.set_meta(
        auditlogs.LARGE_LOGS, json.dumps({"node-b": {"bytes": 600 * 1024**2, "free": 0}})
    )
    (said,) = auditlogs.notice(store)
    assert "cellar" in said["title"] and "600" in said["detail"]


def test_after_a_restore_the_next_entry_follows_the_restored_chain(tmp_path):
    packed = log_with(5).export(auditlogs.LIMIT)
    ca = ClusterCA.create("home")
    payload = a_payload(ca, audit={"logs": {"node-b": {"gz": base64.b64encode(packed).decode()}}})
    staging = tmp_path / setup.STAGING
    staging.mkdir()
    done = rebuild.restore(
        staging, payload, address="10.0.0.99", cluster_port=47471, take_over="b", network=NOBODY
    )
    assert done["audit"]["chain_ended_at"]["seq"] == 5
    # As the next start does it: the restored log takes the place of the fresh one.
    log_with(2, tmp_path / "audit.db", who="fresh").close()
    setup.mark_ready(tmp_path)
    assert setup.apply_pending_join(tmp_path)
    audit = AuditLog(tmp_path / "audit.db")
    newest = audit.entries(limit=1)[0]
    assert newest["action"] == "cluster.restore" and newest["seq"] == 6 and audit.verify()
    assert len(list(tmp_path.glob("audit-before-restore-*.db"))) == 1
