"""Raft consensus for the OpsTend control state.

Voters elect one leader. The leader appends commands to a replicated log and
applies a command once a majority has stored it. If the leader fails, the
remaining majority elects a new one within a few seconds and continues from
the committed log. With one voter the cluster still works, without failover.

The implementation follows the Raft paper (leader election, log replication,
commitment of current-term entries, snapshots for lagging followers). Time is
injected, so tests drive elections and partitions deterministically.

One thing is added for disaster recovery. When a person gives up lost voters, or
restores a copy, a new **history** starts (a higher number). The voters that were
given up do not know that, and among themselves they may still be a majority of the
old cluster. So every message carries its history: older ones are refused, and a node
that hears of a newer one stops voting and takes that history over, data and all.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from opstend.cluster.quorum import Votes, overlaps
from opstend.cluster.wire import plain
from opstend.core import sqlfiles

log = logging.getLogger(__name__)


class Role(StrEnum):
    FOLLOWER = "follower"
    CANDIDATE = "candidate"
    LEADER = "leader"


@dataclass
class Entry:
    term: int
    command: dict[str, Any]


@dataclass
class VoteRequest:
    term: int
    candidate: str
    last_index: int
    last_term: int
    history: int = 0


@dataclass
class VoteResponse:
    term: int
    granted: bool
    history: int = 0  # the newest history the answering node has heard of


@dataclass
class AppendRequest:
    term: int
    leader: str
    prev_index: int
    prev_term: int
    entries: list[Entry]
    commit: int
    history: int = 0
    # Whether the leader heard a majority lately (see `_led_by`).
    majority: bool = True


@dataclass
class AppendResponse:
    term: int
    success: bool
    match_index: int = 0
    history: int = 0


@dataclass
class SnapshotRequest:
    term: int
    leader: str
    index: int
    last_term: int
    voters: list[str]
    data: dict[str, Any]
    history: int = 0
    weak: str | None = None  # the voter with half a vote (see quorum); older nodes send none


@dataclass
class ViewRequest:
    """For a node that is not part of the consensus: what it may know, from the leader."""

    term: int
    leader: str
    index: int  # the leader's committed position this view includes
    voters: list[str]
    data: dict[str, Any]
    history: int = 0
    weak: str | None = None


class Transport(Protocol):
    async def pre_vote(self, peer: str, req: VoteRequest) -> VoteResponse | None: ...
    async def vote(self, peer: str, req: VoteRequest) -> VoteResponse | None: ...
    async def append(self, peer: str, req: AppendRequest) -> AppendResponse | None: ...
    async def snapshot(self, peer: str, req: SnapshotRequest) -> AppendResponse | None: ...


class StateMachine(Protocol):
    def apply(self, command: dict[str, Any]) -> Any: ...
    def dump(self) -> dict[str, Any]: ...
    def restore(self, data: dict[str, Any]) -> None: ...
    def checkpoint(self) -> None: ...
    def clear_old(self) -> bool | None: ...


class NotSettled(RuntimeError):
    """The voters cannot change yet: the last change, or this leader's first entry, is
    not agreed on. One change at a time, each from a leader that knows everything agreed,
    keeps two groups from deciding at once (Raft's single-server change).
    """


class NotLeader(RuntimeError):
    def __init__(self, leader: str | None) -> None:
        super().__init__(f"not the leader; leader is {leader or 'unknown'}")
        self.leader = leader


def _size(value: Any) -> int:
    """About how many bytes this takes on the wire."""
    return len(json.dumps(value, separators=(",", ":"), default=str))


class RaftStorage:
    """Durable term, vote and log. Lost state would allow double votes."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._lock = threading.Lock()
        self._path = str(path)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        sqlfiles.open_cleared(self._db)
        self._db.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS log (idx INTEGER PRIMARY KEY, term INTEGER, cmd TEXT)"
        )

    def load(self) -> tuple[int, str | None, list[tuple[int, Entry]], dict[str, Any]]:
        with self._lock:
            kv = dict(self._db.execute("SELECT k, v FROM kv").fetchall())
            rows = self._db.execute("SELECT idx, term, cmd FROM log ORDER BY idx").fetchall()
        entries = [(i, Entry(t, json.loads(c))) for i, t, c in rows]
        snap = json.loads(kv.get("snapshot", "null")) or {}
        return int(kv.get("term", 0)), kv.get("vote") or None, entries, snap

    def save_state(self, term: int, vote: str | None) -> None:
        with self._lock:
            self._db.execute("BEGIN")
            self._db.execute("INSERT OR REPLACE INTO kv VALUES('term', ?)", (str(term),))
            self._db.execute("INSERT OR REPLACE INTO kv VALUES('vote', ?)", (vote or "",))
            self._db.execute("COMMIT")

    def append(self, start: int, entries: list[Entry]) -> None:
        with self._lock:
            self._db.execute("BEGIN")
            self._db.execute("DELETE FROM log WHERE idx >= ?", (start,))
            self._db.executemany(
                "INSERT INTO log VALUES(?,?,?)",
                [(start + n, e.term, json.dumps(e.command)) for n, e in enumerate(entries)],
            )
            self._db.execute("COMMIT")

    def histories(self) -> tuple[int, int]:
        """The history this node is part of, and the newest one it has heard of."""
        with self._lock:
            kv = dict(self._db.execute("SELECT k, v FROM kv").fetchall())
        return int(kv.get("history", 0)), int(kv.get("heard_of", 0))

    def save_history(self, history: int, heard_of: int) -> None:
        with self._lock:
            self._db.execute("BEGIN")
            self._db.execute("INSERT OR REPLACE INTO kv VALUES('history', ?)", (str(history),))
            self._db.execute("INSERT OR REPLACE INTO kv VALUES('heard_of', ?)", (str(heard_of),))
            self._db.execute("COMMIT")

    def scrub(self) -> None:
        """Rewrite the file so that deleted entries do not linger in it."""
        sqlfiles.rewrite(self._db, self._lock)

    def checkpoint(self) -> None:
        """Empty the write-ahead log, which still holds pages as they were."""
        sqlfiles.empty_log(self._db, self._lock)

    def clear_old(self) -> bool | None:
        """What was deleted before deleted rows were cleared goes, once."""
        return sqlfiles.vacuum_once(self._db, self._lock, self._path)

    def compacted_at(self) -> float | None:
        with self._lock:
            row = self._db.execute("SELECT v FROM kv WHERE k='compacted_at'").fetchone()
        return float(row[0]) if row else None

    def mark_compacted(self, at: float) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO kv VALUES('compacted_at', ?)", (str(at),))

    def clear_log(self) -> None:
        """Forget every entry; used only when a recovery starts a new history."""
        with self._lock:
            self._db.execute("DELETE FROM log")

    def compact(self, upto: int, snapshot: dict[str, Any]) -> None:
        with self._lock:
            self._db.execute("BEGIN")
            self._db.execute("DELETE FROM log WHERE idx <= ?", (upto,))
            self._db.execute(
                "INSERT OR REPLACE INTO kv VALUES('snapshot', ?)", (json.dumps(snapshot),)
            )
            self._db.execute("COMMIT")


@dataclass
class _Pending:
    index: int
    term: int
    future: asyncio.Future[Any]


@dataclass
class RaftConfig:
    election_min: float = 1.5
    election_max: float = 3.0
    heartbeat: float = 0.4
    rpc_timeout: float = 1.0
    snapshot_every: int = 1000
    # A quiet fleet reaches that late: the log is compacted after this long as well, so
    # that a deleted value leaves it within a day (each node a little earlier, so that
    # they do not all do it at once). The check itself runs every `tidy_every`.
    compact_after: float = 86400.0
    tidy_every: float = 60.0
    first_tidy: float = 300.0  # not while this node is still starting
    retry_after: float = 6 * 3600.0  # what failed (a full disk) is not tried every minute
    # How long a voter may be silent before it no longer counts towards the majority
    # that is reported to people. It changes nothing about elections.
    silent_after: float = 12.0
    max_batch: int = 256
    # One message carries at most about this much of the log.
    max_batch_bytes: int = 256 * 1024
    # Links between sites may be slow. A message larger than `bulk` gets time to
    # arrive at this many bytes per second (about 256 kbit/s) on top of `rpc_timeout`,
    # and travels on its own, so that nobody else waits for it.
    slowest: int = 32 * 1024
    bulk: int = 16 * 1024


@dataclass
class RaftNode:
    id: str
    voters: list[str]
    transport: Transport
    machine: StateMachine
    storage: RaftStorage = field(default_factory=RaftStorage)
    config: RaftConfig = field(default_factory=RaftConfig)
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time  # survives a restart: when it last compacted
    rng: random.Random = field(default_factory=random.Random)
    on_role_change: Callable[[Role, int], Awaitable[None] | None] | None = None
    learners: list[str] = field(default_factory=list)
    # The voter with half a vote, if any (see quorum). It changes only together with
    # the voters, through the log.
    weak: str | None = None

    def __post_init__(self) -> None:
        self.term, self.voted_for, entries, snap = self.storage.load()
        self.history, self.heard_of = self.storage.histories()
        self.snap_index = int(snap.get("index", 0))
        self.snap_term = int(snap.get("term", 0))
        if snap.get("voters"):
            self.voters = list(snap["voters"])
            self.weak = snap.get("weak")
        if snap.get("data") is not None:
            self.machine.restore(snap["data"])
        self.log: list[Entry] = [e for _, e in entries]
        self.commit_index = self.snap_index
        self.last_applied = self.snap_index
        self.role = Role.FOLLOWER
        self.leader_id: str | None = None
        self.next_index: dict[str, int] = {}
        self.match_index: dict[str, int] = {}
        self._pending: list[_Pending] = []
        self._deadline = self._new_deadline()
        self._next_heartbeat = 0.0
        self._heard: dict[str, float] = {}  # when each voter last answered this leader
        self._led_at = self.clock()  # when a leader was last heard; a start counts
        # Whether a leader was really heard since this process started: the start above
        # only delays an election, it is no word from a leader (see `led_since_start`).
        self._led_since_start = False
        self._leader_majority = True  # what the leader last said of itself
        self._alone_since_said = False  # "no majority would vote for me" was logged
        self._lock = asyncio.Lock()
        self._bulk: dict[str, asyncio.Task[None]] = {}  # large messages under way
        self._flying: dict[str, asyncio.Task[None]] = {}  # answers still awaited
        # For saying why an election happened: what was sent to whom and when, what
        # arrived from the leader last, and which peers were already reported.
        self._sent_at: dict[str, float] = {}
        self._arrived: tuple[str, float] = ("nothing", float("-inf"))
        self._reported: set[str] = set()
        self._failing: dict[str, str] = {}  # peer -> why the last message did not arrive
        for entry in self.log:
            if entry.command.get("op") == "voters":
                self._take_voters(entry.command)
        early = int(hashlib.sha256(self.id.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        self.compact_after = self.config.compact_after * (1 - 0.25 * early)
        self._next_tidy = self.clock() + self.config.first_tidy
        self._clearing: asyncio.Task[None] | None = None
        self._clear_after: dict[int, float] = {}  # which file is left alone until when
        if self.storage.compacted_at() is None:
            self.storage.mark_compacted(self.wall())

    def _take_voters(self, command: dict[str, Any]) -> None:
        """A change of voters counts from the moment it is in the log (as in Raft)."""
        self.voters = list(command["voters"])
        weak = command.get("weak")
        self.weak = weak if isinstance(weak, str) and weak in self.voters else None

    @property
    def votes(self) -> Votes:
        return Votes.of(self.voters, self.weak)

    @property
    def rival_possible(self) -> bool:
        """Whether another node could be leading without this one knowing: the voters
        it has not heard lately would be enough to decide. Not so where one of two is
        down and the one left holds no less than it.
        """
        votes = self.votes
        return votes.decides([v for v in votes.voters if v != self.id and not self._lately(v)])

    # -- log helpers -----------------------------------------------------

    @property
    def last_index(self) -> int:
        return self.snap_index + len(self.log)

    def term_at(self, index: int) -> int:
        if index == self.snap_index:
            return self.snap_term
        if index < self.snap_index or index > self.last_index:
            return -1
        return self.log[index - self.snap_index - 1].term

    def entries_from(self, index: int) -> list[Entry]:
        return self.log[index - self.snap_index - 1 :]

    def _lately(self, node: str) -> bool:
        return self.clock() - self._heard.get(node, float("-inf")) <= self.config.silent_after

    @property
    def has_quorum(self) -> bool:
        """Whether changes can be agreed on, as far as this node can tell: a leader
        still hears a majority, or a follower heard a leader lately (an ordinary
        election is over long before). Without that, what this node shows may be out
        of date.
        """
        if self.role == Role.LEADER:
            return self.votes.decides([self.id, *(p for p in self.peers if self._lately(p))])
        return self.clock() - self._led_at <= self.config.silent_after

    def heard_lately(self, node: str) -> bool:
        """Whether this leader had an answer from `node` within the last moments. It is
        ahead of the node's stored state, which follows with the node's next report."""
        return self.role == Role.LEADER and self._lately(node)

    def heard_voters(self) -> list[str]:
        """The voters a leader heard from lately, itself included. A follower cannot
        tell, so it answers with nothing.
        """
        if self.role != Role.LEADER:
            return []
        return [v for v in self.voters if v == self.id or self._lately(v)]

    def leader_heard_at(self) -> float:
        """When, on this node's clock, a leader with a majority was last heard: by a
        follower from the leader's messages, by a leader from enough voters answering.
        """
        if self.role != Role.LEADER:
            return self._led_at
        votes = self.votes
        group = [self.id]
        if votes.decides(group):
            return self.clock()
        last = float("-inf")
        for peer in sorted(self.peers, key=lambda p: self._heard.get(p, float("-inf")),
                           reverse=True):  # fmt: skip
            group.append(peer)
            if votes.decides(group):
                last = self._heard.get(peer, float("-inf"))
                break
        return max(last, self._led_at)

    @property
    def led_since_start(self) -> bool:
        """Whether a leader's own message, or a majority voting for this node, has
        arrived since this process started. A start alone is no word from a leader.
        """
        return self._led_since_start

    def _led(self) -> None:
        self._led_at = self.clock()
        self._led_since_start = True

    @property
    def known_history(self) -> int:
        return max(self.history, self.heard_of)

    @property
    def outdated(self) -> bool:
        """A newer history exists that this node has not taken over yet: it neither
        votes nor stands for election until it has.
        """
        return self.heard_of > self.history

    @property
    def targets(self) -> list[str]:
        """Everyone who receives the log: voters and non-voting learners."""
        return [p for p in dict.fromkeys([*self.voters, *self.learners]) if p != self.id]

    @property
    def peers(self) -> list[str]:
        return [v for v in self.voters if v != self.id]

    @property
    def quorum(self) -> int:
        """How many voters decide when every vote is full; with a half vote, see `votes`."""
        return len(self.voters) // 2 + 1

    def _new_deadline(self) -> float:
        return self.clock() + self.rng.uniform(self.config.election_min, self.config.election_max)

    async def _set_role(self, role: Role) -> None:
        if role == self.role:
            return
        self.role = role
        if role != Role.LEADER:
            self._stop_bulk()
            for p in self._pending:
                if not p.future.done():
                    p.future.set_exception(NotLeader(self.leader_id))
            self._pending.clear()
        if self.on_role_change:
            result = self.on_role_change(role, self.term)
            if asyncio.iscoroutine(result):
                await result

    async def _hear_of(self, history: int) -> None:
        """Somebody is in a newer history: what this node leads or wants to lead is over."""
        if history > self.known_history:
            self.heard_of = history
            self.storage.save_history(self.history, self.heard_of)
        self.leader_id = None
        await self._set_role(Role.FOLLOWER)
        self._deadline = self._new_deadline()

    def _may_follow(self, leader: str) -> bool:
        """Whether to take over a newer history from this sender. A voter takes it only
        from one it knows as a voter: recovery is run on one, or takes over its name.
        """
        return self.id not in self.voters or leader in self.voters

    async def _step_down(self, term: int) -> None:
        if self.role == Role.LEADER:
            log.info("no longer leader: term %d is over, another node is in term %d",
                     self.term, term)  # fmt: skip
        if term > self.term:
            self.term = term
            self.voted_for = None
            self.storage.save_state(self.term, None)
        await self._set_role(Role.FOLLOWER)
        self._deadline = self._new_deadline()

    # -- timers ----------------------------------------------------------

    async def tick(self) -> None:
        now = self.clock()
        if now >= self._next_tidy:
            self._next_tidy = now + self.config.tidy_every
            await self.tidy()
        if self.role == Role.LEADER:
            if now >= self._next_heartbeat:
                await self._replicate()
        elif self.outdated:
            return
        elif self.id in self.voters and (now >= self._deadline or self.voters == [self.id]):
            # A single voter has nobody to wait for; everyone else waits for the timeout.
            await self._elect()

    async def tidy(self) -> None:
        """Let a deleted value leave the files: compact when the last time is a day ago,
        then empty the write-ahead logs."""
        try:
            since = self.wall() - (self.storage.compacted_at() or 0.0)
            if not 0 <= since < self.compact_after:  # also after the clock was set back
                if self.last_applied > self.snap_index:
                    self._compact()
                else:
                    self.storage.mark_compacted(self.wall())
                self.storage.checkpoint()
                self.machine.checkpoint()
        except (OSError, sqlite3.Error):  # another time; the cluster goes on
            log.warning("could not tidy the files of the replicated log", exc_info=True)
            self._next_tidy = self.clock() + self.config.retry_after
            return
        # Beside the timers: a rewrite takes seconds on a slow disk, and a leader must
        # not stop its heartbeat for it.
        if self._clearing is None or self._clearing.done():
            self._clearing = asyncio.create_task(self._clear_old())

    async def _clear_old(self) -> None:
        steps = (self.storage.clear_old, self.machine.clear_old)
        for which, clear_old in enumerate(steps):
            if self.clock() < self._clear_after.get(which, 0.0):
                continue
            if await asyncio.to_thread(clear_old) is None:
                self._clear_after[which] = self.clock() + self.config.retry_after

    async def run(self, interval: float = 0.05) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(interval)

    # -- election --------------------------------------------------------

    async def _would_win(self) -> int | None:
        """Ask first whether a majority would vote for this node, without counting the
        term up (pre-vote): a node that merely does not hear the leader, after it moved
        or behind a broken link, then leaves the others as they are. The term it asked
        in where a majority said yes, else None.
        """
        async with self._lock:
            self.leader_id = None
            self._deadline = self._new_deadline()
            term = self.term
            req = VoteRequest(
                term + 1, self.id, self.last_index, self.term_at(self.last_index), self.history
            )
        asked = list(self.peers)
        results = await asyncio.gather(
            *(self._call(self.transport.pre_vote(p, req), peer=p) for p in asked)
        )
        newest = max((r.history for r in results if r is not None), default=0)
        if newest > self.history:
            await self._hear_of(newest)
            return None
        if self.term != term or self.leader_id is not None:
            return None
        granted = [self.id]
        higher = term
        for peer, resp in zip(asked, results, strict=True):
            if resp is None or resp.history < self.history:
                continue
            if resp.granted:
                granted.append(peer)
            else:
                higher = max(higher, resp.term)
        if self.votes.decides(granted):
            self._alone_since_said = False
            return term
        if higher > self.term:  # behind: catch up, and ask again later
            await self._step_down(higher)
        elif not self._alone_since_said:
            self._alone_since_said = True
            log.info("no word from a leader, and no majority would vote for this node")
        return None

    async def _elect(self) -> None:
        asked_in = await self._would_win()
        if asked_in is None:
            return
        async with self._lock:
            # Asked outside the lock: a leader may have spoken meanwhile.
            if self.leader_id is not None or self.role == Role.LEADER or self.outdated:
                return
            if self.term != asked_in:  # it voted for another one meanwhile
                return
            if self.id not in self.voters:
                return
            # Every election moves the jobs of the old leader; say why there was one.
            what, at = self._arrived
            log.info(
                "election for term %d: no word from leader %s for %.1f s; last arrived: "
                "%s %.1f s ago",
                self.term + 1, self.leader_id or "-", self.clock() - self._led_at,
                what, self.clock() - at,
            )  # fmt: skip
            self.term += 1
            self.voted_for = self.id
            self.storage.save_state(self.term, self.id)
            await self._set_role(Role.CANDIDATE)
            self._deadline = self._new_deadline()
            term = self.term
            req = VoteRequest(
                term, self.id, self.last_index, self.term_at(self.last_index), self.history
            )
        granted = [self.id]
        asked = list(self.peers)
        results = await asyncio.gather(
            *(self._call(self.transport.vote(p, req), peer=p) for p in asked)
        )
        # Every answer is looked at before counting: one voter that knows a newer
        # history ends the election, even if the others would grant it.
        newest = max((r.history for r in results if r is not None), default=0)
        if newest > self.history:
            await self._hear_of(newest)
            return
        for peer, resp in zip(asked, results, strict=True):
            if resp is None or resp.history < self.history:
                continue
            self._heard[peer] = self.clock()
            if resp.term > self.term:
                await self._step_down(resp.term)
                return
            if resp.granted and resp.term == term:
                granted.append(peer)
        if self.role == Role.CANDIDATE and self.term == term and self.votes.decides(granted):
            await self._become_leader()

    async def _become_leader(self) -> None:
        self.leader_id = self.id
        self._led()  # a majority just voted for it
        for p in self.targets:
            self.next_index[p] = self.last_index + 1
            self.match_index[p] = 0
        await self._set_role(Role.LEADER)
        # A no-op of the current term lets entries from earlier terms commit.
        self._append_local({"op": "noop"})
        await self._replicate()

    def _led_by(self, candidate: str) -> bool:
        """Whether a leader other than `candidate` was heard so lately that no election
        is due, so that this node does not help to depose it. Not one that says it no
        longer hears a majority: the others must be free to make one up.
        """
        soon = self.clock() - self.config.election_min
        if self.role == Role.LEADER:
            heard = [p for p in self.peers if self._heard.get(p, float("-inf")) > soon]
            return self.votes.decides([self.id, *heard])
        if self.leader_id in (None, candidate):
            return False
        return self._leader_majority and self._led_at > soon

    async def _refused_for_history(self, req: VoteRequest) -> VoteResponse | None:
        if req.history != self.history or self.outdated:
            if req.history > self.known_history:
                await self._hear_of(req.history)
            return VoteResponse(self.term, False, self.known_history)
        if req.candidate not in self.voters:
            # Not a voter here: a node whose vote was taken away, or one that came
            # back from a copy of its disk made while it had none. Its election must
            # not unsettle a cluster that does not count it.
            return VoteResponse(self.term, False, self.history)
        return None

    def _up_to_date(self, req: VoteRequest) -> bool:
        mine = (self.term_at(self.last_index), self.last_index)
        return (req.last_term, req.last_index) >= mine

    async def handle_pre_vote(self, req: VoteRequest) -> VoteResponse:
        """Whether this node would vote for that one. Nothing changes by being asked."""
        async with self._lock:
            if refused := await self._refused_for_history(req):
                return refused
            grant = (
                req.term > self.term and self._up_to_date(req) and not self._led_by(req.candidate)
            )
            return VoteResponse(self.term, grant, self.history)

    async def handle_vote(self, req: VoteRequest) -> VoteResponse:
        async with self._lock:
            if refused := await self._refused_for_history(req):
                return refused
            if self._led_by(req.candidate):
                # An earlier version asks without asking first: its term is ignored.
                return VoteResponse(self.term, False, self.history)
            if req.term > self.term:
                await self._step_down(req.term)
            grant = (
                req.term == self.term
                and self.voted_for in (None, req.candidate)
                and self._up_to_date(req)
            )
            if grant:
                self.voted_for = req.candidate
                self.storage.save_state(self.term, req.candidate)
                self._deadline = self._new_deadline()
            return VoteResponse(self.term, grant, self.history)

    # -- replication -----------------------------------------------------

    def _append_local(self, command: dict[str, Any]) -> int:
        entry = Entry(self.term, command)
        self.log.append(entry)
        self.storage.append(self.last_index, [entry])
        if command.get("op") == "voters":
            # A voter that gives up its vote stays a member: it keeps receiving the log,
            # so it hears at once that it no longer votes and calls no election.
            gone = [v for v in self.voters if v not in command["voters"] and v != self.id]
            self.learners = [*self.learners, *(v for v in gone if v not in self.learners)]
            self._take_voters(command)
            for p in self.peers:
                self.next_index.setdefault(p, self.last_index)
                self.match_index.setdefault(p, 0)
        return self.last_index

    async def propose(self, command: dict[str, Any], timeout: float = 5.0) -> Any:
        """Replicate a command and return its result once committed."""
        if self.role != Role.LEADER:
            raise NotLeader(self.leader_id)
        # Only what can be sent may enter the log: one entry that cannot would stop the
        # log from reaching every follower. The leader applies it as they receive it.
        command = plain(command)
        loop = asyncio.get_running_loop()
        index = self._append_local(command)
        pending = _Pending(index, self.term, loop.create_future())
        self._pending.append(pending)
        await self._replicate()
        return await asyncio.wait_for(pending.future, timeout)

    async def _replicate(self) -> None:
        self._next_heartbeat = self.clock() + self.config.heartbeat
        term = self.term
        sends = []
        now = self.clock()
        for peer in self.targets:
            flying = self._flying.get(peer)
            bulk = self._bulk.get(peer)
            if (flying is not None and not flying.done()) or (bulk and not bulk.done()):
                # Its answer to the last message is still on its way. A voter that hears
                # nothing for long elects another leader: say so while it can be seen.
                waited = now - self._sent_at.get(peer, now)
                if peer in self.voters and waited > self.config.election_min / 2:
                    self._report(peer, f"a message is under way for {waited:.1f} s")
                if flying is not None and not flying.done():
                    continue
            else:
                self._sent_at[peer] = now
                self._reported.discard(peer)
            self._flying[peer] = task = asyncio.create_task(self._send(peer, term))
            sends.append(task)
        if sends:
            # A member that answers late must not hold up the heartbeats of the others:
            # the voters would elect another leader. Its answer counts when it comes.
            _, late = await asyncio.wait(sends, timeout=self.config.heartbeat)
            for task in late:
                task.add_done_callback(self._answered_late)
        if self.role == Role.LEADER:
            self._advance_commit()
            self._apply()
            if self.id not in self.voters and self._voters_agreed():
                # The leader gave up its own vote: once that is agreed, it steps down
                # and the remaining voters elect one of themselves.
                self.leader_id = None
                await self._set_role(Role.FOLLOWER)

    def _report(self, peer: str, what: str) -> None:
        if peer not in self._reported:
            self._reported.add(peer)
            log.info("heartbeats to %s held back: %s", peer, what)

    def _answered_late(self, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        if task.exception() is None and self.role == Role.LEADER:
            self._advance_commit()
            self._apply()

    async def _send(self, peer: str, term: int) -> None:
        under_way = self._bulk.get(peer)
        if under_way is not None and not under_way.done():
            return  # the peer knows this node is there while that arrives, see `receiving`
        nxt = self.next_index.get(peer, self.last_index + 1)
        if nxt <= self.snap_index:
            # The state as it is now, named by the position it includes.
            upto = self.last_applied
            log.info("sending the whole state to %s: it needs %d, the log starts after %d",
                     peer, nxt, self.snap_index)  # fmt: skip
            state = self.machine.dump()
            whole = SnapshotRequest(
                term, self.id, upto, self.term_at(upto), list(self.voters), state, self.history,
                self.weak,
            )  # fmt: skip
            await self._deliver_by_size(peer, _size(state), self._send_snapshot(peer, whole))
            return
        entries, size = self._batch(nxt)
        prev = nxt - 1
        req = AppendRequest(
            term, self.id, prev, self.term_at(prev), entries, self.commit_index, self.history,
            self.has_quorum,
        )  # fmt: skip
        await self._deliver_by_size(peer, size, self._send_entries(peer, req, nxt, size))

    def _batch(self, start: int) -> tuple[list[Entry], int]:
        """The next entries for a peer, and about how large they are."""
        chosen: list[Entry] = []
        size = 0
        for entry in self.entries_from(start)[: self.config.max_batch]:
            more = _size(entry.command)
            if chosen and size + more > self.config.max_batch_bytes:
                break
            chosen.append(entry)
            size += more
        return chosen, size

    def _time_for(self, size: int) -> float:
        if size <= self.config.bulk:
            return self.config.rpc_timeout
        return self.config.rpc_timeout + size / self.config.slowest

    async def _deliver_by_size(
        self, peer: str, size: int, delivery: Coroutine[Any, Any, None]
    ) -> None:
        """Small messages are waited for. A large one goes on its own: heartbeats to the
        others and new decisions do not wait for a slow link.
        """
        if size <= self.config.bulk:
            await delivery
            return

        async def alone() -> None:
            await delivery
            if self.role == Role.LEADER:
                self._advance_commit()
                self._apply()

        self._bulk[peer] = asyncio.create_task(alone())

    def close(self) -> None:
        """Give up what is still on its way."""
        self._stop_bulk()
        if self._clearing is not None:
            self._clearing.cancel()

    def _stop_bulk(self) -> None:
        for task in [*self._bulk.values(), *self._flying.values()]:
            if task is not asyncio.current_task():
                task.cancel()
        self._bulk.clear()
        self._flying.clear()

    async def _send_snapshot(self, peer: str, req: SnapshotRequest) -> None:
        resp = await self._call(
            self.transport.snapshot(peer, req), self._time_for(_size(req.data)), peer
        )
        if resp is None or self.role != Role.LEADER or self.term != req.term:
            return
        self._heard[peer] = self.clock()
        if resp.history > self.history:
            await self._hear_of(resp.history)
        elif resp.success:
            self.match_index[peer] = req.index
            self.next_index[peer] = req.index + 1
        elif resp.term > self.term and resp.history == self.history:
            await self._step_down(resp.term)

    async def _send_entries(self, peer: str, req: AppendRequest, nxt: int, size: int) -> None:
        resp = await self._call(self.transport.append(peer, req), self._time_for(size), peer)
        if resp is None or self.role != Role.LEADER or self.term != req.term:
            return
        self._heard[peer] = self.clock()
        if resp.history > self.history:
            await self._hear_of(resp.history)
            return
        if resp.history < self.history:
            # It is still in an older history: it needs the whole state, not entries.
            self.match_index[peer] = 0
            # A recovery always leaves a snapshot, so this makes the next step send it.
            self.next_index[peer] = 1
            return
        if resp.term > self.term:
            await self._step_down(resp.term)
            return
        if resp.success:
            self.match_index[peer] = max(self.match_index.get(peer, 0), resp.match_index)
            self.next_index[peer] = self.match_index[peer] + 1
        else:
            self.next_index[peer] = max(1, min(nxt - 1, resp.match_index + 1))
            if peer not in self.voters:
                # A node without a vote may have less than it had (it came back from a
                # copy of its disk): it is caught up from where it is. Its entries count
                # for no decision, so this is safe; a voter never goes back like this.
                self.match_index[peer] = min(self.match_index.get(peer, 0), resp.match_index)

    def receiving(self, sender: str) -> None:
        """Part of a message from `sender` has arrived, more is coming: over a slow
        link, a large one takes longer than an election timeout. No election while the
        leader is evidently there.
        """
        self._arrived = (f"part of a message from {sender}", self.clock())
        if self.role != Role.LEADER and sender in self.voters and not self.outdated:
            if self.leader_id in (None, sender):
                self._led_at = self.clock()
                self._deadline = self._new_deadline()

    def _voters_agreed(self) -> bool:
        """Whether the newest change of voters is committed."""
        for position in range(len(self.log), 0, -1):
            if self.log[position - 1].command.get("op") == "voters":
                return self.snap_index + position <= self.commit_index
        return True

    def _advance_commit(self) -> None:
        votes = self.votes
        for n in range(self.last_index, self.commit_index, -1):
            if self.term_at(n) != self.term:
                break
            stored = [self.id, *(p for p in self.peers if self.match_index.get(p, 0) >= n)]
            if votes.decides(stored):  # the leader counts only if it votes
                self.commit_index = n
                break

    def _apply(self) -> None:
        while self.last_applied < self.commit_index:
            self.last_applied += 1
            entry = self.log[self.last_applied - self.snap_index - 1]
            result = None
            error: BaseException | None = None
            if entry.command.get("op") not in ("noop", "voters"):
                try:
                    result = self.machine.apply(entry.command)
                except Exception as exc:
                    error = exc
            for p in list(self._pending):
                if p.index == self.last_applied:
                    self._pending.remove(p)
                    if p.future.done():
                        continue
                    if p.term != entry.term:
                        p.future.set_exception(NotLeader(self.leader_id))
                    elif error:
                        p.future.set_exception(error)
                    else:
                        p.future.set_result(result)
        if self.last_applied - self.snap_index >= self.config.snapshot_every:
            self._compact()

    def _compact(self) -> None:
        upto = self.last_applied
        term = self.term_at(upto)
        snapshot = {
            "index": upto,
            "term": term,
            "voters": self.voters,
            "weak": self.weak,
            "data": self.machine.dump(),
        }
        self.storage.compact(upto, snapshot)
        self.storage.mark_compacted(self.wall())
        self.log = self.log[upto - self.snap_index :]
        self.snap_index, self.snap_term = upto, term

    async def handle_append(self, req: AppendRequest) -> AppendResponse:
        self._arrived = (f"{len(req.entries)} entries from {req.leader}", self.clock())
        async with self._lock:
            if req.history != self.history or self.outdated:
                if req.history > self.known_history and self._may_follow(req.leader):
                    await self._hear_of(req.history)
                # "Older history" makes a newer leader send its whole state.
                return AppendResponse(self.term, False, 0, self._answer_to(req.history))
            if req.term < self.term:
                return AppendResponse(self.term, False, self.last_index, self.history)
            if req.term > self.term or self.role != Role.FOLLOWER:
                await self._step_down(req.term)
            self.leader_id = req.leader
            self._leader_majority = req.majority
            self._led()
            self._deadline = self._new_deadline()
            if req.prev_index > self.last_index:
                return AppendResponse(self.term, False, self.last_index, self.history)
            if req.prev_index >= self.snap_index and self.term_at(req.prev_index) != req.prev_term:
                back = max(self.snap_index, req.prev_index - 1)
                return AppendResponse(self.term, False, back, self.history)
            index = req.prev_index
            for n, entry in enumerate(req.entries):
                index = req.prev_index + 1 + n
                if index <= self.snap_index:
                    continue
                if index <= self.last_index and self.term_at(index) == entry.term:
                    continue
                keep = index - self.snap_index - 1
                self.log = self.log[:keep] + req.entries[n:]
                self.storage.append(index, req.entries[n:])
                for e in req.entries[n:]:
                    if e.command.get("op") == "voters":
                        self._take_voters(e.command)
                index = req.prev_index + len(req.entries)
                break
            match = req.prev_index + len(req.entries)
            if req.commit > self.commit_index:
                self.commit_index = min(req.commit, match)
                self._apply()
            return AppendResponse(self.term, True, match, self.history)

    async def handle_snapshot(self, req: SnapshotRequest) -> AppendResponse:
        async with self._lock:
            takes_over = req.history > self.history
            if req.history < self.known_history or (
                takes_over and not self._may_follow(req.leader)
            ):
                return AppendResponse(self.term, False, 0, self._answer_to(req.history))
            if takes_over:
                # Whatever this node has belongs to a history that was given up.
                self.history = self.heard_of = req.history
                self.storage.save_history(self.history, self.heard_of)
                self.term, self.voted_for = req.term, None
                self.storage.save_state(self.term, None)
                self.storage.clear_log()
                await self._set_role(Role.FOLLOWER)
                self._deadline = self._new_deadline()
            elif req.term < self.term:
                return AppendResponse(self.term, False, self.last_index, self.history)
            else:
                await self._step_down(req.term)
            self.leader_id = req.leader
            self._led()
            if not takes_over and req.index <= self.commit_index:
                return AppendResponse(self.term, True, self.commit_index, self.history)
            self.machine.restore(req.data)
            self._take_voters({"voters": req.voters, "weak": req.weak})
            self.log = []
            self.snap_index, self.snap_term = req.index, req.last_term
            self.commit_index = self.last_applied = req.index
            self.storage.compact(
                req.index,
                {"index": req.index, "term": req.last_term, "voters": req.voters,
                 "weak": self.weak, "data": req.data},
            )  # fmt: skip
            self.storage.append(req.index + 1, [])
            return AppendResponse(self.term, True, req.index, self.history)

    def _answer_to(self, history: int) -> int:
        """What to report to a refused sender: an older sender learns the newest history
        this node has heard of; a newer one learns that this node is still behind it.
        """
        return self.known_history if history < self.known_history else self.history

    async def handle_view(self, req: ViewRequest) -> AppendResponse:
        """Replace everything with what the leader says this node may know. Only a node
        without a vote does this; the same rules about histories apply as to snapshots.
        """
        async with self._lock:
            if self.id in self.voters and self.id in req.voters:
                return AppendResponse(self.term, False, 0, self.known_history)
            takes_over = req.history > self.history
            if req.history < self.known_history or (
                takes_over and not self._may_follow(req.leader)
            ):
                return AppendResponse(self.term, False, 0, self._answer_to(req.history))
            if not takes_over and req.term < self.term:
                return AppendResponse(self.term, False, self.last_index, self.history)
            if takes_over:
                self.history = self.heard_of = req.history
                self.storage.save_history(self.history, self.heard_of)
            if takes_over or req.term != self.term:
                self.term, self.voted_for = req.term, None
                self.storage.save_state(self.term, None)
            await self._set_role(Role.FOLLOWER)
            self.leader_id = req.leader
            self._led()
            changed = (
                req.data != self.machine.dump()
                or list(req.voters) != self.voters
                or req.weak != self.weak
            )
            self._take_voters({"voters": req.voters, "weak": req.weak})
            self.log = []
            self.snap_index, self.snap_term = req.index, req.term
            self.commit_index = self.last_applied = req.index
            if changed:  # kept for a restart; a view that says nothing new is not written
                self.machine.restore(req.data)
                self.storage.clear_log()
                self.storage.compact(
                    req.index,
                    {"index": req.index, "term": req.term, "voters": req.voters,
                     "weak": self.weak, "data": req.data},
                )  # fmt: skip
            return AppendResponse(self.term, True, req.index, self.history)

    # -- membership ------------------------------------------------------

    @property
    def may_change_voters(self) -> bool:
        """Whether this leader may propose a change of voters now: the last change is
        agreed on, and so is an entry of its own term (then it knows everything agreed
        before it led; without that, a change could overlap with one it does not know).
        """
        return (
            self.role == Role.LEADER
            and self._voters_agreed()
            and self.term_at(self.commit_index) == self.term
        )

    async def change_voters(self, voters: list[str], weak: str | None = None) -> None:
        """Change the voters by one member, or who has the half vote, per step. A step is
        refused unless every group that decides before it shares a voter with every group
        that decides after it (see quorum.overlaps).
        """
        before, after = self.votes, Votes.of(sorted(set(voters)), weak)
        if len(set(before.voters) ^ set(after.voters)) > 1:
            raise ValueError("change voters one at a time")
        if before.same_set(after) and before.weak == after.weak:
            return
        if not overlaps(before, after):
            raise ValueError("this change of voters could let two groups decide at once")
        if self.role != Role.LEADER:
            raise NotLeader(self.leader_id)
        if not self.may_change_voters:
            raise NotSettled("the last change of voters is not agreed on yet")
        command: dict[str, Any] = {"op": "voters", "voters": list(after.voters)}
        if after.weak is not None:
            command["weak"] = after.weak
        await self.propose(command)

    # -- utilities -------------------------------------------------------

    async def _call(
        self, coro: Awaitable[Any], timeout: float | None = None, peer: str = ""
    ) -> Any:
        """Send one message; None when no answer came. Why a peer gets nothing is logged
        once per cause, and when it answers again."""
        try:
            answer = await asyncio.wait_for(coro, timeout or self.config.rpc_timeout)
        except TimeoutError:
            self._failed(peer, "no answer in time")
            return None
        except Exception as exc:  # unreachable, refused, or a message that cannot be sent
            self._failed(peer, f"{type(exc).__name__}: {exc}"[:300])
            return None
        if answer is not None and self._failing.pop(peer, None) is not None:
            log.info("%s answers again", peer)
        return answer

    def _failed(self, peer: str, cause: str) -> None:
        if peer and self._failing.get(peer) != cause:
            self._failing[peer] = cause
            log.warning("a message to %s did not arrive: %s", peer, cause)

    def status(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "role": self.role,
            "term": self.term,
            "leader": self.leader_id,
            "voters": self.voters,
            "weak": self.weak,
            "votes": self.votes.as_dict(),
            "quorum": self.has_quorum,
            "commit_index": self.commit_index,
            "last_index": self.last_index,
        }
